# `server.orchestratorState`

Default: `{"sources":[]}`, which leaves the machine as upstream's. Decided in [#851](https://github.com/scuttletoby/t3code/issues/851).

Extra parts of a thread's state, from commands. T3 itself knows a thread's children, waits,
scheduled tasks and pull requests (`state_now`, part 1 of the [handoff](../handoff.md#the-message)
message). What waits elsewhere, such as the slot filler's queue, is not in T3. A source is a
command that prints it; its output goes under the source's name at the end of `state_now` and of
part 1, so no file has to be kept by hand.

- `sources`: at most 8, each `{"name": "<heading>", "command": ["<program>", "<argument>", ...]}`,
  names once each. A name is one line.
- How it runs: as the handoff's `command` does (no shell, the thread's project folder, a short list
  of the server's environment plus `T3CODE_THREAD_ID` and `T3CODE_PROJECT_ID`, stdin closed, a 32
  KB output cap), with a 10-second limit. All sources run at once.
- Each read runs every source again: a command must only read and be safe to run at any time.
- A source that exits non-zero, prints nothing, prints too much or runs past 10 seconds is one line,
  `<name>: failed (<reason>).`, and the others still show. Settings that cannot be read are one
  line, `State sources: unread; ...`.
- A value the file cannot read (a bad source, a name twice, a field this build does not know) reads
  as no sources, with a warning; a save of one is refused.

Set in `settings.json` (read at each read, no restart), for example the slot filler's items for
the reading thread:

```json
"orchestratorState": {
  "sources": [{ "name": "Slot filler", "command": ["slot-filler", "status", "--parent"] }]
}
```

`slot-filler status --parent` with no thread id reads `T3CODE_THREAD_ID`
([fork-kit/slot-filler](../../../fork-kit/slot-filler/README.md)). The program must be on the
server's `PATH`, or named by its full path.
