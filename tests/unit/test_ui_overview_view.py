import time

import yaml

from mendarr.api import ui_overview as view
from mendarr.core.stats import DomainRate


def _mend(at, scope, version=2, how="llm"):
    return {"at": at, "scope": scope, "version": version, "how": how, "ref": f"{scope}@v{version}", "incident": None}


def _inc(iid, state, **over):
    return {"id": iid, "state": state, "kind": "challenge", "reason": "r", "attempts": 2, **over}


def test_monogram_and_hue():
    assert view.monogram("www.foo-bar.org") == "FB"
    assert view.monogram("example.com") == "EX"
    assert view.monogram("") == "?"
    assert view.hue("example.com") == view.hue("example.com")
    assert all(0 <= view.hue(d) < 360 for d in ("a.com", "b.org", "_default"))


def test_strip():
    assert view.strip(None) == [0] * 24
    assert view.strip([(0, 0), (3, 0), (3, 1), (1, 1), (1, 3), (0, 1)], hours=6) == [0, 1, 1, 2, 2, 2]


def test_window_label():
    assert view.window_label(43200) == "12 h"
    assert view.window_label(86400) == "1 d"
    assert view.window_label(172800) == "2 d"
    assert view.window_label(129600) == "36 h"
    assert view.window_label(1800) == "30 min"
    assert view.window_label(5400) == "90 min"
    assert view.window_label(0) == "0 min"


def test_mends_by_domain():
    active = {"a.com": "_default@v3", "b.com": "_default@v3", "c.com": "c.com@v2", "d.com": "d.com@v1"}
    site = _mend(10, "c.com", how="auto_promote")
    assert view.mends_by_domain({"c.com": site}, active) == {"c.com": site}
    # the fallback's mend is keyed by its scope, and reaches exactly the domains running that version
    fallback = _mend(20, "_default", version=3, how="agent")
    assert view.mends_by_domain({"_default": fallback, "c.com": site}, active) == {
        "a.com": fallback,
        "b.com": fallback,
        "c.com": site,
    }
    assert view.mends_by_domain({"_default": _mend(20, "_default", version=2)}, active) == {}
    assert view.mends_by_domain({"gone.com": _mend(10, "gone.com")}, active) == {}


def test_domain_state_precedence():
    mend = _mend(1, "a.com")
    assert view.domain_state([_inc(2, "open"), _inc(1, "healing")], mend, True) == "repairing"
    assert view.domain_state([_inc(1, "open")], mend, True) == "failing"
    assert view.domain_state([], mend, True) == "mended"
    assert view.domain_state([], None, True) == "solving"
    assert view.domain_state([], None, False) == "working"


def test_state_label():
    now = 100_000.0
    assert view.state_label("repairing", [_inc(13, "open"), _inc(12, "healing")], None, now) == "Repairing #12"
    assert view.state_label("failing", [_inc(12, "open")], None, now) == "Failing #12"
    assert view.state_label("mended", [], _mend(now - 3 * 3600, "a.com"), now) == "Mended · 3h"
    assert view.state_label("solving", [], None, now) == "Solving now"
    assert view.state_label("working", [], None, now) == "Working"


def test_healer_line():
    assert view.healer_line("failing", [_inc(12, "open")], None, None) == (
        "Incident #12 (challenge) is open, 2 attempts."
    )
    assert "(r)" in view.healer_line("failing", [_inc(12, "open", kind="")], None, None)
    for state in ("manual", "escalated"):
        assert view.healer_line("failing", [_inc(12, state)], None, None) == "Incident #12 needs a manual solve."
    mend = _mend(1, "a.com", how="switch")
    assert view.healer_line("mended", [], mend, None) == "A backend switch promoted a.com@v2."
    assert view.healer_line("working", [], None, DomainRate(3, 1, 0.0)) == (
        "Healthy. 3 of 4 solves passed in the last 24 h."
    )
    assert view.healer_line("solving", [], None, None) == "No solves in the last 24 h."


def test_action():
    assert view.action("failing", [_inc(4, "manual")], "a.com") == ("Run manual solve", "/ui/manual")
    assert view.action("repairing", [_inc(4, "healing")], "a.com") == ("Open incident #4", "/ui/incidents/4")
    assert view.action("mended", [], "_default") == ("Open plugin", "/ui/plugins/_default")


def test_overview_view_model(ui_client):
    st = ui_client.app.state
    empty = ui_client.get("/ui").context
    assert empty["fact"] == "no solves · 24 h" and empty["pick"] is None
    assert empty["failing"] == [] and empty["mended_rows"] == [] and empty["fallback_mend"] is None
    assert empty["mended_label"] == "12 h"

    for domain, ok in (("a-mended.com", True), ("b-plain.com", True), ("c-failing.com", False)):
        st.stats.add(domain, ok)
    st.store.add_mend("_default", st.store.resolve("a-mended.com"), "auto_promote")
    iid = st.store.open_incident("c-failing.com", "broken")
    st.tracker.start("solve", "b-plain.com", "https://b-plain.com/")

    ctx = ui_client.get("/ui").context
    rows = {r["domain"]: r for r in ctx["rows"]}
    assert ctx["fact"] == "66% ok · 24 h"
    assert ctx["pick"] == "c-failing.com"
    assert [r["domain"] for r in ctx["failing"]] == ["c-failing.com"]
    # all three run the fallback; the failing one keeps its failing state
    assert len(ctx["mended_rows"]) == 3 and ctx["fallback_mend"]["ref"] == "_default@v1"
    assert rows["a-mended.com"]["state"] == "mended" and rows["c-failing.com"]["state"] == "failing"
    assert rows["c-failing.com"]["action"] == (f"Open incident #{iid}", f"/ui/incidents/{iid}")
    assert rows["a-mended.com"]["strip"][-1] == 1 and rows["c-failing.com"]["strip"][-1] == 2
    assert len(rows["b-plain.com"]["strip"]) == 24 and rows["b-plain.com"]["tile"] == "BP"


def test_settings_mended_window_and_context(ui_client):
    path = ui_client.app.state.config_file.path
    assert ui_client.get("/ui/settings").context["saved_at"] is None
    form = {
        "csrf": ui_client.csrf,
        "auto_attempts": "2",
        "heal_rounds": "3",
        "heal_windows": "5m",
        "daily_rounds": "12",
        "trace_keep": "20",
        "cross_replay_max": "5",
        "auto_promote_after": "3",
        "agent_wait": "6h",
        "mended_window": "6h",
    }
    r = ui_client.post("/ui/settings/budgets", data=form, follow_redirects=False)
    assert r.status_code == 303
    assert yaml.safe_load(path.read_text())["healer"]["mended_window"] == "6h"
    ctx = ui_client.get("/ui/settings").context
    assert abs(ctx["saved_at"] - time.time()) < 60
    assert ctx["dur"]["mended_window"] == "6h" and ctx["dur"]["defaults"]["mended_window"] == "12h"
    assert ctx["env_vars"]["ui_password"] == "MENDARR_UI_PASSWORD"
    assert ui_client.get("/ui").context["mended_label"] == "6 h"

    bad = ui_client.post("/ui/settings/budgets", data={**form, "auto_attempts": "x"}, follow_redirects=False)
    assert bad.status_code == 400 and bad.context["anchor"] == "budgets"
    bad = ui_client.post("/ui/settings/raw", data={"csrf": ui_client.csrf, "text": "a: ["}, follow_redirects=False)
    assert bad.status_code == 400 and bad.context["anchor"] == "raw"
