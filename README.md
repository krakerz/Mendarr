<div align="center">

<img src="src/mendarr/web/static/favicon.svg" width="128" height="128" alt="Mendarr logo" />

# Mendarr

**Self-healing, FlareSolverr-compatible Cloudflare solver with multi-engine stealth browser automation.**

[![Latest Release](https://img.shields.io/github/v/release/krakerz/Mendarr?style=for-the-badge&logo=github&label=Release&color=7EC8E3)](https://github.com/krakerz/Mendarr/releases/latest)
[![Platform](https://img.shields.io/badge/Python-3.12-3DDC84?style=for-the-badge&logo=python&logoColor=white)](https://github.com/krakerz/Mendarr/releases/latest)
[![License](https://img.shields.io/github/license/krakerz/Mendarr?style=for-the-badge&color=5C7CFA)](LICENSE)

[Installation](#installation) • [Features](#features) • [Dependencies](#dependencies) • [Building](#building-from-source) • [Usage](#usage) • [FAQ](#faq)

</div>

## Description

Mendarr is a drop-in replacement for FlareSolverr designed to reliably bypass Cloudflare challenges for Prowlarr, Jackett, and custom scrapers. It splits the control plane from browser execution across two services: an API server that exposes the FlareSolverr `/v1` endpoint, caches validated clearance cookies, and serves the web dashboard (`/ui`), and an isolated browser worker that runs stealth browsers inside virtual displays. When automated solving fails, Mendarr opens an incident, captures traces, and uses a local OpenAI-compatible LLM (or an external MCP agent or manual VNC session) to repair and replay-verify a domain-scoped solver plugin before promoting it.

> [!IMPORTANT]
> Dashboard authentication is mandatory: `/ui` refuses logins (`HTTP 503`) until both `MENDARR_UI_USER` and `MENDARR_UI_PASSWORD` are set.

## Features

### Solver & API

- **FlareSolverr Drop-in API (`/v1`)**: Supports `request.get`, `request.post`, `sessions.create`, `sessions.list`, and `sessions.destroy` for Prowlarr, Jackett, and custom scrapers.
- **Smart Cookie Cache & Background Refresher**: Reuses validated clearance cookies without spawning browsers, and can optionally re-check and refresh active domains on a schedule while leaving at least one browser slot free for live requests.
- **Multi-Engine Stealth Backends**:
  - `camoufox`: Firefox with fingerprint injection and GeoIP matching.
  - `patchright`: Hardened Chromium driver bypassing CDP leaks.
  - `obscura`: Headless stealth browser binary.
- **Automatic Browser & Session Lifecycle**: Recycles idle browsers by solve count, age, and inactivity, and reaps expired or idle FlareSolverr sessions in the background to prevent memory growth.
- **Configurable Backend Order & Locale**: Reorder backends for automated healer switching and manual-solve selection, and set a unified browser language across every backend (defaulting to the exit country's main language when GeoIP is enabled).

### Self-Healing & Manual Solve

- **Automated LLM Healing & Auto-Rollback**: Failed requests open incidents whose traces (DOM, network activity, and optional screenshots) are inspected by an OpenAI-compatible LLM (LM Studio, vLLM, Ollama, etc.) to write a repaired, domain-scoped plugin verified by replay gates before promotion, with automatic rollback if recent success rates drop.
- **Interactive Manual Solve Studio**: Opens a target URL in `camoufox` or `patchright` streamed over an authenticated noVNC WebSocket bridge on the API port (`/ui/vnc/`), letting you solve challenges by hand, test the domain's plugin live, or capture actions as a demonstration for the healer.
- **External Agent Support (`/mcp`)**: Optional token-authenticated Model Context Protocol endpoint for trace inspection and rate-limited plugin testing/submission.

### Operations & Security

- **In-Place Browser Backend Updates**: Download, install, and update `obscura`, `camoufox`, and `patchright` builds from **Settings → Browser backends** (or automatically on a schedule) with SHA-256 manifest verification, per-backend pre-release toggles, optional BYOB custom mounts, and one-click revert.
- **Strict Upstream Proxy Support**: Routes all worker browser, cookie pre-check, and egress lookup traffic through an HTTP, HTTPS, or SOCKS5 proxy with no direct leak fallback.
- **Notifications & Update Checker**: Sends Discord alerts (`@here`, `@everyone`, or role mentions) and generic JSON webhooks, and optionally checks GitHub for newer published Mendarr releases (`MENDARR_UPDATE_CHECK=false` disables it).

## Dependencies

### Runtime

- **Container deployment (recommended)**: Docker and Docker Compose.
- **Host / bare-metal deployment**:
  - **Python**: `>=3.12,<3.13`
  - **API Python packages** (`pyproject.toml`): `fastapi`, `uvicorn[standard]`, `pydantic-settings`, `httpx`, `tldextract`, `pyyaml`, `jinja2`, `python-multipart`, `websockets>=13`, `mcp>=1.30,<2`
  - **Browser worker Python packages** (`[project.optional-dependencies].browser`): `camoucat[geoip]`, `curl_cffi`, `httpx[socks]>=0.28.1`, `patchright`
  - **Browser runtimes**: Modular binaries downloaded into `/data/backends` (or supplied via `/data/backends/<name>/custom/`): Chromium (Chrome for Testing, with `patchright install chromium` fallback), Camoucat (`daijro/camoucat` releases, with `jo-inc/camofox-browser` mirror fallback), and `obscura` (`obscura-x86_64-linux.tar.gz` from [obscura releases](https://github.com/h4ckf0r0day/obscura/releases))
  - **Browser worker system packages (Debian Trixie)** from `docker/Dockerfile.browser`:
    ```sh
    sudo apt-get install -y --no-install-recommends \
      xvfb x11vnc xdotool curl ca-certificates \
      libgl1-mesa-dri libegl1 libegl-mesa0 libgles2 libglx-mesa0 mesa-vulkan-drivers \
      libgtk-3-0 libdbus-glib-1-2 libxt6 libasound2 libx11-xcb1 libxcomposite1 \
      libxcursor1 libxdamage1 libxi6 libxrandr2 libxtst6 libpci3 libnss3 \
      libnspr4 libatk1.0-0 libatk-bridge2.0-0 libatspi2.0-0 libcups2 libdrm2 libgbm1 \
      libxkbcommon0 libxfixes3 libxshmfence1 libpango-1.0-0 libcairo2 \
      libatomic1 fonts-liberation
    ```
  - **Optional**: An OpenAI-compatible LLM endpoint (LM Studio, vLLM, Ollama, etc.) for automated solver healing.

### Build

- **Git**
- **Python** `>=3.12,<3.13`
- **uv** (`0.13.6` used in CI and Dockerfiles) and **hatchling** (installed automatically by `uv` as the build backend)
- **Optional (unit tests)**: `pytest`, `pytest-asyncio` (in `[dependency-groups].dev`)
- **Optional (container images)**: Docker with Buildx

## Installation

Mendarr publishes container images to GitHub Container Registry:

| Service | Image | Purpose |
|---|---|---|
| API Server | `ghcr.io/krakerz/mendarr:latest` | `/v1` API, cookie cache, `/ui` dashboard, healer |
| Browser Worker | `ghcr.io/krakerz/mendarr-browser:latest` | Xvfb/noVNC slots; ships without bundled browsers and downloads your default backend on first boot into `/data/backends` |

Create a `docker-compose.yml` (adapted from `docker/compose.example.yml`):

```yaml
services:
  mendarr-browser:
    image: ghcr.io/krakerz/mendarr-browser:latest
    shm_size: 1gb
    init: true
    ulimits:
      nofile: 65536
    environment:
      - MENDARR_SLOTS=2
      - MENDARR_WORKER_TOKEN=${MENDARR_WORKER_TOKEN:-change_me_to_a_random_token}
      # Optional: route all worker traffic through an upstream proxy or VPN
      # - MENDARR_PROXY_URL=192.168.1.10:1080
      # - MENDARR_PROXY_TYPE=socks5
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    sysctls:
      - net.ipv6.conf.all.disable_ipv6=1
      - net.ipv6.conf.default.disable_ipv6=1
      - net.ipv6.conf.lo.disable_ipv6=1
    volumes:
      # Stores modular browser backends (obscura / camoufox / patchright) and optional <name>/custom/ mounts
      - mendarr-backends:/data/backends
    restart: unless-stopped

  mendarr:
    image: ghcr.io/krakerz/mendarr:latest
    ports:
      - "8191:8191"
    environment:
      - MENDARR_WORKER_URL=http://mendarr-browser:8192
      - MENDARR_WORKER_TOKEN=${MENDARR_WORKER_TOKEN:-change_me_to_a_random_token}
      - MENDARR_UI_USER=admin
      - MENDARR_UI_PASSWORD=admin
    volumes:
      - mendarr-data:/data
    depends_on:
      mendarr-browser:
        condition: service_healthy
    restart: unless-stopped

volumes:
  mendarr-data:
  mendarr-backends:
```

Start the stack:

```sh
docker compose up -d
```

- **FlareSolverr API**: `http://localhost:8191/v1`
- **Web Dashboard**: `http://localhost:8191/ui` (using your configured `MENDARR_UI_USER` and `MENDARR_UI_PASSWORD`)

> [!NOTE]
> When serving Mendarr behind Nginx, Caddy, Traefik, or Nginx Proxy Manager, enable WebSocket upgrades (`Upgrade` and `Connection` headers) on `/ui/vnc/` for the Manual Solve live view.

### GPU for WebGL (optional)

Without a GPU, WebGL in the worker runs in software, and Cloudflare keeps re-showing its challenge to a software renderer. Mendarr blocks Camoucat's WebGL to avoid that, so you only need a GPU for sites that still keep re-showing the challenge, or that need WebGL to work.

Only `patchright` Chromium uses the GPU (ANGLE over Vulkan, with the Mesa drivers in the image). Camoucat and `obscura` do not.

**Intel / AMD**: add to `mendarr-browser` in your compose file:

```yaml
    devices:
      - /dev/dri:/dev/dri
    group_add:
      - "989"   # your host's value: stat -c %g /dev/dri/renderD128
```

The group must be the numeric ID, because the container has no `render` group matching the host's. This works with `cap_drop: [ALL]`.

**NVIDIA** (not tested by the Mendarr authors): install the NVIDIA Container Toolkit, then add to `mendarr-browser` (keep your existing `environment` entries):

```yaml
    environment:
      - NVIDIA_DRIVER_CAPABILITIES=compute,utility,graphics   # graphics: OpenGL, EGL and Vulkan libraries
      - MENDARR_GPU=on
    deploy:
      resources:
        reservations:
          devices:
            - driver: nvidia
              count: 1
              capabilities: [gpu]
```

See Docker's [GPU support in Compose](https://docs.docker.com/compose/how-tos/gpu-support/) and NVIDIA's [driver capabilities](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/docker-specialized.html).

**Check that it works:**

- The worker log shows `GPU: /dev/dri/renderD128: patchright uses ANGLE/Vulkan` (or a warning naming the `group_add` value you are missing).
- **Settings → Solver** has a **GPU** row; the renderer appears there after `patchright`'s first launch.
- Open https://webglreport.com/ in Manual Solve with `patchright`.

To use it for one site, set `"backend": "patchright"` in that plugin's `META` (**Edit** on the plugin page, then promote the new version). To use it for every plugin without its own backend, set **Default backend** on the Settings page.

> [!IMPORTANT]
> Plugin code runs in the worker, so it can reach the render node too. Pass a GPU only if you need it.

## Building from source

From a clean clone:

```sh
git clone https://github.com/krakerz/Mendarr.git
cd Mendarr

# Install API + browser worker dependencies
uv sync --extra browser

# Install browser runtimes needed by the worker
uv run patchright install chromium
uv run camoufox fetch

# Install the obscura binary (Linux x86_64) onto PATH
tag="$(curl -fsSLo /dev/null -w '%{url_effective}' https://github.com/h4ckf0r0day/obscura/releases/latest | sed 's#.*/tag/##')"
curl -fsSL "https://github.com/h4ckf0r0day/obscura/releases/download/${tag}/obscura-x86_64-linux.tar.gz" | sudo tar -xz -C /usr/local/bin
sudo chmod +x /usr/local/bin/obscura

# Run the unit test suite
uv run pytest tests/unit/
```

Run both processes locally (requires the worker's Debian system packages listed under [Dependencies](#dependencies)):

```sh
# Terminal 1: Browser worker (listens on 0.0.0.0:8192)
uv run mendarr-worker

# Terminal 2: API server (listens on 0.0.0.0:8191)
MENDARR_WORKER_URL=http://127.0.0.1:8192 \
MENDARR_DATA_DIR=./data \
MENDARR_UI_USER=admin \
MENDARR_UI_PASSWORD=admin \
uv run mendarr serve
```

Or build the Docker images locally from the repository root:

```sh
docker compose -f docker/compose.example.yml build
```

## Usage

Verify the API is healthy and solve a URL through the FlareSolverr-compatible `/v1` endpoint:

```sh
curl -s http://localhost:8191/health
# {"status":"ok"}

curl -s -X POST http://localhost:8191/v1 \
  -H 'Content-Type: application/json' \
  -d '{"cmd":"request.get","url":"https://example.com","maxTimeout":60000}'
```

Point Prowlarr or Jackett's FlareSolverr indexer proxy to `http://<mendarr-host>:8191` (or `http://mendarr:8191` on the same Docker network), and open `http://<mendarr-host>:8191/ui` to monitor solves, incidents, plugins, and browser backends.

### CLI Commands

```sh
# API server (default command)
mendarr serve

# Manage solver plugins
mendarr plugins list [--scope DOMAIN] [--json]
mendarr plugins show SCOPE [VERSION]
mendarr plugins import PATH [--scope DOMAIN] [--author human|agent|llm] [--notes TEXT] [--activate]
mendarr plugins export DIR [--scope DOMAIN]
mendarr plugins promote SCOPE VERSION
mendarr plugins rollback SCOPE
mendarr plugins retire SCOPE

# Manage healing incidents and probes
mendarr incidents list [--json]
mendarr incidents show ID
mendarr incidents retry ID
mendarr incidents close ID [--gave-up]
mendarr healer check
mendarr notify test [--event healed|manual|rollback|auto_promoted|gave_up|agent_wanted]

# Browser worker
mendarr-worker serve
mendarr-worker smoke
```

### Environment Variables

Settings can be passed as environment variables or managed in `<data_dir>/mendarr.yml`:

#### Primary Settings

| Environment Variable | Default | Description |
|---|---|---|
| `MENDARR_HOST` | `0.0.0.0` | API and worker bind address |
| `MENDARR_PORT` | `8191` | API listening port |
| `MENDARR_DATA_DIR` | `/data` | Directory for database, plugins, config, and trace storage |
| `MENDARR_LOG_LEVEL` | `info` | Logging verbosity (`debug`, `info`, `warning`, `error`). `debug` applies to Mendarr itself; libraries stay at `info` |
| `MENDARR_WORKER_URL` | `http://mendarr-browser:8192` | URL of the browser worker service |
| `MENDARR_WORKER_TOKEN` | empty | Shared bearer token between API and worker (empty accepts all callers, dev only) |
| `MENDARR_SLOTS` | `2` | Number of concurrent browser slots on the worker |
| `MENDARR_UI_USER` | empty | Dashboard username; both `MENDARR_UI_USER` and `MENDARR_UI_PASSWORD` must be set or `/ui` refuses logins |
| `MENDARR_UI_PASSWORD` | empty | Dashboard password |
| `MENDARR_PUBLIC_URL` | empty | Public base URL (e.g. `http://mendarr.lan:8191`) for links in alerts |
| `MENDARR_COOKIE_CACHE` | `true` | Enable fast-path clearance cookie caching |
| `MENDARR_COOKIE_MAX_TTL_HOURS` | `6.0` | Hard cap on a cached entry's lifetime in hours; `0` or `auto` keeps entries until `cf_clearance` expires (24 h if session-only) |
| `MENDARR_COOKIE_REFRESH_INTERVAL` | empty | Background cookie re-check interval (`6h`, `90m`); `0` or empty = off (first round runs 60 s after start) |
| `MENDARR_COOKIE_REFRESH_IDLE_DAYS` | `7.0` | Stop re-checking a domain that has not been requested for this many days |
| `MENDARR_UPDATE_CHECK` | `true` | Check GitHub for newer published releases (`false` disables all update requests) |
| `MENDARR_UPDATE_CHECK_INTERVAL` | `24h` | Release check interval (`12h`, `1d`; minimum `1h`; first check runs 60 s after start) |
| `MENDARR_DEFAULT_BACKEND` | `camoufox` | Default browser engine when a plugin sets no `backend` (`camoufox`, `patchright`, or `obscura`) |
| `MENDARR_PROXY_URL` | empty | Upstream proxy URL (`scheme://[user:pass@]host:port` or `host:port`) |
| `MENDARR_PROXY_TYPE` | empty | Proxy scheme when `MENDARR_PROXY_URL` omits one (`http`, `https`, or `socks5`; defaults to `http`) |
| `MENDARR_PROXY_USERNAME` | empty | Username for upstream proxy |
| `MENDARR_PROXY_PASSWORD` | empty | Password for upstream proxy |
| `MENDARR_EGRESS_COUNTRY_URL` | `https://api.country.is/{ip}` | Country lookup URL for exit IP (`{ip}` is substituted); empty disables lookup |
| `MENDARR_GEOIP` | `true` | Match Camoufox timezone and locale to egress IP |
| `MENDARR_LOCALE` | empty | Browser language for every backend (e.g. `en-US`); empty uses the exit country's main language when `MENDARR_GEOIP` is on |
| `MENDARR_GPU` | `auto` | Worker: GPU for `patchright` WebGL (`auto` uses `/dev/dri/renderD*` when readable, `on` always passes the GPU flags, e.g. for NVIDIA, `off` never) |

<details>
<summary>Advanced &amp; Integrations Environment Variables</summary>

| Environment Variable | Default | Description |
|---|---|---|
| `MENDARR_MCP_TOKEN` | empty | Comma-separated bearer token(s) to enable the `/mcp` endpoint |
| `MENDARR_MCP_REPLAYS_PER_HOUR` | `30` | Rate limit for MCP plugin validation replays per token (`0` = unlimited) |
| `MENDARR_HEALER_ENABLED` | `true` | Enable background LLM solver healing loop |
| `MENDARR_ROLLBACK_ENABLED` | `true` | Automatically roll back domain plugins if recent success rate drops |
| `MENDARR_ROLLBACK_THRESHOLD` | `0.5` | Success rate threshold (`0.0`–`1.0`) triggering auto-rollback |
| `MENDARR_COOKIE_CHECK` | `curl` | Clearance pre-check method (`curl` impersonate or `browser`) |
| `MENDARR_UI_SECRET` | auto | Session cookie signing secret (persisted in `<data_dir>/ui_secret` if empty) |
| `MENDARR_UI_SESSION_HOURS` | `168.0` | Dashboard session lifetime in hours (7 days) |
| `MENDARR_BACKEND_AUTO_UPDATE` | `false` | Worker: automatically install new `obscura`, `camoufox`, and `patchright` builds |
| `MENDARR_BACKEND_UPDATE_INTERVAL` | `24h` | Worker: auto-update check interval (minimum `1h`) |
| `MENDARR_BACKEND_PRERELEASES` | `false` | Worker: default pre-release opt-in for background backend update checks (overridden per backend by `backends.prereleases` in `mendarr.yml`) |
| `MENDARR_CAMOUCAT_RELEASES_URL` | `https://api.github.com/repos/daijro/camoucat/releases` | Worker: primary Camoucat releases API URL; empty skips primary and tries mirror/CLI |
| `MENDARR_CAMOUFOX_MIRROR_URL` | `https://api.github.com/repos/jo-inc/camofox-browser/releases` | Worker: fallback Camoucat/Camoufox releases API URL when primary releases fail; empty disables fallback |
| `MENDARR_CHROME_FOR_TESTING_URL` | `https://googlechromelabs.github.io/chrome-for-testing/last-known-good-versions-with-downloads.json` | Worker: Google Chrome for Testing JSON API for decoupled Patchright Chromium builds; empty falls back to `patchright install chromium` |
| `MENDARR_BACKENDS_DIR` | `/data/backends` | Worker: directory holding updated browser builds; empty uses image builds only |
| `MENDARR_BROWSER_MAX_USES` | `100` | Worker: recycle an idle browser after this many solves (`0` = unlimited) |
| `MENDARR_BROWSER_MAX_AGE_SECONDS` | `3600.0` | Worker: recycle an idle browser after this many seconds (`0` = unlimited) |
| `MENDARR_BROWSER_IDLE_SECONDS` | `1800.0` | Worker: close an idle browser after this many seconds with no requests (`0` = keep open) |
| `MENDARR_SESSION_IDLE_SECONDS` | `1800.0` | Worker: reap idle FlareSolverr sessions without an explicit TTL after this many seconds (`0` = never) |
| `MENDARR_UPDATE_RELEASES_URL` | `https://api.github.com/repos/krakerz/mendarr/releases/latest` | Override latest-release JSON URL for testing |

</details>

### Configuration File (`mendarr.yml`)

Nested settings (LLM profiles, escalation windows, notifications, and per-domain overrides) live in `<data_dir>/mendarr.yml` (reloaded automatically when edited; see `docker/mendarr.example.yml` for all keys). String values support `${VAR}` environment variable interpolation:

```yaml
llm:
  order: [local_llm]
  profiles:
    local_llm:
      base_url: "http://192.168.1.50:1234/v1"
      model: "gemma-4-26b-a4b"
      api_key: "${MENDARR_LLM_KEY}"
      vision: true

healer:
  replay_timeout_s: 120s   # budget of each healer/agent/plugin-test replay (tier 0, 1 and 2; default 120s); also on the Settings page
  auto_promote: true       # candidates promote themselves after enough passing replays; also on the Settings page
  auto_promote_after: 3    # passing replays (confirmations) needed
  confirm_interval_s: 6h   # each candidate is re-checked on a recent real URL at most this often
  mended_window: 12h       # Overview marks a domain "mended" this long after the healer fixed it; also on the Settings page

cookies:
  refresh_interval: 6h     # 0 = off; overrides MENDARR_COOKIE_REFRESH_INTERVAL
  refresh_idle_days: 7
  refresh_timeout: 90s     # budget of one background re-solve (default 60s, minimum 10s)

solver:
  default_backend: patchright   # camoufox | patchright | obscura; for plugins without their own backend; overrides MENDARR_DEFAULT_BACKEND
  backend_order: [camoufox, patchright, obscura]   # order the healer switches a failing plugin's backend in (subset allowed); manual solve lists backends in this order
  locale: en-US                 # browser language for every backend; overrides MENDARR_LOCALE (empty = MENDARR_LOCALE / exit country's main language)
  webgl: false                  # Camoucat WebGL; false (default) blocks it; per site: domains.<domain>.webgl

updates:
  check: true              # overrides MENDARR_UPDATE_CHECK
  interval: 24h            # minimum 1h; overrides MENDARR_UPDATE_CHECK_INTERVAL

notify:
  discord_webhook: "${DISCORD_WEBHOOK_URL}"
  discord_ping: "@here"   # @here, @everyone, or <@&role_id>
  webhook_url: "http://n8n.lan:5678/webhook/mendarr"
  events:
    healed: true
    manual: true
    rollback: true
    auto_promoted: true
    agent_wanted: true
```

### Browser Backend Updates

The browser worker image ships without bundled browsers. On first boot, it downloads only your configured default backend (`MENDARR_DEFAULT_BACKEND`, default `camoufox`) into `/data/backends` (`mendarr-backends` volume) in the background; other backends stay `not installed` until you install them from **Settings → Browser backends**.

- **obscura**: Downloads the latest release binary from GitHub (or the latest pre-release when toggled on), verifies its SHA-256 digest when published, runs a startup smoke check, and switches idle slots on next use.
- **Camoufox (Camoucat)**: Decoupled from the Python package version—downloads from `MENDARR_CAMOUCAT_RELEASES_URL` (`daijro/camoucat` releases, falling back to `MENDARR_CAMOUFOX_MIRROR_URL` with `via mirror` when needed, or `camoucat fetch` when URLs are disabled) into `<version>/camoucat/`, smoke-tests it, and restarts the worker once idle (or immediately via **Restart now**).
- **patchright**: Decoupled from the Python package version—downloads Chromium from Google Chrome for Testing (`Stable` or `Beta` channel via `MENDARR_CHROME_FOR_TESTING_URL`, falling back to `patchright install chromium`) into `/data/backends/patchright/versions/` and switches idle slots on next use.
- **Pre-release toggles**: In **Settings → Browser backends**, toggle **Pre-releases** per backend (`obscura`, `camoufox`, `patchright`) to opt into pre-release checks and installs (saved under `backends.prereleases` in `mendarr.yml`).
- **Bring Your Own Browser (BYOB)**: Mount your own build into `/data/backends/<backend>/custom/` to take precedence over managed downloads (no manifest check, shown as `custom mount`):
  - `/data/backends/obscura/custom/obscura` (executable binary)
  - `/data/backends/camoufox/custom/` (`camoucat/config.json` + `camoucat/browsers/`, or legacy `camoufox/` layout)
  - `/data/backends/patchright/custom/` (`chrome` executable or `chrome-linux*/chrome` / `chromium-*/chrome-linux*/chrome` layout)
- **Revert & Integrity**: Every managed build stores a hash manifest; any modified build on disk is ignored with a warning and falls back to the built-in build (if present). **Revert** switches back to the previous version or built-in build.

## FAQ

**Why does `/ui` refuse login when I leave `MENDARR_UI_USER` or `MENDARR_UI_PASSWORD` empty?**
Empty UI credentials do not disable authentication—Mendarr refuses all dashboard logins (HTTP 503) until both `MENDARR_UI_USER` and `MENDARR_UI_PASSWORD` are set.

**Why is `x11vnc` or the worker slow to start in Docker?**
Some Docker hosts configure `LimitNOFILE=infinity`, giving containers an open-file limit around `1e9` that makes descriptor-walking tools crawl. Keep `ulimits: nofile: 65536` on `mendarr-browser` in your compose file.

**Why does Manual Solve show a blank or disconnected VNC view behind a reverse proxy?**
Manual Solve streams VNC over WebSockets at `/ui/vnc/`. Configure your reverse proxy to forward `Upgrade` and `Connection` headers on that path.

**Can I run Manual Solve with `obscura`?**
No. `obscura` is headless-only, so interactive Manual Solve sessions run with `camoufox` or `patchright`.

**What happens if my upstream proxy goes offline?**
All worker traffic (browser launches, cookie pre-checks, and egress lookups) goes through the configured upstream proxy with strict kill-switch behavior; requests fail rather than falling back to a direct connection.

**Why is WebGL blocked, and do I need a GPU for the browser container?**
Most sites need no GPU. With software WebGL, Cloudflare accepts the checkbox click and then shows the challenge again, so Mendarr starts Camoucat with WebGL blocked, which passes. A GPU helps only `patchright`: Camoucat draws on a virtual X display (Xvfb), whose OpenGL is software even with `/dev/dri` passed in. If a site needs real WebGL, [pass a GPU](#gpu-for-webgl-optional) and use `patchright` for that site. If it only needs WebGL to be present (no challenge), turn Camoucat's WebGL on in the **Browser** card of the site's plugin page (or set `domains.<domain>.webgl: true` in `mendarr.yml`). To check the renderer, open https://webglreport.com/ in Manual Solve and read *Unmasked Renderer*: `ANGLE (…, Vulkan …)` is the GPU, `SwiftShader` or `llvmpipe` is software.

**Can I store updated browser builds on an external drive?**
Yes. Bind-mount a host directory to `/data/backends` on a Linux filesystem (`ext4`, `btrfs`, or `xfs`—not FAT32/exFAT/NTFS, as symlinks and executable permissions are required), owned by UID/GID `1000:1000` (`sudo chown 1000:1000 /path/to/mendarr-backends`), and ensure it is mounted without `noexec` before Docker starts.

---

### Notes

Built and maintained with the help of AI.
