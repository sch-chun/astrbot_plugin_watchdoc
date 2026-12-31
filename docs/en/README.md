[中文](../../README.md) · [Русский](../ru/README.md) · [日本語](../ja/README.md) · English

# Watchdoc

> **Keep an eye on the external docs you depend on — and hear exactly what changed.**  
> Scheduled fetch → body extraction → diff generation → AI summary → push to sessions. Zero token spend when nothing changes.

[![AstrBot](https://img.shields.io/badge/AstrBot-%E2%89%A54.30.4-blueviolet)](https://github.com/AstrBotDevs/AstrBot)
[![License: AGPL v3](https://img.shields.io/badge/License-AGPL%20v3-blue.svg)](../../LICENSE)
[![Python](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/)
[![Version](https://img.shields.io/badge/version-v1.3.0-green)](../../CHANGELOG.md)

---

## Why you need it

One of the worst fears for a plugin author: upstream quietly changes its API docs, your plugin breaks one day, and you have no idea.

Watching it by hand is unrealistic — doc sites have no unified change feed, RSS is basically extinct, and relying on memory to check every so often is bound to miss things. Watchdoc turns this into a pipeline: just tell it to "watch this part of this page", and the scheduled job handles the rest.

**A few hard design constraints:**

- **No change, no tokens** — the scheduled callback is a plugin function, not an Agent / LLM call. The model is only invoked when a change is actually detected.
- **Body only** — CSS selectors trim away navigation, footers, "last updated" timestamps and similar noise, otherwise every rebuild would trigger a false alarm.
- **A change is evidence** — the push is not just "something changed": it is an AI summary, archived for later reference.

---

## Workflow

```text
Scheduled tick
  │
  ├─ Fetch HTML (aiohttp, browser UA)
  ├─ Trim body by CSS selector → convert to Markdown
  ├─ Normalize (collapse whitespace + drop ignored patterns)
  ├─ Hash-compare against the previous snapshot
  │     └─ Same → return immediately (zero LLM calls)
  │
  └─ Changed → generate a unified diff
        ├─ (Optional) Decision Agent judges whether the change is worth pushing (once per target, instruction + diff only, no history/memory): it can read the originals, use enabled read-only tools for verification, and submits via watchdoc_decide
        │     └─ Not pushed → archive with reason, then stop (no context read, no summary, no push)
        ├─ Group by push-session persona (same persona shares one summary), assembling each group's context (LivingMemory + session history)
        ├─ Call the LLM for a summary (single call, or an Agent loop that can read the originals; the decision reason is passed as a reference)
        ├─ Push to configured sessions once they are idle, appending to session history
        ├─ (Optional) Append a meme per meme_manager settings
        └─ Archive under the plugin data directory
```

The first check only establishes a baseline; it neither calls the model nor pushes anything.

When `history_rounds` is not 0 (a positive integer or `-1`), the summary appends the push session's recent conversation history to the end of the prompt so the model can follow the context; the cost is that each session needs its own summary (sessions sharing a persona no longer share one), and token usage may double. See "Configuration" below.

---

## Installation

Install from URL on the AstrBot dashboard's "Plugins" page:

```text
https://github.com/sch-chun/astrbot_plugin_watchdoc
```

Dependencies (`beautifulsoup4` / `lxml` / `markitdown-no-magika`) are installed automatically by AstrBot from `requirements.txt`.

> Requires **AstrBot 4.30.4 or later**; the legacy `cron.events` compatibility layer was removed in 1.0.0.

---

## Languages

Plugin text follows the AstrBot dashboard language: Simplified Chinese, English, Japanese, and Russian are supported. The plugin description, configuration descriptions, page title, and all page UI (buttons, hints, empty states, changelog timeline, etc.) are translated. In English and Russian, the left sidebar tabs rotate 90° as whole words instead of stacking letters upright.

---

## Usage

### 1. Add targets on the config page

Plugin detail page → **Watchdoc Config**:

1. Enter the document URL at the top and click "Fetch";
2. Click "Pick region" and select the body block you want to watch in the preview — the "Selector candidates" panel on the right lists candidates you can copy directly (semantically stable ones come first; build-artifact-style class names are marked "fragile"). Clicking a candidate turns the current URL + that selector into a document; click "Save document" to add it to "Added documents";
3. One document is not enough? Click "+ Add document" below the list to fetch another, and repeat step 2. Every document must have a selector, otherwise "Save document" stays disabled (except `.md` sources: they are watched in full and need no region);
4. Fill in the name, push sessions, and task instruction on the right, then click "Save target".

Saving writes to plugin storage and takes effect immediately. You can also get the candidate list from the command line with `/watchdoc probe <url>`.

When the watched URL ends with `.md`, what you get is the raw Markdown: the preview renders it in a "technical document" layout by default (headings / lists / code blocks / tables…), and you can switch to the "Raw" view from the top-right of the preview to verify the exact text that will be watched. Such documents are watched in full, need no region selection, and "Save document" is available immediately.

A target is a group of documents: all documents in the group share the same push sessions, each keeps its own baseline, and only documents that actually changed go into the summary. In "Added documents", **clicking a row** opens that document for editing (fetch preview + re-pick the region); "Remove" first asks for confirmation and plays a collapse animation. When editing a target, selecting one expands the form but does **not** fetch automatically — click the specific document row to fetch. Names cannot collide with existing targets (blocked on save). Deleting a target also asks for confirmation first, to avoid accidental loss.

When a selector matches content, a "Selector matches" bottom panel appears under the preview showing the full text that selector would actually watch; drag its header to resize. Save / fetch results appear in the top-right status bar: red for failure, amber for validation warnings, green for success, and neutral hints stay gray.

Push sessions are chosen from sessions known to AstrBot, or you can enter a UMO manually (e.g. `aiocqhttp:GroupMessage:123456`). Multiple values are allowed; if left empty, detected changes are only archived, not pushed.

Before pushing, Watchdoc checks whether the session has an Agent turn in progress: if so, the push waits in a per-session queue and is sent only after the session has been quiet for `push_idle_minutes` (5 minutes by default). This avoids interrupting a conversation and avoids the conversation-store optimistic lock. If the queue waits more than `push_defer_minutes` (30 minutes by default) and the quiet window still is not met, the message is sent as soon as no turn is running, without writing session history; after `push_force_minutes` (60 minutes by default) of continuous activity (possibly a stale `turn.started` left by a crash), it sends the message anyway so the queue cannot get stuck forever. The delayed queue is dropped when the plugin reloads; the change itself stays in the archive.

### 2. Scheduled job

After saving, `watchdoc:check` appears automatically on the dashboard's "Scheduled Tasks" page. It is plugin-managed:

- created automatically when targets exist, removed when targets are cleared;
- its interval comes from the plugin's `cron` config; changes take effect after a plugin reload or when targets are saved;
- if you paused it manually, re-sync keeps the paused state and will not start it on its own.

### 3. Commands

```text
/watchdoc                 Check all targets now
/watchdoc list            List targets with their baselines and push status
/watchdoc reset <id>      Delete that target's baseline snapshot; rebuilt on the next check
/watchdoc probe <url>     Probe the page's body container and suggest selectors
```

---

## Configuration

| Option | Default | Description |
| --- | --- | --- |
| `cron` | `0 */6 * * *` | Check interval, five-field cron expression |
| `push_idle_minutes` | `5` | Push quiet window (minutes): push only after the session has no running Agent turn and has been quiet this long; `0` sends as soon as no turn is running |
| `push_defer_minutes` | `30` | Queue relax wait (minutes): if the queue waits this long and the quiet window is still unmet, send once the turn ends, skipping history; values below the quiet window are treated as the quiet window |
| `push_force_minutes` | `60` | Force send cap (minutes): if the queue is still considered busy after this long, send the message without history; values below the relax wait are treated as the relax wait |
| `summary_provider` | empty | Model for summarization; empty uses AstrBot's default chat model |
| `enable_log_summary` | `false` | Standalone log summary: when on, an extra one-line summary is generated from the full diff and stored in the change archive; costs one more model call |
| `log_summary_provider` | empty | Log summary model, e.g. a lighter model just for this; shown only when standalone log summary is on; empty uses the default model |
| `decision_enabled` | `false` | Push decision: when on, a decision agent first judges whether each change is worth pushing before summarizing and pushing; withheld changes are still archived with the reason |
| `decision_provider` | empty | Decision model, e.g. a lighter model just for decisions; shown only when push decision is on; empty uses the default model |
| `decision_max_steps` | `8` | Decision agent max steps; shown only when push decision is on; if no decision is submitted by the limit, the change is pushed |
| `max_history` | `50` | Change records kept per target (1–500); oldest are deleted beyond the limit |
| `use_session_persona` | `true` | Generate summaries per push-session persona; sessions sharing a persona share one |
| `livingmemory_top_k` | `0` | `0` = disable long-term memory reference (default); `>0` = recall the N most recent relevant memories from LivingMemory when summarizing; requires the plugin installed and enabled |
| `agent_max_steps` | `0` | Agent max steps. `0` disables it (default); `>0` enables it, and AstrBot adds early wrap-up reminders at 80% / 90% / 95% usage |
| `history_rounds` | `0` | Conversation history rounds referenced: `0` = off (one summary per persona); `-1` = unlimited (all conversation); `>0` = latest N rounds (about one user + one assistant per round, i.e. the latest 2N messages), appended to the prompt to hit cache prefixes more often |
| `ignore_patterns` | `[]` | Global ignore rules (regular expressions; matching content is removed during normalization) |
| `proxy_url` | empty | Proxy address (http(s), e.g. `http://127.0.0.1:7890`); empty = direct connection; falls back to direct when the proxy is unavailable |
| `fetch_retries` | `1` | Extra retry attempts after a single document fetch fails (0–5); only connection errors, timeouts, and HTTP 408/429/5xx are retried; 4xx or oversized responses fail immediately; when retries are exhausted the whole monitor item fails for this round |
| `send_meme` | `false` | After summarizing, send an extra meme per meme_manager settings (requires meme_manager >= 5.6.0 installed and enabled with its picker on); whether it is actually sent also depends on its send probability and pick result; if meme_manager has "send memes only via tools" enabled, this switch has no effect |
| `page_background` | empty | Config page background image (png/jpg/jpeg/webp, single image) |
| `page_background_opacity` | `0.2` | Background image opacity (0–1), only applies with a background image |
| `page_background_blur` | `0` | Background image blur radius (pixels), only applies with a background image |

Each target can also carry its own **task instruction**, sent to the model together with the diff; if left empty it falls back to the built-in default ("summarize the changes / impact on the caller / adjustments needed").

---

## Where the data lives

| Data | Location |
| --- | --- |
| Target configuration | Plugin KV storage (isolated per plugin, managed by AstrBot) |
| Baseline snapshots | `data/plugin_data/astrbot_plugin_watchdoc/snapshots/<id>/` (grouped per document for multi-document targets) |
| Change archive | `data/plugin_data/astrbot_plugin_watchdoc/history/<id>/` |

Each target keeps at most 50 archive entries, oldest deleted beyond that — a selector that breaks may report a change every time, and this is the guard against unbounded growth.

---

## Known limitations

- **Pure HTTP fetching, no JavaScript execution.** SPA pages or pages that require login to reveal the body cannot be fetched; the log notes "the page may need JS rendering" — prefer a static source (e.g. the doc's Markdown source file) in that case.
- **Pages with a response body over 20 MB are skipped.** Unattended scheduled checks run serially; one runaway page should not drag down the other targets. Oversized entries log a line and are skipped for that round.
- **A broken selector causes continuous false alarms.** Picking build-artifact class names (with hashes) is a landmine; the config page marks them "fragile" — prefer semantic containers.
- **Normalization deliberately does not replace dates.** A date can be a meaningful version marker; replacing it would hide real changes. When dynamic noise does exist, remove it precisely with `ignore_patterns`.
- **HTML→Markdown conversion can introduce structural jitter.** Some doc sites (e.g. Mintlify / Next.js based) toggle their code-block component between `<pre><code>` and `<div class="whitespace-pre">`; after Markdown conversion this produces semantically identical but structurally different text, showing up as repeated false "changed" reports. **If the doc site offers a Markdown source (e.g. MiniMax docs support appending `.md` to the page URL), prefer using that `.md` link as the watched address** — it bypasses HTML conversion entirely and avoids this class of false alarms.

---

## Development

```bash
pytest -q            # 259 tests, all offline, no network required
ruff format . && ruff check .
```

Tests live in `tests/`; fetching and preview are stubbed with local HTML, focusing on error and boundary paths.

Implementation notes: `main.py` holds only the plugin class and handlers (AstrBot indexes plugins by entry-module path); business logic lives under `src/`, split by fetch / persona / summary / storage / push pacing / text.
