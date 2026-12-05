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
- The default setup only goes online to download the speech recognition, voiceprint, speech synthesis and search models the first time, and to call the LLM provider you configured.

## How long it is kept

- Raw audio is kept 24 hours (configurable in the console) and then deleted, unless you mark it "keep" on the Memories page.
- Transcripts and memories are kept until you delete them, one by one or by time range (the count is shown and must be confirmed). Agents can delete individual items through MCP, but never a whole time range.

## Your controls

- **Pause listening**: on the Inputs page and the overview, each input (laptop mic, every phone and device) has its own pause button, plus pause all. Pausing the laptop mic closes the audio stream, so the system mic indicator turns off. A paused phone is told to turn its mic off. A xiaozhi device can't be told, so it keeps streaming and the server drops everything it sends (voice questions don't work either while it is paused); press its button to stop listening on the device itself. While an input is paused, the server records nothing from it. Pauses are cleared when the service restarts.
- **Overlapping inputs**: when several inputs hear the same speech, Locket keeps the more complete transcript and deletes the duplicate transcript and its audio file (the kept one notes who else heard it). Turn this off on the Inputs page to keep every copy.
- **Who can access it**: opening the console from this computer needs no token. Requests from other devices, HTTPS tunnels or the Docker host always need a token. Each agent and device gets its own token with only the scopes you grant (`read`; `write` for observations, activities, edits and audio upload; `delete` to remove memories; `admin` for day-to-day management). Agents that can write can't delete unless you also grant `delete`.
- **MCP over the network**: you choose per connection whether an agent reaches Locket from this computer, the LAN, your tailnet or the public internet. Every MCP request needs a valid token. LAN addresses use plain http, so the token is visible to others on that network; prefer Tailscale. A public connection with `admin` must be confirmed separately.
- **Owner-only actions**: entering or changing keys, confirming a cloud service for the first time, OpenRouter login, creating and revoking tokens, opening network access (LAN, Tailscale, public URL). An agent asking for these only gets a pointer to the console.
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

## Docker

- The database, audio, models and config all live in the named volume `locket-data`.
- Keys entered in the console are stored in `/data/.env` inside the volume (mode 600), so exporting or backing up the volume includes them. To avoid that, put keys in `locket.env` at the repository root (not in the volume, ignored by git).

## Voiceprint

- Telling "me" from "other" requires enrolling a short sample of your own voice (`locket voice enroll`). Locket derives a voiceprint vector from it. This is biometric data.
- You can add several samples of your own voice (normal, in meetings, hoarse, in a noisy room); each is stored the same way and can be deleted on its own.
- The voiceprint is stored only in the local database. It is never sent to any service, and never included in cloud recognition or LLM requests.
- Delete it anytime on the Voiceprint page or with `locket voice forget`. New transcripts are then no longer labeled; existing labels stay.
- Locket never stores other people's voiceprints. Other speakers are labeled "other" and never identified.

## Other people's privacy

The device may record people around you. Many places require consent before recording. Tell people when it's appropriate, or pause listening. A xiaozhi device shows its listening state on screen; when the laptop mic is in use, the operating system shows its mic indicator.
