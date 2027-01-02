# `projectOverride.folderLimit`

Default: not set, which leaves the machine as upstream's. Decided in [#3229](https://github.com/scuttletoby/t3code/issues/3229).

Whether agents working in this project may change files outside it: `"anywhere"` or `"only"` (only
the project). Set in the composer, beside the access mode. It counts from the next message, in every
access mode, and for helpers, schedules and resumed threads of the project too.

- **Not set or `null`:** anywhere, as without the setting.
- **A value this version does not know:** reads as `"only"`, never as no limit.
- **An older app** that saves the project's other settings leaves this one as it is. On an older
  server the apps do not show the choice.
- **A settings file that cannot be read** and names this setting: no agent starts until it is
  repaired.

## What keeps it

| Agent           | File tools                 | Commands                                                                                                                              |
| --------------- | -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| Codex           | refused outside            | Mac, and Linux where Codex's sandbox starts: refused outside. Windows, WSL and other Linux: every command asks.                       |
| Claude          | refused outside, reads too | Mac, and Linux with `bubblewrap` and `socat` where they may start: refused outside. Windows, WSL and other Linux: every command asks. |
| Every other one | does not start             | does not start                                                                                                                        |

Ubuntu as installed blocks both sandboxes, so commands ask there. Claude's commands also ask when its
own settings open the sandbox (for example `sandbox.excludedCommands`). Tool servers the person added
ask before every tool. T3's own tools work only with this project's threads, tasks, pull requests and
files; settings, other projects and other machines are closed to them.

Where the sandbox runs, downloads of the project's tools go to a folder of their own in T3 Code's
cache, and a worktree can commit in its main checkout's Git folder. Where commands ask, every file
change of Codex asks too.

## What it does not stop

It prevents mistakes; it is no wall.

- Commands can still **read** outside the project and use the internet.
- What a person allows when asked can do anything.
- A script, Git hook or setup script an agent leaves in the project runs without the limit when a
  person or T3 Code starts it later. In its sandbox, Codex can write the project's Git hooks and Git
  settings; Claude cannot.
- A program that swaps a folder for a link while a file tool of Claude is being checked can win that
  race.
- On Linux a server that Claude starts in its sandbox cannot be opened from outside it.
- A person's own Codex rules that always allow a command let that command run outside the sandbox.
