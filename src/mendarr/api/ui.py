"""Dashboard: login, overview, cookies. Incidents/plugins/settings live in ui_incidents/ui_plugins/ui_settings."""

import asyncio
import time
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request
from fastapi.responses import RedirectResponse, Response

from mendarr.api import ui_incidents, ui_overview, ui_plugins, ui_settings
from mendarr.api.auth import COOKIE, Auth, require_user, safe_next
from mendarr.api.worker_client import WorkerUnavailable
from mendarr.core.cookies import lifetime_cookie
from mendarr.core.stats import CHECK_MISMATCH
from mendarr.healer.config import refresh_policy
from mendarr.plugins.store import DEFAULT_SCOPE, OPEN_INCIDENTS
from mendarr.web import _pct, render

router = APIRouter(prefix="/ui")
AUTH = [Depends(require_user)]
_FAIL_DELAY_S = 1.0  # slows password guessing; tests set 0


def _auth(request: Request) -> Auth:
    return request.app.state.auth


@router.get("/login")
def login_page(request: Request, next_: str = Query("/ui", alias="next")) -> Response:
    auth = _auth(request)
    target = safe_next(next_)
    if auth.session(request.cookies.get(COOKIE)):
        return RedirectResponse(target, status_code=303)
    return render(request, "login.html", configured=auth.configured, next=target, error="")


@router.post("/login")
async def login(
    request: Request,
    user: str = Form(""),
    password: str = Form(""),
    next_: str = Form("/ui", alias="next"),
) -> Response:
    auth = _auth(request)
    target = safe_next(next_)
    if not auth.configured:
        return render(request, "login.html", status_code=503, configured=False, next=target, error="")
    if not auth.check_password(user, password):
        await asyncio.sleep(_FAIL_DELAY_S)
        return render(
            request, "login.html", status_code=401, configured=True, next=target, error="Wrong user or password"
        )
    resp = RedirectResponse(target, status_code=303)
    resp.set_cookie(
        COOKIE,
        auth.issue(),
        max_age=int(auth.ttl_s),
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path="/",
    )
    return resp


@router.post("/logout", dependencies=AUTH)
def logout() -> Response:
    resp = RedirectResponse("/ui/login", status_code=303)
    resp.delete_cookie(COOKIE, path="/")
    return resp


@router.get("", dependencies=AUTH)
def overview(request: Request, all_: bool = Query(False, alias="all")) -> Response:
    st = request.app.state
    now = time.time()
    cfg = st.config_file.get()
    hide_days = cfg.ui.hide_unused_days
    day, week = st.stats.summary(now - 86400), st.stats.summary(now - 7 * 86400)
    cookies = st.cache.entries()
    incidents = [i for i in st.store.incidents() if i["state"] in OPEN_INCIDENTS]
    scopes = {p.scope for p in st.store.list() if p.scope != DEFAULT_SCOPE}
    last = st.stats.last()
    mismatch = st.stats.counters(CHECK_MISMATCH)
    # domains that never showed a challenge have no solve stats; the last-outcome table keeps them listed
    quiet_s = max(7, hide_days) * 86400
    quiet = {d for d, (outcome, at) in last.items() if outcome == "no_challenge" and at >= now - quiet_s}
    domains = sorted(set(week) | {c.domain for c in cookies} | scopes | {i["domain"] for i in incidents} | quiet)
    active_items = st.tracker.items() if hasattr(st, "tracker") and st.tracker else []
    solving = {item["domain"] for item in active_items}
    plugins = {d: st.store.resolve(d) for d in domains}
    mended_window = cfg.healer.mended_window
    mends = st.store.mends(now - mended_window)
    mended = ui_overview.mends_by_domain(mends, {d: p.ref for d, p in plugins.items()})
    hourly = st.stats.hourly(now - 86400)
    rows = []
    for d in domains:
        plugin = plugins[d]
        open_incidents = [i for i in incidents if i["domain"] == d]
        mend = mended.get(d)
        state = ui_overview.domain_state(open_incidents, mend, d in solving)
        rows.append(
            {
                "domain": d,
                "day": day.get(d),
                "week": week.get(d),
                "plugin": plugin.ref,
                "scope": plugin.scope,
                "fallback": plugin.scope == DEFAULT_SCOPE,
                "cookie_expires": max((c.expires_at for c in cookies if c.domain == d), default=None),
                "incidents": open_incidents,
                "last": last.get(d),
                "mismatch": mismatch.get(d, 0),
                # any request counts: a solve, the last outcome (no_challenge, cache-served) or a cookie cache touch
                "used_at": max(
                    week[d].last_at if d in week else 0.0,
                    last[d][1] if d in last else 0.0,
                    max((c.last_used for c in cookies if c.domain == d), default=0.0),
                ),
                "tile": ui_overview.monogram(d),
                "hue": ui_overview.hue(d),
                "strip": ui_overview.strip(hourly.get(d)),
                "mended": mend,
                "state": state,
                "state_label": ui_overview.state_label(state, open_incidents, mend, now),
                "healer_line": ui_overview.healer_line(state, open_incidents, mend, day.get(d)),
                "action": ui_overview.action(state, open_incidents, plugin.scope),
            }
        )
    domain_total = len(rows)
    hidden = 0
    if hide_days and not all_:
        cutoff = now - hide_days * 86400
        kept = [r for r in rows if r["incidents"] or r["used_at"] >= cutoff]
        hidden, rows = domain_total - len(kept), kept
    day_ok = sum(rate.ok for rate in day.values())
    day_fail = sum(rate.fail for rate in day.values())
    fact = f"{_pct(day_ok, day_fail)} ok · 24 h" if day_ok + day_fail else "no solves · 24 h"
    # needs attention first; the rest stay alphabetical so a poll only moves a row when its state changes
    rows.sort(key=lambda r: r["state"] not in ("failing", "repairing"))
    failing = [r for r in rows if r["state"] in ("failing", "repairing")]
    mended_rows = [r for r in rows if r["mended"]]
    pick = next((r["domain"] for r in failing + mended_rows + rows), None)
    return render(
        request,
        "overview.html",
        active="overview",
        rows=rows,
        domain_total=domain_total,
        hidden=hidden,
        show_all=all_,
        hide_days=hide_days,
        incidents=incidents[:10],
        cookies=len(cookies),
        healer_on=st.settings.healer_enabled and cfg.healer.enabled,
        llm_order=cfg.llm.order,
        now=now,
        active_items=active_items,
        fact=fact,
        failing=failing,
        mended_rows=mended_rows,
        fallback_mend=mends.get(DEFAULT_SCOPE),
        mended_label=ui_overview.window_label(mended_window),
        pick=pick,
    )


@router.get("/active", dependencies=AUTH)
def active_solves(request: Request) -> Response:
    """Active in-progress automated solves and healer operations, polled by htmx."""
    st = request.app.state
    active_items = st.tracker.items() if hasattr(st, "tracker") and st.tracker else []
    return render(request, "_active_solves.html", active_items=active_items)


@router.get("/egress", dependencies=AUTH)
async def egress_card(request: Request) -> Response:
    """Overview card, loaded by htmx so a slow egress lookup never delays the page."""
    try:
        info = await request.app.state.worker.egress()
        ip, proxy, country, stale, checked_at = info.ip, info.proxy, info.country, info.stale, info.checked_at
    except (WorkerUnavailable, TimeoutError):
        ip, proxy, country, stale, checked_at = "worker unavailable", None, None, False, 0
    return render(request, "_egress.html", ip=ip, proxy=proxy, country=country, stale=stale, checked_at=checked_at)


@router.get("/updates", dependencies=AUTH)
async def updates_card(request: Request) -> Response:
    """Sidebar card, loaded by htmx. Reads stored state only; never asks GitHub."""
    view = await request.app.state.updates.view()
    return render(request, "_updates.html", u=view)


@router.get("/cookies", dependencies=AUTH)
def cookies_page(request: Request) -> Response:
    st = request.app.state
    now = time.time()
    interval_s, _ = refresh_policy(st.settings, st.config_file.get())
    rows = []
    for e in st.cache.entries():
        lifetime = lifetime_cookie(e)
        rows.append(
            {
                "entry": e,
                "cookies": [
                    {
                        "name": c.name,
                        "expires": c.expires if c.expires > 0 else None,
                        "session": c.expires <= 0,
                        "expired": 0 < c.expires <= now,
                        "sets_lifetime": c.name == lifetime,
                    }
                    for c in e.cookies
                ],
                "check_at": e.last_check_at or None,
                "check_result": e.last_check_result,
            }
        )
    # every domain is checked in the refresher's next round; without a running refresher, estimate from the policy
    next_at = {}
    if interval_s > 0:
        round_at = getattr(getattr(request.app.state, "refresher", None), "next_at", None)
        for r in rows:
            e = r["entry"]
            next_at[e.domain] = round_at or max(now, (e.last_check_at or now) + interval_s)
    return render(
        request, "cookies.html", active="cookies", rows=rows, entries=[r["entry"] for r in rows], now=now,
        refresh_on=interval_s > 0, next_at=next_at,
    )


@router.post("/cookies/purge", dependencies=AUTH)
def cookies_purge(request: Request, domain: str = Form("")) -> Response:
    n = request.app.state.cache.purge(domain or None)
    msg = f"Purged {n} cookie entr{'y' if n == 1 else 'ies'} for {domain or 'all domains'}"
    return RedirectResponse(f"/ui/cookies?ok={quote(msg)}", status_code=303)


router.include_router(ui_incidents.router)
router.include_router(ui_plugins.router)
router.include_router(ui_settings.router)
