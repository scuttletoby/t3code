# heartbeat: a check outside T3 that it answers

`t3-heartbeat check`, run every minute by a user timer, asks whether the T3 server of one home still answers and
whether its supervisor ([#1627](https://github.com/scuttletoby/t3code/issues/1627)) still beats. When either has
failed `reads` of the last 2 × `reads` reads, it tells the owner once, through the machine's alert channel. It is the last step
of #1627's reaction ladder: the one that needs no agent and no T3, for when the server or the supervisor itself hangs.

**It only tells.** It never restarts, stops, kills or signals anything (the only signal it sends is signal 0, which
asks whether a process exists), and its unit has no `Restart=` or `OnFailure=`.

## What it reads

- **The server**: the home's `userdata/server-runtime.json` (pid, port), whether that process is alive, then
  `GET /api/fork/activity` on loopback, as a plain local program (no proxy, no browser headers; see
  [`server.activityProbe`](../../docs/fork/settings/server.activityProbe.md)). Any HTTP answer from the port counts
  as answering: with the probe off, or on a T3 too old to have it, the server still answers. With the probe on, its
  answer also counts as trouble when it says the server is stopping, cannot read its thread state, or is a different
  process from the recorded one. No record, a dead pid, a refused connection or no answer within `timeoutSeconds`
  is a failed read. Turn the probe on (`"activityProbe": true` in the server's `settings.json`) for the extra checks.
- **The supervisor's heartbeat file** (`heartbeatFile`, default `<home>/userdata/supervisor-heartbeat.json`):
  ```json
  { "version": 1, "writtenAt": "2026-12-05T10:00:00.000Z", "intervalSeconds": 30 }
  ```
  `writtenAt` is ISO 8601 with a time zone (`Date.prototype.toISOString()`), `intervalSeconds` how often the
  supervisor promises to write it. It is stale when it is older than its own interval by the wall clock **and** the
  same `writtenAt` has been seen for longer than that interval of awake time, so a sleep never makes it stale.
  **Absent passes**: until the supervisor ships there is no file, and the check is the server's alone. Once the
  supervisor writes it, an absent file still passes (a later change can make absent a failure); a file that is
  there but unreadable or of an unknown shape is a failed read.
- **The owner's events** (`alertsFile`, default `<home>/userdata/supervisor-alerts.json`): the events the
  supervisor sent to the top of its ladder because nobody below acted on them, each sent once through the alert
  channel (event `supervisor-event`):
  ```json
  {
    "version": 1,
    "alerts": [
      {
        "key": "child_dead:thread:...",
        "text": "Supervisor: ...",
        "since": "2026-12-22T10:00:00.000Z"
      }
    ]
  }
  ```
  A key the file no longer lists was handled and is forgotten; the supervisor never lists a handled key again. An
  absent file (a T3 from before the supervisor told anyone) says nothing; an unreadable one is a journal line,
  never a failed read.

## The state question

The state is one small file, `<stateDir>/state.json`, written whole or not at all (temp file, fsync, rename), and
one check at a time (`<stateDir>/lock`; a second one at the same moment reads nothing).

- **Runs again** (the timer, or by hand): each read is one step of the same count. Installing again changes
  nothing (`t3-heartbeat-install`, as every kit on [kit_install.py](../common/kit_install.py)).
- **Stops half-way**: the state is saved before the alert is sent and again after. A run stopped in between sends
  the alert on the next run: at least once, never lost. A broken state file, or one of an older version, starts
  the count again (said in the journal); one of a newer version than the kit knows is refused and left as it is.
- **The check cannot run** (a bad `"heartbeat"` section, an unusable `stateDir`, a state file of a newer version):
  it exits 2 and tells the owner once through the alert channel (event `check-failed`), when the `"alert"` section
  can still be read. The cause's key is kept in the runtime folder (`$XDG_RUNTIME_DIR/t3-heartbeat-broken.json`):
  another cause alerts again, so does the same one after a check that ran or after a reboot. A channel that fails
  is tried at most 3 times.
- **Server restarting**: one episode, one alert. An episode starts at `reads` failed reads among the last
  2 × `reads` and ends at `reads` good reads in a row, which also forget the failures before them. So a restart
  shorter than `reads` minutes says nothing, a crash loop (down 2 minutes, up 1, again and again) is an episode
  although its failures never come `reads` in a row, and a server that keeps restarting is one episode however
  often it comes back for a moment. The episode's key is in the state file. An
  alert the channel could not take is tried again on the next reads, at most 3 times in all; then the journal is
  the only record. The end of an episode goes to the journal only.
- **Owner events**: the keys sent and their tries are one file, `<stateDir>/owner-events.json`, saved before each
  send and again after it (at least once, at most 3 tries per key). A broken one starts again, so an event still
  listed may be sent once more.
- **Machine asleep**: only awake reads count. A failed read right after a resume or a boot (the suspended time
  since the last read, `CLOCK_BOOTTIME` minus `CLOCK_MONOTONIC`, grew by more than 5 s, or the boot id changed)
  neither adds to the count nor resets it. The timer is monotonic, so it does not catch up missed reads either.

## Settings

The machine file's `"heartbeat"` section ([fork-kit/common/README.md](../common/README.md)):

| Key              | Default                                     | What                                                                                                 |
| ---------------- | ------------------------------------------- | ---------------------------------------------------------------------------------------------------- |
| `home`           | (required)                                  | The T3 home (the folder holding `userdata/`)                                                         |
| `reads`          | 3                                           | Failed reads (of the last 2 × reads) that start an episode, good ones in a row that end it (2 to 60) |
| `timeoutSeconds` | 10                                          | How long one probe waits (1 to 30)                                                                   |
| `heartbeatFile`  | `<home>/userdata/supervisor-heartbeat.json` | The supervisor's heartbeat                                                                           |
| `alertsFile`     | `<home>/userdata/supervisor-alerts.json`    | The supervisor's owner events                                                                        |
| `stateDir`       | `~/.local/state/t3-heartbeat`               | The state file and the lock                                                                          |

The alert goes through the machine file's `"alert"` section (event `unhealthy`, `supervisor-event` for an owner
event), with the host name in the text.
Without one, episodes are in the journal only. `t3-heartbeat status` shows the settings, the state and one read
now, and changes nothing.

## Install

As root, from a release commit (fork-kit/common/bootstrap.sh):

```
sh fork-kit-bootstrap.sh --kit heartbeat --repo OWNER/FORK --sha RELEASE_SHA --timer
```

Then, as the user T3 runs as (with lingering on, as T3's own user service needs):
`systemctl --user daemon-reload && systemctl --user enable --now t3-heartbeat.timer`. With `--timer`, install
refuses while the alert channel names a command or a secret file only root can use. `--no-timer` removes the units;
`t3-heartbeat-install uninstall` removes everything.

## Limits

- It runs in the T3 user's own systemd manager: it is a check for hangs, not a guard against that user's agents,
  who can stop the timer or rewrite `server-runtime.json`. If the user manager itself is gone, nothing checks.
- A planned stop longer than `reads` minutes (a go-live cold copy, maintenance) is an episode too. Stop the timer
  for it (`systemctl --user stop t3-heartbeat.timer`) and start it again after.
- It checks one home per user.
- It asks on loopback only. A server bound only to a non-loopback address (`T3CODE_HOST` set to a LAN or Tailscale
  IP, [background-service.md](../../docs/user/background-service.md)) never answers it: an episode that never ends.
  Its alert then says the recorded origin is not loopback. Bind the server to loopback too (or to `0.0.0.0`), or do
  not use this kit on that machine.
