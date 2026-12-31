"""FlareSolverr-style sessions: a long-lived browser context pinned to one slot."""

import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from mendarr.rpc import ProxySpec
from mendarr.worker.pagestate import pw_proxy
from mendarr.worker.slots import SlotPool

log = logging.getLogger(__name__)


@dataclass
class Session:
    id: str
    slot: int
    context: Any
    created: float
    proxy: ProxySpec | None
    last_used: float = 0.0
    ttl_minutes: int | None = None
    in_use: int = 0  # requests running on it now: the reaper leaves it alone
    webgl: bool = False
    served: int = 0  # requests run on it (get_or_create calls)


class SessionManager:
    def __init__(self, pool: SlotPool, clock: Callable[[], float] = time.monotonic) -> None:
        self._pool = pool
        self._clock = clock
        self._sessions: dict[str, Session] = {}

    async def create(
        self,
        session_id: str | None,
        proxy: ProxySpec | None = None,
        ttl_minutes: int | None = None,
        webgl: bool = False,
    ) -> tuple[Session, bool]:
        if session_id is not None and session_id in self._sessions:
            existing = self._sessions[session_id]
            existing.last_used = self._clock()
            return existing, False
        sid = session_id or str(uuid.uuid1())
        counts = {i: 0 for i in self._pool.indexes}
        for s in self._sessions.values():
            counts[s.slot] = counts.get(s.slot, 0) + 1
        slot = min(counts, key=lambda i: (counts[i], i))
        browser = await self._pool.browser(slot, webgl=webgl)
        context = await browser.new_context(proxy=pw_proxy(proxy))
        now = self._clock()
        session = Session(sid, slot, context, now, proxy, last_used=now, ttl_minutes=ttl_minutes, webgl=webgl)
        self._sessions[sid] = session
        return session, True

    async def get_or_create(
        self, session_id: str, ttl_minutes: int | None, proxy: ProxySpec | None, webgl: bool = False
    ) -> Session:
        session = self._sessions.get(session_id)
        if session is not None:
            expired = ttl_minutes is not None and self._clock() - session.created > ttl_minutes * 60
            browser = getattr(session.context, "browser", None)
            gone = browser is None or not browser.is_connected()
            if expired or gone:
                await self.destroy(session_id)
                session = None
        if session is not None and session.webgl != webgl:
            if session.served == 0 and session.in_use == 0:
                await self.destroy(session_id)  # made by sessions.create (no URL yet): rebuild in the site's browser
                session = None
            else:
                log.info(
                    "session %s keeps WebGL %s for %s",
                    session_id,
                    "on" if session.webgl else "blocked",
                    "on" if webgl else "blocked",
                )
        if session is None:
            session, _ = await self.create(session_id, proxy, ttl_minutes=ttl_minutes, webgl=webgl)
        else:
            session.last_used = self._clock()
        session.in_use += 1  # the caller pairs this with release()
        session.served += 1
        return session

    def release(self, session: Session) -> None:
        """A request that got `session` from get_or_create() is done with it."""
        session.in_use = max(session.in_use - 1, 0)
        session.last_used = self._clock()

    def touch(self, session_id: str) -> None:
        session = self._sessions.get(session_id)
        if session is not None:
            session.last_used = self._clock()

    async def reap_expired(self, default_idle_s: float = 0.0) -> int:
        now = self._clock()
        reaped = 0
        for sid, session in list(self._sessions.items()):
            if session.in_use:
                continue  # never close a context under a running request; the next pass gets it
            browser = getattr(session.context, "browser", None)
            gone = browser is None or not browser.is_connected()
            ttl_expired = session.ttl_minutes is not None and now - session.created > session.ttl_minutes * 60
            idle_expired = (
                session.ttl_minutes is None and default_idle_s > 0 and now - session.last_used >= default_idle_s
            )
            if gone or ttl_expired or idle_expired:
                if await self.destroy(sid):
                    reaped += 1
        return reaped

    def ids(self) -> list[str]:
        return list(self._sessions)

    async def destroy(self, session_id: str) -> bool:
        session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        with contextlib.suppress(Exception):
            await session.context.close()
        return True

    async def close_all(self) -> None:
        for sid in self.ids():
            await self.destroy(sid)
