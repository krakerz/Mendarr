"""Browser slots: one lazily launched browser per X display and backend, one request at a time."""

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable, Collection, Mapping
from contextlib import asynccontextmanager
from typing import Any

from mendarr.proxy import UpstreamProxy, curl_proxy_url, is_upstream
from mendarr.rpc import ProxySpec
from mendarr.worker.backends import DEFAULT_BACKEND, BackendUnavailable
from mendarr.worker.backends.camoufox import Launcher, LaunchedBrowser

log = logging.getLogger("mendarr.worker.slots")


class SlotTimeout(Exception):
    pass


# (slot, backend, proxy key, webgl); "" = the backend's default process; webgl only for camoufox
Key = tuple[int, str, str, bool]


class SlotPool:
    def __init__(
        self,
        count: int,
        launchers: Launcher | Mapping[str, Launcher],
        *,
        per_proxy: Collection[str] = (),
        upstream: UpstreamProxy | None = None,
        max_uses: int = 0,
        max_age_s: float = 0.0,
        idle_s: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._indexes = list(range(1, count + 1))  # slot numbers = X display numbers
        self._launchers = dict(launchers) if isinstance(launchers, Mapping) else {DEFAULT_BACKEND: launchers}
        self._busy: set[int] = set()
        self._cond = asyncio.Condition()
        self._launched: dict[Key, LaunchedBrowser] = {}
        self._deferred: set[Key] = set()  # already logged "language waits" per browser
        self._launch_locks = {i: asyncio.Lock() for i in self._indexes}
        # backends whose engine ignores a context proxy: a request proxy gets its own process (obscura)
        self._per_proxy = frozenset(per_proxy)
        self._upstream = upstream
        self._generation: dict[str, int] = {}  # bumped by retire(): an updated backend binary
        self._launched_gen: dict[Key, int] = {}
        self._max_uses = max_uses
        self._max_age_s = max_age_s
        self._idle_s = idle_s
        self._clock = clock
        self._uses: dict[Key, int] = {}
        self._launched_at: dict[Key, float] = {}
        self._last_used: dict[Key, float] = {}

    @property
    def indexes(self) -> list[int]:
        return list(self._indexes)

    def has_free(self) -> bool:
        return len(self._busy) < len(self._indexes)

    def background_ok(self) -> bool:
        # a background job leaves one slot free for real requests (unless there is only one slot)
        free = len(self._indexes) - len(self._busy)
        return free >= 2 or (len(self._indexes) == 1 and free == 1)

    def _key(self, slot: int, backend: str, proxy: ProxySpec | None, webgl: bool = False) -> Key:
        gl = webgl and backend == DEFAULT_BACKEND
        if backend not in self._per_proxy or proxy is None:
            return (slot, backend, "", gl)
        if self._upstream and is_upstream(proxy, self._upstream.server, self._upstream.username):
            return (slot, backend, "", gl)
        return (slot, backend, curl_proxy_url(proxy), gl)  # never logged: holds credentials

    def idle(self) -> bool:
        return not self._busy

    def retire(self, backend: str) -> None:
        self._generation[backend] = self._generation.get(backend, 0) + 1
        log.info("backend %s updated: idle browsers relaunch on next use", backend)

    @asynccontextmanager
    async def acquire(self, slot: int | None = None) -> AsyncIterator[int]:
        # Callers bound the wait with asyncio.timeout
        async with self._cond:
            while True:
                if slot is not None:
                    free = slot if slot not in self._busy else None
                else:
                    free = next((i for i in self._indexes if i not in self._busy), None)
                if free is not None:
                    break
                await self._cond.wait()
            self._busy.add(free)
        try:
            yield free
        finally:
            async with self._cond:
                self._busy.discard(free)
                self._cond.notify_all()

    async def _drop_launched(self, key: Key) -> None:
        launched = self._launched.pop(key, None)
        self._launched_gen.pop(key, None)
        self._uses.pop(key, None)
        self._launched_at.pop(key, None)
        self._last_used.pop(key, None)
        self._deferred.discard(key)
        if launched is not None:
            with contextlib.suppress(Exception):
                await launched.close()

    async def _close_other_proxies(self, key: Key) -> None:
        for other in [k for k in self._launched if k[:2] == key[:2] and k[2] and k[2] != key[2]]:
            await self._drop_launched(other)

    def _is_idle_browser(self, current: LaunchedBrowser) -> bool:
        return len(getattr(current.browser, "contexts", ())) <= current.base_contexts

    def _recycle_reason(self, key: Key, current: LaunchedBrowser, now: float) -> str | None:
        if self._max_uses > 0 and self._uses.get(key, 0) >= self._max_uses:
            return f"reached {self._max_uses} uses"
        if self._max_age_s > 0 and now - self._launched_at.get(key, now) >= self._max_age_s:
            return f"age >= {self._max_age_s:.0f}s"
        return None

    async def browser(
        self,
        slot: int,
        backend: str = DEFAULT_BACKEND,
        locale: str | None = None,
        proxy: ProxySpec | None = None,
        webgl: bool = False,
    ) -> Any:
        """The slot's browser for the backend, launched on first use. `locale` is the Settings-page language
        of the request (None = none set): a differing one relaunches an idle browser, never a busy one.
        `proxy` = the request's proxy: a per-proxy backend runs it on its own process.
        `webgl` = Camoucat with WebGL on: its own process next to the default one, closed by the idle reaper."""
        launcher = self._launchers.get(backend)
        if launcher is None:
            raise BackendUnavailable(f"backend {backend!r} is not available in this worker")
        key = self._key(slot, backend, proxy, webgl)
        async with self._launch_locks[slot]:
            if key[2]:
                await self._close_other_proxies(key)  # one per-proxy process per slot and backend
            current = self._launched.get(key)
            now = self._clock()
            if current is not None and not current.browser.is_connected():
                log.warning("slot %s %s browser disconnected, relaunching", slot, backend)
                await self._drop_launched(key)
                current = None
            if current is not None and self._launched_gen.get(key, 0) != self._generation.get(backend, 0):
                if self._is_idle_browser(current):
                    log.info("slot %s %s: relaunching on the updated backend", slot, backend)
                    await self._drop_launched(key)
                    current = None
            if current is not None and locale and locale != current.locale:
                if self._is_idle_browser(current):
                    log.info("slot %s %s: relaunching for browser language %s", slot, backend, locale)
                    await self._drop_launched(key)
                    current = None
                elif key not in self._deferred:
                    self._deferred.add(key)
                    log.info(
                        "slot %s %s: language %s waits until the browser has no open session", slot, backend, locale
                    )
            if current is not None and self._is_idle_browser(current):
                reason = self._recycle_reason(key, current, now)
                if reason is not None:
                    log.info("slot %s %s: recycling browser (%s)", slot, backend, reason)
                    await self._drop_launched(key)
                    current = None
            if current is None:
                kw: dict[str, Any] = {"locale": locale}
                if key[2]:
                    kw["proxy"] = proxy
                if key[3]:
                    kw["webgl"] = True  # only then: launchers without a webgl parameter keep working
                    log.info("slot %s %s: launching with WebGL on", slot, backend)
                current = await launcher(slot, **kw)
                self._launched[key] = current
                self._launched_gen[key] = self._generation.get(backend, 0)
                self._launched_at[key] = now
                self._uses[key] = 0
                self._deferred.discard(key)
            self._uses[key] = self._uses.get(key, 0) + 1
            self._last_used[key] = now
            return current.browser

    def user_agent(
        self, slot: int, backend: str = DEFAULT_BACKEND, proxy: ProxySpec | None = None, webgl: bool = False
    ) -> str:
        launched = self._launched.get(self._key(slot, backend, proxy, webgl))
        return launched.user_agent if launched else ""

    def locale(
        self, slot: int, backend: str = DEFAULT_BACKEND, proxy: ProxySpec | None = None, webgl: bool = False
    ) -> str | None:
        launched = self._launched.get(self._key(slot, backend, proxy, webgl))
        return launched.locale if launched else None

    def context_options(
        self,
        slot: int,
        backend: str = DEFAULT_BACKEND,
        locale: str | None = None,
        proxy: ProxySpec | None = None,
        webgl: bool = False,
    ) -> dict[str, str]:
        """new_context kwargs for the backend's language; Camoufox sets it at launch (a context override could
        fight its fingerprint config), the Chromium backends need it per context; the request's language wins."""
        locale = locale or self.locale(slot, backend, proxy, webgl)
        return {"locale": locale} if locale and backend != DEFAULT_BACKEND else {}

    async def warm(self, slot: int = 1) -> None:
        try:
            await self.browser(slot)
        except Exception:
            log.exception("warming slot %s failed", slot)

    async def reap_idle(self) -> int:
        """Close browsers that are idle beyond idle_s / max_age_s or disconnected."""
        closed = 0
        for key in list(self._launched):
            slot = key[0]
            async with self._launch_locks[slot]:
                if slot in self._busy:
                    continue
                current = self._launched.get(key)
                if current is None:
                    continue
                now = self._clock()
                reason: str | None = None
                if not current.browser.is_connected():
                    reason = "disconnected"
                elif self._is_idle_browser(current):
                    if self._idle_s > 0 and now - self._last_used.get(key, now) >= self._idle_s:
                        reason = f"idle >= {self._idle_s:.0f}s"
                    elif self._max_age_s > 0 and now - self._launched_at.get(key, now) >= self._max_age_s:
                        reason = f"age >= {self._max_age_s:.0f}s"
                if reason is not None:
                    log.info("slot %s %s: closing browser (%s)", slot, key[1], reason)
                    await self._drop_launched(key)
                    closed += 1
        return closed

    async def close(self) -> None:
        for key in list(self._launched):
            await self._drop_launched(key)
