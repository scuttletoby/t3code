# A message waits while its account is out of usage

Fork only ([#3116](https://github.com/scuttletoby/t3code/issues/3116)). A message a person sends to a
thread whose account is known to be out of usage for the model is not sent into the limit. It waits in
that thread's queue, and a note says which account is out, until when, and offers _Switch account_,
_Send anyway_ and _Cancel_. Nothing moves to another account without a click.

## When a message waits

Only when a current usage reading says the account is out of usage for that model and names the reset
(`spentUntil` in `fork/spentAccountHold.ts`, the same check automatic starts use). No reading, a failed
one, or one without a reset time never starts a wait: the message goes at once.

`/compact`, `/logout` and `/goal` commands do not wait. The first message of a new thread does not
either: it has no earlier turn to queue behind.

## When it goes

- Once, by itself, at the reset, or as soon as a reading shows the usage is back. If the reset moves,
  the wait moves with it.
- The wait is stored with the queued message (`usageHold` on its run), so it is still there after a
  restart. Until the first reading after a restart arrives, or when a reading fails, a wait that had
  begun goes on until the reset it was given.
- Several waiting messages keep their order, one turn each. Automatic messages and resumes on the same
  account let them go first for up to 30 seconds after the reset.
- A thread whose records cannot be read stops no other thread. It is tried again, at first after
  5 seconds and then less often, up to every 5 minutes.
- _Send anyway_ sends that one message. If the account refuses it, it waits again; the others kept
  waiting all along.
- _Switch account_ moves every message that waits for that account, unchanged, and the composer with
  them. It lists the accounts of the same provider that have the model and are not known to be out.
- Editing and removing work as for any queued message.

A paused queue stays paused: one a person held, or one held because the last turn failed for another
reason than the usage limit. _Resume_ or _Send now_ starts it.

## Older clients and data

An older client ignores the mark and shows an ordinary queued message. A message queued by an older
server has no mark: it follows the old rules until the thread's last turn is seen to have stopped on
the limit without a resume of its own; then it goes at the reset too.
