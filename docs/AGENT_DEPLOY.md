# Deploy Locket with an AI Agent

Prefer the official scripts for both native server and Locket Desktop installation. Manual packages are a fallback because Windows SmartScreen or macOS signature checks may complicate setup. Check existing services first.


[中文版](AGENT_DEPLOY.zh-CN.md) · [README](../README.md) · [Privacy](PRIVACY.md) · [API contract](API_CONTRACT.md)

This playbook is for an AI Agent with shell access to the target machine (or Docker host) that has been asked to deploy **Locket Memory** (`gyf2026/locket-memory`).

This guide provides a **recommended 3-stage flow** — adapt it to the user's environment and explicit instructions (if the user already specified preferences such as Docker-only or skipping Locket Desktop, follow them directly):
1. **Stage 1 (fully automatic):** Run preflight checks, install and start the Locket backend non-interactively, and verify it with machine-readable checks. Avoid stopping for routine prompts or launching GUI installers during Stage 1.
2. **Stage 2 (ask the user):** On macOS or Windows, ask whether the user wants to install the optional **Locket Desktop** desktop client via the official installer script. Skip on Linux/headless/Docker.
3. **Stage 3 (ask the user):** Ask whether the user wants to **self-configure in the Web Console** or **configure interactively through you (the Agent)**.

> [!IMPORTANT]
> **Language:** Always communicate with the user in the user's own language throughout all stages — status reports, Stage 2/3 prompts, cloud consent notices, and troubleshooting — regardless of which language edition of this guide you read.

---

## Role routing

| Role | Entry point | Purpose |
|---|---|---|
| **Deployment Agent** (host/Docker shell) | This document | Install, start, verify, and optionally configure a Locket backend and client |
| **Remote Admin Agent** (HTTPS API + Skill) | [`../skills/locket-admin/SKILL.md`](../skills/locket-admin/SKILL.md) | Diagnose alerts, retry failed materials, adjust allowed settings and grants (no SSH required) |
| **Ordinary Memory Agent** (MCP) | [`../skills/locket/SKILL.md`](../skills/locket/SKILL.md) | Resume projects, query/report facts, manage to-dos, check evidence and transcripts |

---

## Stage 1 — Fully automatic backend deployment

Once the user asks you to deploy Locket, complete this entire stage automatically before asking Stage 2 questions.

### 1.1 Preflight checks

Check whether Locket is already installed, running, or whether port `8765` is occupied:

**macOS / Linux:**

```bash
curl -fsS --max-time 2 http://127.0.0.1:8765/api/status || true
ls -la "${LOCKET_HOME:-$HOME/Locket}" 2>/dev/null || true
if command -v locket >/dev/null 2>&1; then locket service status || true; fi
```

**Windows (PowerShell):**

```powershell
try { Invoke-RestMethod http://127.0.0.1:8765/api/status -TimeoutSec 2 } catch {}
$target = if ($env:LOCKET_HOME) { $env:LOCKET_HOME } else { Join-Path $HOME "Locket" }
if (Test-Path $target) { Get-ChildItem $target -Force | Select-Object Name }
Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
  Select-Object LocalAddress, OwningProcess
```

Decision rules:
- **Already running and healthy:** Report the detected version, install path, and status. Do not overwrite or reinstall without asking the user.
- **Installed via git clone** (directory contains `.git`): Upgrade with `git pull` and `uv sync --locked --no-dev --inexact` inside `server/` instead of running `install.sh` / `install.ps1`.
- **Port `8765` held by an unknown process:** Report the owning PID and stop. **Never kill a process solely by port.**

### 1.2 Choose deployment path

- **Default (macOS / Linux / Windows):** Use the native backend installer (`install.sh` or `install.ps1`). Do **not** run `install-recorder.*` during Stage 1.
- **Docker:** Use Docker Compose only when the user asks for Docker or when deploying in a container environment.

### 1.3 Non-interactive backend installation & start

#### macOS / Linux

> [!IMPORTANT]
> When piping `curl` to `sh`, put environment variables **before `sh`** (not before `curl`) so `install.sh` receives them.

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | LOCKET_DEFAULTS=1 LOCKET_NO_START=1 sh
LOCKET_BIN="$HOME/.local/bin/locket"
"$LOCKET_BIN" service install
"$LOCKET_BIN" service start
```

- If `~/.local/bin` is not in `PATH` in a non-login shell, invoke `"$HOME/.local/bin/locket"` directly (or run `cd "${LOCKET_HOME:-$HOME/Locket}/server" && uv run --no-sync locket ...`).
- If `service install` / `service start` fails in a headless environment without LaunchAgent or systemd user session support, start the backend directly in the background and note it to the user:
  ```bash
  nohup "$LOCKET_BIN" serve --no-browser --log-file "${LOCKET_HOME:-$HOME/Locket}/server/data/locket.log" >/dev/null 2>&1 &
  ```
- Under Chinese locales (`zh*`), `LOCKET_DEFAULTS=1` automatically accepts `HF_ENDPOINT=https://hf-mirror.com` in `server/.env` (does not download any models).
- Optional environment variables for `install.sh`:
  - `LOCKET_HOME` — custom install directory (default `~/Locket`)
  - `LOCKET_REF` — branch or tag to install (default `main`)
  - `LOCKET_MIRROR` — HTTPS GitHub download mirror prefix (e.g. `https://ghfast.top`), or `none` to disable automatic mirror fallback
  - `LOCKET_SHA256` — expected archive SHA-256 checksum
  - `LOCKET_FRESH=1` — archive an existing installer-managed directory and start clean (only with explicit user request)

#### Windows (PowerShell)

```powershell
$env:LOCKET_NO_START = "1"
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.ps1 | iex"
$LocketBin = Join-Path $HOME ".local\bin\locket.cmd"
& $LocketBin service install
& $LocketBin service start
```

- Optional environment variables for `install.ps1`:
  - `LOCKET_HOME` — custom install directory (default `%USERPROFILE%\Locket`)
  - `LOCKET_REF` — branch or tag to install (default `main`)
  - `LOCKET_MIRROR` — HTTPS GitHub download mirror prefix, or `none` to disable fallback
  - `LOCKET_SERVER_PORT` — override listener port check (default `8765`)
  - `LOCKET_FRESH=1` — archive an existing installer-managed directory and start clean (only with explicit user request)
- The installer registers the Windows uninstall entry, creates a desktop shortcut, and installs the core service only.

#### Docker

```bash
git clone https://github.com/gyf2026/locket-memory.git && cd locket-memory
# Optional: cp locket.env.example locket.env
# Optional extras: export LOCKET_EXTRAS="--extra sensevoice --extra semantic"
docker compose up -d --build
```

- Available `LOCKET_EXTRAS`: `--extra sensevoice`, `--extra asr`, `--extra voice`, `--extra semantic`, `--extra images` (the container does not support `--extra mic`).
- `docker-compose.yml` binds `127.0.0.1:8765:8765` by default. For remote/LAN access, adjust the port mapping or place Tailscale / an HTTPS reverse proxy in front (after enabling public access protection).
- Containers support **Streamable HTTP MCP** (`/mcp`) only (not host stdio), and automatically address host Ollama at `host.docker.internal:11434`.

### 1.4 Automated verification

Run machine-readable checks and report the summary to the user:

**macOS / Linux:**

```bash
LOCKET_BIN="$HOME/.local/bin/locket"
curl -fsS http://127.0.0.1:8765/api/status
"$LOCKET_BIN" service status
"$LOCKET_BIN" status --json
"$LOCKET_BIN" doctor --json
```

**Windows (PowerShell):**

```powershell
$LocketBin = Join-Path $HOME ".local\bin\locket.cmd"
Invoke-RestMethod http://127.0.0.1:8765/api/status | ConvertTo-Json -Depth 5
& $LocketBin service status
& $LocketBin status --json
& $LocketBin doctor --json
```

**Docker:**

```bash
docker compose ps
curl -fsS http://127.0.0.1:8765/api/status
docker compose exec locket locket status --json
docker compose exec locket locket doctor --json
```

Report briefly:
- Running version and install path (or Docker container state)
- Web Console URL (`http://localhost:8765/`)
- Any `warn` / `error` items from `doctor --json` (note: an unconfigured LLM is normal right after Stage 1)

---

## Stage 2 — Ask whether to install the Locket Desktop client (script-based)

- **On macOS or Windows:** Ask the user explicitly whether they want to install **Locket Desktop** (the optional desktop app for local server installation, voice capture, offline uploads and updates; not needed if they only want MCP cross-agent memory).
- **On Linux, headless servers, or Docker:** Briefly note that Locket Desktop is for macOS and Windows only, and skip directly to Stage 3.

If the user confirms installation, run the official installer script (avoids unsigned app Gatekeeper/SmartScreen warnings and verifies SHA-256 checksums):

**macOS:**

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.sh | sh
```

**Windows (PowerShell):**

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.ps1 | iex"
```

Supported environment variables for both scripts:
- `LOCKET_MIRROR` — HTTPS download mirror prefix (or `none`)
- `LOCKET_VERSION` — specific release tag (default `latest`)
- `LOCKET_NO_START=1` — skip launching the app after installation
- `LOCKET_FULL_INSTALL=1` — skip incremental `app.asar` update and install the full package

After installation, note that Locket Desktop automatically detects the local server on `127.0.0.1:8765`. For a remote backend, pair it using a one-time link from **Console → Features → Terminals → Add device**.

---

## Stage 3 — Ask configuration mode: Web Console vs. Agent interactive setup

After Stage 2 finishes (or is skipped), explicitly ask the user to choose:

1. **Option A — Self-configure in the Web Console**
   - Give the user `http://localhost:8765/`.
   - **Docker only:** Provide or run (with user awareness) the owner token command so they can sign in:
     ```bash
     docker compose exec locket locket token add console-owner --scope owner
     ```
     Remind them to save the token privately and never share it.
   - Point them to the three main setup pages:
     - **Features → Models → Quick Setup** (optional scenes & runtimes)
     - **Features → Models → Memory organization** (LLM for automatic organization, summaries & Q&A)
     - **Features → Agents** (create scoped MCP connections for each AI client)

2. **Option B — Interactive configuration through the Agent**

   #### Local Admin API hot-configuration channel

   Once the backend is running on localhost, you can manage almost all Web Console settings directly through `http://127.0.0.1:8765/api/admin/*` (with `X-Locket-Admin: 1`, and `Content-Type: application/json` for writes) instead of manually editing TOML files. Calls go through the same validation, hot-reload, and audit logging as the Web Console:

   - While neither a console password nor `require_token` is enabled, loopback requests (`Host: 127.0.0.1:8765` or `localhost:8765`) run as `OWNER`.
   - When `require_token = true` (e.g., Docker or public access protection) or a console password is set, pass `Authorization: Bearer <owner_token>` alongside `X-Locket-Admin: 1` (after confirming with the user before creating or using an `owner` token).

   | Console area | Local Admin API / CLI |
   |---|---|
   | Features & recommended models | `GET /api/admin/features`, `POST /api/admin/features`, `POST /api/admin/features/prepare` (or `locket features --install`) |
   | LLM, fallbacks, task routing & rules | `POST /api/admin/llm`, `/llm/test`, `/routes`, `/routes/test`, `/summarize_rules`, `/context_rules`, `/memory_rules`, `/update/rules` |
   | ASR & semantic search | `POST /api/admin/asr/local`, `/asr/cloud`, `/asr/mirror`, `/audio_model/download`, `/search_settings`, `/search_settings/download`, `/features/search-model` |
   | Local client detection & MCP setup | `GET /api/admin/connections/detect_local`, `POST /api/admin/connections`, `/connections/apply_local` (`install_skill` defaults to `true`), `/agents/access`, `/agents/global_instructions`, `GET/POST /api/admin/oauth/clients`, `POST /api/admin/oauth/clients/delete` (or `locket connect add ... --json`, `locket oauth add/list/delete --json`) |
   | Capture, devices, pairing & narration | `GET /api/admin/audio/devices`, `POST /api/admin/mic`, `/devices/esp32_cache`, `/devices/setup`, `/desktop/pair`, `/phone`, `/recorders/pair`, `/narrate` |
   | Network & public access | `GET /api/admin/access`, `POST /api/admin/access/lan`, `/access/tailscale`, `/access/docker_lan_url`, `/access/public_url`, `/access/enable_protection`, `/access/require_token` |
   | Directory inputs & system maintenance | `POST /api/admin/inputs`, `/inputs/{id}/scan`, `/inputs/{id}/grant` (or `locket inputs ...`); `POST /api/admin/general`, `/autostart`, `/session/set-password`, `/update/check`, `/update/apply`, `/backups/create`, `/archive/export`, `/restart` |

   Walk through each step below one decision at a time, confirming with the user before applying changes:

   **Step 3.1 — Optional features & runtimes**
   - Inspect current selections with `GET /api/admin/features` or `locket features`.
   - Default install is core-only (sufficient for cross-agent memory, to-dos, and facts).
   - If the user wants extra capabilities, either call `POST /api/admin/features/prepare` (prepares runtimes and recommended models for selected scenes) or run the CLI for runtimes only:
     ```bash
     locket features --scenes agent meetings --install
     # Optional flags: --enable mic (Linux also needs libportaudio2), voiceprint, devices, images
     #                 --semantic-runtime (optional local semantic search runtime)
     ```
     Restart the service after CLI runtime installation (`locket service stop && locket service start`). Local ASR / voiceprint / semantic model weights can be downloaded via `/api/admin/audio_model/download` / `/api/admin/search_settings/download` or in the Web Console (with `HF_ENDPOINT=https://hf-mirror.com` in `.env` if needed) once confirmed by the user.

   **Step 3.2 — Language model for automatic organization & Q&A (optional)**
   - Note that direct to-dos (`create_todo` / `list_todos` / `update_todo`) and reading existing facts work **without** an LLM. Automatic organization, summaries, and Q&A require one.
   - Ask whether the user wants local Ollama or a cloud provider (`glm`, `deepseek`, `openai`, `openrouter`, `custom`).
   - **Before enabling any cloud provider:** Explain clearly that transcripts/materials sent for organization will leave the host, and obtain explicit user confirmation (`consent: true`).
   - **You may configure the provider, model, and API key directly once the user explicitly confirms** — either via `POST /api/admin/llm/test` + `POST /api/admin/llm` (recommended, hot-applies), or by writing `<server>/.env` (mode `0600`, using `LOCKET_KEY_GLM`, `LOCKET_KEY_DEEPSEEK`, `LOCKET_KEY_OPENAI`, `LOCKET_KEY_OPENROUTER`, or `LOCKET_LLM_API_KEY`) and `[llm]` in `locket.toml`. If the user prefers not to share a key in chat, guide them to **Console → Features → Models → Memory organization** or `locket llm setup` in their own terminal. Never echo secrets back in logs/summaries or commit them. Verify connectivity with `POST /api/admin/llm/test` or `locket doctor --probe --json` after consent.

   **Step 3.3 — Connect AI client(s) & install Skill(s)**
   - Ask which client(s) to connect and what permission tier they want.
   - On the local host, you can inspect installed clients via `GET /api/admin/connections/detect_local` and write their MCP config + bundled Skill in one step via `POST /api/admin/connections/apply_local` (with user confirmation).
   - Supported client IDs: `kiro`, `claude-code`, `claude-desktop`, `cursor`, `vscode`, `codex`, `antigravity`, `workbuddy`, `doubao-work`, `xiaodou`, `muse`, `openclaw`, `windsurf`, `trae`, `gemini-cli`, `cherry-studio`, `deepseek-harness`, `hermes`, `other`.
   - Check available endpoints with `GET /api/admin/connections/options` or `locket connect options`.
   - **Important default difference:** The Web Console defaults new connections to report-only, while CLI `locket connect add` defaults to `read,write` and `locket token add` defaults to `read`. Always pass `--scope` explicitly:
     - To-do handoff trial (no LLM required): `--scope commitments:read,commitments:write`
     - Report-only: `--scope work:write,memory:write`
     - Standard read/write: `--scope read,write`
     - Full delegable admin (explicit confirmation required; includes sensitive scopes and cross-source delete, excludes `owner`): `--manager`
   - Or generate machine-readable setup output via CLI:
     ```bash
     locket connect add <client> --scope <scopes> --via local --json
     ```
     (For Docker: `docker compose exec locket locket connect add <client> --scope <scopes> --via <via> --json`.)
   - Keep the returned token private, apply the client config with user approval, and ensure the bundled Skill is copied if not applied automatically:
     - Ordinary memory usage: `skills/locket/` → `~/.kiro/skills/`, `~/.claude/skills/`, or `~/.agents/skills/`
     - Remote management Agent (if configured): `skills/locket-admin/` → same skills directory
   - Verify the connection by having the client call `get_my_permissions` (or `create_todo` + `list_todos` if testing without an LLM).

   **Step 3.4 — Remote / public access (opt-in only)**
   - Configure LAN or internet access only if the user explicitly asks and confirms.
   - Before enabling `0.0.0.0`, Tailscale Funnel, or an HTTPS reverse proxy (via `POST /api/admin/access/*` or config):
     1. Create an owner token: `locket token add console-owner --scope owner`
     2. Enable `[access].require_token = true` (or `POST /api/admin/access/require_token` / `LOCKET_ACCESS_REQUIRE_TOKEN=true`)
     3. Restart if needed and verify unauthenticated requests are rejected.

---

## Confirmation guidance & safety practices

This guide does not block the Agent from configuring any supported Locket setting — sensitive, high-impact, and interactive steps are **allowed whenever the user explicitly confirms first** (just avoid performing them silently):

- **Allowed with explicit user confirmation:**
  1. **API keys & cloud data consent:** Configuring keys via `POST /api/admin/llm`, `POST /api/admin/asr/cloud`, or `<server>/.env` (mode `0600`) and setting `consent: true` — avoid echoing secrets back in logs/summaries and never commit them.
  2. **Host microphone, large model downloads & routing:** Enabling `sources.mic`, downloading local ASR/voiceprint/semantic model weights, or changing task routes and fallbacks.
  3. **Elevated grants, console password & external exposure:** Granting `--manager` or `owner` scopes, setting/changing the console password, or enabling LAN / Tailscale Funnel / public HTTPS access (create an `owner` token and enable `require_token = true` before exposing externally).
  4. **OAuth, pairing & physical/OS prompts:** Assisting with browser OAuth (e.g., OpenRouter login URL + callback code), generating QR or one-time pairing links (phone, desktop, ESP32), and guiding OS/hardware steps (mic permission prompt, voice sample recording, QR scan) where the user completes the physical/UI action and confirms.
- **Recommended safeguards:** Avoid killing unknown processes solely by port, avoid deleting existing user data directories without explicit confirmation, and never leak or commit credentials.

## Quick troubleshooting

- **Port `8765` already in use:** Inspect the owning process (`lsof -iTCP:8765 -sTCP:LISTEN` on macOS/Linux, `Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object LocalAddress, OwningProcess` on Windows). Stop a foreground Locket with Ctrl+C in its terminal; update a desktop-managed backend from inside Locket Desktop.
- **`locket: command not found`:** Call `~/.local/bin/locket` (Windows: `%USERPROFILE%\.local\bin\locket.cmd`) or run `uv run --no-sync locket` inside `~/Locket/server`.
- **GitHub download timeout:** Re-run the installer with `LOCKET_MIRROR=https://ghfast.top` (or another trusted HTTPS mirror prefix), or verify outbound access.
- **Headless `service install` unsupported:** Run `locket serve --no-browser --log-file ...` under your preferred supervisor (systemd system unit, tmux, Docker, etc.).
- **Uninstalling on Windows:** Back up data first, quit Locket Desktop, and uninstall `Locket Desktop` or `Locket Server` from Windows Installed apps (removing the server keeps data, settings, and models).
