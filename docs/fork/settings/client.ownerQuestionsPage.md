# `client.ownerQuestionsPage`

Default: `true`, which differs from upstream's. Decided in [#828](https://github.com/scuttletoby/t3code/issues/828).

On (the default, the owner's decision in [#828](https://github.com/scuttletoby/t3code/issues/828)):
the Issues entry opens **Waiting on you** instead of upstream's Issues page. Off: upstream's page. It
changes which page the Issues entry opens, nothing else; upstream's page files stay as they are (one
seam in `apps/web/src/routes/_chat.issues.tsx`). A client setting, so each device chooses; a client
settings file without it reads as on. Settings → Fork → Issues page.

## The list

Everything that needs you, from every connected machine, is a row in one list
([#3290](https://github.com/scuttletoby/t3code/issues/3290)). A row says what to do, its project,
since when it waits and what happens until then, and has one button.

- **Needs your thought** comes first. An orange icon marks a row that stops work now; those are on top.
  Then the longest waiting comes first. A row whose start nobody saw has no time and comes last.
- **Quick yes** holds the open owner questions one yes settles: the issue says `Quick yes: yes`, has a
  clear recommendation, and was written by the account this server signs in with or marked as a
  question by a person ([how to write one](../owner-questions.md)).

| Row                               | When it is listed                                                                 |
| --------------------------------- | --------------------------------------------------------------------------------- |
| An owner question                 | an open question of any project on a connected server, with its recommendation    |
| A question or request in a thread | a chat waits for an answer, an approval, a secret or a pairing code               |
| A command an agent guard refused  | until you approve it once or decline it; **Review** shows the whole command first |
| A step only a person can take     | an agent asked for it with `needs_you_step`                                       |
| A sign-in                         | an enabled, installed provider is signed out on a connected machine               |
| A machine link                    | it expired or ends within 5 days; link it again with a new pairing code           |
| This device, on another machine   | a saved machine waits for you to approve this device; the code is in the row      |
| A T3 Code update                  | a connected server is behind this app, or its update failed or is running         |

**Answer** opens a box with the recommendation filled in. **Accept all** first shows the exact answer
to each Quick yes question, and each can be unticked. Then it posts them one after the other. Just
before each one the issue is read again: a question that was answered, closed or changed gets
nothing. What was posted leaves the list. What was not stays, with the reason. You can stop
half-way and start again; nothing is posted twice.

**Check again** on a question means the daily check
([waiting-list](../../../fork-kit/gardener/README.md)) found that something it names changed after it
was asked. Such a question is never in Quick yes. The marks come from a machine whose check has
`stateDir` set.

"Some requests couldn't be checked" means a machine, a project or an answer could not be read; the
lines below it say which. The page then never says that nothing waits. A machine with an older T3
Code sends no project and waiting time for some rows, and they are left out.

**Waiting on you** in the sidebar has the number of rows on the page, and is hidden when there are
none. It includes requests you put aside in a chat.

## Requests in a chat

A chat shows its own requests and those of helpers it started directly. Open a step to see why it
is needed. **Not now** puts it aside in this chat on this device. A changed step appears again.
**Done** tells the agent you completed it. A step disappears when done or withdrawn, or when
its chat is archived or deleted. Stopping a run or restarting the server keeps open steps visible.
A step belongs to a chat, so cancelling a helper task alone does not settle it. Supervisor alerts
stay out of the list.

Agents use `needs_you_step` for actions only a person can take. The title (`step`) can have up
to 80 characters and the reason (`why`) up to 300. An HTTPS `link` opens with a button and
`code` holds a command or sign-in code to copy. Use `request_secret` for passwords and tokens.
An agent can check a step by id or withdraw it. The limit is five open steps per thread and
twenty per machine. The server keeps settled steps for a week. If it cannot read
`needs-you-steps.json`, the page reports the problem and the server refuses new steps.
