# Privacy

Locket listens continuously, so privacy is part of the design, not an add-on. This page describes what the current version actually does. [中文版](PRIVACY.zh-CN.md)

## Where data goes

| Data | Default location | When it leaves your computer |
|---|---|---|
| Audio | This computer only (`data/audio/`) | Only if you enable cloud speech recognition in the console and confirm; then audio is uploaded to that provider |
| Transcripts | Local database | When the memory organizer uses a cloud provider, transcripts are sent to it |
| Summaries, conversations, profile | Local database | Same: sent to your chosen LLM provider when organizing and answering questions |
| Voiceprint | Local database | Never |
| Search vectors | Local database, computed by a local model | Never |
| Activities logged by agents | Local database | Sent to your LLM provider when updating the daily profile, like other memories |
| Spoken answers on the device | Synthesized locally | Only if you enable cloud speech synthesis; then the answer text is sent to it |
| API keys | Local `.env` (mode 600) | Only as a request header to the service they belong to |

- **The memory organizer recommends a cloud provider by default** (GLM, DeepSeek, OpenAI, OpenRouter), because small local models organize noticeably worse. The first time you enable a cloud provider, the console states what is sent and to which host, and saves only after you tick the confirmation. Choose Ollama to keep everything local. With no model configured, Locket only transcribes and searches locally.
- The console overview and the MCP tool `get_status` always show whether speech recognition and memory organization are local or cloud. The terminal prints it at startup too.
- The only built-in network traffic is: downloading speech, voiceprint, TTS, and search models you choose to enable in the console, calling the LLM/cloud provider you explicitly enabled, and a read-only public check against GitHub Releases every 6 hours (sends zero personal, device, or telemetry data; can be disabled or routed via a custom mirror in **System**).

## How long it is kept

- Raw audio is kept for 24 hours by default (configurable under Privacy & General) and then deleted, unless you mark it "keep" on the Memories page. Recordings whose transcription failed are never deleted automatically: they have no text, so the audio is the only original, and it stays until you delete it.
- Voice recordings awaiting voiceprint confirmation remain on this device until confirmed or dismissed, then follow the ordinary audio retention period.
- Transcripts and memories are kept until you delete them, one by one or by time range (the count is shown and must be confirmed). Agents can delete individual items through MCP, but never a whole time range.

## Your controls

- **Pause recording and pause reception**. Pausing on the phone or desktop closes that microphone. Pausing reception in the console rejects new uploads. When the phone or desktop detects this pause, it closes its microphone and waits for you to resume recording on that device. Already queued clips can upload after reception resumes. To stop a xiaozhi device's microphone, use its own controls. Reception stays paused across service restarts until you resume it.
- **Overlapping inputs**: when several inputs hear the same speech, Locket keeps the more complete transcript and deletes the duplicate transcript and its audio file (the kept one notes who else heard it). Turn this off on the Inputs page to keep every copy.
- **Who can access it & granular scopes**: opening the console from localhost needs no token, while requests from other devices, HTTPS tunnels, or Docker gateways always require a token (enable **Public Access Protection** before exposing Funnel). Each agent gets its own token with fine-grained category permissions: `read` / `write` independently across `profile`, `work`, `commitments`, `memory`, and `transcript`, plus `delete:own` (own records only) vs. `admin` + `delete:any` (records from any source). A first-time MCP Agent performs its initial full baseline sync strictly within its granted read scopes before switching to incremental sync; the write-side backfill never includes transcripts. Setting a console access password makes even localhost require a login, and deleting more than 10 records in one batch asks for that password again.
- **Token storage**: each agent token is stored as a SHA-256 hash for verification plus a reversible `secret` so the owner can reveal it again from the console (loopback owner only). The reversible secret is protected by whole-database encryption and never appears in logs or JSON exports.
- **Server-side secret redaction**: before storing MCP observations, work progress, activities, or profile facts, the server automatically scrubs common API keys, tokens, passwords, credential-bearing URLs, private key blocks, and long code blocks; the bundled Agent Skill likewise forbids logging secrets, source code, or verbatim chat logs.
- **MCP over the network**: you choose per connection whether an agent reaches Locket from this computer, the LAN, your tailnet or the public internet. Every MCP request needs a valid token. LAN addresses use plain http, so the token is visible to others on that network; prefer Tailscale. A public connection with `admin` must be confirmed separately.
- **Owner-only actions**: entering or changing keys, confirming a cloud service for the first time, OpenRouter login, creating and revoking tokens, opening network access (LAN, Tailscale, public URL), and setting the console access password. An agent asking for these only gets a pointer to the console.
- **Corrections**: you and agents with `write` can edit memories. Each edit records who made it, when and why, and keeps the previous version; you can restore any of them on the Memories page.
- **Activities**: the bundled Agent Skill tells agents not to log secrets, code, document contents or conversation text. Activities appear on the Memories page, where you can edit or delete them.
- **Traceability**: every memory records its source (which device, which agent) and time. The console lists recent admin actions (who, when, what changed; never keys or transcript text).
- Logs never contain transcript text or keys. A test checks this.

## Network access

- By default Locket listens on this computer only (`127.0.0.1`). LAN devices can connect only after you turn on LAN access on the Network access page, and they still need a token.
- Mobile browsers only record over HTTPS, so phones connect through an HTTPS tunnel:
  - **Tailscale Serve**: reachable only by devices in your tailnet. Recommended.
  - **Tailscale Funnel**: reachable by anyone who knows the address; you must confirm before turning it on. Requests still need a token.
  - Other tunnels: you set them up yourself and enter the URL in the console.
- Locket only adds and removes its own Tailscale Serve entry and never changes your other Serve or Funnel configuration.
- The link created by "Add phone" contains an upload-only token after the `#`. Browsers never send that part to the server, so it doesn't show up in proxy logs. Treat the link like a password and revoke the token on the Agents & tokens page when you're done.
- During an interruption, the phone recording page can retain up to about five minutes of audio for its current pairing in the browser’s IndexedDB. Acknowledged uploads are removed from the cache. Rejected clips (400, 409, 413) count toward the same limit and can be exported as WAV, retried or deleted with the original pairing. When opening the recording queue, the page clears clips older than 24 hours. Clearing this site’s browser data also clears its recordings. Closing the tab stops capture.

## Backups & database encryption

- Locket writes an automatic database snapshot every 12 hours into `backups/` and keeps the latest few. Each snapshot is a full database copy and includes the `tokens` table, so it contains usable tokens. Treat backup files as secrets and never share them or sync them to untrusted locations.
- Whole-database encryption is optional: `locket db encrypt` migrates the SQLite file to SQLCipher with a random 32-byte key stored at `data/.dbkey` (mode 0600). This requires the optional `sqlcipher3-binary` package. If it is not installed, the database stays **plaintext** SQLite and the console and `locket status` report that encryption is unavailable. Encryption protects data at rest; it does not change what is sent to a cloud provider you explicitly enable.

## Docker

- The database, audio, models and config all live in the named volume `locket-data`.
- Keys entered in the console are stored in `/data/.env` inside the volume (mode 600), so exporting or backing up the volume includes them. To avoid that, put keys in `locket.env` at the repository root (not in the volume, ignored by git).

## Voiceprint

- CAM++ recognizes enrolled voices and numbers other speakers within a recording. Only enroll a person who has agreed to it.
- Each person can have several general and device-specific samples. The Voiceprint page can enroll a sample from a recording saved by that device.
- Voiceprint vectors stay in the local database. If you enable cloud memory organization, speaker names in transcripts are included in the text it receives.
- Delete individual samples on the Voiceprint page. Existing transcripts retain the labels assigned when they were recorded.

## Other people's privacy

The device may record people around you. Many places require consent before recording. Tell people when it's appropriate, or pause listening. A xiaozhi device shows its listening state on screen; when the laptop mic is in use, the operating system shows its mic indicator.
