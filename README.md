# Locket Memory

> Locket Memory (repository: `locket-memory`) — one local memory for all your AI agents.

[![test](https://github.com/gyf2026/locket-memory/actions/workflows/test.yml/badge.svg)](https://github.com/gyf2026/locket-memory/actions/workflows/test.yml)
[![release](https://github.com/gyf2026/locket-memory/actions/workflows/release.yml/badge.svg)](https://github.com/gyf2026/locket-memory/actions/workflows/release.yml)

**Keep decisions, project history and personal memories on your own computer or server. Let authorized AI assistants pick up where you left off.**

## Choose one installation path

1. **Have an AI assistant with terminal access?** Copy the prompt below.
2. **Installing yourself on Windows 11 or macOS?** [Download Locket Desktop](https://github.com/gyf2026/locket-memory/releases/latest) and select **Install server locally**. It handles voice capture, offline uploads and updates. AI memory works without a microphone. [Packages and scripts](#local-use-with-locket-desktop)
3. **Linux, server or Docker?** See [remote deployment](#remote-and-cloud-deployment) or the [native installer](#native-backend-installer). Already running? [Connect an agent](#connect-an-agent-mcp).

```text
Follow https://github.com/gyf2026/locket-memory/blob/main/docs/AGENT_DEPLOY.md
Check for existing installations, then install and verify the local Locket Memory server.
Ask whether I want Locket Desktop. Guide me through my first task and verify the result.
Ask before granting access, recording or sending data to cloud services.
```

Open [the local console](http://localhost:8765/) → **Getting started**. Choose **Shared tasks** and select the same preset when connecting an assistant. It allows reading and writing tasks, commitments and decision follow-ups. No model required.

[中文说明](README.zh-CN.md) · [Agent deployment](docs/AGENT_DEPLOY.md) · [Capabilities (Chinese)](docs/CAPABILITIES.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Privacy](docs/PRIVACY.md) · [API contract](docs/API_CONTRACT.md) · [Glossary](docs/GLOSSARY.md) · [Changelog](CHANGELOG.md)

### Try a cross-assistant handoff

Two assistants with to-do permissions are enough — no backend LLM is required. Ask assistant A to “create a to-do in Locket: check camera batteries on Friday”, then ask assistant B to “check my to-dos from Locket”. Verify the result under **Journal → To-do**.

| Goal | Where to start | Without a backend LLM |
|---|---|---|
| Manage to-dos directly | `create_todo`, `list_todos`, `update_todo` | Available immediately |
| Resume an existing project | **Projects**, or `query_facts`, `get_handoff`, `get_evidence` | Existing facts and evidence remain readable |
| Turn new chats into project progress | Report with `report`, check **Organize progress** | Reports are accepted; automatic extraction needs an organizer LLM |
| Review speech recordings | **Recording sources** for verbatim transcripts | Transcription needs its own ASR/speaker setup; summaries need a summary LLM |
| Ask your memories | **Ask** in the top bar | Needs a Q&A LLM; timeline browsing still works |

**Deployment Agents** can refer to the [recommended 3-stage deployment guide](docs/AGENT_DEPLOY.md). **Admin Agents** should read the [management guide](skills/locket-admin/SKILL.md). **Ordinary Agents** should read the [client usage guide](skills/locket/SKILL.md).

| First-run setup | A day of memories |
|---|---|
| ![Admin console: pick a model provider](docs/images/console-overview-en.png) | ![Memories: summary with to-dos, topics and people](docs/images/console-memories-en.png) |

## Quick Start (No Hardware Needed)

### Deploy with an AI Agent (Recommended for Automation)

Hand this repository and [`docs/AGENT_DEPLOY.md`](docs/AGENT_DEPLOY.md) ([中文版](docs/AGENT_DEPLOY.zh-CN.md)) to any AI Agent with shell access as a **recommended 3-stage guide** (adaptable to your explicit instructions):

1. **Automatically deploy & verify the backend** non-interactively (no GUI prompts, machine-readable checks via `/api/status`, `locket status --json`, `locket doctor --json`).
2. **Ask whether to install Locket Desktop** via the official script (`install-recorder.sh` / `install-recorder.ps1`) on macOS or Windows.
3. **Ask how to finish setup** — self-configure in the Web Console (`http://localhost:8765/`) or configure interactively with the Agent via the local `/api/admin/*` API or CLI (sensitive options allowed with your explicit confirmation).

The Agent always communicates with you in your own language throughout every stage.

Non-interactive backend install snippet (macOS / Linux):

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | LOCKET_DEFAULTS=1 LOCKET_NO_START=1 sh
"$HOME/.local/bin/locket" service install && "$HOME/.local/bin/locket" service start
```

### Platform usage

- **Windows 11 trial**. Run `install-recorder.ps1` from PowerShell to install and launch Locket Desktop, then choose **Install server locally** inside Locket Desktop. This keeps the desktop flow while avoiding SmartScreen friction from directly opening an unsigned installer.
- **macOS trial**. Run `install-recorder.sh` from Terminal to install and launch Locket Desktop, then connect or install the local server inside Locket Desktop. This avoids directly opening an unsigned `Locket Recorder.app`.
- **Linux**. Use the native installer below or the source installation instructions. Open `http://localhost:8765/` after the service starts.
- **Docker**. Follow the [Docker](#docker) section. Containers cannot read the host microphone by default, so use an Agent, phone browser, audio file, or compatible device.

Windows and macOS trial users do not need Git or Python. The command-line Locket Desktop installer downloads and verifies the desktop client, then Locket Desktop downloads and verifies the local backend when you confirm installation. For shared trials, prefer separate local installs. If people must access one instance, configure HTTPS or Tailscale, enable public access protection, and create separate least-privilege Agent connections. Never share the owner token or expose `http://127.0.0.1:8765` directly.

### Connect an agent without recording

1. Install the core service with the [native installer](#native-backend-installer) or [from source](#backend-install-from-source-git). Configure a local or approved cloud language model for memory organization and summaries. Recording components are optional.
2. Grant each agent its own permissions. The console defaults to report-only for new connections. Chat turns and daily memories share a grant separate from project progress. Reports may include original user messages. The tool list follows current grants and puts common tools first. Check identity and sync policy with `get_my_permissions`. Use `get_handoff` when resuming a project.
3. When authorized, use separate `report` items for user requirements and actual progress. `pending` confirms receipt. `organizer_model` reports the latest extraction status. Existing facts remain readable if inference fails.

Owners can select or create a project when creating a connection. Edit a connection to check successful calls under the current grant. If a stdio report returns `waiting_for=serve`, check the background service before doing anything else. The report is already stored.

In the material rules editor, customize **Project organization and consolidation** or choose **Update organizer rules**. To update MCP guidance, open **Agents** and select **Update MCP guidance** at the top. Updates fetch JSON from Locket’s main branch and keep local overrides. Restoring repository defaults clears material rule overrides. Reporting and handoff guidance and supported topic aliases refresh with policy. New tools or transport changes still require backend support.

### Local use with Locket Desktop

For upgrade compatibility, app files, scripts and downloads retain their Recorder names.

For Windows and macOS, the recommended way to install Locket Desktop is the command-line script:

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.ps1 | iex"
```

macOS (Terminal):

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install-recorder.sh | sh
```

After opening Locket Desktop, select **Install server locally** or **Start and connect to local server**, then open the console.

1. Download **Locket Desktop** from [GitHub Releases](https://github.com/gyf2026/locket-memory/releases/latest). On macOS, choose the ZIP for Apple Silicon (`arm64`) or Intel (`x64`), extract it, and open **Locket Recorder.app**. On Windows, run `recorder-locket-windows-x64-setup.exe`.
2. Check **Local server**. Select **Connect to local server** if it is running, or **Start and connect to local server** if it is installed but stopped. If no installation is detected, choose **Install server locally** and confirm the destination. The recorder downloads and verifies the official backend package, then starts it on `127.0.0.1:8765`.
3. Open the console from the recorder to configure transcription, organization, or Agent connections. When Funnel is enabled, the recorder can pair automatically with the local server it installed. If a console password is set, sign in through the browser. To use the recorder, select **Start recording and uploading** and grant microphone access. Use **Check for updates** in the console to pick up newer backend-only releases.

### Remote and cloud deployment

1. Install and start the backend on the host. Use the native backend installer below, or follow the [Docker instructions](#docker).
2. Open the console through an address reachable from your devices. For remote access, configure Tailscale or an HTTPS reverse proxy. Before exposing the service publicly, enable [Public Access Protection](#public-access-protection).
3. To connect a desktop recorder, go to **Console → Features → Terminals → Add device → Add Mac** or **Add Windows**, and generate a one-time authorization link. If several connection methods appear, choose one the device can reach. Paste it into **Connect to another device** in Locket Desktop. For an Agent-only setup, connect through [MCP](#connect-an-agent-mcp).

### Native backend installer

From v1.7.13, the recorder checks the latest combined release manifest. Backend installation and online updates use a separate [backend version file](https://raw.githubusercontent.com/gyf2026/locket-memory/updates/backend.json), with the release list as a fallback. Routine checks need no GitHub token or REST API quota.

Use this route for a standalone server, a Linux desktop, or a command-line installation.

macOS or Linux:

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | sh
```

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.ps1 | iex"
```

The installer sets up [uv](https://docs.astral.sh/uv/) (which brings Python 3.12), downloads Locket to `~/Locket` (no git required), installs dependencies and opens the console. On Windows the first install starts only the core in the background. You can close the terminal once startup completes. Use the console to select features, models, download mirrors and startup at login. Re-running upgrades Locket while keeping your data, config, and API keys. Set `LOCKET_HOME` to customize the install directory.

For Windows and macOS trials, use the command-line Locket Desktop installer first, then install the local backend from inside Locket Desktop. Use the backend installer below as a fallback for servers, headless machines, or systems that block the desktop package.

**Desktop shortcut**. On Windows and macOS, double-click the Locket squirrel on the desktop to open the web console. It starts the local server if needed. Closing the recorder window keeps recording and uploading. Choose Quit from the Windows tray or Mac menu bar to exit.

**Uninstall on Windows**. Open Installed apps from the recorder’s Uninstall recorder button or the local console under System & Data → Maintenance → Uninstall Windows server. Back up first, check pending uploads, quit the recorder, and close foreground and MCP sessions. Select Locket Desktop or verify the folder and select Locket Server. Removing the server keeps data, settings and models.

Background service management: `uv run --no-sync locket service install`, `start`, `stop`, `status`, `uninstall` (or toggle in **General & privacy**).

If Windows reports port 8765 in use, identify the listener in PowerShell with `Get-NetTCPConnection -LocalPort 8765 -State Listen | Select-Object LocalAddress, OwningProcess`. Avoid killing a process by port. Stop a foreground Locket with Ctrl+C in its own terminal. Update a recorder-managed backend from the recorder. If the logon task was registered and only startup failed, free the port and run `uv run --no-sync locket service start` in the intended installation’s `server` directory. You do not need another fresh install.

### Backend install from source (git)

Requires [git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/).

#### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # install uv, then open a new terminal
git clone https://github.com/gyf2026/locket-memory.git
cd locket-memory/server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve     # starts server and opens the admin console
```

Grant microphone permission to your terminal app if you enable the laptop mic.

#### Windows (PowerShell)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
git clone https://github.com/gyf2026/locket-memory.git
cd locket-memory\server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve
```

Allow "Private networks" if Windows Defender Firewall prompts for Python.

#### Linux

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/gyf2026/locket-memory.git
cd locket-memory/server
uv sync --locked --no-dev --inexact
uv run --no-sync locket serve
```

### Optional components

The commands above install the core service. For meeting transcription, run `uv run --no-sync locket features --scenes agent meetings --install` in `server`, restart the service, then select a local model or configure cloud transcription. Add `--enable mic` for a host microphone (Linux also needs `libportaudio2`). Add `--semantic-runtime` for semantic search. This CLI command installs runtimes only. Apply the recommended settings in the console to prepare missing models.

Narration defaults to off. Enable playback in **Console → Features → Terminals → Playback settings**. Console playback works independently of recording and voiceprints. Pairing a device leaves narration off. Inspect selections with `uv run --no-sync locket features` and task endpoints with `uv run --no-sync locket model-routes`.

### First-run configuration

1. If deploying via an Agent with host access, run the installer and verify `http://localhost:8765/api/status` and `locket doctor --json` (see [`docs/AGENT_DEPLOY.md`](docs/AGENT_DEPLOY.md)). Check existing installations before reinstalling. You can skip LLM setup if only using direct to-dos or reading existing facts.
2. Open **Console → Features → Agents → Add connection**, choose the runtime location and client, and assign minimal scopes. Have the assistant call `get_my_permissions` to verify tools. The management preset includes sensitive scopes and cross-source deletion — grant it only to trusted assistants.
3. For automatic organization, test and enable a default model under **Console → Features → Models → Memory organization**. Summaries, organization, and Q&A share it unless overridden by task. Verify with one approved report; a `pending` receipt confirms receipt only.

- **Safe startup defaults**: `sources.mic.auto_start` and eager ASR download are disabled by default so starting Locket won't open your mic or download large models unexpectedly. When ready for local transcription, select and download **SenseVoiceSmall-int8** or a **Whisper** model on the **Speech Recognition** page (or set `HF_ENDPOINT=https://hf-mirror.com` in mainland China).
- **Enable organization and Q&A.** In Organization settings, choose an organizing model such as GLM, DeepSeek, OpenAI, OpenRouter, or local Ollama. For a cloud provider, review the data disclosure prompt. When running the server by hand on a headless host, use `uv run --no-sync locket serve --no-browser`.
- **Voiceprints**: Enroll samples on the **Voiceprint** page. Matching checks compatible samples across the same backend, starting with the recording device. Close matches between different people stay anonymous. Pause any input or all inputs anytime from the top bar.

## Ways to use Locket

- **Hand work across AI clients.** Use MCP to share project progress, decisions, blockers, and next steps, or to read and write authorized memory categories. This works without enabling audio capture.
- **Find files by source and date.** Manually scan a registered directory with `locket inputs`. Filter authorized JPEG and PNG events by capture date or import time over MCP. Reading originals requires a separate grant.
- **Capture speech.** Use your computer microphone, the macOS or Windows recorder, a phone browser over HTTPS, an ESP32 recorder, an audio file, or a custom PCM stream. The desktop and phone recorders can buffer short outages and upload later.
- **Build a searchable journal.** Turn transcripts into conversation summaries, decisions, commitments, and a profile. Browse by date, topic, person, or source. Keep notes, correct memories, and restore earlier revisions. Configure a local or cloud language model for automatic organization and Q&A.
- **Run it on your own system.** Use a native macOS, Windows, or Linux service or deploy with Docker. Back up SQLite for project history, use JSON archives for selected memories, transcripts, voiceprints, and settings, and move audio files separately. See the [complete capabilities guide (Chinese)](docs/CAPABILITIES.zh-CN.md).

## Feature & Support Matrix

| Area | Current Support |
|---|---|
| **OS & Deployment** | **macOS** (Apple Silicon / Intel native), **Windows 11** (native logon background service without console window), **Linux** (systemd user service), **Docker** (cross-platform compose deployment) |
| **Releases & Auto-Update** | Official GitHub Releases starting at **`v1.0.0`**. Native deployments check GitHub every 6h and support **one-click update** in the TopBar / **System** page (SHA-256 verification, pre-update backup, retained rollback snapshots; preserves `data/`, `locket.toml`, `.env`, `.venv/`, local models; optional mirror prefix). Docker deployments display the `docker compose` upgrade command. |
| **Audio Inputs** | Laptop mic (`sources.mic.auto_start` defaults to `false`, opt-in), phone browser (QR code over HTTPS), custom HTTP uploads and ESP32-S3 Cube recording firmware, custom PCM WebSocket (`/ws/audio`), audio file ingestion; supports simultaneous sources, **per-input pause**, and **automatic overlap deduplication** (`heard_by`) |
| **Speech & Voiceprint** | Transcription scenarios automatically prepare local ASR and speaker labeling. Presets include **SenseVoiceSmall-int8** (Mandarin/Cantonese/English/Japanese/Korean), **Faster Whisper**, and optional local models (**Paraformer**, **FunASR Nano**, **FireRedASR**), plus opt-in cloud ASR; neural diarization (`pyannote-segmentation-3.0`) with local **CAM++** (plus optional **ERes2NetV2** / **WeSpeaker ResNet34-LM**) voice samples |
| **Models & search** | Use compatible local or cloud language models with task-level routing (`ask`, `summary`, `organize`, `dimensions`, `insights`) and optional fallbacks. Keyword search works independently. Semantic search accepts the recommended encoder or a compatible local ONNX directory. |
| **Supported Agent Clients** | Guided setup for **Kiro, Claude Code, Cursor, VS Code, Codex, Antigravity, WorkBuddy, OpenClaw, DeepSeek Harness, Hermes, Windsurf, Trae, Gemini CLI, Cherry Studio**; cloud options include **Muse, Today, other MCP-capable agents**, and **other Skill-only agents** (such as Xiaodou via `skills/locket-http/SKILL.md` and `/api/skill/*` HTTPS+JSON) |
| **Cross-Client Sync & Safety** | Granular per-category read/write scopes + `delete:own` vs. `admin` + `delete:any`; repository fingerprint normalization & event-time replay (`occurred_at`); pre-storage redaction of secrets/tokens/code blocks; live push of **global instructions / per-agent prompts / sync rules** via `_locket_update`; **on-demand reads** and an initial baseline for connections with `sync:initial` or `admin` |

## Highlights

- **Check evidence on demand.** Search existing facts by project, person or date. Keyword lookup works independently. Organizing new material and answering questions require a configured language model.
- **Choose where data goes.** Local transcription runs on the server. Uploading recordings to a remote server transfers audio off the recording device. Cloud transcription, language processing and narration require consent. Raw audio defaults to 24 hours of retention, with exceptions for saved and failed clips.
- **Live policy updates.** Each Agent has a scoped token. The server signals changes through `_locket_update`. Clients can check `policy_version` and `pending_actions` without recreating the connection.
- **On-demand reads on first connection.** Agents without baseline access query only what the current task needs. Connections with write scopes get a separate one-time task to report missing local items completed within the connection’s backfill window (30 days by default). Grant `sync:initial` for one baseline. The server removes it on acknowledgement. Existing `admin` grants still work.
- **Resume a project.** `get_handoff` resolves repository fingerprints without calling a language model. During organization, requirements converge automatically by explicit expression time without manual clause-by-clause review in the console; when full context alignment is needed, Agents can paginate `recall(mode="user_inputs")` chronologically and confirm once in chat. Check conditions before retrying a previously failed approach. See [handoff fields](docs/API_CONTRACT.md#开发项目交接).
- **Check facts against their sources.** Ordinary reports enter the organization queue. Accepted structured items from project-restricted connections become proposals directly. Check the origin and evidence before treating a fact as personally confirmed.
- **Choose inputs and outputs independently.** Transcription always includes speaker labeling. Unmatched voices get numbers within each recording. Voice enrollment, recording, directory metadata and narration remain separate choices. Pairing a recorder leaves narration off.

## What It Does

- **Journal** at `http://localhost:8765/` for a local install. Browse the timeline, recordings, Agent reports, projects, and people. In **Overview** or **To-do**, mark a task done and reopen it from **Done**. Your tasks and other people's commitments are tracked separately.
- **Project history across Agents.** Open **Journal → Projects** to see the latest report from each Agent client. Drag a project onto the one you want to keep, or select **Merge projects**, then review both sides and confirm. Rename a project from its detail page. Project IDs, full repository addresses, and confirmed aliases help Locket keep later reports under the same project, even when a client still uses an old name.
- **Organization and review.** Open **Needs review** to check suggestions and their supporting evidence. The overview also shows failed organization jobs, with controls to retry or dismiss individual items. Dismissing a reminder preserves its source material.
- **Console.** Configure recording devices, network access, transcription, voiceprints, organization models and rules, Agent connections, backups, and updates. The web interface supports English and Chinese.
- **Granular MCP Permission Model**:
  - Independent `read` / `write` scopes across `profile`, `work`, `commitments`, `memory`, and `transcript`.
  - Independent sensitive data scopes (`sensitive:write`, `sensitive:read`, `sensitive:edit`, off by default for ordinary connections); sensitive facts are never hidden from the owner in the web UI (tagged only).
  - **Access & activity** lets you limit an Agent to selected projects, restrict individual facts, pause or expire credentials, and review MCP activity and grant changes. Capabilities such as fact review, project management, and device management can be delegated separately.
  - Split deletion safety: `delete:own` (records created by the token) vs. `admin` + `delete:any` (records from any source, after explicit user confirmation).
  - Automatic server-side redaction scrubs API keys, Bearer tokens, credentialed URLs, private keys, and long code blocks before writing MCP records.
- **MCP Tools, Resources & Prompts**:
  - **Discovery & Sync**: `get_my_permissions`, `get_status`, `list_sources`, `ack_sync_status`, `list_agent_conversations`; MCP Resources `locket://instructions/{lang}`, `locket://policy/{lang}`; MCP Prompt `locket_rules`.
  - **Context, Facts, To-dos & Evidence**: `report`, `recall` (including `mode="user_inputs"`), `query_facts`, `resolve_entity`, `get_evidence`, `get_handoff`, `list_changes`, `list_todos`, `create_todo`, `update_todo`, `confirm_fact` (`review:manage` or `admin`), `update_fact`, `delete_fact`, `search_transcript`, `get_conversation`.
  - **References, Evidence Links & Insights**: `list_input_events`, `read_input_original`, `submit_reference`, `link_evidence`, `list_linked_evidence`, `get_insights`, `submit_insight`, `respond_insight`.
  - **Management tools** cover settings, organization rules, devices, individual failed materials, memory revisions, commitments, memory rebuild (`rebuild_memory`, requires `confirm=true`), and Agent grants. Available tools depend on the connection's current grants. Credential rotation and revocation are limited to the creator or owner.
- **Cross-Platform Export & Import**: Migrate memories, transcripts, voiceprint samples, and system settings as UTF-8 JSON archives between macOS, Windows, and Linux via **System & Data → Import & Export**.

### Share a reference with the next assistant

For example, a second assistant can check the design reference behind a client decision. Choose how the service receives the image.

- **Keep the file in place.** Register a directory and scan it manually. Grant access to events and, when needed, originals.
- **Submit a copy.** With image processing enabled, eligible agents can use `submit_reference` to store a JPEG or PNG, describe its origin and link a visible fact. Optional OCR runs in the background. Check `ocr_state` in `list_input_events` for the result. Submission and read access are separate.

Project handoffs group explicitly tagged requirements, failed attempts and verification records separately from recent updates. Use `locket features --no-insights` to turn off proactive clues across HTTP and stdio, and `locket features --insights` to restore them.

Project handoffs can include authorized evidence and clues about commitments, preferences or conflicts. Reviewing a clue does not authorize an external action. See the [API contract](docs/API_CONTRACT.md). Visual Q&A, semantic image search and live camera capture are unavailable.

## Long-term Profile, Recent Focus, and Memory Rules

- **Long-term profiles** preserve preferences, habits and constraints. A `pending` report still needs organization. Review the history and evidence when checking a profile.
- **Facts & evidence layer** uses `query_facts` and `get_handoff` without calling an LLM on the read path; `report` submits structured facts or freeform text for background organization.
- In **Journal → Organization settings → Memory model rules**, edit the built-in guidance for summaries, profiles, recent focus, and commitment review. Saving takes effect on the next run. **Restore repository rules** fetches the latest rules on the official `main` branch. A failed fetch preserves the saved rules.

## Health and component setup

With explicit scenes, `locket doctor` checks the selected features. Use `locket doctor --full` for wider diagnostics. Unrestricted agents with `system:read` or `admin` can inspect `get_health` and acknowledge or snooze individual alerts. Desktop notifications require opt-in for the session.

Administrators can preview runtime dependencies with `plan_components`. The owner starts installation through the [management API](docs/API_CONTRACT.md). Native updates verify the package checksum and test the candidate before switching. After a restart, check the operation ID and running version. Startup failures may need manual recovery.

## Releases & Online Updates

- **Official release channel**: Checks GitHub Releases every 6 hours (skipping drafts and pre-releases). Sends only read-only public requests with zero personal, device, or usage telemetry.
- **One-click auto-update (Windows, macOS, Linux native)**: When a newer official release exists, a clickable update badge appears in the console header. Under **System & Data → Maintenance**, you can view release notes and start an update. The updater verifies the release checksum, backs up the database before replacing program files, and preserves data, configuration, and local models. It can resume interrupted downloads, accept cancellation before file replacement, and restore a recent version from a saved snapshot.
- Restart verification checks the version, database, console and recording page assets. After a verified update, installer-managed Windows and macOS deployments try to restore a missing desktop shortcut without replacing an existing one.
- If an older Windows update left the console offline, use the original account to launch the Locket desktop shortcut or run the existing Locket task in Task Scheduler. For access denied errors on web files, see [Windows recovery](docs/REINSTALL-1.7.9.md).
- **Mirror & opt-out**: Configure an optional GitHub download mirror prefix or disable automatic checks in **System & Data → System maintenance** (or `[updates]` in `locket.toml`).
- **Docker.** If you deploy a prebuilt image, pull that image and recreate the service. If you use this repository's Compose file, update your checkout and run `docker compose up -d --build`.
- **Upgrading from older versions (v1.6.4 / earlier managed installs):** Coming from v1.6.4 requires a [fresh installation](docs/REINSTALL-1.7.0.md). Windows and macOS recorder users on older managed backends can [update the client and reinstall the local server](docs/REINSTALL-1.7.1.md). Back up any data you need before deleting an old installation.

## Connect an Agent (MCP)

For a trusted administrator, select the management preset or use `locket connect add codex --manager`. This selects all delegable scopes, including sensitive records and deletion across sources. Review the scope list before saving. Existing tokens retain their grants. Use the separate [administration skill](skills/locket-admin/SKILL.md) with the owner's configured HTTPS endpoint and a dedicated admin token. This does not enable public access or require SSH.

### One-click & universal setup

In **Features → Agents**, pick your client and click **Create and connect**. Locket creates a scoped token, generates client-ready configuration, and builds a tailored prompt:

- **Deep links & CLI installers**: One-click install links / JSON for Kiro, Cursor, and VS Code; terminal commands for Claude Code, Codex, and Gemini CLI.
- **Desktop & cloud Agent clients**: ready-to-paste configurations and paths, including **WorkBuddy** at `~/.workbuddy/mcp.json` (`mcpServers` + `type: streamableHttp`), **OpenClaw** under `mcp.servers` with `transport: streamable-http`, **DeepSeek Harness** appended as a top-level array item in the active profile's `cordis.patch.yml` (`- insert: [{ id, name: "@deepseek-ai/dsh-mcp-client", config: { serverName, transport: "streamable-http", url, headers } }]`), plus Antigravity, Muse, Today, Hermes, Windsurf, Trae, Cherry Studio, and more. Cloud agents without MCP support (such as Xiaodou) can use [`skills/locket-http/SKILL.md`](skills/locket-http/SKILL.md) with the stateless `/api/skill/*` HTTPS+JSON API (existing `xiaodou` / `doubao-work` tokens remain compatible).
- **Local configuration paths**. The console shows the file it writes. On Windows, Claude Desktop setup prefers an initialized MSIX configuration directory. TRAE uses the installed edition's user config. With multiple editions, open the target app’s configuration and import the entry there. VS Code supports its editor-managed file and recognizes `COPILOT_HOME` or an existing native Copilot user config.
- **Universal HTTP & stdio templates**: Connect any custom agent or framework supporting **Streamable HTTP** (`http://127.0.0.1:8765/mcp` or LAN / Tailscale / public URL with `Authorization: Bearer <token>`) or **stdio** (`uv run --no-sync --directory <server-dir> locket mcp` with `LOCKET_TOKEN=<token>`).

Without a browser (e.g., Docker or Agent deployment), manage connections via CLI (`locket connect add codex --scope read,write --via local --json`, `docker compose exec locket locket connect add codex --via tailscale`, `list`, `rotate`, `revoke`, `options`) or `admin`-scoped MCP tools. Note that CLI `locket connect add` defaults to `read,write` (unlike the console's report-only default), so pass `--scope` explicitly.

### First Connection and Incremental Sync

1. **First connection.** Agents read on demand by default. If a connection has `sync:initial` or `admin` and receives an `initial_full_sync` action, the Agent pulls baseline data within its granted read scopes.
2. **Confirm transition**: Once finished, the Agent calls `ack_sync_status(mode="initial_full", initial_sync_completed=True)` so Locket records `initial_sync_completed_at`, `initial_sync_scopes`, and baseline `last_sync_cursor` (shown as **Incremental sync** in the console).
3. **Local history backfill.** The separate `initial_history_backfill` action lists the configured time window and authorized write categories. Set the number of days when creating or editing the connection (default 30). During initial and scheduled backfills, skip sessions the user archived or deleted. With unrestricted `memory:write`, report missing turns. Preserve original user messages up to 500 characters (structure longer inputs), and keep Agent replies up to 500 characters without structured compression (moderately summarize longer replies within 500 characters). Label compressed context and session summaries when originals are unavailable. Confirm completion with `ack_sync_status(mode="initial_history_backfill")`.
4. **Incremental sync.** Follow `sync_policy` and its `recommended_since` window. When a tool returns `_locket_update`, refresh `instructions` and `pending_actions`. The connected client handles scheduling and acknowledges completed actions.

### Token lifecycle, console password, backups & encryption

- **Delete = revoke.** Deleting a connection revokes its token: the device or agent can no longer connect, records it already reported are kept, and you must generate a new token to reconnect. The console can reveal a connection's plaintext token (loopback owner only) for copy or recovery; tokens never appear in logs or JSON exports.
- **Console access password.** Off by default. Set one under **System & Data → General & privacy** (or run `locket access set-password`). Once set, the console requires a password login even on `localhost`, and deleting more than 10 records in one batch asks for it again. Admin MCP tools never expose range or bulk deletion.
- **Automatic backups.** Locket writes an automatic snapshot every 12 hours into `backups/` and keeps the latest few. Snapshots include the tokens table (with usable secrets), so treat backup files as secrets and never share them.
- **Database encryption.** Run `locket db encrypt` to migrate the SQLite database to an encrypted SQLCipher file (`data/.dbkey`, mode 0600). This requires the optional `sqlcipher3-binary` package; if it is not installed, Locket keeps running on a **plaintext** SQLite database and the console/diagnostics report that encryption is unavailable. Always back up before migrating.

### Install the Agent Skill

[`skills/locket/SKILL.md`](skills/locket/SKILL.md) follows the open [Agent Skills](https://agentskills.io) format and documents on-demand reads, authorized baseline and incremental sync, and timestamp handling. For remote management Agents, also copy [`skills/locket-admin/`](skills/locket-admin/SKILL.md).

| Client | macOS / Linux | Windows (PowerShell) |
|---|---|---|
| Kiro | `cp -r skills/locket ~/.kiro/skills/` | `Copy-Item -Recurse skills\locket $HOME\.kiro\skills\` |
| Claude Code | `cp -r skills/locket ~/.claude/skills/` | `Copy-Item -Recurse skills\locket $HOME\.claude\skills\` |
| Codex / Antigravity / other Agent Skills clients | `cp -r skills/locket ~/.agents/skills/` | `Copy-Item -Recurse skills\locket $HOME\.agents\skills\` |

## Browser, custom recorder, and ESP32

Open **Features → Terminals** in the console:

- **Phone or desktop browser**. Scan or open the HTTPS pairing link within ten minutes. Bookmark the clean `/record` URL. Return in the same browser via bookmark or return QR code and start recording manually. Clearing site data requires a new pairing.
- **Journal search**: enter a keyword in the command palette and press Enter to search facts, memories, transcripts, raw materials and enabled source records you can access. Open a recording summary to read corrections alongside the original transcript.
- **Custom recorder**. POST to the single-use link within ten minutes. Store the upload token on the client and follow the [audio upload API](docs/API_CONTRACT.md#recordings). Remove the device to revoke access.
- **Add ESP32**: we recommend agent-assisted flashing. See the [Xiaozhi Cube ESP32-S3 16 MB recording firmware](firmware/esp32s3-xingzhi-cube-1.54tft-wifi/), monitor connection status and segment upload state in the console, and configure device offline cache limits (`ESP32_CACHE_MAX_MINUTES`).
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
Download a SQLite snapshot from **System & Data → Backups and Trash**. Restore validates the snapshot and requires a new data directory.

```sh
uv run --no-sync locket backup --restore "./backup.sqlite3" --into "./locket-restored"
LOCKET_DATA_DIR="./locket-restored" uv run --no-sync locket serve --no-browser
```

On Windows PowerShell, set `$env:LOCKET_DATA_DIR = "./locket-restored"` before starting. Stop any old instance using the same port. Starting in v1.7.0 snapshots include transcripts, memories, projects and currently indexed managed images. Back up audio, external originals, encryption keys, configuration and models separately. Check paths, re-enable sources and grant access again after restoring.

## Docker

The default build installs core libraries only. Optional `LOCKET_EXTRAS` include `--extra sensevoice`, `--extra asr`, `--extra voice`, `--extra semantic`, and `--extra images` (host `--extra mic` is not supported in containers). For example, set `LOCKET_EXTRAS="--extra sensevoice --extra semantic"` before building for local transcription and semantic search. Select models separately and register mounted directories using their in-container paths.

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (macOS, Windows) or Docker Engine (Linux), then run from the repository root:

```bash
git clone https://github.com/gyf2026/locket-memory.git && cd locket-memory
cp locket.env.example locket.env      # optional (Windows: copy locket.env.example locket.env)
docker compose up -d --build
docker compose exec locket locket token add me --scope owner
```

Open `http://localhost:8765/` and sign in with the `owner` token. Data, models, and config persist in the `locket-data` named volume across `docker compose down`. Containers cannot access the host microphone; use phone, ESP32, audio file ingestion, and multi-agent MCP memory.

### Docker networking and device setup

- **Console access**: Publishes port `8765` by default; if remapped on the host, use the mapped host port across browsers, devices, and tunnels.
- **LAN pairing**: Set your Docker host's LAN URL (e.g. `http://192.168.1.20:8765`) under **Network Access → LAN access**, then generate one-time setup links for ESP32.
- **Public pairing**: Enable **Public Access Protection** (or `LOCKET_ACCESS_REQUIRE_TOKEN=true`), forward Tailscale Funnel (e.g. `tailscale funnel --bg --https=8443 http://127.0.0.1:8765`) or an HTTPS proxy, save the public URL in **Network Access → Remote access over HTTPS**, and use it for phone QR codes and remote devices.
- **Persistence**: Console URLs save to `/data/locket.toml` immediately; `LOCKET_ACCESS_DOCKER_LAN_URL` and `LOCKET_ACCESS_PUBLIC_URL` in `locket.env` take precedence.

## Privacy, Portability & Corrections

- **Privacy.** See the [privacy guide](docs/PRIVACY.md). Remove secrets before reporting even when automatic redaction is available. The database holds recoverable tokens and defaults to plaintext.
- **Encryption & backups**: The database can be encrypted with SQLCipher via `locket db encrypt` (needs the optional `sqlcipher3-binary`; otherwise it stays plaintext). Automatic snapshots every 12 hours include the tokens table, so treat them as sensitive and never share them.
- **Portability**: Export or import memories, transcripts, voiceprint samples, and settings as UTF-8 JSON across Windows, macOS, and Linux in **System & Data → Import & Export**.
- **Corrections & learning**: Click **Correct** on any memory to tell the LLM what's wrong in plain language; verified corrections teach names, places, and terminology while preserving full version history for rollback.

## Repository Layout

- `server/` Python service (FastAPI, MCP SDK, optional inference libraries) and built Web Console (`src/locket_server/web/`)
- `web-ui/` React + TypeScript + Tailwind Web Console source
- `desktop/` Optional Electron desktop recorder client (macOS / Windows)
- `firmware/` ESP32-S3 recording firmware builds & flashing guides
- `skills/locket/` Portable Agent Skill for cross-client memory and sync
- `skills/locket-http/` HTTPS+JSON Agent Skill for Skill-only clients (e.g. Xiaodou)
- `skills/locket-admin/` Agent Skill for remote HTTPS administration
- `docs/` Architecture, privacy, API contract, capabilities, and Agent deployment playbooks (`AGENT_DEPLOY.md`, `AGENT_DEPLOY.zh-CN.md`)
- `.kiro/` Engineering guidance and verification hooks
- `install.sh`, `install.ps1` Native backend installers; `install-recorder.sh`, `install-recorder.ps1` Desktop Locket Desktop installers
- `docker-compose.yml`, `locket.env.example` Container deployment config; `.github/workflows/` CI tests and `release.yml` release automation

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
