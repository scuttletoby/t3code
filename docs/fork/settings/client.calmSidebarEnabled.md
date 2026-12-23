# `client.calmSidebarEnabled`

Default: `false`, which leaves the machine as upstream's. Decided in [#139](https://github.com/scuttletoby/t3code/issues/139).

Turns on the calm sidebar on this device: the threads in `server.threadRoles` go to the top, and the
other top-level threads fold into one closed group with a count of those waiting for you
([#139](https://github.com/scuttletoby/t3code/issues/139)). Off (the default): upstream's sidebar.
It is a client setting, so each device chooses: calm on a phone, the full list on a desktop. A
client settings file without it reads as off. Switch it in **Settings → Fork → Calm sidebar**.

On the web, with it on:

- The orchestrators come first (after any unsent drafts), under the heading Orchestrator(s), drawn
  as ordinary rows (the assistant has no row: it is in the corner of every page,
  [assistant.md](../assistant.md#in-the-corner-of-every-page)): their menu, settle, snooze and pin work as anywhere, and
  so do the jump keys (numbered in the order drawn), shift-click ranges, the bulk-selection menu and
  swipes. A settled or snoozed role thread stays on top, and its menu offers Un-settle or Wake.
  A role row drags out to the composer as thread context, like any row (with the other selected
  rows when it is selected). It keeps its place on top, so it does not reorder and dropping it in
  the list does nothing; pin, settle or snooze it from its menu or a swipe.
  An archived or deleted one, a sub-agent or a thread moved to another project holds no role.
- With no orchestrator there is nothing to put on top, so the list stays as it is.
- **Other threads (N)** folds every other thread the list would show open (pinned, active,
  working). Its heading counts them and, when any waits for you (an approval, a question, a
  sub-agent's request or a guest message), shows "W waiting". A usage-limit stop is not counted: it
  clears without you. Whether the group is open is kept per device; it starts closed. The open
  thread is never folded away. Snoozed and settled threads stay in their own sections, which are
  already folded.
- No thread holds a role: the list stays as it is, with a hint at the top on how to make one.
- While a search runs, the calm view steps aside, so the search finds every thread.
- The project filter applies first: role rows outside it are not shown.

On the phone ([#878](https://github.com/scuttletoby/t3code/issues/878), `apps/mobile/src/fork/calmSidebar`)
the calm view has its own switch: **Settings → General → Calm view**. The phone has no client
settings file, so the switch is kept per device in the fork's own key-value store (expo-sqlite's
`kv-store`, its own database file), not in upstream's mobile preferences. Only the stored text
`true` is on: a phone that never set it, a value that could not be read or any other value reads as
off, and the group as closed. With it on, the home list shows:

- the role threads first (assistant, then orchestrators), drawn with the list's own row (the
  assistant's inside a card, below);
- **Other threads (N)** (or "Other threads in _project_ (N)" while a project is picked), with "W
  waiting" as on the web. Tapping it opens or folds the group; it starts closed;
- upstream's rows without the role threads and, while the group is closed, without the folded ones.
  Only the threads above upstream's shelves fold: the Working, Snoozed and Settled shelves stay as
  upstream draws them, with upstream's own "Show more" footer. The thread open in the side column is
  never folded. A role thread listed in an open shelf moves to the top and leaves that shelf's count
  (a shelf left with none loses its header), as the web puts role rows on top.

While **Settings → Appearance → Assistant chat view** is on (the assistant's texting look switch,
on by default), the assistant's row is drawn as a card ([#879](https://github.com/scuttletoby/t3code/issues/879)
item 15, `AssistantCard.tsx`): the assistant's small face and "Assistant" above upstream's own row,
which stays inside the card, so tap, swipe and the row menu work as on any row. The card carries a
badge when the assistant has something for you: **Waiting on you** for an approval, a question or a
guest message (the calm view's waiting rule), else **New reply** when its latest run finished after
you last opened the thread (upstream's unread rule; a run you stopped does not count). Opening the
thread clears it. With several environments connected, each environment's assistant row gets its
own card and badge. While a swipe archives or deletes the assistant's row, the card's frame and
header go with it, so no empty card stays behind; if the command fails the row and card come back.
Orchestrator rows stay plain rows. With the switch off, the assistant's row is a plain row too.

The same switch puts the card's badge on the phone's app icon ([#879](https://github.com/scuttletoby/t3code/issues/879)
item 15 part 2, `apps/mobile/src/fork/assistantIconBadge`): the icon shows **1** while the thread
holding the assistant role has a badge (Waiting on you or New reply, the card's own rule), and the
count goes away when it has none. It follows the assistant on every screen, not only Home, and does
not need the calm view. Over several connected servers it is 1 when any one's assistant has a badge.
It sets a count only while the switch is on, a thread holds the assistant role and notifications
may show a badge (iOS: badges allowed for the app; Android: notifications allowed, and the
launcher draws it if it draws counts); it checks the permission again when the app comes back to
the front. Otherwise it leaves the icon alone, except that it clears a count it set itself: turning
the switch off, the role going away or badges being turned off clears it. It never writes 0 over a
count it did not set (upstream's mobile code sets none today). Whether the icon shows a count it set
is kept in the fork's key-value store, so after a reload or a restart it still clears that count
and does not set it twice. Until the server list, each enabled server's settings and (for a server
that names an assistant) its threads have loaded, the count is not known and it changes nothing,
so a cold start, or a server that cannot be reached with nothing cached, keeps the count as it was;
once they load and no thread holds the role, it clears a count it set. On Android many launchers
ignore the app's own count or draw one from the posted notifications, and dismissing those can drop
the badge while this code still counts it as set; it is set again only when the count changes. One
import and one entry in upstream's app services in `App.tsx` hold the seam lines.

A search, or no thread holding a role, gives upstream's list. Off, the hook's list props are an empty
object, so the list is exactly upstream's. Two upstream files hold the seam lines (pinned in
`.github/fork-seams.json`): the hook call and its props spread in `HomeScreen.tsx`, and
`<ForkCalmHomeSettings />` on the General settings page. Upstream's keyboard jump shortcuts still
count upstream's order.

The phone sets roles in the same place, below the switch: **Thread roles** (one section per connected
machine that has the setting, with the machine's name when there are several). Each row is a role:
the assistant, then one orchestrator per project that is not archived (a scratch project gets none),
then any other pointer (an archived or unknown project), so it can be removed. A row names the
thread that holds it, or None, and the same mark as the web list when that thread cannot hold it now.
Tapping a row opens the threads that would hold the role (live, unarchived top-level threads; for an
orchestrator, of its project), newest first, at most 20, and Remove role when one holds it. A pick is
one settings save: it gives that role alone to the thread (its old holder loses it), and Remove
clears that one pointer. Without the right to change the machine's settings the rows only show. The
phone's thread rows have no Role menu entry, which would need new seam lines. The list rules
(`roleSlots`, `roleCandidates`, `setRolePatch`, and the web list's `roleListEntries`) live in
`@t3tools/client-runtime/state/thread-roles`, shared with the web Settings list.
