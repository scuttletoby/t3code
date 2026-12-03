# `client.assistantChatView`

Default: `true`, which leaves the machine as upstream's. Decided in [#879](https://github.com/scuttletoby/t3code/issues/879).

Draws the assistant's thread as texting on this device
([#879](https://github.com/scuttletoby/t3code/issues/879), item 17). In the thread that holds the
assistant role now (`threadRoles.assistant`, the calm sidebar's rule), the assistant's replies and
the text it sent with `send_to_user` are bubbles on the left with a small face (a circle with two
eyes, CSS only, no animation); your own messages keep upstream's bubbles on the right. The cards
the assistant shows sit in the same column beside the same face and keep their own frame: an
`html_render` visual, an MCP app, a proposed plan, and an open secret, link or feedback card. On a
wide window, where upstream runs a visual's lane wider than the chat column, the visual's face and
its start still line up with the bubbles; the lane keeps its extra width on the right. A
settled request's one-line note, tool rows and T3's own lifecycle rows stay upstream's. Every other
thread, and this thread with the setting off, is upstream's timeline: the timeline's viewport gets
`data-fork-look="assistant"` only then, and the look is one CSS file scoped to it
(`apps/web/src/components/fork/assistantLook/`), so no upstream row changes (three seam lines in
`MessagesTimeline.tsx`). When the role moves to another thread, the look moves with it; a thread
not loaded yet shows upstream's timeline until its shell arrives. On (the default): it changes
nothing until a thread holds the assistant role, which needs `server.assistant` (off). A client
settings file without it reads as on. Settings → Fork → Assistant chat view.
