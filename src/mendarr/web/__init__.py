"""Jinja2 environment for the dashboard; templates/ and static/ live next to this file."""

import hashlib
import time
from pathlib import Path

from fastapi import Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from mendarr import __version__

WEB_DIR = Path(__file__).parent
STATIC_DIR = WEB_DIR / "static"
templates = Jinja2Templates(directory=WEB_DIR / "templates")


def _ts(v: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(v)) if v else "—"


def _ago(v: float | None, now: float | None = None) -> str:
    if not v:
        return "—"
    d = (now if now is not None else time.time()) - v
    future, d = d < 0, abs(d)
    for unit, s in (("d", 86400), ("h", 3600), ("m", 60)):
        if d >= s:
            n = f"{int(d // s)}{unit}"
            break
    else:
        n = f"{int(d)}s"
    return f"in {n}" if future else f"{n} ago"


def _pct(ok: int, fail: int) -> str:
    n = ok + fail
    return f"{ok * 100 // n}%" if n else "—"


def _short_ua(ua: str | None) -> str:
    if not ua:
        return "—"
    browser = ""
    if "Firefox/" in ua:
        ver = ua.split("Firefox/")[-1].split()[0]
        browser = f"Firefox {ver}"
    elif "Chrome/" in ua or "CriOS/" in ua:
        ver = (ua.split("Chrome/")[-1] if "Chrome/" in ua else ua.split("CriOS/")[-1]).split()[0]
        browser = f"Chrome {ver}"
    elif "Safari/" in ua and "Version/" in ua:
        ver = ua.split("Version/")[-1].split()[0]
        browser = f"Safari {ver}"
    elif "Edge/" in ua or "Edg/" in ua:
        ver = (ua.split("Edg/")[-1] if "Edg/" in ua else ua.split("Edge/")[-1]).split()[0]
        browser = f"Edge {ver}"
    else:
        browser = ua[:24]

    os_name = ""
    if "Windows" in ua:
        os_name = "Win"
    elif "Macintosh" in ua or "Mac OS" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"
    elif "Android" in ua:
        os_name = "Android"
    elif "iPhone" in ua or "iPad" in ua:
        os_name = "iOS"

    if browser and os_name:
        return f"{browser} ({os_name})"
    return browser or ua[:24]


def _flag(code: str | None) -> str:
    if not code or len(code) != 2 or not code.isalpha():
        return ""
    return "".join(chr(127397 + ord(c)) for c in code.upper())


COUNTRY_NAMES: dict[str, str] = {
    "AU": "Australia", "AT": "Austria", "BE": "Belgium", "BR": "Brazil", "BG": "Bulgaria",
    "CA": "Canada", "CH": "Switzerland", "CL": "Chile", "CN": "China", "CO": "Colombia",
    "CZ": "Czech Republic", "DE": "Germany", "DK": "Denmark", "EE": "Estonia", "ES": "Spain",
    "FI": "Finland", "FR": "France", "GB": "United Kingdom", "GR": "Greece", "HK": "Hong Kong",
    "HR": "Croatia", "HU": "Hungary", "ID": "Indonesia", "IE": "Ireland", "IL": "Israel",
    "IN": "India", "IS": "Iceland", "IT": "Italy", "JP": "Japan", "KR": "South Korea",
    "LT": "Lithuania", "LU": "Luxembourg", "LV": "Latvia", "MD": "Moldova", "MX": "Mexico",
    "MY": "Malaysia", "NL": "Netherlands", "NO": "Norway", "NZ": "New Zealand", "PL": "Poland",
    "PT": "Portugal", "RO": "Romania", "RS": "Serbia", "RU": "Russia", "SE": "Sweden",
    "SG": "Singapore", "SK": "Slovakia", "TH": "Thailand", "TR": "Turkey", "TW": "Taiwan",
    "UA": "Ukraine", "US": "United States", "VN": "Vietnam", "ZA": "South Africa",
}


def _country_name(code: str | None) -> str:
    if not code:
        return ""
    return COUNTRY_NAMES.get(code.upper(), code.upper())


def _backend_label(name: str | None) -> str:
    if not name:
        return ""
    return "camoucat" if name == "camoufox" else name


templates.env.filters.update(
    ts=_ts, ago=_ago, short_ua=_short_ua, flag=_flag, country_name=_country_name, backend_label=_backend_label
)
def _asset_stamp() -> str:
    """Short hash of the static files: `?v=` on asset URLs, so a browser never keeps a stale stylesheet or sprite."""
    h = hashlib.sha256()
    for p in sorted(STATIC_DIR.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(STATIC_DIR).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()[:10]


templates.env.globals.update(version=__version__, pct=_pct, asset_v=_asset_stamp())


def render(request: Request, name: str, status_code: int = 200, **context: object) -> HTMLResponse:
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def error_page(request: Request, status_code: int, message: str) -> HTMLResponse:
    return render(request, "error.html", status_code=status_code, code=status_code, message=message)
