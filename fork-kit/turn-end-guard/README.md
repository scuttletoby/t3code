# turn-end-guard: no orchestrator ends a turn with nothing to wake it

A Claude Code Stop hook. When a registered orchestrator thread tries to end its turn, the hook blocks the stop while
something open has no way to wake that thread again, and tells the agent to do it now or add the wake that will
bring it back. Written for the case where an agent ended a turn with small open items it could do itself and
nothing woke it for hours: a written rule did not stop that; a hook does. A [watchdog](#the-watchdog-a-wait-that-ends-after-the-turn)
on a user timer covers what a hook cannot see: a wait the hook accepted as a wake that ends later without waking
the thread.

Linux, Python 3 standard library, `gh` for the pull request check. Every other session (no `T3CODE_THREAD_ID`, or a
thread the config does not name) stops as usual, without starting Python.

Only the thread's own top-level session is judged. T3 puts `T3CODE_THREAD_ID` into every shell of the thread, so a
Claude Code session started from one (a script's `claude -p`) inherits it. T3 starts the top-level `claude` with the
thread id and without `CLAUDECODE`, and Claude Code sets `CLAUDECODE=1` for everything it starts. So the hook walks
up its own process chain through the processes carrying this thread id: a second `claude` there, or `CLAUDECODE=1`
in the session's own `claude` (also when its parent shell has gone since), means a nested session. A nested session's
stop goes through untouched: no checks, no loop count, no ledger. One exception: when the process that started that
`claude` carries no (or another) thread id and has `CLAUDECODE=1` itself, it is the T3 server, started from a Claude
Code shell, handing the variable on (T3 builds that clear it before starting Claude do not). That session is the top
level: it is judged, and a systemMessage names the cause.

## What blocks a stop

1. **A ledger line with no wake.** The thread's ledger is `~/.local/state/turn-end-guard/<thread>.md` (the thread
   id with every character other than letters, digits, `.`, `_`, `-` and `:` made `_`). Each open item is a line
   `- [ ] <item> | wake: <kind>:<ref>`. Done items are `- [x] ...`; any other line is a note.

   | Wake           | Fires when                        | Checked                                                                                                                                                                                                                                                                                                                                                                                                                            |
   | -------------- | --------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
   | `owner`        | the owner answers                 | no                                                                                                                                                                                                                                                                                                                                                                                                                                 |
   | `agent:<name>` | a delegated agent reports back    | no                                                                                                                                                                                                                                                                                                                                                                                                                                 |
   | `thread:<id>`  | another thread messages this one  | no                                                                                                                                                                                                                                                                                                                                                                                                                                 |
   | `watch:#<pr>`  | T3's watch of that pull request   | only that the pull request is still open: T3 has no route that lists a thread's watched pull requests, so the agent names its `watch_pull_request` here; it covers `#<pr>` (rule 2)                                                                                                                                                                                                                                                |
   | `wait:<id>`    | a T3 wait sends its message       | the wait list must show it `waiting` (or `delivering`, `firing`)                                                                                                                                                                                                                                                                                                                                                                   |
   | `bg:<task>`    | a background command or task ends | a PID that runs, or a process holding `…/<task>.output` open, or a process whose command line has `<task>` as a word (a unit or session name), or an in-process agent of this session (`<task>` = its agent id) whose meta file says neither finished nor stopped, whose end is not in the transcript and that wrote since this Claude Code process started; any sign of its end wins, and what cannot be read never makes it live |

   A line whose every wake can no longer fire blocks too: a `wait:` that was delivered, dropped or is not in the
   list, a `bg:` that is gone (the reason says whether its `<task-notification>` is in the transcript or no result
   reached the agent at all). A line may name several wakes; one live wake is enough.

2. **An open pull request nobody watches.** Every open pull request by the project's author in its repo must be
   covered by a live wait of this thread naming it (a `pr` wait for that number, or `#<n>` in the wait's note), a
   running process matching the project's `armPattern` for that number, or an open ledger line with `#<n>` and a
   live wake (`- [ ] merge #42 | wake: thread:<other orchestrator>` hands it to another thread). A child's pull
   request is covered while the child's own line is open: its body says `Fixes #<issue>` or `Part of #<issue>`, and
   an open line naming that issue has an `agent:` wake (`- [ ] fix #17 | wake: agent:writer-1`); closing the line
   once the child reported back makes the pull request ask again. T3's own thread links cannot stand in: the CLI's
   thread list leaves child threads out, and a child may run on another machine. A pull request T3
   watches for the thread (`watch_pull_request`) is covered by a line naming that watch:
   `- [ ] land #42 once green | wake: watch:#42`. When the open list (rule 2) was read after the ledger last
   changed and `#<pr>` is not in it, the pull request was merged or closed and the watch is dead (T3 wakes once on
   merge or close, but not for a merge the thread did itself through the CLI): close the line in the same turn as
   such a merge. A list read before the ledger changed is read again once, so a pull request opened just now is not
   taken as closed. A watched pull request outside that list (another repo, or another author) is named
   `watch:<owner>/<repo>#<pr>` and taken on trust.

3. **A wait of this thread that ended without its message** (any state other than `waiting`, `delivering`,
   `firing`, `delivered` and `cancelled`: `thread_stopped`, `thread_gone`, `dropped`, or an adapter's own such as
   `stalled`; `done` only with an `endedAt`), in the last `silentEndHours`. It blocks until a ledger line names the wait id, for example
   `- [x] re-armed after w_abcdefghij stopped`.

4. **Work the final reply says is still owed, with nothing live at all.** A turn once ended with "I still need to
   send this to ..." and a list of open items, with no ledger line, no open pull request and no wait, and the
   thread sat idle for hours. The hook reads the turn's final reply (the Stop event's `last_assistant_message`,
   else the assistant text after the transcript's last user entry) for a small phrase list: "I/we still need to",
   "still need to <send, merge, ...>", "still to do", "next I'll", "I'll ... next" (`next` ending its clause, so
   "next week" is not one), "still owed" / "is owed" / a line led by "Owed: <something>", and `TODO` in capitals
   leading a line or list item ("Removed the TODO" is a report). Not read: fenced and indented code, `inline
   code`, quoted lines (`>`), an owner block, a question, a phrase inside double quotes, reported with its sayer
   ("Yesterday I said I'll merge it next"; "As planned I'll merge it next" counts) or under "if"/"whether", and a
   phrase a negation governs (one of the five words before it in its clause, with only small words such as "is",
   "think", "sure", "I" between: "nothing still to do", "I don't think I still need to"; "No CI yet, so I still need
   to push" and "Once CI is no longer red I still need to merge" still count). "Next:" leads a promise as "Next,"
   does. An owner
   block starts at a heading "Still waiting on you", "Waiting on you" or "Open questions for you" (any case, bold,
   a `#` heading, a list item or plain, at the start of a line, then a colon or the line's end; the project's
   `ownerHeadings` replaces the list) and covers its list: list items, their indented continuations and blank
   lines. The first plain paragraph or the next heading (a `#` heading, a line in bold only, or a short plain line
   ending in a colon) ends it, so owed work written after the list is still read: the owner is the list's wake. A
   heading with text after its colon ("Waiting on you: nothing.") is only that line, and one in the middle of a
   line ("Merged #12. Waiting on you: nothing.") is no heading. A question is a sentence ending in "?" that opens
   with a question word: "Do I still need to rebase #14?" is never a promise, but the agent's own "Next: I'll
   merge #12?" or "I still need to merge #12 after CI - ok?" is. It blocks only when
   nothing is live that could bring the thread back: no open ledger line with a live wake (a running child is an
   `agent:<name>` line), no live wait of this thread (a watched pull request is a `pr` wait), no process matching
   `armPattern`. Waits that cannot be read, or a process scan out of time, turn it off with a warning. **Asked
   once:** after it blocked, it is not checked again until the block streak ends (a stop let through, or a new
   turn), so a reply that keeps naming owed work never blocks twice in a row.

The block reason lists every item, numbered, and ends with how to fix each one. Text taken from outside (a ledger
item, a wait's spec or state) is quoted as one line of at most 160 characters.

## Never trapped

- **Loop guard.** Every blocked stop of a session counts, with or without `stop_hook_active`. When the same open
  items have blocked three stops in a row, or any items five stops in a row, the next stop goes through with a
  systemMessage starting `turn-end-guard: ESCALATED` and a line in `~/.local/state/turn-end-guard/escalations.log`.
  "The same open items" is the set of item keys (a ledger item's text and wakes, a pull request number, a wait id),
  never line numbers or wording, so editing the ledger around an item does not restart the count. A stop that goes
  through, an hour without a block, or a new turn starts the count again. A new turn is a stop whose event says
  `stop_hook_active: false`: Claude Code (checked in 2.1.325) starts every turn with it false and keeps it true for
  the rest of the turn once a Stop hook blocked, so a turn ended by Esc, a usage limit or an API error does not
  carry its count into the next turn. An event without the key keeps counting.
- **Fails open, loudly.** An error of the hook itself lets the stop through with a systemMessage
  (`internal error ... WITHOUT the check. Tell the owner.`) and an escalation line. A source it cannot read (gh down
  or rate-limited, the wait list command missing or failing, a broken config naming this thread) turns off only the
  check that needs it and says so in a systemMessage; the other checks still run. A missing hook file, or Python
  failing in any way, is a hook error (exit 1), never exit 2 (a block).
- **Bounded time.** All waits of one stop together get 50 s; the settings entry's timeout is 60 s. Inside that, the
  wait list gets at most 15 s, gh 15 s, a state lock 15 s of waiting (then the last pull request answer if it is
  under 10 minutes old, with a warning; otherwise the pull requests are not checked), the `/proc` scan for `bg:`
  refs and arm processes 10 s (then the refs it did not reach count as live, with a warning), each cut to what is
  left of the 50 s; a check that gets no time is skipped with a warning. A stop normally takes well under a second: the
  room is for a loaded machine. A session that still has the entry from before (5 s) keeps the old limits (4 s in all). A `bg:` verdict is reused for 10 s.

## Config

`$XDG_CONFIG_HOME/turn-end-guard/config.json` (`~/.config/turn-end-guard/config.json`), the user's own file, which
the orchestrator writes when it registers a thread. [config.example.json](config.example.json):

```json
{
  "version": 1,
  "threads": { "THREAD_ID_OF_THE_ORCHESTRATOR": "PROJECT_NAME" },
  "projects": {
    "PROJECT_NAME": {
      "repo": "OWNER/REPO",
      "author": "GITHUB_LOGIN",
      "waitListCommand": ["/usr/bin/cat", "~/.t3/userdata/waits.json"],
      "armPattern": "ARM_COMMAND .*--pr {pr}( |$)",
      "prCacheSeconds": 60,
      "silentEndHours": 24
    }
  }
}
```

| Key               | Default | What                                                                                                                                                                                                                                                                                                                                                                |
| ----------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `repo`, `author`  | none    | both or neither: the open pull requests to cover (`gh pr list --author`); without them no pull request is checked                                                                                                                                                                                                                                                   |
| `waitListCommand` | none    | prints the waits as JSON: T3's wait store (`{"waits": [...]}`, in `<T3 home>/userdata/waits.json`) or a list of wait records; a leading `~/` is the home. Several sources: a list of such commands, their waits merged (one that fails makes the waits unknown to the hook; the watchdog still reads the others, and fails the run when one failed 3 runs in a row) |
| `armPattern`      | none    | a regular expression a running process's command line matches for one pull request; `{pr}` is its number (without `{pr}` the number must appear too)                                                                                                                                                                                                                |
| `prCacheSeconds`  | 60      | one `gh pr list` per repo and author this often (30 to 3600), for every thread of the user (a failure is cached as long)                                                                                                                                                                                                                                            |
| `silentEndHours`  | 24      | how far back a silently ended wait still blocks                                                                                                                                                                                                                                                                                                                     |
| `ownerHeadings`   | 3 texts | the headings of a list that is the owner's to answer, not read by the owed-work check (default: Still waiting on you, Waiting on you, Open questions for you)                                                                                                                                                                                                       |

An unknown key or a bad value turns that one setting off with a warning; the rest still guard.

A wait record is read in T3's names (`id`, `state`, `threadId`, `endedAt`, `result`); an adapter's list may use
`status` for `state` and `thread` for `threadId` instead (`skyrpg wait list --json` does). `firing` is live, like
`delivering`. A `done` record (an adapter's ended wait whose result it reports itself) counts as a silent end only
when it has an `endedAt`: without one it never blocks as "ended without waking you" and the watchdog skips it.
With one, the guard cannot tell whether the adapter woke the thread itself: if its `done` means delivered, each
such end costs at most one extra watchdog wake (and one hook block until a ledger line names it), a repeat but
never a silence. An adapter that delivers should say so with `delivered` (a quiet state) or leave `endedAt` out.

The watchdog also reads an optional top-level `"watchdog"` object (a hook ignores it):

| Key              | Default                       | What                                                                                          |
| ---------------- | ----------------------------- | --------------------------------------------------------------------------------------------- |
| `serverUrl`      | `http://127.0.0.1:3773`       | T3's loopback origin                                                                          |
| `tokenFile`      | `~/.config/slot-filler/token` | a session token with `orchestration:read,orchestration:operate`, mode 600 (the slot filler's) |
| `timeoutSeconds` | 30                            | one call to T3 (5 to 120)                                                                     |
| `busyMinutes`    | 15                            | a transcript written this recently is a running turn (1 to 240)                               |

`turn-end-guard status` prints what a stop of this thread would get now, without counting it for the loop guard,
plus the registered threads and the last changes to that set, and `watchdog`: when it last ran and a warning when
its timer is not enabled for this user (no `timers.target.wants` link in `~/.config/systemd/user` or
`/etc/systemd/user`), lingering is off (`/var/lib/systemd/linger/<user>`), or it has not run for 10 minutes. The
orchestrator runs it after registering.

**Removing a thread leaves a trace.** The config is the user's own file, so an agent can take its thread out. The
next stop of a registered thread, or of the removed thread itself, compares the registered threads with the set
seen last (`registrations.json` in the state folder), logs a change in `escalations.log`, and the removed thread's own
stop says so in a systemMessage; `status` shows the last changes. A config missing for a moment (an editor's save)
is read again for up to 0.2 s first, so it logs nothing. Any other session only reads: no file is written for a
thread the config never named, and a state folder that cannot be written costs it nothing.

## The watchdog: a wait that ends after the turn

A stop the hook lets through on a live `wait:` is right at that moment. If the wait then ends without sending its
message (T3 gave up on it: `thread_stopped`, `thread_gone`, `dropped`, or an adapter's own such state), nothing
brings the thread back, and the hook cannot see it: the thread is not stopping. `turn-end-guard watchdog`, run by
the user timer `turn-end-guard-watchdog.timer` every 2 minutes, closes that gap with no model:

- **Which threads:** the ones the config registers (the hook's list), each with its project's `waitListCommand`.
  One wait list read per project per run; a project without one is not watched.
- **Which waits:** a wait named in an open ledger line (`| wake: wait:<id>`), and a wait of the thread itself
  (`threadId`) that no ledger line names yet, when it ended silently in the last `silentEndHours`. A `delivered`
  wait woke the thread, a `cancelled` one was the thread's own doing, and a line closed or a note naming the id
  says the thread has seen to it: none of those wakes it.
- **Only an idle thread:** every stop the hook lets through writes `<thread>.stop.json` (when, and the session's
  transcript). A transcript written since, and in the last `busyMinutes` (15), says a turn is running; that turn's
  own stop is judged by the hook (rule 3 or a dead `wait:` line), so the watchdog waits for it. A transcript
  written since but quiet for longer is a turn that ended without a stop the hook let through (Esc, a usage limit
  or an API error, which run no Stop hook; a killed session; a guard crash): the thread is idle and is woken. With
  no record (a hook older than this one) the thread counts as idle; T3 queues the message behind a running turn
  anyway.
- **One short message per thread per run**, through T3's notify route ([common/t3_api.py](../common/t3_api.py),
  the one the slot filler and unit-watch use): each wait with its kind, end state, outcome, time and ledger line,
  and what to do. At most 1500 characters (8 waits named, the rest counted).
- **Never twice for the same wait end:** each end, keyed by thread, wait id and end time, is kept in
  `watchdog.json`: as `sending` (with the message and its request id) before the message goes out, then as T3's
  answer. The request id is built from those keys, so a retry is the same message to T3 (one message per request
  id within T3's fixed 30-minute wake window: a retry that crosses the window's edge can arrive twice). A message kept as `sending` is sent again as it was; an end that came due
  since goes in a message of its own. A `watchdog.json` that cannot be written sends nothing. A wait that ends
  again later (a new end time) is a new wake.

A valid JSON wait list counts as a read even when the adapter exits nonzero. For a registered thread, a
`firing` wait with `last_error` logs the thread, age since `fired_at` (Unix seconds) and error. At ten minutes
the watchdog exits 1 while the error persists. The adapter keeps retrying the delivery.

Exit codes (the journal holds every line: `journalctl --user -t turn-end-guard-watchdog`; on a loaded machine
journald can file a short run's last lines without their unit, so `-u turn-end-guard-watchdog.service` may show a
failed run with no line of its own): 0 nothing due, everything due sent, or only "no agent slot free" (for less
than 45 minutes), T3 not reached (down, a timeout, a 5xx: one line says which) or "no wait store yet" (a wait list
command that fails while a file it names does not exist, as `cat` on a fresh T3 without `waits.json`: no waits),
logged and tried again next run; 1 a wake not sent for a reason a retry does not mend (its token unusable or
refused), a thread's ledger that cannot be read (the other threads are still served), an error of the watchdog
itself (one line, with its place), a wait list that failed on 3 runs, or that no run read for 45 minutes, with no
good read between (a slow one, no answer in 30 s, is a log line until then, as a command that hangs looks the same,
and so are the first two failures. Both are kept per project in `watchdog-lists.json`, and only a run that reads
the list clears them; a missing or broken file is none. Until then a wait of that source that comes due is not
woken for and nothing but the log line says so: it is woken by the first run that reads the list again), or a wake
with no slot free for over 45 minutes (T3 also answers that for any dispatch error): tried again next run; 2 the
config or the state cannot be used, nothing sent. A wake not delivered for over 45 minutes, whatever the reason, is
written once to `escalations.log`, and `turn-end-guard status` warns while it lasts: with T3 down that is the only
sign, as the run exits 0. No run fails without a line that says why. A failed run leaves the unit failed, so
[unit-watch](../unit-watch/README.md) tells the orchestrator. `turn-end-guard watchdog --dry-run` prints what it
would send and changes nothing.

## Known limits

- `owner`, `agent:<name>`, `thread:<id>` and `watch:` wakes are taken on trust: nothing checks that the owner
  was asked, the agent runs, the other thread will write or T3 still watches the pull request (T3 has no read route
  for its pull request watches; a `watch:` line stands in for one). Only a `watch:#<pr>` whose pull request is no
  longer open is caught; a watch dropped (`unwatch_pull_request`) on a pull request still open is not. A dead one
  clears its item, also a pull request named as `#<n>`.
- The owed-work check is a phrase list, not a reader: a promise in other words ("will send later") is missed (the
  other checks still run), and a running child counts only as an `agent:` or `bg:<agent id>` ledger line or a wait.
- A child's pull request is known only by the issue its body names: one that names none, or an issue no open
  `agent:` line names, blocks until a line names its own number.
- The watchdog sees only waits in a project's wait list: a wait T3 pruned (past its kept hours) or a wait record
  without an end time (an older T3) is left to the hook's next stop.

## General vs project

Everything in the kit is general: the ledger, the wake kinds, the checks, the loop guard, the owed-work phrase list
and the watchdog. A project brings only its adapter, values in the config: its repo and author, the command that
lists its waits, the pattern of its arm processes and the two times. The watchdog's T3 address and token file are
the machine's, not a project's. The thread ids and project names live only in the user's config, never in the kit.

## Install

As root, from a commit on the fork's protected `ci-release` branch, with the shared bootstrap
([fork-kit/common/bootstrap.sh](../common/bootstrap.sh)):

```sh
sh fork-kit-bootstrap.sh --kit turn-end-guard --repo OWNER/FORK --sha RELEASE_SHA --settings
```

This copies the kit to `/usr/local/libexec/turn-end-guard/versions/<sha>/`, links `/usr/local/bin/turn-end-guard`,
and with `--settings` writes the watchdog's user units (`/etc/systemd/user/turn-end-guard-watchdog.service` and
`.timer`), then `/etc/claude-code/managed-settings.d/turn-end-guard.json` (last, so a stop half-way never wires the
hook without its watchdog). Claude Code reads managed
settings for every session of every account on the machine, whatever its `CLAUDE_CONFIG_DIR`, so one install covers
both Claude accounts and an orchestrator moved from one to the other stays guarded (the ledger and config are in the
home folder both use). Sessions started before the install keep the hooks they started with.

Then, as the user the orchestrator runs as: write the config (above), register the thread, run
`turn-end-guard status`, and enable the watchdog:
`systemctl --user daemon-reload && systemctl --user enable --now turn-end-guard-watchdog.timer` (lingering on, as
T3's own user service needs), then `turn-end-guard watchdog --dry-run`. `turn-end-guard-install self-check` reports drift; `install --no-settings` unwires the hook;
`uninstall` removes everything.

## State: run again, stopped half-way, old or empty

- **No config, no ledger yet:** the thread is not registered, or has nothing open; nothing blocks, and an
  unregistered thread writes nothing (a read-only or full state folder never shows it an error).
- **A growing ledger.** At 192 KiB a Stop moves the text of each completed `- [x]` item to
  `<thread>.md.archive/YYYY-MM-DD-<digest>.md` (UTC), numbered by its original line. A bare `- [x]` stays in
  its place. Open lines and notes keep their bytes and line numbers. Archived lines still acknowledge silent
  waits. Status and the watchdog never compact the ledger.
- **An oversized ledger.** If the ledger still exceeds 256 KiB, the Stop blocks with the limit in its reason.
  Only whole lines within that limit are checked. Move old notes out and try again. Automatic compaction reads
  at most 4 MiB plus one byte, so a much larger file needs manual trimming. The loop guard still applies.
- **An interrupted archive.** A Linux write lease defers compaction if another writer already has the file open.
  A new appender waits for the same file to close. On filesystems without leases the ledger stays untouched.
  The guard saves the archive and both versions of the ledger in a temporary recovery file (`pending`) before
  rewriting in place. The next Stop finishes a partial write and keeps later appends. If an unrelated edit
  prevents recovery, compare the ledger with `pending` before removing that file. A completed run removes
  `pending` and skips the bare stubs on later runs.
- **A malformed ledger.** Bytes that are not UTF-8 are read as replacement characters. Lines that are neither
  open nor completed checklist items are notes.
- **A malformed config:** a warning, only in the threads whose id appears in the file as a JSON string.
- **State files** (`<thread>.loop.json`, `pr-cache-*.json`, `bg-cache.json`, `registrations.json`,
  `escalations.log`) are written whole through a temporary file and a rename; a missing or broken one is read as
  empty (the loop count starts again at one), and a pull request cache of the wrong shape is fetched again. The loop
  file keeps one count per session and is changed under a lock, so two sessions of a thread never mix counts; the
  pull request cache is refreshed under its own lock, so several hooks at once make one gh call. A lock is never
  left behind (flock ends with the process), and no lock is waited for longer than 1.3 s. A loop entry whose numbers
  cannot be read (a hand-edited `1e309`) is dropped and counted again from one.
- **An in-process agent (`bg:<agent id>`)** is judged afresh at every stop, never from `bg-cache.json`. After `/clear`
  its files are in the old session's folder, and after a restart it last wrote before the new process started (or
  within its first second, which counts as before): not live. The whole transcript is searched for its end notice, for
  0.8 s at most; a missing, unreadable or not fully read transcript, or a meta file that cannot be read, never makes it
  live. An agent resumed after its end notice was posted is not live either: give it an `agent:<name>` wake.
- **Run again:** the hook keeps no state but the loop counts (with the owed-work "asked" mark), the caches, the
  registered set and the stop record; every stop judges afresh. The watchdog sends nothing for an end it already
  sent, and a run that finds another running ends at once (`watchdog.lock`).
- **The watchdog stopped half-way:** it writes the `sending` mark, sends, then writes T3's answer (each write
  whole, through a rename). Stopped after the send, the next run sends the kept message again with the same request
  id, which T3 takes as the same message within its fixed 30-minute window (a retry across the window's edge can arrive
  twice): at least once, never lost, and a newer end is never
  folded into it. Not sent (T3 down, no slot): the mark stays and the next run sends the same message. An older
  kit reads a `sending` mark as sent (a downgrade mid-send can lose that one wake).
- **Old or empty watchdog state:** no `watchdog.json` is empty; a broken one, or one not of this kit's shape, is
  kept as `watchdog.json.broken` and the run starts again (an end may be woken for twice: a repeat, never a
  silence); one of a newer version is refused and left as it is (exit 2). No config: nothing is registered, exit 0,
  nothing written. A broken config: exit 2, nothing sent.
- **A thread deleted:** T3 answers `parent_missing`; that end is kept as gone (never tried again) and logged in
  `escalations.log`. **T3 down:** exit 1, tried again every run with the same request id.
- **A wait record from an older T3:** a record that does not date its end is not woken for (it could be from
  anywhere in the past); an unknown end state counts as a silent end, as in the hook. Records that are not objects
  with an `id` are skipped.
- **Two versions during an install:** each run loads one release whole (the `current` link switches in one
  rename). A hook older than this one writes no stop record (the watchdog then takes the thread as idle) and drops
  the owed-work mark from the loop file (at worst one more owed-work block). The new config key `"watchdog"` is
  ignored by an older hook, and `version` stays 1. An older hook reads a `watch:` wake as no wake and a
  `waitListCommand` that is a list of lists as invalid: install the kit on every machine before writing `watch:`
  lines or listing several wait sources.
- **The installer** is the shared one (fork-kit/common/kit_install.py): safe to run again and to stop at any step.

## Tests

```sh
python3 -I -B fork-kit/turn-end-guard/tests/guard.test.py
python3 -I -B fork-kit/turn-end-guard/tests/watchdog.test.py
python3 -I -B fork-kit/turn-end-guard/tests/install.test.py
python3 -I -B fork-kit/common/tests/kit_install.test.py     # the install contract, TurnEndGuard and Bootstrap
```
