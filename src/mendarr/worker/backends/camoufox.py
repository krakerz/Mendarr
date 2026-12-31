"""Camoufox launcher: one headed browser on a slot's X display."""

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from mendarr.config import Settings
from mendarr.worker.backends import UpstreamUnreachable
from mendarr.worker.locale import locale_for_ip

log = logging.getLogger(__name__)

_launch_lock = asyncio.Lock()  # two concurrent Camoufox launches race on the driver

# with an upstream proxy: no silent direct fallback, DNS at the proxy for SOCKS, WebRTC only through the proxy
_PROXY_PREFS = {
    "network.proxy.failover_direct": False,
    "network.proxy.socks_remote_dns": True,
    "media.peerconnection.ice.proxy_only": True,
}


@dataclass
class LaunchedBrowser:
    browser: Any  # playwright Browser
    user_agent: str
    close: Callable[[], Awaitable[None]]
    locale: str | None = None  # browser language the launcher pinned (None = backend default)
    base_contexts: int = 0  # contexts an idle browser has (a CDP connection keeps its default one)


Launcher = Callable[..., Awaitable[LaunchedBrowser]]  # (slot, locale=None[, proxy=][, webgl=True]); locale = Settings tag


async def launch(
    display: int,
    *,
    settings: Settings,
    exit_ip: Callable[[], Awaitable[str]] | None = None,
    locale: str | None = None,
    webgl: bool = False,
) -> LaunchedBrowser:
    from camoucat.async_api import AsyncCamoucat
    from camoucat.fingerprints import Screen

    upstream = settings.upstream
    geoip: bool | str = settings.geoip
    extra: dict[str, Any] = {}
    ip: str | None = None
    if upstream is not None:
        # launch level: contexts without a request proxy inherit it, a request proxy still overrides it per context
        extra = {"proxy": upstream.playwright(), "firefox_user_prefs": dict(_PROXY_PREFS)}
        if settings.geoip and exit_ip is not None:
            ip = await exit_ip()
            if ip == "unknown":
                raise UpstreamUnreachable(f"Upstream proxy {upstream} failed: exit IP lookup through it failed")
    elif settings.geoip and exit_ip is not None:
        ip = await exit_ip()
    if ip not in (None, "default", "unknown"):
        geoip = ip  # Camoufox's own lookup uses requests, which resolves DNS locally for socks5
    locale = await locale_for_ip(settings, ip, locale)
    log.info("camoufox on display :%s: locale %s, WebGL %s", display, locale or "default", "on" if webgl else "blocked")
    if locale:
        extra["locale"] = locale
    if not webgl:
        # software WebGL (no GPU in the worker) makes Cloudflare re-show Turnstile; see NOTES 2026-12-31
        extra |= {"block_webgl": True, "i_know_what_im_doing": True}
    async with _launch_lock:
        cm = AsyncCamoucat(
            headless=False,
            humanize=True,
            geoip=geoip,
            screen=Screen(max_width=1366, max_height=768),
            window=(1280, 720),
            env={**os.environ, "DISPLAY": f":{display}"},  # Camoucat replaces the env when given one
            **extra,
        )
        browser = await cm.__aenter__()
        try:
            page = await browser.new_page()
            try:
                ua = await page.evaluate("navigator.userAgent")
            finally:
                await page.close()
        except BaseException:
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=10.0)
            raise

    async def close() -> None:
        with contextlib.suppress(Exception, TimeoutError):
            await asyncio.wait_for(cm.__aexit__(None, None, None), timeout=10.0)

    return LaunchedBrowser(browser, ua, close, locale)
