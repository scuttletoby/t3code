# provider-hooks: the machine's guard hooks for Codex and Antigravity agents too

The guard kits (agent-guards, model-guard, ...) install their checks as Claude Code managed hooks in
`/etc/claude-code/managed-settings.d/`. Codex and Antigravity never read those files, so a Codex or Antigravity
agent ran with no guards at all. T3's own approval step cannot close the gap: in full-access mode neither CLI
asks T3 before a tool call. Each CLI does run its own pre-tool hooks, so `provider-hooks` carries the same
guard commands into each provider's hook mechanism. There is still one source, and no guard is changed or copied.

Python 3 standard library only; Linux (the guard kits are Linux-only). Run as root.

```sh
provider-hooks plan        # what is carried to each provider, what is left out and why; writes nothing
provider-hooks apply       # write the files below (safe to run again)
provider-hooks check       # exit 1 when a file is missing or stale, or a problem is left
provider-hooks enable      # (run by the installer) the systemd path unit that re-applies on every change, then apply
provider-hooks disable     # (run by the uninstaller) remove the units and every file this tool wrote
```

## Install

A kit like the others (`fork-kit/common/kit_install.py`), as root, from a release:

```sh
sh fork-kit-bootstrap.sh --kit provider-hooks --repo OWNER/FORK --sha RELEASE_SHA   # fork-kit/common/bootstrap.sh
provider-hooks-install self-check    # the install record, plus `provider-hooks check`
provider-hooks-install uninstall     # `provider-hooks disable`, then the kit's files
```

The copy goes to `/usr/local/libexec/provider-hooks/versions/<sha>` (`current` links to it), with
`/usr/local/bin/provider-hooks` and `/usr/local/sbin/provider-hooks-install`; every written hook runs that copy. The
install then runs `provider-hooks enable`, which also removes the hand copy
(`/usr/local/libexec/provider-hooks/provider-hooks`) that `provider-hooks install` of older releases made. List the
kit in the machine's `fork-align.kits` (`{"dir": "provider-hooks", "args": ["--kit", "provider-hooks"], "selfCheck":
["provider-hooks-install", "self-check"]}`): the hourly `fork-align kits --apply` then installs it where it is missing,
keeps it on the latest release, and reports a failed install or self-check; the gardener's install-drift check reads
its install record (`/etc/provider-hooks/installed.tsv`).

## What it writes

| Provider    | File                                                                                                        | How the provider reads it                                                                                                                                                |
| ----------- | ----------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| Codex       | `/etc/codex/requirements.toml`: managed `[hooks]`, `[features] hooks = true` pinned                         | Managed hooks are trusted by policy and cannot be turned off by a user or project config. T3's Codex sessions read it as well, since it does not depend on `CODEX_HOME`. |
| Codex       | `/usr/local/libexec/provider-hooks/codex/NN-<guard>`: one script per guard, holding the guard's own command | `managed_dir` of the hooks above (Codex wants managed hook commands under it).                                                                                           |
| Antigravity | `/etc/fork-kit/provider-hooks/antigravity-hooks.json` + `antigravity-plan.json`                             | Linked as `~/.gemini/config/hooks.json` for each user in the machine config. T3 links that file into its private Antigravity profile (see the T3 seam).                  |

Machine config (`/etc/fork-kit/machine.json`, optional):

```json
{ "provider-hooks": { "antigravityUsers": ["agent-user"] } }
```

## What is carried

`PreToolUse` groups, only when the tools they guard exist in the other CLI under a faithful mapping, and one kind of
`SessionStart` group:

- A plain name list that includes `Bash`, carried as Bash. Codex sends shell calls as `Bash` with `tool_input.command`,
  the same input the guards read. For Antigravity, `agy-hook` maps `run_command` / `shell_exec` (`args.CommandLine`)
  to that shape. Claude-only names in the list (`Monitor`, `Read`, `Grep`) are dropped.
- A plain name list that includes a file tool (`Write`, `Edit`, `MultiEdit`), carried as one more guard for file
  writes (a list with `Bash` too is carried twice). Codex: matcher `^apply_patch$`; the guard runs through
  `provider-hooks codex-hook`, which reads the patch and runs the guard once per file it writes, as a Claude `Write`
  of the file's whole new text (an Update's hunks applied to the file, at its `Move to` path; a Delete writes
  nothing). Antigravity: `write_to_file`, `replace_file_content` and `multi_replace_file_content` become `Write`,
  `Edit` and `MultiEdit`. Its memory tool, `memory_write`, reaches the guard by its own name and arguments (memory
  notes are files to Claude Code, so a file guard sees both): memory-index-guard reads it.
- A regex starting with `^mcp__` (GitHub post tools). Codex names MCP tools `mcp__server__tool`. For Antigravity,
  `agy-hook` maps an MCP call's `ServerName` / `ToolName` / `Arguments` to the same name and input.

- A catch-all whose commands read `$PROVIDER_HOOKS` (agent-guards' `overseer-guard`): it reads the other CLIs' tool
  names itself, so it runs for every tool (Codex matcher `.*`; for Antigravity, `agy-hook` maps each step as above
  and passes any other step by its own name and arguments).

- At `SessionStart`, a catch-all whose commands read `$PROVIDER_HOOKS` (overseer-guard's role note), to Antigravity
  only: `agy-hook` gives the guard Claude's `SessionStart` input and turns the `additionalContext` it prints into a
  system message step (nothing, or a failure: no step; a start is never refused). Codex runs every thread in one
  process, so a start hook cannot tell T3's threads apart; T3 adds the note to each Codex turn itself.

Every carried guard runs with `PROVIDER_HOOKS` set to `codex` or `antigravity`, so it can tell which CLI runs it.

Left Claude-only, with the reason shown by `plan`:

- Other catch-all groups, which expect Claude Code's tool set.
- Groups naming only other Claude tools (`Read`, `Grep`): Codex and Antigravity have no counterpart with their input.
- Regexes naming other Claude tools (model-guard's `Agent|Task|...`). Codex's `spawn_agent` input is not Claude's.
  T3's model-policy lock covers model picks on every provider's T3 launch routes.
- Other events, and other `SessionStart` groups: Stop hooks need `T3CODE_THREAD_ID`, which Codex and Antigravity hooks do
  not get.

## How a refusal looks

- Codex: the guard exits 2 with the reason on stderr, the same as in Claude Code. Through `codex-hook`, the first file
  a guard refuses is the answer. A patch it cannot read (no end marker, a hunk that does not fit the file: apply_patch
  refuses those too) is refused for a fail-closed guard and let through, with a note on stderr, for the others.
- Antigravity: `agy-hook` runs the guard with the Claude-shaped input. A guard exit of 2, or a JSON `deny`,
  becomes `{"decision": "deny", "reason": ...}`. A pass becomes `{}` ("no opinion"), never `allow`, so
  Antigravity's own permission prompt still applies. A guard marked `onFailure: block` (fail-closed) also refuses
  when it crashes, times out, or its input cannot be read. The others let the call through with a note on stderr.

## Runs again, stops half-way, old or empty state

- Installed twice, or over an older hand install: the units are rewritten to name the kit's copy, the hook files
  too, and only then the old hand copy goes, so no hook ever names a missing file.
- Same source: nothing is written. Every write is a temp file plus rename, and a stopped run's temp file is removed
  by the next run. Scripts are written before the `requirements.toml` that names them, and scripts that are no longer
  named are removed after it.
- A source file that is not valid JSON (a kit install half-way) stops the run, and the last good files stay. A
  source file that is not root-owned, or is writable by others, is refused when running as root.
- No source folder, or no guard to carry: the files stay valid with no guards (`{}` for Antigravity).
- A `requirements.toml` this tool did not write, or a user's own `~/.gemini/config/hooks.json`, is never
  overwritten. It is reported and the exit code is 1; the other provider's files are still written.
- The path unit re-applies whenever the managed settings folder or the machine config changes, so a guard kit
  update reaches Codex and Antigravity without anyone running anything.

## Limits

- Antigravity has no system-wide hooks location, so the per-user link is the only way in. The link points to a
  root-owned file that the user cannot edit, but the user can remove the link. `check` reports that.
- The tool takes each CLI's hook input from that CLI's documentation (Codex 0.179 hooks docs: apply_patch is
  `tool_input.command`, the patch text; the hooks document embedded in Antigravity 1.5.x, and its file and
  `memory_write` argument names). Check one live session per provider after installing.
