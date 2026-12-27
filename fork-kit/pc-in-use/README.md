# pc-in-use: a shared Windows PC takes no agent or CI work while its people use it

One reporter on Windows says `free`, `in use` or `unknown`. Everything that sends work to that PC reads the same
record: `free` takes work, and only `in use` ends work that runs. Off until a machine's config turns it on.

```
Windows: pc-in-use.exe --ssh--> the machine with the slot filler: `pc-in-use receive NAME` -> NAME.json
             |                      |- slot-filler          (hosts.<host>.inUse): starts nothing heavy
             |                      `- a CI runner's loop   (asks `pc-in-use state NAME`): no job unless free, stops one when in use
             `--wsl.exe--> the agents' distro: `pc-agents give-way` -> caps the CPU of T3 and its agents
```

The wall between Windows and WSL stays ([pc-agents](../pc-agents/README.md)): Windows starts a command in the distro
and writes to it. Nothing of Windows is mounted, started or reachable inside.

## The four answers

`pc-in-use state NAME` prints the word, a tab and why, and exits with the code. Every reader uses
[the same rule](../common/pc_in_use.py).

| Word       | Exit | Meaning                                             | New work                      | Running work |
| ---------- | ---- | --------------------------------------------------- | ----------------------------- | ------------ |
| `free`     | 0    | nobody uses it, nor did in the last 2 minutes       | yes                           | goes on      |
| `in use`   | 3    | a game or a full-screen program is open now         | no                            | may be ended |
| `unknown`  | 4    | nobody can tell                                     | no, unless the reader opts in | never ended  |
| `settling` | 5    | free now, but really in use less than 2 minutes ago | no, unless the reader opts in | never ended  |

Exit 2 is a wrong command line. Take any other code or word as `unknown`: start nothing, end nothing.

`unknown` is a missing or broken record, a report older than 60 seconds, a stopped reporter, a clock jump, a
signed-out PC and another signed-in user. A lock or screen saver is `unknown` too, unless
[the PC's config allows work then](#allow-work-while-locked).

The 2 minutes keep a game that restarts from flipping the PC back and forth, so only a real `in use` starts them. A PC
that says free with none in that time is free at once: after a first install, a reconnect, or a restart of the reporter,
the receiver or either machine. No reconnect, gap or `unknown` reading shortens the wait: each record carries on when
the PC was last in use. A game opened and closed while nothing was connected is not seen. The receiver saves its
`--stale` and `--settle` times in the record.

A stalled connection can deliver old reports all at once. The receiver compares the time between arrivals with
the Windows uptime between reports. A line more than 10 seconds behind counts as `unknown`. Each minute of
regular reports teaches the receiver how fast its boot clock runs compared with the PC's. A stall or a burst
does not teach it a new rate. Neither wall clock enters this comparison.

**Old and new together.** The words and codes 0, 3 and 4 mean what they did.

- **A reader that knows only those three** and runs the new command gets exit 5 and `settling` where it got 3 and
  `in use`. One that reads a new record with an old copy of the shared rule still says `in use` for `settling`, and
  `free` at once after a reconnect.
- **A new reader of an old record:** the record says since when the PC was free, not whether a game came before, so the
  first 2 minutes of `free` are `settling`.
- **A new receiver after an old one:** it carries on an `in use` and that `free` time. An old `unknown` says nothing of
  an earlier game, so the next `free` report is free at once.
- **An old reporter with a new receiver:** the lines are the same.

## What it sees

The reporter checks every 5 seconds. It sends a line when the state or rule changes and every 15 seconds.
Each line contains the state, Windows uptime and a fixed rule name in `why`. Program names, paths and window
titles stay on the PC. Both `pc-in-use state` and `slot-filler status` show the reason. For example,
`in use (GameWindow)` means the reporter saw a game engine window. A detected game takes precedence over
an uncertain reading.

| Rule                                    | What matched                                                                                                                                      |
| --------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GameProcess`                           | A configured game, a path on Windows' Game Bar list, a game store folder or Minecraft's bundled Java. Includes minimized and background programs. |
| `GameWindow`                            | An Unreal, Unity, GLFW, LWJGL or SDL window, including a minimized one.                                                                           |
| `FullScreen`                            | A window covering any monitor without a title bar, even behind another window. Excludes desktop surfaces and click-through overlays.              |
| `Busy`, `Direct3D`, `Presentation`      | Windows notification states 2, 3 and 4 respectively.                                                                                              |
| `Locked`, `ScreenSaver`                 | Windows confirms a locked console session or a running screen saver.                                                                              |
| `NotPresent`, `OtherUser`, `Unreadable` | Windows reports absence without proof of a lock or saver, another user is signed in, or a required check failed.                                  |
| `Clear`                                 | No rule blocked work. After a real use the reader still waits 2 minutes.                                                                          |

The reporter can miss a game outside those folders and lists if it runs minimized or uses an engine it does
not recognize. Add `game name.exe` for that case. Other blind spots include a game whose anti-cheat hides its path,
a game streamed in a browser tab outside full screen, and other heavy work in a window. It takes too
much for a game now and then: a tool in Steam's folder, the Unreal editor, a full-screen video. `notgame name.exe`
takes one out.

It reads the list of programs and windows, hooks nothing, opens no window, and needs no administrator.

## What steps aside

| Work                           | New                                                       | Already running                                                              |
| ------------------------------ | --------------------------------------------------------- | ---------------------------------------------------------------------------- |
| A writer, or a heavy item      | the slot filler starts none on any machine of that `host` | the caps below                                                               |
| A light agent                  | only with `"lightAgents": true`                           | the caps below                                                               |
| An agent's heavy step, in WSL  | -                                                         | **a hard CPU cap** on T3's unit with all its agents (`pc-agents`, `giveWay`) |
| An agent's heavy step, Windows | -                                                         | **the lowest priority** for the programs below T3 (`slow` in `config.txt`)   |
| A CI job                       | the runner's loop asks for no job                         | **stopped** when `in use`, and run again elsewhere (the project's runner)    |
| A deploy or a release          | never on such a runner                                    | never stopped or paused: an agent's step is only slowed, whatever it is      |

A cap ends nothing, so it holds unless the PC is `free`: `settling` and `unknown` keep it.

Why each:

- **Agents' steps are capped, not stopped or paused.** Nobody can tell from outside whether an agent's command is a
  build or half a release, so nothing here may end it. A pause also breaks it: the agent's tool and every connection time
  out while a game runs for hours. A cap only makes it slow. It does not give memory back: WSL keeps what it has, and
  Windows takes the pages of the slowed programs first. On Windows it is a priority and not a cap (a program in a job
  object already may refuse a second one), so it still takes CPU time that nobody else wants, and its disk use is not
  limited.
- **A CI job is stopped, not capped.** It is made to run again, so ending it loses only time, and it is the one thing
  that gives the memory back. Capped, it would hold a pull request for the whole game; paused, CI drops its runner.

## On the machine that decides

The one with the slot filler (and, for a CI runner, the one its loop asks).

1. Copy `bin/` and `../common/pc_in_use.py` to a folder of its own, as `<kit>/bin/pc-in-use` and
   `<kit>/common/pc_in_use.py`.
2. Pin the PC's key to one command in `~/.ssh/authorized_keys` (OpenSSH's; Tailscale SSH ignores this file):
   ```
   restrict,command="/usr/bin/python3 -I -B <kit>/bin/pc-in-use receive <name>" ssh-ed25519 AAAA... pc-in-use
   ```
3. Turn it on in the slot filler's config, for the `host` that the PC's machines share
   ([slot-filler](../slot-filler/README.md#config)):

   ```json
   "hosts": { "<host>": { "inUse": { "file": "~/.local/state/pc-in-use/<name>.json", "lightAgents": true } } }
   ```

   To start work there in the 2 minutes after a game too, or when nobody can tell, name those states:
   `"alsoStartWhen": ["settling", "unknown"]`. An older filler refuses a config with this key.

`pc-in-use state <name>` prints [the state and why](#the-four-answers).

## On the PC

1. Make a key for this alone: `ssh-keygen -t ed25519 -N '""' -f %LOCALAPPDATA%\pc-in-use\key` (`cmd.exe`, after `mkdir`).
   Connect once by hand with it, to check the machine's host key.
2. Write `%LOCALAPPDATA%\pc-in-use\config.txt`, one setting a line, `#` for a note:
   ```
   ssh -p 2222 -i C:\Users\me\AppData\Local\pc-in-use\key -o IdentitiesOnly=yes me@machine
   wsl agents-distro
   slow T3 Code.exe
   game mygame.exe
   gamefolder D:\Games\
   notgame blender.exe
   lockedfree off
   ```
   `ssh`: ssh's arguments; `wsl`: a distro whose `pc-agents` has `giveWay` (one that is off stays off); `slow`: the
   program whose children go to the lowest priority. A line it does not know stops it, so a typo is not missed.
3. `powershell -ExecutionPolicy Bypass -File windows\setup.ps1` builds it from source with the compiler that ships with
   Windows, prints what it sees and starts it. Run setup again after editing the config or updating the kit, always
   without administrator rights: a task that an administrator's setup made may refuse a later one without.
   `-Look` shows local details without sending them. `-Uninstall` removes the reporter and keeps the config.

For the agents' distro, once its `pc-agents` knows the key, add `"giveWay": { "cpuQuota": "50%" }` there
([pc-agents](../pc-agents/README.md#give-way-opt-in)).

### How it stays up

Setup registers one scheduled task for the user, `pc-in-use <user name>`, and removes the sign-in shortcut of older
versions. The task is the only way it starts: at sign-in, in that person's own desktop session, and again within a
minute when it died or was killed. The Task Scheduler starts it, so it does not end with the terminal or agent that ran
setup. This needs no administrator, no restart of the PC and none of T3.

The task has a sign-in trigger and one that comes every minute and does nothing while a reporter runs. Windows'
restart-on-failure is not used: it stops after a number of tries.

`%LOCALAPPDATA%\pc-in-use\pc-in-use.log` (UTC) has each start with the version (the first 8 digits of the SHA-256 of
`PcInUse.cs`), each normal end with its reason (sign-out, shutdown, setup, an error), and each connection that is up or
lost, by number, with the reason. It never has a program name, window title, distro name or address. At 64 KB it becomes `pc-in-use.old.log`, over the
one before. After a kill or a power cut the next start says `the last one did not end normally`.

### When WSL is not capped

Look for the `(wsl)` connection in the log. Each reason is written once, until it changes; the next try comes after 15
seconds to 2 minutes.

| The log says                                                    | Meaning                                                                                                                    |
| --------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------- |
| no line with `(wsl)` since the last `start`                     | the reporter read `config.txt` before the `wsl` line was in it: run setup again                                            |
| `the distro is not one of the N that run for this Windows user` | it is off, its name is another one, or it belongs to another Windows account: `wsl --list --running` as this user          |
| `wsl.exe did not list the distros in 5 s`, `listing ... code N` | WSL itself does not answer                                                                                                 |
| `its command did not start, Windows error N`                    | Windows did not start `wsl.exe`                                                                                            |
| `its command ended with code N`                                 | 1: `giveWay` is off in the distro's machine file; 2: that file is wrong; others: run the command of the `wsl` line by hand |
| `up`                                                            | `pc-agents give-way` runs: go on in the distro, with `journalctl -u pc-agents-walls`                                       |

### Exceptions

`notgame` excludes that executable from process and window matches. It also clears `Busy` only when the reporter
can confirm that the foreground window still belongs to that executable. An unreadable owner or a focus change
keeps `Busy` in use. Direct3D and presentation mode always count. A different game or full-screen window still
counts immediately, even in the background.

T3 Code (Beta), T3 Code (Nightly) and Snipping Tool have this exception by default. Use `game SnippingTool.exe`,
for example, to count that program as a game instead. An explicit `notgame` wins if both are set.

### Allow work while locked

Set `lockedfree on` to allow work while the reporter's own session is active at the physical console and Windows
confirms a lock through session information or confirms a running screen saver. The notification state alone
cannot establish either. Another signed-in user, a session switch, an incomplete scan or an unreadable path
for a non-exempt program belonging to the reporting user keeps the PC unavailable.

While away, the reporter ignores ordinary full-screen windows but still checks for game processes and engine
windows behind the lock or saver. A paused game still counts. Unlocking or dismissing the saver restores the
ordinary window rules on the next reading. The two-minute wait after a real use applies too. Remove the setting or
use `lockedfree off` to restore the default.

### Check on the real PC

1. `setup.ps1 -Look` on the empty desktop says `free`; with each game you play, in front, minimized and borderless,
   `in use`; with a maximized browser `free`.
2. `pc-in-use state <name>` follows within 10 seconds: `in use` with a game, `settling` when it ends, `free` 2 minutes
   after.
3. With no game open, lock the PC or start the saver. Expect `unknown` by default and `free` at once with
   `lockedfree on`. Repeat with a paused game and expect `in use`. Unlock with a full-screen window and check
   the next reading. Sign out, stop the reporter or disconnect the network and expect `unknown` within a minute.
4. Frame times and Task Manager with a game running: no visible difference, no lost focus.
5. In the agents' distro, `cat /sys/fs/cgroup/pcagents.slice/t3code-agents.service/cpu.max` drops with a game and comes
   back; `pc-agents check` still passes. Start another distro (`wsl -d <other> true`): the file is still there, with
   the same number.
6. A build below the Windows T3 shows priority Low in Task Manager while a game runs, Normal 2 minutes after.
7. `wsl --terminate` the distro: the reporter does not start it again.
8. The task, in PowerShell without administrator rights, with no game open:
   ```powershell
   $task = "pc-in-use $env:USERNAME"; $log = "$env:LOCALAPPDATA\pc-in-use\pc-in-use.log"
   (Get-ScheduledTask $task).State                             # Running
   Get-Process pc-in-use | Select-Object Id, SessionId         # one, with the SessionId of: Get-Process explorer
   Test-Path "$([Environment]::GetFolderPath('Startup'))\pc-in-use.lnk"      # False
   Stop-Process -Name pc-in-use; Start-Sleep 75
   Get-Process pc-in-use | Select-Object Id, SessionId         # one again, another Id
   Get-Content $log -Tail 3                                    # start, ...; the last one did not end normally
   ```
   - Run setup again from a new terminal, close the terminal: still one, and `pc-in-use state <name>` goes `unknown`,
     then `free`, never `in use`. The same from an agent's session that then ends.
   - Sign out and in: within a minute one runs, and the log has `end: sign-out` and a start without `did not end
     normally`. The same for a restart of the PC, with `end: shutdown`.
   - Start `pc-in-use.exe` by hand: still one after a few seconds.
   - Play a game full screen for a few minutes: the state is `in use`, so the task's reporter sees this desktop.

## Runs again, stops half-way, meets old or empty state

- **Runs again:** a second reporter in the same session ends at once, and one without a desktop (ssh, a service) too.
  A new connection takes the record over; an older one that still hangs can neither write nor mark it ended.
  `setup.ps1` builds first and swaps after, so a failed build changes nothing. It stops every running copy, also one
  started by hand or by the old shortcut, and fails unless exactly one runs at its end, the task's. A copy started by
  hand later ends at once; one that was there first keeps the place until it ends, then the task's comes.
- **Stops half-way:** a setup that ends before it registers the task has changed nothing. After that the task starts
  what is installed within a minute, the old version or the new one; if it ended just between the two, run setup
  again. When the old shortcut and the task are both there, the second to start ends at once. A record is replaced
  whole. A reporter that is killed, or loses the network, leaves a record that is `unknown` after 60 s. A `pc-agents
  give-way` that is killed: the 2-minute walls check sets the cap from the record's age. Programs the reporter slowed
  before a crash get their priority back once the next one has seen 2 free minutes.
- **Old or empty state:** no record, an empty or broken one, one from before the last boot or of a later version:
  `unknown`. After a restart of the receiver's machine its wall clock tells how long ago the last use was, so a jump
  there can end the 2 minutes early or start them again, no more. Existing configs keep the lock exception off. Older
  reporters omit `why`. Missing or unfamiliar rule names leave the state unchanged. Older receivers ignore the extra
  field. Update the shared reader on both the receiver and the filler to see the rule in status. A delayed line from a
  stalled link counts as `unknown`.
- **Never installed, or it cannot connect:** without a record in the distro there is no cap (`pc-agents`), while a
  slot filler or runner that has no record reads `unknown`.
- **Turned off:** without `inUse` the filler asks nothing. Without `giveWay` the next walls check gives T3 its own CPU
  share back.

## Tests

`python3 -I -B fork-kit/pc-in-use/tests/state.test.py`: the record and the command, with a faked reporter.
`python3 -I -B fork-kit/pc-in-use/tests/reporter.test.py`: the reporter's rules and log, compiled as C# 5 with `pwsh`
(skipped without it), and `setup.ps1` against a made-up Windows. The calls into Windows are not tested here. The
readers' tests are in their own kits.
