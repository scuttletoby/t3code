# `server.assistant`

Default: `{"enabled":true}`, which differs from upstream's. Decided in [#1556](https://github.com/scuttletoby/t3code/issues/1556).

With `enabled` on, T3 makes and keeps the assistant's thread itself (**Settings → Fork**, section
Assistant, shows which one and opens it): it picks the built-in MCP profile `assistant` for a thread
id, makes the thread "Assistant" in the Scratch project, and points `threadRoles.assistant` at it,
in that order, and makes it again if it is ever missing. While it is on, its face is in
the corner of every page (on the phone it is in the thread list), and it cannot be archived, deleted, settled or renamed, nor its pointer moved or
cleared (the server refuses each). Off: T3 makes nothing; a thread already named the
assistant stays as it is, as an ordinary thread. Only the person can change it. Anything but
`{"enabled": true}` in the file reads as off; a save with a bad value is refused. The thread
`threadRoles.assistant` names never gets more than the profile `assistant`, whatever its pick (a
managed policy that owns `mcpThreadProfiles` can drop the pick). More in
[assistant.md](../assistant.md).

`home` (fork [#1598](https://github.com/scuttletoby/t3code/issues/1598)): the environment id of the
one assistant's home; left out or `null`, none is named and the server keeps its own as before. A
server whose `home` names another environment keeps no assistant: its keeper archives the thread it
kept (never deletes it) and clears the pointer. The app names the always-on server here once it
is clear, on every server that names none; **Settings → Fork → Assistant home** sets it on all
servers by hand. A blank or bad value in the file reads as none named; a save with a blank one is
refused. See [assistant.md](../assistant.md#one-assistant-for-all-devices).

On the phone ([#879](https://github.com/scuttletoby/t3code/issues/879) item 18,
`apps/mobile/src/fork/assistantLook`), the thread holding `threadRoles.assistant` now is drawn as
texting, as the web's `client.assistantChatView` does (item 17): the assistant's replies and the text
it sent with `send_to_user` are bubbles on the left with a small face (a circle with two eyes, no
animation); your own messages keep upstream's bubbles on the right. A `send_to_user` bubble stays as
plain as upstream's row for it: no cite, copy or time line. Its switch is **Settings → Appearance →
Assistant chat view**, the web setting's name, and on by default as there. The phone has no client
settings file, so the switch is kept per device in the fork's own key-value store (expo-sqlite's
`kv-store`, its own database file), not in upstream's mobile preferences. Only the stored text
`false` is off: a phone that never set it, a value that could not be read or any other value reads
as on. Every other thread, and this thread with the switch off, is upstream's feed. A role pointer to
a missing, archived or child thread counts as no role (client-runtime's rule), and when the role
moves, the look moves with it, on the rows already drawn too. Three upstream files hold the seam
lines (pinned in `.github/fork-seams.json`): nine in `ThreadFeed.tsx` (the ninth puts the look in
the list's `extraData`, so a change redraws the drawn rows), `<ForkAssistantLookSection />` on the
Appearance page, and the redraw test's line in the mobile `vite.config.ts` (it needs the React
Compiler's react test project). The same switch also draws the assistant's row on the home list's calm view as a
card with a badge (item 15; see `client.calmSidebarEnabled`).
