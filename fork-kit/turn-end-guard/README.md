# turn-end-guard: no orchestrator ends a turn with nothing to wake it

A Claude Code Stop hook. When a registered orchestrator thread tries to end its turn, the hook blocks the stop while
something open has no way to wake that thread again, and tells the agent to do it now or add the wake that will
bring it back. Written for the case where an agent ended a turn with small open items it could do itself and
nothing woke it for hours: a written rule did not stop that; a hook does.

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

   | Wake           | Fires when                        | Checked                                                                                                                                       |
   | -------------- | --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
   | `owner`        | the owner answers                 | no                                                                                                                                            |
   | `agent:<name>` | a delegated agent reports back    | no                                                                                                                                            |
   | `thread:<id>`  | another thread messages this one  | no                                                                                                                                            |
   | `wait:<id>`    | a T3 wait sends its message       | the wait list must show it `waiting` (or `delivering`)                                                                                        |
   | `bg:<task>`    | a background command or task ends | a PID that runs, or a process holding `…/<task>.output` open, or a process whose command line has `<task>` as a word (a unit or session name) |

   A line whose every wake can no longer fire blocks too: a `wait:` that was delivered, dropped or is not in the
   list, a `bg:` that is gone (the reason says whether its `<task-notification>` is in the transcript or no result
   reached the agent at all). A line may name several wakes; one live wake is enough.

2. **An open pull request nobody watches.** Every open pull request by the project's author in its repo must be
   covered by a live wait of this thread naming it (a `pr` wait for that number, or `#<n>` in the wait's note), a
   running process matching the project's `armPattern` for that number, or an open ledger line with `#<n>` and a
   live wake (`- [ ] merge #42 | wake: thread:<other orchestrator>` hands it to another thread).

3. **A wait of this thread that ended without its message** (any state other than `waiting`, `delivering`,
   `delivered` and `cancelled`: `thread_stopped`, `thread_gone`, `dropped`, or an adapter's own such as `stalled`),
   in the last `silentEndHours`. It blocks until a ledger line names the wait id, for example
   `- [x] re-armed after w_abcdefghij stopped`.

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
- **Bounded time.** All waits of one stop together get 4 s; the settings entry's timeout is 5 s. Inside that, the
  wait list gets at most 1 s, gh 1.2 s, a state lock 1.3 s of waiting (then the last pull request answer if it is
  under 10 minutes old, with a warning; otherwise the pull requests are not checked), the `/proc` scan for `bg:`
  refs and arm processes 0.8 s (then the refs it did not reach count as live, with a warning), each cut to what is
  left of the 4 s; a check that gets no time is skipped with a warning. A `bg:` verdict is reused for 10 s.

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

| Key               | Default | What                                                                                                                                                     |
| ----------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `repo`, `author`  | none    | both or neither: the open pull requests to cover (`gh pr list --author`); without them no pull request is checked                                        |
| `waitListCommand` | none    | prints the waits as JSON: T3's wait store (`{"waits": [...]}`, in `<T3 home>/userdata/waits.json`) or a list of wait records; a leading `~/` is the home |
| `armPattern`      | none    | a regular expression a running process's command line matches for one pull request; `{pr}` is its number (without `{pr}` the number must appear too)     |
| `prCacheSeconds`  | 60      | one `gh pr list` per repo and author this often (30 to 3600), for every thread of the user (a failure is cached as long)                                 |
| `silentEndHours`  | 24      | how far back a silently ended wait still blocks                                                                                                          |

An unknown key or a bad value turns that one setting off with a warning; the rest still guard.

`turn-end-guard status` prints what a stop of this thread would get now, without counting it for the loop guard,
plus the registered threads and the last changes to that set: the orchestrator runs it after registering.

**Removing a thread leaves a trace.** The config is the user's own file, so an agent can take its thread out. The
next stop of a registered thread, or of the removed thread itself, compares the registered threads with the set
seen last (`registrations.json` in the state folder), logs a change in `escalations.log`, and the removed thread's own
stop says so in a systemMessage; `status` shows the last changes. A config missing for a moment (an editor's save)
is read again for up to 0.2 s first, so it logs nothing. Any other session only reads: no file is written for a
thread the config never named, and a state folder that cannot be written costs it nothing.

## Known limits

- `owner`, `agent:<name>` and `thread:<id>` wakes are taken on trust: nothing checks that the owner was asked, the
  agent runs or the other thread will write. A dead one clears its item, also a pull request named as `#<n>`. The
  no-model watchdog follow-up is where these get checked.
- A guard at stop time cannot see a `wait:` that dies after the stop; the watchdog follow-up covers that too.

## General vs project

Everything in the kit is general: the ledger, the wake kinds, the checks, the loop guard. A project brings only its
adapter, five values in the config: its repo and author, the command that lists its waits and the pattern of its
arm processes. The thread ids and project names live only in the user's config, never in the kit.

## Install

As root, from a commit on the fork's protected `ci-release` branch, with the shared bootstrap
([fork-kit/common/bootstrap.sh](../common/bootstrap.sh)):

```sh
sh fork-kit-bootstrap.sh --kit turn-end-guard --repo OWNER/FORK --sha RELEASE_SHA --settings
```

This copies the kit to `/usr/local/libexec/turn-end-guard/versions/<sha>/`, links `/usr/local/bin/turn-end-guard`,
and with `--settings` writes `/etc/claude-code/managed-settings.d/turn-end-guard.json`. Claude Code reads managed
settings for every session of every account on the machine, whatever its `CLAUDE_CONFIG_DIR`, so one install covers
both Claude accounts and an orchestrator moved from one to the other stays guarded (the ledger and config are in the
home folder both use). Sessions started before the install keep the hooks they started with.

Then, as the user the orchestrator runs as: write the config (above), register the thread, run
`turn-end-guard status`. `turn-end-guard-install self-check` reports drift; `install --no-settings` unwires the hook;
`uninstall` removes everything.

## State: run again, stopped half-way, old or empty

- **No config, no ledger yet:** the thread is not registered, or has nothing open; nothing blocks, and an
  unregistered thread writes nothing (a read-only or full state folder never shows it an error).
- **A malformed ledger:** bytes that are not UTF-8 are read as replacement characters; lines that are not
  `- [ ] ...` or `- [x] ...` are notes. Only the first 256 KiB is read, up to its last whole line, and a larger
  ledger gets a visible warning that the rest is not checked.
- **A malformed config:** a warning, only in the threads whose id appears in the file as a JSON string.
- **State files** (`<thread>.loop.json`, `pr-cache-*.json`, `bg-cache.json`, `registrations.json`,
  `escalations.log`) are written whole through a temporary file and a rename; a missing or broken one is read as
  empty (the loop count starts again at one), and a pull request cache of the wrong shape is fetched again. The loop
  file keeps one count per session and is changed under a lock, so two sessions of a thread never mix counts; the
  pull request cache is refreshed under its own lock, so several hooks at once make one gh call. A lock is never
  left behind (flock ends with the process), and no lock is waited for longer than 1.3 s. A loop entry whose numbers
  cannot be read (a hand-edited `1e309`) is dropped and counted again from one.
- **Run again:** the hook keeps no state but the loop counts, the caches and the registered set; every stop judges
  afresh.
- **The installer** is the shared one (fork-kit/common/kit_install.py): safe to run again and to stop at any step.

## Tests

```sh
python3 -I -B fork-kit/turn-end-guard/tests/guard.test.py
python3 -I -B fork-kit/turn-end-guard/tests/install.test.py
python3 -I -B fork-kit/common/tests/kit_install.test.py     # the install contract, TurnEndGuard and Bootstrap
```
