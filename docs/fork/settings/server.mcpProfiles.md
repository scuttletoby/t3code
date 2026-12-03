# `server.mcpProfiles`

Default: `{}`, which leaves the machine as upstream's. Decided in [#145](https://github.com/scuttletoby/t3code/issues/145).

Named MCP profiles. A profile says which outside MCP servers (`servers`) and which groups of T3's
own tools (`t3Tools`) a thread gets; each is `"all"` or a list. Three profiles are built in: `all`
(everything, today's behaviour), `t3-only` (no outside servers, every T3 tool) and `assistant` (see
[assistant.md](../assistant.md): no outside servers or built-in tools, three T3 tool groups); a profile cannot
take their names, and one written in by hand makes that built-in refuse threads until it is removed
(a save may send `null` under a built-in name to remove it) or renamed.

A Claude thread applies the profile's `servers`: `[]` (and `t3-only`) starts Claude without any MCP
server of its own (its config files, plugins and claude.ai connectors), and a list keeps only the
servers it names, written as Claude lists them (`claude.ai Calendar`). T3's own tools stay. A Claude
thread whose profile cannot be applied does not start its turn and says why: a missing or broken
profile, a parent thread that cannot be read, a `settings.json` T3 cannot read (when only a
provider secret cannot be read, the profile comes from `settings.json` alone and the server log
says so; with no profile set there, the thread gets `all` as before), or a session that
still shows a server the profile leaves out, or does not list its servers within 5 minutes. A
managed Claude policy on the machine or `--mcp-config` in the Claude launch arguments can make
Claude load a server T3's list leaves out.

Every thread applies the profile's `t3Tools`, on any provider: T3's own MCP server judges each
request of the thread's MCP credential. A T3 tool outside the profile's groups is left out of
`tools/list`, left out of `tool_search`'s results, and refused when called, with a plain reason and
its fix (the call gets a JSON-RPC error: ask the owner to add the group to the profile, or to pick
a profile that has it). The server matches a call by the tool's exact name, and refuses a JSON-RPC
batch whole, so no other way reaches it. `request_secret`, `send_to_user` and `tool_search` stay in
every profile, and `[]` keeps only them. A tool in no group is refused by any profile but `all`,
and the refusal says that is a T3 bug to report (no setting fixes it); a test keeps every T3 tool
in exactly one group, and every group with a toolkit. The groups are fixed as each turn starts (as a Claude query opens, or as a turn
on another provider starts, also a resumed turn and a compaction): a running turn, and a message
sent into it, keep the set it started with, and a change applies from the thread's next turn. A
Claude thread whose groups changed starts a fresh Claude process for its next turn (resumed), so
Claude lists T3's tools again; that costs one prompt-cache miss. Another provider may keep the
list it read before: a tool it still shows is refused when called, and one newly kept is there the
next time it lists. The sets live in the server's memory, one per thread, not per credential (a
credential reused after a change gets the thread's new set from its next turn), at most 4096 of
them: past that, the thread that went longest without a turn loses its set, and its next request
works it out again from the settings as they are then, so a change made since applies to it within
its running turn (never wider than the settings). After a restart, or for a thread
whose session lists its tools before its first turn, the set is worked out from the settings at
the first request. A thread whose profile cannot be worked out (a missing or broken profile, a
parent that cannot be read, settings that cannot be read, a thread T3 cannot read because it was
deleted) keeps only the tools every profile keeps and is told why, never `all`. Such a refusal
worked out by a request (not by a turn) is reused for 5 seconds, so a list request reads the
settings once, and is never kept as the thread's set: once the read works, the next request gets
the real set. A delegated child
is cut down to its parent's groups like its servers, so it never gets more. Clients from outside
a thread (signed in with OAuth) have no profile.

Profiles are not a sandbox. Only requests that come from a thread are filtered: a request with no
thread (an OAuth client, the `t3 thread` CLI, a script run from a shell with the owner's access)
gets every T3 tool. So a profile limits what an agent is offered and may call as its thread, not
what an agent with a shell can reach. A thread that keeps the `orchestration` group can also ask a
wider thread to act for it (`t3_thread_send`).

A thread whose profile is narrower than `all` cannot start a top-level thread on this machine that
gets more than its own profile ([#681](https://github.com/scuttletoby/t3code/issues/681)).
`t3_thread_launch` and `create_threads` from it are refused, before any thread is made, when the new
thread's profile (its project's `mcpProfile`, else the server's; `create_threads` makes its thread in
the caller's own project) is not within the launcher's: a profile is within another when its servers
and T3 tools are a part of the other's. Both profiles come from one settings read. A launcher, or a
new thread, whose profile cannot be worked out (a project that names a profile no setting defines)
is refused, never taken as `all`. Each call is checked: a retry of a `t3_thread_launch` that was
accepted before is checked again, so it is refused when the profiles no longer allow it, though its
thread exists; a retry of an accepted `create_threads` call is left as it resolves, as its thread is
already made. `t3_thread_launch` with `scratch: true` makes the (empty) scratch project before the
check, so a refused launch can leave that project behind; it makes no thread. A launch on another
machine, and a new `schedule_task` there, are refused for such a thread too, as that machine gives
the thread its own profile; `delegate_task` carries the launcher's profile instead. That refusal is
made by the sending machine: a T3 from before this check sends a narrowed thread's launch to a
machine of this version unchecked, and there it arrives with no calling thread and gets that
machine's profile. Editing or running a scheduled task on another machine, and a fork there, are
covered below; a T3 from before those checks sends them unchecked too, and each arrives here with
no calling thread: a fork gets its project's profile cut to its source's, a change to a task is
recorded as saved from another machine, and a run now is checked against the task's record (both
below). A thread on `all`, and the owner's own client, launch as before.

The same rule holds for the other ways such a thread starts a thread on this machine
([#693](https://github.com/scuttletoby/t3code/issues/693)). `schedule_task` is refused when the
task's runs would start a new thread (not bound to the caller) whose profile in the task's project
is not within the caller's; a task bound to the caller runs in it and keeps its profile. A change
to a task whose runs start new threads (also one made before this check), and unbinding a task from
the caller, are refused the same way: delete the task, bind it to the caller
(`bindToCurrentThread: true`), or ask the owner. `run_scheduled_task_now` on such a task is refused
too. A retry of a `schedule_task` create that was accepted before is checked again, so it is
refused when the profiles no longer allow it, though the task exists. These refusals are checked
again by the scheduled task service on the task it reads as it saves, so a change another caller
makes in between is seen ([#699](https://github.com/scuttletoby/t3code/issues/699)). A change that
races the owner's move of the task's thread to another project (which moves the task with it) is
refused when the move lands before the service reads the task, so it cannot put the task back in its
old project without its thread; the task stays as the move left it, and is read and changed again
([#704](https://github.com/scuttletoby/t3code/issues/704)). A move that lands after that read, in
the short window before the row is written, is not seen: the task goes back to its old project and
keeps its thread (a bound task stays bound, so its runs get no wider). The app's own save is not
checked this way: the project the owner saves is the one they picked. A narrowed thread also
cannot change the prompt, project or thread of a task bound to another thread whose profile is not
within its own (that thread would run its words); reading, renaming, pausing it and changing its
schedule still work. The `schedule_task` handler checks that before the service is called, so a
refused change does not use up the webhook secretRef it carries.

Each save records who made it: the owner (the app, or an MCP client of this machine with no
thread), a thread here and its profile then, or another machine. Another machine does not say the
profile of its thread, so its save records none. The record is `scheduled-task-mcp-profiles.json` in
the server's state folder (the fork changes no database schema). A scheduled run,
`run_scheduled_task_now` or a webhook run that starts a new thread is refused when that thread would
get more than the recorded profile, for example after the owner widened the project's profile. It
is also refused when the task was saved from another machine, and when an agent made it and it has no
entry (saved before this record, or the file was lost or an older copy put back). The owner saves
the task once in the app to allow it; a task the owner made with no entry runs as before. A
webhook delivery that waited for an agent slot is checked again as it starts. If the task was saved
again while it waited, it is read again and checked on the task as saved
([#719](https://github.com/scuttletoby/t3code/issues/719)): a save the record allows runs it, once,
with the new prompt. A scheduled run or `run_scheduled_task_now` whose read a save overtook (a
short window as it starts) is refused, saying so; the next run uses the task as it is now. A
refused scheduled run is recorded as failed with the reason and moves on to its next time; a
one-time task then has no next time, so after the owner's save it is run now or given a new time
(the reason says so). A task whose row changed after its record (a save
stopped half-way) is refused until it is saved again, and a record file that cannot be read refuses
saves and runs that start a new thread until it is fixed or removed (the server log warns once while
it stays so, and again if it breaks again after a good read). Runs into a bound thread keep that
thread's profile and are not held up. That includes a task with `threadMode: "continue"` that has
no thread yet: its first run is checked, later runs go into the thread that run made, and if the
owner widens the project, that thread and those runs widen with it.
A change saved from another machine is not checked against the thread a task is bound to
here: a current sender refuses a narrowed thread's change first, but a T3 from before that check
forwards it. A thread bound while a save is being made (the task's first run binding the thread it
made, or another thread binding the task to itself) is kept by that save and not checked against
it ([#719](https://github.com/scuttletoby/t3code/issues/719)): the first run's thread gets the
project's profile the save was checked on, and a thread that binds the task to itself is one a
narrowed thread can already send words to: `schedule_task` and `t3_thread_send` are both in the
`orchestration` T3 tool group, so a profile that keeps one keeps the other, and a profile without
it can do neither.
An owner-made task that a narrowed thread changed runs as the owner's again if its entry is dropped
from the file, which takes owner-level access to the state folder. Entries of deleted tasks are
dropped at each start.
`t3_thread_transfer`'s fork is refused when the fork would get more than the caller's profile: a
fork gets its project's profile cut to its source's, so forking the caller itself always goes
through, and a fork of a thread whose parent cannot be read is refused. On
another machine, a fork, a change to a scheduled task and `run_scheduled_task_now` are refused for
such a thread, as a thread started there gets that machine's profile.

A Codex thread applies the profile's `servers` too. Codex runs one app-server for all of an
instance's threads, so T3 sets the servers per thread, as it sets its own `t3-code` entry: when it
loads a thread (starts, resumes or forks it), it asks that app-server which MCP servers are set up
for the thread's folder (Codex's `config.toml`, a project's `.codex/config.toml`, and servers added
by `-c mcp_servers…` in the Codex launch arguments) and gives that thread
`mcp_servers.<name>.enabled = false` for each one the profile leaves out, and `features.apps = false`
unless the profile names `codex_apps` (Codex's connectors server, which it adds with a ChatGPT
sign-in and which that list never shows). T3's own servers stay: the `t3-code` and
`t3-code-direct` entries T3 sends with the load. A server of the owner's own config that has one of
those names but that T3 did not send is switched off like any other. Other threads on the same
app-server keep their own sets. Codex's own sub-agents copy their parent's loaded config, these
settings included. Before each turn (and before a goal is set running) T3 reads the thread's live
servers from Codex and does not start the turn, saying why and how to go on (pick `all` for the
thread, or fix the profile), when one the profile leaves out is still switched on. Turns Codex
starts on its own (a goal's next turn, a sub-agent's turn) are checked as they start: one that
fails is stopped, the goal is paused, and the turn ends failed with the reason. A turn fails this
check when the profile was narrowed while Codex had the thread loaded (Codex reads a thread's
config only as it loads it, so the change counts once it loads the thread again: after it has been
idle a while, or after T3 restarts) and for a server a Codex plugin adds, which T3 cannot switch off
this way. A turn is also refused when the profile is missing or broken, Codex's servers cannot be listed, a server's name cannot be written as a config key, the
thread is not in T3's store (read 4 times over about 2 seconds first, as a thread T3 has just
made can reach the store a moment after Codex asks for it), or (once any thread on that app-server has a narrower profile) Codex
asks to load or run a thread T3 cannot match to one of its own. Codex answers the server list only
once the thread's servers have started, and T3 waits up to 30 seconds for each read: a kept server
slower to start than that refuses the turn, which can be sent again once it is up. When a resume is
refused (for example a read failed once), T3 does not move the thread to a fresh Codex session,
which would lose its history: the turn fails, and sending it again resumes the thread. A thread on
`all` sends Codex nothing extra, but T3 still works out its profile from the settings and the
thread store at each load and turn, so a thread missing from the store refuses there too. A turn already running when the profile is narrowed keeps its servers
until it ends. A Codex thread's T3 tool groups are cut on T3's own server, as on every provider
(above); each Codex turn fixes them as it starts, also one Codex starts on its own (a goal's next
turn). A sub-agent's turn, and a goal set while a turn may run, are checked but never fix the set:
the sub-agent uses its parent's T3 thread, and must not change the set of the parent's running
turn. While a goal's turn has its set fixed, T3's server holds that thread's requests, so the turn's
first T3 tool call already gets the new set. The hold covers only working out the T3 tool set: the
check of the thread's outside servers runs after it, so T3's own tools already carry the new set
while that check runs. A hold lasts 10 seconds at most from when the turn started (a list request
waits once, not once per tool); one still there then is dropped, and the thread keeps only the T3
tools every profile keeps, with a "try again" reason, until the late check or the thread's next
turn fixes its set. A hold is taken only by a check that runs, and released however it ends.

Codex is checked at each call too, where it lets T3 see one
([#814](https://github.com/scuttletoby/t3code/issues/814)). A request the app sends to one MCP
server of a thread (`mcpServer/tool/call`, `mcpServer/resource/read`, for MCP Apps) is refused when
the thread's profile leaves that server out, and an MCP server's elicitation (also Codex's
approval of an MCP tool call, when its approval policy asks for one) is declined then, with a
warning in the server log. `mcpServerStatus/list` is not refused: it only reads which servers are
on. Once any thread on an app-server has a narrower profile, those requests on a Codex thread T3
cannot match to one of its own are refused too. A Codex sub-agent T3 did not see spawned (for
example one from before an app-server restart) is matched by asking Codex for its parent, at its
resume and at its turn; a turn on a thread T3 still cannot match waits up to 5 seconds for the
spawn to show, then is stopped like a refused turn.

Edges of the Codex turn check. It runs as Codex reports the turn started, so a turn Codex starts on
its own can run briefly (a model step, possibly a call to an outside MCP server when no approval
is asked) before it is stopped; T3's own tools already get the turn's set. A turn that ends before
its check does is not stopped: its goal is still paused, without a message. Requests to T3's server
that come from no thread get every T3 tool, as above (a known limit, fork issue #918). A server a Codex plugin adds is not switched off: every turn is refused while it
is on. Switching it off through the plugin's own config key is not done, as a key Codex does not
accept can make it refuse to load the thread at all.

Only Claude and Codex threads apply a profile's outside servers. A thread on any other provider
would get every outside MCP server whatever its profile says (T3's own tool groups apply on every
provider, above). So its turn is not started when its profile leaves out any outside server
([#672](https://github.com/scuttletoby/t3code/issues/672)): the machine that
runs the turn checks the thread's profile as the turn starts (also a resumed turn, and a compaction,
which some providers run as a `/compact` prompt) and refuses it, saying why and how to go on (switch
the thread to a Claude or Codex instance, or pick `all`, or a profile whose servers are `"all"`, for
it). A profile whose `servers` is `"all"` and whose `t3Tools` is a list runs on every provider. That covers every way a thread gets there: a
thread switched to another provider (`t3_thread_configure`, or in the app), a thread made by
`t3_thread_launch` in a project whose profile is narrower, a task delegated on this machine (a child
gets its parent's profile, or `mcpSubagentProfile`), and a task another machine sent, also one from
a T3 from before carrying, which carries nothing and gets this machine's profile for its role. A
profile that cannot be worked out (a parent thread that cannot be read, settings that cannot be read
for a carried task) refuses the turn there too, as on Claude. The check is read again for each turn,
so a profile change, or a switch back to Claude, counts from the next turn. A thread whose profile
is `all` runs on any provider as before: the check changes only those three calls, and the session
reads as the provider keeps it (its status and capabilities stay live). One change for such a
thread: a turn on another provider refuses when the profile cannot be worked out (the cases above),
where it used to run, and the settings are read for each such turn. A delegation also refuses,
before anything is sent, a narrower profile to a Codex (or other non-Claude) instance on another
machine (see below), so the task is not made only to be refused there; that holds also for a
profile that only cuts T3 tools, as the other machine may run a T3 from before the T3 tool filter.

Each tool call is checked too: a call to an MCP server the profile leaves out (also one an agent
file declares, or one added while the session runs) is refused at the moment of the call: Claude
gets the reason as the call's result, and the turn goes on. That covers its tools, its resources
(a resource listing that names no server is refused, as it would list every server's), and a
`Skill` call naming `mcp__<server>__…`, the form of a skill an MCP server serves. Where Claude does
not name the server it calls, the tool name's prefix is matched, so a server named like
`docs__x`, or `my_docs` under a profile that names `my.docs`, passes. With the `all` profile
nothing is checked. A
profile change applies from the thread's next turn: a running turn, and a message sent into it,
keep the session it started with.

A task delegated to another machine carries its parent's profile along
([#532](https://github.com/scuttletoby/t3code/issues/532)), and that machine cuts the task's own
profile for its role (`mcpSubagentProfile`, else `mcpProfile`) down to it, as it cuts a child to
its parent: `t3-only` or `[]` stays as it is, two lists keep only the server names both name, and it
never gets more than that machine's own profile gives it. Server names are matched as written, so
the two machines should use the same names. An owner's pick for the task there (`mcpThreadProfiles`)
stands, as on one machine. A carried profile that machine cannot read (one from a newer T3 with a
field it does not know) refuses the task's turn rather than giving it more. So does a parent thread
that cannot be read there, whatever the settings: it may be such a task, so its sub-agents are
refused rather than given `all`, unless the owner picked a profile for that very thread. Agents do
not get the carried profile in any tool's input, but `t3_thread_read` on the task shows it.

A machine on a T3 from before this cannot apply a carried profile, so a thread whose profile is
narrower than `all` does not delegate to it: the call is refused before anything is sent there,
and says to update T3 on that machine. Before sending, the delegating machine asks the other at
`GET /api/fork/features` with that link's own token; the route answers only a linked machine's
token, never a browser, and any other caller gets a plain 404. Only `mcpProfileCarry: true` counts:
an older T3 answers that path with its app page, which reads as "cannot", and no answer in time
(the whole answer, its body too) refuses the task too. A redirect is not followed, and only a 200
answer counts. It asks again for each task, so an update or a downgrade there counts at once.
A machine whose owner set `mcpCarriedProfiles` to `refuse`, or whose settings cannot be read now,
answers `mcpProfileCarry: false`, so the call is refused the same way, before anything is sent, and
says that machine does not take such a task now. When the machine says it applies one, the
delegating machine then asks its `orchestrator_capabilities` (through the link, as any call there)
which driver the task's provider instance runs, and refuses the call unless it is Claude: an
instance it does not list, or no answer, refuses it too
([#661](https://github.com/scuttletoby/t3code/issues/661)). A call that names a driver
(`target.driverKind`) and no instance has that list asked once: upstream picks the instance there
from the list by that driver, and the check uses it. A call that names an instance is looked up in
the list as before, also with a driver named, so an instance that machine does not list is refused.
A thread with `all` delegates to any machine and any instance there, without asking. A task that
arrives from a machine on an older T3 carries nothing, so it gets this machine's profile for its
role as before, and the server log says so.

A profile may also say `"builtinTools": "none"` (optional; absent, or `"all"`, keeps the provider's
built-in tools as before). Such a thread gets no shell, file, web or other built-in tool, only MCP
tools (T3's own, and the outside servers its `servers` keeps): a base for an assistant that reads
the owner's data without changing files. Only Claude applies it: its query opens with no built-in
tool (`tools: []`, and every built-in Claude names in `disallowedTools`), and a call to any tool
that is not an MCP tool is refused at the call, with the reason. A thread whose profile changes to
it starts a fresh Claude process for its next turn, so a process that still has its tools is not
reused. Every other provider (Codex too) cannot run without its built-in tools, so a turn there is
not started and says why (switch the thread to a Claude instance, or pick another profile); Codex
also stops a turn it starts on its own for a goal, but only soon after that turn starts, so its first
tool calls may already run. A child keeps `none` from its parent (never more
than its parent), a delegated task carries it to the other machine, and a delegation refuses, before
sending, a non-Claude instance there, as for any profile narrower than `all`. A T3 from before this
field reads a profile or carried task with it as one it cannot read and refuses it, never giving it
the tools; a machine on such a T3 that takes delegated tasks accepts the task, then refuses its
turn, so a thread that does nothing is left there (never one with more tools). Any other value makes
the profile broken.

`builtinTools` removes only the provider's own tools. For a really tool-less (read-only) thread,
also give `t3Tools` a list of only the groups it needs (leave out `orchestration`, `playtest`,
`worktree`, `preview` and other groups that act: they can ask another thread to act, run build
steps, change worktrees or run page script), and `servers` a
list of read-only servers: an outside MCP server may wrap a shell or write files. Not a sandbox: a
Claude setting that turns hooks off, or launch arguments that add tools, can weaken it on a machine
the owner set up so.

```json
{ "mcpProfiles": { "lean": { "servers": [], "t3Tools": ["orchestration", "threads"] } } }
```

In the app: **Settings → Fork**, section Tool profiles. It lists the built-ins (read-only)
and each named profile, and adds, edits and deletes named ones: `servers` is all or a list of
names (the editor offers the names other profiles use and takes any other; no list of the
machine's servers reaches the app yet), `t3Tools` all or a list of groups, and a "No built-in tools" box sets `builtinTools: "none"`. `request_secret`,
`send_to_user` and `tool_search` always stay. A built-in name cannot be taken, and a profile that
the default, the sub-agent rule, a project or a thread pick names cannot be deleted: the panel
says which, and offers to clear the thread picks that name it; the server refuses such a delete
too, naming who uses the profile. An entry this version cannot read
(fields from a newer build) shows as broken and cannot be edited there, only deleted; one that
names T3 tool groups this version does not know shows as from a newer version, the same way. The
default profile and the sub-agent rule have the usual project-override control, and each thread's
pick (under Advanced) is listed by title, changed or cleared. Adding a pick saves nothing until a profile is
chosen next to the thread id; the panel says what the pick gives the thread, and when that is more
than the parent's cut-down set (a pick is never cut down to the parent's). A blank pick from a hand
edit shows as broken, as it is ignored, and can be cleared. Every save sends only the entries it changes (a pick
names one thread), so another profile or another thread's pick is never overwritten, and a change
applies from the thread's next message. A client without permission to change settings sees the
rows but cannot use them; the server refuses such a save anyway.

Only the person can change MCP profile settings; agents cannot.
