# fork-kit: things this fork installs on a host

Each folder here is one kit: code that runs on a machine (not in CI and not inside T3), with its own installer,
self-check and tests. Kits are general: nothing in them names a project, person or machine; those facts are
options the owner passes at install time, or files the installer writes on that host.

Every kit follows the same pattern:

- installed only from a commit on the fork's protected release branch (`ci-release`), by a small bootstrap that
  checks this first and prints the sha and hashes;
- code in a root-owned folder, one sub-folder per version with a hash manifest, switched by one link;
- an install record (`installed.tsv`) and a `--self-check` that reports drift;
- safe to run again, and safe to stop at any step;
- an uninstall that leaves nothing.

| Kit                                          | What                                                                                                                                                                                                                                                                            |
| -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [adopt](adopt/README.md)                     | `fork-adopt`: project index and starter CI, GitHub setup plans and apply, verified fork CI pin updates, and kickoff audit, no installer                                                                                                                                         |
| [agent-guards](agent-guards/README.md)       | Claude Code hooks that guard every agent on a machine: no disabling Actions, no piped capacity check, a memory index in budget, no stop with a background command, agent slots (Linux)                                                                                          |
| [blindspot](blindspot/README.md)             | The blind-spot explorer's findings (repeated manual work, copies, waste, feedback loops) with evidence: `blindspot check` for their format, `blindspot file` files each new one once, within a budget, or notes a quiet run; no installer                                       |
| [ci-lane](ci-lane/README.md)                 | `ci-lane`: the own CI lane in shadow: runs the fork's own tests of trusted heads on fleet machines from the shared plan file, posts one non-required check per head, compares with Actions (parity report); timer every 2 minutes, off until a user enables it (Linux, systemd) |
| [claude-login](claude-login/README.md)       | `claude-login`: sign Claude Code accounts in on a machine with no browser (the owner opens a link, an agent types the code), and an hourly check that opens an issue before a login ends (Linux, tmux, gh)                                                                      |
| [claude-settings](claude-settings/README.md) | `claude-settings`: merge one config's keys (skill list, connectors, ...) into each user's Claude Code `settings.json` and check they stay; no installer (Linux, macOS, Windows)                                                                                                 |
| [cleaner](cleaner/README.md)                 | `fork-cleaner`: free disk space by rules (`worktrees` with merged branches, `clones`, `tmp`, `agent-scratch`, `docker`, `idle`; `compress-cold`, `dedupe` and `pack-backups` delete no content) and never what could be needed; daily timer (Linux, systemd)                    |
| [desk](desk/README.md)                       | A desktop's side of a fork fleet desk pool: runner users, walls, desk agent; one folder (Linux, WSL2)                                                                                                                                                                           |
| [gardener](gardener/README.md)               | `gardener`: each project's checks once a day (small scripts, JSON-line findings; general ones shipped, project ones by path), one report issue per project updated in place; report only (Linux, systemd)                                                                       |
| [gh-apps](gh-apps/README.md)                 | GitHub App tokens for agents through `gh-as`, without giving agents the keys (Linux)                                                                                                                                                                                            |
| [golive](golive/README.md)                   | Move a T3 boot service to a new build with a cold copy first, and back; installs from `ci-release` (Linux)                                                                                                                                                                      |
| [heartbeat](heartbeat/README.md)             | `t3-heartbeat`: tell the owner once per episode when the T3 server stops answering or its supervisor stops beating; restarts nothing; timer every minute (Linux, systemd)                                                                                                       |
| [heavy](heavy/README.md)                     | `heavy <command>`: run builds and tests in a capped slice, stop what they leave behind (Linux, systemd)                                                                                                                                                                         |
| [homelab](homelab/README.md)                 | `homelab check` of the private machine file's machines, and test-machine leases any project can take; from a checkout for now (Linux, macOS)                                                                                                                                    |
| [labels](labels/README.md)                   | One general issue label set and a project's labels on top, from its `.t3code/issues.json`: `sync` (create and fix, never delete) and `relabel` (a reviewed list); no installer, used from a checkout                                                                            |
| [model-guard](model-guard/README.md)         | A Claude Code hook that keeps agents' model picks (T3 tools and `Agent`) inside a policy file (Linux)                                                                                                                                                                           |
| [pc-agents](pc-agents/README.md)             | Run T3's agents on a Windows PC in a walled WSL2 distro, checked before every start (WSL2)                                                                                                                                                                                      |
| [placement-facts](placement-facts/README.md) | Example `factsCommand` programs for placement (Linux, macOS, Windows): busy file, busy programs, battery, `gpu`, `ci-runner`; no installer, copied by hand                                                                                                                      |
| [review](review/README.md)                   | A review skill for the merge gate: lenses picked by changed paths, the state question, a comment format checked against the gate's parser, a model eval; no installer, used from a checkout                                                                                     |
| [schedule-kick](schedule-kick/README.md)     | `schedule-kick`: start scheduled GitHub workflows on time by `workflow_dispatch` when no run exists for the slot; timer every 5 minutes (Linux, systemd)                                                                                                                        |
| [slot-filler](slot-filler/README.md)         | `slot-filler`: start queued agent tasks (writers, lenses rendered when CI goes green) into free slots per machine, within caps, capacity (per kind or per item) and usage meters; timer every minute (Linux, systemd)                                                           |
| [toolfit](toolfit/README.md)                 | The tool-fit report: a skill that rates each feedback loop agents have (build, test, run, see, measure, reach) with evidence and proposes tools for the gaps; `toolfit check` for its format; no installer                                                                      |
| [turn-end-guard](turn-end-guard/README.md)   | A Claude Code Stop hook that keeps a registered orchestrator thread from ending its turn while something open (a ledger item, an open pull request, a wait that ended silently) has nothing to wake it; fails open, loudly (Linux)                                              |
| [update-policy](update-policy/README.md)     | Restart only when idle at the quiet hour (dev, personal), alert only (live); daily baseline and exposure (KEV, EPSS) checks that report only drift and what needs action (Linux, Debian/Ubuntu, systemd)                                                                        |

[common](common/README.md) is code the kits share, copied into each kit's version folder: the loader of the one
private machine file (`/etc/fork-kit/machine.json`) where the facts of one machine live, and the installer and
bootstrap of the agent-guards, ci-lane, claude-login, cleaner, gardener, golive, heartbeat, schedule-kick, turn-end-guard and
update-policy kits.

[review](review/README.md), [adopt](adopt/README.md), [toolfit](toolfit/README.md), [labels](labels/README.md),
[placement-facts](placement-facts/README.md) and [claude-settings](claude-settings/README.md) have no installer: review
is a skill, docs and tools an agent uses from a checkout of the fork, beside the merge gate whose parser it imports;
adopt is one command run from a checkout; toolfit is a skill and the checker of the report it writes, also used from a
checkout; placement-facts holds example scripts a person copies and edits; claude-settings is one command run from a
checkout.
