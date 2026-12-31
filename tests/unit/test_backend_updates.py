import asyncio
import hashlib
import io
import json
import tarfile
import zipfile
from pathlib import Path

import httpx
import pytest

from mendarr.config import Settings
from mendarr.worker import backend_updates
from mendarr.worker.backend_updates import UPDATABLE, BackendUpdater, camoufox_overlay

DL = "https://github.com/h4ckf0r0day/obscura/releases/download/v1.2.0/obscura-x86_64-linux.tar.gz"


def tarball(name="obscura", body=b"#!/bin/sh\n"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name)
        info.size = len(body)
        tf.addfile(info, io.BytesIO(body))
    return buf.getvalue()


def release(tag="v1.2.0", url=DL, digest=None):
    asset = {"name": "obscura-x86_64-linux.tar.gz", "browser_download_url": url}
    if digest:
        asset["digest"] = digest
    return {"tag_name": tag, "assets": [asset]}


class Pool:
    def __init__(self):
        self.retired = []

    def retire(self, backend):
        self.retired.append(backend)


def make(tmp_path, payload=None, rel=None, run=None, **kw):
    data = tarball() if payload is None else payload
    rel = rel or release(digest="sha256:" + hashlib.sha256(data).hexdigest())

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=rel)
        return httpx.Response(200, content=data)

    restarts = []
    pool = Pool()
    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path), **kw),
        pool,
        is_idle=lambda: True,
        request_restart=lambda: restarts.append(1),
        transport=httpx.MockTransport(handler),
        run=run or (lambda *a, **k: None),
    )

    async def smoke_ok(binary):
        assert binary.name == "obscura"

    up._smoke_obscura = smoke_ok
    return up, pool, restarts


async def _raise():
    raise RuntimeError("offline")


async def test_check_parses_tag_and_asset(tmp_path):
    up, _, _ = make(tmp_path)

    async def no_installed():
        pass

    up.refresh_installed = no_installed
    up._latest_camoufox = _raise
    state = await up.check()
    ob = next(b for b in state.backends if b.name == "obscura")
    assert ob.latest == "v1.2.0" and ob.state == "idle" and ob.checked_at > 0
    cf = next(b for b in state.backends if b.name == "camoufox")
    assert cf.state == "failed" and cf.error.startswith("check failed")


async def test_update_happy_path(tmp_path):
    up, pool, _ = make(tmp_path)
    st = await up.update("obscura")
    assert st.state == "idle" and st.installed == "v1.2.0" and st.source == "updated" and st.can_revert
    base = tmp_path / "obscura"
    assert (base / "current").resolve() == (base / "versions" / "v1.2.0").resolve()
    assert (base / "current" / "obscura").stat().st_mode & 0o111
    assert (base / "current" / "VERSION").read_text().strip() == "v1.2.0"
    assert pool.retired == ["obscura"]
    assert [p.name for p in base.iterdir() if p.name.startswith("staging")] == []
    manifest = json.loads((base / "current" / "MANIFEST.json").read_text())
    assert manifest["version"] == "v1.2.0" and list(manifest["files"]) == ["obscura"]


async def test_digest_mismatch_fails_and_keeps_current(tmp_path):
    up, pool, _ = make(tmp_path, rel=release(digest="sha256:" + "0" * 64))
    st = await up.update("obscura")
    assert st.state == "failed" and "sha256" in st.error
    assert not (tmp_path / "obscura" / "current").exists() and pool.retired == []
    assert [p.name for p in (tmp_path / "obscura").iterdir()] == []


async def test_off_host_download_refused(tmp_path):
    up, _, _ = make(tmp_path, rel=release(url="https://evil.example/obscura.tar.gz"))
    st = await up.update("obscura")
    assert st.state == "failed" and "outside" in st.error


async def test_smoke_failure_rolls_back(tmp_path):
    up, pool, _ = make(tmp_path)

    async def bad(binary):
        raise RuntimeError("the new obscura did not start")

    up._smoke_obscura = bad
    st = await up.update("obscura")
    assert st.state == "failed" and "did not start" in st.error
    assert not list((tmp_path / "obscura").iterdir())
    assert pool.retired == []


async def test_prune_keeps_two_and_revert(tmp_path):
    up, pool, _ = make(tmp_path)
    base = tmp_path / "obscura"
    for tag in ("v1.0.0", "v1.1.0", "v1.2.0"):
        up._asset = {"tag": tag, "url": DL, "digest": ""}
        assert (await up.update("obscura")).state == "idle"
    assert sorted(p.name for p in (base / "versions").iterdir()) == ["v1.1.0", "v1.2.0"]
    st = await up.revert("obscura")
    assert st.installed == "v1.1.0" and pool.retired[-1] == "obscura"


async def test_revert_without_previous_goes_built_in(tmp_path):
    up, _, _ = make(tmp_path)
    await up.update("obscura")
    st = await up.revert("obscura")
    assert not (tmp_path / "obscura" / "current").exists() and st.source in ("built-in", "missing") and not st.can_revert


async def test_unknown_backend_is_a_key_error(tmp_path):
    up, _, _ = make(tmp_path)
    with pytest.raises(KeyError):
        await up.update("nope")
    with pytest.raises(KeyError):
        await up.revert("nope")


async def test_camoufox_update_pending_restart(tmp_path):
    calls = []

    async def run(cmd, *, env, timeout):
        calls.append((cmd[0], env["XDG_CACHE_HOME"]))
        if cmd[0] == "camoucat":
            (Path(env["XDG_CACHE_HOME"]) / "camoucat" / "browsers" / "official" / "159.0-beta.54").mkdir(parents=True)
            (Path(env["XDG_CACHE_HOME"]) / "camoucat" / "config.json").write_text("{}")
            return 0, "done"
        return 0, "Mozilla/5.0 Firefox/159.0"

    up, _, restarts = make(tmp_path, run=run, camoucat_releases_url="", camoufox_mirror_url="")
    st = await up.update("camoufox")
    assert st.state == "pending_restart" and restarts == [1]
    assert [c[0] for c in calls] == ["camoucat", "mendarr-worker"] and calls[0][1] == calls[1][1]
    assert camoufox_overlay(Settings(backends_dir=str(tmp_path))) is not None
    manifest = json.loads((tmp_path / "camoufox" / "current" / "MANIFEST.json").read_text())
    assert sorted(manifest["files"]) == ["camoucat/config.json"]
    cur = tmp_path / "camoufox" / "current"  # Mesa's shader cache lands in XDG_CACHE_HOME at run time
    for d in ("mesa_shader_cache_db", "mesa_shader_cache/ab"):
        (cur / d).mkdir(parents=True)
        (cur / d / "marker").write_text("x")
    assert camoufox_overlay(Settings(backends_dir=str(tmp_path))) is not None
    again = await up.update("camoufox")  # waits for the restart: no second download
    assert again.state == "pending_restart" and len(calls) == 2 and restarts == [1]


async def test_camoufox_smoke_failure(tmp_path):
    async def run(cmd, *, env, timeout):
        if cmd[0] == "camoucat":
            (Path(env["XDG_CACHE_HOME"]) / "camoucat" / "browsers" / "official" / "159.0-beta.54").mkdir(parents=True)
            (Path(env["XDG_CACHE_HOME"]) / "camoucat" / "config.json").write_text("{}")
            return 0, "ok"
        return 1, "boom"

    up, _, restarts = make(tmp_path, run=run, camoucat_releases_url="", camoufox_mirror_url="")
    st = await up.update("camoufox")
    assert st.state == "failed" and "test launch" in st.error and restarts == []
    assert list((tmp_path / "camoufox").iterdir()) == []


def test_overlay_none_for_empty_or_broken(tmp_path):
    s = Settings(backends_dir=str(tmp_path))
    assert camoufox_overlay(s) is None
    (tmp_path / "camoufox" / "versions" / "x").mkdir(parents=True)
    backend_updates._switch(tmp_path / "camoufox" / "current", "x")
    assert camoufox_overlay(s) is None  # no config.json
    assert camoufox_overlay(Settings(backends_dir="")) is None


def test_state_reports_auto_update_and_patchright(tmp_path):
    up, _, _ = make(tmp_path, backend_auto_update=True, backend_update_interval="10m")
    st = up.state()
    assert st.auto_update and st.interval_s == 3600.0
    pr = next(b for b in st.backends if b.name == "patchright")
    assert pr.updatable and pr.component == "Chromium"
    json.dumps(st.model_dump())


async def test_camoufox_404_is_readable(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path)),
        Pool(),
        is_idle=lambda: True,
        request_restart=lambda: None,
        transport=httpx.MockTransport(handler),
    )

    async def no_installed():
        pass

    up.refresh_installed = no_installed
    state = await up.check()
    cf = next(b for b in state.backends if b.name == "camoufox")
    assert cf.state == "failed" and "Camoucat releases unavailable" in cf.error


async def test_obscura_prerelease_vs_stable_check(tmp_path):
    seen_paths: list[str] = []
    stable_rel = release(tag="v1.2.0", digest="sha256:" + "a" * 64)
    list_rels = [
        {"tag_name": "v2.0.0-draft", "draft": True, "prerelease": True, "assets": [{"name": "obscura-x86_64-linux.tar.gz", "browser_download_url": DL}]},
        {"tag_name": "v2.0.0-rc1", "draft": False, "prerelease": True, "assets": [{"name": "obscura-x86_64-linux.tar.gz", "browser_download_url": DL}]},
        stable_rel,
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        seen_paths.append(request.url.path)
        if request.url.path.endswith("/releases/latest"):
            return httpx.Response(200, json=stable_rel)
        return httpx.Response(200, json=list_rels)

    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path)),
        Pool(),
        is_idle=lambda: True,
        request_restart=lambda: None,
        transport=httpx.MockTransport(handler),
    )
    assert await up._latest_obscura(prerelease=False) == "v1.2.0"
    assert await up._latest_obscura(prerelease=True) == "v2.0.0-rc1"
    assert seen_paths[0].endswith("/releases/latest")
    assert seen_paths[1].endswith("/releases")


def test_camoufox_mirror_prerelease_selection():
    from mendarr.worker import camoufox_mirror
    import platform

    arch = camoufox_mirror.ARCHES[platform.machine().lower()]
    digest = "sha256:" + "b" * 64
    releases = [
        {
            "tag_name": "camoufox-backup-2",
            "name": "Camoufox backup v159.0-beta.1",
            "prerelease": True,
            "draft": False,
            "assets": [{"name": f"camoufox-159.0-beta.1-lin.{arch}.zip", "browser_download_url": "https://example/pre.zip", "digest": digest}],
        },
        {
            "tag_name": "camoufox-backup-1",
            "name": "Camoufox backup v158.0",
            "prerelease": False,
            "draft": False,
            "assets": [{"name": f"camoufox-158.0-lin.{arch}.zip", "browser_download_url": "https://example/stable.zip", "digest": digest}],
        },
    ]
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json=releases))
    url = "https://api.github.com/repos/jo-inc/camofox-browser/releases"
    assert camoufox_mirror.latest(url, transport=transport, prerelease=False).version == "158.0"
    assert camoufox_mirror.latest(url, transport=transport, prerelease=True).version == "159.0-beta.1"


async def test_patchright_modular_install_overlay_and_revert(tmp_path):
    calls = []

    async def run(cmd, *, env, timeout):
        calls.append(cmd)
        chrome = Path(env["PLAYWRIGHT_BROWSERS_PATH"]) / "chromium-1234" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_bytes(b"#!/bin/sh\n")
        chrome.chmod(0o755)
        return 0, "installed"

    up, pool, _ = make(tmp_path, run=run, chrome_for_testing_url="")
    st = await up.update("patchright")
    assert st.state == "idle" and st.source == "updated" and st.can_revert
    assert calls == [["patchright", "install", "chromium"]]
    assert backend_updates.patchright_overlay(Settings(backends_dir=str(tmp_path))) is not None
    assert pool.retired == ["patchright"]
    rev = await up.revert("patchright")
    assert not (tmp_path / "patchright" / "current").exists() and rev.source != "updated"


def _cft_zip(folder: str = "chrome-linux64") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name in ("chrome", "chrome_sandbox", "chrome_crashpad_handler"):
            info = zipfile.ZipInfo(f"{folder}/{name}")
            info.external_attr = 0o100644 << 16
            zf.writestr(info, b"#!/bin/sh\n")
        zf.writestr(f"{folder}/lib.txt", b"data")
    return buf.getvalue()


async def test_patchright_cft_stable_and_beta(tmp_path, monkeypatch):
    plat = backend_updates._cft_platform()
    folder = f"chrome-{plat}"
    payload = _cft_zip(folder)
    cft_json = {
        "channels": {
            "Stable": {
                "version": "136.0.7103.92",
                "downloads": {"chrome": [{"platform": plat, "url": f"https://storage.googleapis.com/chrome-for-testing-public/{folder}-stable.zip"}]},
            },
            "Beta": {
                "version": "137.0.7151.15",
                "downloads": {"chrome": [{"platform": plat, "url": f"https://storage.googleapis.com/chrome-for-testing-public/{folder}-beta.zip"}]},
            },
        }
    }

    def handler(req: httpx.Request) -> httpx.Response:
        if "last-known-good-versions" in str(req.url):
            return httpx.Response(200, json=cft_json)
        return httpx.Response(200, content=payload)

    pool = Pool()
    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path)),
        pool,
        is_idle=lambda: True,
        request_restart=lambda: None,
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr(backend_updates, "patchright_pinned", lambda: "136.0.7100.1")
    assert await up._latest_patchright(prerelease=False) == "136.0.7103.92"  # same major as the pin
    assert await up._latest_patchright(prerelease=True) == "137.0.7151.15"
    monkeypatch.setattr(backend_updates, "patchright_pinned", lambda: "135.0.7049.0")
    assert await up._latest_patchright(prerelease=False) == "135.0.7049.0"  # newer major: keep the pin
    st = await up.update("patchright", prerelease=True)
    assert st.state == "idle" and st.installed == "137.0.7151.15" and st.source == "updated"
    exe = backend_updates.patchright_overlay(Settings(backends_dir=str(tmp_path)))
    assert exe is not None and exe.name == "chrome" and (exe.stat().st_mode & 0o111)
    assert pool.retired == ["patchright"]


async def test_patchright_cft_failure_falls_back_to_cli(tmp_path):
    calls = []

    async def run(cmd, *, env, timeout):
        calls.append(cmd)
        chrome = Path(env["PLAYWRIGHT_BROWSERS_PATH"]) / "chromium-1234" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_bytes(b"#!/bin/sh\n")
        chrome.chmod(0o755)
        return 0, "installed"

    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path)),
        Pool(),
        is_idle=lambda: True,
        request_restart=lambda: None,
        transport=httpx.MockTransport(lambda req: httpx.Response(500)),
        run=run,
    )
    st = await up.update("patchright")
    assert st.state == "idle" and st.source == "updated"
    assert calls == [["patchright", "install", "chromium"]]


def test_camoufox_install_dir_accepts_camoucat_and_legacy(tmp_path):
    s = Settings(backends_dir=str(tmp_path))
    cf = tmp_path / "camoufox" / "custom"
    (cf / "camoucat" / "browsers").mkdir(parents=True)
    (cf / "camoucat" / "config.json").write_text("{}")
    assert backend_updates.camoufox_custom(s) == cf


def test_byob_custom_precedence_all_backends(tmp_path):
    s = Settings(backends_dir=str(tmp_path))
    ob = tmp_path / "obscura" / "custom" / "obscura"
    ob.parent.mkdir(parents=True)
    ob.write_bytes(b"#!/bin/sh\n")
    ob.chmod(0o755)
    assert backend_updates.obscura_custom(s) == ob

    cf = tmp_path / "camoufox" / "custom"
    (cf / "camoufox" / "browsers").mkdir(parents=True)
    (cf / "camoufox" / "config.json").write_text("{}")
    assert backend_updates.camoufox_custom(s) == cf

    pr = tmp_path / "patchright" / "custom" / "chrome"
    pr.parent.mkdir(parents=True)
    pr.write_bytes(b"#!/bin/sh\n")
    pr.chmod(0o755)
    assert backend_updates.patchright_custom(s) == pr

    up = BackendUpdater(s, Pool(), is_idle=lambda: True, request_restart=lambda: None)
    by_name = {b.name: b for b in up.state().backends}
    for name in ("obscura", "camoufox", "patchright"):
        assert by_name[name].source == "custom"
        assert not by_name[name].updatable


def _boot_updater(tmp_path, monkeypatch, default, installed=(), restart_on=("camoufox",)):
    updated: list[str] = []
    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path), default_backend=default),
        Pool(),
        is_idle=lambda: True,
        request_restart=lambda: None,
    )
    monkeypatch.setattr(up, "is_installed", lambda name: name in installed)

    async def fake_update(name, prerelease=None):
        updated.append(name)
        if name in restart_on:
            up._info[name]["state"] = "pending_restart"
        return up._status(name)

    monkeypatch.setattr(up, "update", fake_update)
    return up, updated


async def _run_boot(up):
    up.start()
    if up._bootstrap_task is not None:
        await up._bootstrap_task
    await up.stop()


async def test_bootstrap_installs_every_missing_backend_default_first(tmp_path, monkeypatch):
    up, updated = _boot_updater(tmp_path, monkeypatch, "obscura")
    await _run_boot(up)
    assert updated == ["obscura", "patchright", "camoufox"]


async def test_bootstrap_stops_after_a_restarting_default(tmp_path, monkeypatch):
    up, updated = _boot_updater(tmp_path, monkeypatch, "camoufox")
    await _run_boot(up)
    assert updated == ["camoufox"]


async def test_bootstrap_after_restart_installs_the_rest(tmp_path, monkeypatch):
    up, updated = _boot_updater(tmp_path, monkeypatch, "camoufox", installed=("camoufox",))
    await _run_boot(up)
    assert updated == ["obscura", "patchright"]


async def test_bootstrap_skips_installed_backends(tmp_path, monkeypatch):
    up, updated = _boot_updater(tmp_path, monkeypatch, "patchright", installed=("obscura",), restart_on=())
    await _run_boot(up)
    assert updated == ["patchright", "camoufox"]


async def test_bootstrap_does_nothing_when_all_installed(tmp_path, monkeypatch):
    up, updated = _boot_updater(tmp_path, monkeypatch, "camoufox", installed=UPDATABLE)
    up.start()
    assert up._bootstrap_task is None
    await up.stop()
    assert updated == []



async def test_patchright_stable_of_other_major_uses_pinned_install(tmp_path, monkeypatch):
    plat = backend_updates._cft_platform()
    cft_json = {"channels": {"Stable": {"version": "140.0.1.1", "downloads": {"chrome": [
        {"platform": plat, "url": "https://storage.googleapis.com/chrome-for-testing-public/x.zip"}]}}}}
    calls = []

    async def run(cmd, *, env, timeout):
        calls.append(cmd)
        chrome = Path(env["PLAYWRIGHT_BROWSERS_PATH"]) / "chromium-1260" / "chrome-linux64" / "chrome"
        chrome.parent.mkdir(parents=True)
        chrome.write_bytes(b"#!/bin/sh\n")
        chrome.chmod(0o755)
        return 0, "installed"

    monkeypatch.setattr(backend_updates, "patchright_pinned", lambda: "139.0.2.2")
    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path)), Pool(), is_idle=lambda: True, request_restart=lambda: None,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=cft_json)), run=run,
    )
    st = await up.update("patchright", prerelease=False)
    assert calls == [["patchright", "install", "chromium"]]
    assert st.state == "idle" and st.installed == "139.0.2.2"


async def test_cft_download_outside_google_bucket_is_refused(tmp_path):
    plat = backend_updates._cft_platform()
    cft_json = {"channels": {"Stable": {"version": "1.0", "downloads": {"chrome": [
        {"platform": plat, "url": "https://evil.example/chrome.zip"}]}}}}
    up = BackendUpdater(
        Settings(backends_dir=str(tmp_path)), Pool(), is_idle=lambda: True, request_restart=lambda: None,
        transport=httpx.MockTransport(lambda req: httpx.Response(200, json=cft_json)),
    )
    with pytest.raises(RuntimeError, match="chrome-for-testing-public"):
        await up._latest_cft()


async def test_download_progress_and_reset(tmp_path):
    data = tarball()

    async def body():
        yield data[:10]
        seen.append(up._status("obscura"))  # mid-download
        yield data[10:]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return httpx.Response(200, json=release(digest="sha256:" + hashlib.sha256(data).hexdigest()))
        return httpx.Response(200, content=body(), headers={"content-length": str(len(data))})

    seen: list = []
    up, _, _ = make(tmp_path)
    up._transport = httpx.MockTransport(handler)

    async def smoke(binary):
        seen.append(up._status("obscura"))

    up._smoke_obscura = smoke
    st = await up.update("obscura")
    mid, smoking = seen
    assert (mid.phase, mid.done_bytes, mid.total_bytes) == ("downloading", 10, len(data))
    assert mid.progress == pytest.approx(10 / len(data)) and mid.state == "updating"
    assert (smoking.phase, smoking.progress, smoking.total_bytes) == ("smoke test", None, 0)
    assert (st.state, st.phase, st.progress, st.done_bytes, st.total_bytes) == ("idle", "", None, 0, 0)


async def test_download_without_length_is_indeterminate(tmp_path):
    seen: list = []

    async def body():
        yield b"abc"
        seen.append(up._status("obscura"))

    up, _, _ = make(tmp_path)
    up._transport = httpx.MockTransport(lambda req: httpx.Response(200, content=body()))
    await up._download("obscura", "https://example/x", tmp_path / "x", "")
    assert (seen[0].done_bytes, seen[0].total_bytes, seen[0].progress) == (3, 0, None)


async def test_background_update_returns_at_once(tmp_path):
    up, pool, _ = make(tmp_path)
    release_smoke = asyncio.Event()

    async def smoke(binary):
        await release_smoke.wait()

    up._smoke_obscura = smoke
    st = up.start_update("obscura")
    assert st.state == "updating" and pool.retired == []
    task = up._update_tasks["obscura"]
    assert up.start_update("obscura").state == "updating" and up._update_tasks["obscura"] is task
    release_smoke.set()
    await task
    assert up._status("obscura").state == "idle" and pool.retired == ["obscura"]
    with pytest.raises(KeyError):
        up.start_update("nope")


async def test_background_update_failure_is_reported_and_reset(tmp_path):
    up, _, _ = make(tmp_path, rel=release(digest="sha256:" + "0" * 64))
    up.start_update("obscura")
    await up._update_tasks["obscura"]
    st = up._status("obscura")
    assert st.state == "failed" and "sha256" in st.error and (st.phase, st.total_bytes) == ("", 0)
    await up.stop()
