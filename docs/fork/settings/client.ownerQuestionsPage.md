# `client.ownerQuestionsPage`

Default: `true`, which differs from upstream's. Decided in [#828](https://github.com/scuttletoby/t3code/issues/828).

On (the default, the owner's decision in [#828](https://github.com/scuttletoby/t3code/issues/828)):
the Issues entry opens **Waiting on you**, the open owner questions of every project on every
connected server, and under **Needs you on a machine** each enabled, installed provider a connected
machine reports as signed out (with a button to its provider settings; a machine not connected now
is named as not read), instead of upstream's Issues page. Off: upstream's page. It changes which page the
Issues entry opens, nothing else; upstream's page files stay as they are (one seam in
`apps/web/src/routes/_chat.issues.tsx`). A client setting, so each device chooses; a client settings
file without it reads as on. Settings → Fork → Issues page.

The page also lists the T3 updates that wait on the owner
([#808](https://github.com/scuttletoby/t3code/issues/808) row 7): each connected machine whose
server is behind this app (upstream's version mismatch rule), whose update is running, or whose last
update failed while the server is still not on that version. Each row has the step and upstream's
own button: **Update** (or **Retry**) when the machine updates itself, the copy-the-command button
when it cannot. The rows stay until the versions match, also after upstream's banner was dismissed.
A machine not connected now lists nothing, as its last version may be stale.

The page also lists, under **Pairing that needs you**
([#808](https://github.com/scuttletoby/t3code/issues/808) row 7, part 3), the pairing steps that
wait on you: a saved machine where this device waits for approval (with where to approve it and the
code, as the connection status gives them), and a machine link that expired or ends within 5 days
(the same rule as Settings → Connections: link it again with a new pairing code from the linked
machine). Each row has a **Connections** button. The links come from each connected machine's link
list, asked once when the page opens; a link that is only unreachable or failing is not listed, since
no pairing step fixes it, and a machine whose list could not be read is named. No server change.

The page also lists **Needs you at a machine**: steps only a person at that machine can take, such
as an operating system's permission or password dialog, or a sign-in that opens only in that
machine's own window ([#808](https://github.com/scuttletoby/t3code/issues/808) row 7, part 4). An
agent records one with the T3 tool `needs_you_step` (the exact step and why; at most 5 open per
thread and 20 per machine, the same open step from the same thread once). The tool's description is
also the agents' guidance: avoid what makes the machine's OS ask a person, and use `request_secret`
for a password or token. The tool does not wait: the agent checks the step later by its id, or
withdraws it. Each row opens the thread that recorded it and has **Mark step done**; a step is settled once (done or withdrawn, whichever comes
first), and a settled step is kept a week so its thread can still read that it was done. Every MCP
profile keeps the tool, as `request_secret`. The steps live in `needs-you-steps.json` in the
server's state folder; a file that cannot be read is named on the page, never shown as nothing
waiting, and new steps are refused until it is fixed or removed. A Done the server could not write
shows "Done was not saved" and the row stays. The step, why and id are at most 4000 characters each
in the tool's input (what is stored is folded to one line of at most 300). The count line counts the
sign-ins and the steps together, and Refresh reads the steps again too. The page reads the machine
this app talks to (`GET /api/fork/needs-you-steps`, Done is `POST /api/fork/needs-you-steps/done`);
steps recorded on its linked machines are not listed yet.
