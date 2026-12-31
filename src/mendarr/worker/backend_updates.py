"""Worker-side management of browser backend builds (obscura, Camoufox, patchright Chromium).
Managed builds live under `settings.backends_dir/<name>/versions/` with a `current` symlink; optional BYOB
mounts live under `settings.backends_dir/<name>/custom/`."""

import asyncio
import contextlib
import functools
import hashlib
import importlib.metadata
import json
import logging
import os
import platform
import shutil
import socket
import tarfile
import time
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

import httpx

from mendarr.config import Settings
from mendarr.worker import camoufox_mirror, integrity
from mendarr.healer.config import MIN_UPDATE_S, parse_duration
from mendarr.rpc import BackendsState, BackendStatus
from mendarr.worker.slots import SlotPool

log = logging.getLogger("mendarr.worker.backend_updates")

OBSCURA_ASSET = "obscura-x86_64-linux.tar.gz"
OBSCURA_DOWNLOAD_PREFIX = "https://github.com/h4ckf0r0day/obscura/releases/download/"
OBSCURA_VERSION_FILE = Path("/usr/local/share/mendarr/obscura.version")  # written by the image build
MAX_DOWNLOAD = 200 * 1024 * 1024
MAX_CFT_DOWNLOAD = 500 * 1024 * 1024
# Chrome for Testing publishes no checksums: HTTPS from Google's own bucket is what an archive is trusted on
CFT_DOWNLOAD_PREFIX = "https://storage.googleapis.com/chrome-for-testing-public/"
AUTO_FIRST_DELAY_S = 600.0
UPDATABLE = ("obscura", "camoufox", "patchright")
Source = Literal["custom", "updated", "built-in", "missing"]

Runner = Callable[..., Awaitable[tuple[int, str]]]


async def _run_subprocess(cmd: list[str], *, env: dict[str, str], timeout: float) -> tuple[int, str]:
    """Run `cmd`, returning (exit code, tail of the combined output); killed after `timeout` seconds."""
    proc = await asyncio.create_subprocess_exec(
        *cmd, env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, f"timed out after {timeout:.0f}s"
    return proc.returncode or 0, out.decode(errors="replace")[-2000:]


def _link_target(link: Path) -> Path | None:
    """The resolved directory a `current` link points at, None when missing or broken."""
    try:
        target = link.resolve(strict=True)
    except OSError:
        return None
    return target if target.is_dir() else None


def obscura_custom(settings: Settings) -> Path | None:
    """Custom BYOB obscura binary (`<dir>/obscura/custom/obscura`), if present and executable."""
    if not settings.backends_dir:
        return None
    binary = Path(settings.backends_dir) / "obscura" / "custom" / "obscura"
    return binary if binary.is_file() and os.access(binary, os.X_OK) else None


def _camoufox_install_dir(root: Path) -> Path | None:
    """Return the camoucat/camoufox install dir under a cache root, if it has the multiversion layout."""
    for name in ("camoucat", "camoufox"):
        install = root / name
        if (install / "config.json").is_file() and (install / "browsers").is_dir():
            return install
    return None


def camoufox_custom(settings: Settings) -> Path | None:
    """Custom BYOB Camoufox/Camoucat cache root (`<dir>/camoufox/custom`), if it has the multiversion layout."""
    if not settings.backends_dir:
        return None
    root = Path(settings.backends_dir) / "camoufox" / "custom"
    return root if _camoufox_install_dir(root) is not None else None


def _cft_platform() -> str:
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "linux64"
    if machine in ("aarch64", "arm64"):
        return "linux-arm64"
    raise RuntimeError(f"no Chrome for Testing build for architecture {machine}")


def patchright_pinned() -> str:
    """The Chromium version the installed patchright driver was built for (its browsers.json), "" = unknown."""
    try:
        import patchright

        data = json.loads((Path(patchright.__file__).parent / "driver" / "package" / "browsers.json").read_text())
        return next(str(b.get("browserVersion") or "") for b in data["browsers"] if b.get("name") == "chromium")
    except Exception:
        return ""


def _major(version: str) -> str:
    return version.split(".", 1)[0]


def patchright_executable(root: Path) -> Path | None:
    """Executable chrome binary for a patchright root (either the binary itself or a browsers dir)."""
    if root.is_file() and os.access(root, os.X_OK):
        return root
    if not root.is_dir():
        return None
    for pattern in ("chromium-*/chrome-linux*/chrome", "chrome-linux*/chrome"):
        for candidate in sorted(root.glob(pattern), reverse=True):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    return None


def patchright_custom(settings: Settings) -> Path | None:
    """Custom BYOB Chromium path (`<dir>/patchright/custom/chrome` or dir with `chromium-*/chrome-linux*/chrome`)."""
    if not settings.backends_dir:
        return None
    custom = Path(settings.backends_dir) / "patchright" / "custom"
    direct = custom / "chrome"
    if direct.is_file() and os.access(direct, os.X_OK):
        return direct
    if custom.is_dir() and patchright_executable(custom) is not None:
        return custom
    return None


def patchright_overlay(settings: Settings) -> Path | None:
    """Executable path in the managed patchright Chromium build (`<dir>/patchright/current`), None if missing/bad.
    The build is verified against its manifest once per process (and per build)."""
    if not settings.backends_dir:
        return None
    root = _link_target(Path(settings.backends_dir) / "patchright" / "current")
    if root is None:
        return None
    key = str(root)
    if key not in integrity._CHECKED:
        bad = integrity.verify_manifest(root)
        integrity._CHECKED[key] = bad is None
        if bad is None:
            integrity.FAILED.pop("patchright", None)
        else:
            integrity.fail("patchright", bad)
    return patchright_executable(root) if integrity._CHECKED[key] else None


# caches the browser writes under XDG_CACHE_HOME at run time (Mesa: mesa_shader_cache/ and mesa_shader_cache_db/)
CAMOUFOX_CACHE_PREFIXES = ("camoucat/fontconfig/", "camoufox/fontconfig/", "camoucore/", "fontconfig/", "mesa_shader_cache")


def camoufox_overlay(settings: Settings) -> Path | None:
    """The managed Camoufox cache root (`<dir>/camoufox/current`, an XDG cache root), None = missing/built-in.
    The build is verified against its manifest once per process (and per build).
    Callers check `camoufox_custom(settings) or camoufox_overlay(settings)`."""
    if not settings.backends_dir:
        return None
    root = _link_target(Path(settings.backends_dir) / "camoufox" / "current")
    if root is None:
        return None
    # camoucat/camoufox multiversion layout: config.json next to browsers/ in INSTALL_DIR
    if _camoufox_install_dir(root) is None:
        return None
    key = str(root)
    if key not in integrity._CHECKED:
        bad = integrity.verify_manifest(root, no_extra_exec=True, ignore_prefixes=CAMOUFOX_CACHE_PREFIXES)
        integrity._CHECKED[key] = bad is None
        if bad is None:
            integrity.FAILED.pop("camoufox", None)
        else:
            integrity.fail("camoufox", bad)
    return root if integrity._CHECKED[key] else None


def _switch(link: Path, target_name: str) -> None:
    """Point `link` at versions/<name> atomically."""
    tmp = link.with_name(link.name + ".tmp")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    tmp.symlink_to(Path("versions") / target_name)
    os.replace(tmp, link)


def _prune(base: Path, keep: set[str]) -> None:
    versions = base / "versions"
    for d in versions.iterdir() if versions.is_dir() else ():
        if d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)


def _previous(base: Path) -> str | None:
    """The newest installed version that isn't the active one."""
    current = _link_target(base / "current")
    versions = base / "versions"
    others = [d for d in versions.iterdir() if d.is_dir() and d != current] if versions.is_dir() else []
    return max(others, key=lambda d: d.stat().st_mtime).name if others else None


def _short(e: BaseException) -> str:
    text = str(e).strip() or type(e).__name__
    return text.splitlines()[0][:200]


class BackendUpdater:
    def __init__(
        self,
        settings: Settings,
        pool: SlotPool,
        *,
        is_idle: Callable[[], bool],
        request_restart: Callable[[], None],
        transport: httpx.AsyncBaseTransport | None = None,
        run: Runner = _run_subprocess,
    ) -> None:
        self._settings = settings
        self._pool = pool
        self._is_idle = is_idle
        self._request_restart = request_restart
        self._transport = transport
        self._run = run
        self._base = Path(settings.backends_dir) if settings.backends_dir else None
        self._locks = {n: asyncio.Lock() for n in UPDATABLE}
        self._info: dict[str, dict] = {
            n: {"state": "idle", "error": "", "latest": "", "via": "", "checked_at": 0.0, "phase": "", "done": 0, "total": 0}
            for n in UPDATABLE
        }
        self._update_tasks: dict[str, asyncio.Task] = {}  # background updates
        self._camoufox_installed = ""
        self._asset: dict[str, str] = {}  # obscura: url / digest of the last check
        self._task: asyncio.Task | None = None
        self._bootstrap_task: asyncio.Task | None = None

    # -- status ------------------------------------------------------------------------------------------

    def _obscura_installed(self) -> tuple[str, Source]:
        """(version in use, source)."""
        if obscura_custom(self._settings) is not None:
            return "custom", "custom"
        if self._base is not None and "obscura" not in integrity.FAILED:
            cur = _link_target(self._base / "obscura" / "current")
            if cur is not None and (cur / "obscura").is_file():
                ver = ""
                with contextlib.suppress(OSError):
                    ver = (cur / "VERSION").read_text().strip()
                return ver, "updated"
        with contextlib.suppress(OSError):
            ver = OBSCURA_VERSION_FILE.read_text().strip()
            if ver:
                return ver, "built-in"
        if shutil.which("obscura"):
            return "built-in", "built-in"
        return "", "missing"

    def _camoufox_installed_status(self) -> tuple[str, Source]:
        """(version in use, source)."""
        if camoufox_custom(self._settings) is not None:
            return self._camoufox_installed or "custom", "custom"
        if camoufox_overlay(self._settings) is not None:
            return self._camoufox_installed, "updated"
        if self._camoufox_installed:
            return self._camoufox_installed, "built-in"
        return "", "missing"

    def _patchright_installed(self) -> tuple[str, Source]:
        """(version in use, source)."""
        if patchright_custom(self._settings) is not None:
            return "custom", "custom"
        pkg_ver = patchright_pinned()  # a Chromium version, comparable with `latest`
        if not pkg_ver:
            with contextlib.suppress(importlib.metadata.PackageNotFoundError):
                pkg_ver = importlib.metadata.version("patchright")
        if self._base is not None and patchright_overlay(self._settings) is not None:
            cur = _link_target(self._base / "patchright" / "current")
            ver = ""
            if cur is not None:
                with contextlib.suppress(OSError):
                    ver = (cur / "VERSION").read_text().strip()
            return ver or pkg_ver, "updated"
        candidates: list[Path] = []
        env_pw = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
        managed_link = (self._base / "patchright" / "current") if self._base is not None else None
        if env_pw:
            p = Path(env_pw)
            if managed_link is None or p != managed_link:
                candidates.append(p)
        candidates.append(Path.home() / ".cache" / "ms-playwright")
        for c in candidates:
            if c.is_dir() and patchright_executable(c) is not None:
                return pkg_ver, "built-in"
        return "", "missing"

    def is_installed(self, name: str) -> bool:
        return self._status(name).source != "missing"

    def _status(self, name: str) -> BackendStatus:
        info = self._info[name]
        if name == "obscura":
            installed, source = self._obscura_installed()
            component = "binary"
        elif name == "camoufox":
            installed, source = self._camoufox_installed_status()
            component = "browser build"
        else:
            installed, source = self._patchright_installed()
            component = "Chromium"
        return BackendStatus(
            name=name,
            component=component,
            installed=installed,
            source=source,
            latest=info["latest"],
            latest_via=info["via"],
            checked_at=info["checked_at"],
            state=info["state"],
            error=info["error"] or integrity.FAILED.get(name, ""),
            updatable=self._base is not None and source != "custom",
            can_revert=source == "updated",
            phase=info["phase"],
            progress=min(info["done"] / info["total"], 1.0) if info["total"] else None,
            done_bytes=info["done"],
            total_bytes=info["total"],
        )

    def _progress(self, name: str, phase: str, done: int = 0, total: int = 0) -> None:
        """Record where an update is (also called from the install threads)."""
        self._info[name].update(phase=phase, done=done, total=total)

    def state(self) -> BackendsState:
        s = self._settings
        interval = max(parse_duration(s.backend_update_interval), MIN_UPDATE_S) if s.backend_auto_update else 0.0
        return BackendsState(
            auto_update=s.backend_auto_update,
            interval_s=interval,
            backends=[self._status(n) for n in ("obscura", "camoufox", "patchright")],
        )

    async def refresh_installed(self) -> None:
        """Read the active Camoufox build (camoufox internals, in a thread); never raises."""
        def read() -> str:
            try:
                from camoucat.pkgman import installed_verstr
            except ModuleNotFoundError:
                from camoufox.pkgman import installed_verstr

            return installed_verstr()

        try:
            self._camoufox_installed = await asyncio.to_thread(read)
        except Exception as e:
            log.info("camoufox: installed version unknown: %s", _short(e))
            self._camoufox_installed = ""

    def _newer(self, name: str) -> bool:
        st = self._status(name)
        return bool(st.latest) and st.latest != st.installed

    # -- check -------------------------------------------------------------------------------------------

    async def check(self, prereleases: dict[str, bool] | None = None) -> BackendsState:
        await self.refresh_installed()
        for name in UPDATABLE:
            info = self._info[name]
            if info["state"] in ("updating", "pending_restart") or self._locks[name].locked():
                continue
            pre = (
                prereleases.get(name, self._settings.backend_prereleases)
                if prereleases is not None
                else self._settings.backend_prereleases
            )
            info["state"] = "checking"
            try:
                if name == "obscura":
                    info["latest"] = await self._latest_obscura(prerelease=pre)
                elif name == "camoufox":
                    info["latest"] = await self._latest_camoufox(prerelease=pre)
                else:
                    info["latest"] = await self._latest_patchright(prerelease=pre)
                if info["state"] == "checking":  # an update may have started meanwhile
                    info["error"], info["state"] = "", "idle"
            except Exception as e:
                if info["state"] == "checking":
                    info["error"], info["state"] = f"check failed: {_short(e)}", "failed"
            info["checked_at"] = time.time()
        return self.state()

    async def _latest_obscura(self, prerelease: bool = False) -> str:
        url = self._settings.obscura_releases_url
        async with httpx.AsyncClient(transport=self._transport, timeout=15.0, follow_redirects=True) as client:
            if prerelease:
                list_url = url[: -len("/releases/latest")] + "/releases" if url.endswith("/releases/latest") else url
                resp = await client.get(
                    list_url, params={"per_page": 20}, headers={"Accept": "application/vnd.github+json"}
                )
                resp.raise_for_status()
                releases = resp.json()
                data = None
                for rel in releases if isinstance(releases, list) else []:
                    if rel.get("draft"):
                        continue
                    if any(a.get("name") == OBSCURA_ASSET for a in rel.get("assets") or []):
                        data = rel
                        break
                if data is None:
                    raise RuntimeError(f"no {OBSCURA_ASSET} in recent releases")
            else:
                resp = await client.get(url, headers={"Accept": "application/vnd.github+json"})
                resp.raise_for_status()
                data = resp.json()
        tag = str(data.get("tag_name") or "")
        asset = next((a for a in data.get("assets") or [] if a.get("name") == OBSCURA_ASSET), None)
        if not tag or asset is None:
            raise RuntimeError(f"no {OBSCURA_ASSET} in the latest release")
        self._asset = {
            "tag": tag,
            "url": str(asset.get("browser_download_url") or ""),
            "digest": str(asset.get("digest") or ""),
        }
        return tag

    async def _latest_camoufox(self, prerelease: bool = False) -> str:
        def read() -> str:
            info = self._info["camoufox"]
            errors: list[str] = []
            primary = self._settings.camoucat_releases_url
            if primary:
                try:
                    version = camoufox_mirror.latest(
                        primary, self._transport, prerelease=prerelease  # type: ignore[arg-type]
                    ).version
                except Exception as e:
                    log.info("camoucat releases check failed: %s", _short(e))
                    errors.append(f"official: {_short(e)}")
                else:
                    info["via"] = ""
                    return version
            mirror = self._settings.camoufox_mirror_url
            if mirror:
                try:
                    version = camoufox_mirror.latest(
                        mirror, self._transport, prerelease=prerelease  # type: ignore[arg-type]
                    ).version
                except Exception as e:
                    log.info("camoufox mirror check failed: %s", _short(e))
                    errors.append(f"mirror: {_short(e)}")
                else:
                    info["via"] = "mirror"
                    return version
            detail = "; ".join(errors) if errors else "no Camoucat or mirror releases URL configured"
            raise RuntimeError(f"Camoucat releases unavailable ({detail})")

        return await asyncio.to_thread(read)

    async def _latest_cft(self, prerelease: bool = False) -> tuple[str, str]:
        url = self._settings.chrome_for_testing_url
        plat = _cft_platform()
        channel = "Beta" if prerelease else "Stable"
        async with httpx.AsyncClient(transport=self._transport, timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(url)
            resp.raise_for_status()
            data = resp.json()
        channels = data.get("channels") if isinstance(data, dict) else None
        ch = channels.get(channel) if isinstance(channels, dict) else None
        if not isinstance(ch, dict):
            raise RuntimeError(f"Chrome for Testing channel {channel} missing")
        version = str(ch.get("version") or "")
        downloads = (ch.get("downloads") or {}).get("chrome") or []
        entry = next((d for d in downloads if isinstance(d, dict) and d.get("platform") == plat), None)
        dl_url = str(entry.get("url") or "") if entry else ""
        if not version or not dl_url:
            raise RuntimeError(f"no Chrome for Testing {channel} build for {plat}")
        if not dl_url.startswith(CFT_DOWNLOAD_PREFIX):
            raise RuntimeError("refusing a Chrome for Testing download outside Google's chrome-for-testing-public bucket")
        return version, dl_url

    async def _cft_for_patchright(self, prerelease: bool) -> tuple[str, str] | None:
        """The Chrome for Testing build to install, or None = use the build patchright pins (`patchright install`).
        Without pre-releases only a Stable build of the pinned major version qualifies: a newer major can speak a
        protocol the patchright driver doesn't know yet."""
        if not self._settings.chrome_for_testing_url:
            return None
        try:
            version, dl_url = await self._latest_cft(prerelease=prerelease)
        except Exception as e:
            log.info("Chrome for Testing check failed: %s", _short(e))
            return None
        pinned = patchright_pinned()
        if not prerelease and pinned and _major(version) != _major(pinned):
            log.info("Chrome for Testing %s is not patchright's Chromium %s line; keeping the pinned build", version, pinned)
            return None
        return version, dl_url

    async def _latest_patchright(self, prerelease: bool = False) -> str:
        cft = await self._cft_for_patchright(prerelease)
        if cft is not None:
            return cft[0]
        if pinned := patchright_pinned():
            return pinned
        try:
            return importlib.metadata.version("patchright")
        except importlib.metadata.PackageNotFoundError as e:
            raise RuntimeError("patchright package is not installed") from e

    # -- update / revert ---------------------------------------------------------------------------------

    def start_update(self, name: str, prerelease: bool | None = None) -> BackendStatus:
        """Run `update` as a background task and return the status at once."""
        if name not in UPDATABLE or self._base is None:
            raise KeyError(name)
        info = self._info[name]
        task = self._update_tasks.get(name)
        running = self._locks[name].locked() or (task is not None and not task.done())
        if not running and info["state"] != "pending_restart":
            info["state"], info["error"] = "updating", ""  # before the task's first step, so callers see it
            self._update_tasks[name] = asyncio.create_task(self.update(name, prerelease=prerelease))
        return self._status(name)

    async def update(self, name: str, prerelease: bool | None = None) -> BackendStatus:
        if name not in UPDATABLE or self._base is None:
            raise KeyError(name)
        lock = self._locks[name]
        if lock.locked():
            return self._status(name)
        async with lock:
            info = self._info[name]
            if info["state"] == "pending_restart":
                return self._status(name)
            info["state"], info["error"] = "updating", ""
            try:
                if name == "obscura":
                    await self._update_obscura(prerelease=prerelease)
                    info["state"] = "idle"
                elif name == "camoufox":
                    await self._update_camoufox(prerelease=prerelease)
                    info["state"] = "pending_restart"
                else:
                    await self._update_patchright(prerelease=prerelease)
                    info["state"] = "idle"
            except Exception as e:
                info["state"], info["error"] = "failed", _short(e)
                log.warning("%s update failed: %s", name, info["error"])
            else:
                if name == "obscura":
                    log.info("obscura updated to %s", self._obscura_installed()[0])
                elif name == "patchright":
                    log.info("patchright Chromium updated to %s", self._patchright_installed()[0])
                else:
                    log.info("camoufox build downloaded; the worker restarts to load it")
                    self._request_restart()
            finally:
                self._progress(name, "")
        return self._status(name)

    async def _update_obscura(self, prerelease: bool | None = None) -> None:
        assert self._base is not None
        if prerelease is not None or not self._asset:
            pre = self._settings.backend_prereleases if prerelease is None else prerelease
            await self._latest_obscura(prerelease=pre)
        tag, url, digest = self._asset["tag"], self._asset["url"], self._asset["digest"]
        if not url.startswith(OBSCURA_DOWNLOAD_PREFIX):
            raise RuntimeError("refusing a download URL outside the obscura GitHub releases")
        if "/" in tag or tag.startswith("."):
            raise RuntimeError("unexpected release tag")
        base = self._base / "obscura"
        staging = base / f"staging-{os.getpid()}-{int(time.time())}"
        staging.mkdir(parents=True)
        try:
            archive = staging / "a.tar.gz"
            await self._download("obscura", url, archive, digest)
            self._progress("obscura", "extracting")
            self._extract(archive, staging)
            archive.unlink()
            self._progress("obscura", "smoke test")
            await self._smoke_obscura(staging / "obscura")
            self._progress("obscura", "installing")
            (staging / "VERSION").write_text(tag + "\n")
            integrity.write_manifest(staging, tag, only=["obscura"])
            versions = base / "versions"
            versions.mkdir(exist_ok=True)
            old = _link_target(base / "current")
            dest = versions / tag
            if dest.exists():
                shutil.rmtree(dest)
            os.rename(staging, dest)
            _switch(base / "current", tag)
            _prune(base, {tag} | ({old.name} if old is not None else set()))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        self._pool.retire("obscura")

    async def _download(self, name: str, url: str, dest: Path, digest: str, *, max_bytes: int = MAX_DOWNLOAD) -> None:
        h = hashlib.sha256()
        size = 0
        async with httpx.AsyncClient(transport=self._transport, timeout=60.0, follow_redirects=True) as client:
            async with client.stream("GET", url) as resp:
                resp.raise_for_status()
                if resp.url.scheme != "https":
                    raise RuntimeError("download left https")
                length = resp.headers.get("content-length", "")
                # a compressed transfer's length doesn't count the bytes written here
                total = int(length) if length.isdigit() and "content-encoding" not in resp.headers else 0
                self._progress(name, "downloading", 0, total)
                with dest.open("wb") as f:
                    async for chunk in resp.aiter_bytes():
                        size += len(chunk)
                        if size > max_bytes:
                            raise RuntimeError(f"download is larger than {max_bytes // (1024 * 1024)} MB")
                        h.update(chunk)
                        f.write(chunk)
                        self._progress(name, "downloading", size, total)
        if digest.startswith("sha256:") and h.hexdigest() != digest[7:].lower():
            raise RuntimeError("sha256 of the download does not match the release's digest")

    @staticmethod
    def _extract_zip(archive: Path, staging: Path) -> None:
        exec_names = {"chrome", "chrome_sandbox", "chrome_crashpad_handler"}
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                target = Path(zf.extract(info, staging))
                if target.is_file():
                    mode = (info.external_attr >> 16) & 0o777
                    if mode:
                        target.chmod(mode)
                    if target.name in exec_names:
                        target.chmod(0o755)

    @staticmethod
    def _extract(archive: Path, staging: Path) -> None:
        with tarfile.open(archive) as tf:
            member = next((m for m in tf.getmembers() if m.isfile() and Path(m.name).name == "obscura"), None)
            if member is None:
                raise RuntimeError("no obscura binary in the archive")
            src = tf.extractfile(member)
            assert src is not None
            with src, (staging / "obscura").open("wb") as out:
                shutil.copyfileobj(src, out)
        (staging / "obscura").chmod(0o755)

    async def _smoke_obscura(self, binary: Path) -> None:
        """Start the new binary on a free port and wait for its CDP endpoint."""
        from mendarr.worker.backends import obscura

        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        proc = await asyncio.create_subprocess_exec(
            str(binary),
            "serve",
            "--port",
            str(port),
            "--stealth",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await obscura._wait_for_cdp(f"ws://127.0.0.1:{port}/devtools/browser", timeout=15.0)
        except Exception as e:
            raise RuntimeError(f"the new obscura did not start: {_short(e)}") from None
        finally:
            await obscura._terminate_process(proc)

    async def _update_camoufox(self, prerelease: bool | None = None) -> None:
        assert self._base is not None
        pre = self._settings.backend_prereleases if prerelease is None else prerelease
        base = self._base / "camoufox"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        staging = base / f"staging-{stamp}"
        staging.mkdir(parents=True)
        try:
            env = {**os.environ, "XDG_CACHE_HOME": str(staging)}
            report = functools.partial(self._progress, "camoufox")
            installed = False
            errors: list[str] = []
            for label, via, url in (
                ("camoucat", "", self._settings.camoucat_releases_url),
                ("mirror", "mirror", self._settings.camoufox_mirror_url),
            ):
                if not url:
                    continue
                try:
                    build = await asyncio.to_thread(
                        camoufox_mirror.latest, url, self._transport, prerelease=pre  # type: ignore[arg-type]
                    )
                    await asyncio.to_thread(
                        camoufox_mirror.install, build, staging, self._transport, report=report
                    )
                except Exception as e:
                    log.info("%s install failed: %s", label, _short(e))
                    errors.append(f"{label}: {_short(e)}")
                else:
                    self._info["camoufox"]["via"] = via
                    installed = True
                    break
            if not installed:
                self._progress("camoufox", "installing")
                code, out = await self._run(["camoucat", "fetch"], env=env, timeout=900)
                if code != 0 or _camoufox_install_dir(staging) is None:
                    prefix = f"{'; '.join(errors)}; " if errors else ""
                    raise RuntimeError(f"{prefix}camoucat fetch failed: {_tail(out)}")
                self._info["camoufox"]["via"] = ""
            self._progress("camoufox", "smoke test")
            code, out = await self._run(["mendarr-worker", "smoke"], env=env, timeout=180)
            if code != 0 or "Firefox" not in _tail(out):
                raise RuntimeError(f"the new Camoucat build failed its test launch: {_tail(out)}")
            self._progress("camoufox", "verifying")
            await asyncio.to_thread(
                integrity.write_manifest, staging, stamp, ignore_prefixes=CAMOUFOX_CACHE_PREFIXES
            )
            self._progress("camoufox", "installing")
            versions = base / "versions"
            versions.mkdir(exist_ok=True)
            old = _link_target(base / "current")
            dest = versions / stamp
            if dest.exists():
                shutil.rmtree(dest)
            os.rename(staging, dest)
            _switch(base / "current", stamp)
            _prune(base, {stamp} | ({old.name} if old is not None else set()))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    async def _update_patchright(self, prerelease: bool | None = None) -> None:
        assert self._base is not None
        pre = self._settings.backend_prereleases if prerelease is None else prerelease
        base = self._base / "patchright"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        staging = base / f"staging-{stamp}"
        staging.mkdir(parents=True)
        try:
            ver = ""
            cft = await self._cft_for_patchright(pre)
            if cft is not None:
                try:
                    cft_ver, dl_url = cft
                    archive = staging / "chrome.zip"
                    await self._download("patchright", dl_url, archive, "", max_bytes=MAX_CFT_DOWNLOAD)
                    self._progress("patchright", "extracting")
                    await asyncio.to_thread(self._extract_zip, archive, staging)
                    archive.unlink(missing_ok=True)
                    if patchright_executable(staging) is None:
                        raise RuntimeError("no chrome executable in Chrome for Testing archive")
                    ver = cft_ver
                except Exception as e:
                    log.info("Chrome for Testing install failed (%s); falling back to patchright install", _short(e))
                    shutil.rmtree(staging, ignore_errors=True)
                    staging.mkdir(parents=True)
            if not ver:
                env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(staging)}
                self._progress("patchright", "installing")
                code, out = await self._run(["patchright", "install", "chromium"], env=env, timeout=900)
                if code != 0 or patchright_executable(staging) is None:
                    raise RuntimeError(f"patchright install chromium failed: {_tail(out)}")
                ver = patchright_pinned()
                if not ver:
                    try:
                        ver = importlib.metadata.version("patchright")
                    except importlib.metadata.PackageNotFoundError:
                        ver = next((p.name for p in sorted(staging.glob("chromium-*"), reverse=True)), stamp)
            (staging / "VERSION").write_text(ver + "\n")
            self._progress("patchright", "verifying")
            await asyncio.to_thread(integrity.write_manifest, staging, ver)
            self._progress("patchright", "installing")
            versions = base / "versions"
            versions.mkdir(exist_ok=True)
            old = _link_target(base / "current")
            dest = versions / stamp
            if dest.exists():
                shutil.rmtree(dest)
            os.rename(staging, dest)
            _switch(base / "current", stamp)
            _prune(base, {stamp} | ({old.name} if old is not None else set()))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        self._pool.retire("patchright")

    async def revert(self, name: str) -> BackendStatus:
        if name not in UPDATABLE or self._base is None:
            raise KeyError(name)
        async with self._locks[name]:
            base = self._base / name
            prev = _previous(base)
            link = base / "current"
            try:
                if prev is not None:
                    _switch(link, prev)
                else:
                    link.unlink()
            except OSError as e:
                self._info[name]["state"], self._info[name]["error"] = "failed", _short(e)
                return self._status(name)
            self._info[name]["error"] = ""
            if name in ("obscura", "patchright"):
                self._pool.retire(name)
            else:
                self._info[name]["state"] = "pending_restart"
                self._request_restart()
        return self._status(name)

    # -- auto update -------------------------------------------------------------------------------------

    def start(self) -> None:
        if self._settings.backend_auto_update and self._base is not None and self._task is None:
            self._task = asyncio.create_task(self._auto_loop())
        if self._base is not None and self._bootstrap_task is None:
            missing = self._bootstrap_order()
            if missing:
                self._bootstrap_task = asyncio.create_task(self._bootstrap(missing))

    def _bootstrap_order(self) -> list[str]:
        """Missing backends to download at startup: the default first, camoufox (which restarts the worker) last."""
        default = self._settings.default_backend
        rest = sorted((n for n in UPDATABLE if n != default), key=lambda n: n == "camoufox")
        order = ([default] if default in UPDATABLE else []) + rest
        return [n for n in order if not self.is_installed(n)]

    async def _bootstrap(self, names: list[str]) -> None:
        for name in names:
            log.info("backend %s is missing; downloading in background", name)
            st = await self.update(name)
            log.info("bootstrap %s: %s %s", name, st.state, st.error)
            if st.state == "pending_restart":
                return  # the worker restarts now; the next start downloads whatever is still missing

    async def stop(self) -> None:
        for attr in ("_task", "_bootstrap_task"):
            task = getattr(self, attr)
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                setattr(self, attr, None)
        for task in self._update_tasks.values():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._update_tasks.clear()

    async def _auto_loop(self) -> None:
        interval = max(parse_duration(self._settings.backend_update_interval), MIN_UPDATE_S)
        delay = AUTO_FIRST_DELAY_S
        while True:
            await asyncio.sleep(delay)
            delay = interval
            try:
                await self.check()
                for name in UPDATABLE:
                    if self._newer(name) and self._info[name]["state"] in ("idle", "failed"):
                        st = await self.update(name)
                        log.info("auto update %s: %s %s", name, st.state, st.error)
            except Exception:
                log.exception("backend auto update round failed")


def _tail(out: str) -> str:
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    return lines[-1][:200] if lines else ""
