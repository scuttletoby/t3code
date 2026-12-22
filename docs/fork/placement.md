# Placement: rules pick the machine delegated work runs on

Placement is a fork feature for people who link machines (Settings, Labs, Linked environments). You
never pick a machine or write "machine X does Y": each machine says what it has and whether it is
free, and rules in code decide where a delegated task runs. Machines have no fixed roles. A new
machine gets work as soon as its facts fit.

Placement starts **off**, and then T3 works as upstream's does: an agent names a machine, or the work
runs here. One exception, whatever the mode: when this machine's agent slots are full, a worktree
child whose call names no machine goes to a linked machine with room (below). Fork issue #883
tracks the rows. The settings reference is
[`server.placement`](settings/server.placement.md) and [`server.placementNeeds`](settings/server.placementNeeds.md).

## What is built

| Row | What it does                                                                                                      | State |
| --- | ----------------------------------------------------------------------------------------------------------------- | ----- |
| P1  | A task a linked machine sends here passes this machine's agent slots and usage pacing; a refusal has a typed code | built |
| P2  | The `placement` and `placementNeeds` settings                                                                     | built |
| P3  | `t3_environment_read` returns each machine's facts                                                                | built |
| P4  | A facts command per machine, with example scripts                                                                 | built |
| P5  | The rule engine: hard rules H1 to H9, then upstream's ranking                                                     | built |
| P6  | `advise`: the `delegate_task` reply says where a worktree child would run and why                                 | built |
| P7  | A worktree child runs on the picked machine, from a pushed commit                                                 | built |
| P8  | `enforce`: the pick is stored, and only a typed refusal moves the task to the next machine                        | built |
| P9  | The Settings panel (Fork page, "Where delegated work runs") and this page                                         | built |
| P10 | A machine lost: its tasks' parents are told, with the branch each task was last seen on                           | built |

In `advise` the reply to each new `delegate_task` names a machine and gives the reasons, and the
task still runs where it would without placement. In `enforce` a worktree child whose call names no
machine is sent to that machine (full-access links only, from the parent's pushed commit); the pick
is stored so a retry goes to the same machine, and the next machine is tried only after a typed
refusal there (`slots_full`, `usage_pacing_hold`).

When a machine that runs a delegated task has not answered for 10 minutes, the task's parent gets
one notice, and one more when the machine answers again. Nothing is re-run. While the machine still
answers, T3 reads the branch the task's thread there shows once a minute. The notice names the
last branch seen and whether the primary remote of the parent's checkout has that branch now, at
which commit (`git ls-remote`, read when the notice is sent). A branch that is not there was never
pushed, or was merged and deleted. A task that ran in another repository than the parent's is not
looked up, and the notice says so. It also says when the branch is not known, for example when this
server restarted while the machine was away.

## When this machine is full

A `delegate_task` worktree child that this machine refuses with `slots_full` (which starts nothing)
is sent to the linked machine the rules below pick, in any placement mode, from the parent's pushed
commit (P7), and the reply says where it went. A machine that refuses it too, with `slots_full` or
`usage_pacing_hold`, passes it to the next. Only when none takes it is the call refused
`slots_full`, and the message names every linked machine and why each was passed over. The pick is
stored first, so a retry with the same `clientRequestId` goes where the first try went; when none
took it, the retry tries this machine first again. A call that names a machine is never moved, and
a shared child (which works in this machine's folder) stays here.

Servers on one host (a Windows server and the one in its WSL VM) share that host's room. Each
reports a key made from its host name (WSL uses the Windows computer name unless `wsl.conf` sets
another), and servers with the same key are judged together: by the least free memory and the
highest CPU any of them reports, and with free slots less the agents the others run. A server
next to a full one is then not counted as fresh room. Two hosts with the same name count as one,
which only ever counts less room.

## Set up a machine

Do this on every machine that should take work, in its own Settings (Fork page, open
"Advanced", then "Where delegated work runs"). Select that one environment first: the
placement rows describe one machine, so they are not shown while several are selected.

1. **Labels.** Write what the machine has, as single words: `gpu`, `cuda`, `ci-runner`,
   `owner-logins`. They are stored lower-cased, without repeats. Use the same words on every
   machine; nothing checks your spelling.
2. **Facts command** (optional). The full path of one program on that machine. T3 runs it, with
   no arguments and no shell, when another machine asks for this machine's facts:
   - exit 0 means free for work, and each line it prints is one more label;
   - any other exit, or no answer within 5 seconds, means not available, and the first line of its
     error output is the reason.

   Copy a starting point from [fork-kit/placement-facts](../../fork-kit/placement-facts/README.md):
   `facts-linux.sh`, `facts-macos.sh`, or `facts-windows.cs` (build it into an `.exe`, since on
   Windows only an `.exe` runs). They mark the machine busy while a busy file exists, while a
   listed program runs (a game, a video call), or while it runs on battery, and add `gpu`, `cuda`
   and `ci-runner` when they find an NVIDIA GPU or a self-hosted Actions runner. Keep the program
   in a folder only you can write to: it runs with the T3 server's rights. The panel and the
   server's save check refuse a path that is not a full path on that machine's OS, a path with
   arguments after it (`/opt/facts.sh --json`: put them in a small wrapper instead), and on Windows
   a program that is not an `.exe`. The server checks it again before it runs it.

3. **Mode.** Set `Advise` on the machine that sends work (usually the one you talk to). A machine
   that only takes work can stay `Off`: its labels and facts command are read either way.

Under **Advanced**:

- **Labels that never meet**: one group per line, such as `ci-runner, owner-logins`. A machine
  that has every label of a group gets no work this machine places. Use it to keep your own logins
  off a machine that runs other people's CI.
- **Weight of each linked machine**: `Prefer`, `Normal` (the default), `Less`, or `Manual only`
  (placement never picks it; an agent can still name it). These are upstream's load-balancing
  words. A weight saved for a machine that is no longer linked is listed with Remove. Each change
  saves only that machine's weight, so two windows setting different machines keep both.

A value the settings file cannot read shows its own text; a change then saves every field and
replaces it. If another window fixed the value in the meantime, that save is refused (reload and
save again), so the fix is not reset to the defaults.

## Say what a project's work needs

"Labels the work needs" (`placementNeeds`) lists the labels a machine must have to take the work,
for example `gpu`. On the environment's screen it is the default for every project; on a project's
screen it sets that project's own needs, which replace the environment's. Empty means any machine
fits. A value the settings file cannot read sends that work to **no** machine (never to any machine),
and the panel shows the file's text until you save new labels.

## The facts a machine reports

`t3_environment_read` returns, for this machine and each linked one:

- `hostResources`: CPU use, cores, total and free memory, measured by the server itself. A facts
  command does not print these.
- `placement`: the labels (the setting's, then the facts command's lines), `available` with a
  reason, running agents, free agent slots, the memory floor and free memory, and `factsAt`.

A machine is not available when it is drained ([machine drain](README.md#machine-drain-route-apiforkmachine-drain)),
when every agent slot is in use, when free memory is below the floor
(`agentSlots.minFreeMemoryMb`), when its facts command says no, or when its `placement` setting is
not valid there. One facts command answer serves every read for 15 seconds.

## The rules

Every rule fails closed on its own: a missing or strange fact refuses the machine, never lets it
through. A machine that passes all of them is ranked by upstream's load balancing (free memory,
CPU, weight); ties go to this machine.

| Rule | A machine is left out when                                                                                |
| ---- | --------------------------------------------------------------------------------------------------------- |
| H1   | there is no link to it, it did not answer, the link has expired, or Linked environments is off at one end |
| H2   | it sent no facts, facts that are not valid, or facts older than 15 seconds                                |
| H3   | its link's access is lower than the task's runtime mode                                                   |
| H4   | it says it is not available (slots, memory floor, its facts command)                                      |
| H5   | it has every label of a "never meet" group                                                                |
| H6   | it lacks a label the project's work needs                                                                 |
| H7   | it does not have exactly one checkout of the project's repository, or lacks the provider or model         |
| H8   | no agent slot is free, free memory is below its floor, or its CPU is at 95 % or more (one host: shared)   |
| H9   | the task was itself placed: a placed task's children run where it runs                                    |

The engine is `packages/shared/src/forkPlacement.ts`; the advice that calls it is
`apps/server/src/fork/placementAdvice.ts`.

## What placement does not protect against

Placement is a guard against mistakes, not against an agent that sets out to get around it. An
agent with a shell on a machine can edit that machine's settings file, point the facts command at
its own program, or start work there without `delegate_task`. What a linked machine says about
itself is taken as that machine's word. No T3 tool changes `placement` or `placementNeeds`: only a
person saves them, in Settings or in the settings file.

## Turn it off

Set the mode back to `Off`, or use the row's reset (it clears every placement field on that
machine). Labels and the facts command do nothing while every machine that sends work is off.
