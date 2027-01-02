"""Pure view helpers for the Overview page: monogram tiles, 24 h strip, domain state and panel texts."""

import hashlib

from mendarr.plugins.store import DEFAULT_SCOPE
from mendarr.web import _ago

HOW_LABEL = {
    "llm": "An LLM fix",
    "agent": "An agent fix",
    "switch": "A backend switch",
    "pending": "A pending candidate",
    "cross": "A cross-site copy",
    "auto_promote": "Auto-promotion",
}
_NEEDS_HUMAN = ("manual", "escalated")


def monogram(domain: str) -> str:
    """Two letters for a domain tile: `example.com` -> EX, `foo-bar.org` -> FB."""
    parts = [p for p in domain.removeprefix("www.").split(".")[0].split("-") if p]
    if len(parts) >= 2:
        letters = parts[0][0] + parts[1][0]
    else:
        letters = parts[0][:2] if parts else ""
    return letters.upper() or "?"


def hue(domain: str) -> int:
    """A stable 0..359 tile hue per domain."""
    return int(hashlib.sha1(domain.encode(), usedforsecurity=False).hexdigest()[:4], 16) % 360


def strip(buckets: list[tuple[int, int]] | None, hours: int = 24) -> list[int]:
    """Per hour: 0 = no solves, 2 = at least as many failed as passed, otherwise 1."""
    if buckets is None:
        return [0] * hours
    return [0 if ok + fail == 0 else 2 if fail > 0 and fail >= ok else 1 for ok, fail in buckets]


def window_label(seconds: float) -> str:
    if seconds >= 86400 and seconds % 86400 == 0:
        return f"{int(seconds // 86400)} d"
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{int(seconds // 3600)} h"
    return f"{int(seconds // 60)} min"


def mends_by_domain(mends: dict[str, dict], active: dict[str, str]) -> dict[str, dict]:
    """Which listed domains count as mended; `active` maps each domain to its active plugin ref.

    A site plugin's mend belongs to that site only. A mend of the fallback plugin (recorded under its
    scope, which is no domain) belongs to every domain that currently runs that version.
    """
    out: dict[str, dict] = {}
    # oldest first, so the newest mend of a domain wins
    for mend in sorted(mends.values(), key=lambda m: m["at"]):
        if mend["scope"] == DEFAULT_SCOPE:
            targets = [d for d, ref in active.items() if ref == mend["ref"]]
        else:
            targets = [mend["scope"]] if mend["scope"] in active else []
        out.update(dict.fromkeys(targets, mend))
    return out


def _lead(incidents: list[dict]) -> dict:
    """The incident to show: the one being repaired, else the newest (the store lists newest first)."""
    return next((i for i in incidents if i["state"] == "healing"), incidents[0])


def domain_state(incidents: list[dict], mended: dict | None, solving: bool) -> str:
    """`incidents` are the domain's open ones."""
    if incidents:
        return "repairing" if _lead(incidents)["state"] == "healing" else "failing"
    if mended:
        return "mended"
    return "solving" if solving else "working"


def state_label(state: str, incidents: list[dict], mended: dict | None, now: float) -> str:
    if state == "repairing":
        return f"Repairing #{_lead(incidents)['id']}"
    if state == "failing":
        return f"Failing #{_lead(incidents)['id']}"
    if state == "mended":
        return f"Mended · {_ago(mended['at'], now).removesuffix(' ago')}"
    return "Solving now" if state == "solving" else "Working"


def healer_line(state: str, incidents: list[dict], mended: dict | None, day: object) -> str:
    """`day` is the domain's 24 h `DomainRate`, or None."""
    if state in ("failing", "repairing"):
        inc = _lead(incidents)
        if inc["state"] in _NEEDS_HUMAN:
            return f"Incident #{inc['id']} needs a manual solve."
        why = inc.get("kind") or inc.get("reason")
        n = inc["attempts"]
        tries = "no attempts yet" if not n else "1 attempt" if n == 1 else f"{n} attempts"
        return f"Incident #{inc['id']} ({why}) is {inc['state']}, {tries}."
    if state == "mended":
        return f"{HOW_LABEL[mended['how']]} promoted {mended['ref']}."
    if day is None or not day.total:
        return "No solves in the last 24 h."
    return f"Healthy. {day.ok} of {day.total} solves passed in the last 24 h."


def action(state: str, incidents: list[dict], scope: str) -> tuple[str, str]:
    """The panel button as (label, href)."""
    if state in ("failing", "repairing"):
        if any(i["state"] == "manual" for i in incidents):
            return "Run manual solve", "/ui/manual"
        iid = _lead(incidents)["id"]
        return f"Open incident #{iid}", f"/ui/incidents/{iid}"
    return "Open plugin", f"/ui/plugins/{scope}"
