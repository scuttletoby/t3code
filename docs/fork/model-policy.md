# Model policy: who checks what, and the way back

Fork only. The model policy decides which models and efforts agents may pick (the setting
[`server.modelPolicy`](settings/server.modelPolicy.md), **Settings → Fork → Models agents may use**).
This page says which part checks each way an agent can start or change an agent, how to make the
check one an agent cannot turn off, and how to roll it back. The rules a pick must meet are in the
setting's section of the [README](settings/server.modelPolicy.md); the hook's are in
[fork-kit/model-guard](../../fork-kit/model-guard/README.md).

## One check per route

Each route gets one check. The T3 server checks everything that reaches it. The model-guard hook,
which runs inside Claude Code, is for what the server cannot see. On a machine where the running
T3 has loaded a managed policy that locks `modelPolicy` (the lock step below), the hook leaves
`delegate_task` and `create_threads` to the server. On a machine without that lock, it checks them
too, against its own policy file, so skipping the lock step never leaves those routes checked only
by a policy an agent can edit.

The hook keeps `t3_thread_launch`, `t3_thread_configure` and `t3_thread_transfer` in every case. The
server checks those only when an agent's thread calls them. A Claude Code session that T3 did not
open (a CLI on the machine) reaches T3's MCP without a calling thread, and the server reads that
call as the owner's. In a session T3 opened, both check these three, and the hook refuses every
fork in `enforce`.

| Route                                                                                                                                                                         | Checked by                                                                                                                                   |
| ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------- |
| `delegate_task`, `create_threads` (here and on linked machines)                                                                                                               | the server, by the route's own check (the hook too, until the lock step)                                                                     |
| `t3_thread_launch`, `t3_thread_configure` from an agent's thread                                                                                                              | the server, by the route's own check, and the hook                                                                                           |
| every other thread command an agent's MCP call dispatches with a model, a thread fork (`t3_thread_transfer`), and `run_scheduled_task_now` on a task that starts a new thread | the server's backstop (below), and the hook for a fork                                                                                       |
| `t3_thread_launch`, `t3_thread_configure`, `t3_thread_transfer` from a client with no calling thread                                                                          | the model-guard hook (the server reads it as the owner)                                                                                      |
| Claude's `Agent` tool and a skill that starts a sub-agent or names a model, in a session T3 opened                                                                            | T3's own PreToolUse hook, which reads the server's policy (the model-guard hook reads `Agent` too: it cannot tell T3's sessions from others) |
| Claude's `Agent` tool in a Claude Code session T3 did not open, `Workflow` scripts, `RemoteTrigger`                                                                           | the model-guard hook                                                                                                                         |
| a project's default model (`t3_project_create`, `t3_project_update`) and `schedule_task`                                                                                      | the model-guard hook (the owner left these to the hook, [#769](https://github.com/scuttletoby/t3code/issues/769))                            |

### The backstop

Every thread command passes one place in the server (`ThreadManagementService.dispatch`). Before a
command is dispatched there, the backstop (`apps/server/src/fork/modelPolicyBackstop.ts`) checks it
against the policy when all of these hold:

- it comes from an agent's MCP call: a thread bound to the session here, or a linked machine's call
  that names its agent's thread;
- that call's route did not check its picks itself (the four routes in the table's first two rows do);
- the command names a model (a new thread, a model change, a message, a queued run's edit or a
  delegated task with its own model, a task sent to a linked machine) or forks a thread, which runs
  on its source thread's model;
- it is not a replay: a command that already has a receipt (a retry of an accepted `delegate_task`,
  `create_threads` or `t3_thread_launch` call, say) starts nothing new, so it is answered from its
  receipt as the first time, whoever checked it then, and is not checked or logged again after a
  policy change.

The backstop reads the dispatching service's own settings, not the call's context, so a call path
without the settings service is still checked. With the policy `off` it reads nothing, not even a
fork's source thread.

So a new tool that starts a thread is checked without its own check, and a fork of a thread whose
model is outside the rows is refused in `enforce` (start the thread with `t3_thread_launch` or
`delegate_task` and a model from the rows instead). `advise` only logs the pick, as a dispatch has
no reply to carry a note. Each pick is logged once as "model policy pick", with route
`agent command`. A refusal reaches the agent as upstream's `orchestration_error` (not the routes'
`model_unavailable`), cut at 1000 characters, so past that the rows are shortened to the first
ones and how many more there are, never the fix at the end. Not read: the owner's client, and work
the server starts by itself outside an agent's call (a scheduled run on its schedule or webhook, a
provider's own sub-agents). An automatic handoff is not refused either: the policy picks its new
session's model instead ([handoff.md](handoff.md#the-new-sessions-model)).

- **`run_scheduled_task_now`:** a task that starts a new thread runs on the task's own model, which
  the owner may have picked, as the calling agent's pick: outside the rows, the run fails with route
  `scheduled task`, and the task's last run error is the refusal, which says to change the task's
  model with `schedule_task` (or that the owner runs it). A task bound to a thread sends a message
  without a model and runs on that thread's model, as `t3_thread_send` does, so it is not read.
- **A route's mark:** a route that checked its picks marks its `/mcp` request, and the backstop
  leaves every command of that request alone. A JSON-RPC batch is one request, so one call in it
  that checked its picks leaves the batch's other calls unread. An agent able to send raw batches
  with its session's token has easier ways out of the policy; the mark is per request, not per call.
- **Linked machines:** each machine checks a pick against its own rows. The sending machine's
  routes check `t3_thread_launch` and `t3_thread_configure` before they go; a `t3_thread_send` with
  a model or a `t3_thread_transfer` fork sent to a linked machine is checked only there, and not at
  all while that machine's policy is `off`.

### A model the provider switched to

A provider can move a thread to another model by itself: Claude Code when the organization restricts
the picked model, an ACP agent that keeps its own model. Nobody picked that model, so the policy
decides whether the thread follows it, on every thread, a person's too. Each such switch passes the
event ingestor (`apps/server/src/fork/providerModelSwitch.ts`): in `enforce` a model outside the rows
is not saved, the thread keeps its pick, and it shows an error row. The turn already ran on the other
model by then, so it is not failed. Claude's switch is checked earlier, in its adapter
(`claudeModelDowngrade.ts`), which stops the run; it also refuses every switch to another model of
Claude's own catalog, whatever the policy says. Route `model switch` in the log.

## An orchestrator's own effort

An orchestrator thread runs with a model and an effort written in its own thread settings, never
the provider's default (the owner's decision on
[#876](https://github.com/scuttletoby/t3code/issues/876)). A thread always names its model, so
only the effort can be left out. `t3_thread_roles` reports it: each orchestrator row that holds
its role has `modelProblem`, a text when the thread's model has an effort control in this
machine's catalog and the thread names no effort (an option the policy does not read as an effort,
a model's ultracode default, or a driver's no-effort choice such as Claude's `default` or
OpenCode's Default variant, does not count), else `null`. A model with no effort to pick, or a
provider instance this machine does not list, is not reported. This holds with the policy `off`
too: it is a rule for orchestrators, not a pick the rows allow. Nothing is refused; a person picks
an effort in the thread's model picker.

The thread shows it too. When an orchestrator's turn starts with no effort named, by the same
reading of the model that turn runs with, the server writes one warning into the thread ("Orchestrator
effort not set"). It writes it once: later turns stay quiet until a turn names an effort, and a turn
after that which names none again gets a new one. A turn in between on a model with no effort to
pick, or on a provider instance this machine does not list, names none either, so it does not end
the quiet. A restart does not repeat it, because the server
reads the warning back from the thread (the last 50 turns; a longer run of unset turns is warned
again). A turn that starts before this machine's model list is loaded is read as fine, so the next
turn warns instead. The warning changes nothing and holds up no turn. The composer's banner for a turn that names no effort
(while the policy is on) is the same reading for every thread.

## A check an agent cannot turn off

The server reads the policy from its `settings.json`, which an agent with a shell on the machine
can edit. To stop that, lock it in T3's managed policy, a file only root can change:
`/etc/t3code/policy.json` on Linux, `/Library/Application Support/T3Code/policy.json` on macOS,
`C:\Program Files\T3Code\policy.json` on Windows. A locked `modelPolicy` wins over the settings file
and cannot be changed in Settings; it is locked as a whole value, not one field inside it.

The hook leaves `delegate_task` and `create_threads` to T3 only while all of these hold:

- the file is root-owned, not writable by group or others, and not a link;
- it locks `modelPolicy` at the hook's mode or a stricter one, with no row or effort the hook's own
  rows do not cover (a locked row without `efforts` is covered only by a hook row without them);
- T3 reads the locked value as written: only `mode` and `allow`, both given, and rows with only
  T3's keys (`driver`, `model`, `efforts`, `defaultEffort`, `useFor`; not the hook's `aliases` or
  option ids), at least one effort in a row's `efforts`, a `defaultEffort` among them, and no
  spaces around a text. T3 still starts on a value it cannot read, but reads it as enforce with
  nothing allowed (and refuses every agent pick on its routes); the hook's self-check reports it;
- every T3 server named in the hook's machine file (`t3ServerStates`, each T3 home's
  `userdata/server-runtime.json`) is running, says it loaded this file, and started after the file
  last changed. T3 reads its managed policy only when it starts, so a T3 started before the lock
  was written or changed still runs the old policy until it restarts;
- each of those servers wrote `fork-capabilities.json` beside its `server-runtime.json` when it
  started (`apps/server/src/fork/modelPolicyRoutesMarker.ts`), naming its own process and both
  routes: a T3 older than that loads the lock too, but does not check both routes itself.

In any other state it keeps checking them. So give both the same rows, and switch both to
`enforce` together. Name every T3 home on the machine: the hook cannot see a server that is not
named. An agent able to write a T3 home's `server-runtime.json` could make the hook think T3 has
restarted. That opens only the window until T3's next start, when it loads the lock.

### The lock step (each machine, as root)

Linux. The rows are the fork's start rows (#126), in `advise`, as in the hook's paste-ready
install. T3 reads the managed policy only when it starts. It refuses to start while the file is not
valid (a top-level key or setting it does not know counts), so write it with this command, not by
hand. Inside `modelPolicy`'s value it does not refuse: a key or value it cannot read there makes it
start with every agent pick refused (see the list above). A policy file that is
already there is kept (`set -C`): merge the `modelPolicy` entry into its `settings` instead.

```sh
umask 022 && mkdir -p /etc/t3code
( set -C; cat > /etc/t3code/policy.json ) <<'JSON' || echo "kept the policy already in /etc/t3code/policy.json: add the modelPolicy entry to its settings"
{
  "schemaVersion": 1,
  "organization": "Machine owner",
  "settings": {
    "modelPolicy": {
      "locked": true,
      "value": {
        "mode": "advise",
        "allow": [
          {
            "driver": "claudeAgent",
            "model": "claude-opus-5-5",
            "efforts": ["high", "xhigh"],
            "defaultEffort": "high",
            "useFor": "most work: building, routine work, review lenses"
          },
          {
            "driver": "claudeAgent",
            "model": "claude-opus-5-6",
            "efforts": ["high", "xhigh"],
            "defaultEffort": "high",
            "useFor": "most work: building, routine work, review lenses"
          },
          {
            "driver": "claudeAgent",
            "model": "claude-fable-5-2",
            "efforts": ["high", "xhigh"],
            "defaultEffort": "high",
            "useFor": "creative solutions and direction checks: design options, stuck audits, root causes others missed; it costs more, so not routine work"
          },
          {
            "driver": "antigravity",
            "model": "gemini-4-neon",
            "efforts": ["high"],
            "defaultEffort": "high",
            "useFor": "second reviewer from another model family; sole reviewer of normal code; new ideas next to Fable; work Claude refuses; writers and other work whenever it fits, to offset Claude usage (owner 12-13); small usage share, flaky login, never wait when out"
          }
        ]
      }
    }
  }
}
JSON
python3 -c 'import json; json.load(open("/etc/t3code/policy.json"))' && echo "policy.json is JSON"
# Name this T3 home's runtime state in the hook's machine file, beside any home named already.
# Run it again for each T3 home on the machine. Fill in the folder T3 keeps its state in first.
T3_HOME=/path/to/t3-home
T3_HOME="$T3_HOME" python3 - <<'PY'
import json, os, sys
home = os.environ.get('T3_HOME', '')
if not os.path.isabs(home) or not os.path.isdir(os.path.join(home, 'userdata')):
    sys.exit(f'T3_HOME ({home!r}) is not a T3 home: set it to the folder T3 keeps its state in')
path = '/etc/fork-kit/machine.json'
data = json.load(open(path))
state = os.path.join(home, 'userdata', 'server-runtime.json')
states = data.setdefault('model-guard', {}).setdefault('t3ServerStates', [])
if state not in states:
    states.append(state)
with open(path + '.tmp', 'w') as out:
    json.dump(data, out, indent=2)
    out.write('\n')
os.replace(path + '.tmp', path)
PY
```

Then restart T3 (as its own service, or the app), so it reads the lock, and only then check:

```sh
model-guard --self-check   # "T3 server routes (...): left to T3" once T3 loaded the lock; "checked here too: <why>" otherwise
```

Until T3 restarts, the self-check says "restart T3 first", and the hook keeps checking the routes.
**Settings → Fork → Models agents may use** can no longer change the setting. For macOS, use the
same file at `/Library/Application Support/T3Code/policy.json`. Do not also deploy a configuration
profile there: T3 refuses to start when it finds both.

**Later, enforce:** in the same file, `"mode": "advise"` becomes `"mode": "enforce"`. Switch the hook's
own policy to `enforce` at the same time (its README, "Later, enforce"), then restart T3 and run the
self-check. The changed file counts only once T3 has restarted after it, and a lock at `advise`
under an `enforce` hook does not count. So the hook goes on checking the server's routes until both
say `enforce` and T3 has restarted.

## The way back

- **Turn it down at once:** set `"mode": "advise"` (agents are only told) or `"mode": "off"` in
  `server.modelPolicy`, in Settings or in `settings.json` (read again at once). While the managed
  policy locks it, root changes it there instead, and T3 reads it at its next start. Changing the
  file makes the hook check the server's routes again from its next call, until T3 has restarted.
- **Undo the lock step:** as root, remove the `modelPolicy` entry (or the whole file, if it holds
  nothing else) and restart T3. The hook checks the server's routes again from its next call.
- **An older hook kit:** first remove `t3ServerStates` from the `model-guard` section of
  `/etc/fork-kit/machine.json`. A kit from before it reads the key as unknown, and refuses every
  checked call (fail closed) until it is gone. Install a newer kit before adding the key again.
- **An older T3:** a T3 without `fork-capabilities.json` leaves the hook checking both routes, so a
  lock only stops counting. A T3 from before the `modelPolicy` setting refuses to start with it
  locked: undo the lock step before going back that far.
- **The hook:** `/usr/local/sbin/model-guard-install uninstall`, as root (see its README). Or set
  its own policy file's `mode` to `off`.
- **The backstop alone:** revert the pull request that adds it. Its two lines in
  `ThreadManagementService.ts` are listed in `.github/fork-seams.json`; with them gone, the
  routes in the table's third row are not checked by the server.
