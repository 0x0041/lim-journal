# lim-journal — automatic turn log

A hook-only Hermes plugin (no tools). Every **finished turn** is appended to the day file of a
folder you choose — typically an Obsidian vault — under `## Turn log`: time, short session id,
what was asked, what was answered and which tools ran. The chronology is written by hooks, not
by the model, so the day file does not depend on the assistant remembering to log its own work.
Everything else in the day file (summary, tasks, open items) stays hand-written.

The second part of the repository is a skill, `skills/session-handoff/SKILL.md`, with the
general rules of handing work state from one session to the next. The plugin registers no skill;
see [Skill: session handoff](#skill-session-handoff).

## What is written and when

| Hook | Fires (Hermes plugin guide) | What the plugin does |
|---|---|---|
| `on_tool_start` | after `pre_tool_call`, guardrails and edit approval, before the tool handler runs | remembers the tool name for `(session_id, turn_id)` |
| `post_llm_call` | once per turn, after the tool-calling loop — **successful turns only** | writes the entry of the turn with the collected tool names |
| `on_session_end` | end of every `run_conversation` call and at CLI exit | drops the tool list of a turn that failed or was interrupted |

The entry is written when `post_llm_call` fires, so the time in the entry is the end of the turn,
in the timezone of the gateway process. Turns of delegated children (`delegate_task`) are not
written: the hook returns at once when it runs for a child.

### Day file

`<vault_path>/<folder>/YYYY-MM-DD.md`. The first turn of a day creates the file from a template;
every further turn is appended at the end of the `## Turn log` section, and anything that
follows the section (a section written later by hand) stays after it.

```markdown
---
date: 2026-12-16
tags:
  - diary
---

# 2026-12-16, Wednesday

## Day summary

_(filled in at the end of the day)_

## Tasks

## Open

## Turn log
- **14:05** `123456` — user: "Summarize the release notes and open a PR"
  assistant: The notes are summarized; PR #42 is open. · tools: read_file, terminal
- **14:11** `123456` — background task results arrived
  assistant: Build finished, 0 failures. · tools: —
- **14:12** `123456` — context compaction
```

### Entry format

- `` - **HH:MM** `x3f9a1` `` — time and the **last six characters** of the session id.
- An ordinary turn: `` — user: "<request>" `` and a second line
  `  assistant: <reply> · tools: <names>`; `—` when no tool ran. Both texts are flattened to one
  line (headings, emphasis, bullets and table rows are dropped, a link keeps its text, whitespace
  is collapsed) and cut to `MAX_USER = 220` / `MAX_REPLY = 420` characters with a trailing `…`.
- A turn without user text (an empty or missing `user_message`): `— turn without user text (<platform>)`.
- A turn that is not a conversation is written by its kind instead of its text:
  a message starting with `[ASYNC DELEGATION BATCH COMPLETE` → `subagent results arrived`,
  `[IMPORTANT` → `background task results arrived` (both keep the assistant line),
  `[CONTEXT COMPACTION` in the message or in the reply → `context compaction` (label only).
- A message that is wholly an `[OUT-OF-BAND USER MESSAGE …]` wrapper is unwrapped to its text; a
  `[STILL IN PROGRESS …]` frame in front of a request is removed.

## Secrets

Both texts are cleaned before anything is written (`_clean`): first through
`ctx.redact_text(text, force=True)` — Hermes' own redactor, which replaces credentials with a
non-usable sentinel and masks URL credentials — and, when the host has no redactor, it raises or
returns an empty string, through the plugin's own patterns, each match becoming `[secret]`:

- API keys and bot tokens: prefix `sk-`, `ghp-`, `gho-`, `xoxa-`, `xoxb-`, `xoxp-`, `hf-`,
  `glpat-`, `AKIA`, `tvly-`, then `-` or `_`, then 16 or more characters;
- `Bearer` followed by 20 or more characters;
- bot API tokens of the `<id>:<secret>` shape — 6 or more digits, a colon, 30 or more characters.

The patterns are a safety net, not a guarantee: see [Limits](#limits-honest).

## Parameters

Settings live under `plugins.entries.lim-journal.settings` of the Hermes config and are read
through `ctx.get_config` on every turn (a change applies to the next turn, no restart):

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `vault_path` | str | — (**required**) | Absolute path of the folder where the day files live. `~` is expanded. |
| `folder` | str | `journal` | Folder inside the vault; leading and trailing slashes are stripped. |

Constants in `__init__.py`: `SECTION` (`## Turn log`), `MAX_USER` (220), `MAX_REPLY` (420),
`STALE_SECONDS` (900 — how long the tool list of a turn that never finished is kept in memory).
The plugin has no environment variable of its own and reads nothing but its two settings.

## Installation

The repository is a Hermes plugin directory, so it installs from GitHub:

```bash
hermes plugins install 0x0041/lim-journal          # <owner> is the GitHub account that hosts the repository
hermes plugins enable lim-journal              # the install prompt "Enable now?" defaults to no
hermes plugins config lim-journal              # set vault_path (and folder if you like)
```

`hermes plugins install 0x0041/lim-journal --enable` requests the enable in the same step. The same
two settings are editable in the Desktop app under Settings → Plugins (the form comes from
`config_schema`). Validate a checkout before installing with `hermes plugins doctor <path> --ci`.
When the plugin is enabled, a running gateway picks up the hooks without a restart.

The plugin needs the Python standard library only. It imports `fcntl` for file locking, so it
runs on macOS and Linux; on Windows the import fails and the plugin does not load.

## Skill: session handoff

`skills/session-handoff/SKILL.md` holds the general rules of handing work state between
sessions: a task that outlives one session gets a file with a **state snapshot** (rewritten in
full, bounded in length) and an **append-only history of moves**; one owner at a time; the
receiving session retells the state in its first line and starts by running the check that
proves the recorded state. The plugin itself registers no skill; to use it as a standalone
skill, copy `skills/session-handoff/` into `~/.hermes/skills/productivity/session-handoff/`.

## Tests (`tests/test_journal.py`, stdlib `unittest`)

33 tests over the real functions of the module:

| Area | What is checked |
|---|---|
| entry formatting (`_entry`) | ordinary turn, short and empty session id, turn without user text, empty reply, the three service kinds, the 220/420 cut |
| text cleaning (`_text`, `_one_line`, `_strip_prologue`, `_WRAPPER`, `_template`) | str / multimodal parts / `None` / other objects, lone surrogates, markdown flattening, cutting, the compaction frame, the out-of-band wrapper, the day template and its weekday |
| masking (`_clean`) | the plugin's patterns with no host redactor, short and ordinary text left alone, the host redactor winning, empty and raising redactors |
| appending (`_append`) | new file from the template, growth at the end of the section, following sections kept, section added to a file without it, identical block written once, empty block changes nothing, 12 parallel appends, a writer waiting for a held lock |
| hooks (`register`) | the three hooks wired, a turn written with deduplicated tool names and masking, the `folder` setting, no `vault_path` → warning and no file, delegated child skipped, write failure and unreadable settings never raise, empty and multimodal payloads, service markers, failed / interrupted turns, unnamed tool and stale turn, unknown keyword arguments, the manifest declaring the wired hooks |

Run from the repository root: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests`.
Python 3.9+ is enough; nothing outside the standard library is imported; macOS or Linux (`fcntl`).
Fake credentials in the tests are assembled at run time from pieces, so the test file holds no
literal a secret scanner would flag.

## Failure policy

The log must never break a turn.

- Any failure inside the hook — unreadable settings, a `vault_path` that is not a folder, no
  write permission — is caught: one warning in the Python log (`lim-journal: turn not written: …`)
  and the turn goes ahead. Hermes itself also skips a callback that raises or runs past
  `plugins.hook_callback_timeout` (30 s by default); that timeout is outside the plugin's control.
- Without `vault_path` nothing is written: Hermes warns at load that the required setting is
  missing (`config_schema`), and the plugin logs `lim-journal: vault_path is not set - turn not
  written` once per turn.
- **A failed or interrupted turn is not written**: it never reaches `post_llm_call`, and
  `on_session_end` drops the tool list the turn had collected. A turn that never finishes at all
  leaves its tool list in memory only until `STALE_SECONDS` (15 minutes) after it was first seen.
- **The day summary is not filled automatically** — `## Day summary`, `## Tasks` and `## Open`
  are yours; the plugin never touches them.
- A write is atomic per file: the new content goes to a hidden temp file in the same folder and
  is renamed over the day file; the whole read-modify-write runs under an exclusive `flock` on
  `<day file>.lock`, so several gateway sessions can share one day file. The lock file stays in
  the folder.

## Limits (honest)

- **Masking is pattern-based.** A credential of a shape nobody listed, or one split across lines,
  is written as is. When the host redactor returns a non-empty text, the plugin's own patterns
  are not applied on top of it. The day file leaves Hermes' own stores — treat the folder as
  sensitive and do not point it at a synced or shared location blindly.
- **The log is an index, not a transcript.** Texts are flattened and cut to 220 / 420 characters;
  tool arguments and results are never written, only tool names (in the order of `on_tool_start`,
  duplicates removed; `?` when the name is missing).
- **An identical entry is written once.** The check is a substring test over the chronology
  section (it also guards against a plugin reload wiring the same hook twice), so two truly
  identical turns of one session in one minute — same text, same tools — leave one line.
- **Service turns are labelled, not quoted.** A notification folded into `[IMPORTANT …]` or
  `[ASYNC DELEGATION BATCH COMPLETE …]` is written by its label plus the reply; a compaction
  turn by its label alone.
- **Both markers together are not unwrapped.** The out-of-band wrapper is unwrapped only when it
  is the whole message; with a `[STILL IN PROGRESS …]` frame in front of it the wrapper text
  stays visible in the entry.
- **Lone UTF-16 surrogates** in a hook payload become `?` (the text is re-encoded with
  `errors="replace"` so that a strict UTF-8 write never fails).
- **Delegated children are not logged**: when the hook runs for a `delegate_task` child it
  returns at once, so a child's turn appears in no day file.
- **POSIX only** (`fcntl`): macOS and Linux.
- The section heading and the template are fixed (`SECTION`, `_template`); a day file that uses
  other headings gets the `## Turn log` section appended at its end.

## License

MIT, see [LICENSE](LICENSE).
