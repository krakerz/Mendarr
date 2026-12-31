import pytest

from mendarr.worker.backends import BackendUnavailable, error_types
from mendarr.worker.backends.camoufox import LaunchedBrowser
from mendarr.worker.slots import SlotPool


class FakeBrowser:
    def __init__(self, name):
        self.name = name

    def is_connected(self):
        return True


def fake_launcher(name, calls):
    async def launcher(slot, locale=None):
        calls.append((name, slot))

        async def close():
            pass

        return LaunchedBrowser(FakeBrowser(name), f"UA-{name}", close)

    return launcher


async def test_browser_per_backend():
    calls: list = []
    pool = SlotPool(1, {"camoufox": fake_launcher("c", calls), "patchright": fake_launcher("p", calls)})
    assert (await pool.browser(1)).name == "c"
    assert (await pool.browser(1, "patchright")).name == "p"
    await pool.browser(1)
    await pool.browser(1, "patchright")
    assert calls == [("c", 1), ("p", 1)]
    assert pool.user_agent(1) == "UA-c"
    assert pool.user_agent(1, "patchright") == "UA-p"
    await pool.close()


async def test_unknown_backend():
    pool = SlotPool(1, {"camoufox": fake_launcher("c", [])})
    with pytest.raises(BackendUnavailable):
        await pool.browser(1, "patchright")


async def test_plain_callable_is_camoufox():
    pool = SlotPool(1, fake_launcher("c", []))
    assert (await pool.browser(1)).name == "c"
    with pytest.raises(BackendUnavailable):
        await pool.browser(1, "patchright")


def test_error_types_camoufox():
    pytest.importorskip("playwright")
    from playwright.async_api import Error, TimeoutError

    assert error_types("camoufox") == (Error, TimeoutError)


class FakePage:
    async def evaluate(self, expr):
        return "UA"

    async def close(self):
        pass


class FakeLaunchedBrowser:
    async def new_page(self):
        return FakePage()


def fake_camoufox(kwargs_log):
    class FakeCamoufox:
        def __init__(self, **kw):
            kwargs_log.append(kw)

        async def __aenter__(self):
            return FakeLaunchedBrowser()

        async def __aexit__(self, *a):
            return None

    return FakeCamoufox


async def test_camoufox_upstream_launch(monkeypatch):
    pytest.importorskip("camoucat")
    import camoucat.async_api

    from mendarr.config import Settings
    from mendarr.worker.backends import camoufox as cf

    seen: list = []
    monkeypatch.setattr(camoucat.async_api, "AsyncCamoucat", fake_camoufox(seen))

    async def exit_ip():
        return "5.6.7.8"

    settings = Settings(proxy_url="up:1080", proxy_type="socks5", geoip=True)
    await cf.launch(1, settings=settings, exit_ip=exit_ip)
    assert seen[0]["proxy"] == {"server": "socks5://up:1080"}
    assert seen[0]["firefox_user_prefs"]["network.proxy.failover_direct"] is False
    assert seen[0]["geoip"] == "5.6.7.8"


async def test_camoufox_unknown_exit_ip_raises(monkeypatch):
    pytest.importorskip("camoucat")
    import camoucat.async_api

    from mendarr.config import Settings
    from mendarr.worker.backends import UpstreamUnreachable
    from mendarr.worker.backends import camoufox as cf

    seen: list = []
    monkeypatch.setattr(camoucat.async_api, "AsyncCamoucat", fake_camoufox(seen))

    async def exit_ip():
        return "unknown"

    settings = Settings(proxy_url="up:1080", proxy_type="socks5", geoip=True)
    with pytest.raises(UpstreamUnreachable, match="socks5://up:1080"):
        await cf.launch(1, settings=settings, exit_ip=exit_ip)
    assert seen == []


async def test_camoufox_direct_launch(monkeypatch):
    pytest.importorskip("camoucat")
    import camoucat.async_api

    from mendarr.config import Settings
    from mendarr.worker.backends import camoufox as cf

    seen: list = []
    monkeypatch.setattr(camoucat.async_api, "AsyncCamoucat", fake_camoufox(seen))
    settings = Settings(proxy_url="", geoip=False)
    await cf.launch(1, settings=settings)
    assert "proxy" not in seen[0] and "firefox_user_prefs" not in seen[0]
    assert seen[0]["geoip"] is settings.geoip
    assert seen[0]["screen"].max_width == 1366 and seen[0]["screen"].max_height == 768
    assert seen[0]["block_webgl"] is True and seen[0]["i_know_what_im_doing"] is True


async def test_camoufox_webgl_on_launch(monkeypatch):
    pytest.importorskip("camoucat")
    import camoucat.async_api

    from mendarr.config import Settings
    from mendarr.worker.backends import camoufox as cf

    seen: list = []
    monkeypatch.setattr(camoucat.async_api, "AsyncCamoucat", fake_camoufox(seen))
    await cf.launch(1, settings=Settings(proxy_url="", geoip=False), webgl=True)
    assert "block_webgl" not in seen[0] and "i_know_what_im_doing" not in seen[0]


def fake_playwright(launch_kw):
    class Chromium:
        async def launch(self, **kw):
            launch_kw.append(kw)
            return FakeLaunchedBrowser()

    class PW:
        chromium = Chromium()

        async def stop(self):
            pass

    class Starter:
        async def start(self):
            return PW()

    return lambda: Starter()


async def test_patchright_proxy_launch(monkeypatch):
    pytest.importorskip("patchright")
    import patchright.async_api

    from mendarr.config import Settings
    from mendarr.worker.backends import patchright as pr

    seen: list = []
    monkeypatch.setattr(patchright.async_api, "async_playwright", fake_playwright(seen))
    flag = "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
    await pr.launch(1, settings=Settings(proxy_url="up:3128"))
    assert seen[0]["proxy"] == {"server": "http://up:3128"}
    assert flag in seen[0]["args"]
    await pr.launch(1, settings=Settings(proxy_url=""))
    assert "proxy" not in seen[1] and flag not in seen[1]["args"]


async def test_patchright_gpu_flags(monkeypatch):
    pytest.importorskip("patchright")
    import patchright.async_api

    from mendarr.config import Settings
    from mendarr.worker import gpu
    from mendarr.worker.backends import patchright as pr

    seen: list = []
    monkeypatch.setattr(patchright.async_api, "async_playwright", fake_playwright(seen))
    monkeypatch.setattr(gpu, "_renderer", "")
    await pr.launch(1, settings=Settings(proxy_url="", gpu="off"))
    assert not set(gpu.CHROMIUM_GPU_ARGS) & set(seen[0]["args"])
    await pr.launch(1, settings=Settings(proxy_url="", gpu="on"))
    assert set(gpu.CHROMIUM_GPU_ARGS) <= set(seen[1]["args"])
    assert gpu.renderer() == "UA"  # FakePage answers "UA" to every script


async def test_obscura_check_proxy_dead_port_is_named_without_credentials():
    import socket

    from mendarr.rpc import ProxySpec
    from mendarr.worker.backends import UpstreamUnreachable, obscura

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # closed again on exit
    proxy = ProxySpec(url=f"http://u:secret@127.0.0.1:{port}")
    with pytest.raises(UpstreamUnreachable) as e:
        await obscura._check_proxy(proxy)
    assert str(e.value).startswith("Upstream proxy http://127.0.0.1:")
    assert "secret" not in str(e.value)


async def test_obscura_launch_with_request_proxy(monkeypatch):
    pytest.importorskip("playwright")
    import playwright.async_api

    from mendarr.config import Settings
    from mendarr.rpc import ProxySpec
    from mendarr.worker.backends import obscura

    cmds: list = []
    checked: list = []

    async def fake_exec(*cmd, **kw):
        cmds.append(list(cmd))
        return object()

    async def noop(*a, **kw):
        pass

    async def check(proxy):
        checked.append(proxy)

    class Page:
        async def evaluate(self, _):
            return "UA"

        async def close(self):
            pass

    class Browser:
        contexts: list = []

        async def new_page(self):
            return Page()

        async def close(self):
            pass

    class Chromium:
        async def connect_over_cdp(self, _):
            return Browser()

    class PW:
        chromium = Chromium()

        async def stop(self):
            pass

    class Starter:
        async def start(self):
            return PW()

    async def binary(settings):
        return "/bin/obscura"

    monkeypatch.setattr(obscura.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(obscura, "_wait_for_cdp", noop)
    monkeypatch.setattr(obscura, "_check_proxy", check)
    monkeypatch.setattr(obscura, "_find_obscura_binary", binary)
    monkeypatch.setattr(playwright.async_api, "async_playwright", lambda: Starter())
    proxy = ProxySpec(url="http://req:8080", username="u", password="p")
    await obscura.launch(2, settings=Settings(proxy_url="up:3128", geoip=False), proxy=proxy)
    cmd = cmds[0]
    assert cmd[cmd.index("--port") + 1] == "9324"  # 9222 + display 2 + 100
    assert cmd[cmd.index("--proxy") + 1] == "http://u:p@req:8080"
    assert checked == [proxy]
    await obscura.launch(2, settings=Settings(proxy_url="up:3128", geoip=False))
    assert cmds[1][cmds[1].index("--port") + 1] == "9224"
    assert "up:3128" in cmds[1][cmds[1].index("--proxy") + 1]


async def test_slot_pool_recycles_by_uses_age_and_idle():
    clock_t = [0.0]
    closed = []
    launched = []

    class FakeBrowser:
        def __init__(self):
            self.contexts = []

        def is_connected(self):
            return True

    async def launcher(slot, locale=None):
        b = FakeBrowser()
        launched.append(b)

        async def close():
            closed.append(b)

        return LaunchedBrowser(b, "UA", close)

    pool = SlotPool(1, launcher, max_uses=2, max_age_s=100.0, idle_s=30.0, clock=lambda: clock_t[0])
    b1 = await pool.browser(1)
    assert await pool.browser(1) is b1
    # 3rd use hits max_uses=2 while idle -> recycled
    b2 = await pool.browser(1)
    assert b2 is not b1 and closed == [b1]
    # open context blocks recycling
    b2.contexts.append(object())
    clock_t[0] = 200.0
    assert await pool.browser(1) is b2
    assert await pool.reap_idle() == 0
    # once context closes, reap_idle closes aged/idle browser
    b2.contexts.clear()
    assert await pool.reap_idle() == 1
    assert closed == [b1, b2]


async def test_camoufox_launch_closes_on_page_error(monkeypatch):
    import sys
    import types
    from mendarr.config import Settings
    from mendarr.worker.backends import camoufox as cf

    exited = []

    class FailingBrowser:
        async def new_page(self):
            raise RuntimeError("boom")

    class FakeCM:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return FailingBrowser()

        async def __aexit__(self, *args):
            exited.append(True)

    fake_mod = types.ModuleType("camoucat.async_api")
    fake_mod.AsyncCamoucat = FakeCM
    fake_fp = types.ModuleType("camoucat.fingerprints")
    fake_fp.Screen = lambda **kw: kw
    monkeypatch.setitem(sys.modules, "camoucat.async_api", fake_mod)
    monkeypatch.setitem(sys.modules, "camoucat.fingerprints", fake_fp)
    with pytest.raises(RuntimeError, match="boom"):
        await cf.launch(1, settings=Settings(geoip=False))
    assert exited == [True]
