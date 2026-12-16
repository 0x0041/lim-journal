---
name: session-handoff
description: "Hand off work state between sessions: snapshot and history."
version: 0.1.0
author: lim-journal contributors
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [handoff, state, snapshot, tasks, sessions]
    related_skills: []
---

# Session handoff

Rules for handing the **state of the work** from one session to the next. Three streams are
kept apart: knowledge (preferences, corrections, facts, procedures) goes to memory; the state of
a task (goal, decisions, what is done, what is open, exact identifiers) goes to the task file,
not to memory; a change of ownership ("another session is responsible now") is an explicit line
in the snapshot. Nothing here needs a tool beyond `read_file`, `write_file` and `patch`.

## When to Use

- A task outlives one session or one context window — start its task file at that moment, not
  at the end.
- Taking over a task that already has a file; closing a session on such a task.
- Before a long multi-step move and when the context is about to be compacted.

Not for: a request answered in one turn; a task whose state lives on a board or tracker — there
the card is the state and the file holds only the statement and the materials.

## The task file

`<notes folder>/tasks/YYYY-MM-DD-<topic>.md`, one file per task. Two parts, both needed: a
snapshot without history is blind to the reasons; history without a snapshot forces the next
session to re-read what was already read.

### State snapshot — rewritten in full, never grows (about forty lines)

Rewrite the whole snapshot down to the current state; fields from the important to the
reference:

```markdown
---
tags: [task]
date: YYYY-MM-DD
status: in progress | waiting for the user | parked | done
---
# <Title>

## State snapshot
- **Goal:**
- **Status:** where it stands; what and whom it waits for
- **Owner:** session <label>, taken <time>
- **Check:** the command that confirms the current state
- **Done:** milestones with time
- **Decisions and why:** including the rejected ones
- **Next:** one or two steps
- **If:** what to do on the expected complications
- **Exact identifiers:** paths, commands, numbers, hashes — verbatim
- **Unverified and risks:**

## History of moves
- YYYY-MM-DD HH:MM · <session label> · <what was done or decided>
```

### History of moves — append-only

- One line: date and time · session label · what was done or decided.
- Never rewrite another session's line; a correction is a new line.
- Append with the anchor on the end of the last line as a whole: an anchor in the middle of a
  long line glues two entries and swallows the text up to its end — after the edit, read the
  tail of the file.
- The session label is the first characters of the session id (`HERMES_SESSION_ID` without its
  prefix), so that a line can be traced back to the session.

## Session rules

1. **Start by verifying.** Read the snapshot, run the command from **Check**, and only then do
   new work. The recorded state is trusted after it is verified, not before. Completion
   criterion: the check has run and its result matches the snapshot — or the mismatch is written
   down before anything else.
2. **Retell as the receiver.** The first line of the reply is two or three lines of how the
   state is understood ("accepted: done …, open …, doing …"); a mismatch with the records or
   with the request is a question, not a guess. Not needed for small one-off requests.
3. **One owner.** A task with a live owner (a fresh mark in the snapshot) is not taken by a
   second session. Took it over — leave a line in the history and change the owner; a stale
   record is taken only with a line in the history.
4. **Shared files — never rewrite another's text.** In a file several sessions write to, a
   correction is a new line with time and session label; overview lines are updated only after
   re-reading the file.
5. **Save before a long move and before compaction.** Update the snapshot before multi-step
   work and when compaction approaches; after compaction re-read the snapshot and open records
   by their pointers. Exact identifiers go into the file, not only into the context — the
   identifier of every started subagent at once, as a line of the history: finished children are
   not in the list of running ones, and a second round to the same subagent is possible only by
   its identifier.
6. **During the work.** The snapshot is updated at milestones, not reconstructed at the end;
   closing a session, check that every field is filled.
7. **The successor reads the primary record** — the task file and the session history, not
   someone's retelling; in a handoff and in a subagent's task write decisions and assumptions,
   not only the result.

## Pitfalls

- One shared handoff file for all tasks: parallel sessions overwrite it (last write wins). One
  file per task.
- A snapshot that grows stops being read. Keep it to about forty lines; details go to the
  history.
- Trusting the snapshot without the check: a retelling proves attention, not the correctness of
  the records.
- Identifiers kept only in the context are gone after compaction.
- Handing over in the middle of a critical operation, or through a chain of retellings: hand
  over at a milestone, with as few links as possible.

## Verification

- A new session answers "where does it stand, what is open, what does it wait for" from the file
  alone.
- The command from **Check** passes.
- Every field of the snapshot is filled when the session closes.
