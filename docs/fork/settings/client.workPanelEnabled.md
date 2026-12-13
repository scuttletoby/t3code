# `client.workPanelEnabled`

Default: `true`, which differs from upstream's. Decided in [#1556](https://github.com/scuttletoby/t3code/issues/1556).

Turns on the fleet activity view on this device
([#1533](https://github.com/scuttletoby/t3code/issues/1533); trimmed to the fleet view and one
capacity line per machine in [#1572](https://github.com/scuttletoby/t3code/issues/1572)). In the side panel of a project
orchestrator or a sub-orchestrator ([`server.threadRoles`](server.threadRoles.md)), a Fleet
activity part takes the place of the lineage list (side chats stay; it follows the "lineage" item of
the side panel's menu). Other threads keep upstream's lineage list. Machine capacity therefore shows
only there: on an orchestrator's or sub-orchestrator's thread with the "lineage" item shown (the
earlier Work panel showed it on any thread while this setting was on). The part holds:

- One line of counts: sub-orchestrators, threads running and items queued.
- Each sub-orchestrator (opens with one click) and how many run under it.
- One line per online machine: its name, agent slots in use of those allowed (each machine's slot
  gate, as placement reads it on `t3_environment_read`; "2 agents" where the gate sets no limit)
  and the memory free (the host sampler), e.g. `home · 3/6 slots · 12 GB free`. A machine with work
  opens to its running threads, grouped by the orchestrator or sub-orchestrator they work under
  (the nearest one up a thread's parents or the thread that delegated it, on any machine), and the
  slot filler's items queued for them that have not started, each with the filler's own reason it
  waits. A part with no current answer says unknown (hover for why): a machine that does not
  answer (also after an earlier answer), answers more than three minutes late, or runs a version
  without the capacity read.
- One line per offline machine (`laptop · offline`): one switched off on this device or known
  unreachable (its link is down, reconnecting or failing), as the lineage row's offline mark reads
  it. A machine switched on and still on its first connect (page load) is not offline: it reads as
  online with its capacity unknown until it answers. Each comes with the open thread's tasks delegated there
  that have not finished, each with its provider icon from the task record
  ([#1599](https://github.com/scuttletoby/t3code/issues/1599)): a stuck child stays visible while
  its machine cannot be read.
- In an orchestrator's panel, its project's gardener thread
  ([#1548](https://github.com/scuttletoby/t3code/issues/1548)) as its own row: the thread (one click
  opens it), the gardener project's name, its last run's result (ok, the number of findings, or
  failed with why) and age, and a link to the report issue once that run's report is written. The
  capacity read sends each gardener project of that machine (the machine file's `gardener` section
  and each project's `state.json`, fork-kit/gardener); the row takes the project whose `thread` key
  names the gardener thread. Failed: the state file cannot be read or does not say whether the
  report issue was written, the report issue was not written yet (a failed write with tries left) or
  not at all (the gardener gave up after its tries), or no run for over two days. While the run
  writes its report issue the row shows the run's result without a link. It only reads; the
  gardener runs as before.

Every machine the device knows is asked with one `fork.workPanel` read (without a thread), once a
minute while the view shows; a machine that is not connected is not asked. The queue comes with
it: the server reads the slot filler's config (`$SLOT_FILLER_CONFIG`, else
`~/.config/slot-filler/config.json`), its `queueDir` and `backlogDir` items and
`stateDir/notes.json` (fork-kit/slot-filler); a machine without that config sends no queue. It only
reads. A linked item file is read as what it points to, as the filler does. Each read takes at most
500 item files per folder (by name), skips an item file over 64 KB and a `notes.json` over 1 MB; the
machine's row then says what was left out, as it does for items past the list's 100. A
sub-orchestrator's panel shows only what works under it.

The server still answers `fork.workPanel` with a thread (its pull requests' CI, read from GitHub at
most once a minute) for clients of older versions; this version's panel no longer asks it.

Off: upstream's side panel. A client settings file without it reads as off.
