# Architecture

Locket runs a local Python service with a shared SQLite database. The HTTP server hosts the console, recording endpoints, background jobs and MCP. The local CLI and stdio MCP can open the same data directory in separate processes. Use matching server and CLI versions.

See the [capabilities guide](CAPABILITIES.zh-CN.md) for user workflows and the [API contract](API_CONTRACT.md) for commands, scopes and response formats.

```mermaid
flowchart LR
  subgraph Inputs
    MIC[Laptop mic<br/>sounddevice]
    PHONE[Phone browser<br/>/record, AudioWorklet]
    ESP[ESP32<br/>xiaozhi firmware, Opus]
    DEV[Other device<br/>PCM over WebSocket]
    FILE[Audio file]
    DIR[Local or mounted directory]
  end

  subgraph Locket["Local service and data directory"]
    META[Directory scan and metadata tasks]
    ACCESS[Source grants and event access]
    CTX[ContextService<br/>materials, facts, evidence]
    SEG[Segmenter<br/>energy VAD]
    ASR[ASR<br/>SenseVoice / faster-whisper / cloud]
    SPK[Speaker labeler<br/>CAM++ enrollment and anonymous speaker labels]
    DB[(SQLite + FTS5<br/>segments, memories, tags)]
    SUM[Summarizer<br/>summaries, conversations,<br/>topics, people, daily profile]
    SVC[MemoryService]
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
  DIR -->|local CLI| META --> DB
  DB --- ACCESS
  SVC --- CTX --- DB
  SEG --> ASR --> DB
  ASR -->|optional| SPK --> DB
  DB --> SUM --> DB
  SUM <--> LLM
  AGT <--> LLM
  DB --- SVC
  SVC --- AGT
  ESP -->|authorized voice question| AGT
  AGT --> TTS -->|enabled device| ESP

  AGENTS[Kiro, Claude, Cursor, ...] <-->|MCP stdio / HTTP /mcp| SVC
  AGENTS -->|admin tools| ADM
  WEB[Admin console<br/>http://localhost:8765/] --> ADM
  WEB --> SVC
  ADM -->|console narration| TTS
  TTS -->|WAV| WEB
  AGENTS <-->|MCP directory tools| ACCESS
```

## Components and model selection

Scene recommendations and explicit selections in [features.py](../server/src/locket_server/features.py) determine which components run. Component selection, installed libraries, available model files and authorization are separate checks. The native installer and CLI can install optional libraries without fetching weights. Container builds select extras at build time.

Narration defaults to off. The owner can enable the console channel or individual approved ESP32 devices. The [narration service](../server/src/locket_server/narration.py) creates a shared synthesizer on demand and discards it when reconfigured. Recording and speaker identification can operate without narration.

Questions use the default language model. Summary, organization and explicit dimension extraction can each use a separate endpoint. Cloud overrides require consent. [Model probes](../server/src/locket_server/model_routes.py) send synthetic prompts only on request and never execute returned tool calls. Probe failures do not switch providers.

## Audio and memory pipeline

1. **Capture.** Each source yields 16 kHz 16-bit mono PCM. The laptop mic is managed by `SourceManager` (start, pause, switch device at runtime). The phone and desktop send bounded PCM clips using `/api/recordings` with an upload token, recording ID and capture time. Other streaming clients can connect over WebSocket with a recording upload token. xiaozhi devices speak their own protocol (OTA config, activation code pairing, Opus frames), implemented server-side so the standard firmware can connect alongside supported recorder builds.
2. **Segment.** An energy VAD cuts speech at pauses (≥0.8 s) or at 30 s. Each segment is saved as a WAV file (kept 24 h) and queued.
3. **Transcribe.** The transcription worker starts on demand. The local SenseVoiceSmall-int8 option uses sherpa-onnx and aligns its token timestamps to the original audio for speaker labeling. SenseVoice and the optional faster-whisper models use the bundled Silero VAD.
4. **Label speakers when enabled.** CAM++ compares 1.5-second voiced windows with enrolled samples. A matching source takes priority over general samples for each person. Unmatched voices get temporary speaker numbers within the recording, and ASR timestamps align the labels with the text.
5. **Organize with a configured model.** Every few minutes, new sentences are grouped by gaps (15 min) and sent to the LLM, which returns JSON: a summary, or a conversation with decisions, my to-dos, and what the other side promised, plus topic/person/keyword tags (reusing existing topic names). Once a day the previous day's memories update a long-term profile.
6. **Index.** When semantic search is ready, a background job embeds new and edited memories with the selected local text encoder (FastEmbed or a compatible ONNX directory) and stores the vectors next to them. Profiles and raw transcripts are not embedded.
7. **Serve.** `MemoryService` checks the caller's scopes and answers MCP tools, the admin console, and the built-in memory agent from the same code. For ordinary memory search, the service merges FTS5 results and optional semantic matches using reciprocal rank fusion. [Hybrid search](../server/src/locket_server/memory_search.py) limits candidate IDs by source, time and other filters before semantic ranking. Fusion precedes pagination. Keyword search remains available without an embedding model.

Agents read and write through `MemoryService` and its cross-agent context layer (`ContextService`: Materials → Facts → Evidence, plus deterministic entity resolution without LLMs on the read path). Agents report structured items or freeform text (`report`); ordinary reports enter a pending material queue with their upload-time scope snapshot. Project-restricted connections submit structured items only. Accepted items on that path become proposals directly, without model assignment to another project. Check both origin and state before attributing a decision to a user. Agents query facts (`query_facts`, `get_handoff`, `resolve_entity`), inspect per-fact evidence snippets (`get_evidence`), track state changes (`list_changes`), and correct or delete facts (`update_fact`, `delete_fact`, plus `confirm_fact` for authorized reviewers with category permissions). Every edit keeps history in `ctx_fact_edits` (and `memory_edits` for journal items), and sensitive facts require explicit `sensitive:write` / `sensitive:read` / `sensitive:edit` token scopes (read+write category scopes are always required too).

## Directory inputs and retrieval dimensions

The local operator registers a directory and starts a scan. [Inputs](../server/src/locket_server/inputs.py) tracks each source, file, content version and event separately. The service processes queued JPEG and PNG metadata tasks when image processing and its runtime are available. The server dispatches metadata jobs one at a time to a subprocess, yields to active audio processing and enforces a default 90-second timeout. A lease limits when a worker can commit a result. A user correction supersedes the previous event. Original files stay outside the database.

MCP directory tools require an eligible memory reader and a separate grant on the source. Summary and original access are distinct. The original read checks access again after reading the file and compares its digest. Directory events stay separate from ordinary memory search and automatic profile generation.

[Dimension definitions](../server/src/locket_server/input_dimensions.py) provide typed filters for transcript segments, memories, facts and directory events. Each query retains its own access checks. Capture time, import time and processing time have separate meanings. Explicit model extraction for an image uses the current user-confirmed text only.

## Configuration at runtime

`AdminService` is shared by the web console (REST under `/api/admin/`) and MCP admin tools. The service validates changes including cloud consent, preserves comments in `locket.toml` with `tomlkit`, then calls `Runtime.apply` to update affected components. Only the owner can change feature selections through the console. Restart the service after using the CLI to change selections or install dependencies. If applying fails, the file is restored. Settings that need a new socket (listen address, port) trigger an in-process restart from the console.

## Identity and access

| Caller | How it is identified | Can do |
|---|---|---|
| Browser on this computer | loopback address, no proxy headers, `Host` is localhost; once a console password is set, a signed login session is required | everything ("owner") |
| Agent | Bearer token over HTTP or configured stdio token | operations allowed by scopes, resource constraints and applicable grants |
| Recorder or device | upload credentials or approved device identity | permitted input and device operations |
| Docker host, remote browser | `owner` token created from the CLI, or console login | everything |

Owner-only actions include entering keys, first-time cloud consent, OpenRouter login, changing feature selections, setting the console password. Writes from the console require an `X-Locket-Admin` header and same-origin, which blocks CSRF and DNS rebinding. Pages are static files under a strict CSP and render data with DOM text nodes only.

## Storage

Each data directory uses a SQLite database in WAL mode. Tables include `sources`, `audio`, `segments` (+FTS5 trigram index for Chinese substring search), `memories` (summaries, conversations, observations, profiles, activities; +FTS5), `memory_tags`, `memory_edits` (previous versions), `memory_vectors`, `ctx_*` cross-agent context tables (`ctx_materials`, `ctx_entities`, `ctx_aliases`, `ctx_facts` + FTS5 trigram, `ctx_fact_entities`, `ctx_evidence`, `ctx_changes`, `ctx_fact_edits`, `ctx_vectors`, `ctx_state`, `ctx_metrics`), `tokens` (SHA-256 hash + reversible `secret` for owner reveal), `devices`, `voice_samples`, `admin_log`, `runtime_status` (heartbeat read by the stdio MCP process and the CLI). Schema upgrades run automatically (currently [schema version 34](../server/src/locket_server/store.py)) after creating a backup snapshot in `backups/`. The database can optionally be migrated to an encrypted SQLCipher file (`locket db encrypt`, requires `sqlcipher3-binary`); otherwise it remains plaintext SQLite. Raw audio lives in `data/audio/`. The default retention is 24 hours. Clips kept by the owner and failed transcriptions are retained beyond that window.

The [input tables](../server/src/locket_server/foundation_schema.py) include grants, task leases, version history and audit events. A database snapshot includes directory paths and grants. The snapshot restore command pauses restored sources and removes their grants. Keep external originals, model files and encryption keys separately. The portable JSON export omits directory records.

## Platforms

| | macOS / Windows | Docker |
|---|---|---|
| Inputs | mic, phone, ESP32, files | phone, ESP32, files |
| MCP | stdio or HTTP | HTTP |
| Local LLM address | `localhost:11434` | `host.docker.internal:11434` (filled in automatically) |
| Data | `server/data/` | named volume `locket-data` (startup warns if not mounted) |
| Background | `locket service`: LaunchAgent (macOS), logon task without a window (Windows), systemd user unit (Linux) | Docker restart policy |

## Tech

Python 3.12+, uv, FastAPI/uvicorn, official `mcp` SDK, httpx, tomlkit and segno. Optional runtimes include Pillow (photo metadata), faster-whisper (CTranslate2), PyAV (decode, Opus), sherpa-onnx (SenseVoice transcription, CAM++ speaker embedding, MeloTTS), fastembed (multilingual embeddings on ONNX Runtime). No PyTorch. The admin console, journal and phone recorder use React and TypeScript. Vite builds the local assets served by the backend.
