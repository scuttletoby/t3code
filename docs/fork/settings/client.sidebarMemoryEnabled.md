# `client.sidebarMemoryEnabled`

Default: `false`, which leaves the machine as upstream's. Decided in [#2167](https://github.com/scuttletoby/t3code/issues/2167).

Shows the sidebar's **Memory** section on this device: at the foot of the sidebar, one row per
machine switched on here, with the memory in use of its total and a bar, and with two or more
machines a **Total** row that sums the machines that answered (`Total (3 of 5)` when some did not).
A machine that is not connected says offline, one still on its first sample `…`, and one whose
server gives no sample (an older one) no answer; none of those count in the total. When one later ask
fails (a timeout), the row keeps the last good sample, without the pressure colour, and its tooltip
says so; a second failure in a row shows no answer. A
row's bar turns yellow or red when the machine reports memory pressure, as the thread's Machine
load card does.

Switch it by right-clicking the sidebar where no row has its own menu (an empty part, a heading or
the footer): the menu has one item, **Memory**, ticked while the section shows. Links, text fields
and selected text keep the browser's own menu, and menus or dialogs opened from the sidebar do not
show it. Touch screens, with
no right-click, use **Settings → Fork → Sidebar memory**. It is a client setting, so each device
chooses. A client settings file without it reads as off.

It reads upstream's live host sample (`server.getHostResources`, the query the Machine load card
reads): while the section is on, the sidebar is open (on a phone: the sidebar sheet is open) and the
window is visible, it asks each connected machine every 15 seconds. A machine whose Machine load
card is also open is asked once, not twice. It adds nothing on the server. Code: `apps/web/src/components/fork/sidebarMemory/`.
Two upstream files hold the seam lines: the section in `sidebar/SidebarChrome.tsx`'s footer and the
right-click handler on the sidebar in `AppSidebarLayout.tsx`.

It replaces the work panel's memory figure (`client.workPanelEnabled`, removed in
[#2167](https://github.com/scuttletoby/t3code/issues/2167)), which showed each machine's free
memory only in an orchestrator's side panel and no total.
