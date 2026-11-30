# How we built Locket with Kiro

Locket was built by one person with Kiro over about a week. Everything Kiro used lives in [`.kiro/`](../.kiro), committed with the code. Day-to-day notes (in Chinese) are in [`KIRO_NOTES.md`](KIRO_NOTES.md); hand-off notes for the next session are in [`HANDOFF.md`](HANDOFF.md).

## Spec-driven development

[`.kiro/specs/memory-hub/`](../.kiro/specs/memory-hub) holds the requirements (19 numbered sections), the design, and the task list (50+ sub-tasks). Kiro worked through `tasks.md` in order: write tests first, implement, run `uv run pytest`, tick the box, commit with a message describing the change. About 50 commits; the suite now has ~390 tests that run in ~13 s without network or models.

The rule we kept: **change the spec before the code.** When the plan changed, the spec changed first, and the diff is visible in git:

- Chinese full-text search: FTS5's default tokenizer can't split Chinese, so the design switched to the `trigram` tokenizer with a `LIKE` fallback for queries under 3 characters.
- Tokens moved from the TOML file into SQLite, so `locket token add` never rewrites a user's config.
- The device plan changed from custom ESP32 firmware to the unmodified open-source xiaozhi firmware, with Locket implementing xiaozhi's OTA and WebSocket protocol. The design section records the protocol behavior verified against the firmware's source.
- Speaker separation was narrowed from "me / A / B" to "me / other" after discussing it with the user. That removed a diarization model and kept the install free of PyTorch.
- On day 6 the user repositioned the product (audio now, images and video later; cloud LLMs by default with Ollama as the local option; laptop mic as the main input; a web admin console that agents can also drive). Kiro rewrote steering and requirements 15–18 first, then built it task by task.
- Requirement 19 (network access from the console: LAN toggle with in-process restart, Tailscale Serve/Funnel, phone QR pairing) was specified before any code.
- A proposed dependency (WhisperX) was evaluated against the design and recorded as "not now, optional provider later" with the reasons.

## Steering

[`.kiro/steering/`](../.kiro/steering) is loaded into every session, so a new session starts with full context:

- `product.md`: what Locket is, principles (local transcription, explicit consent for any cloud service, 24 h audio retention, owner-only actions), and what is out of scope.
- `tech.md`: stack and rules that prevented rework, e.g. `pathlib` and explicit UTF-8 everywhere, no colons in file names, `sounddevice` imported only when used, `/data` must be a named volume, secrets only in env or a mode-600 `.env`, logs never contain transcripts or keys, the admin console is static files with no inline script.
- `structure.md`: one line per module, kept current as modules were added.
- `workflow.md`: the loop above, plus "never push, publish, or change user-level MCP config without asking".

The cross-platform rules were written into `tech.md` the moment the user asked for Windows and Docker support. Later Windows and Docker runs needed only a handful of fixes, all of them outside what the rules covered.

## Hooks

[`.kiro/hooks/`](../.kiro/hooks):

- **`server-tests-on-save`**: saving a Python file under `server/` runs the fast test suite.
- **`design-sync-reminder`**: saving `design.md` or `requirements.md` makes Kiro check `tasks.md` for new requirements without tasks, stale requirement numbers, and tasks for removed designs. It fired on every spec edit and caught real gaps at least eight times, for example:
  - the segmenter became its own module and task 3.1 still described the old layout;
  - `locket llm setup` was added to the design without a task (became 4.1a);
  - the "owner token" (needed because Docker's gateway hides that the browser is on the same machine) was designed without a task (became 10.5a);
  - requirement 19 got its own task group 11.

## MCP

Locket is itself an MCP server: 11 memory tools and 13 admin tools, over stdio (`locket mcp`, token in `LOCKET_TOKEN`) and Streamable HTTP (`/mcp`, Bearer token). The SDK changed under us (`mcp` 2.x renamed `FastMCP` to `MCPServer`); Kiro read the installed SDK's source and implemented against the new API, including reading the caller's Bearer token from request headers to enforce scopes per tool.

To let Kiro read your own memories, create a token in the console and add the printed config to `.kiro/settings/mcp.json`, then ask Kiro "what did I decide in this morning's meeting?".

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
