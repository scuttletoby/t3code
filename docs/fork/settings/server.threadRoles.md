# `server.threadRoles`

Default: `{"assistant":null,"orchestrators":{}}`, which leaves the machine as upstream's. Decided in [#138](https://github.com/scuttletoby/t3code/issues/138).

Which threads hold a role, for the calm sidebar: the `assistant` thread (or `null`), and in
`orchestrators` one thread per project (project id to thread id). A role is a pointer in the
settings, not a tag on the thread, so a project has at most one orchestrator and the roles are a
setting the person changes ([#138](https://github.com/scuttletoby/t3code/issues/138)). The default,
no roles, changes nothing. The thread header shows a badge, Assistant or Orchestrator, on a thread
that holds a role now; the calm sidebar (`client.calmSidebarEnabled`) puts the orchestrators on top.
The MCP profile check reads `assistant`: that thread never gets more than the profile `assistant`
([assistant.md](../assistant.md)). Agents read the roles with the T3 tool `t3_thread_roles`, each
marked as in Settings ([assistant.md](../assistant.md#finding-the-orchestrators)); it changes nothing.
An agent cannot settle its own thread while that thread holds a role (assistant, project orchestrator, sub-orchestrator or gardener): `t3_thread_organize`'s
`settle` refuses it and says to leave the thread active
([#1222](https://github.com/scuttletoby/t3code/issues/1222)). The person settles a role thread as
any other, and an agent that settles another thread is not checked.

**Setting a role.** A thread's menu (the sidebar's and the thread title's) has **Role**: Make
project orchestrator, Replace (naming the thread that holds it now) when another thread does, and
Remove role, which clears every orchestrator pointer to that thread. A pick saves one pointer;
the menu has no Role for a sub-agent, side chat, delegated task or deleted thread, nor on a
connection without the right to change settings. The assistant is not set here: with
[`server.assistant`](server.assistant.md) on, T3 makes and keeps its thread, which has no Role entry,
and the server refuses a save that moves or clears `threadRoles.assistant`. A role the thread holds shows checked (and cannot
be picked again). An archived thread can be given a role from its menu, but the role is paused (no
role row, no badge) until the thread is unarchived. **Settings → Fork → Calm sidebar** lists the roles
of the selected environment, each marked when it gives no role now (missing, deleted, archived, a
sub-agent, or in another project; a missing or deleted thread by its id), with Remove for each.
The sidebar, this list and the assistant's `t3_thread_roles` read one rule
(`packages/contracts/src/threadRolesRule.ts`).

**Sub-orchestrators** ([#1533](https://github.com/scuttletoby/t3code/issues/1533)).
`subOrchestrators` (optional) maps a thread to the orchestrator it works under (thread id to
thread id), so one workstream's lead can sit under a project orchestrator. **Role → Make
sub-orchestrator** (under the project's orchestrator) saves it; Remove role clears it; making the
thread the orchestrator clears it in the same save. The server refuses one whose
orchestrator is no project's orchestrator, is of another project, or that is a project
orchestrator itself. A sub-orchestrator holds its role only while its orchestrator is the
orchestrator of its own project; a stale entry gives no role and can still be removed. The thread
header shows a Sub-orchestrator badge; the calm sidebar never lists it (also not when pinned): the
left side shows only the assistant and the project orchestrators, and the orchestrator's side panel
pins its sub-orchestrators on top of its Lineage list (below). Not done yet: Settings → Fork → Calm sidebar does not list sub-orchestrator entries,
and the mobile app keeps them under Other threads.

**The one link up** ([#2714](https://github.com/scuttletoby/t3code/issues/2714)). The mark is the
only link from a sub-orchestrator to its orchestrator (its thread is a top thread: no lineage parent).
Every reader takes it from here: the prompt index's walk (a question, step, secret or pairing card
shows in the orchestrator's thread), the guard approvals (a guard card of the sub-orchestrator or of
its children shows in the orchestrator's thread too, and in its own), the web's back link (header
breadcrumb, the timeline's parent row "Sub-orchestrator of" or "Gardener of", and the **Open parent**
button above the message box, [#3307](https://github.com/scuttletoby/t3code/issues/3307)), the Lineage pins and
`t3_thread_roles` (a `subOrchestrator` row with `orchestratorThreadId`). The back link and pins read
the resolved mark; the guard walk follows it only to an orchestrator thread that is there, not
deleted and not archived, so a stale mark leaves a card in the sub-orchestrator's own thread. An
existing thread is linked by Role → Make sub-orchestrator or `role_pass`; the mark is keyed by
thread id, so it outlives a handoff to a fresh session and a server restart.

**Pinned in the orchestrator's Lineage** ([#2098](https://github.com/scuttletoby/t3code/issues/2098)).
The orchestrator's side panel pins its gardener, then its sub-orchestrators (by title), on top of
its Lineage list: the same rows (provider logo,
title, run time while running, else Idle), then a small gap, then the usual list. They show while
idle too, and a pinned thread is not repeated in the list below. Only marks that hold now pin: a
thread deleted, archived or moved to another project, or whose orchestrator is no longer the
project's orchestrator, drops out of the pins (and back into the sidebar's list) until it is
marked again. The pins read only the saved roles, so they show with the calm sidebar off too; the
calm sidebar decides only the left side. An agent cannot settle or archive a sub-orchestrator or
the gardener (`orchestratorSettleGuard.ts`), so the gardener thread is reused run after run.
Code: `apps/web/src/components/fork/lineagePins/`.

**Gardener** ([#1548](https://github.com/scuttletoby/t3code/issues/1548)). `gardeners` (optional)
maps a project's gardener thread to its orchestrator (thread id to thread id), as
`subOrchestrators` does: the thread where the project's scheduled gardener relay runs. **Role →
Make gardener** (or Replace gardener, naming the thread that holds it now) saves it and clears the
old one in the same save; Remove role clears it; making the thread the orchestrator or a
sub-orchestrator clears it. The server refuses the same refusals as for a sub-orchestrator, and also
a second gardener under one orchestrator and a thread that is both a sub-orchestrator and a
gardener. The thread header shows a Gardener badge; the calm sidebar never lists it; the
orchestrator's side panel pins it on top of its Lineage list. Set up per project: pick the thread with
Make gardener and bind the project's scheduled relay to that thread
(deleting a thread deletes the scheduled tasks bound to it, so a gardener thread deleted by hand
needs a new thread, a new mark and a new binding).

**Mixed versions.** A server keeps any `threadRoles` key it does not know as written, so its saves
never drop a newer server's role. A server from before that (and before sub-orchestrators) cannot:
it ignores a `subOrchestrators` change (the pick reports success and changes nothing) and its next
roles save writes the file back without `subOrchestrators`. Its code cannot be changed after the
fact, so after going back to such a server, set the sub-orchestrators again.

**Assistant sender note.** A message an agent in the `assistant` thread sends to another thread
here (`t3_thread_send`, `delegate_task`, its own sub-agents) reaches that agent with "the user's
assistant (the agent in T3 thread ...) sent this message, not the user" in place of upstream's
"agent in T3 thread" note ([#879](https://github.com/scuttletoby/t3code/issues/879)). It follows the
same rule: an archived, deleted, missing or nested `assistant` thread gives upstream's note, and an
unarchive gives the assistant's back. The server follows the setting and that thread's archive,
unarchive and delete as they happen: for each pointer it reads where the thread's events stand, then
the thread, then streams the thread's events from that point, so a change between the read and the
start of the stream is not missed (at boot either). If it cannot read the thread, it gives
upstream's note until the thread's next event; if it cannot read where the events stand, until
`assistant` changes. If it loses the thread events, or the follow stops on an error, it gives
upstream's note until it restarts. A message from a linked machine never gets the assistant's note. The note is chosen when a message is turned into a prompt, not
stored with the message. So in a later handoff transcript, an old message is labelled by who holds
the role then: after `assistant` moves, the old assistant's earlier messages read as upstream's
note, and the new assistant's earlier messages read as the assistant's. Both notes say "not the
user", so no message gains the user's trust. Storing the note with each message would need a new
field in upstream's message record, so the fork leaves it.

Only the person can change it; agents cannot (the settings tool refuses it as person-only), with
one exception the owner chose ([#140](https://github.com/scuttletoby/t3code/issues/140)):

**Passing the orchestrator role on (`role_pass {threadId}`).** A project's orchestrator can pass its
own role to another top-level thread of its project without a click, for example to the thread
that replaces it. The T3 tool is in the `orchestration` group of MCP profiles. Only the thread the
pointer names may call it, and only while the calm sidebar would read that pointer as its role (the
thread is not archived, a sub-agent, a delegated task, or work a linked machine paired below full
access started: fenced link work never changes settings). The new thread must be a top-level, not
archived thread of the same project, not the assistant and not fenced link work. Afterwards the
caller holds no role. The save changes only that project's entry, and it is compare-and-set: inside
the settings writer's lock it is refused, with nothing written, unless the settings still name the
caller, neither thread is now the assistant, and both threads, read again, can still hold the role.
So a person who moved the role, picked the assistant or archived either thread a moment earlier
keeps their change. A repeat after a pass answers `already`. The caller's sub-orchestrators and
gardener move with the role, in the same save: each now works under the new orchestrator, and one
that can no longer hold a role (deleted, archived, moved) loses its mark; the thread the role goes
to loses its own mark.

**Marking threads (`role_pass {threadId, role}`)** ([#2098](https://github.com/scuttletoby/t3code/issues/2098)).
With `role` `subOrchestrator` or `gardener` the same orchestrator marks a top-level thread of its
project as working under it, as Role → Make sub-orchestrator or Make gardener does: one gardener per
orchestrator (a new one replaces the old), and a thread holds one mark. `none` clears the thread's
mark and does not read the thread, so a deleted thread's mark can be cleared. The same caller rules
and the same compare-and-set save as a pass apply: inside the writer's lock the save is refused,
with nothing written, unless the caller still holds the orchestrator role and the save changes only
that thread's mark (and the old gardener's). A repeat answers `already`.
The assistant role cannot be passed: it also sets the assistant's tool limits, which a pass would
lift from the old thread. Code: `apps/server/src/fork/threadRolePass.ts`.

A save
that sets a pointer anew is refused unless the thread exists and is not deleted, is a top-level
thread (not a sub-agent, a side chat or a task delegated from a linked machine) and, for an
orchestrator, belongs to the project its entry names. Where the server cannot read threads, such a
save is refused too, never let through. A pointer the save leaves as it was is not checked again,
so an old pointer to a thread deleted since blocks no other save; whoever reads the roles checks the
thread and treats a failing one as no role. An archived thread can take a role, but readers treat an
archived or deleted thread with a role as no role. An entry for a project removed since stays in the
file (no sweep clears it) until a save removes it; readers skip it.

A save changes the roles field by field: a left-out field keeps its value, `assistant: null`
removes the assistant, and each `orchestrators` entry is set or (`null`) removed on its own, so two
saves for different projects keep both. A save with a bad id is refused. The file is read leniently:
a missing or non-object value reads as no roles, a bad `assistant` as none, and a bad orchestrator
entry drops alone, so a hand edit never resets the other settings. A dropped entry is gone from the
file after the next save of any setting, since the save writes the settings as read.

```json
{
  "threadRoles": {
    "assistant": "<thread id>",
    "orchestrators": { "<project id>": "<thread id>" },
    "subOrchestrators": { "<thread id>": "<orchestrator thread id>" }
  }
}
```
