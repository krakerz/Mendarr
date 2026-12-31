import hashlib
import io
import json
import os
import subprocess
import sys
import types
import zipfile

import httpx
import pytest

from mendarr.config import Settings
from mendarr.worker import camoufox_mirror as cm
from mendarr.worker.backend_updates import BackendUpdater

API = "https://api.github.com/repos/jo-inc/camofox-browser/releases"


def zip_bytes():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("camoufox-bin", "#!/bin/sh\n")
        zf.writestr("sub/data.txt", "x")
    return buf.getvalue()


def asset(version, arch="x86_64", digest="sha256:" + "a" * 64):
    name = f"camoufox-{version}-lin.{arch}.zip"
    a = {"name": name, "browser_download_url": f"https://github.com/dl/{name}", "created_at": "2026-11-01T00:00:00Z"}
    if digest:
        a["digest"] = digest
    return a


def rel(version, tag="camoufox-backup-1", **kw):
    other = asset(version, "arm64", digest="sha256:" + "b" * 64)
    return {"tag_name": tag, "name": f"Camoufox backup v{version}", "assets": [other, asset(version, **kw)]}


def releases_transport(data):
    return httpx.MockTransport(lambda req: httpx.Response(200, json=data))


@pytest.fixture(autouse=True)
def x86(monkeypatch):
    monkeypatch.setattr(cm.platform, "machine", lambda: "x86_64")


CAMOUCAT_API = "https://api.github.com/repos/daijro/camoucat/releases"


def camoucat_asset(version, arch="x86_64", digest="sha256:" + "d" * 64):
    name = f"camoucat-{version}-lin.{arch}.zip"
    a = {"name": name, "browser_download_url": f"https://github.com/dl/{name}", "created_at": "2026-12-01T00:00:00Z"}
    if digest:
        a["digest"] = digest
    return a


def test_latest_picks_newest_and_arch():
    data = [
        rel("156.0.1-beta.36", "camoufox-backup-2"),
        rel("158.0.1-beta.41", "camoufox-backup-3", digest="sha256:" + "c" * 64),
        rel("152.0.4-beta.30", "camoufox-backup-1"),
        {"tag_name": "font-bundle-v2", "name": "Fonts", "assets": [{"name": "fonts.zip", "browser_download_url": "https://github.com/dl/fonts.zip"}]},
        rel("158.0.1-beta.9", "camoufox-backup-4"),
    ]
    b = cm.latest(API, releases_transport(data))
    assert b.version == "158.0.1-beta.41" and b.sha256 == "c" * 64
    assert b.asset_name == "camoufox-158.0.1-beta.41-lin.x86_64.zip"


def test_latest_camoucat_official_and_skips_font_bundle():
    data = [
        {"tag_name": "font-bundle-v2", "name": "Font bundle", "prerelease": False, "draft": False, "assets": [{"name": "fonts.zip", "browser_download_url": "https://github.com/dl/fonts.zip"}]},
        {"tag_name": "v159.0-beta.54", "name": "Camoucat v159.0-beta.54", "prerelease": True, "draft": False, "assets": [camoucat_asset("159.0-beta.54", "arm64", "sha256:" + "e" * 64), camoucat_asset("159.0-beta.54")]},
        {"tag_name": "v158.0", "name": "Camoucat v158.0", "prerelease": False, "draft": False, "assets": [camoucat_asset("158.0", digest="sha256:" + "f" * 64)]},
    ]
    stable = cm.latest(CAMOUCAT_API, releases_transport(data), prerelease=False)
    assert stable.version == "158.0" and stable.sha256 == "f" * 64
    assert stable.asset_name == "camoucat-158.0-lin.x86_64.zip"
    pre = cm.latest(CAMOUCAT_API, releases_transport(data), prerelease=True)
    assert pre.version == "159.0-beta.54" and pre.sha256 == "d" * 64


def test_latest_arm64(monkeypatch):
    monkeypatch.setattr(cm.platform, "machine", lambda: "aarch64")
    b = cm.latest(API, releases_transport([rel("158.0.1-beta.41")]))
    assert b.asset_name.endswith("lin.arm64.zip") and b.sha256 == "b" * 64


def test_latest_refuses_missing_digest():
    with pytest.raises(cm.MirrorError, match="sha256"):
        cm.latest(API, releases_transport([rel("158.0.1-beta.41", digest=None)]))


def test_latest_without_matching_asset():
    non_browser = {"tag_name": "font-bundle-v2", "name": "Fonts", "assets": [{"name": "fonts.zip", "browser_download_url": "https://github.com/dl/fonts.zip"}]}
    with pytest.raises(cm.MirrorError):
        cm.latest(API, releases_transport([non_browser]))


def build_for(data):
    return cm.MirrorBuild(
        version="158.0.1-beta.41",
        asset_url="https://github.com/dl/x.zip",
        sha256=hashlib.sha256(data).hexdigest(),
        asset_name="x.zip",
    )


def test_install_rejects_mismatch_and_cleans_up(tmp_path):
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=b"tampered"))
    with pytest.raises(cm.MirrorError, match="mismatch"):
        cm.install(build_for(zip_bytes()), tmp_path, transport)
    assert [p.name for p in tmp_path.rglob("*") if p.is_file()] == []


def test_install_layout(tmp_path):
    data = zip_bytes()
    dest = cm.install(build_for(data), tmp_path, httpx.MockTransport(lambda req: httpx.Response(200, content=data)))
    sha8 = hashlib.sha256(data).hexdigest()[:8]
    assert dest == tmp_path / "camoucat" / "browsers" / "official" / f"158.0.1-beta.41-{sha8}"
    assert (dest / "camoufox-bin").stat().st_mode & 0o111
    meta = json.loads((dest / "version.json").read_text())
    assert (meta["version"], meta["build"], meta["prerelease"]) == ("158.0.1", "beta.41", True)
    cfg = json.loads((tmp_path / "camoucat" / "config.json").read_text())
    assert cfg["active_version"] == f"browsers/official/158.0.1-beta.41-{sha8}" and cfg["pinned"] == "158.0.1-beta.41"
    assert [p.name for p in tmp_path.iterdir()] == ["camoucat"]  # no temp zip left behind


def test_install_camoufox_sees_version(tmp_path):
    pytest.importorskip("camoucat.pkgman")
    data = zip_bytes()
    cm.install(build_for(data), tmp_path, httpx.MockTransport(lambda req: httpx.Response(200, content=data)))
    out = subprocess.run(
        [sys.executable, "-c", "from camoucat.pkgman import installed_verstr; print(installed_verstr())"],
        env={**os.environ, "XDG_CACHE_HOME": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert out.stdout.strip().endswith("158.0.1-beta.41"), out.stderr


def updater(tmp_path, *, transport=None, run=None, **kw):
    class Pool:
        def retire(self, backend):
            pass

    return BackendUpdater(
        Settings(backends_dir=str(tmp_path), **kw),
        Pool(),
        is_idle=lambda: True,
        request_restart=lambda: None,
        transport=transport or releases_transport([rel("158.0.1-beta.41")]),
        run=run or (lambda *a, **k: None),
    )


async def test_check_falls_back_to_mirror(tmp_path):
    def handler(req: httpx.Request) -> httpx.Response:
        if "daijro/camoucat" in str(req.url):
            return httpx.Response(404)
        return httpx.Response(200, json=[rel("158.0.1-beta.41")])

    up = updater(tmp_path, transport=httpx.MockTransport(handler))
    assert await up._latest_camoufox() == "158.0.1-beta.41"
    assert up._status("camoufox").latest_via == "mirror"


async def test_check_official_has_no_via(tmp_path):
    def handler(req: httpx.Request) -> httpx.Response:
        if "daijro/camoucat" in str(req.url):
            return httpx.Response(200, json=[{"tag_name": "v159.0-beta.54", "name": "Camoucat v159.0-beta.54", "prerelease": True, "assets": [camoucat_asset("159.0-beta.54")]}])
        return httpx.Response(500)

    up = updater(tmp_path, transport=httpx.MockTransport(handler))
    assert await up._latest_camoufox() == "159.0-beta.54"
    assert up._status("camoufox").latest_via == ""


async def test_check_without_sources_raises_clear_error(tmp_path):
    up = updater(tmp_path, camoucat_releases_url="", camoufox_mirror_url="")
    with pytest.raises(RuntimeError, match="Camoucat releases unavailable"):
        await up._latest_camoufox()


async def test_update_falls_back_to_mirror_install(tmp_path, monkeypatch):
    data = zip_bytes()
    seen = []

    async def run(cmd, *, env, timeout):
        seen.append(cmd[0])
        return 0, "Mozilla Firefox/158"

    def fake_latest(url, transport=None, prerelease=False):
        if "daijro/camoucat" in url:
            raise cm.MirrorError("404")
        return build_for(data)

    def fake_install(build, root, transport=None, **kw):
        (root / "camoucat" / "browsers" / "official" / "158.0.1-beta.41").mkdir(parents=True)
        (root / "camoucat" / "config.json").write_text("{}")

    up = updater(tmp_path, run=run)
    monkeypatch.setattr(cm, "latest", fake_latest)
    monkeypatch.setattr(cm, "install", fake_install)
    st = await up.update("camoufox")
    assert st.state == "pending_restart" and st.latest_via == "mirror" and seen == ["mendarr-worker"]


def test_latest_exact_version():
    data = [rel("156.0.1-beta.36", "camoufox-backup-2"), rel("158.0.1-beta.41", "camoufox-backup-3")]
    assert cm.latest(API, releases_transport(data), version="156.0.1-beta.36").version == "156.0.1-beta.36"
    with pytest.raises(cm.MirrorError, match="157"):
        cm.latest(API, releases_transport(data), version="157.0")


def test_latest_skips_legacy_undigested_releases():
    # Live daijro/camoucat has pre-2025 releases without asset.digest alongside newer digested builds
    old = {"tag_name": "v135.0.1-beta.24", "name": "v135.0.1-beta.24", "prerelease": False, "assets": [{
        "name": f"camoufox-135.0.1-beta.24-lin.{cm._arch()}.zip",
        "browser_download_url": "https://dl.example/old.zip",
    }]}
    new = {"tag_name": "v159.0-beta.54", "name": "v159.0-beta.54", "prerelease": False, "assets": [
        camoucat_asset("159.0-beta.54"),
    ]}
    assert cm.latest(API, releases_transport([new, old])).version == "159.0-beta.54"


def test_install_without_force_pin_leaves_choice_unset(tmp_path):
    data = zip_bytes()
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=data))
    cm.install(build_for(data), tmp_path, transport, force_pin=False)
    assert set(json.loads((tmp_path / "camoucat" / "config.json").read_text())) == {"active_version"}


def test_pinned_version_reads_camoucat_pin_first(tmp_path, monkeypatch):
    pkg = tmp_path / "pkgs" / "camoucat_pin"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("raise RuntimeError('must not be imported')")
    pin = {"tag": "v159.0-beta.54", "version": "159.0", "build": "beta.54"}
    (pkg / "browser-pin.json").write_text(json.dumps(pin))
    monkeypatch.syspath_prepend(str(tmp_path / "pkgs"))
    monkeypatch.delitem(sys.modules, "camoucat_pin", raising=False)
    assert cm.pinned_version() == "159.0-beta.54"


def test_pinned_version_falls_back_to_camoufox(tmp_path, monkeypatch):
    pkg = tmp_path / "pkgs" / "camoufox"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("raise RuntimeError('must not be imported')")
    pin = {"tag": "v156.0.1-beta.36", "version": "156.0.1", "build": "beta.36"}
    (pkg / "browser-pin.json").write_text(json.dumps(pin))
    monkeypatch.syspath_prepend(str(tmp_path / "pkgs"))
    monkeypatch.delitem(sys.modules, "camoufox", raising=False)
    orig_find = cm.importlib.util.find_spec
    monkeypatch.setattr(cm.importlib.util, "find_spec", lambda name: None if name in ("camoucat_pin", "camoucat") else orig_find(name))
    assert cm.pinned_version() == "156.0.1-beta.36"


async def test_update_falls_back_to_camoucat_fetch_when_urls_disabled(tmp_path):
    seen = []

    async def run(cmd, *, env, timeout):
        seen.append(cmd[0])
        if cmd[0] == "camoucat":
            (cm.Path(env["XDG_CACHE_HOME"]) / "camoucat" / "browsers" / "official" / "159.0-beta.54").mkdir(parents=True)
            (cm.Path(env["XDG_CACHE_HOME"]) / "camoucat" / "config.json").write_text("{}")
            return 0, "done"
        return 0, "Mozilla Firefox/159"

    up = updater(tmp_path, camoucat_releases_url="", camoufox_mirror_url="", run=run)
    st = await up.update("camoufox")
    assert st.state == "pending_restart" and st.latest_via == "" and seen == ["camoucat", "mendarr-worker"]


def test_main_with_explicit_url_does_not_import_config(monkeypatch):
    monkeypatch.delitem(sys.modules, "mendarr.config", raising=False)
    # empty URL = mirror off; must be judged without consulting Settings
    assert cm.main(["install", "--url", ""]) == 1
    assert "mendarr.config" not in sys.modules


def test_script_runs_standalone_with_empty_url(tmp_path):
    script = tmp_path / "cfmirror.py"
    script.write_text(open(cm.__file__).read())
    out = subprocess.run(
        [sys.executable, "-I", str(script), "install", "--pinned", "--url", ""],
        capture_output=True, text=True, cwd=tmp_path,
    )
    assert out.returncode == 1
    assert "no Camoufox mirror URL" in out.stderr
