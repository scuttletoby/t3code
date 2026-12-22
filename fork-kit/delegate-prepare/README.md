# delegate-prepare: `t3-prepare` sets up a checkout before an agent starts

`t3-prepare` merges the project's base into a checkout, runs its install commands and the baseline tests of the
touched files, by the project's `.t3code/prepare.json`, and writes what it found into the checkout's git folder. It is
plain node (22.18+ or 23.6+: it runs the TypeScript in `lib/` as it is) and needs no T3 server and no fork checkout.
What it does, its config, its exit codes and how a project runs it from its worktree setup script:
[docs/fork/delegate-prepare.md](../../docs/fork/delegate-prepare.md).

## Install

From a commit on the fork's protected `ci-release` branch, with the shared bootstrap, as root, on every machine a
project's worktrees are made on:

```sh
sh fork-kit-bootstrap.sh --kit delegate-prepare --repo OWNER/FORK --sha RELEASE_SHA
```

It installs `/usr/local/bin/t3-prepare` (and `/usr/local/sbin/delegate-prepare-install`: `self-check`, `uninstall`);
see [common/README.md](../common/README.md#the-installer) for what every kit's installer does. The copy is checked by
running `t3-prepare --help` under the node on root's `PATH` (or in `/usr/local/bin`): a machine without a node that
runs it is refused, and nothing changes. It writes no config. `uninstall` is refused while a prepare runs.

## Tests

```sh
node --test fork-kit/delegate-prepare/tests/delegatePrepare.test.mjs
python3 -I -B fork-kit/delegate-prepare/tests/install.test.py
```
