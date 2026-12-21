# Privacy

The host microphone defaults to off. Recording, source sharing and cloud processing have separate settings. [中文版](PRIVACY.zh-CN.md)

## Where data goes

Readers of a reviewed requirement can see the condition, statement time and review reason. Keep private quotations out of the reason. Image summary access allows searches of notes and OCR text in the current description.

| Data | Default location | When it leaves your computer |
|---|---|---|
| Audio | This computer only (`data/audio/`) | Only if you enable cloud speech recognition in the console and confirm; then audio is uploaded to that provider |
| Transcripts | Local database | When the memory organizer uses a cloud provider, transcripts are sent to it |
| Summaries, conversations, profile | Local database | Same: sent to your chosen LLM provider when organizing and answering questions |
| Voiceprint | Local database | Never |
| Search vectors | Local database, computed by a local model | Never |
| Activities logged by agents | Local database | Sent to your LLM provider when updating the daily profile, like other memories |
| Console and device narration | Off by default, enabled per output | Cloud synthesis sends the text to the chosen provider |
| Directory images and events | Originals stay in place. Paths, metadata and confirmations are in the database | Authorized agents can read summaries. Original access includes the entire file and may reveal location metadata |
| Manual dimension extraction | One selected record | Cloud extraction sends sanitized text. For photos this uses only the current user confirmation. Sanitization may miss private details |
| API keys | Local `.env` (mode 600) | Only as a request header to the service they belong to |

- Questions, summaries, organization and dimension extraction may use different endpoints. Review each cloud destination and consent setting. Running `locket model-routes --probe` with a task sends synthetic prompts to that endpoint and may incur fees. Probes exclude real memories.
- The console overview and the MCP tool `get_status` always show whether speech recognition and memory organization are local or cloud. The terminal prints it at startup too.
- Manually refreshing organizer rules or MCP guidance requests public JSON files from raw.githubusercontent.com. The backend omits local rules, tokens and reports from these requests.
- Other network activity includes downloading speech, voiceprint, TTS, and search models you choose to enable in the console, calling the LLM/cloud provider you explicitly enabled, and a read-only public check against GitHub Releases and the public repository rule JSON files every 6 hours (sends zero personal, device, or telemetry data; can be disabled or routed via a custom mirror in **System**).

## Directory files, managed copies and insights

Directory scans leave originals in place. Submitting a reference over MCP sends the image to the server and saves a copy in `inputs/managed/` beside the database. Avoid submission for one-time analysis. Summaries can include the submitter, notes and text extracted by optional OCR. Originals may include location data.

Managed references share a single source. Review the whole collection before granting access. Linking a project fact does not narrow the source grant to that project. Revocation affects subsequent reads and cannot recall delivered copies. Removing an index can leave files on disk. Protect snapshots and retained image files.

Handoffs and insights can include authorized evidence. Turning off insights disables clue retrieval and feedback on subsequent requests. It retains existing records and feedback. Project facts remain subject to their own permissions. Confirming a clue does not grant permission to perform an external action.

## How long it is kept

- Raw audio is kept for 24 hours by default (configurable under Privacy & General) and then deleted, unless you mark it "keep" on the Memories page. Recordings whose transcription failed are never deleted automatically: they have no text, so the audio is the only original, and it stays until you delete it.
- Voice recordings awaiting voiceprint confirmation remain on this device until confirmed or dismissed, then follow the ordinary audio retention period.
- Transcripts and memories are kept until you delete them, one by one or by time range (the count is shown and must be confirmed). Agents can delete individual items through MCP, but never a whole time range.

## Your controls

- **Pause recording and pause reception**. Pausing on the phone or desktop closes that microphone. Pausing reception in the console rejects new uploads. When the phone or desktop detects this pause, it closes its microphone and waits for you to resume recording on that device. Already queued clips can upload after reception resumes. To stop the ESP32 Cube’s microphone, use its own controls. Reception stays paused across service restarts until you resume it.
- **Overlapping inputs**: when several inputs hear the same speech, Locket keeps the more complete transcript and deletes the duplicate transcript and its audio file (the kept one notes who else heard it). Turn this off on the Inputs page to keep every copy.
- **Access and synchronization.** Each connection has its own category and resource limits. Reads are on demand by default. A baseline requires a pending action and `sync:initial` or `admin`, within existing read scopes. History backfill is separate and excludes speech transcripts. Unrestricted memory write access allows original user messages up to 500 characters during backfill and incremental sync (longer inputs are structured), and Agent replies up to 500 characters without structured compression (longer replies are moderately summarized within 500 characters). Cloud organization sends these materials to the configured model. Sensitive facts and directory access need additional grants. Revoking access cannot recall copies already shared. Share only the changes and evidence needed for a handoff. Keep full chats, credentials and tool logs out of reports. Past requests do not authorize new external actions.
- **Token storage.** The database contains SHA-256 verification hashes and recoverable tokens. Encryption at rest requires SQLCipher. Portable JSON exports exclude tokens. Protect the database, snapshots and keys.
- **Server-side secret redaction**: before storing MCP observations, work progress, activities, or profile facts, the server automatically scrubs common API keys, tokens, passwords, credential-bearing URLs, private key blocks, and long code blocks; the bundled Agent Skill likewise forbids logging secrets, source code, or verbatim chat logs.
- **MCP over the network**: you choose per connection whether an agent reaches Locket from this computer, the LAN, your tailnet or the public internet. Every MCP request needs a valid token. LAN addresses use plain http, so the token is visible to others on that network; prefer Tailscale. A public connection with `admin` must be confirmed separately.
- **Administration.** The manager preset includes all delegable scopes, including sensitive data and cross-source deletion. Review and narrow these grants before saving. A standalone `admin` scope keeps its existing meaning. Use a separate Bearer credential over HTTPS without console cookies. The owner controls keys, initial cloud consent, console password and component selection. Authorized administrators may create ordinary connections within their own grants. Credential rotation and revocation are limited to the creator or owner.
- **Corrections.** Journal edits keep previous versions. Fact edits, review, sensitive fields and deletion have separate permission checks. See the [API contract](API_CONTRACT.md).
- **Activities**: the bundled Agent Skill tells agents not to log secrets, code, document contents or long verbatim Agent replies (moderately summarize over 500 characters). Activities appear on the Memories page, where you can edit or delete them.
- **Traceability**: every memory records its source (which device, which agent) and time. The console lists recent admin actions (who, when, what changed; never keys or transcript text).
- Logs never contain transcript text or keys. A test checks this.

## Network access

- By default Locket listens on this computer only (`127.0.0.1`). LAN devices can connect only after you turn on LAN access on the Network access page, and they still need a token.
- Use HTTPS for remote browser recording. Options include a reverse proxy or the following tunnels.
  - **Tailscale Serve**: reachable only by devices in your tailnet. Recommended.
  - **Tailscale Funnel**: reachable by anyone who knows the address; you must confirm before turning it on. Requests still need a token.
  - Other tunnels: you set them up yourself and enter the URL in the console.
- Locket only adds and removes its own Tailscale Serve entry and never changes your other Serve or Funnel configuration.
- Browser pairing codes expire in ten minutes and work once. The site stores the upload token in localStorage. Anyone sharing the browser profile can use it. Bookmark only `/record`. Upload or export cached audio before forgetting the local credential. Remove the device in the console to revoke it. Keep custom recorder pairing paths out of proxy logs.
- During an interruption, the phone recording page can retain up to about five minutes of audio for its current pairing in the browser’s IndexedDB. Acknowledged uploads are removed from the cache. Rejected clips (400, 409, 413) count toward the same limit and can be exported as WAV, retried or deleted with the original pairing. When opening the recording queue, the page clears clips older than 24 hours. Clearing this site’s browser data also clears its recordings. Closing the tab stops capture.

## Backups & database encryption

- Manual, scheduled and pre-update snapshots include currently indexed managed image bytes. Back up external originals separately.
- Local health records include failure codes, notification attempts and acknowledgements by token. An acknowledgement cannot establish when a person saw a notification. Desktop alerts may appear on screen when enabled.

- Locket writes an automatic database snapshot every 12 hours into `backups/` and keeps the latest few. Each snapshot is a full database copy and includes the `tokens` table, so it contains usable tokens. Treat backup files as secrets and never share them or sync them to untrusted locations.
- Whole-database encryption is optional: `locket db encrypt` migrates the SQLite file to SQLCipher with a random 32-byte key stored at `data/.dbkey` (mode 0600). This requires the optional `sqlcipher3-binary` package. If it is not installed, the database stays **plaintext** SQLite and the console and `locket status` report that encryption is unavailable. Encryption protects data at rest; it does not change what is sent to a cloud provider you explicitly enable.

## Docker

- The database, audio, models and config all live in the named volume `locket-data`.
- Keys entered in the console are stored in `/data/.env` inside the volume (mode 600), so exporting or backing up the volume includes them. To avoid that, put keys in `locket.env` at the repository root (not in the volume, ignored by git).

## Voiceprint

- When enabled, a compatible voiceprint model such as CAM++ compares enrolled samples and numbers other speakers within a recording. Only enroll a person who has agreed to it.
- Each person can have several general and device-specific samples. The Voiceprint page can enroll a sample from a recording saved by that device.
- Voiceprint vectors stay in the local database. If you enable cloud memory organization, speaker names in transcripts are included in the text it receives.
- Delete individual samples on the Voiceprint page. Existing transcripts retain the labels assigned when they were recorded.

## Other people's privacy

The device may record people around you. Many places require consent before recording. Tell people when it's appropriate, or pause listening. The ESP32 Cube shows its listening state on screen; when the laptop mic is in use, the operating system shows its mic indicator.
