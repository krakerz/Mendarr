import itertools

import pytest

from mendarr.plugins.guard import GuardError
from mendarr.plugins.store import PluginStore, RollbackPolicy, StoreError

SRC = 'META = {"backend": "camoufox", "notes": "n"}\n\n\nasync def solve(page, ctx):\n    return None\n'
SRC2 = SRC.replace('"n"', '"second"')
PW = SRC.replace("camoufox", "patchright")
POLICY = RollbackPolicy(min_samples=3, window=5)


@pytest.fixture
def store(tmp_path):
    ticks = itertools.count(1000)
    s = PluginStore.open(tmp_path, policy=POLICY, clock=lambda: float(next(ticks)))
    yield s
    s.close()


def _active(store, scope="x.org"):
    rec = store.active(scope)
    return rec.version if rec else None


def _two(store):
    """x.org v1 active, v2 (child) active."""
    store.promote("x.org", store.submit("x.org", SRC).version)
    return store.promote("x.org", store.submit("x.org", SRC2).version)


def test_seed(store, tmp_path):
    rec = store.active("_default")
    assert (rec.version, rec.author, rec.status) == (1, "builtin", "active")
    assert (tmp_path / "plugins" / "_default" / "v1.py").read_text() == rec.source


def test_reopen_no_duplicates_and_sha_drift(store, tmp_path):
    good = store.get("_default", 1).source
    store._conn.execute("UPDATE plugins SET source='x', sha256='y' WHERE scope='_default'")
    store._conn.commit()
    again = PluginStore.open(tmp_path, policy=POLICY)
    assert len(again.list()) == 1
    assert again.get("_default", 1).source == good
    again.close()


def test_submit(store, tmp_path):
    a = store.submit("x.org", SRC)
    assert (a.version, a.parent, a.status, a.backend, a.notes) == (1, None, "candidate", "camoufox", "n")
    store.promote("x.org", 1)
    b = store.submit("X.org", PW, notes="mine")
    assert (b.version, b.parent, b.backend, b.notes) == (2, 1, "patchright", "mine")
    assert (tmp_path / "plugins" / "x.org" / "v2.py").read_text() == PW
    assert store.submit("y.org", SRC).version == 1


def test_submit_guard_violation_stores_nothing(store):
    with pytest.raises(GuardError):
        store.submit("x.org", "import os\n" + SRC)
    assert store.list("x.org") == []


@pytest.mark.parametrize("scope", ["../x", "a/b", "Ex ample", ""])
def test_invalid_scope(store, scope):
    with pytest.raises(StoreError):
        store.submit(scope, SRC)


def test_builtin_author_reserved(store):
    with pytest.raises(StoreError):
        store.submit("x.org", SRC, author="builtin")


def test_resolve(store):
    assert store.resolve("x.org").ref == "_default@v1"
    store.submit("x.org", SRC)
    assert store.resolve("x.org").ref == "_default@v1"
    store.promote("x.org", 1)
    assert store.resolve("x.org").ref == "x.org@v1"
    assert store.resolve("X.ORG").ref == "x.org@v1"


def test_promote_retires_previous_and_reject(store):
    _two(store)
    assert store.get("x.org", 1).status == "retired"
    with pytest.raises(StoreError):
        store.reject("x.org", 2)
    store.reject("x.org", 1)
    with pytest.raises(StoreError):
        store.promote("x.org", 1)
    with pytest.raises(StoreError):
        store.promote("x.org", 9)


def test_rollback_walks_past_rejected(store):
    store.promote("x.org", store.submit("x.org", SRC).version)
    store.promote("x.org", store.submit("x.org", SRC2).version)
    store.promote("x.org", store.submit("x.org", SRC).version)  # v3, parent 2
    store.reject("x.org", 2)
    assert store.rollback("x.org").version == 1


def test_rollback_without_ancestor(store):
    store.promote("x.org", store.submit("x.org", SRC).version)
    assert store.rollback("x.org") is None
    assert store.resolve("x.org").ref == "_default@v1"
    assert store.retire("x.org") is None


def test_builtin_protected(store):
    with pytest.raises(StoreError):
        store.rollback("_default")
    with pytest.raises(StoreError):
        store.retire("_default")
    with pytest.raises(StoreError):
        store.reject("_default", 1)


def test_record_counters_and_auto_rollback(store):
    _two(store)
    assert store.record("x.org", 2, True) is None
    assert store.get("x.org", 2).ok == 1
    assert store.record("x.org", 2, False) is None
    ev = store.record("x.org", 2, False)  # 1/3 < 0.5
    assert ev and (ev.from_version, ev.to_version, ev.samples) == (2, 1, 3)
    assert _active(store) == 1
    (inc,) = store.incidents()
    assert inc["domain"] == "x.org" and inc["plugin"] == "x.org@v2" and inc["state"] == "open"
    assert inc["id"] == ev.incident_id


def test_no_rollback_when_rate_ok_or_disabled(store, tmp_path):
    _two(store)
    store.record("x.org", 2, False)
    store.record("x.org", 2, True)
    assert store.record("x.org", 2, True) is None
    assert _active(store) == 2
    off = PluginStore.open(tmp_path / "off", policy=RollbackPolicy(enabled=False, min_samples=1))
    off.promote("x.org", off.submit("x.org", SRC).version)
    assert off.record("x.org", 1, False) is None
    off.close()


def test_builtin_never_rolls_back(store):
    for _ in range(10):
        assert store.record("_default", 1, False) is None
    assert _active(store, "_default") == 1


def test_window_trimmed(store):
    store.promote("x.org", store.submit("x.org", SRC).version)
    for _ in range(8):
        store.record("x.org", 1, True)
    assert store._conn.execute("SELECT COUNT(*) FROM plugin_runs").fetchone()[0] == 5


def test_reactivated_version_starts_clean_and_incident_refreshed(store):
    _two(store)
    for _ in range(3):
        ev = store.record("x.org", 2, False)
    assert ev and _active(store) == 1
    assert store.record("x.org", 1, False) is None  # window was cleared
    store.promote("x.org", 2)
    for _ in range(3):
        ev2 = store.record("x.org", 2, False)
    assert ev2 and ev2.incident_id == ev.incident_id
    assert len(store.incidents()) == 1


def test_not_writable_dir(tmp_path):
    f = tmp_path / "f"
    f.write_text("")
    s = PluginStore.open(f, policy=POLICY)
    assert s.resolve("x.org").ref == "_default@v1"
    assert s.submit("x.org", SRC).version == 1
    s.close()
    with pytest.raises(StoreError):
        PluginStore.open(f, strict=True)


def test_delete_scope(store, tmp_path):
    with pytest.raises(StoreError, match="cannot delete _default scope"):
        store.delete_scope("_default")

    store.submit("x.org", SRC)
    store.submit("x.org", SRC2)
    store.record("x.org", 1, True)
    assert (tmp_path / "plugins" / "x.org").is_dir()
    assert (tmp_path / "plugins" / "x.org" / "v1.py").is_file()

    deleted = store.delete_scope("X.ORG")
    assert deleted == 2
    assert store.list("x.org") == []
    assert store._conn.execute("SELECT COUNT(*) FROM plugin_runs WHERE scope='x.org'").fetchone()[0] == 0
    assert not (tmp_path / "plugins" / "x.org").exists()


def test_delete_version(store, tmp_path):
    with pytest.raises(StoreError, match="cannot delete builtin _default@v1"):
        store.delete_version("_default", 1)

    _two(store)  # x.org v1 (retired), v2 (active)
    with pytest.raises(StoreError, match="cannot delete active plugin"):
        store.delete_version("x.org", 2)

    v1_file = tmp_path / "plugins" / "x.org" / "v1.py"
    assert v1_file.is_file()

    store.delete_version("x.org", 1)
    assert [p.version for p in store.list("x.org")] == [2]
    assert not v1_file.exists()

    with pytest.raises(StoreError, match="unknown plugin"):
        store.delete_version("x.org", 99)


def test_clear_closed_incidents_and_delete_incident(store):
    i1 = store.note_failure("a.com", kind="cf_loop", url="http://a.com", trace_id="", plugin="_default@v1")
    i2 = store.note_failure("b.com", kind="cf_loop", url="http://b.com", trace_id="", plugin="_default@v1")
    i3 = store.note_failure("c.com", kind="cf_loop", url="http://c.com", trace_id="", plugin="_default@v1")
    store.add_attempt(i1, tier=1, result="retry_failed")
    store.add_attempt(i2, tier=1, result="passed")
    store.add_attempt(i3, tier=1, result="guard")

    store.update_incident(i1, state="solved")
    store.update_incident(i2, state="gave_up")
    store.update_incident(i3, state="open")

    cleared = store.clear_closed_incidents()
    assert cleared == 2
    assert store.incident(i1) is None
    assert store.incident(i2) is None
    assert store.attempts(i1) == []
    assert store.attempts(i2) == []

    assert store.incident(i3) is not None
    assert len(store.attempts(i3)) == 1

    assert store.delete_incident(i3) is False  # still open
    store.update_incident(i3, state="solved")
    assert store.delete_incident(i3) is True
    assert store.incident(i3) is None
    assert store.attempts(i3) == []


def test_delete_incident_only_when_closed(store):
    iid = store.note_failure("x.org", kind="challenge_loop", url="https://x.org/", trace_id="", plugin="_default@builtin")
    assert store.delete_incident(iid) is False
    assert store.incident(iid) is not None
    store.update_incident(iid, state="gave_up")
    assert store.delete_incident(iid) is True
    assert store.incident(iid) is None


def _status(store, scope):
    return {r.version: r.status for r in store.list(scope)}


def test_migration_supersedes_candidate_piles(store, tmp_path):
    for _ in range(3):
        store.submit("_default", SRC)
    store.submit("x.org", SRC, notes="")
    store.submit("x.org", SRC2)
    store._conn.execute("PRAGMA user_version = 0")
    store._conn.commit()
    store.close()

    again = PluginStore.open(tmp_path, policy=POLICY)
    assert _status(again, "_default") == {1: "active", 2: "rejected", 3: "rejected", 4: "candidate"}
    assert _status(again, "x.org") == {1: "rejected", 2: "candidate"}
    assert again.get("_default", 2).notes == "n; superseded by v4"
    assert again.get("x.org", 1).notes == "superseded by v2"
    assert again._conn.execute("PRAGMA user_version").fetchone()[0] == 1
    again.submit("x.org", PW)
    again.close()

    third = PluginStore.open(tmp_path, policy=POLICY)
    assert _status(third, "x.org") == {1: "rejected", 2: "candidate", 3: "candidate"}
    third.close()


def test_migration_adds_columns_to_old_database(tmp_path):
    s = PluginStore.open(tmp_path, policy=POLICY)
    s.submit("x.org", SRC)
    for col in ("confirmations", "checked_at"):
        s._conn.execute(f"ALTER TABLE plugins DROP COLUMN {col}")
    s._conn.commit()
    s.close()

    again = PluginStore.open(tmp_path, policy=POLICY)
    rec = again.get("x.org", 1)
    assert (rec.confirmations, rec.checked_at) == (0, None)
    again.close()


def test_confirm_and_mark_checked(store):
    a = store.submit("x.org", SRC)
    assert a.confirmations == 0 and a.checked_at == a.created
    b = store.confirm("x.org", 1, 2)
    assert b.confirmations == 2 and b.checked_at > a.checked_at
    store.mark_checked("x.org", 1)
    c = store.get("x.org", 1)
    assert c.confirmations == 2 and c.checked_at > b.checked_at
    assert store.confirm("_default", 1).confirmations == 0
    with pytest.raises(StoreError, match="unknown plugin"):
        store.confirm("x.org", 9)


def test_submit_confirmations_and_retired_status(store):
    a = store.submit("x.org", SRC, confirmations=2)
    b = store.submit("x.org", SRC2, status="retired")
    assert (a.confirmations, b.status) == (2, "retired")
    assert store.pending("x.org") == a


def test_pending_and_candidates_order(store):
    assert store.pending("x.org") is None
    store.submit("x.org", SRC)
    store.submit("x.org", SRC2)
    store.submit("y.org", SRC)
    assert store.pending("x.org").version == 2
    store.mark_checked("x.org", 1)
    assert [r.ref for r in store.candidates()] == ["x.org@v2", "y.org@v1", "x.org@v1"]


def test_auto_promote_rewrites_parent(store):
    store.promote("x.org", store.submit("x.org", SRC).version)
    store.submit("x.org", SRC2, parent=None)
    rec, prev = store.auto_promote("x.org", 2)
    assert (rec.version, rec.status, rec.parent, prev) == (2, "active", 1, 1)
    assert store.auto_promote("x.org", 2) is None  # already active
    assert store.rollback("x.org").version == 1
    store.submit("x.org", PW)
    store.reject("x.org", 3)
    assert store.auto_promote("x.org", 3) is None
    assert store.auto_promote("x.org", 9) is None
    store.submit("y.org", SRC)
    assert store.auto_promote("y.org", 1)[1] is None


def test_promote_rejects_older_candidates_only(store):
    for src in (SRC, SRC2, PW, SRC):
        store.submit("x.org", src)
    store.promote("x.org", 3)
    assert _status(store, "x.org") == {1: "rejected", 2: "rejected", 3: "active", 4: "candidate"}
    assert store.get("x.org", 2).notes == "second; superseded by v3 (promoted)"


def test_reject_note_and_supersede(store):
    store.submit("x.org", SRC, notes="")
    store.submit("x.org", SRC2)
    store.submit("x.org", PW)
    assert store.reject("x.org", 2, note="x").notes == "second; x"
    assert store.supersede("x.org", 3) == [1]
    assert store.get("x.org", 1).notes == "superseded by v3"
    assert store.get("x.org", 3).status == "candidate"


def test_recent_urls(store):
    for domain, url in (("a.com", "http://a.com/1"), ("b.com", "http://b.com/"), ("c.com", "")):
        store.note_failure(domain, kind="cf_loop", url=url, trace_id="", plugin="_default@v1")
    store.resolve_domain("b.com", "done")
    store.resolve_domain("a.com", "done")
    store.note_failure("a.com", kind="cf_loop", url="http://a.com/2", trace_id="", plugin="_default@v1")
    # newest a.com incident still open: left out until it is solved
    assert store.recent_urls() == [("b.com", "http://b.com/")]
    store.resolve_domain("a.com", "done")
    store.note_failure("d.com", kind="cf_loop", url="http://d.com/", trace_id="", plugin="_default@v1")
    store.update_incident(next(i["id"] for i in store.incidents() if i["domain"] == "d.com"), state="gave_up")
    assert [d for d, _ in store.recent_urls()] == ["a.com", "b.com"]  # gave_up d.com is left out
    assert store.recent_urls() == [("a.com", "http://a.com/2"), ("b.com", "http://b.com/")]
    assert store.recent_urls("b.com") == [("b.com", "http://b.com/")]
    assert store.recent_urls(limit=1) == [("a.com", "http://a.com/2")]
    assert store.recent_urls("c.com") == []


def test_mends_returns_the_newest_per_domain(store):
    v1 = store.promote("x.org", store.submit("x.org", SRC).version)
    store.add_mend("x.org", v1, "llm", 7)
    store.add_mend("x.org", v1, "switch")
    store.add_mend("y.org", v1, "cross", 8)
    got = store.mends(0)
    assert set(got) == {"x.org", "y.org"}
    at = got["x.org"].pop("at")
    assert got["x.org"] == {"ref": "x.org@v1", "scope": "x.org", "version": 1, "how": "switch", "incident": None}
    assert set(store.mends(at)) == {"x.org", "y.org"}
    assert set(store.mends(at + 1)) == {"y.org"}  # older than `since` is left out
    assert store.mends(at + 100) == {}


def test_rolled_back_or_replaced_version_is_not_mended(store):
    v2 = _two(store)
    store.add_mend("x.org", v2, "llm", 1)
    assert store.mends(0)["x.org"]["ref"] == "x.org@v2"
    store.rollback("x.org")
    assert store.mends(0) == {}
    store.add_mend("x.org", store.active("x.org"), "pending", 2)
    store.promote("x.org", store.submit("x.org", PW).version)
    assert store.mends(0) == {}


def test_mends_of_the_default_scope(store):
    store.add_mend("_default", store.active("_default"), "auto_promote")
    assert store.mends(0)["_default"]["ref"] == "_default@v1"


def test_old_mends_are_pruned(tmp_path):
    now = [1000.0]
    store = PluginStore.open(tmp_path, policy=POLICY, clock=lambda: now[0])
    rec = store.active("_default")
    store.add_mend("a.org", rec, "llm")
    now[0] += 31 * 86400
    store.add_mend("b.org", rec, "llm")
    assert list(store.mends(0)) == ["b.org"]
    store.close()
