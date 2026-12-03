# How we built Locket with Kiro

Locket was built by one person with Kiro over about a week. Everything Kiro used lives in [`.kiro/`](../.kiro), committed with the code. Day-to-day notes (in Chinese) are in [`KIRO_NOTES.md`](KIRO_NOTES.md); hand-off notes for the next session are in [`HANDOFF.md`](HANDOFF.md).

The specs and steering are written in Chinese, the developer's working language; [an English overview](#english-overview-of-kiro) is at the end of this page.

## Which Kiro

Everything was built in the **Kiro IDE**, mostly in long agent sessions where Kiro read the spec, wrote tests and code, ran them, and committed. We didn't use Kiro CLI, Web or Crew, didn't write custom agents, and didn't install any Kiro powers; what made the difference here was specs, steering, hooks and verification on real systems. Kiro did hand work to built-in sub-agents where a clean context helped, for example the documentation agent that looked up how workspace MCP configs reference secrets (`${LOCKET_TOKEN}`, approved env vars), which shaped `.kiro/settings/mcp.json`.

## Spec-driven development

[`.kiro/specs/memory-hub/`](../.kiro/specs/memory-hub) holds the requirements (20 numbered sections), the design, and the task list (50+ sub-tasks). Kiro worked through `tasks.md` in order: write tests first, implement, run `uv run pytest`, tick the box, commit with a message describing the change. About 55 commits; the suite now has ~400 tests, including property-based tests, that run in ~14 s without network or models.

The rule we kept: **change the spec before the code.** When the plan changed, the spec changed first, and the diff is visible in git:

- Chinese full-text search: FTS5's default tokenizer can't split Chinese, so the design switched to the `trigram` tokenizer with a `LIKE` fallback for queries under 3 characters.
- Tokens moved from the TOML file into SQLite, so `locket token add` never rewrites a user's config.
- The device plan changed from custom ESP32 firmware to the unmodified open-source xiaozhi firmware, with Locket implementing xiaozhi's OTA and WebSocket protocol. The design section records the protocol behavior verified against the firmware's source.
- Speaker separation was narrowed from "me / A / B" to "me / other" after discussing it with the user. That removed a diarization model and kept the install free of PyTorch.
- On day 6 the user repositioned the product (audio now, images and video later; cloud LLMs by default with Ollama as the local option; laptop mic as the main input; a web admin console that agents can also drive). Kiro rewrote steering and requirements 15–18 first, then built it task by task.
- Requirement 19 (network access from the console: LAN toggle with in-process restart, Tailscale Serve/Funnel, phone QR pairing) was specified before any code.
- A proposed dependency (WhisperX) was evaluated against the design and recorded as "not now, optional provider later" with the reasons.
- Before submitting, Kiro read the official rules against the repo and turned the gaps into requirement 20 (English UI and CLI) and task group 12.

**Compared with vibe coding.** The first hours felt slower: requirements, a design with interfaces, and a task list before any code. It paid back every time the plan moved. Three times the scope changed sharply (custom firmware → unmodified xiaozhi firmware; "me / A / B" → "me / other"; a product repositioning on day 6). Each time the change was a reviewed diff to the spec, the hook pointed at the tasks that no longer matched, and the code followed. Nothing half-built was left behind. The spec also made sessions resumable: a new session read `HANDOFF.md`, the steering and `tasks.md`, and picked up at the next unchecked box without re-explaining anything.

## Steering

[`.kiro/steering/`](../.kiro/steering) is loaded into every session, so a new session starts with full context:

- `product.md`: what Locket is, principles (local transcription, explicit consent for any cloud service, 24 h audio retention, owner-only actions), and what is out of scope.
- `tech.md`: stack and rules that prevented rework, e.g. `pathlib` and explicit UTF-8 everywhere, no colons in file names, `sounddevice` imported only when used, `/data` must be a named volume, secrets only in env or a mode-600 `.env`, logs never contain transcripts or keys, the admin console is static files with no inline script.
- `structure.md`: one line per module, kept current as modules were added.
- `workflow.md`: the loop above, plus "never push, publish, or change user-level MCP config without asking".

The strategy that made the biggest difference: **write a rule the moment a decision is made, and phrase it so a test can check it.** The cross-platform rules went into `tech.md` the moment the user asked for Windows and Docker support; later Windows and Docker runs needed only a handful of fixes, all outside what the rules covered. "Logs never contain transcripts" and "the console never uses innerHTML" are both rules and tests. When the English UI was added, the rule "every UI string goes through `t()` and has an English entry" went into `tech.md` together with a test that fails on any untranslated literal.

## Hooks

[`.kiro/hooks/`](../.kiro/hooks):

- **`server-tests-on-save`**: saving a Python file under `server/` runs the fast test suite.
- **`design-sync-reminder`**: saving `design.md` or `requirements.md` makes Kiro check `tasks.md` for new requirements without tasks, stale requirement numbers, and tasks for removed designs. It fired on every spec edit and caught real gaps at least eight times, for example:
  - the segmenter became its own module and task 3.1 still described the old layout;
  - `locket llm setup` was added to the design without a task (became 4.1a);
  - the "owner token" (needed because Docker's gateway hides that the browser is on the same machine) was designed without a task (became 10.5a);
  - requirement 19 got its own task group 11.

## MCP

Locket is itself an MCP server: 11 memory tools and 14 admin tools, over stdio (`locket mcp`, token in `LOCKET_TOKEN`) and Streamable HTTP (`/mcp`, Bearer token). The SDK changed under us (`mcp` 2.x renamed `FastMCP` to `MCPServer`); Kiro read the installed SDK's source and implemented against the new API, including reading the caller's Bearer token from request headers to enforce scopes per tool.

The repo ships a workspace MCP config, [`.kiro/settings/mcp.json`](../.kiro/settings/mcp.json), that connects Kiro to a running Locket over HTTP. The token is referenced as `${LOCKET_TOKEN}`, so the file holds no secret and can be committed. Read-only tools are auto-approved; admin tools such as `pause_listening` ask for confirmation each time. With it, Kiro can answer "what did I decide in this morning's meeting?" from your own memories, or pause the mic when asked.

During development Kiro also used its built-in web fetch to read primary sources instead of guessing: OpenRouter's OAuth PKCE guide, the Tailscale Serve and Funnel CLI reference, WhisperX's dependency list, and the hackathon rules.

## Property-based testing

[`server/tests/test_properties.py`](../server/tests/test_properties.py) uses Hypothesis to check properties that must hold for any input, each tied to a requirement:

- **Segmentation doesn't depend on how audio is chunked** (req. 2.3): the same speech fed in one piece or in random chunk sizes must give identical segments.
- **Any substring of a stored transcript finds it** (req. 10.3), with Chinese, ASCII, quotes, `%`, `_` and FTS operators mixed in, across the trigram FTS path and the short-query `LIKE` path.
- **ISO times round-trip** to the same instant in any time zone (req. 6.1).
- **Masked keys never reveal more than the last 4 characters** (tech rule on secrets).
- **LAN address filtering** only ever returns unique private IPv4 addresses, never loopback or Tailscale (req. 19.1).
- **Editing one config value keeps the user's comments and every other value** (req. 15.1).

The first run found a real bug the unit tests had missed: a segment's start time differed by one microsecond depending on chunk size, because each chunk's timestamp was re-derived with float arithmetic. The segmenter now keeps a sample-count clock and only re-anchors when the incoming time actually jumps. It's tiny, but timestamps are how memories are found and deleted by range, so they have to be exact.

## Verification beyond unit tests

Kiro checked behavior on real systems, not just with fakes:

- **Real models**: `locket demo` with real Whisper `small` and a cloud LLM; bilingual sample audio transcribed and summarized.
- **Browser**: headless Chrome screenshots of every console page. This caught two rendering bugs (nested arrays flattened one level only; `null` printed as text). Chrome's fake microphone, driven over the DevTools protocol, exercised the phone recording page end to end, including over a real Tailscale HTTPS address.
- **Windows and Docker over SSH**: Kiro ran the suite, the demo, the server and the console API on a Windows 11 laptop through SSH/PowerShell, and built the Docker image through a one-off scheduled task, because Docker's credential helper doesn't work in SSH sessions. This found real bugs:
  - `VOLUME` in the Dockerfile silently defeated the "data not persisted" warning;
  - Windows lists the same microphone under MME, DirectSound and WASAPI, so opening it by name failed;
  - JSON without `charset=utf-8` made PowerShell decode Chinese device names as Latin-1;
  - on both machines the user's Tailscale already served other apps on 443 (and on Windows also 8443 and 10000), so Locket now picks a free HTTPS port and only touches its own entry.
- **Docs**: provider auth flows were implemented from the official docs (OpenRouter OAuth PKCE, Tailscale Serve/Funnel CLI), fetched during development.

## What worked, what we'd change

- Writing the decision into the spec before coding meant scope changes (new device strategy, product repositioning) never left half-dead code behind; the hook made the task list follow automatically.
- Steering rules about secrets and logs became tests (keys never in config files or responses, logs without transcripts), so they kept holding as the code grew.
- We'd add the MCP connection to Kiro earlier. Having Kiro query its own development memories would have been the best demo of the idea.

## English overview of `.kiro`

**Steering** (`.kiro/steering/`)

- `product.md`: Locket organizes daily memories from audio (images and video later) on the user's own computer; any agent reads and writes them over MCP. Principles: local transcription by default; memory organization uses a cloud LLM by default with Ollama as the local option; explicit consent before any cloud service; raw audio kept 24 h; pause anytime; every module manageable from the web console or by an agent, but keys, first-time consent and tokens are owner-only; works without hardware.
- `tech.md`: Python 3.12 + uv; mic via sounddevice, streaming via WebSocket PCM and the xiaozhi protocol; faster-whisper behind an `ASR` interface; SQLite + FTS5; official MCP SDK; provider presets in `providers.py`; config in TOML edited with tomlkit, secrets only in env or a mode-600 `.env`; runtime hot-swap; static admin console with strict CSP and bilingual UI; cross-platform rules; device rules; code style (types, small functions, a test per module, no transcripts or keys in logs).
- `structure.md`: one line per module.
- `workflow.md`: read `HANDOFF.md` first; follow `tasks.md` in order; tests first; change the design before the code; one commit per task; never push, publish or change user-level MCP config without asking.

**Spec** (`.kiro/specs/memory-hub/`)

| # | Requirement |
|---|---|
| 1 | Audio input: WebSocket PCM, laptop mic (default), files, multiple sources, phone browser |
| 2 | Transcription: local faster-whisper by default, optional cloud ASR with consent |
| 3 | Summaries and daily profile; provider presets (GLM, DeepSeek, OpenAI, OpenRouter, Ollama, custom), OAuth for OpenRouter, test before save |
| 4 | Storage and deletion: 24 h audio retention, keep flag, delete by item or range, online backup |
| 5 | MCP: read, write, manage; per-agent tokens with scopes; stdio and HTTP |
| 6 | Memory agent: answers questions in the user's time zone, confirms before deleting |
| 7 | Privacy: show local vs cloud at startup; no transcripts or keys in logs |
| 8 | Status dashboard and `get_status` |
| 9 | Cross-platform: macOS, Windows, Docker with persistent volume and graceful shutdown |
| 10 | Index: topics, people, keywords, by-date view |
| 11 | Speakers: enroll your voice, label "me" / "other", voiceprint stays local |
| 12 | Conversation memories: decisions, my to-dos, their commitments |
| 13 | xiaozhi device: unmodified firmware, pairing code, wake-word Q&A, spoken delete confirmation, HTTPS tunnels |
| 14 | Speech synthesis: local MeloTTS, optional cloud |
| 15 | Runtime configuration: changes apply without restart, comments preserved, validated before write |
| 16 | Admin console: all modules, owner vs token access, CSRF and DNS-rebinding protection |
| 17 | Agent management through MCP, owner-only actions, admin log |
| 18 | Image and video entry points (planned) |
| 19 | Network access from the console: LAN toggle with in-process restart, Tailscale Serve/Funnel, phone QR pairing |
| 20 | Interface language: English and Chinese UI and CLI |

`design.md` describes each module and interface (with the xiaozhi protocol behavior checked against the firmware source), and `tasks.md` lists the 12 task groups with every completed sub-task ticked. The two remaining open items are live testing on the physical xiaozhi board.

**Hooks** (`.kiro/hooks/`): `server-tests-on-save` (run the fast suite when a Python file is saved) and `design-sync-reminder` (when the design or requirements change, check `tasks.md` and update it).
