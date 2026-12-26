# pc-in-use: a shared Windows PC takes no agent or CI work while its people use it

One reporter on Windows says `free`, `in use` or `unknown`. Everything that sends work to that PC reads the same
record, and only `free` takes work. Off until a machine's config turns it on.

```
Windows: pc-in-use.exe --ssh--> the machine with the slot filler: `pc-in-use receive NAME` -> NAME.json
             |                      |- slot-filler          (hosts.<host>.inUse): starts nothing heavy
             |                      `- a CI runner's loop   (asks `pc-in-use state NAME`): takes no job, stops a running one
             `--wsl.exe--> the agents' distro: `pc-agents give-way` -> caps the CPU of T3 and its agents
```

`unknown` counts as in use: no report, one older than 60 s, a reporter that ended or crashed, a locked or signed-out
PC, another signed-in user, a clock jump, a broken record. After a game, `free` is said only after 2 minutes of `free`
without a gap, so a game that restarts does not flip the PC back and forth. The rule is one file,
[`common/pc_in_use.py`](../common/pc_in_use.py); the times are `receive`'s `--stale` and `--settle`, kept in the record.

The wall between Windows and WSL stays ([pc-agents](../pc-agents/README.md)): Windows starts a command in the distro
and writes to it. Nothing of Windows is mounted, started or reachable inside.

## What it sees

It looks every 5 seconds, and sends a line when the answer changes and every 15 seconds. The line holds one of the three
words and Windows' running time, never a program's name or a window's title.

| Case                                  | How                                                                                                                                                                                                                                                                     |
| ------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Full screen, in front                 | `SHQueryUserNotificationState`: a full-screen program, Direct3D full screen, a presentation                                                                                                                                                                             |
| Borderless, or behind other windows   | every visible window without a title bar that covers a whole screen, on any monitor; not the desktop, the taskbar or an overlay that clicks go through                                                                                                                  |
| A game in the background or minimized | a running program below a game store's folder (Steam, Epic, Xbox, GOG, EA, Ubisoft, Riot, Rockstar, Battle.net), Minecraft's own Java, or in Windows' own list of games (the Game Bar's); or a window of a game engine (Unreal, Unity, GLFW, LWJGL, SDL), minimized too |
| Locked, a screen saver, signed out    | the same notification state; signed out, the reporter ends and the record goes old                                                                                                                                                                                      |
| Another user signed in                | their session is there; their programs cannot be read, so `unknown`                                                                                                                                                                                                     |

**It cannot see:** a game that is in no such folder or list and runs minimized, or in a window, with an engine it does
not know (add `game name.exe`); a game whose anti-cheat hides its path, unless its window or full screen gives it away;
a game streamed in a browser tab that is not full screen; heavy work that is no game and not full screen. It takes too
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
| A CI job                       | the runner's loop asks for no job                         | **stopped**, and run again elsewhere (the project's runner does this)        |
| A deploy or a release          | never on such a runner                                    | never stopped or paused: an agent's step is only slowed, whatever it is      |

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

`pc-in-use state <name>` prints the state and why (exit 0 free, 3 in use, 4 unknown).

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
   ```
   `ssh`: ssh's arguments; `wsl`: a distro whose `pc-agents` has `giveWay` (one that is off stays off); `slow`: the
   program whose children go to the lowest priority. A line it does not know stops it, so a typo is not missed.
3. `powershell -ExecutionPolicy Bypass -File windows\setup.ps1` builds it from source with the compiler that ships with
   Windows, prints what it sees, starts it, and starts it at every sign-in. `-Look` says which rule fires (this stays
   on the PC), `-Uninstall` takes it away.

For the agents' distro, once its `pc-agents` knows the key, add `"giveWay": { "cpuQuota": "50%" }` there
([pc-agents](../pc-agents/README.md#give-way-opt-in)).

**To check on the real PC** (nothing here has run there):

1. `setup.ps1 -Look` on the empty desktop says `free`; with each game you play, in front, minimized and borderless,
   `in use`; with a maximized browser `free`.
2. `pc-in-use state <name>` follows within 10 seconds, and is `free` again 2 minutes after the game ends.
3. Lock the PC, sign out, end `pc-in-use.exe`, pull the network: each is `unknown` within a minute or so.
4. Frame times and Task Manager with a game running: no visible difference, no lost focus.
5. In the agents' distro, `cat /sys/fs/cgroup/system.slice/t3code-agents.service/cpu.max` drops with a game and comes
   back; `pc-agents check` still passes.
6. A build below the Windows T3 shows priority Low in Task Manager while a game runs, Normal 2 minutes after.
7. `wsl --terminate` the distro: the reporter does not start it again.

## Runs again, stops half-way, meets old or empty state

- **Runs again:** a second reporter of the same user ends at once. A new connection takes the record over; an older
  one that still hangs can neither write nor mark it ended. `setup.ps1` builds first and swaps after, so a failed
  build changes nothing.
- **Stops half-way:** a record is replaced whole. A reporter that is killed, or loses the network, leaves a record that is
  `unknown` after 60 s. A `pc-agents give-way` that is killed: the 2-minute walls check sets the cap from the record's
  age. Programs the reporter slowed before a crash get their priority back once the next one has seen 2 free minutes.
- **Old or empty state:** no record, an empty or broken one, one from before the last boot or of a later version:
  `unknown`. A line that comes late (a stalled link that wakes up) is `unknown` too, not news.
- **Turned off:** without `inUse` the filler asks nothing. Without `giveWay` the next walls check gives T3 its own
  CPU share back.

## Tests

`python3 -I -B fork-kit/pc-in-use/tests/state.test.py`: the record and the command, with a faked reporter.
`python3 -I -B fork-kit/pc-in-use/tests/reporter.test.py`: the reporter's rules, compiled as C# 5 with `pwsh` (skipped
without it). The calls into Windows are not tested here. The readers' tests are in their own kits.
