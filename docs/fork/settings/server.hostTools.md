# `server.hostTools`

Default: `{"computers":{},"projects":[]}`, which leaves the machine as upstream's. Decided in [#885](https://github.com/scuttletoby/t3code/issues/885).

Host tools on the agent machine ([#885](https://github.com/scuttletoby/t3code/issues/885), design
[host-tools.md](../host-tools.md) §4.3 rule 9): the two convenience switches that say whether an agent
here may use host tools on a linked computer. They never hold the policy: the reach map, the secret
patterns and the ask answers live on the computer itself, and its own pause, wind-down and kill
switch win over these. The read tools (`host_read`, `host_stat`, `host_list`) read it: they are
listed only to a thread whose project it allows, and a call goes to a computer only while
`hostToolsAccess` says yes.

**Settings → Fork → Host tools** edits it, one machine at a time (each has its own links and
projects; with several selected it asks for one, and a project screen does not show it). It lists the
machine's linked computers with **On**, **Off** or **Off until…** (a time on this device's clock,
saved as an ISO time; a time not ahead, or one the day does not have, is refused), then any entry for
a computer no longer linked, with **Remove**. While the machine's links load, or after they failed
to load (shown with **Retry**), no computer is listed, so no entry reads as unlinked and none can be
removed by mistake. An **Off until** time that has passed reads as on, as calls find it ("On again
since …"); the entry stays as written until that computer is changed. Below, a switch per project on
that machine; a listed id the machine does not know stays listed. Switching a computer on removes its
entry. A value the file cannot read is shown with its text and the switches are hidden: **Reset**
replaces it with the default.

Each change saves the whole value, built from this device's copy, so in Stage 1 two tabs or two
devices editing at once are last-save-wins: a save from a copy that is behind (another device just
switched a computer off) puts back that copy's switches.

- `computers`: per linked computer, by its environment id: `"on"`, `"off"`, or
  `{"offUntil": "<time>"}` (an ISO time with a zone, such as `2026-12-01T08:00:00Z`). A computer
  with no entry is on; from its `offUntil` time on, it is on again.
- `projects`: the projects that may use host tools, by id, each once. A project not listed may not
  (new projects are off), and a call from no project is refused.

Only the person can change it, and a save replaces the value whole: it must name both fields, and a
bad time or id, a day the month does not have (`2027-02-31`), a computer id with spaces at the ends
(which would merge with another entry), a project listed twice or an unknown key is refused. A bad
value in the file (a hand edit, an unknown key or a bad entry included) reads as every computer off
and no project allowed,
with a warning; the text is kept as written until the key is saved. `hostToolsAccess` in
`packages/contracts/src/forkHostTools.ts` answers one call: a `now` that is not a finite time first,
then a bad setting, then the computer, then the project.

```json
{
  "hostTools": {
    "computers": { "<environment id>": { "offUntil": "2026-12-01T08:00:00Z" } },
    "projects": ["<project id>"]
  }
}
```

## The computer's read policy

The computer keeps its own policy in `host-tools/read-policy.json` in its T3 state folder
(`userdata`), written by a person at that computer. No T3 setting and no host tool changes it, so a
read-only link cannot. It is not guarded against anything else that runs as you there: a linked machine
with full access can start an agent on the computer, and that agent can write the file. Until the
guard service (design §3) owns it, give full access only to machines you trust with the whole computer.

Without that file, or with one that cannot be used, host tools are off on that computer, whatever this
setting says. That includes a file that holds no policy object (`null`, `false`, `[]`, a bare string)
and one that allows no folder (`{}`, `reach` and `granted` both empty, or only folders that do not
exist, such as a typing mistake): an empty policy would still read most of the computer, so it is never
assumed.

```json
{ "reach": ["/home/me/Documents"], "granted": [], "extraSecretPatterns": [] }
```

- `reach` (required): your data folders (design §4.3 rule 1). Outside them, your profile's config areas
  and other users' profiles need the owner's ask (a later part); any other file that is not a secret can
  still be read. Secrets are never read anywhere.
- `granted`: areas the ask opened; `extraSecretPatterns`: patterns added to the built-in ones.
- Each path is absolute on that computer; an unknown key, a relative path or a pattern that does not
  compile turns host tools off there, with the reason in the refusal. So does a field that is `null`.
- T3's own folders there (its home folder with the state folder in it, wherever it is, and `~/.t3`) are
  refused like a secret, whatever `reach` and `granted` say: they hold the signing key, the sessions, the
  settings and this file. If only the database is a link to another folder, the files SQLite keeps beside
  the real one are refused too. Project worktrees T3 keeps in that home are refused with it.

The policy is one for every linked machine; it cannot name a link yet. Each call the computer answers
under its policy is two lines in its activity log, `host-tools/activity.jsonl` in its state folder: one
before the read (the tool, the path, the link, and the linked machine's thread as that machine names it)
and one after (the answer, the real path, the bytes or entries; never the content). Each line holds the
hash of the line before (`prev`), also across a rotated file (`.1` is the newest of four kept, each up to
8 MB), so a cut or an edit shows. A line that cannot be written refuses the call, also after the read:
no call runs unlogged. A start line with no end line is a call that stopped half-way; a half-written last
line is ended, and the next line says `afterHalfLine`. Host tools cannot read the log (it is in T3's own
folder).

The computer reads the file on every call, so an edit counts at once. It answers only a call that came
over a link; on the agent machine a call without `environmentId` is refused. Reading works on Linux
only for now (other systems refuse before anything is opened; see `hostRead.ts`).
