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
waits for detected sessions that loaded it before removing their hook files.
Restart existing Codex sessions after changing the wiring.

Codex passes one JSON object on stdin. The adapter passes the matching event
name, session ID, working directory, and tool arguments to the same guard
programs used by Claude Code. Codex calls shell tools `Bash` and passes the
command in `tool_input.command`. MCP calls carry their own tool name and
arguments. An exit 2 with stderr from a PreToolUse guard becomes
`hookSpecificOutput.permissionDecision = "deny"` with the reason. Codex
also accepts exit 2 with stderr directly. Stop uses `decision: "block"` and
`reason` to continue the turn. SessionStart and UserPromptSubmit accept
`hookSpecificOutput.additionalContext`. PreCompact displays the facts as a
`systemMessage` since Codex does not add their text to the summary prompt.

| Guard                 | Codex event and coverage                                                                                                                   |
| --------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| actions-disable-guard | PreToolUse for Bash. Existing nested Codex launch restrictions remain in the guard.                                                        |
| capacity-pipe-guard   | PreToolUse for Bash.                                                                                                                       |
| poll-loop-guard       | PreToolUse for Bash. Claude-specific Monitor, background flags and transcript-based exemptions do not carry over.                          |
| leak-guard            | PreToolUse for Bash and the existing GitHub write MCP matcher. T3 tools injected outside Codex hook dispatch remain outside this coverage. |
| rule-guard            | PreToolUse for Bash.                                                                                                                       |
| agent-slots           | UserPromptSubmit and Stop. The configured session list must include the Codex session IDs.                                                 |
| facts-hook            | SessionStart puts facts in context. PreCompact shows a warning with the facts.                                                             |
| memory-index-guard    | Gap. Codex has a different memory layout and apply_patch payload.                                                                          |
| read-size-guard       | Gap. Codex shell reads do not emit Claude's structured Read event.                                                                         |
| batch-nudge           | Gap. Codex rollouts do not use Claude's tool-message format.                                                                               |
| bg-guard              | Gap. Codex background jobs do not use Claude's process and shell snapshot layout.                                                          |

The two closed guards deny if their executable is missing, empty, times out
inside the adapter, or errors. For closed guards, the command delegates to
`/bin/sh` and also refuses if the adapter is missing, empty, or exits with an
error. Codex 0.172 can continue when the outer hook cannot start or
is itself killed at its deadline. Hooks apply only to tool calls dispatched
through Codex and are one layer of protection alongside host access controls.

Sources

- [Codex hooks documentation](https://developers.openai.com/codex/hooks)
- [Codex 0.172.0 managed hook discovery](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/engine/discovery.rs)
- [Codex 0.172.0 PreToolUse input and refusal](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/events/pre_tool_use.rs)
- [T3 hook review work](https://github.com/pingdotgg/t3code/pull/23495) and [injected tool coverage](https://github.com/pingdotgg/t3code/issues/27491)
