# `server.piFolderLimit`

Default: `"anywhere"`, which leaves the machine as upstream's. Decided in [#3229](https://github.com/scuttletoby/t3code/issues/3229).

Whether Pi asks before it uses files outside the project. Only the person can change it. What each
choice does, and what it does not stop: [permission modes](../../user/permission-modes.md#pi-folder-limit)
and [Pi](../../user/providers-pi.md#folder-checks).

- `anywhere`: no folder check. Pi starts and asks as upstream's.
- `ask`: the file tools ask outside the project, and before they change a project file that something
  runs later. That list is in `packages/provider-pi/src/server/forkProtectedPaths.ts`. Before each change,
  `forkProtectedPlaces.ts` beside it also asks Git and the file system where these really are: the Git
  folders, hooks, every settings file Git reads or includes, and what a listed name or a link in it leads
  to. It also looks in the folders of the agent accounts that the settings name
  (`apps/server/src/fork/piAccountFolders.ts`). When that fails, the change asks. Pi starts with
  `--no-approve`, so project extensions stay off, also for slash-command lookups and helper texts. A
  session opened before the choice restarts before its next turn, resume, rewind or fork.
- `only`: Pi does not start. It needs an operating system sandbox T3 does not have.

T3 keeps the file `settings.json.pi-limit-3229` beside `settings.json` while any limit other than
`anywhere` is saved, here or for a project. It names those limits. It is written before the limit and
removed after `anywhere` is saved everywhere. On a machine where a limit was chosen, Pi therefore stops
when the settings file is missing, empty or damaged, and when the default it names is no longer in the
file. The message names the file and the repair. Until then the app shows the setting as Only the
project. When a project's own limit is gone, Pi stops in that project only and the message names it. An
answer for the default does not answer for the project.

A limit belongs to the real folder (`apps/server/src/fork/piFolderLimit.ts`), found by its file number, so
links, junctions, short names and another case are the same folder. Of all projects that have a folder, the
strictest limit counts for each of them. A deleted project's limit stays saved and is ignored until a
project gets its folder: added, moved there, or as a tracked folder. That project then takes the stricter of
the kept limit and its own or the default. `anywhere` is never taken over. A deleted folder that is gone is
known by its spelling only. While the saved limits cannot be read, no project gets a folder, and T3 does not
write a new settings file by itself over a missing one.

A wrong value of this key always stops Pi. A wrong value elsewhere in the file does not.

A T3 version from before this setting drops the key at its next save, as every top-level key it does not
know. After the next upgrade Pi stops once and asks for the limit again. So does a save that stopped
half-way. Choose the limit in Settings → Threads, or write `"anywhere"` or `"ask"` in the file.
