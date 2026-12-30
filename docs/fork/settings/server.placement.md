# `server.placement`

Default: `{"mode":"enforce"}`, which differs from upstream's. Decided in [#3249](https://github.com/scuttletoby/t3code/issues/3249).

What this machine has, and how it places delegated work on linked machines. Settings: the Fork page,
"Where delegated work runs"; a guide to setting it up: [placement.md](../placement.md). This machine's facts
read (`t3_environment_read`, below) reads `labels` and runs `factsCommand`; `advise` and `enforce`
are read too (below). Fields, each with its
default:

- `mode`: `enforce` on new installations. Choose `off` (an agent picks a machine as upstream's do), `advise` (the `delegate_task` reply
  says where the child would run; nothing is moved) or `enforce` (a worktree child is sent to the
  machine the rules pick; below). Either of the last two also lets a worktree child run on a
  linked machine the caller names, from the parent's pushed commit (below).
- `labels`: `[]`. What this machine has, as free words (`"gpu"`, `"ci-runner"`, `"owner-logins"`):
  each is one word of at most 64 characters, at most 64 labels. They are stored trimmed and
  lower-cased (`"GPU"` is `"gpu"`), a repeat dropped. There is no Unicode normalisation: `café`
  written with a combining accent and without one are two labels.
- `factsCommand`: `""`. Empty, or the absolute path of one program on this server's OS (`/…` on
  Linux and macOS; `C:\…` or `\\server\…` on Windows). It is a path, never a command line: a
  space is part of the path, and no shell runs it. A relative path or a control character is not
  valid; a save that sets another OS's path is refused, and placing reads one in the file as `off` (below).
  Exit 0 means free for work, and each line it prints is one more label (trimmed and lower-cased as
  for `labels`; a line that is not one label is skipped, at most 64); any other exit, a program that
  cannot start, or no answer within 5 seconds means not available, with the reason. The machine
  that runs it checks the path again on its own OS first and runs it with no arguments; on Windows
  only an `.exe` runs, since a `.cmd`, `.bat` or script needs a shell, and that holds for the file
  the server's lookup would start, not only the text. A Windows server whose PATHEXT has no `.EXE`
  refuses every `factsCommand`: its lookup would try `facts.exe` plus each PATHEXT ending, so a
  `facts.exe.CMD` planted after the check could run through a shell. A failed run's reason is the
  first line of its error output, else of its output. The runner is in the fork
  (`apps/server/src/fork/factsCommand.ts`); one run serves every facts read for 15 seconds (reads
  at the same time share it). Example programs for Linux, macOS and Windows:
  [fork-kit/placement-facts](../../../fork-kit/placement-facts/README.md).
- `never`: `[]`. Label groups that must not meet on one machine, such as
  `[["ci-runner", "owner-logins"]]`; each group has at least two different labels after
  lower-casing (`["GPU", "gpu"]` is one label, so not a group).
- `weights`: `{}`. Linked machine id (one word, no spaces) to `prefer`, `normal`, `less` or
  `manual` (upstream's load-balancing words); a machine without one is `normal`.

A value that is not valid (a bad field, a wrong type, a field this build does not know) reads as
`off`, with a warning in the log and the reason kept beside it for Settings to show; the rest of the
file still loads. The person's text is kept as written until the key is saved. A `factsCommand`
that is not a full path on this server's OS (a hand edit) is not converted by the load: Settings
shows it as written. Placing work reads `placement` only through the server's
`readPlacementForThisOs` (`apps/server/src/fork/placementRead.ts`), which reads it as `off`, kept
as written with the reason, each time; the machine that runs `factsCommand` checks the path again
before it runs it. A save that names only some fields keeps
the others; over a kept unreadable value only a save of every field is taken (it replaces the text),
and a partial one is refused ("placement is not valid; save the whole setting"), so it cannot drop a
`never` group. A newer build's field reads as `off` here and is kept through saves of other keys; a
save of `placement` on this build drops it. Only a person changes it: no agent tool can, and a
managed policy can lock it as a whole value (not one field inside it, as for `modelPolicy`).
"Person-only" means no T3 tool takes it; an agent with a shell can still edit the settings file or
call the settings RPC, as for `modelPolicy`.

`advise` (placement row P6, `apps/server/src/fork/placementAdvice.ts`): each new `delegate_task`
(not a retry) reads this machine's facts and, when Linked environments is on here and the call came
over MCP, each unexpired linked machine's facts, its checkouts of this project's repository and its
providers, each linked read within 8 seconds (a facts read there may take 6, for its slot gate's
status read) and all in parallel, beside this machine's own read. The placement rules then pick a
machine, and the reply's note says which one a worktree child would run on, why, the order, and
each machine left out with the rule it fails, named by its link's label. A machine whose read ran
out of time is marked slow or unreachable, not only "did not answer". Only a worktree child is
placed: a shared child (no isolation, or `shared`) gets no note and nothing is read for it, as it
works in this checkout. The pick is logged too. Nothing is
moved: the task runs where it would without placement. The advice never fails or holds the task: a slow lookup here (the link
store, this project's repository key: 2 seconds each) drops only its own part, so the advice still
comes; a read that fails, or advice that takes longer than 13 seconds in all, gives a note that
says so instead.

`enforce` (placement row P8, `apps/server/src/fork/placementEnforce.ts`): a `delegate_task` worktree
child whose call names no `target.environmentId` and no `target.projectId` goes to the machine the
same reads and rules as `advise` pick, counting only linked machines with a full-access link. It is
sent through upstream's own remote path, so the pushed-commit check below and the slot and pacing
gates of the machine there apply, and it runs there on the same driver and model. A parent commit
that is not pushed keeps it here. When the machine asked refuses with `slots_full` or
`usage_pacing_hold` (it started nothing), the next machine in the order is tried; any other failure
is returned as it is, because the launch there may have happened. Upstream runs the task here when
this machine ranks first, when no machine fits (this machine's own checks then decide), and when
the caller cannot send work to another machine (Linked environments off, no calling thread, no
orchestration capability, no full-access link). The reply's note says where it runs and why.

The pick is stored per call (the caller's session, the parent thread, the `clientRequestId`) in
`placement-picks.json` in the state folder before the task is sent. A retry is checked first, before
`mode`, Linked environments, the links and the model are read: it goes to the same machine, also
after a restart or a change of `mode` (to `off` too), and moves on only after one of those two
refusals. A pick of this machine never moves on: a retry stays here, and upstream's own checks
decide. A call with no stored pick is checked against its receipts here: one that already ran here
stays here, one recorded for a linked machine goes there again, and one recorded for a machine whose
record cannot be read is refused rather than started twice. A retry to a linked machine whose link
is no longer unexpired and full-access is refused, never sent elsewhere or run here. Picks older
than 7 days are dropped at the next write; a file this build cannot decode gives no picks and is
replaced at the next write. A file that is there but cannot be read is left as it is, and a call
whose receipts do not answer is refused (nothing sent; retry). When the pick of this machine
cannot be stored, the call is refused rather than run here (nothing has started; retry). Two tries
of one call at the same time run one after the other.

A worktree child on a linked machine (placement row P7, `apps/server/src/fork/placedWorktree.ts`).
While `mode` is `advise` or `enforce`, a `delegate_task` that names a `target.environmentId` and
asks for `isolation: "worktree"` runs there in a new worktree at the parent's commit, which
upstream refuses (and still refuses while `mode` is `off`). First this machine checks that the
commit is pushed to its primary remote (`origin`, else the first remote), because that is the
remote the machine there fetches from: it fetches the parent checkout's branch there (its
upstream's branch name, or the same name), never trusting a tracking ref it already has, and the
commit must be that branch's tip or behind it. Otherwise the call is refused with
`parent_not_pushed` and the reason: no branch (detached), no remote, the branch not on the remote
(also when it is pushed only to another remote: the reason names both), the remote not readable
now, or commits the remote lacks (a force-pushed branch that no longer holds the commit counts as
not pushed). The child's worktree starts at exactly the checked commit, not at the branch, so a
push after the check changes nothing for it. A force-push after the check does not move it
either: Git servers (GitHub among them) still serve a commit a force-push left unreachable until
they prune it, so the child starts at the commit that was checked; once it is pruned, the fetch
there fails and the launch is refused.

A retry with the same `clientRequestId` gets the first call's commit before anything is checked,
so a commit the parent made since, or a remote that cannot be read now, never refuses it. The
commit is recorded per key (the caller's session, the parent thread, the key) in
`placed-worktree-pins.json` in the state folder, before the launch is sent, and the first one
stands. A pin older than 7 days is not used (that retry is checked again, as a new call) and is
dropped at the next write, and a file this build cannot read gives no pins (the retry is checked
again too) and is replaced at the next write. The machine there replays the thread it started for
that key and makes no second worktree. The pin is read before `mode`: with placement turned off
since the first call, a retry with that key still sends the first launch, so the machine there
replays the task it started (and starts it, if the first launch never got there); only new keys
see `off`. A launch refused there keeps its pin as well, so its refusal says that a retry with
that key sends the same commit again, and that a new `clientRequestId` checks a newer one.

The machine there fetches that commit from its own checkout's primary remote first when it lacks
it, never from a URL the sender names. It does so only for a launch a linked machine sends (the
call's link, not a `delegatedFrom` an agent there could write into its own `t3_thread_launch`),
with a full commit id, and only while `placement.mode` is on there too; with it off, upstream's
base check decides alone. The fetch has 60 seconds and runs into a quarantine folder in the
checkout's Git folder, moved in only when it succeeds, so a fetch stopped part way leaves no
`tmp_pack_*` file, and it writes no `FETCH_HEAD` and no ref. A checkout there with no commit yet
(an unborn HEAD) is refused, since upstream's base check would let it fall back to the default
branch. If the fetch fails or is slow, the launch is refused with the commit and the remote named,
and the likely causes: that remote is not the one the parent pushed to, or its server does not
serve a commit by its id (Git protocol v0 serves only branch and tag tips, so a commit behind the
tip cannot be fetched). No thread is made. A machine there on an older build refuses it at its
base check (the commit is not found). Uncommitted edits are not copied, as for a worktree child
here. Each new child there gets a new branch name of its own. Nothing picks the machine yet: the
caller names it.

Threat notes for the rows that act on it (P4 and later). `placement` (and `factsCommand` with it)
is a guard against mistakes, not against an agent that sets out to get around it: an agent with a
shell on a machine can change that machine's `placement`, point `factsCommand` at its own program,
or start work there without `delegate_task`. `factsCommand` runs with the server's own rights, so
only a program the person put there belongs in it. What a linked machine reports about itself
(labels, `available`, the counts) is taken as that machine's word; a machine whose answer the
schemas refuse is refused, never read as busy or free.

```json
{
  "placement": { "mode": "advise", "labels": ["gpu"], "never": [["ci-runner", "owner-logins"]] }
}
```
