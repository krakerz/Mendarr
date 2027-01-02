"""Settings page: edits the healer YAML (LLM endpoints, budgets, notifications, raw text)."""

import asyncio
import contextlib
import json
import os
import re
import shutil
import threading
from collections.abc import Callable
from pathlib import Path
from urllib.parse import quote

import yaml
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from mendarr.api.auth import require_user
from mendarr.api.worker_client import WorkerRejected, WorkerUnavailable
from mendarr.healer.config import LOCALE_TAG, MIN_UPDATE_S, HealerConfig, HealerTuning, parse, parse_duration, update_policy
from mendarr.plugins.guard import BACKENDS
from mendarr.healer.llm import RESERVED_BODY_KEYS, LlmClient, match_model
from mendarr.healer.notify import TITLES, Notice, Notifier
from mendarr.web import error_page, render, templates

router = APIRouter(dependencies=[Depends(require_user)])

_LOCK = threading.Lock()
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
_SECRET = re.compile(r"^\$\{[A-Za-z_][A-Za-z0-9_]*\}$")
_EVENTS = ("healed", "manual", "rollback", "auto_promoted", "gave_up", "agent_wanted", "update_available")
_CHANNELS = ("discord", "webhook")
_BROKEN = "Fix the file in Raw YAML first"


class _Bad(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _path(request: Request) -> Path:
    return request.app.state.config_file.path


def _load(path: Path) -> tuple[dict, str, str]:
    """(raw mapping, file text, error) — missing file = ({}, "", "")."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, "", ""
    except OSError as e:
        return {}, "", str(e)
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        return {}, text, str(e)
    if not isinstance(data, dict):
        return {}, text, "top level must be a mapping"
    return data, text, ""


def _write(path: Path, data: dict | str) -> str | None:
    """Validate, back up, replace atomically. Returns an error message, None on success."""
    text = data if isinstance(data, str) else yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    try:
        parse(text)
    except (ValueError, yaml.YAMLError) as e:
        return str(e)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return None


def save_yaml(path: Path, mutate: Callable[[dict], None]) -> str | None:
    """Locked load, mutate, validate and write of mendarr.yml. Returns an error message, None on success."""
    with _LOCK:
        raw, _, err = _load(path)
        if err:
            return _BROKEN
        mutate(raw)
        return _write(path, raw)


def _secret_state(v: str | None) -> str:
    if not v:
        return "not set"
    return f"from {v}" if _SECRET.match(v) else "set"


def _fmt_dur(s: float) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n and s % n == 0:
            return f"{int(s // n)}{unit}"
    return f"{int(s)}s" if float(s).is_integer() else str(s)


def _section(raw: dict, key: str) -> dict:
    v = raw.get(key)
    if not isinstance(v, dict):
        v = raw[key] = {}
    return v


def _int(form, key: str, label: str) -> int:
    try:
        return int(str(form.get(key, "")).strip())
    except ValueError:
        raise _Bad(f"{label} must be a whole number") from None


def _flag(form, key: str) -> bool:
    return form.get(key) is not None


_HEALER_DURATIONS = ("poll_s", "llm_wait_s", "give_up_after", "mended_window", "replay_timeout_s", "confirm_interval_s")


def _opt(target: dict, key: str, value: str) -> None:
    value = value.strip()
    if value:
        target[key] = value
    else:
        target.pop(key, None)


def _secret_field(target: dict, form, key: str, clear_key: str) -> None:
    value = str(form.get(key, "")).strip()
    if value:
        target[key] = value
    elif _flag(form, clear_key):
        target.pop(key, None)


def _llm_cache(request: Request) -> dict:
    st = request.app.state
    if getattr(st, "llm_models", None) is None:
        st.llm_models = {}
    return st.llm_models


def _model_match(model: str, models: list[dict]) -> str | None:
    # the healer accepts a partial name (first listed id containing it), so show which id that resolves to
    return match_model(model, [m["id"] for m in models]) if model and models else None


def _model_list(request: Request, name: str) -> list[dict]:
    entry = _llm_cache(request).get(name) or {}
    loaded = set(entry.get("loaded", []))
    return sorted(({"id": i, "loaded": i in loaded} for i in entry.get("ids", [])), key=lambda m: (not m["loaded"], m["id"]))


def _context(request: Request, text: str | None = None, **extra: object) -> dict:
    path = _path(request)
    raw, file_text, file_error = _load(path)
    try:
        cfg = parse(file_text)
    except (ValueError, yaml.YAMLError):
        cfg = HealerConfig()
    st = request.app.state.settings
    llm_raw = raw.get("llm") if isinstance(raw.get("llm"), dict) else {}
    raw_profiles = llm_raw.get("profiles") if isinstance(llm_raw.get("profiles"), dict) else {}
    names = list(raw_profiles) or list(cfg.llm.profiles)
    raw_order = llm_raw.get("order")
    order_names = [str(n) for n in raw_order] if isinstance(raw_order, list) else list(cfg.llm.order)
    profiles = []
    for name in names:
        p = raw_profiles.get(name) if isinstance(raw_profiles.get(name), dict) else {}
        profiles.append(
            {
                "name": name,
                "rank": order_names.index(name) + 1 if name in order_names else None,
                "base_url": p.get("base_url", ""),
                "model": p.get("model", ""),
                "vision": bool(p.get("vision", False)),
                "reasoning_effort": p.get("reasoning_effort") or "",
                "max_tokens": p.get("max_tokens", ""),
                "timeout_s": p.get("timeout_s", ""),
                "extra_body": json.dumps(p["extra_body"]) if isinstance(p.get("extra_body"), dict) and p["extra_body"] else "",
                "secret": _secret_state(p.get("api_key")),
                "models": _model_list(request, name),
                "match": _model_match(p.get("model", ""), _model_list(request, name)),
                "status": (_llm_cache(request).get(name) or {}).get("status"),
            }
        )
    esc_raw = raw.get("escalation") if isinstance(raw.get("escalation"), dict) else {}
    heal_raw = raw.get("healer") if isinstance(raw.get("healer"), dict) else {}
    notify_raw = raw.get("notify") if isinstance(raw.get("notify"), dict) else {}
    cookies_raw = raw.get("cookies") if isinstance(raw.get("cookies"), dict) else {}
    solver_raw = raw.get("solver") if isinstance(raw.get("solver"), dict) else {}
    updates_raw = raw.get("updates") if isinstance(raw.get("updates"), dict) else {}
    ui_raw = raw.get("ui") if isinstance(raw.get("ui"), dict) else {}
    upd_enabled, upd_interval, _ = update_policy(st, cfg)
    windows = esc_raw.get("heal_windows")
    if not isinstance(windows, list):
        windows = [_fmt_dur(w) for w in cfg.escalation.heal_windows]
    dur = {
        "heal_windows": ", ".join(str(w) for w in windows),
        "agent_wait": esc_raw.get("agent_wait", _fmt_dur(cfg.escalation.agent_wait)),
        # only what the file sets: the default is the input's placeholder, so saving the form doesn't pin it
        **{k: heal_raw.get(k, "") for k in _HEALER_DURATIONS},
        "defaults": {k: _fmt_dur(HealerTuning.model_fields[k].default) for k in _HEALER_DURATIONS},
        "notify_timeout": notify_raw.get("timeout_s", _fmt_dur(cfg.notify.timeout_s)),
    }
    return {
        "active": "settings",
        "path": str(path),
        "text": file_text if text is None else text,
        "file_error": file_error,
        "saved_at": path.stat().st_mtime if path.exists() else None,
        "env_vars": {
            "ui_user": "MENDARR_UI_USER",
            "ui_password": "MENDARR_UI_PASSWORD",
            "public_url": "MENDARR_PUBLIC_URL",
            "data_dir": "MENDARR_DATA_DIR",
            "healer_enabled": "MENDARR_HEALER_ENABLED",
        },
        "cfg": cfg,
        "env": {
            "healer_enabled": st.healer_enabled,
            "public_url": st.public_url,
            "data_dir": st.data_dir,
            "ui_user": st.ui_user,
        },
        "profiles": profiles,
        "order": ", ".join(cfg.llm.order if not llm_raw.get("order") else map(str, llm_raw["order"])),
        "dur": dur,
        "secrets": {
            "discord": _secret_state(notify_raw.get("discord_webhook")),
            "webhook": _secret_state(notify_raw.get("webhook_url")),
        },
        "cookies": {
            "refresh_interval": cookies_raw.get("refresh_interval", ""),
            "refresh_idle_days": cookies_raw.get("refresh_idle_days", ""),
            "refresh_timeout": cookies_raw.get("refresh_timeout", ""),
            "env_interval": st.cookie_refresh_interval,
            "env_idle": st.cookie_refresh_idle_days,
        },
        "solver": {
            "default_backend": solver_raw.get("default_backend", ""),
            "backends": BACKENDS,
            "backend_order": solver_raw.get("backend_order") or [],
            "env_backend": st.default_backend,
            "locale": solver_raw.get("locale", ""),
            "webgl": bool(solver_raw.get("webgl", False)),
        },
        "ui": {"hide_unused_days": ui_raw.get("hide_unused_days", ""), "default": cfg.ui.hide_unused_days},
        "updates": {
            "enabled": upd_enabled,
            "interval": updates_raw.get("interval", _fmt_dur(upd_interval)),
            "env_interval": st.update_check_interval,
            "view": request.app.state.updates.snapshot(),
        },
        "backends_view": getattr(request.app.state, "backends_view", None),
        "worker_info": getattr(request.app.state, "worker_info", None),  # GPU row; None = worker not reached yet
        "backend_prereleases": dict(cfg.backends.prereleases),
        "events": _EVENTS,
        "titles": TITLES,
        **extra,
    }


def _page(request: Request, status: int = 200, **extra: object) -> Response:
    return render(request, "settings.html", status_code=status, **_context(request, **extra))


def _saved(message: str, anchor: str) -> Response:
    return RedirectResponse(f"/ui/settings?ok={quote(message)}#{anchor}", status_code=303)


async def _edit(request: Request, mutate: Callable[[dict, object], None], message: str, anchor: str) -> Response:
    form = await request.form()
    path = _path(request)
    try:
        err = save_yaml(path, lambda raw: mutate(raw, form))
        if err:
            raise _Bad(err)
    except _Bad as e:
        if e.status == 404:
            return error_page(request, 404, str(e))
        return _page(request, 400, error=str(e), anchor=anchor)
    return _saved(message, anchor)


@router.get("/settings")
async def settings_page(request: Request) -> Response:
    if getattr(request.app.state, "backends_view", None) is None:
        # local GET, no remote check; an old or unreachable worker leaves the card at "not checked"
        with contextlib.suppress(Exception):  # incl. a fake or old worker without the call
            request.app.state.backends_view = await asyncio.wait_for(request.app.state.worker.backends(), 3.0)
    with contextlib.suppress(Exception):  # fresh on every visit: the renderer appears after patchright's first launch
        request.app.state.worker_info = await asyncio.wait_for(request.app.state.worker.info(), 3.0)
    return _page(request)


@router.post("/settings/llm-order")
async def llm_order(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        order = [s.strip() for s in str(form.get("order", "")).split(",") if s.strip()]
        _section(raw, "llm")["order"] = order

    return await _edit(request, mutate, "Saved the endpoint order", "llm")


@router.post("/settings/llm")
async def llm_add(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        name = str(form.get("name", "")).strip()
        base_url = str(form.get("base_url", "")).strip()
        if not _NAME.match(name):
            raise _Bad("Name: lowercase letters, digits, - and _ (max 32)")
        if not base_url:
            raise _Bad("Base URL is required")
        llm = _section(raw, "llm")
        profiles = llm.get("profiles")
        if not isinstance(profiles, dict):
            profiles = llm["profiles"] = {}
        if name in profiles:
            raise _Bad(f"Endpoint {name} already exists")
        profiles[name] = {"base_url": base_url}
        order = llm.get("order")
        llm["order"] = [*order, name] if isinstance(order, list) else [name]

    return await _edit(request, mutate, "Added the endpoint", "llm")


def _profile(raw: dict, name: str) -> dict:
    llm = raw.get("llm")
    profiles = llm.get("profiles") if isinstance(llm, dict) else None
    if not isinstance(profiles, dict) or not isinstance(profiles.get(name), dict):
        raise _Bad(f"Unknown endpoint {name}", 404)
    return profiles[name]


@router.post("/settings/llm/{name}")
async def llm_save(request: Request, name: str) -> Response:
    def mutate(raw: dict, form) -> None:
        p = _profile(raw, name)
        base_url = str(form.get("base_url", "")).strip()
        if not base_url:
            raise _Bad("Base URL is required")
        p["base_url"] = base_url
        _opt(p, "model", str(form.get("model", "")))
        _opt(p, "reasoning_effort", str(form.get("reasoning_effort", "")))
        _opt(p, "timeout_s", str(form.get("timeout_s", "")))
        if str(form.get("max_tokens", "")).strip():
            p["max_tokens"] = _int(form, "max_tokens", "Max tokens")
        else:
            p.pop("max_tokens", None)
        p["vision"] = _flag(form, "vision")
        _secret_field(p, form, "api_key", "clear_api_key")
        extra = str(form.get("extra_body", "")).strip()
        if not extra:
            p.pop("extra_body", None)
            return
        try:
            obj = json.loads(extra)
        except ValueError as e:
            raise _Bad(f"Extra request JSON: {e}") from e
        if not isinstance(obj, dict):
            raise _Bad('Extra request JSON must be an object, e.g. {"chat_template_kwargs": {"enable_thinking": false}}')
        if reserved := sorted(RESERVED_BODY_KEYS & obj.keys()):
            raise _Bad(f"Extra request JSON can't set {', '.join(reserved)}")
        p["extra_body"] = obj

    old_url = ""

    def remember(raw: dict, form) -> None:
        nonlocal old_url
        old_url = str(_profile(raw, name).get("base_url", ""))
        mutate(raw, form)

    resp = await _edit(request, remember, f"Saved endpoint {name}", "llm")
    if resp.status_code == 303:
        cache = _llm_cache(request)
        _, text, _err = _load(_path(request))
        with contextlib.suppress(Exception):  # a probe must never fail the save
            prof = parse(text).llm.profiles.get(name)
            if prof is not None:
                if prof.base_url != old_url:
                    cache.pop(name, None)
                await _probe_into_cache(request, name, prof)
    return resp


@router.post("/settings/llm/{name}/delete")
async def llm_delete(request: Request, name: str) -> Response:
    def mutate(raw: dict, form) -> None:
        _profile(raw, name)
        llm = raw["llm"]
        del llm["profiles"][name]
        if isinstance(llm.get("order"), list):
            llm["order"] = [n for n in llm["order"] if n != name]

    resp = await _edit(request, mutate, f"Deleted endpoint {name}", "llm")
    if resp.status_code == 303:
        _llm_cache(request).pop(name, None)
    return resp


@router.post("/settings/budgets")
async def budgets(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        esc = _section(raw, "escalation")
        esc["auto_attempts"] = _int(form, "auto_attempts", "Auto attempts")
        esc["heal_rounds"] = _int(form, "heal_rounds", "Heal rounds")
        esc["heal_windows"] = [s.strip() for s in str(form.get("heal_windows", "")).split(",") if s.strip()]
        esc["agent_tier"] = _flag(form, "agent_tier")
        _opt(esc, "agent_wait", str(form.get("agent_wait", "")))
        manual = _section(esc, "manual")
        manual["notify"] = [c for c in form.getlist("manual_notify") if c in _CHANNELS]
        manual["hold_requests"] = _flag(form, "hold_requests")
        healer = _section(raw, "healer")
        healer["enabled"] = _flag(form, "enabled")
        healer["auto_promote"] = _flag(form, "auto_promote")
        for key, label in (
            ("daily_rounds", "Daily rounds"),
            ("trace_keep", "Traces kept"),
            ("cross_replay_max", "Cross-replay max"),
            ("auto_promote_after", "Auto-promote after"),
        ):
            healer[key] = _int(form, key, label)
        for key in _HEALER_DURATIONS:
            _opt(healer, key, str(form.get(key, "")))

    return await _edit(request, mutate, "Saved the budgets", "budgets")


@router.post("/settings/cookies")
async def cookies(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        sec = _section(raw, "cookies")
        _opt(sec, "refresh_interval", str(form.get("refresh_interval", "")))
        _opt(sec, "refresh_timeout", str(form.get("refresh_timeout", "")))
        days = str(form.get("refresh_idle_days", "")).strip()
        if not days:
            sec.pop("refresh_idle_days", None)
            return
        try:
            value = float(days)
        except ValueError:
            raise _Bad("Idle days must be a number") from None
        if value < 0:
            raise _Bad("Idle days must be 0 or more")
        sec["refresh_idle_days"] = value

    return await _edit(request, mutate, "Saved the cookie settings", "cookies")


@router.post("/settings/solver")
async def solver_save(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        sec = _section(raw, "solver")
        value = str(form.get("default_backend", "")).strip()
        if not value:
            sec.pop("default_backend", None)
        elif value not in BACKENDS:
            raise _Bad(f"Default backend must be one of: {', '.join(BACKENDS)}")
        else:
            sec["default_backend"] = value
        order = [v for v in (str(form.get(f"order_{n}", "")).strip() for n in (1, 2, 3)) if v]
        if any(v not in BACKENDS for v in order):
            raise _Bad(f"Backend switch order must use: {', '.join(BACKENDS)}")
        if len(set(order)) != len(order):
            raise _Bad("Backend switch order lists a backend twice")
        if not order or tuple(order) == BACKENDS:
            sec.pop("backend_order", None)
        else:
            sec["backend_order"] = order
        locale = str(form.get("locale", "")).strip()
        if not locale:
            sec.pop("locale", None)
        elif not LOCALE_TAG.match(locale):
            raise _Bad("Browser language must be a tag like en, en-US or zh-Hant-TW")
        else:
            sec["locale"] = locale
        if form.get("webgl"):
            sec["webgl"] = True
        else:
            sec.pop("webgl", None)

    return await _edit(request, mutate, "Saved the solver settings", "solver")


@router.post("/settings/ui")
async def ui_save(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        sec = _section(raw, "ui")
        if not str(form.get("hide_unused_days", "")).strip():
            sec.pop("hide_unused_days", None)  # empty = the default; saving the form doesn't pin it
            if not sec:
                raw.pop("ui", None)  # don't leave an empty `ui: {}` behind in mendarr.yml
            return
        days = _int(form, "hide_unused_days", "Hide unused after")
        if not 0 <= days <= 365:
            raise _Bad("Hide unused after must be 0 to 365 days")
        sec["hide_unused_days"] = days

    return await _edit(request, mutate, "Saved the dashboard settings", "dashboard")


@router.post("/settings/updates")
async def updates_save(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        sec = _section(raw, "updates")
        sec["check"] = _flag(form, "check")
        value = str(form.get("interval", "")).strip()
        if not value:
            sec.pop("interval", None)
            return
        try:
            seconds = parse_duration(value)
        except ValueError as e:
            raise _Bad(str(e)) from None
        if seconds < MIN_UPDATE_S:
            raise _Bad("Check interval must be at least 1h")
        sec["interval"] = value

    return await _edit(request, mutate, "Saved the update settings", "updates")


@router.post("/settings/updates/check")
async def updates_check(request: Request) -> Response:
    checker = request.app.state.updates
    if not checker.snapshot().enabled:
        return RedirectResponse(f"/ui/settings?err={quote('Update checks are switched off')}#updates", status_code=303)
    view = await checker.check_now()
    if view.status == "error":
        return RedirectResponse(f"/ui/settings?err={quote('Update check failed: ' + view.error)}#updates", status_code=303)
    if view.update_available:
        return _saved(f"Mendarr {view.latest} is available", "updates")
    return _saved("Mendarr is up to date", "updates")


def _backend_err(message: str) -> Response:
    return RedirectResponse(f"/ui/settings?err={quote(message)}#backends", status_code=303)


def _worker_error(e: Exception) -> str:
    if isinstance(e, WorkerRejected):
        return e.detail or str(e) or f"worker answered {e.status}"
    if isinstance(e, WorkerUnavailable):  # most often the self-restart after a Camoufox update or revert
        return "the worker is not reachable, it may be restarting; try again in a few seconds"
    return str(e) or type(e).__name__  # TimeoutError has no text


_WORKER_ERRORS = (WorkerUnavailable, TimeoutError)


async def _refresh_backends(request: Request) -> None:
    try:
        request.app.state.backends_view = await request.app.state.worker.backends()
    except _WORKER_ERRORS:
        pass  # keep the last snapshot; the action's own answer is what matters


def _load_config(request: Request) -> HealerConfig:
    _, text, _err = _load(_path(request))
    try:
        return parse(text)
    except (ValueError, yaml.YAMLError):
        return HealerConfig()


@router.get("/settings/backends.json")
async def backends_json(request: Request) -> Response:
    """The Browser backends card's live state, polled by the Settings page."""
    try:
        view = await asyncio.wait_for(request.app.state.worker.backends(), 3.0)
    except _WORKER_ERRORS:  # unreachable, e.g. restarting: answer with what was last seen
        view = getattr(request.app.state, "backends_view", None)
        up = False
    else:
        request.app.state.backends_view = view
        up = True
    backends = [b.model_dump() for b in view.backends] if view else []
    return JSONResponse({"ok": up, "worker": "up" if up else "down", "backends": backends})


@router.post("/settings/backends/prereleases")
async def backends_prereleases_save(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        pre = {b: _flag(form, f"prerelease_{b}") for b in BACKENDS if _flag(form, f"prerelease_{b}")}
        if pre:
            sec = _section(raw, "backends")
            sec["prereleases"] = pre
        else:
            sec = raw.get("backends")
            if isinstance(sec, dict):
                sec.pop("prereleases", None)
                if not sec:
                    raw.pop("backends", None)

    return await _edit(request, mutate, "Saved the backend pre-release settings", "backends")


@router.post("/settings/backends/check")
async def backends_check(request: Request) -> Response:
    cfg = _load_config(request)
    try:
        request.app.state.backends_view = await request.app.state.worker.backends_check(
            prereleases=dict(cfg.backends.prereleases)
        )
    except _WORKER_ERRORS as e:
        return _backend_err(f"Backend check failed: {_worker_error(e)}")
    return _saved("Checked the backends", "backends")


@router.post("/settings/backends/restart")
async def backends_restart(request: Request) -> Response:
    worker = request.app.state.worker
    try:
        result = await worker.backends_restart(force=True)
    except _WORKER_ERRORS as e:
        return _backend_err(f"Restart failed: {_worker_error(e)}")
    request.app.state.backends_view = result
    return _saved(f"Worker restarting: closed {result.closed} open session(s)", "backends")


@router.post("/settings/backends/{name}/update")
async def backends_update(request: Request, name: str) -> Response:
    if name not in BACKENDS:
        return _backend_err(f"Unknown backend: {name}")
    cfg = _load_config(request)
    try:
        status = await request.app.state.worker.backend_update(
            name,
            prerelease=cfg.backends.prereleases.get(name),  # unset: the worker default, as for check
            background=True,
        )
    except _WORKER_ERRORS as e:
        return _backend_err(f"Update of {name} failed: {_worker_error(e)}")
    await _refresh_backends(request)
    if status.state == "failed":
        return _backend_err(f"Update of {name} failed: {status.error or 'unknown error'}")
    if status.state == "updating":
        return _saved(f"Updating {name}…", "backends")
    if status.state == "pending_restart":
        return _saved(
            f"{name} {status.installed or status.latest} downloaded; the worker restarts when no solve, session or manual solve is open",
            "backends",
        )
    return _saved(f"{name} updated to {status.installed or status.latest}", "backends")


@router.post("/settings/backends/{name}/revert")
async def backends_revert(request: Request, name: str) -> Response:
    if name not in BACKENDS:
        return _backend_err(f"Unknown backend: {name}")
    try:
        status = await request.app.state.worker.backend_revert(name)
    except _WORKER_ERRORS as e:
        return _backend_err(f"Revert of {name} failed: {_worker_error(e)}")
    await _refresh_backends(request)
    if status.state == "failed":
        return _backend_err(f"Revert of {name} failed: {status.error or 'unknown error'}")
    return _saved(f"Reverted {name} to {status.installed or 'built-in'}", "backends")


@router.post("/settings/notify")
async def notify_save(request: Request) -> Response:
    def mutate(raw: dict, form) -> None:
        n = _section(raw, "notify")
        _secret_field(n, form, "discord_webhook", "clear_discord")
        _secret_field(n, form, "webhook_url", "clear_webhook")
        _opt(n, "discord_ping", str(form.get("discord_ping", "")))
        chosen = set(form.getlist("events"))
        n["events"] = {e: e in chosen for e in _EVENTS}
        _opt(n, "timeout_s", str(form.get("timeout_s", "")))

    return await _edit(request, mutate, "Saved the notifications", "notify")


@router.post("/settings/raw")
async def raw_save(request: Request, text: str = Form("")) -> Response:
    with _LOCK:
        err = _write(_path(request), text)
    if err:
        return _page(request, 400, error=err, text=text, anchor="raw")
    return _saved("Saved mendarr.yml", "raw")


def _fragment(request: Request, name: str, **ctx: object) -> Response:
    return templates.TemplateResponse(request, name, ctx)


async def _probe_into_cache(request: Request, name: str, prof) -> dict:
    """Probe one profile and store ids, loaded flags and status in the in-memory cache."""
    client = LlmClient(transport=getattr(request.app.state, "llm_transport", None))
    try:
        ep = await client.probe(name, prof)
        states = await client.model_states(prof) if client.last_ids else {}
    finally:
        await client.aclose()
    entry = _llm_cache(request).setdefault(name, {"ids": [], "loaded": []})
    if ep is None:
        status = {"state": "failed", "code": client.last_code, "reason": client.last_error}
    else:
        status = {"state": "ok", "code": client.last_code, "reason": f"model {ep.model}, {len(client.last_ids)} models listed"}
    if client.last_ids:  # a failed probe keeps the previous list
        entry["ids"] = [i for i in client.last_ids if i not in client.embedding_ids]
        entry["loaded"] = [i for i in entry["ids"] if states.get(i)]
    entry["status"] = status
    return status


@router.post("/settings/llm/{name}/check")
async def llm_check(request: Request, name: str) -> Response:
    _, text, _err = _load(_path(request))
    try:
        prof = parse(text).llm.profiles.get(name)
    except (ValueError, yaml.YAMLError):
        prof = None
    if prof is None:
        status = {"state": "failed", "code": "unsaved", "reason": "unknown profile: save it first"}
        return _fragment(request, "_settings_check.html", status=status)
    status = await _probe_into_cache(request, name, prof)
    models = _model_list(request, name)
    p = {"name": name, "model": prof.model, "models": models, "match": _model_match(prof.model, models)}
    return _fragment(request, "_settings_check.html", status=status, oob_model=p)


@router.post("/settings/notify/test")
async def notify_test(request: Request, event: str = Form("healed")) -> Response:
    if event not in TITLES:
        return _fragment(request, "_notify_result.html", lines=[("failed", f"Unknown event {event}")])
    _, text, _err = _load(_path(request))
    try:
        cfg = parse(text)
    except (ValueError, yaml.YAMLError):
        cfg = HealerConfig()
    if not cfg.notify.discord_webhook and not cfg.notify.webhook_url:
        return _fragment(request, "_notify_result.html", lines=[("failed", "No notification channel configured")])
    state = request.app.state
    notifier = Notifier(public_url=state.settings.public_url, transport=getattr(state, "notify_transport", None))
    try:
        res = await notifier.send(cfg.notify, Notice(event, "example.org", "Test notification from the Mendarr dashboard"))
    finally:
        await notifier.aclose()
    if not res:
        lines = [("failed", f"The {event} event is switched off")]
    else:
        lines = [("ok" if ok else "failed", f"{ch}: {'sent' if ok else 'failed'}") for ch, ok in res.items()]
    return _fragment(request, "_notify_result.html", lines=lines)
