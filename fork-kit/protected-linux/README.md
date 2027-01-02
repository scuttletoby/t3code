# Protected projects on Linux: the proof

The program is [`program.raw.py`](../../apps/server/src/fork/protectedLinux/program.raw.py). These scripts attack it on disposable machines with
made-up people, files and sign-ins. They refuse to run anywhere but on a GitHub-hosted runner (or a virtual machine
there), because they make accounts, units, mounts and firewall rules.

| Part     | What it does                                                                                                        |
| -------- | ------------------------------------------------------------------------------------------------------------------- |
| `smoke`  | the ordinary way once, in about a minute, with the journal when something is wrong                                  |
| `doors`  | every way in: as the person, as the second account alone, with closed folders, and in the real unit                 |
| `life`   | `way`, `cuts` (setup and undo ended at every step), `states` (everything broken once), `cost` (up to 100,000 files) |
| `race`   | the person's programs swap a folder for a link while the program works: first a plain one, which is fooled          |
| `watch`  | how long an arriving file stays open, with the watcher and without                                                  |
| `wall`   | the rule for `localhost`, beside ufw, firewalld and nftables, and where it cannot be loaded                         |
| `refuse` | folders, drives and computers that must be refused                                                                  |
| `groups` | groups that make an account as strong as the administrator                                                          |
| `work`   | git, npm, a compiler, a web server and a browser inside the unit                                                    |
| `rules`  | each rule is taken out once; the part that guards it has to go red                                                  |
| `vm.py`  | the same parts on other systems, with real restarts and power cuts                                                  |

A pull request runs the first six on three Ubuntus. The rest is [`parts.json`](parts.json): start the workflow
**Fork protected projects Linux** by hand, or push to a branch `proof/protected-linux-<anything>`.

Keep a control for every attack: a way in counts as closed only when the same try worked without the protection.
