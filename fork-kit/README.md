# fork-kit: things this fork runs on a host or from a checkout

Each sub-folder here is one kit or standalone tool, with its own `README.md` and `tests/`. Kits are general: nothing
in them names a project, person or machine; those facts are options the owner passes at install time, or files on that
host.

## Finding kits

Each folder's `README.md` starts with a one-line summary and explains what the kit does, whether it installs on a host
or runs from a checkout, and how to run its tests. There is intentionally no hand-kept table here (so adding a new tool
never conflicts with other pull requests); browse the folders above or run:

```sh
head -n 1 fork-kit/*/README.md
```

## Host kits vs checkout tools

On hosts without full sudo, the root timer (`fork-align-kits.timer`) installs configured kit upgrades. Agents must
not run `*-install` or `fork-align kits` with sudo. The owner does the first install, configures the
[gardener timer](gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release) and enables it.
User-only installers still run as their user; the same page's `userKits` lets that user's `fork-align.timer` (on a
Mac a launchd agent, `gardener-user-install`) run them for each new release. On Windows nothing does yet, and the
installers there say so.

- **Host kits** (folders with `sbin/` and either a `bootstrap.sh` of their own or an arm in
  [`common/bootstrap.sh`](common/bootstrap.sh)):
  - installed only from a commit on the fork's protected release branch (`ci-release`), by a small bootstrap that
    checks this first and prints the sha and hashes. Its GitHub API reads use the gh login of root or of the sudo
    user when there is one, else the gh-apps kit's App token (anonymous calls share 60 an hour per address); a used-up limit exits 75 saying when it
    resets. Every bootstrap carries the same copy of that block;
  - code in a root-owned folder, one sub-folder per version with a hash manifest, switched by one link;
  - an install record (`installed.tsv`) and a `--self-check` that reports drift;
  - safe to run again, and safe to stop at any step;
  - an uninstall that leaves nothing.
- **[`common`](common/README.md)** is code the kits share, copied into each kit's version folder: the loader of the
  private machine file (`/etc/fork-kit/machine.json`), `kit_install.py` and the shared `bootstrap.sh`.
- **Checkout tools** (folders without `sbin/` or `bootstrap.sh`) have no root installer and run straight from a
  checkout of the fork (or have their own per-user setup documented in their `README.md`).

## Adding a new kit or tool

Keep everything inside the new folder and per-test entry files — no shared list needs editing:

- `fork-kit/<tool>/README.md`: one-line `# <tool>: ...` heading, usage and install/run notes;
- `fork-kit/<tool>/test-select.json`: its `tests` and declared `inputs` (merged automatically by
  `.github/fork-test-select.json`'s `include` glob);
- `docs/fork/ci-tests/fork-kit/<tool>/tests/<test>.txt`: one entry file per test file (`docs/fork/ci-tests/README.md`).
