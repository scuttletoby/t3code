# `client.assistantChatView`

Default: `true`, which leaves the machine as upstream's. Decided in [#879](https://github.com/scuttletoby/t3code/issues/879).

Draws the assistant's thread as texting on this device
([#879](https://github.com/scuttletoby/t3code/issues/879), item 17). In the thread that holds the
assistant role now (`threadRoles.assistant`, the calm sidebar's rule), the assistant's replies and
the text it sent with `send_to_user` are bubbles on the left with a small face (the
assistant's white circle with two eyes); your own messages keep upstream's bubbles on the right. The cards
the assistant shows sit in the same column beside the same face and keep their own frame: an
`html_render` visual, an MCP app, a proposed plan, and an open secret, link or feedback card. On a
wide window, where upstream runs a visual's lane wider than the chat column, the visual's face and
its start still line up with the bubbles; the lane keeps its extra width on the right. A
settled request's one-line note, tool rows and T3's own lifecycle rows stay upstream's.
**Quick replies:** a reply that ends with a fence whose info string is `replies` (one short reply
per line, at most 6, each at most 120 characters; the assistant's rule tells it so) offers those
replies as buttons under its bubble, and the fence is not drawn. A press sends that reply as your
message when the composer is empty, else adds it to the end of your draft (a draft is never thrown
away). The buttons are off while a turn runs or the thread waits on an approval or a question, and
go once you have written in the thread after that reply. Without the look, the fence is a plain
code block. The panel in the corner of a thread ([assistant.md](../assistant.md)) is upstream's plain
chat in both cases, with the quick replies. Every other
thread, and this thread with the setting off, is upstream's timeline: the timeline's viewport gets
`data-fork-look="assistant"` only then, and the look is one CSS file scoped to it
(`apps/web/src/components/fork/assistantLook/`), so no upstream row changes (three seam lines in
`MessagesTimeline.tsx`). When the role moves to another thread, the look moves with it; a thread
not loaded yet shows upstream's timeline until its shell arrives. On (the default): it changes
nothing until a thread holds the assistant role, which needs `server.assistant` (off). A client
settings file without it reads as on. Settings → Fork → Assistant chat view.
