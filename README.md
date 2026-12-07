# Locket

[![test](https://github.com/gyf2026/locket/actions/workflows/test.yml/badge.svg)](https://github.com/gyf2026/locket/actions/workflows/test.yml)

**One local memory for all your AI agents.**

Locket listens to your day (laptop mic, phone, or a small ESP32 device), transcribes it **on your own computer**, and organizes it into memories: summaries, conversations with decisions and to-dos, topics, people, and a long-term profile. Any agent (Kiro, Claude, Cursor, your own) reads and writes those memories through **MCP**. Switch assistants without explaining your life again.

[中文说明](README.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Privacy](docs/PRIVACY.md) · [How we used Kiro](docs/KIRO.md) · [Changelog](CHANGELOG.md)

> Built for Kiroween 2026 (Frankenstein category): local Whisper + cloud or local LLMs + MCP + a hacked-together ESP32 voice gadget, stitched into one memory system.
>
> **For Kiroween reviewers:** The [submission snapshot (`kiroween-submission`)](https://github.com/gyf2026/locket/tree/kiroween-submission) is the repository version preserved for review alongside the submitted demo video. The `main` branch includes post-submission development. To run the submission snapshot, check out the tag and follow its manual installation steps.

| First-run setup | A day of memories |
|---|---|
| ![Admin console: pick a model provider](docs/images/console-overview-en.png) | ![Memories: summary with to-dos, topics and people](docs/images/console-memories-en.png) |

## Highlights

- **Ears and brain in one.** Most agent memory tools only remember what you type into a chat. Locket also captures what is said around you in real life and turns it into structured memories: conversations with decisions and to-dos, topics, people and a daily profile.
- **Your audio stays home.** Recording, transcription and voiceprints run on your own computer. Raw audio retention defaults to 24 hours and can be changed in Privacy & General. Cloud ASR or a cloud LLM only runs after you explicitly consent in the config or the console.
- **One memory, every agent.** Memories are served over the open MCP standard, so Kiro, Claude, Cursor or your own agent all see the same history. Agents can also write back what they notice about you. Each agent has its own token and scopes.
- **Labels speakers.** Locket numbers unknown speakers within a recording. Enroll several voice samples per person, including samples from individual devices, to recognize known speakers.
- **No hardware required, but hardware welcome.** Start with the laptop mic. Add a phone by scanning a QR code, or an ESP32 board running the unmodified open-source xiaozhi firmware, which you can also ask questions by voice.
- **Any model, switchable live.** GLM, DeepSeek, OpenAI, OpenRouter (one-click login) or a fully offline Ollama model. Switch from the console or by asking an agent, without restarting.
- **Picks up where you left off.** With the bundled Agent Skill, Kiro, Claude Code, Codex and others log what you finished in them, where to resume and what's next, so any of them can answer "where was I doing X last Thursday?".
- **Finds by meaning, fixes mistakes.** Search matches meaning across languages with a small local model. Wrong memories can be corrected by you or by an agent, with full edit history.
- **Runs everywhere.** One-line install on macOS, Linux and Windows, or Docker; starts at login in the background; Chinese and English UI; transcription in major world languages.

### 特色

- **耳朵和大脑合一**:多数 Agent 记忆工具只记得你在对话框里打的字。Locket 还能听到现实生活中的对话,整理成结构化的记忆:带决定和待办的交谈、主题、人物和每日画像。
- **录音不出家门**:录音、转写和声纹都在你自己的电脑上处理。录音原件默认保留 24 小时，可在「隐私与通用」里调整。云端语音识别和云端大模型必须由你明确同意才会启用。
- **一份记忆,所有 Agent 共用**:记忆通过开放的 MCP 标准提供,Kiro、Claude、Cursor 或你自己写的 Agent 看到的是同一份历史。Agent 也能把观察到的情况写回来。每个 Agent 一个令牌,各有读写范围。
- **分清谁说的**。录入声纹后按姓名标注，未录入的人按录音内的说话人编号标注。
- **不需要硬件,也欢迎硬件**:电脑麦克风即可开始。扫码就能接入手机;也可以接一块运行小智官方固件(不修改)的 ESP32,还能对它语音提问。
- **模型随你选,随时切换**:智谱 GLM、DeepSeek、OpenAI、OpenRouter(一键登录),或完全离线的 Ollama 本地模型。在管理后台或让 Agent 一句话切换,不用重启。
- **到处都能跑**:macOS、Windows、Docker;中英文界面;支持世界主要语种的转写。

## What it does

- **Records**: laptop microphone (default on macOS and Windows), phone browser, ESP32 running the open-source [xiaozhi](https://github.com/78/xiaozhi-esp32) firmware (unmodified), or audio files.
- **Transcribes locally** with SenseVoiceSmall-int8 by default for Mandarin, Cantonese, English, Japanese, and Korean. Faster Whisper models, including `small`, are available for other languages. Cloud ASR is optional.
- **Knows who spoke**. Use the Voiceprint page to enroll named speakers with general or device-specific samples. Unenrolled speakers get numbers within the recording. Voiceprints stay on this computer.
- **Organizes memories** with an LLM of your choice: GLM, DeepSeek, OpenAI, OpenRouter (API key or one-click OAuth login), or a local model via Ollama.
- **Serves memories over MCP** (stdio and Streamable HTTP): context, search by keyword/topic/person/date, conversations, profile, and observations written back by agents. Each agent gets its own token with `read` / `write` / `admin` scopes.
- **Searches by meaning**: keyword search plus a local multilingual embedding model (about 220 MB, 50+ languages), merged with reciprocal rank fusion. "budget" finds a conversation about "预算". Nothing is sent to the cloud.
- **Lets you and your agents fix memories**: edit a summary, to-do, person or the profile in the console, or let an agent call `update_memory`. Every edit records who and why, and can be reverted. The next profile update follows your corrections.
- **Logs your work in AI clients**: activities (what, where to resume, next steps) written by agents through `log_activity`, found again with `find_activity` and `get_timeline`.
- **Admin console** at `http://localhost:8765/`: set up models, pause listening, organize now instead of waiting for the next run, manage devices, tokens, phone access, and browse or delete memories. Agents with `admin` scope can do the day-to-day parts ("pause recording", "switch to DeepSeek") through MCP.
- **Several inputs at once, paused one by one.** Laptop mic, phones and devices can record at the same time. Each input has its own pause button (plus pause all); a paused input's audio is dropped and phones are told to close their mic. When two inputs hear the same speech, Locket keeps the more complete transcript and notes who else heard it (switch it off or tune the threshold in the console, or `[sources.merge]` in the config).
- **Talk to it**: on the ESP32 device, start a sentence with the wake word ("小智") and the memory agent answers by voice.
- **Forgets by default**: the default raw audio retention is 24 hours unless you mark a recording to keep.
- **Runs in the background**: `locket service install` (or a switch in the console) starts Locket at login with no terminal window, and restarts it if it crashes.

Images and video are planned; the console already shows them as "coming soon".

## Quick start (no hardware needed)

### One-line install

macOS or Linux, in a terminal:

```bash
curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install.sh | sh
```

Windows, in PowerShell:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/gyf2026/locket/main/install.ps1 | iex"
```

The script installs [uv](https://docs.astral.sh/uv/) (which brings Python 3.12) if needed, downloads Locket to `~/Locket` (no git needed), installs the dependencies, asks whether Locket should start in the background when you log in, then starts it and opens the console. Run it again to upgrade; your data, config and keys are kept. Set `LOCKET_HOME` to install somewhere else.

To run Locket in the background later: `uv run locket service install` (start at login) and `uv run locket service start`; `stop`, `status` and `uninstall` do what they say. The console's **Privacy & settings** page has the same switch.

### Manual install (git)

You need [git](https://git-scm.com/downloads) and [uv](https://docs.astral.sh/uv/getting-started/installation/). uv installs Python 3.12 and every dependency for you; nothing else is required.

#### macOS

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh     # install uv (open a new terminal afterwards)
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync
uv run locket demo      # sample conversation -> local transcription -> summary -> an agent reads it over MCP
uv run locket serve     # records from the laptop mic and opens the console
```

macOS asks for microphone permission the first time (allow it for your terminal app).

#### Windows (PowerShell)

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"   # install uv (open a new terminal afterwards)
git clone https://github.com/gyf2026/locket.git
cd locket\server
uv sync
uv run locket demo
uv run locket serve
```

If Windows Firewall asks about Python, "Private networks" is enough. The microphone works natively; check *Settings → Privacy & security → Microphone* if nothing is recorded.

#### Linux

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
git clone https://github.com/gyf2026/locket.git
cd locket/server
uv sync --extra mic     # --extra mic adds the laptop microphone; also run: sudo apt install libportaudio2
uv run locket demo
uv run locket serve
```

Without `--extra mic` everything works except the laptop microphone (use a phone, an ESP32 or audio files).

### What happens next

- The first run downloads the SenseVoiceSmall-int8 speech model (~239 MB). **In mainland China** use the mirror: `export HF_ENDPOINT=https://hf-mirror.com` (macOS/Linux) or `$env:HF_ENDPOINT="https://hf-mirror.com"` (Windows) before the first run; later downloads can switch source on the console's Speech recognition page.
- `locket serve` opens **http://localhost:8765/** in your browser (English or Chinese, follows your browser; switch at the top right). Add `--no-browser` to skip that.
- The first screen asks you to pick the model that organizes memories (default GLM; DeepSeek, OpenAI, OpenRouter with one-click login, or Ollama to keep everything local), test it, and confirm what will be sent to the cloud. Without a model, transcripts are still saved and searchable, and the demo skips the summary step.
- Enroll your voice on the **Voiceprint** page to tell "me" from "other". Pause the mic anytime from the console header. Stop the service with Ctrl+C.
- Prefer Docker? See [Docker](#docker) below (works on all three platforms, no microphone inside the container).

### Connect an agent (MCP)

**One click:** in the console, open **Agents & tokens**, pick your client and press **Create and connect**. Locket creates a token and gives you exactly what that client needs, with the token already filled in:

- **Kiro, Cursor, VS Code**: an *Add to …* button that opens the app and asks you to confirm. For Kiro there is also a JSON block for `~/.kiro/settings/mcp.json`.
- **Claude Code, Codex**: one command to paste into a terminal.
- **Other clients**: HTTP and stdio MCP configs.

Each connection also comes with a **suggested prompt** (English and Chinese) to paste into the agent's rules, written for the scopes you granted. Create as many connections as you like, each with its own:

- **Scopes**: read, write (observations, activities, edits, audio upload), delete, admin. Delete is separate from write.
- **Network**: this computer, LAN (`http://<LAN IP>:8765/mcp`), Tailscale (`https://<machine>.ts.net/mcp`, only your tailnet), or public (Tailscale Funnel or your own HTTPS tunnel). The page shows which ones are ready and links to the Network access page for the rest. Kiro needs https, so LAN is marked unsupported for it.

The connection list lets you change scopes, get fresh details (a new token; the old one stops working right away) or revoke. Without a browser, for example in Docker, use the command line: `docker compose exec locket locket connect add claude-code --via tailscale` (also `connect list`, `rotate`, `revoke`, `options`). An agent with `admin` scope can do the same over MCP (`create_connection` and friends), but only with scopes it has itself, never `admin`, and only for connections it created.

Locket never edits other apps' config files. You can also create a token with `uv run locket token add claude --scope read,write`, which prints a stdio config like this:

```json
{
  "mcpServers": {
    "locket": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/locket/server", "locket", "mcp"],
      "env": { "LOCKET_TOKEN": "lk_..." }
    }
  }
}
```

Or use HTTP: `http://localhost:8765/mcp` with `Authorization: Bearer <token>`. Admin tools (pause, switch models, approve devices) take effect immediately over HTTP.

Tools: `get_current_context`, `search_memory`, `get_day`, `get_timeline`, `get_conversation`, `list_topics`, `list_people`, `get_profile`, `get_status`, `list_sources`, `add_observation`, `update_memory`, `get_memory_history`, `log_activity`, `find_activity`, `forget` (needs `delete`), plus admin tools `get_connection_options`, `create_connection`, `list_connections`, `rotate_connection`, `revoke_connection`, `get_settings`, `pause_listening` (all inputs, or one with `source`), `set_mic`, `list_audio_devices`, `set_network`, `set_asr`, `use_llm`, `list_llm_models`, `list_devices`, `approve_device`, `remove_device`, `forget_voiceprint`, `get_admin_log`.

### Log what you do in each AI client (Agent Skill)

[`skills/locket/SKILL.md`](skills/locket/SKILL.md) is a portable [Agent Skill](https://agentskills.io). With it, a connected agent logs what you finished, where to resume and what's next (`log_activity`), and can answer "where was I doing X last Thursday?" (`find_activity`, `get_timeline`). It never logs secrets, code or conversation text. Copy the folder to your client's skills directory, from the repository root:

| Client | macOS / Linux | Windows (PowerShell) |
|---|---|---|
| Kiro | `cp -r skills/locket ~/.kiro/skills/` | `Copy-Item -Recurse skills\locket $HOME\.kiro\skills\` |
| Claude Code | `cp -r skills/locket ~/.claude/skills/` | `Copy-Item -Recurse skills\locket $HOME\.claude\skills\` |
| Codex and other Agent Skills clients | `cp -r skills/locket ~/.agents/skills/` | `Copy-Item -Recurse skills\locket $HOME\.agents\skills\` |

Create the skills directory first if it doesn't exist. The token needs `read` and `write`. Activities show up on the console's **Memories** page, where you can edit or delete them.

### Phone, Xiaozhi, and ESP32

Open **Recording & Devices** in the console.

- **Add Phone**: configure HTTPS access, generate a recording QR code, and scan it in a mobile browser.
- **Add Xiaozhi**: paste a one-time address into the device's custom OTA field. Use it within 10 minutes. Six-digit pairing is available on direct LAN connections. Devices can upload recordings by default; voice queries grant additional read access.
- **Add ESP32**: use the [Xiaozhi Cube ESP32-S3 16 MB firmware and flashing guide](firmware/esp32s3-xingzhi-cube-1.54tft-wifi/), then create a one-time setup address.
- **Custom Audio**: send 16 kHz, 16-bit mono PCM to `/ws/audio` with a write-only token.

Before exposing Locket via Funnel or another HTTPS proxy, create an owner token on the Locket host with `locket token add console-owner --scope owner`. In **Recording & Devices → Network Access → Public Access Protection**, enter that token and require authentication. Existing Funnel installations should also enable this setting. Alternatively, set `require_token = true` under `[access]` or set `LOCKET_ACCESS_REQUIRE_TOKEN=true`. Authentication then applies even to loopback requests. Raw TCP forwarding can make remote connections appear local, so use an HTTPS reverse proxy and preserve its forwarding headers.

Public OTA requests get generic connection settings. New devices need a one-time setup address; existing devices can reconnect with their stored token.

### Other commands

```bash
uv run locket ask "what did I promise Alice?"    # natural-language search; deletions ask for confirmation
uv run locket ingest meeting.m4a --summarize      # process an audio file
uv run locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run locket backup                              # consistent DB backup while running
uv run locket status
```

## Docker

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) (macOS, Windows) or Docker Engine (Linux), then from the repository root:

```bash
git clone https://github.com/gyf2026/locket.git && cd locket
cp locket.env.example locket.env      # optional (Windows: copy locket.env.example locket.env)
docker compose up -d --build
docker compose exec locket locket token add me --scope owner
```

Open `http://localhost:8765/` and log in with that token (from the host the request comes through Docker's gateway, so it's treated as remote). Data, models and config live in the named volume `locket-data`; `docker compose down` keeps it. The laptop mic isn't available in containers; use phone/ESP32 streaming or files. Keys entered in the console are stored in `/data/.env` inside the volume (mode 600); to keep keys out of the volume, set them in `locket.env` instead.

Tested on macOS (Apple Silicon), Windows 11 native, and Docker Desktop on Windows 11.

### Docker networking and device setup

- **Console access.** Compose publishes container port `8765` on host port `8765` by default. Open `http://localhost:8765/` on the host and sign in with the `owner` token created above. If you change the host port, use that port for browsers, devices, and tunnels.
- **LAN setup.** Go to **Recording & Devices → Network Access → LAN access** and enter an HTTP address that devices can reach on the Docker host, such as `http://192.168.1.20:8765`. Use the host’s LAN IP or a hostname your devices can resolve, and allow access to the published port through the host firewall. In **Add Xiaozhi** or **Add ESP32**, select **Same Local Network** and generate a one-time setup address.
- **Public setup.** Enable token authentication under **Public Access Protection**, or set `LOCKET_ACCESS_REQUIRE_TOKEN=true` in `locket.env` and recreate the container. Run Tailscale Funnel or another HTTPS tunnel on the Docker host, forwarding to Docker’s published host port, usually `http://127.0.0.1:8765`. Save the public HTTPS address under **Network Access → Remote access over HTTPS**, then generate a one-time setup address in **Add Xiaozhi** or **Add ESP32**. **Add Phone** uses the same HTTPS address for its QR code. For example, run `tailscale funnel --bg --https=8443 http://127.0.0.1:8765` on a host signed in to Tailscale with Funnel permission. Use the returned HTTPS URL, including its port. [Tailscale Funnel CLI reference](https://tailscale.com/docs/reference/tailscale-cli/funnel)
- **Persistent settings.** Addresses saved in the console take effect immediately and are stored in `/data/locket.toml` in the named volume. You can also set `LOCKET_ACCESS_DOCKER_LAN_URL` and `LOCKET_ACCESS_PUBLIC_URL` in `locket.env` and run `docker compose up -d` to apply them. Environment variables take precedence.

## Privacy in one paragraph

Audio and transcription stay on your computer by default. Memory organization uses the model provider you pick; for a cloud provider you must confirm once that transcripts, summaries and profile will be sent to that host, and the console always shows what is local and what is cloud. Raw audio retention defaults to 24 hours and can be changed in Privacy & General. Your voiceprint is stored only in the local database. Locket may record people around you: tell them, and pause when appropriate. Details in [docs/PRIVACY.md](docs/PRIVACY.md).

## Roadmap

Locket is both the ears and the brain: it captures what happens in the real world and is a complete memory hub on its own. Next:

- **Sync to memory hubs you already use**: mirror Locket memories (and deletions) into Basic Memory, Graphiti or OpenMemory.
- **More ears**: images and video; other open capture devices such as Omi.
- **Cloud assistants**: Amazon Quick and other hosted assistants over an HTTPS tunnel with OAuth.

## Repository layout

- `server/` Python service (FastAPI, faster-whisper, sherpa-onnx, MCP SDK) and the admin console (`src/locket_server/web/`)
- `.kiro/` steering, specs (requirements, design, tasks) and hooks used to build this project with Kiro
- `docs/` architecture, privacy, Kiro write-up
- `skills/locket/` the portable Agent Skill for logging activities
- `install.sh`, `install.ps1` one-line installers; `.github/workflows/` tests on Linux, macOS and Windows

## Development

```bash
cd server
uv run pytest           # ~400 tests incl. property-based tests, no network or models needed
uv run pytest -m slow   # also runs real Whisper
```

## License

MIT
