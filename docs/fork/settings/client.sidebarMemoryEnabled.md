# `client.sidebarMemoryEnabled`

Default: `false`, which leaves the machine as upstream's. Decided in [#2167](https://github.com/scuttletoby/t3code/issues/2167).

Shows the sidebar's **Memory** section on this device: at the foot of the sidebar, one row per
machine switched on here, with the memory in use of its total and a bar, and with two or more
machines a **Total** row that sums the machines that answered (its tooltip says when some did not).
A machine that is not connected says offline, one still on its first sample `…`, and one whose
server gives no sample (an older one, or a timeout) no answer; none of those count in the total. A
row's bar turns yellow or red when the machine reports memory pressure, as the thread's Machine
load card does.

Switch it by right-clicking the sidebar where no row has its own menu (an empty part, a heading or
the footer): the menu has one item, **Memory**, ticked while the section shows. Touch screens, with
no right-click, use **Settings → Fork → Sidebar memory**. It is a client setting, so each device
chooses. A client settings file without it reads as off.

It reads upstream's live host sample (`server.getHostResources`, every 15 seconds, the query the
Machine load card reads), only while the section shows and the window is visible, so it adds no
polling of its own and nothing on the server. Code: `apps/web/src/components/fork/sidebarMemory/`.
Two upstream files hold the seam lines: the section in `sidebar/SidebarChrome.tsx`'s footer and the
right-click handler on the sidebar in `AppSidebarLayout.tsx`.

It replaces the work panel's memory figure (`client.workPanelEnabled`, removed in
[#2167](https://github.com/scuttletoby/t3code/issues/2167)), which showed each machine's free
memory only in an orchestrator's side panel and no total.
