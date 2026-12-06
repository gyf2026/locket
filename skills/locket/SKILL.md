---
name: locket
description: Use the user's Locket memory hub through its MCP tools. Log what you and the user finished (what, where to resume, next steps) with log_activity at the end of a task, when switching tasks, or before the session ends. Use find_activity and get_timeline when the user asks where or when they did something, or wants to pick work up again. Fix wrong memories with update_memory after telling the user. Requires the Locket MCP server with a read and write token.
license: MIT
metadata:
  homepage: https://github.com/gyf2026/locket
---

# Locket: shared memory across AI clients

Locket is the user's personal memory hub. It already holds what the user said out loud during the day (summaries, conversations, to-dos, people, a long-term profile). This skill adds one more kind of memory, **activity**: what the user did with an AI client, where, and what comes next. Every client that has this skill writes to the same place, so the user can later ask "where was I doing X last Thursday?" from any of them.

All tools below come from the `locket` MCP server. If they are missing, tell the user to connect Locket first (console page **Agents & tokens**, "Create and connect") and stop.

## When to log an activity

Call `log_activity` once per meaningful unit of work:

- a task is finished, or reaches a natural checkpoint (tests pass, a draft is done, a decision is made);
- the user switches to a different task;
- the session is about to end with work still open.

Do not log trivial exchanges (a quick question, a one-line answer), and do not log the same thing twice in a session. Update the earlier entry with `update_memory` instead when the work continued.

## How to write it

| Field | What to put in it |
|---|---|
| `what` | One or two sentences: what was done and the result. Plain words, no code. |
| `title` | Optional, up to about 8 words. |
| `where` | Where the user can resume: absolute project path plus branch, repository URL, pull request, document link, or the name of the chat or session. The single most useful field. |
| `next_steps` | Short list of what is left, in the order it should be done. Empty if nothing is left. |
| `started`, `ended` | ISO 8601. Leave out `ended` to mean "now"; give `started` when you know when the work began. |
| `topics` | One to three short topic words. Reuse the user's existing topics (`list_topics`) when they mean the same thing. |

Write in the language the user is using with you. The source is recorded automatically from your token name; do not add your client's name to the text.

Example:

```json
{
  "what": "Added the memory edit API and a revert button in the console; 454 tests pass.",
  "title": "Memory editing",
  "where": "~/code/locket (branch main), server/src/locket_server/service.py",
  "next_steps": ["Write the activity log tools", "Ask the user before pushing"],
  "started": "2026-12-04T13:00",
  "topics": ["Locket"]
}
```

## Never log

- secrets: API keys, tokens, passwords, private URLs with credentials;
- source code, file contents, or long excerpts from documents;
- the conversation itself, or anything said by people other than the user;
- anything the user asked you not to record, or work the user marked private.

When unsure whether something is sensitive, leave it out or ask.

## Finding past work

- "Where did I work on X?", "What was I doing in Kiro yesterday?": `find_activity` with `query`, `since`/`until`, and `client` (the token name of a client, see `list_sources`).
- "What did I do on Tuesday?": `get_timeline` with the date. It lists activities, conversations, summaries and observations in time order.
- Broader questions about what the user said or decided: `search_memory` with short terms and any aliases in `alternatives`. Use `get_conversation` to verify statements and attribution against the transcript. Prefer `speaker_confirmed` labels and cite the evidence ID, time, and source. For recent context at the start of a session: `get_current_context`.

When you find the activity, open its `where` and continue from its `next_steps`.

## Fixing memories

If a memory is wrong (a misheard name, a wrong date, a to-do that changed), tell the user what you want to change, then call `update_memory` with only the fields that change and a short `reason`. For activities use `where` and `next_steps`. The old version is kept and the user can restore it in the console.
