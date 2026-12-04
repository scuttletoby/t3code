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
