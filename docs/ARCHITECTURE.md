# Architecture

Locket is one Python process (`locket serve`) on the user's computer. The core (segmenting, transcription, storage, memory organization, the memory service) knows nothing about where audio comes from or which ASR/LLM is used. Everything around it plugs in through three interfaces, `AudioSource`, `ASR` and `ChatClient`, chosen by configuration and switchable at runtime from the admin console or by an agent.

See the [current capabilities guide (Chinese)](CAPABILITIES.zh-CN.md) for supported user workflows and platform boundaries. The full design lives in [`.kiro/specs/memory-hub/design.md`](../.kiro/specs/memory-hub/design.md); requirements in [`requirements.md`](../.kiro/specs/memory-hub/requirements.md).

```mermaid
flowchart LR
  subgraph Inputs
    MIC[Laptop mic<br/>sounddevice]
    PHONE[Phone browser<br/>/record, AudioWorklet]
    ESP[ESP32<br/>xiaozhi firmware, Opus]
    DEV[Other device<br/>PCM over WebSocket]
    FILE[Audio file]
  end

  subgraph Locket["locket serve (your computer)"]
    SEG[Segmenter<br/>energy VAD]
    ASR[ASR<br/>SenseVoice / faster-whisper / cloud]
    SPK[Speaker labeler<br/>CAM++ enrollment and anonymous speaker labels]
    DB[(SQLite + FTS5<br/>segments, memories, tags)]
    SUM[Summarizer<br/>summaries, conversations,<br/>topics, people, daily profile]
    SVC[MemoryService<br/>scopes: read / write / admin]
    ADM[AdminService<br/>settings, runtime hot-swap]
    AGT[Memory agent<br/>Q&A, confirmed deletes]
    TTS[TTS<br/>MeloTTS local / cloud]
  end

  LLM[(LLM provider<br/>GLM / DeepSeek / OpenAI /<br/>OpenRouter / Ollama)]

  MIC --> SEG
  PHONE -->|HTTPS /api/recordings| ASR
  DEV -->|ws /ws/audio| SEG
  ESP -->|/xiaozhi/v1| SEG
  FILE --> SEG
  SEG --> ASR --> SPK --> DB
  DB --> SUM --> DB
  SUM <--> LLM
  AGT <--> LLM
  DB --- SVC
  SVC --- AGT
  ESP <-->|wake word: question / spoken answer| AGT
  AGT --> TTS --> ESP

  AGENTS[Kiro, Claude, Cursor, ...] <-->|MCP stdio / HTTP /mcp| SVC
  AGENTS -->|admin tools| ADM
  WEB[Admin console<br/>http://localhost:8765/] --> ADM
  WEB --> SVC
```

## Pipeline

1. **Capture.** Each source yields 16 kHz 16-bit mono PCM. The laptop mic is managed by `SourceManager` (start, pause, switch device at runtime). The phone and desktop send bounded PCM clips using `/api/recordings` with an upload token, recording ID and capture time. Other streaming clients can connect over WebSocket with a recording upload token. xiaozhi devices speak their own protocol (OTA config, activation code pairing, Opus frames), implemented server-side so the firmware stays unmodified.
2. **Segment.** An energy VAD cuts speech at pauses (≥0.8 s) or at 30 s. Each segment is saved as a WAV file (kept 24 h) and queued.
3. **Transcribe.** A worker thread runs the ASR. The local SenseVoiceSmall-int8 option uses sherpa-onnx and aligns its token timestamps to the original audio for speaker labeling. SenseVoice and the optional faster-whisper models use the bundled Silero VAD.
4. **Label speakers.** CAM++ compares 1.5-second voiced windows with enrolled samples. A matching source takes priority over general samples for each person. Unmatched voices get temporary speaker numbers within the recording, and ASR timestamps align the labels with the text.
5. **Organize.** Every few minutes, new sentences are grouped by gaps (15 min) and sent to the LLM, which returns JSON: a summary, or a conversation with decisions, my to-dos, and what the other side promised, plus topic/person/keyword tags (reusing existing topic names). Once a day the previous day's memories update a long-term profile.
6. **Index.** A background job embeds new and edited memories with a local multilingual model (fastembed, ONNX, about 220 MB) and stores the vectors next to them. Profiles and raw transcripts are not embedded.
7. **Serve.** `MemoryService` checks the caller's scopes and answers MCP tools, the admin console, and the built-in memory agent from the same code. A search with a query runs keyword (FTS5) and semantic (cosine over the in-memory vectors, threshold 0.35) in parallel and merges them with reciprocal rank fusion; filters for kind, time, topic, person and client apply to both.

Agents read and write through `MemoryService` and its cross-agent context layer (`ContextService`: Materials → Facts → Evidence, plus deterministic entity resolution without LLMs on the read path). Agents report structured items or freeform text (`report`); **everything enters a single ingestion pipeline** — both items and text become pending materials and are reviewed by the organizer model before becoming `proposed` facts, with the token's upload-time scope snapshot enforced as the write ceiling. Agents query facts (`query_facts`, `get_handoff`, `resolve_entity`), inspect per-fact evidence snippets (`get_evidence`), track state changes (`list_changes`), and correct or delete facts (`update_fact`, `delete_fact`, plus `confirm_fact` for `admin` tokens). Every edit keeps history in `ctx_fact_edits` (and `memory_edits` for journal items), and sensitive facts require explicit `sensitive:write` / `sensitive:read` / `sensitive:edit` token scopes (read+write category scopes are always required too).

## Configuration at runtime

`AdminService` is shared by the web console (REST under `/api/admin/`) and MCP admin tools. A change is validated (including cloud privacy consent), written to `locket.toml` with comments preserved (`tomlkit`), then applied by `Runtime.apply`, which rebuilds only what changed: the ASR is swapped between two segments, the LLM client is replaced for the summarizer and connected devices, the mic is reopened. If applying fails, the file is restored. Settings that need a new socket (listen address, port) trigger an in-process restart from the console.

## Identity and access

| Caller | How it is identified | Can do |
|---|---|---|
| Browser on this computer | loopback address, no proxy headers, `Host` is localhost; once a console password is set, a signed login session is required | everything ("owner") |
| Agent / device / phone | Bearer token (`read`, `write`, `delete`, `admin`) | what the scopes allow |
| Docker host, remote browser | `owner` token created from the CLI, or console login | everything |

Owner-only actions: entering keys, first-time cloud consent, OpenRouter login, creating tokens, opening network access, setting the console password. Writes from the console require an `X-Locket-Admin` header and same-origin, which blocks CSRF and DNS rebinding. Pages are static files under a strict CSP and render data with DOM text nodes only.

## Storage

One SQLite file (WAL) per data directory: `sources`, `audio`, `segments` (+FTS5 trigram index for Chinese substring search), `memories` (summaries, conversations, observations, profiles, activities; +FTS5), `memory_tags`, `memory_edits` (previous versions), `memory_vectors`, `ctx_*` cross-agent context tables (`ctx_materials`, `ctx_entities`, `ctx_aliases`, `ctx_facts` + FTS5 trigram, `ctx_fact_entities`, `ctx_evidence`, `ctx_changes`, `ctx_fact_edits`, `ctx_vectors`, `ctx_state`, `ctx_metrics`), `tokens` (SHA-256 hash + reversible `secret` for owner reveal), `devices`, `voice_samples`, `admin_log`, `runtime_status` (heartbeat read by the stdio MCP process and the CLI). Schema upgrades run automatically (currently `SCHEMA_VERSION = 21`) after creating a backup snapshot in `backups/`. The database can optionally be migrated to an encrypted SQLCipher file (`locket db encrypt`, requires `sqlcipher3-binary`); otherwise it remains plaintext SQLite. Raw audio lives in `data/audio/`. The default retention is 24 hours. Clips kept by the owner and failed transcriptions are retained beyond that window.

## Platforms

| | macOS / Windows | Docker |
|---|---|---|
| Inputs | mic, phone, ESP32, files | phone, ESP32, files |
| MCP | stdio or HTTP | HTTP |
| Local LLM address | `localhost:11434` | `host.docker.internal:11434` (filled in automatically) |
| Data | `server/data/` | named volume `locket-data` (startup warns if not mounted) |
| Background | `locket service`: LaunchAgent (macOS), logon task without a window (Windows), systemd user unit (Linux) | Docker restart policy |

## Tech

Python 3.12, uv, FastAPI/uvicorn, faster-whisper (CTranslate2), PyAV (decode, Opus), sherpa-onnx (SenseVoice transcription, CAM++ speaker embedding, MeloTTS), fastembed (multilingual embeddings on ONNX Runtime), official `mcp` SDK, httpx, tomlkit, segno (QR codes). No PyTorch. The admin console, journal and phone recorder use React and TypeScript. Vite builds the local assets served by the backend.
