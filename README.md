# Locket

**One local memory for all your AI agents.**

Locket listens to your day (laptop mic, phone, or a small ESP32 device), transcribes it **on your own computer**, and organizes it into memories: summaries, conversations with decisions and to-dos, topics, people, and a long-term profile. Any agent (Kiro, Claude, Cursor, your own) reads and writes those memories through **MCP**. Switch assistants without explaining your life again.

[中文说明](README.zh-CN.md) · [Architecture](docs/ARCHITECTURE.md) · [Privacy](docs/PRIVACY.md) · [How we used Kiro](docs/KIRO.md)

> Built for Kiroween 2026 (Frankenstein category): local Whisper + cloud or local LLMs + MCP + a hacked-together ESP32 voice gadget, stitched into one memory system.

| First-run setup | A day of memories |
|---|---|
| ![Admin console: pick a model provider](docs/images/console-overview-en.png) | ![Memories: summary with to-dos, topics and people](docs/images/console-memories-en.png) |

## What it does

- **Records**: laptop microphone (default on macOS and Windows), phone browser, ESP32 running the open-source [xiaozhi](https://github.com/78/xiaozhi-esp32) firmware (unmodified), or audio files.
- **Transcribes locally** with faster-whisper (Chinese, English and other major languages, auto-detected). Cloud ASR is optional.
- **Knows who spoke**: enroll your voice once in the console (20 seconds of reading aloud), and every sentence is labeled "me" or "other". Your voiceprint never leaves the machine.
- **Organizes memories** with an LLM of your choice: GLM, DeepSeek, OpenAI, OpenRouter (API key or one-click OAuth login), or a local model via Ollama.
- **Serves memories over MCP** (stdio and Streamable HTTP): context, search by keyword/topic/person/date, conversations, profile, and observations written back by agents. Each agent gets its own token with `read` / `write` / `admin` scopes.
- **Admin console** at `http://localhost:8765/`: set up models, pause listening, organize now instead of waiting for the next run, manage devices, tokens, phone access, and browse or delete memories. Agents with `admin` scope can do the day-to-day parts ("pause recording", "switch to DeepSeek") through MCP.
- **Talk to it**: on the ESP32 device, start a sentence with the wake word ("小智") and the memory agent answers by voice.
- **Forgets by default**: raw audio is deleted after 24 hours unless you keep it.

Images and video are planned; the console already shows them as "coming soon".

## Quick start (no hardware needed)

Requirements: [uv](https://docs.astral.sh/uv/getting-started/installation/) (it installs Python 3.12 for you). macOS or Windows; Linux works without the mic unless you add `--extra mic`.

```bash
git clone <this repo> locket && cd locket/server
uv sync
uv run locket demo          # sample conversation -> local transcription -> summary -> an agent queries it over MCP
```

The first run downloads the Whisper `small` model (~460 MB). In mainland China set `HF_ENDPOINT=https://hf-mirror.com` first.

Then run it for real:

```bash
uv run locket serve         # starts recording from your laptop mic and opens the console
```

The console opens at **http://localhost:8765/** (English or Chinese, follows your browser; switch at the top right). The first screen asks you to pick a model provider for organizing memories (default GLM), paste an API key or log in with OpenRouter, test it, and confirm what will be sent to the cloud. Choose Ollama to keep everything local. Without a model, transcripts are still saved and searchable.

macOS asks for microphone permission the first time. Pause anytime from the console header.

### Connect an agent (MCP)

Create a token in the console (**Agents & tokens**) or with `uv run locket token add claude --scope read,write`. The console prints a ready-to-paste MCP config:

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

Tools: `get_current_context`, `search_memory`, `get_day`, `get_conversation`, `list_topics`, `list_people`, `get_profile`, `get_status`, `list_sources`, `add_observation`, `forget`, plus admin tools `get_settings`, `pause_listening`, `set_mic`, `list_audio_devices`, `set_network`, `set_asr`, `use_llm`, `list_llm_models`, `list_devices`, `approve_device`, `remove_device`, `forget_voiceprint`, `get_admin_log`.

### Phone and ESP32

Open **Network access** in the console:

- **Phone**: turn on Tailscale Serve (only devices in your tailnet can reach it) or Funnel (public, needs confirmation), or paste your own HTTPS tunnel URL. Click **Add phone** and scan the QR code. Mobile browsers only allow recording over HTTPS.
- **ESP32 / xiaozhi device**: turn on **Allow LAN devices**, click **Restart service**, and use the listed address. A xiaozhi device shows a 6-digit code on first connect; type it into **Devices**. Generic devices can stream 16 kHz 16-bit mono PCM to `ws://<ip>:8765/ws/audio`.

Every request that doesn't come directly from this computer needs a token.

### Other commands

```bash
uv run locket ask "what did I promise Alice?"    # natural-language search; deletions ask for confirmation
uv run locket ingest meeting.m4a --summarize      # process an audio file
uv run locket forget --since 2026-11-30T09:00 --until 2026-11-30T10:00
uv run locket backup                              # consistent DB backup while running
uv run locket status
```

## Docker

```bash
cp locket.env.example locket.env      # optional
docker compose up -d --build
docker compose exec locket locket token add me --scope owner
```

Open `http://localhost:8765/` and log in with that token (from the host the request comes through Docker's gateway, so it's treated as remote). Data, models and config live in the named volume `locket-data`; `docker compose down` keeps it. The laptop mic isn't available in containers; use phone/ESP32 streaming or files. Keys entered in the console are stored in `/data/.env` inside the volume (mode 600); to keep keys out of the volume, set them in `locket.env` instead.

Tested on macOS (Apple Silicon), Windows 11 native, and Docker Desktop on Windows 11.

## Privacy in one paragraph

Audio and transcription stay on your computer by default. Memory organization uses the model provider you pick; for a cloud provider you must confirm once that transcripts, summaries and profile will be sent to that host, and the console always shows what is local and what is cloud. Raw audio is deleted after 24 hours. Your voiceprint is stored only in the local database. Locket may record people around you: tell them, and pause when appropriate. Details in [docs/PRIVACY.md](docs/PRIVACY.md).

## Roadmap

Locket is both the ears and the brain: it captures what happens in the real world and is a complete memory hub on its own. Next:

- **Activity from every AI client**: one portable Agent Skill (`SKILL.md`) plus MCP tools so Claude Code, Codex, Cursor, Hermes, OpenClaw and others log what you worked on and where, and you can ask "where was I doing X last Thursday?" and pick it up again.
- **Sync to memory hubs you already use**: mirror Locket memories (and deletions) into Basic Memory, Graphiti or OpenMemory.
- **More ears**: images and video; other open capture devices such as Omi.
- **Cloud assistants**: Amazon Quick and other hosted assistants over an HTTPS tunnel with OAuth.

## Repository layout

- `server/` Python service (FastAPI, faster-whisper, sherpa-onnx, MCP SDK) and the admin console (`src/locket_server/web/`)
- `.kiro/` steering, specs (requirements, design, tasks) and hooks used to build this project with Kiro
- `docs/` architecture, privacy, Kiro write-up, hand-off notes
- `firmware/` reserved for optional xiaozhi firmware add-ons (Locket works with the unmodified firmware)

## Development

```bash
cd server
uv run pytest           # ~400 tests incl. property-based tests, no network or models needed
uv run pytest -m slow   # also runs real Whisper
```

## License

MIT
