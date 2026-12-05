# `server.playtest`

Default: `{"enabled":false}`, which leaves the machine as upstream's. Decided in [#260](https://github.com/scuttletoby/t3code/issues/260).

Playtest sessions: a person tries an agent's unfinished work on a real test target (a test server,
a staging site) while the agent changes it, round after round, without a pull request per round.
T3 runs the project's adapter, four kinds of step only the person sets: `claim` takes the target,
`renew` keeps the claim alive, `push` (one or more named steps) sends a round to the target, and
`release` puts the target back. Each step is a program given by its absolute path with fixed
arguments, run without a shell; T3 passes the session's facts as environment variables. An agent
starts, pushes, checks and ends its thread's session with the `playtest` tool (its own tool group, `playtest`). While
a session is on, its thread shows a **Playtest** chip above the composer with an **End** button, so the person can
end it without asking the agent. The steps' contract, the tool and the chip are in [playtest.md](../playtest.md).

In the app: **Settings → Fork**, section Playtest sessions: the switch (it stays off until all four steps are
set), the steps as JSON under **Edit steps** (checked as a save is), and the limits under Advanced.

Only the person can change it; agents cannot. A save that is on without all four steps, repeats a
push step's name (or names one `claim`, `renew` or `release`), names a program by anything but its
full path on the server's OS, or has a field this build does not know is refused. A hand-edited
value that is not valid, or has a field this build does not know (a newer build's limit, a typo),
reads as off (with a warning in the server log that names what is wrong, such as the unknown
field), and the next save of any setting writes the default in its place. So after moving back to an older build, copy the playtest value first: the older
build's next save replaces a newer build's value. Other fields: how often a claim is renewed (`renewMinutes`), when an idle
session ends (`idleMinutes`) and the longest session (`maxHours`).

```json
{
  "playtest": {
    "enabled": true,
    "claim": { "argv": ["/usr/local/bin/game-playtest", "claim"] },
    "renew": { "argv": ["/usr/local/bin/game-playtest", "renew"], "timeoutSeconds": 30 },
    "push": [
      { "name": "guard", "argv": ["/usr/local/bin/game-playtest", "guard"] },
      {
        "name": "deploy",
        "argv": ["/usr/local/bin/game-playtest", "deploy"],
        "timeoutSeconds": 600
      }
    ],
    "release": { "argv": ["/usr/local/bin/game-playtest", "release"], "timeoutSeconds": 600 }
  }
}
```
