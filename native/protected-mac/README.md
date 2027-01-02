# t3-protected

The Mac part of protected projects ([#3229](https://github.com/scuttletoby/t3code/issues/3229)). Agents of all other
projects ("Free time") run as a second macOS account; macOS itself keeps that account out of the protected folders
and the person's home folder. T3 does not call this program yet, and no build contains it.

```sh
sudo t3-protected setup request.json   # or the request on standard input
t3-protected check                     # repair, stop, start: as the person, without a password
sudo t3-protected undo
```

The request: `person` (short account name), `projects` (`folder`, `account`, `linkedFolders`), `removeRestorePoints`
(the yes to losing local restore points; without it setup says so and stops), optionally `freeTime` (the command Free
time runs) and `reopen` (folders to take out of the protection). Without a Terminal, on a Mac somebody
sits at, `setup` and `undo` run without `sudo` and ask macOS's own administrator question once. In a Terminal the answer is sentences, otherwise one line of JSON in the terms of
`packages/contracts/src/forkProtectedProjects.ts`.

What a maintainer would get wrong:

- **The order of `apply` is the protection.** Stop first (an open file stays readable whatever its rights say), then the
  folder itself (shuts the whole tree at once), then every file (hard links kept outside), then restore points (a copy
  made before the closing keeps the old rights, and every account may mount it), then the check, then the record.
- **Never the group `staff`.** It is how one ordinary Mac account reads another one's home folder.
- **Our entry comes before every other one.** macOS reads a rights list from the top; an `allow` above ours wins.
- **Root never follows a path of the account or the person.** Work inside folders goes through open folders and names;
  what lies in the account's own home is done as that account.
- **`find`, `chmod` and `ls` are not used for the files.** They took up to 48 s for 100,000 files.
- **`localhost` stays open**, and so do the command lines of running programs. A packet filter rule was measured and left
  out: it can only name known ports or every port, Free time's own servers included; any program that flushes the
  filter ends it; and switching the filter on wakes rules the person had written and left off.

`lab/` is the proof. It makes accounts and changes rights, so it runs on GitHub's hosted Macs only
(`.github/workflows/fork-protected-mac.yml`) and refuses any other machine.
