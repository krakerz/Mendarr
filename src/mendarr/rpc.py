"""API <-> worker wire models. Internal; the FlareSolverr surface lives in api/flaresolverr.py."""

from typing import Literal

from pydantic import BaseModel, Field


class Cookie(BaseModel):
    name: str
    value: str
    domain: str = ""
    path: str = "/"
    expires: float = -1  # -1 = session cookie (Playwright convention)
    httpOnly: bool = False
    secure: bool = False
    sameSite: str = "Lax"


class ProxySpec(BaseModel):
    url: str
    username: str | None = None
    password: str | None = None


class Snapshot(BaseModel):
    """Page state taken by the executor after the plugin returned."""

    url: str
    status: int = 200
    headers: dict[str, str] = Field(default_factory=dict)  # names lower-cased
    title: str = ""
    html: str = ""
    cookies: list[Cookie] = Field(default_factory=list)


class PluginSpec(BaseModel):
    """One plugin version, shipped API -> worker (the worker has no store)."""

    scope: str
    version: int
    source: str
    sha256: str

    @property
    def ref(self) -> str:
        return f"{self.scope}@v{self.version}"


class WorkerError(BaseModel):
    type: Literal["navigation", "deadline", "no_slot", "plugin", "guard", "internal"]
    detail: str = ""


class TraceData(BaseModel):
    """Failure evidence the worker captures for the healer (only when asked and the run looks failed)."""

    screenshot_b64: str | None = None  # PNG of the viewport
    dom: str = ""  # trimmed DOM of the page, open shadow roots inlined, child frames appended
    frames: list[dict] = Field(default_factory=list)  # {url, name, parent}
    console: list[str] = Field(default_factory=list)
    network: list[dict] = Field(default_factory=list)  # {url, status, type, cf, failure?}
    steps: list[str] = Field(default_factory=list)  # ctx.log lines of the plugin


class SolveRequest(BaseModel):
    method: Literal["GET", "POST"] = "GET"
    url: str
    post_data: str | None = None
    cookies: list[dict] = Field(default_factory=list)  # FlareSolverr request cookies, as sent
    proxy: ProxySpec | None = None
    session: str | None = None
    session_ttl_minutes: int | None = None
    timeout_s: float
    disable_media: bool = False
    wait_s: float = 0
    screenshot: bool = False
    plugin: PluginSpec | None = None  # None = the worker's builtin _default
    trace: bool = False  # attach TraceData when the run fails or ends on a challenge/block page
    locale: str | None = None  # Settings-page browser language; None = the worker's own (MENDARR_LOCALE / exit country)
    default_backend: str | None = None  # for plugins without META["backend"]; None = the worker's camoufox
    webgl: bool | None = None  # Camoucat WebGL for this site (solver.webgl / domains.<d>.webgl); None = worker default, blocked
    background: bool = False  # cookie refresher: answer no_slot at once instead of queueing behind real requests


class SolveResult(BaseModel):
    challenge_seen: bool = False
    clicks: int = 0
    plugin: str = "_default@builtin"
    user_agent: str = ""
    backend: str = ""  # browser backend that ran ("" = unknown, e.g. an older worker)
    egress: str = "default"
    snapshot: Snapshot | None = None
    screenshot_b64: str | None = None
    turnstile_token: str | None = None
    error: WorkerError | None = None
    trace: TraceData | None = None


class ManualStart(BaseModel):
    url: str
    backend: str = "camoufox"
    proxy: ProxySpec | None = None
    timeout_s: float = 600  # the worker closes the session on its own after this (+ a grace period)
    slot_wait_s: float = 30
    locale: str | None = None  # Settings-page browser language; None = the worker's own


class ManualStarted(BaseModel):
    id: str
    slot: int
    user_agent: str = ""
    egress: str = "default"


class ManualState(BaseModel):
    id: str
    status: Literal["running", "closed"]  # closed = the user closed every tab
    challenge_seen: bool = False
    snapshot: Snapshot | None = None  # None while the page is navigating
    events: int = 0  # demo events recorded so far


class ManualResult(BaseModel):
    challenge_seen: bool = False
    snapshot: Snapshot | None = None
    user_agent: str = ""
    egress: str = "default"
    demo: dict = Field(default_factory=dict)  # see worker/demo.py DemoRecorder.summary
    trace: TraceData | None = None  # steps = the demo as readable lines, plus screenshot/DOM of the end state


class ManualAutoSolve(BaseModel):
    plugin: PluginSpec | None = None  # None = the worker's builtin _default
    timeout_s: float = 60


class ManualAutoSolved(BaseModel):
    ok: bool  # the page judged clear afterwards; the session stays open either way
    kind: str = ""  # failure kind: guard | plugin | deadline | internal | challenge | blocked | ...
    detail: str = ""
    clicks: int = 0
    plugin: str = ""


class CheckRequest(BaseModel):
    method: Literal["GET", "POST"] = "GET"
    url: str
    post_data: str | None = None
    cookies: list[Cookie]
    user_agent: str
    proxy: ProxySpec | None = None
    timeout_s: float = 15
    locale: str | None = None  # Settings-page browser language; None = the worker's own
    webgl: bool | None = None  # as SolveRequest.webgl: the check runs in the same Camoucat variant as the solve
    background: bool = False  # cookie refresher: in browser check mode answer no_slot at once when no slot is free


class CheckResult(BaseModel):
    snapshot: Snapshot | None = None
    error: WorkerError | None = None
    mode: Literal["curl", "browser"] = "curl"


class SessionCreate(BaseModel):
    session: str | None = None
    ttl_minutes: int | None = None
    proxy: ProxySpec | None = None


class SessionCreated(BaseModel):
    session: str
    fresh: bool


class SessionList(BaseModel):
    sessions: list[str]


class EgressInfo(BaseModel):
    ip: str  # "default" when no check URL is set, "unknown" when the lookup failed
    checked_at: float = 0
    proxy: str | None = None  # upstream proxy as scheme://host:port; None = direct
    country: str | None = None  # 2-letter ISO country code (e.g. "RO", "JP"); None = unasserted
    stale: bool = False  # the last refresh failed; ip/country are from the last good lookup
    proxy_user: str | None = None  # the upstream's username (never the password), to match a request proxy


class WorkerInfo(BaseModel):
    user_agent: str = ""
    slots: int = 0
    version: str = ""
    cookie_check: Literal["curl", "browser"] = "curl"
    impersonate: str | None = None
    proxy: str | None = None  # upstream proxy as scheme://host:port; None = direct
    gpu_mode: Literal["auto", "on", "off"] = "auto"  # MENDARR_GPU
    gpu_active: bool = False  # patchright runs with the GPU flags
    gpu_device: str = ""  # render node in use, e.g. /dev/dri/renderD128
    gpu_renderer: str = ""  # WebGL renderer patchright reported at its last launch; "" = not launched yet


class BackendStatus(BaseModel):
    name: str  # obscura | camoufox | patchright
    component: str  # what an update replaces: "binary" | "browser build" | "Chromium"
    installed: str = ""  # version in use; "" = unknown
    source: Literal["built-in", "updated", "custom", "missing"] = "built-in"
    latest: str = ""  # from the last check; "" = not checked
    latest_via: str = ""  # where `latest` came from when not the official releases, e.g. "mirror"
    checked_at: float = 0.0
    state: Literal["idle", "checking", "updating", "pending_restart", "failed"] = "idle"
    error: str = ""
    updatable: bool = False
    can_revert: bool = False  # an updated version is active
    note: str = ""
    # live update progress; "" outside an update
    phase: str = ""  # "" | "downloading" | "extracting" | "verifying" | "installing" | "smoke test"
    progress: float | None = None  # 0.0-1.0 of the current download, None = indeterminate
    done_bytes: int = 0
    total_bytes: int = 0  # 0 = unknown


class BackendCheckRequest(BaseModel):
    prereleases: dict[str, bool] = Field(default_factory=dict)


class BackendUpdateRequest(BaseModel):
    prerelease: bool | None = None
    background: bool = False  # True: answer at once, the update runs on its own


class BackendsState(BaseModel):
    auto_update: bool = False
    interval_s: float = 0.0
    backends: list[BackendStatus] = []


class BackendRestart(BaseModel):
    force: bool = False  # True: close every open session and manual solve, restart at once


class BackendRestartResult(BackendsState):
    closed: int = 0  # sessions + manual solves closed by a forced restart
