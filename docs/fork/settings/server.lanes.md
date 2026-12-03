# `server.lanes`

Default: `{"enabled":false}`, which leaves the machine as upstream's. Decided in [#1156](https://github.com/scuttletoby/t3code/issues/1156).

Lanes under a project's orchestrator
([#1156](https://github.com/scuttletoby/t3code/issues/1156)): the orchestrator stays the one thread
the person talks to, and each lane (a long-lived child thread) owns one kind of work, such as the
pull request queue, with its own workers. So far: the settings, the lane store and the lane tools
below.

- `enabled` (off): no lane can be switched on, whatever is defined.
- `definitions`: changes to the lanes that exist. The built-in lanes `pr-queue` (owns `pr`) and
  `issues` (owns `issue`) exist without a word here. An entry by name adds a lane or replaces a
  built-in one whole; `false` removes a built-in lane. The orchestrator only switches a defined lane
  on and off; it cannot make one. A name is lower-case words joined by `-` (`pr-queue`), at most 40
  characters. Each lane has a `description` (what it does, the start of its thread's brief), `owns`
  (the kinds of item it may claim, `pr` and/or `issue`: at least one, each once) and `driver`
  (`agent`, the default and for now the only one).

Only the person can change it. A save changes `enabled` and each lane on its own: a definition sets
it, `false` removes a built-in lane, and `null` drops the entry (a built-in lane is back as built),
so two saves for different lanes keep both. A save with a bad name or definition, or `false` for a
lane that is not built in, is refused. The file is read leniently: a value that is not an object, or
a `definitions` that is not an object, reads as the built-in lanes; anything but `"enabled": true`
as off; and a bad name or definition (another driver included) drops alone. A record that names a
lane no longer defined keeps the name; whatever acts on it treats the lane as unknown.

An item a lane claims is written `pr:<owner>/<repo>#<n>` or `issue:<owner>/<repo>#<n>`, owner and
repository in lower case (GitHub ignores case, so one item has one reference); `.` and `..` are
never an owner or repository.

**The lane store** (part 2) keeps each project's lanes in `<stateDir>/lanes/<projectId>.json`,
written whole and atomically after each change, one change at a time, so it survives a restart:

- **Registry:** each lane that ran, `running` or `stopped`, and the thread that acts for it now
  with its **generation**. A start or a replacement (a new thread for a lane whose thread died or
  was switched out) takes the next generation; a number is never used twice, so a replaced thread
  can no longer act for the lane: its steps are refused. Repeating a start or a replacement that
  already happened changes nothing, so a step half-done can be run again.
- **Claims:** one owner per item (`pr:owner/repo#12`, `issue:owner/repo#3`; owner and repository
  in any case are one item, kept lower-case), and only an item of a kind the lane `owns`. A second
  lane's claim is refused while the first lane runs. The claims of a lane whose thread died stay
  its own and move to its next thread. A claim of a lane stopped, no longer defined, or no longer
  owning that kind of item is stale: the next claim on the item takes it. Stopping a lane releases
  its claims.
- **Outbox:** escalations for the main orchestrator, kept until delivered and keyed by lane and
  trimmed id: the same lane's id twice is kept once while it waits (once delivered, the id is free
  again), and at 200 waiting a new one is refused (never dropped).
- **Notes:** short reports for the board; each lane keeps its last 50.

While `enabled` is off every step is refused and no lane file is read or written: claims on disk
wait unchanged until lanes are on again. A lane file that exists but cannot be read (not JSON,
another version, a broken entry) counts as unknown, not empty: every step for that project is
refused and the file is kept until it reads again. A file that cannot be written (disk,
permissions) refuses the step as `store-unwritable` and changes nothing. No step writes a file a
later read would refuse: text that could not be read back (empty, over 2000 characters, an item
that is not one) is refused, and every new state is checked before it is written. Lane and item
names are looked up as the file's own keys only, so a name like `constructor` finds nothing. Run
records name the lane a run worked for (a lane's thread, or one of its workers) in `lane`; for a
stopped lane, only runs that ended by its stop.

**The lane tools** (part 3), in the T3 tool group `lanes`, are listed and callable only while
`enabled` is on (off: hidden from `tools/list` and `tool_search`, refused when called). Each acts on
the calling thread's project, and each repeats safely:

- `lane_start`: switches a defined lane on with a thread of the project acting for it (usually a
  child the orchestrator started with `delegate_task`; a thread acts for at most one running lane,
  and never for a lane it starts itself), and returns its generation. That thread passes the lane
  and generation to `lane_claim` and `lane_release`; a thread that is not the lane's current one
  is refused.
- `lane_stop`: switches a lane off and releases its claims. The thread that started the lane stops
  it (another lane's thread or worker is refused with `not-starter`); once that thread is no longer
  a live thread of the project (deleted, or moved to another project), or none is recorded, any
  thread of the project stops it, so a lane never outlives everyone who may stop it.
- `lane_board`: every defined lane (`off` when it never ran, `undefined` when settings no longer
  define it) with its thread and generation, the claims (stale ones marked), the escalations
  waiting and each lane's last 3 notes, and who started each lane (`startedBy`). Settings that
  cannot be read: refused with `settings-unreadable` (not `lanes-off`), not a board of `undefined`
  lanes.

Rollback: the lane file keeps its version 1 with `startedBy` as an optional key. A server from
before it decodes the file and drops the key on its next write; that lane then has no starter
recorded, so any thread of the project may stop it (as before the key existed). Nothing is lost
or locked.

- `lane_claim`, `lane_release`: from the lane's thread, one owner per item, as the store above.

```json
{
  "lanes": {
    "enabled": true,
    "definitions": {
      "issues": false,
      "ops": { "description": "Keeps the machines and CI healthy.", "owns": ["issue"] }
    }
  }
}
```
