"""patchright launcher: headed Chromium on a slot's X display (the healer's lever against Firefox fingerprint blocks)."""

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable

from mendarr.config import Settings
from mendarr.worker import gpu
from mendarr.worker.backends import BackendUnavailable
from mendarr.worker.backends.camoufox import LaunchedBrowser
from mendarr.worker.locale import resolve_locale

log = logging.getLogger(__name__)

_launch_lock = asyncio.Lock()


def locale_args(locale: str) -> list[str]:
    """Chromium flags for the UI language and the Accept-Language header, e.g. en-AU -> en-AU,en."""
    language = locale.split("-")[0]
    accept = locale if language == locale else f"{locale},{language}"
    return [f"--lang={locale}", f"--accept-lang={accept}"]


async def launch(
    display: int,
    *,
    settings: Settings,
    exit_ip: Callable[[], Awaitable[str]] | None = None,
    locale: str | None = None,
) -> LaunchedBrowser:
    try:
        from patchright.async_api import async_playwright
    except ImportError as e:
        raise BackendUnavailable("patchright is not installed in this worker") from e

    upstream = settings.upstream
    args = ["--window-size=1280,720"]
    extra: dict = {}
    from mendarr.worker.backend_updates import patchright_custom, patchright_executable, patchright_overlay

    custom = patchright_custom(settings)
    exe = patchright_executable(custom) if custom is not None else patchright_overlay(settings)
    if exe is not None:
        extra["executable_path"] = str(exe)
    if upstream is not None:
        extra["proxy"] = upstream.playwright()
        args.append("--force-webrtc-ip-handling-policy=disable_non_proxied_udp")  # no WebRTC UDP around the proxy

    locale = await resolve_locale(settings, exit_ip, locale)
    if locale:
        args.extend(locale_args(locale))
    state = gpu.detect(settings.gpu)
    if state.active:
        args.extend(gpu.CHROMIUM_GPU_ARGS)  # hardware WebGL; software WebGL makes Cloudflare re-show Turnstile
    log.info(
        "patchright on display :%s: locale %s, GPU %s",
        display, locale or "default", (state.device or "forced on") if state.active else "none",
    )

    async with _launch_lock:
        pw = await async_playwright().start()
        try:
            browser = await pw.chromium.launch(
                headless=False,
                env={**os.environ, "DISPLAY": f":{display}"},
                args=args,
                **extra,
            )
            page = await browser.new_page()
            try:
                ua = await page.evaluate("navigator.userAgent")
                with contextlib.suppress(Exception):  # status only: never fail a launch over it
                    gpu.note_renderer(str(await page.evaluate(gpu.RENDERER_JS) or ""))
            finally:
                await page.close()
        except BaseException:
            await pw.stop()
            raise

    async def close() -> None:
        with contextlib.suppress(Exception):
            await browser.close()
        await pw.stop()

    return LaunchedBrowser(browser, ua, close, locale)
