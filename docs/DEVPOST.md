# Devpost submission draft

Copy each section into the matching field of the Devpost form. Fields marked **(fill in)** need your input.

---

## Project name

Locket

## Tagline (short description)

One local memory for all your AI agents: it hears your day, organizes it on your own computer, and serves it to any agent over MCP.

## Category

Frankenstein

## Bonus categories

- Best Demo (automatic)
- Bonus Blog Prize: **(fill in the URL if you publish a post; it must mention Kiroween 2026)**
- Social Blitz: **(fill in the URL if you post; it must start with #KiroweenHackathon26)**

## Links

- Code repository: https://github.com/gyf2026/locket
- Demo video (YouTube, public): **(fill in)**
- Functional application: https://github.com/gyf2026/locket#quick-start-no-hardware-needed (Locket is self-hosted; it runs on the judge's own computer with one command, see testing instructions below)

---

## About the project (text description)

### Inspiration

Every new AI assistant starts from zero. I explain my projects, my week and my people to Claude, then again to Cursor, then again to whatever comes next. Meanwhile the most important context of my day never reaches any of them: what was said in meetings, hallway chats and phone calls. And the memory features that do exist live in each vendor's cloud, separately.

I wanted one memory that belongs to me, sits on my own computer, listens to the real world, and that every agent can share.

### What it does

Locket is the ears and the brain:

- **Ears.** It records from the laptop microphone (on by default on macOS and Windows), a phone browser, or a small ESP32 gadget running the open-source xiaozhi voice-assistant firmware, unmodified. Speech is transcribed locally with faster-whisper (Chinese, English and other major languages, auto-detected). After you enroll your voice once in the console, every sentence is labeled "me" or "other".
- **Brain.** Every few minutes an LLM of your choice (GLM, DeepSeek, OpenAI, OpenRouter with one-click OAuth login, or a local Ollama model) turns the transcript into memories: summaries, and conversation memories with decisions, my to-dos and what the other person promised, tagged with topics and people. Once a day it updates a long-term profile.
- **Shared with every agent.** Locket is an MCP server (stdio and Streamable HTTP) with 11 memory tools: current context, search by keyword/topic/person/date, a day's view, conversations with their raw transcript, profile, and observations that agents write back. Each agent gets its own token with `read`, `write` or `admin` scope.
- **Managed from a web console or by an agent.** The bilingual (English/Chinese) admin console sets up models, organizes on demand, pauses the mic, enrolls the voiceprint, downloads speech models, approves devices, issues tokens and pairs phones by QR code. Agents with `admin` scope can do the day-to-day parts through 14 MCP admin tools ("pause recording", "switch to DeepSeek"), while entering keys, first-time cloud consent and creating tokens stay owner-only.
- **Talk to it.** On the ESP32 device, start a sentence with the wake word and the memory agent answers by voice.
- **Private by design.** Audio and transcription stay local by default. Any cloud service needs explicit consent that states what is sent and where. Raw audio is deleted after 24 hours unless you keep it. The voiceprint never leaves the machine. Every memory records its source.

No hardware is needed: `uv run locket demo` runs the full loop on a sample conversation, and the laptop mic is the default input.

### How we built it

One Python 3.12 process: FastAPI and uvicorn; faster-whisper (CTranslate2) for ASR; PyAV for decoding and Opus; sherpa-onnx for the CAM++ speaker embedding and local MeloTTS speech; SQLite with FTS5 (trigram tokenizer for Chinese substring search); the official MCP Python SDK; tomlkit so console edits keep the user's comments; segno for QR codes. No PyTorch. The console is plain HTML/CSS/JS under a strict CSP, no build step and no external resources.

The core (segmenting, transcription, storage, organizing, the memory service) knows nothing about where audio comes from or which models run. Everything plugs in through three interfaces, `AudioSource`, `ASR` and `ChatClient`, and every setting changes at runtime without a restart: the ASR is swapped between two segments, a new model is downloaded in the background before switching, the mic is reopened.

The "Frankenstein" part is the stitching: a hacked-together voice gadget whose open-source firmware we didn't touch (Locket speaks its OTA, pairing and WebSocket protocol server-side), local Whisper, cloud or local LLMs, a speaker-verification model, Tailscale for phone access, and MCP, all into one memory that any agent can use.

It runs natively on macOS and Windows and in Docker with a persistent named volume. All three were tested on real machines.

### How we used Kiro

The full write-up is in [`docs/KIRO.md`](https://github.com/gyf2026/locket/blob/main/docs/KIRO.md). In short:

- **Kiro IDE, spec-driven.** `.kiro/specs/memory-hub/` has 20 numbered requirements, a design with module interfaces, and a task list of 12 groups. Kiro worked task by task: tests first, implementation, `uv run pytest`, tick the box, commit (80+ commits). The rule was *change the spec before the code*. When the plan moved (custom firmware → unmodified xiaozhi firmware, "me/A/B" → "me/other", a product repositioning on day 6, English UI after reading the rules), the spec diff came first and the code followed, so nothing half-built was left behind. Sessions were resumable from `HANDOFF.md`, the steering and the next unchecked task.
- **Steering.** `product.md`, `tech.md`, `structure.md` and `workflow.md` load into every session. The strategy that mattered most: write a rule the moment a decision is made, and phrase it so a test can check it, e.g. "logs never contain transcripts", "the console never uses innerHTML", "every UI string goes through `t()` and has an English entry".
- **Hooks.** `server-tests-on-save` runs the fast suite on every Python save. `design-sync-reminder` checks `tasks.md` whenever the design or requirements change; it caught real gaps at least eight times.
- **MCP.** Locket is itself an MCP server, and the repo ships `.kiro/settings/mcp.json` so Kiro can read and manage your Locket memories over HTTP (token referenced as `${LOCKET_TOKEN}`, no secret in the file). Kiro also used web fetch to implement from primary sources: OpenRouter's OAuth PKCE guide, the Tailscale Serve/Funnel CLI reference, the MCP SDK's source, and the hackathon rules.
- **Property-based testing.** Hypothesis properties tied to requirements: segmentation independent of chunk size, any substring of a transcript finds it, time round-trips, masked keys reveal at most 4 characters, LAN filtering, config edits keep comments. The first run found a real bug (segment timestamps drifted by a microsecond depending on chunk size), now fixed.
- **Verification on real systems.** Real Whisper and LLM runs; headless Chrome screenshots of every console page (caught layout and rendering bugs); a fake microphone driven over the DevTools protocol for the phone recorder, including over real Tailscale HTTPS; and the full suite, the demo, the server and Docker run on a Windows 11 laptop over SSH, which found Windows-only bugs (duplicate microphones across audio APIs, Chinese device names mis-decoded, Tailscale ports already taken).
- Not used: Kiro CLI/Web/Crew, custom agents, Kiro powers.

### Challenges we ran into

- Driving an unmodified consumer voice gadget meant implementing its server protocol exactly, from the firmware source, including pairing codes and spoken delete confirmation.
- Telling "me" from "other" without a heavy diarization model: word-level timestamps scored against the nearest speaker-embedding window.
- Hugging Face's newer xet transfer stalls on large files on some networks (official site and mirror alike); model downloads now use plain HTTP with live progress.
- Making every module reconfigurable at runtime without losing audio in flight.

### Accomplishments that we're proud of

- The whole loop works without hardware, in one command, on macOS, Windows and Docker.
- Any MCP agent gets your real-world context, and you stay in control of every byte.
- ~430 tests, including property-based tests, run in about 15 seconds without network or models.

### What we learned

Spec-first felt slower for the first hour and paid back every time the plan changed. Rules that can be tested survive; rules that can't, drift.

### What's next

- Activity from every AI client: one portable Agent Skill (`SKILL.md`) and MCP tools so Claude Code, Codex, Cursor, Hermes and OpenClaw log what you worked on and where, so you can ask "where was I doing X last Thursday?" and continue.
- Sync to memory hubs people already use (Basic Memory, Graphiti, OpenMemory).
- More ears: images and video, and other open capture devices such as Omi.
- Hosted assistants such as Amazon Quick over an HTTPS tunnel with OAuth.

---

## Pre-existing code and third-party components (disclosure)

All Locket code was written during the submission period (first commit 2026-11-24). Locket uses these open-source components without modification:

- **xiaozhi-esp32 firmware** (MIT), flashed unmodified on the optional ESP32 device. It is not included in the repository; Locket implements its server protocol.
- Open-source libraries and models: faster-whisper and the Systran Whisper models, sherpa-onnx with the 3D-Speaker CAM++ speaker model and MeloTTS, FastAPI, the MCP Python SDK, PyAV, huggingface_hub, tomlkit, segno, Hypothesis.
- Optional third-party APIs chosen by the user (Zhipu GLM, DeepSeek, OpenAI, OpenRouter) and Tailscale for remote access.

## Built with

python, fastapi, faster-whisper, sherpa-onnx, sqlite, mcp, esp32, xiaozhi, tailscale, ollama, kiro

---

## Testing instructions for judges

No account or credentials are needed; Locket runs entirely on your machine.

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) (macOS, Windows or Linux).
2. `git clone https://github.com/gyf2026/locket && cd locket/server && uv sync`
3. `uv run locket demo`: transcribes a sample English conversation locally (on a Chinese-language system it uses a Chinese sample; force English with `LOCKET_LANG=en`), organizes it (if an LLM is configured), and shows another process reading it over MCP. The first run downloads the Whisper `small` model (~460 MB); in mainland China set `HF_ENDPOINT=https://hf-mirror.com`.
4. `uv run locket serve`: starts recording from the laptop mic and opens the admin console at http://localhost:8765/ (English follows your browser). Pick a memory-organizer model on the first screen (any OpenAI-compatible key, or Ollama for fully local), speak for a minute, and see memories appear on the Memories page a few minutes later.
5. Connect any MCP client: create a token on **Agents & tokens** and paste the printed config, or use `http://localhost:8765/mcp` with `Authorization: Bearer <token>`.
6. Docker: `docker compose up -d --build`, then `docker compose exec locket locket token add me --scope owner` and log in to the console with that token.

The ESP32 device is optional; all features except the voice gadget work on a laptop.
