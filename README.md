# Locket

[![test](https://github.com/gyf2026/locket/actions/workflows/test.yml/badge.svg)](https://github.com/gyf2026/locket/actions/workflows/test.yml)
[![release](https://github.com/gyf2026/locket/actions/workflows/release.yml/badge.svg)](https://github.com/gyf2026/locket/actions/workflows/release.yml)

**Keep decisions, project history and personal memories on your own computer or server. Let authorized AI assistants pick up where you left off.**

For example, after one assistant reports a design decision and Locket organizes it, another assistant can retrieve the decision over MCP, check the evidence and see whether it was confirmed. Each connection has its own access limits.

[Install the service](#native-backend-installer) and [connect an agent](#connect-an-agent-mcp). No recorder, microphone or dedicated device is required. To add conversations, choose an audio file, [desktop recorder](#local-use-with-locket-recorder), browser or compatible device.

[中文说明](README.zh-CN.md) · [Capabilities (Chinese)](docs/CAPABILITIES.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Privacy](docs/PRIVACY.md) · [API contract](docs/API_CONTRACT.md) · [Glossary](docs/GLOSSARY.md) · [Changelog](CHANGELOG.md)

| First-run setup | A day of memories |
|---|---|
| ![Admin console: pick a model provider](docs/images/console-overview-en.png) | ![Memories: summary with to-dos, topics and people](docs/images/console-memories-en.png) |

## Ways to use Locket

- **Hand work across AI clients.** Use MCP to share project progress, decisions, blockers, and next steps, or to read and write authorized memory categories. This works without enabling audio capture.
- **Find files by source and date.** Manually scan a registered directory with `locket inputs`. Filter authorized JPEG and PNG events by capture date or import time over MCP. Reading originals requires a separate grant.
- **Capture speech.** Use your computer microphone, the macOS or Windows recorder, a phone browser over HTTPS, a compatible xiaozhi or ESP32 device, an audio file, or a custom PCM stream. The desktop and phone recorders can buffer short outages and upload later.
- **Build a searchable journal.** Turn transcripts into conversation summaries, decisions, commitments, and a profile. Browse by date, topic, person, or source. Keep notes, correct memories, and restore earlier revisions. Configure a local or cloud language model for automatic organization and Q&A.
- **Run it on your own system.** Use a native macOS, Windows, or Linux service or deploy with Docker. Back up SQLite for project history, use JSON archives for selected memories, transcripts, voiceprints, and settings, and move audio files separately. See the [complete capabilities guide (Chinese)](docs/CAPABILITIES.zh-CN.md).

## Feature & Support Matrix

| Area | Current Support |
|---|---|
| **OS & Deployment** | **macOS** (Apple Silicon / Intel native), **Windows 11** (native logon background service without console window), **Linux** (systemd user service), **Docker** (cross-platform compose deployment) |
| **Releases & Auto-Update** | Official GitHub Releases starting at **`v1.0.0`**. Native deployments check GitHub every 6h and support **one-click update** in the TopBar / **System** page (SHA-256 verification, automatic DB backup, rollback on failure; preserves `data/`, `locket.toml`, `.env`, `.venv/`, local models; optional mirror prefix). Docker deployments display the `docker compose` upgrade command. |
| **Audio Inputs** | Laptop mic (`sources.mic.auto_start` defaults to `false`, opt-in), phone browser (QR code over HTTPS), xiaozhi official firmware & ESP32-S3 Cube recording firmware, custom PCM WebSocket (`/ws/audio`), audio file ingestion; supports simultaneous sources, **per-input pause**, and **automatic overlap deduplication** (`heard_by`) |
| **Speech & Voiceprint** | On-demand local ASR from the Speech Recognition page: **SenseVoiceSmall-int8** (Mandarin/Cantonese/English/Japanese/Korean) or **Faster Whisper** models, plus opt-in cloud ASR; local **CAM++** speaker recognition with both general and device-specific voice samples |
| **Models & search** | Use compatible local or cloud language models by task. Keyword search works independently. Semantic search accepts the recommended encoder or a compatible local ONNX directory. |
| **Supported MCP Clients** | Guided setup for **Kiro, Claude Code, Cursor, VS Code, Codex, Antigravity, WorkBuddy, Doubao Work, Xiaodou, Muse, OpenClaw, DeepSeek Harness, Hermes, Windsurf, Trae, Gemini CLI, Cherry Studio**, plus **universal Streamable HTTP & stdio** MCP instructions |
| **Cross-Client Sync & Safety** | Granular per-category read/write scopes + `delete:own` vs. `admin` + `delete:any`; repository fingerprint normalization & event-time replay (`occurred_at`); pre-storage redaction of secrets/tokens/code blocks; live push of **global instructions / per-agent prompts / sync rules** via `_locket_update`; **on-demand reads** and an initial baseline for connections with `sync:initial` or `admin` |

## Highlights

- **Check evidence on demand.** Search existing facts by project, person or date. Keyword lookup works independently. Organizing new material and answering questions require a configured language model.
- **Choose where data goes.** Local transcription runs on the server. Uploading recordings to a remote server transfers audio off the recording device. Cloud transcription, language processing and narration require consent. Raw audio defaults to 24 hours of retention, with exceptions for saved and failed clips.
- **One MCP, live configuration sync.** Each agent has its own scoped token. When you update **Global Agent Instructions**, per-agent prompts, or sync policies in the console, connected clients automatically discover the update via `_locket_update`, `policy_version`, and `pending_actions` on their next session or tool call—no re-pasting prompts required.
- **On-demand reads on first connection.** Agents without baseline access query only what the current task needs. Connections with write scopes get a separate one-time task to report missing local items completed within the connection’s backfill window (30 days by default). Grant `sync:initial` for one baseline. The server removes it on acknowledgement. Existing `admin` grants still work.
- **Pick up where you left off.** `get_handoff` resolves repository fingerprints, and the context layer enforces `event_at` vs. `due_at` ordering so backfills never overwrite newer decisions and resolves entities deterministically without LLMs on the read path (`ambiguous` / `unmatched` candidates instead of guessing).
- **Check facts against their sources.** Ordinary reports enter the organization queue. Accepted structured items from project-restricted connections become proposals directly. Check the origin and evidence before treating a fact as personally confirmed.
- **Choose inputs and outputs independently.** Recording, speaker identification, directory metadata and narration are separate options. Pairing a recorder leaves narration off.

## What It Does

- **Journal** at `http://localhost:8765/` for a local install. Browse the timeline, recordings, Agent reports, projects, and people. In **Overview** or **To-do**, mark a task done and reopen it from **Done**. Your tasks and other people's commitments are tracked separately.
- **Project history across Agents.** Open **Journal → Projects** to see the latest report from each Agent client. Drag a project onto the one you want to keep, or select **Merge projects**, then review both sides and confirm. Rename a project from its detail page. Project IDs, full repository addresses, and confirmed aliases help Locket keep later reports under the same project, even when a client still uses an old name.
- **Organization and review.** Open **Needs review** to check suggestions and their supporting evidence. The overview also shows failed organization jobs, with controls to retry or dismiss individual items. Dismissing a reminder preserves its source material.
- **Console.** Configure recording devices, network access, transcription, voiceprints, organization models and rules, Agent connections, backups, and updates. The web interface supports English and Chinese.
- **Granular MCP Permission Model**:
  - Independent `read` / `write` scopes across `profile`, `work`, `commitments`, `memory`, and `transcript`.
  - Independent sensitive data scopes (`sensitive:write`, `sensitive:read`, `sensitive:edit`, all off by default); sensitive facts are never hidden from the owner in the web UI (tagged only).
  - **Access & activity** lets you limit an Agent to selected projects, restrict individual facts, pause or expire credentials, and review MCP activity and grant changes. Capabilities such as fact review, project management, and device management can be delegated separately.
  - Split deletion safety: `delete:own` (records created by the token) vs. `admin` + `delete:any` (records from any source, after explicit user confirmation).
  - Automatic server-side redaction scrubs API keys, Bearer tokens, credentialed URLs, private keys, and long code blocks before writing MCP records.
- **MCP Tools, Resources & Prompts**:
  - **Discovery & Sync**: `get_my_permissions`, `get_status`, `list_sources`, `ack_sync_status`; MCP Resources `locket://instructions/{lang}`, `locket://policy/{lang}`; MCP Prompt `locket_rules`.
  - **Context, Facts & Evidence**: `report`, `query_facts`, `resolve_entity`, `get_evidence`, `get_handoff`, `list_changes`, `confirm_fact` (`review:manage` or `admin`), `update_fact`, `delete_fact`, `search_transcript`, `get_conversation`.
  - **Management tools** cover settings, organization rules, devices, individual failed materials, memory revisions, commitments, and Agent grants. The available tools depend on the connection's current grants. Credential rotation and revocation are limited to the creator or owner.
- **Cross-Platform Export & Import**: Migrate memories, transcripts, voiceprint samples, and system settings as UTF-8 JSON archives between macOS, Windows, and Linux via **System → Import & Export**.

Live capture supports audio. Directory indexing reads JPEG and PNG metadata. MCP image uploads, visual content recognition and video capture are unavailable.

## Quick Start (No Hardware Needed)

### Connect an agent without recording

1. Install the core service with the [native installer](#native-backend-installer) or [from source](#backend-install-from-source-git). Skip recording components and model downloads if you do not need them.
2. Create a connection with the permissions needed for the task. Check `get_my_permissions`, then use `get_handoff` to resume an existing project.
3. To turn new reports into facts, configure a local or approved cloud language model. A `pending` response confirms receipt only.

### Local use with Locket Recorder

1. Download **Locket Recorder** from [GitHub Releases](https://github.com/gyf2026/locket/releases/latest). On macOS, choose the ZIP for Apple Silicon (`arm64`) or Intel (`x64`), extract it, and open **Locket Recorder.app**. On Windows, run `recorder-locket-windows-x64-setup.exe`.
2. Select **Use local server**. If Locket is already running locally, the recorder connects to it. Otherwise select **Install & start**. The recorder downloads the official backend for your system, verifies its checksum, and starts it on `127.0.0.1:8765`.
3. Open the local console at [localhost:8765](http://localhost:8765/) to configure transcription, organization, or Agent connections. To use the recorder, select **Start recording and uploading** and grant microphone access. Use **Check for updates** in the console to pick up newer backend-only releases.

### Remote and cloud deployment

1. Install and start the backend on the host. Use the native backend installer below, or follow the [Docker instructions](#docker).
2. Open the console through an address reachable from your devices. For remote access, configure Tailscale or an HTTPS reverse proxy. Before exposing the service publicly, enable [Public Access Protection](#public-access-protection).
3. To connect a desktop recorder, go to **Console → Recording & Devices → Add Mac** or **Add Windows**, select the reachable address, and generate a one-time pairing link. Paste it into **Connect to another device** in Locket Recorder. For an Agent-only setup, connect through [MCP](#connect-an-agent-mcp).

### Native backend installer

Use this route for a standalone server, a Linux desktop, or a command-line installation.

macOS or Linux:

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket/main/install.ps1 | iex"
```

The installer sets up [uv](https://docs.astral.sh/uv/) (which brings Python 3.12), downloads Locket to `~/Locket` (no git required), installs dependencies, optionally configures the background logon service, and opens the console. Re-running upgrades Locket while keeping your data, config, and API keys. Set `LOCKET_HOME` to customize the install directory.

Background service management: `uv run --no-sync locket service install`, `start`, `stop`, `status`, `uninstall` (or toggle in **Privacy & General**).

### Backend install from source (git)

Requires [git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/).

#### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # install uv, then open a new terminal
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve     # starts server and opens the admin console
```

Grant microphone permission to your terminal app if you enable the laptop mic.

#### Windows (PowerShell)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone https://github.com/gyf2026/locket.git
cd locket\server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve
```

Allow "Private networks" if Windows Defender Firewall prompts for Python.

#### Linux

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve
```

### Optional components

The commands above install the core service. For meeting transcription, run `uv run --no-sync locket features --scenes agent meetings --install` in `server`, restart the service, then select a local model or configure cloud transcription. Add `--enable mic` for a host microphone (Linux also needs `libportaudio2`). Add `--semantic-runtime` for semantic search. Model downloads are separate.

Narration defaults to off. Enable the console or individual approved ESP32 devices separately. Console playback works independently of recording and voiceprints. Pairing a device leaves narration off. Inspect selections with `uv run --no-sync locket features` and task endpoints with `uv run --no-sync locket model-routes`.

### First-run configuration

- **Safe startup defaults**: `sources.mic.auto_start` and eager ASR download are disabled by default so starting Locket won't open your mic or download large models unexpectedly. When ready for local transcription, select and download **SenseVoiceSmall-int8** or a **Whisper** model on the **Speech Recognition** page (or set `HF_ENDPOINT=https://hf-mirror.com` in mainland China).
- **Enable organization and Q&A.** In Organization settings, choose an organizing model such as GLM, DeepSeek, OpenAI, OpenRouter, or local Ollama. For a cloud provider, review the data disclosure prompt. When running the server by hand on a headless host, use `uv run --no-sync locket serve --no-browser`.
- **Voiceprints**: Enroll general or device-specific samples on the **Voiceprint** page. Pause any input or all inputs anytime from the top bar.

## Long-term Profile, Recent Focus, and Memory Rules

- **Long-term profiles** preserve preferences, habits and constraints. A `pending` report still needs organization. Review the history and evidence when checking a profile.
- **Facts & evidence layer** uses `query_facts` and `get_handoff` without calling an LLM on the read path; `report` submits structured facts or freeform text for background organization.
- In **Journal → Organization settings → Memory model rules**, edit the built-in guidance for summaries, profiles, recent focus, and commitment review. Saving takes effect on the next run. **Restore repository rules** fetches the latest rules on the official `main` branch. A failed fetch preserves the saved rules.

## Releases & Online Updates

- **Official release channel**: Checks GitHub Releases every 6 hours (skipping drafts and pre-releases). Sends only read-only public requests with zero personal, device, or usage telemetry.
- **One-click auto-update (Windows, macOS, Linux native)**: When a newer official release exists, a clickable update badge appears in the console header. Under **System & Data → Privacy & General**, you can view release notes and start an update. The updater verifies the release checksum, backs up the database before replacing program files, and preserves data, configuration, and local models. It can resume interrupted downloads, accept cancellation before file replacement, and restore a recent version from a saved snapshot.
- **Mirror & opt-out**: Configure an optional GitHub download mirror prefix or disable automatic checks in **System** (or `[updates]` in `locket.toml`).
- **Docker.** If you deploy a prebuilt image, pull that image and recreate the service. If you use this repository's Compose file, update your checkout and run `docker compose up -d --build`.

## Connect an Agent (MCP)

### One-click & universal setup

In **Agents & tokens**, pick your client and click **Create and connect**. Locket creates a scoped token, generates client-ready configuration, and builds a tailored prompt:

- **Deep links & CLI installers**: One-click install links / JSON for Kiro, Cursor, and VS Code; terminal commands for Claude Code, Codex, and Gemini CLI.
- **Desktop & partner clients**: ready-to-paste configurations and paths, including **WorkBuddy** at `~/.workbuddy/mcp.json` (`mcpServers` + `type: streamableHttp`), **OpenClaw** under `mcp.servers` with `transport: streamable-http`, **DeepSeek Harness** appended as a top-level array item in the active profile's `cordis.patch.yml` (`- insert: [{ id, name: "@deepseek-ai/dsh-mcp-client", config: { serverName, transport: "streamable-http", url, headers } }]`), plus Antigravity, Doubao Work, Xiaodou, Muse, Hermes, Windsurf, Trae, Cherry Studio, and more.
- **Local configuration paths**. The console shows the file it writes. On Windows, Claude Desktop setup prefers an initialized MSIX configuration directory. TRAE uses the installed edition's user config. With multiple editions, open the target app’s configuration and import the entry there. VS Code supports its editor-managed file and recognizes `COPILOT_HOME` or an existing native Copilot user config.
- **Universal HTTP & stdio templates**: Connect any custom agent or framework supporting **Streamable HTTP** (`http://127.0.0.1:8765/mcp` or LAN / Tailscale / public URL with `Authorization: Bearer <token>`) or **stdio** (`uv run --no-sync --directory <server-dir> locket mcp` with `LOCKET_TOKEN=<token>`).

Without a browser (e.g., Docker), manage connections via CLI (`docker compose exec locket locket connect add codex --via tailscale`, `list`, `rotate`, `revoke`, `options`) or `admin`-scoped MCP tools.

### First Connection and Incremental Sync

1. **First connection.** Agents read on demand by default. If a connection has `sync:initial` or `admin` and receives an `initial_full_sync` action, the Agent pulls baseline data within its granted read scopes.
2. **Confirm transition**: Once finished, the Agent calls `ack_sync_status(mode="initial_full", initial_sync_completed=True)` so Locket records `initial_sync_completed_at`, `initial_sync_scopes`, and baseline `last_sync_cursor` (shown as **Incremental sync** in the console).
3. **Local history backfill.** The separate `initial_history_backfill` action lists the configured time window and authorized write categories. Set the number of days when creating or editing the connection (default 30). Review locally completed items and report missing non-sensitive summaries. Confirm completion with `ack_sync_status(mode="initial_history_backfill")`.
4. **Ongoing incremental sync & live config discovery**: Subsequent runs operate incrementally via `sync_policy` (`recommended_since` lookback window, per-turn `turn` updates, scheduled `digest` catch-ups, or automatic profile observations). Whenever console global rules, agent prompts, or sync rules change, connected clients receive `_locket_update` on their next tool call and refresh `instructions` + `pending_actions` automatically.

### Token lifecycle, console password, backups & encryption

- **Delete = revoke.** Deleting a connection revokes its token: the device or agent can no longer connect, records it already reported are kept, and you must generate a new token to reconnect. The console can reveal a connection's plaintext token (loopback owner only) for copy or recovery; tokens never appear in logs or JSON exports.
- **Console access password.** Off by default. Set one under **System → Privacy & General** (or run `locket access set-password`). Once set, the console requires a password login even on `localhost`, and deleting more than 10 records in one batch asks for it again. Admin MCP tools never expose range or bulk deletion.
- **Automatic backups.** Locket writes an automatic snapshot every 12 hours into `backups/` and keeps the latest few. Snapshots include the tokens table (with usable secrets), so treat backup files as secrets and never share them.
- **Database encryption.** Run `locket db encrypt` to migrate the SQLite database to an encrypted SQLCipher file (`data/.dbkey`, mode 0600). This requires the optional `sqlcipher3-binary` package; if it is not installed, Locket keeps running on a **plaintext** SQLite database and the console/diagnostics report that encryption is unavailable. Always back up before migrating.

### Install the Agent Skill

[`skills/locket/SKILL.md`](skills/locket/SKILL.md) follows the open [Agent Skills](https://agentskills.io) format and documents on-demand reads, authorized baseline and incremental sync, and timestamp handling:

| Client | macOS / Linux | Windows (PowerShell) |
|---|---|---|
| Kiro | `cp -r skills/locket ~/.kiro/skills/` | `Copy-Item -Recurse skills\locket $HOME\.kiro\skills\` |
| Claude Code | `cp -r skills/locket ~/.claude/skills/` | `Copy-Item -Recurse skills\locket $HOME\.claude\skills\` |
| Codex / Antigravity / other Agent Skills clients | `cp -r skills/locket ~/.agents/skills/` | `Copy-Item -Recurse skills\locket $HOME\.agents\skills\` |

## Phone, Xiaozhi, and ESP32

Open **Recording & Devices** in the console:

- **Add Phone**: configure HTTPS access, scan the QR code in a mobile browser, and let Locket pause/resume the mobile mic automatically.
- **Add Xiaozhi.** Enable device input and pair via the setup URL or LAN activation code. Spoken answers require read access, a configured Q&A model and narration enabled for that device.
- **Add ESP32**: flash the [Xiaozhi Cube ESP32-S3 16 MB recording firmware](firmware/esp32s3-xingzhi-cube-1.54tft-wifi/), monitor connection status and segment upload state in the console, and configure device offline cache limits (`ESP32_CACHE_MAX_MINUTES`).
- **Custom Audio**: stream 16 kHz, 16-bit mono PCM to `/ws/audio` with a write-scoped token.

### Public Access Protection

Create an owner token (`locket token add console-owner --scope owner`) and enable **Public Access Protection** (or `[access].require_token = true` / `LOCKET_ACCESS_REQUIRE_TOKEN=true`) before exposing Locket through Funnel or an HTTPS reverse proxy. When enabled, loopback requests also require an appropriately scoped token.

### Other CLI Commands

```bash
uv run --no-sync locket ask "what did I promise Alice?"    # natural-language search; asks before deleting
uv run --no-sync locket ingest meeting.m4a --summarize      # ingest a local audio file
uv run --no-sync locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run --no-sync locket backup                              # consistent online SQLite backup
uv run --no-sync locket status                              # inspect service and module health
```

### Restore a database snapshot
Download a SQLite snapshot from **System → Backups and Trash**. Restore validates the snapshot and requires a new data directory.

```sh
uv run --no-sync locket backup --restore "./backup.sqlite3" --into "./locket-restored"
LOCKET_DATA_DIR="./locket-restored" uv run --no-sync locket serve --no-browser
```

On Windows PowerShell, set `$env:LOCKET_DATA_DIR = "./locket-restored"` before starting. Stop any old instance using the same port. The snapshot includes transcripts, memories and projects. Move original audio, service configuration and model files separately.

## Docker

The default build installs core libraries. Set `LOCKET_EXTRAS="--extra sensevoice --extra semantic"` before building for local transcription and semantic search. Add `--extra images` for directory metadata. Select models separately and register mounted directories using their in-container paths.

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (macOS, Windows) or Docker Engine (Linux), then run from the repository root:

```bash
git clone https://github.com/gyf2026/locket.git && cd locket
cp locket.env.example locket.env      # optional (Windows: copy locket.env.example locket.env)
docker compose up -d --build
docker compose exec locket locket token add me --scope owner
```

Open `http://localhost:8765/` and sign in with the `owner` token. Data, models, and config persist in the `locket-data` named volume across `docker compose down`. Containers cannot access the host microphone; use phone, ESP32, audio file ingestion, and multi-agent MCP memory.

### Docker networking and device setup

- **Console access**: Publishes port `8765` by default; if remapped on the host, use the mapped host port across browsers, devices, and tunnels.
- **LAN pairing**: Set your Docker host's LAN URL (e.g. `http://192.168.1.20:8765`) under **Network Access → LAN access**, then generate one-time setup links for Xiaozhi or ESP32.
- **Public pairing**: Enable **Public Access Protection** (or `LOCKET_ACCESS_REQUIRE_TOKEN=true`), forward Tailscale Funnel (e.g. `tailscale funnel --bg --https=8443 http://127.0.0.1:8765`) or an HTTPS proxy, save the public URL in **Network Access → Remote access over HTTPS**, and use it for phone QR codes and remote devices.
- **Persistence**: Console URLs save to `/data/locket.toml` immediately; `LOCKET_ACCESS_DOCKER_LAN_URL` and `LOCKET_ACCESS_PUBLIC_URL` in `locket.env` take precedence.

## Privacy, Portability & Corrections

- **Privacy.** See the [privacy guide](docs/PRIVACY.md). Remove secrets before reporting even when automatic redaction is available. The database holds recoverable tokens and defaults to plaintext.
- **Encryption & backups**: The database can be encrypted with SQLCipher via `locket db encrypt` (needs the optional `sqlcipher3-binary`; otherwise it stays plaintext). Automatic snapshots every 12 hours include the tokens table, so treat them as sensitive and never share them.
- **Portability**: Export or import memories, transcripts, voiceprint samples, and settings as UTF-8 JSON across Windows, macOS, and Linux in **System → Import & Export**.
- **Corrections & learning**: Click **Correct** on any memory to tell the LLM what's wrong in plain language; verified corrections teach names, places, and terminology while preserving full version history for rollback.

## Repository Layout

- `server/` Python service (FastAPI, MCP SDK, optional inference libraries) and built Web Console (`src/locket_server/web/`)
- `web-ui/` React + TypeScript + Tailwind Web Console source
- `firmware/` ESP32-S3 recording firmware builds & flashing guides
- `.kiro/` engineering guidance and verification hooks
- `docs/` architecture, permissions, API and development guides
- `skills/locket/` portable Agent Skill for cross-client sync and catch-up
- `install.sh`, `install.ps1` one-line installers; `.github/workflows/` CI tests and `release.yml` release automation

## Development

```bash
cd server
uv sync --locked --group dev
uv run --no-sync pytest -q
uv run --no-sync pytest -m slow   # also runs real Whisper transcription tests
```

## Desktop recorder

The recorder and backend update independently. In **Version & updates**, **Client** updates the recording app on your computer, and **Backend** updates the connected Locket server if your connection has console access. See the [desktop recorder guide](desktop/README.md).

## License

[Apache License 2.0](LICENSE)
