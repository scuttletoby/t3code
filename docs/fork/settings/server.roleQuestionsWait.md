# `server.roleQuestionsWait`

Default: `true`, which leaves the machine as upstream's. Decided in [#808](https://github.com/scuttletoby/t3code/issues/808).

Whether a question from the assistant or a project's orchestrator thread (the threads
[`threadRoles`](server.threadRoles.md) names) holds its turn until the owner answers
([#808](https://github.com/scuttletoby/t3code/issues/808)). On (the default), it waits, as upstream's
does. Off, the question is meant to be kept as an open owner question: the call returns "not answered
yet" at once, so the thread can carry on, and the owner's answer arrives later as a message in that
thread. Not wired yet: no provider reads this setting, so every question waits whatever it says.

Only the person can change it. Anything but `false` in the file reads as on; a save with a value that
is not `true` or `false` is refused.

Each kept question is one record, one file under the server's state folder (`owner-questions/`): one
per thread and tool call, so the same call seen again (a replay, a restart) finds the record it made
and never opens the question again. That replay is answered from the record whatever this setting or
the thread's role is now, so an answered or dismissed question is never asked again. The record is
written before the "not answered yet" reply, and a record that cannot be written leaves the call
waiting, so no question is lost. A record file that cannot be read is kept as it is and never
overwritten. Open records kept while this was off stay open, listed and answerable after it is set
back on.

A role thread shows its open kept questions as answer cards above its composer (this machine's
threads only): Answer sends the answers to the thread once, as a message from you queued after its
current turn, and Dismiss closes the question with no message. A question answered, dismissed or
withdrawn takes no answer and sends nothing, and the card says so. An answer the thread refused (it
was being moved, say) can be sent again.

```json
{ "roleQuestionsWait": false }
```
