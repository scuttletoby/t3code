# `server.hostToolsOutsideInput`

Default: `{}`, which leaves the machine as upstream's. Decided in [#885](https://github.com/scuttletoby/t3code/issues/885).

Threads marked **outside input** ([#885](https://github.com/scuttletoby/t3code/issues/885), design
[host-tools.md](../host-tools.md) §4.3 rule 9): threads that mostly read outside text (outside
contributions, public issues, web research). Such a thread gets the host tools that only read
(`host_status`, `host_list`, `host_stat`, `host_read`, `host_search`, `host_observe`) and no tool that
writes or acts. No host tool exists yet, so nothing checks a call against it yet.

**In the thread menu:** right-click a thread in the sidebar → **Outside input** marks that one thread,
or removes its own mark (a one-thread save, as below). The click does what the item said as the menu
opened, even when the mark changed meanwhile. It sits after the MCP profile entry and shows
once a project may use host tools (Settings → Fork → Host tools) or any thread is marked. It is
checked while the thread counts as marked; a mark that comes from a thread above it, or from `"*"`,
is named there and can only be removed where it is set. Above an archived or deleted parent the menu
knows only that parent's own mark and the top thread's; for a mark between them it says "May be
marked above". Past the 500 marks it cannot add one. A
client that may not change settings only shows it.

**By a launcher:** an agent that starts a thread for outside work passes `outsideInput: true` to
`t3_thread_launch` or to a `create_threads` request. The new thread is marked before it is made,
whatever the launcher's own marks; when the mark cannot be saved (past the 500 marks, or a settings
file that cannot be written), the thread is not started. A retry of an accepted launch saves
nothing again. The field only adds a mark: removing one stays yours (here or in the thread menu). A
`t3_thread_launch` with `outsideInput` to another machine is refused (that machine reads its own
settings); `delegate_task` does not take the field yet.

The mark follows the threads a marked thread starts, at any depth:

- A `delegate_task` child and a `t3_thread_transfer` fork reach it through their parent.
- A thread started with `t3_thread_launch` or `create_threads`, or a fork of another thread, is
  marked itself before it is made, as the assistant's launches are marked. When that mark cannot
  be saved (past the 500 marks, or a settings file that cannot be written), the thread is not
  started: it would get the write tools.
- A start that cannot carry the mark is refused: a scheduled task whose runs start a new thread
  (bind it to the thread instead), and a thread, a scheduled task or a delegated task on another
  machine (that machine reads its own settings). With `"*"` set these are refused for every thread
  too: `*` does not reach another machine, and a task's runs would lose it with `*`.
- While any thread is marked, a thread with a thread above it the server cannot read at all (gone
  from the store, a repeat, past 64 deep) counts as marked: the marks above it cannot be checked.
  With no thread marked (the default `{}`), nothing is refused and nothing is marked.

When a thread is deleted, its children keep running. A deleted marked thread's mark moves to its
live children and forks first (through deleted ones, to the nearest live ones), in the same save
that removes its own mark; the deleted thread then counts as unmarked, and the check reads through
it to the threads above. This happens when it is deleted and, for threads already deleted, when the
server starts, so the 500 marks do not fill with gone threads. When that save is refused (past the
500 marks) or the store cannot be read, the marks stay as they are (the children still reach the
deleted thread's mark), the server logs it, and the next server start tries again. A mark for a
thread the server does not have is kept (a launch marks its thread before making it).

Not covered:

- What a marked thread asks an existing thread to do, running or idle: `t3_thread_send` (an idle
  thread starts a new turn), `t3_thread_transfer` `merge_back` (a marked thread's changes go into
  another thread's worktree), a change to a task bound to another thread.
- A mark set later does not reach back: threads a thread launched (`t3_thread_launch`,
  `create_threads`) and unbound scheduled tasks it made before it was marked stay unmarked, and so
  do threads started under `"*"` once `"*"` is removed (`*` is not carried). A `create_threads`
  retry of a creation already accepted sends its prompt into the existing thread, as it is.

A launcher that marks threads for outside work must refuse the launch when saving the mark fails,
never start the thread unmarked.

The value maps a thread id to `true`; `"*"` marks every thread. Only the person can change it. A
save changes one mark per thread: `true` marks it, `null` removes the mark, and a save for one thread
never touches another's mark, so two windows marking different threads keep both. A save that names
an id with spaces at the ends, a blank id, or a value other than `true` or `null` is refused, and so
is a save past 500 marks (remove old marks first; none is dropped to make room).

A value written another way in the file reads so that no thread loses its mark, with a warning: an
id with spaces at the ends is read trimmed, a mark whose value is not `true` (`false` included) reads
as marked, and a list of ids reads as those ids. A value that names no thread it can trust (`null`,
text, a number, a list with an item that is not text) reads as every thread. The next save writes
the marks it was read as, and a mark for the thread id `__proto__` is kept like any other.
`hostToolsAccess` checks it last, after the project: a write tool is refused (`outsideInput`) when
the call names no thread, the calling thread or one above it is marked, or (while any thread is
marked) a thread above it cannot be read.

```json
{
  "hostToolsOutsideInput": { "<thread id>": true }
}
```
