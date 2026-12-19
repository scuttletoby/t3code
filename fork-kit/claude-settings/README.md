# claude-settings: the same chosen keys in every Claude Code user settings file

One command that merges a list of keys into a user's Claude Code `settings.json` and checks that they are still
there. For a fleet of machines that should start agents the same way: a setting put in by hand on one machine is
missing on the next one (a skill list trimmed on one machine only costs every session on the others thousands of
tokens a turn). The keys come from one config file you keep outside the fork, so every machine gets the same list.

Python 3 standard library only; Linux, macOS and Windows. Like the review kit, it has no installer: run it from a
checkout of the fork (or a copy of `bin/claude-settings`).

```sh
claude-settings apply --config CONFIG [--file SETTINGS ...]   # merge the config's keys in, backup first
claude-settings check --config CONFIG [--file SETTINGS ...]   # exit 1 when a file is not in step, write nothing
```

`SETTINGS` defaults to `$CLAUDE_CONFIG_DIR/settings.json`, else `~/.claude/settings.json` (on Windows
`%USERPROFILE%\.claude\settings.json`). Give `--file` once per settings folder when a machine runs more than one
(`--file ~/.claude/settings.json --file ~/.claude-other/settings.json`). On Windows run it as
`py -3 bin\claude-settings ...` (or `python`).

## The config

```json
{
  "version": 1,
  "settings": {
    "disableClaudeAiConnectors": true,
    "skillOverrides": { "claude-approvals": "user-invocable-only", "code-review": "name-only" }
  }
}
```

[claude-settings.example.json](claude-settings.example.json) is a fuller example. `settings` is merged into the
file: an object (such as `skillOverrides`) merges key by key, so entries the config does not name stay as they are;
a hook list (`hooks.Stop`, `hooks.PreToolUse`, ...) keeps its other entries and gains the config's entries it lacks;
any other value (a boolean, a string, a list) is set as given. The config wins over the file for the keys it names,
which is what keeps machines in step. A key the config does not name is never touched. The one thing removed: a hook
entry this kit added before that the config no longer names (an older version of the same hook), so a changed hook
replaces its old entry instead of running twice. What the kit added is recorded beside the file in
`settings.json.claude-settings-hooks.json` (written after the settings; a stop between the two converges on the next
run). With no record (first run, or a deleted record) nothing is removed: an entry equal to the config's is kept
once, an older version of it stays until removed by hand.

The example's keys besides `skillOverrides`, all Claude Code settings that save tokens:

- `disableClaudeAiConnectors: true` and `enableArtifact: false`: no claude.ai connector tools and no Artifact tool,
  so their names and schemas are not in every session.
- `subagentPromptCacheTtl: "5m"`: subagents write the prompt cache at 1.25x the input price instead of 2x (1h). T3
  Code reads the same key from the same `settings.json` (environment, then project, then user settings) and gives it to
  the tasks it delegates, also those that come from a linked machine. Leave it out where delegated tasks often wait
  more than 5 minutes between calls: each such wait writes the whole context again.
- `bashOutputMaxChars: 12000`: a longer Bash output (Claude Code's own limit is 30000) is saved to a file, and the
  agent gets a short preview and the path.

## What it does to the file

- **A second run changes nothing**: when every key is already in place the file is not written and no backup is made
  (`in step`).
- **Backup first**: before a change it copies the file to `settings.json.bak-claude-settings-<UTC time>` (same
  mode). Undo = copy that back.
- **Whole file or old file**: the new text goes to a temp file in the same folder, which is renamed over the old one.
  A run stopped before the rename leaves the old file whole; rerun it (a run killed outright can leave a
  `.settings.json.*.claude-settings.tmp` beside it, safe to delete). If the file changed while the tool ran (Claude
  Code or a person wrote it), nothing is written: exit 2, run again. That check is made just before the rename, so
  a write landing in the instant between the two is very likely, not surely, caught.
- **A write error is an error for that file**: a full disk, a read-only folder or a locked Windows file gives exit 2
  with the old file whole, and the other `--file`s are still done.
- **Same owner**: run as root for another user (`sudo`, a fleet script), the new file and the backup keep that
  user's owner and group (a new file gets the folder's). Run as neither root nor the file's owner, it refuses.
- **Refuses** a file that is not a JSON object (exit 2, file left as it is) and a missing folder (Claude Code not set
  up for that user). A missing or empty file is created with only the config's keys, mode 0600.
- **A link stays a link**: a `settings.json` that is a symlink is written through to the file it points to. A hard
  link is not kept: the rename gives `settings.json` a new file, and the other name keeps the old text.
- **Prints keys, never values**: settings files can hold `env` values (tokens). The output names only the key paths
  the config sets (`set skillOverrides.claude-approvals`, `not in step: disableClaudeAiConnectors`).
- The file is written back as 2-space JSON: the first change may reformat it (the backup keeps the original).

Exit 0 in step or brought in step, 1 not in step (`check`), 2 an error. With several `--file`s, an error in one does
not stop the others.

## Prompt cache

A cache hit needs the exact same prompt start: tools, then system prompt, then messages, same model and account,
within the TTL. Claude Code (2.1.326) sends two cache points in the system prompt and one at the end of the
messages. Tools and system prompt are the same for every agent on a machine that runs them the same way (same
permission mode, same project folder: its memory path is in the system prompt), so each new agent reads them
(about 30K tokens) from the cache. Everything after the first user message (the brief, then the environment, the
skill and agent lists, the deferred tool names) is the agent's own, so each new agent writes it.

Who pays what (base input price = 1): a 1h write costs 2, a 5m write 1.25, a read 0.1. On a Claude subscription
Claude Code writes everything at 1h. Its knobs:

| Setting or env                                                     | Applies to                                        |
| ------------------------------------------------------------------ | ------------------------------------------------- |
| `promptCacheTtl` / `CLAUDE_CODE_PROMPT_CACHE_TTL` (`5m`, `1h`)     | the main conversation: tools, system and messages |
| `CLAUDE_CODE_MESSAGES_PROMPT_CACHE_TTL=5m`                         | messages only; tools and system keep the main TTL |
| `subagentPromptCacheTtl` / `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL` | Claude's own subagents and helper requests        |

A task one T3 machine delegates to another runs as its own main conversation on that machine, so only the first
two rows reach it. Calls in such a task come seconds apart; an orchestrator waits minutes between wakes. So:

- **A machine that only runs delegated tasks**: messages 5m, tools and system 1h
  ([claude-settings.delegates.example.json](claude-settings.delegates.example.json)). The 1h prefix stays warm for
  the next agent even when none ran in the last 5 minutes.
- **A machine with orchestrator threads**: leave the TTL alone (1h); an orchestrator's wake after 5-60 minutes
  then reads its context instead of writing it again.

`claude-settings` only adds keys. If a delegates-only machine later gets orchestrator threads, take the 5m setting
off by hand: delete `CLAUDE_CODE_MESSAGES_PROMPT_CACHE_TTL` from `env` in that machine's settings file (and from the
config you apply there, or the next run adds it back).

Measured on one delegates-only machine (7 days, 123 sessions, Claude Code 2.1.326), replaying every call:

| Kind   | Sessions | Median calls / minutes | Writes share of cost | All 5m | Messages 5m |
| ------ | -------- | ---------------------- | -------------------- | ------ | ----------- |
| lens   | 30       | 22.5 / 6               | 48.5%                | -13.2% | -14.7%      |
| writer | 75       | 40 / 12                | 28%                  | -2.8%  | -3.5%       |
| all    | 123      | 27 / 7.5               | 31%                  | -4.5%  | -5.3%       |

96% of first calls read the shared 30K prefix; each new agent then wrote a median 13K tokens of its own. One call
in 4,800 came after a gap over 1h and wrote its whole context again (690K tokens). Measure a machine with:

```sh
fork-kit/claude-settings/bin/cache-report --days 7 --kind-regex 'Act as the ([\w-]+)'
```

It reads the transcripts under `$CLAUDE_CONFIG_DIR/projects` (default `~/.claude/projects`; `--dir` for others),
groups sessions by the regex's first group in the first user message, and prints per group the first call's
shared-prefix share, writes and reads, gaps and rewrites, and what all-5m and messages-5m would have cost.

## Tests

```sh
python3 -I -B fork-kit/claude-settings/tests/settings.test.py
python3 -I -B fork-kit/claude-settings/tests/cache_report.test.py
```
