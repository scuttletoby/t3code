# Codex managed guards on Linux

With Codex CLI 0.172.0, `agent-guards-install install --settings` writes
`/etc/codex/requirements.toml` alongside the Claude Code managed drop-in.
It pins `features.hooks = true` and sets `allow_managed_hooks_only = true` so
user, project, session and plugin hooks cannot rewrite a checked tool call.
Codex treats the requirements as managed policy and runs these hooks without
a `/hooks` approval or `--dangerously-bypass-hook-trust`. Codex also accepts
system hooks in `/etc/codex/hooks.json`. Requirements additionally pin the
feature and make the policy part of managed hook loading.

The installer owns the generated requirements file as a whole. If another
administrator policy is already there, install stops before changing the kit.
On such hosts an administrator can print the generated policy with
`agent-guards hooks --codex` and integrate those entries into the existing
policy. `--no-settings` removes the kit-owned file, and uninstall
removes managed policies and then rescans running sessions before deleting
hook files so sessions that started during removal keep their adapter until
they end. Restart existing Codex sessions after changing the wiring.

## Rollback and downgrade

The installer pins `/etc/codex/requirements.toml` to the release's immutable
versioned directory (`/usr/local/libexec/agent-guards/versions/<sha>/bin`)
rather than `current/bin`. Because `kit_install.py` keeps older version
directories on disk across upgrades and downgrades, downgrading to a release
from before Codex support does not delete the adapter or guards named by
`/etc/codex/requirements.toml` or by already-running Codex sessions.

To downgrade to a pre-Codex release and turn Codex managed hooks off cleanly,
use a two-stage rollback:

1. Run `install --no-settings` from the Codex-aware release first so it removes
   `/etc/codex/requirements.toml` and records `settingsOff` while keeping the
   versioned adapter on disk for already-running Codex sessions to drain.
2. Install the target earlier release via the bootstrap (with `--settings` if
   you want Claude Code hooks kept on that release, or `--no-settings`).

Before running `uninstall` from a pre-Codex release, ensure
`/etc/codex/requirements.toml` has already been removed and any Codex sessions
that loaded it have ended.

Codex passes one JSON object on stdin. The adapter passes the matching event
name, session ID, working directory, and tool arguments to the same guard
programs used by Claude Code. Codex calls shell tools `Bash` and passes the
command in `tool_input.command`. MCP calls carry their own tool name and
arguments. Every PreToolUse refusal reaches Codex as exit 2 with the reason
on stderr: a guard's own exit 2, a guard's JSON `deny`, and a closed guard
that fails. The adapter never answers a refusal with JSON on stdout, because
Codex starts the hook through the session shell, whose startup files can print
first, and Codex 0.172.0 reads exit 0 with stdout that is not JSON as an
allow; on exit 2 with stderr it blocks whatever stdout holds. Stop uses
`decision: "block"` and
`reason` to continue the turn. SessionStart and UserPromptSubmit accept
`hookSpecificOutput.additionalContext`. PreCompact displays the facts as a
`systemMessage` since Codex does not add their text to the summary prompt.

The Codex entries are made from Claude Code's (`wiring.ENTRIES`): the same
timeouts, on `Bash` for an entry that names it, and the same MCP matchers, so a
timeout or matcher changed there reaches Codex too. A guard Claude Code runs is
either run in Codex or listed as a gap below (`codex.NOT_IN_CODEX`);
`codex.test.py` fails otherwise.

| Guard                      | Codex event and coverage                                                                                                                                                   |
| -------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| actions-disable-guard      | PreToolUse for Bash. Existing nested Codex launch restrictions remain in the guard.                                                                                        |
| capacity-pipe-guard        | PreToolUse for Bash.                                                                                                                                                       |
| poll-loop-guard            | PreToolUse for Bash. Claude-specific Monitor, background flags and transcript-based exemptions do not carry over.                                                          |
| leak-guard                 | PreToolUse for Bash (60 s: a big push is read whole) and the GitHub write MCP matcher. T3 tools injected outside Codex hook dispatch remain outside this coverage (#1832). |
| rule-guard                 | PreToolUse for Bash and the MCP `create_issue` tool (`ruleGuard.issueDuplicates`).                                                                                         |
| agent-slots                | UserPromptSubmit and Stop. The configured session list must include the Codex session IDs.                                                                                 |
| facts-hook                 | SessionStart puts facts in context. PreCompact shows a warning with the facts.                                                                                             |
| memory-index-guard         | Gap. Codex has a different memory layout and apply_patch payload.                                                                                                          |
| read-size-guard            | Gap. Codex shell reads do not emit Claude's structured Read event.                                                                                                         |
| batch-nudge                | Gap. Codex rollouts do not use Claude's tool-message format.                                                                                                               |
| bg-guard                   | Gap. Codex background jobs do not use Claude's process and shell snapshot layout.                                                                                          |
| WriteStdin (`write_stdin`) | Gap. Interactive terminal input written to an existing exec/PTY session does not emit `PreToolUse` (`Bash`) in Codex 0.172.0.                                              |

## Deployment requirements and failure boundaries

The two closed guards deny if their executable is missing, empty, times out
inside the adapter, or errors. For closed guards, the generated command
delegates to `/bin/sh -c` and also refuses if the adapter is missing, empty, or
exits with an error.

In Codex 0.172.0, the outer command runner starts each hook through the
session's shell (`$SHELL -lc`, falling back to `/bin/sh -lc` if `SHELL` is
unset) and treats command-runner errors (spawn failure, missing or incompatible
outer shell, stdin write failure, or outer hook timeout) as hook failures
without blocking the tool call. The inner `/bin/sh -c` wrapper only enforces
fail-closed refusal after the outer launcher starts it.

Guarded Codex deployments therefore require:

- `/bin/sh` present and executable (checked by `agent-guards-install install --settings`
  and `agent-guards self-check`).
- A POSIX-compatible login shell (`sh`, `dash`, `bash`, `zsh`, `ash`, `ksh`, or
  `mksh`) for guarded users and `$SHELL`. Non-POSIX shells (`fish`, `csh`,
  `tcsh`, `nu`, `pwsh`) are unsupported for closed-guard enforcement and are
  flagged by `agent-guards self-check` (and warned on by the installer).
- Shell startup files that neither exit nor fail: the file `BASH_ENV` or `ENV`
  names (bash, sh), `~/.zshenv` or `$ZDOTDIR/.zshenv` (zsh, read on every
  start), and `~/.bash_profile`, `~/.bash_login` or `~/.profile` (the `-lc`
  start). A startup file with an early `exit 0` stops every hook before it
  runs; Codex 0.172.0 reads exit 0 with no output as an allow, so the tool call
  runs with no guard and no message. The kit cannot block that inside Codex:
  `agent-guards self-check` starts a probe the way Codex starts a hook (`-c`
  and `-lc`, as the agents' user) and reports a startup file that stops it, and
  the installer warns for every user with a login shell. A startup file that
  only prints is a note: refusals still hold, but other hooks' JSON replies
  (SessionStart, UserPromptSubmit, Stop) may be lost. A guarded agent can edit
  these files (`apply_patch` is not hooked), so run the self-check daily.
- A Codex CLI version CI proved (`codex.TESTED_VERSIONS`, today 0.172.0; CI
  installs that CLI and `codex-root.test.py` fails unless it is on the list).
  A newer Codex can rename tools, change the hook format or move managed hooks,
  and then no guard runs. `agent-guards self-check` runs `codex --version` for
  the Codex on `PATH`, in `~/.local/bin`, `~/.npm-global/bin` and the system
  folders and reports any other version (the installer warns). Pin the npm
  package, or prove the new version in CI and add it to the list.
- `/etc/codex/requirements.toml` present whenever the Claude Code drop-in is:
  the installer writes both, so one alone (an install that stopped half-way, or
  a deleted file) is a self-check problem; run the installer again.

Hooks apply only to tool calls dispatched through Codex and are one layer of
protection alongside host access controls.

Sources

- [Codex hooks documentation](https://developers.openai.com/codex/hooks)
- [Codex 0.172.0 managed hook discovery](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/engine/discovery.rs)
- [Codex 0.172.0 hook command runner](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/engine/command_runner.rs)
- [Codex 0.172.0 PreToolUse input and refusal](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/events/pre_tool_use.rs)
- [Codex 0.172.0 WriteStdin handler](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/tools/handlers/unified_exec/write_stdin.rs)
- [T3 hook review work](https://github.com/pingdotgg/t3code/pull/23495) and [injected tool coverage](https://github.com/pingdotgg/t3code/issues/27491)
