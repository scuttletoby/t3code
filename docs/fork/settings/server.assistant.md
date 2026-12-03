# `server.assistant`

Default: `{"enabled":false}`, which leaves the machine as upstream's. Decided in [#879](https://github.com/scuttletoby/t3code/issues/879).

With `enabled` on, T3 makes and keeps the assistant's thread itself (**Settings → Fork**, section
Assistant, shows which one and opens it): it picks the built-in MCP profile `assistant` for a thread
id, makes the thread "Assistant" in the Scratch project, and points `threadRoles.assistant` at it,
in that order, and makes it again if it is ever missing. While it is on, that thread sits at the top
of the sidebar, and it cannot be archived, deleted, settled or renamed, nor its pointer moved or
cleared (the server refuses each). Off (the default): T3 makes nothing; a thread already named the
assistant stays as it is, as an ordinary thread. Only the person can change it. Anything but
`{"enabled": true}` in the file reads as off; a save with a bad value is refused. The thread
`threadRoles.assistant` names never gets more than the profile `assistant`, whatever its pick (a
managed policy that owns `mcpThreadProfiles` can drop the pick). More in
[assistant.md](../assistant.md).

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
moves, the look moves with it. A change (the switch flipped, or the role moved onto or off the open
thread) shows when the thread is opened again: rows already drawn keep the look they had, and while
you scroll an open thread new rows can show the new look beside old ones. Two upstream files hold the seam lines (pinned in
`.github/fork-seams.json`): eight in `ThreadFeed.tsx` and `<ForkAssistantLookSection />` on the
Appearance page. The same switch also draws the assistant's row on the home list's calm view as a
card with a badge (item 15; see `client.calmSidebarEnabled`).
