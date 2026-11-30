# agent-guards: Claude Code hooks that guard every agent on a machine

Twelve Claude Code hooks, a lookup command, the budgeted-files command ([Budgeted files](#budgeted-files)), a scan and ready-made commands for agents ([below](#ready-made-commands)). Each hook stops one mistake that agents made on a shared machine, at
the moment they make it. A line in the agents' instructions did not stop any of them. The hooks are general: a project gives only its facts
(file paths, a command name, a budget) in the machine file's `"agent-guards"` section.

Linux, Python 3 standard library only. One file per hook in [bin/](bin/), the shared parts in
[lib/agent_guards/](lib/agent_guards/).

## The hooks

| Hook                    | Event (matcher)                                                                                      | Refuses                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         | If the hook is missing or fails                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |
| ----------------------- | ---------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `actions-disable-guard` | PreToolUse (`Bash\|Monitor`), 10 s, `onFailure: block`                                               | Disabling a GitHub Actions workflow or Actions itself, or deleting or weakening branch protection or rulesets (`enforcement` set to `disabled` or `evaluate`), on any repo (`gh workflow disable`, `gh api .../actions/workflows/<id>/disable`, ...). Also a listed script run with its listed flag (`refuseScripts`), and starting a nested agent session that runs without this machine's hooks (`claude --bare`, `--safe-mode`, `CLAUDE_CODE_SIMPLE`, `codex`, by name, path or package). Fail closed on words made at run time (#1131), in the command and in every script it runs: `gh` whose subcommand is not written out (`gh $(..)`, `read x; gh $x`, a loop variable, `xargs gh`, gh behind an alias), a program word made at run time whose next word is made too (`$(tr ..) $(..)`), and shell text the command does not show (`eval "$X"`, `bash -c "$X"`, `\| bash`, `source <(..)`) in a command that also makes words (`printf`, `echo -n`, `+=`, `${..}` edits) or calls gh. A shell's stdin (`.. \| bash`, `sh -c sh`, `while read; eval`, `.. \| python3 -`) takes text only from stages the guard works out, an allow list: echo/printf words, a heredoc, a file `cat` or `< f` reads, through `tee` or `tr -d '\r'`, and that text is read as its script; any other stage (`base64 -d`, `rev`, `sed`, `awk`, `curl`, a group ..) is refused, and so is such a writer of a file the same command then runs or feeds to a shell (#1208). `"$@"` and `$1` count as written out when the caller, or the call of the function they are in, hands written-out words (`ghq() { gh "$@"; }; ghq pr list`). The reason says to split the call, or for a script, which line to edit. | **Refuses** (exit 2): every Bash and Monitor command is refused until it is back, with a line saying so                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           |
| `capacity-pipe-guard`   | PreToolUse (`Bash\|Monitor`), 10 s                                                                   | A pipe out of a capacity check (`t3-capacity 2048 \| tail -1 && heavy-step`): the pipe hides the check's NOT OK exit                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | Passes (exit 1, "hook skipped, commands are NOT checked")                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                         |
| `memory-index-guard`    | PreToolUse (`Write\|Edit\|MultiEdit`) and PostToolUse (`Write\|Edit\|MultiEdit\|Bash\|Monitor`), 5 s | An auto-memory index (`<project>/memory/MEMORY.md`) over its budget: a write that would make it too big (Pre), or one that did, through any tool (Post, once per change)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        | Passes (exit 1, with a line)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `bg-guard`              | Stop, 5 s                                                                                            | Ending a turn while a Bash command the agent started in the background still runs (the end of it may never wake the agent); the reason names the PIDs and a wait on them (`while kill -0 <pid> 2>/dev/null; do sleep 30; done`) that `poll-loop-guard` lets through. At most `maxBlocks` times per session                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      | Passes (exit 1, with a line)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `agent-slots`           | UserPromptSubmit and Stop, 5 s                                                                       | Only for the orchestrator sessions listed in `sessionsFile`: adds "agents running, slots free, ready queue" as context (the count is T3's slot gate's when `t3ServerState` is set); blocks a stop once while slots are free and the ready queue has items                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       | Passes (exit 1, with a line)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `facts-hook`            | SessionStart and PreCompact, 5 s                                                                     | Nothing; it adds context: at session start the things in the state tables for the session and "check the state table before diagnosing or redoing something" (`facts <words>`); before compaction, keep the things' names, not their rows. See [FACTS.md](FACTS.md)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                             | Passes (exit 1, "the state tables are NOT shown")                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                 |
| `poll-loop-guard`       | PreToolUse (`Bash`), 5 s                                                                             | A foreground loop that checks CI, a pull request, a file or a job and sleeps inside that same loop, too long (`while ! gh pr checks 12; do sleep 60; done`, `sleep 300; gh run view`, `gh run watch`, `watch -n 60 gh ...`); a retry loop with no check inside it passes; the reason names the wait tool that fits (CI: push and stop or `watch_pull_request`; a job or a file: `run_in_background` + `t3_background_wait`, or Monitor with an until-condition); also (foreground or background) a `pkill -f P`, `kill $(pgrep -f P)` or `pgrep -f P                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            | xargs kill` whose pattern is in the command's own text, which kills the shell running it (exit 143/144); the reason says to bracket a letter (`'[v]itest'`) or kill by PID. A wait on the agent's own background job passes, in a few exact forms only: `[ -s F ]`-style tests, or grep/tail/head/cat/wc/ls/stat with listed options, on its `tasks/<id>.output`file F (Claude Code's folder for its own session, in plain characters, no`..`, not under /proc or /dev, its folder there now and no symlink in it; grep's `-e PATTERN`, `--regexp PATTERN`and`--`allowed);`kill -0`, `ps -p`(no other selector),`[ -d /proc/<pid> ]`or`tail --pid`on a PID in its own process tree or`$!`after a plain top-level`cmd &`(in a`while`condition also a PID of a job that has ended, also inside `timeout N bash -c '..'`). Anything beside them, find, rg, jq, a variable set twice, in a branch or a subshell (`f=F | true`), or in a command that also runs `source`/`.`/`eval`/`trap`, sets `BASH_ENV`, or sets a name built at run time (`declare "$n=x"`, `printf -v "$n"`) keeps the refusal. A Monitor (Claude Code runs this hook for it with tool_name`Bash`; the guard finds the Monitor in the transcript) may wait on local files and jobs; a Monitor polling CI, a PR or any URL but localhost is still refused | Passes (exit 1, "wait loops and self-kills are NOT checked") |
| `read-size-guard`       | PreToolUse (`Read`), 5 s                                                                             | A Read with no offset and no limit whose text (its first 2000 lines) is over `readSize.maxChars` characters; the reason says `grep -n`, then Read that range, or `allow_large: true` for a whole file that is really needed                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     | Passes (exit 1, "Read sizes are NOT checked")                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `batch-nudge`           | PostToolUse (`Read\|Grep\|Glob\|LS\|NotebookRead\|Bash`), 5 s                                        | Nothing; it adds one line of context after every `batchNudge.afterTurns` turns in a row that each made one read-only call: put the next independent reads in one call                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                           | Passes (exit 1, "no batching hint")                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                               |
| `leak-guard`            | PreToolUse (`Bash\|Monitor`; the MCP GitHub post tools), 10 s, `onFailure: block`                    | A post or a push (`gh` that writes, `git commit\|push\|tag`, curl to github; also behind `env -u`, `sudo -u`, `bash -c`; an MCP `create_issue`, `comment_on_issue` or `pull_request_*` call) to a guarded repo whose text, read files or pushed commits match a line of the private pattern file: nothing personal in the public fork. See [LEAK.md](LEAK.md)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   | **Refuses** (exit 2), as `actions-disable-guard`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `rule-guard`            | PreToolUse (`Bash\|Monitor`), 10 s                                                                   | Written rules that cost a lot when broken once (#1220), one pattern each: a CI-skip marker in a commit message (`git commit -m`, `-F`, `gh pr merge --subject`; quoted in prose too), `git stash` that changes the stash (one stash list serves every worktree of the clone), a T3 CLI that is not the running server's (`ruleGuard.t3Binaries`), a write to an upstream repo (`ruleGuard.upstreamRepos`: gh, also with no `-R` where gh picks the clone's upstream remote, `git push`, curl to its API), a whole-repo run (`ruleGuard.heavyCommands`: knip, `vp test`, `vp run -r test`, `vp check` with nothing that narrows it; also a package script that runs one, like the root's `vp run tc`), and an unquoted heredoc whose text holds backticks (they run). The reason says the fix; text that only mentions a command passes; `ruleGuard.off` turns a rule off                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| `budgeted-files-guard`  | PreToolUse (`Write\|Edit\|MultiEdit`), PostToolUse (`Bash\|Monitor`) and SessionStart, 5 s           | A change to a generated part of a budgeted file (it names the part's sources: change those), a write that puts a budgeted file over its cap (a capped-notes file: `budgeted-files roll NAME` first), a write to a rolled-notes archive (Pre); the same found after a shell command, once per change (Post). At session start it runs the generator in the background. See [Budgeted files](#budgeted-files)                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |

How each hook answers is what Claude Code reads: PreToolUse refuses with exit 2 and the reason on stderr. PostToolUse
and Stop block with `{"decision": "block", "reason": ...}` on stdout. UserPromptSubmit and SessionStart add `additionalContext`; PreCompact
prints text that is added to the compaction instructions.
Exit 0 with nothing on stdout means pass. The messages and exit codes are the same as these hooks had before they
moved into this kit, so an agent sees no change. Each hook's file says what it reads and what it does not, and where
its tests are.

**Why two fail closed and the others open.** `actions-disable-guard` guards against a step that cannot be undone
by an agent (Actions turned off on a repo), and `leak-guard` against one that cannot be taken back at all (a
personal detail posted to a public repo keeps its edit history). If one is gone or broken, refusing every Bash command is the safe answer,
and the message says so. The other ten guard mistakes or only add context. Refusing every call because a helper is gone would stop all
work on the machine. The settings entry does both (`agent-guards hooks` prints it):

```sh
# closed
g=/usr/local/bin/actions-disable-guard; [ -r "$g" ] && [ -s "$g" ] || { echo "actions-disable-guard: $g is missing or empty: every Bash and Monitor command is refused until it is back" >&2; exit 2; }; f=/usr/local/bin/agent-guards-fast; [ -r "$f" ] && [ -s "$f" ] || f=; /usr/bin/python3 -IBS ${f:+"$f"} "$g" || { echo "actions-disable-guard: the guard failed (exit $?): the command is refused" >&2; exit 2; }
# open
g=/usr/local/bin/capacity-pipe-guard; [ -r "$g" ] || { echo "capacity-pipe-guard: $g is missing: hook skipped, commands are NOT checked" >&2; exit 1; }; f=/usr/local/bin/agent-guards-fast; [ -r "$f" ] && [ -s "$f" ] || f=; exec /usr/bin/python3 -IBS ${f:+"$f"} "$g"
```

A hook that runs past its timeout is ended by Claude Code. For the open hooks the call then goes on. The
`actions-disable-guard` entry sets `"onFailure": "block"`, so a timeout or a hook that cannot start refuses the
call. Claude Code honours `onFailure` from version 2.1.295 on; an older one ignores it, and there a hook that fails
or times out lets the call run, so run 2.1.295 or later. The guard also answers by itself within 5 s of its start (it
refuses when it runs out of time with a guarded word unread), well inside its 10 s.

**The fast path** (#1094). Every Bash call runs actions-disable-guard, capacity-pipe-guard, leak-guard, memory-index-guard and rule-guard.
A Python script is compiled on every start, and actions-disable-guard is 5,000 lines: ~55 ms a call on an idle
machine, far more under memory pressure, up to the timeout that refuses the call. So their entries start the hook
through `agent-guards-fast` (bin/, [lib/agent_guards/fast.py](lib/agent_guards/fast.py)) when it is there. It reads
the event and passes the call itself only where the hook surely passes it without a word (the guard's own fast exit
for a command of plain words, [quick.py](lib/agent_guards/quick.py), a checked copy of it; no capacity command's
name in the text; no posting program (gh, git, curl, wget, http, xh) named in it; none of the programs rule-guard reads and no heredoc; no Write to a `MEMORY.md`, an index unchanged since the session's state file). Everything else,
and anything odd (a broken event, a machine file problem to report), runs the hook file on the same event. Its
bytecode is the one the installer wrote in the version copy (`versions/<sha>/bin/__pycache__/`, in the manifest): the
link `/usr/local/bin/<hook>` is resolved first, and only a checked-hash `.pyc` of exactly that file's text, owned
like it and writable by no one else, is used (`fast.hook_code`); a `.pyc` beside the link is never looked at.
Anything else is compiled from the source as before: same answers, ~30 ms slower for actions-disable-guard. That
includes bytecode of another Python: the installer compiles with the Python that runs it (`/usr/bin/python3` by its
first line), so an install run by another one, or a Python upgrade, means compiling from source until the next
`agent-guards-install install`. Reading the event and the fast check have 3 s (an alarm, as the guard's own read
has); past that the hook answers on its own clock (the guard refuses at its 5 s budget). Without
`agent-guards-fast`, or with an empty one, the entry runs the hook as before. Python runs with `-S` (no site; the
hooks use the standard library only). `tests/fast.test.py` runs the hooks' test cases both ways.

**Tools.** The Bash and Monitor tools both run shell text (`tool_input.command`), so the command hooks match both.
`agent-guards check` fails a hook that is wired for Bash only (MISSING ... Monitor).

**Comments.** A shell comment in a file the guard reads for `CLAUDE_CODE_SIMPLE` (`~/.bashrc` and the other start
files, a sourced file) is no command, as the shell reads it: `# export CLAUDE_CODE_SIMPLE=1` there no longer refuses
every `claude -p`. Everything else keeps its comments: the command's own text (it can read them back from
`$BASH_EXECUTION_STRING`), and Python, JS and other code, inline (`python3 -c`, `node -e`), in a script file or in a
heredoc. A guess at another language's comments was a way past the guard (#1108), so those are read whole.

**Nested agent sessions.** Managed hooks run in every Claude Code session, a nested `claude -p` too, whatever its
own settings say (`disableAllHooks` in a user's or a `--settings` file does not turn managed hooks off). A bare
session (`claude --bare`, `CLAUDE_CODE_SIMPLE`) and Codex (`codex`, `codex exec`, `codex review` ...) run none of
them, so `actions-disable-guard` refuses starting one (`codex login`, `logout`, `help`, `completion`, `mcp` (setup,
not a session; `mcp-server` is refused) and `--version` pass). `claude --safe-mode` is refused too: it runs managed
hooks, but not hooks a user wired by hand in user settings (the `agent-guards hooks` route, below). The guard knows
claude and codex by name, by their program path (`.../claude/versions/<v>`, the `@anthropic-ai/claude-code` and
`@openai/codex` packages), as a link to or a copy of the installed program, through `npx`, `bunx`, `pnpm dlx`, `npm
exec`, `bun x` and `node <their cli>`, behind `$(which claude)`, and inside `python -c`, `node -e`, `at`,
`systemd-run` and the other wrappers it reads for `gh`. It sees `CLAUDE_CODE_SIMPLE` in the command, through `env
-S`, in a file the command sources, in `BASH_ENV` or `--rcfile`, and in the agents' user's shell start files
(`~/.bashrc` ...; files those read in turn are not followed). This is a list of forms, so it is not complete: see
the next section.

**The owner's approval.** Only the owner can let one refused command through, as root, in the folder the command
will run in (or with `--cwd DIR`):

```sh
sudo agent-guards approve --hours 1 --command 'gh workflow disable ci.yml -R owner/repo'
#   prints a code; keeps only hashes of the code and the command, the folder and the end time, in a root-owned file
sudo agent-guards approve --revoke    # ends it now
```

The approval is for that one command (compared after taking the marker off its end; runs of blanks count as one),
run in that folder, once, before the end time. The agent runs it with `#owner-approved:actions-disable:<code>` at its
end. The first run records the use in the guard's state folder (`actionsDisable.stateDir`); a second run, or any
other command carrying the code, is refused. So a code an agent sees in a transcript, the app's database or `ps`
opens nothing else. A new `approve` replaces the approval before it; an approval file of an earlier draft (version
1, not bound to a command) is no approval. The use record lives in the agents' user's folder (the hook runs as that
user): an agent that sets out to can remove it, and then can only repeat the approved command in that folder until
the end time. The file is
`/etc/fork-kit/agent-guards-approval.json` (read under the machine file's rules: root-owned, not writable by group or
others, no link), at most 24 hours. An earlier draft used a session environment variable; every nested session
inherited it, so it is not read any more. Anyone who can become root without a password (sudo `NOPASSWD`, the
`docker` group) can write the file: `agent-guards self-check` warns about both for the agents' user.

## Ready-made commands

Commands for what agents otherwise rebuild as long pipelines, each costing several turns (#1094). Linked beside the
hooks in `/usr/local/bin/` by the installer; each prints its usage with `--help`.

| Command                 | What it does                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                        |
| ----------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `fork-lens-packet <pr>` | Writes one Markdown file for a review lens and prints its path: the title and body, the comments, reviews and inline review comments (newest first, 20; ones GitHub hid are named, not quoted), base, merge-base and head SHAs with the check to make before posting, the base's `.github/fork-lens-*.md` whole (questions and report rules; a pull request that changes one is flagged), the state question (runs again / stops half-way / old or empty state) with the files that store data, migrate or retry by path and word rules, the linked issues (Fixes / Part of #N, at most 10, first 3000 characters and their newest 5 comments), the tests added or changed, each touched file's touched lines with 20 lines of context from the head, and the diff merge-base..head |

`fork-lens-packet` runs in a clone of the repository (or `-C DIR`, also a subfolder: git and gh run at the repository's top, so without `-R` gh asks that clone's repository) and fetches the pull request's head and base when
they are not there. The file goes to the temp folder's `fork-lens-packet/` (or `--out-dir`), never inside the
repository, and only into a folder of the user's own that no one else can write to. The diff and the touched lines
are each cut at 200000 characters (`--max-diff`, `--max-context`), on a line, with a note naming the full command.
The file name is `<owner>-<repo>-pr<N>-<head>.md` and it holds nothing time-dependent, so a second run at the same
head writes the same bytes to the same path (written to a temporary file first, then renamed: a run stopped half-way
leaves the old packet or none). The text of the pull request, its comments, its issues and the lens files is quoted (`> `), and paths, titles and
file lines with line breaks or control characters are escaped, so none of it reads as one of the packet's headings. Code: [lib/agent_guards/lenspacket.py](lib/agent_guards/lenspacket.py); tests:
`tests/lens-packet.test.py`.

## What the guards are and are not

The guards stop **mistakes and casual misuse** by an agent: a command typed from habit, a step copied from an old
note, an agent that takes a short cut it was told not to take. Each refusal says why, and the agent goes another
way. They are **not a security boundary against a hostile agent**. They read shell text before it runs, and text
can always be built so that no reader sees what it does until it runs: words made at run time, a program the guard
does not know (another agent program, a script, an MCP tool that starts a session), a file read by a file the
command sources. A guard that claimed to stop those would be claiming more than the code does.

The real boundary is **the GitHub permissions of the token the agent holds**. The recommended setup: give agents a
fine-grained token for the repos they work on, without the Actions (write) and Administration (write) permissions,
so turning off a workflow, Actions, or a ruleset fails at GitHub whatever command asks for it; keep the token that
can do that with the owner. The guards then catch the mistake earlier, with a reason, and the token holds when they
miss one.

## Settings (the machine file)

Every key is optional. With no machine file, or no `"agent-guards"` section, each hook uses the defaults below.
These are the values the hooks had before. The file is `/etc/fork-kit/machine.json`
([common/machine_file.py](../common/machine_file.py): owned by root, not writable by others, so an agent cannot
change a guard's facts). Each hook reads only its own part (`actionsDisable`, `capacityPipe`, ...). A key in it that
is broken (a wrong type, a bad path) keeps its default; an unknown key is ignored; a bad `refuseScripts` row is
dropped and the good rows kept (the same for a bad `facts.projects` or `facts.records` row). The hook says so to the agent (a `systemMessage`, and context for PreToolUse) and on
stderr, on every call it handles, until the file is fixed: loud on purpose. A Bash call can carry the note more than
once, once from each hook that has a problem in its part (`actionsDisable` and `capacityPipe` before it,
`memoryIndex` after it). A broken or unknown part of another hook changes nothing for it. `agent-guards self-check`
checks the whole section strictly and names every problem.

The three speed hooks (`poll-loop-guard`, `read-size-guard`, `batch-nudge`, #1150) are stricter: they guard speed,
not safety, so a part of theirs that cannot be used as written turns that hook off (it lets every call through, and
says so the same loud way, once a session for each hook, #1151), and so does a lib that cannot load. A machine file from before them (no `pollLoop`,
`readSize` or `batchNudge` part) gives their defaults, with the hooks on.

| Key                                | Default                                                        | What it is                                                                                                                                                                                                 |
| ---------------------------------- | -------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `actionsDisable.stateDir`          | `~/.local/state/actions-disable-guard`                         | The refusal log (`log`) and a parse cache                                                                                                                                                                  |
| `actionsDisable.refuseScripts`     | `[]`                                                           | `{"name": "garden.py", "flag": "--fix", "why": "..."}`: also refuse running that script with that flag (a project's own tool that disables workflows)                                                      |
| `capacityPipe.commands`            | `["t3-capacity"]`                                              | The capacity checks: commands that answer OK (exit 0) or NOT OK (exit 1)                                                                                                                                   |
| `memoryIndex.maxChars`             | `6000`                                                         | Characters in the whole index at most                                                                                                                                                                      |
| `memoryIndex.maxLine`              | `160`                                                          | Characters in one line at most                                                                                                                                                                             |
| `memoryIndex.stateDir`             | `~/.cache/memory-index-guard`                                  | One file per session: the index as last seen                                                                                                                                                               |
| `bgGuard.skipSessionsFiles`        | `[]`                                                           | Files of session ids (one per line, `#` comments) that are never blocked, such as orchestrators that are woken another way                                                                                 |
| `bgGuard.maxBlocks`                | `3`                                                            | Blocks per session at most, so a background job left on purpose never loops                                                                                                                                |
| `bgGuard.stateDir`                 | `~/.local/state/bg-guard`                                      | One block count per session (raised under a lock)                                                                                                                                                          |
| `agentSlots.sessionsFile`          | `""` (the hook does nothing)                                   | The orchestrator session ids it acts for                                                                                                                                                                   |
| `agentSlots.queue`                 | `""`                                                           | A markdown file; the ready list is the `- ` lines under `readyHeading`                                                                                                                                     |
| `agentSlots.readyHeading`          | `"## Ready"`                                                   |                                                                                                                                                                                                            |
| `agentSlots.maxAlive`              | `10`                                                           | Agent processes at most (the limit too when T3 sets no machine limit)                                                                                                                                      |
| `agentSlots.processName`           | `"claude"`                                                     | The process name that is counted                                                                                                                                                                           |
| `agentSlots.note`                  | `""`                                                           | Extra text for the context line (a build-agent limit, say)                                                                                                                                                 |
| `facts.dirs`                       | `[]`                                                           | State tables for every session: a table file, or a folder whose `STATE.md` is the table ([FACTS.md](FACTS.md))                                                                                             |
| `facts.projects`                   | `[]`                                                           | `{"match", "dirs", "text", "name"}`: more tables for one project (`match`: its remote as `host/owner/repo`, or a folder; `name`: its record folder)                                                        |
| `facts.staleDays`                  | `30`                                                           | `facts --check` reports a row whose `Updated` is older                                                                                                                                                     |
| `facts.maxRows`                    | `60`                                                           | `facts --check` reports a table with more rows                                                                                                                                                             |
| `facts.indexLines`                 | `40`                                                           | Things the session-start context shows at most                                                                                                                                                             |
| `facts.indexChars`                 | `4000`                                                         | Characters of the whole session-start context at most                                                                                                                                                      |
| `facts.records`                    | `[]`                                                           | `{"path", "projectsDir", "shared"}`: record repos that `facts <words>` searches after the tables ([FACTS.md](FACTS.md))                                                                                    |
| `pollLoop.enabled`                 | `true`                                                         | `false` turns `poll-loop-guard` off                                                                                                                                                                        |
| `pollLoop.maxSleepSeconds`         | `120`                                                          | A command with a check whose sleeps add up to more is refused                                                                                                                                              |
| `pollLoop.loopSleepSeconds`        | `5`                                                            | A `while`/`until` loop with a check that sleeps this long a round, or longer, is refused (a CI check: any sleep)                                                                                           |
| `readSize.enabled`                 | `true`                                                         | `false` turns `read-size-guard` off                                                                                                                                                                        |
| `readSize.maxChars`                | `20000`                                                        | Characters a whole-file Read may return at most                                                                                                                                                            |
| `batchNudge.enabled`               | `true`                                                         | `false` turns `batch-nudge` off                                                                                                                                                                            |
| `batchNudge.afterTurns`            | `3`                                                            | The hint comes after this many one-read turns in a row, and again after every this many more                                                                                                               |
| `batchNudge.tailBytes`             | `1048576`                                                      | Bytes at the end of the session's transcript it reads                                                                                                                                                      |
| `batchNudge.readOnlyTools`         | `["Read", "Grep", "Glob", "LS", "NotebookRead"]`               | Tools whose call counts as a quick read                                                                                                                                                                    |
| `batchNudge.readOnlyCommands`      | `cat`, `grep`, `sed`, `git`, ... (config.py)                   | Bash commands that only read (no redirection to a file, no `sed -i`, no `find -delete`; git only with a read subcommand)                                                                                   |
| `leakGuard.patternsFile`           | `/etc/fork-kit/leak-patterns`                                  | The private pattern file ([LEAK.md](LEAK.md)); never inside a repo                                                                                                                                         |
| `leakGuard.maxPushBytes`           | `20000000`                                                     | A push with more changes than this is refused unread (push fewer at once)                                                                                                                                  |
| `leakGuard.repos`                  | `[]`                                                           | The public repos (`owner/name`, globs) whose posts and pushes are checked; empty: every repo                                                                                                               |
| `agentSlots.t3ServerState`         | `""` (count processes)                                         | The T3 home's `userdata/server-runtime.json`: the count is then T3's own (`server.agentSlots`), from `agent-slots.json` beside it; a stale or unreadable one falls back to processes and the line says why |
| `ruleGuard.off`                    | `[]`                                                           | rule-guard's rules to turn off: `ciSkip`, `gitStash`, `t3Cli`, `upstream`, `heavy`, `heredoc`                                                                                                              |
| `ruleGuard.upstreamRepos`          | `[]`                                                           | Repos (`owner/name`, globs) no command may write to; empty: the `upstream` rule does nothing                                                                                                               |
| `ruleGuard.t3Names`                | `["t3"]`                                                       | The names of the T3 CLI                                                                                                                                                                                    |
| `ruleGuard.t3Binaries`             | `[]`                                                           | The running server's own T3 binary (by its real path), the only one allowed to run; empty: every T3 CLI run is refused (`--version`, `--help` pass)                                                        |
| `ruleGuard.heavyCommands`          | knip, `vp test`, `vp run -r test`, `vp check`, ... (config.py) | `{"words": [...], "scopedBy": [...], "why": "..."}`: whole-repo runs; refused unless an argument that is no flag, or a `scopedBy` flag, narrows them                                                       |
| `budgetedFiles.stateDir`           | `~/.local/state/budgeted-files`                                | Per file: a lock, what the generator last wrote, the archives it made; `hand-edits/` (copies of hand-edited files); `sessions/` (the hook's last look per session)                                         |
| `budgetedFiles.minIntervalSeconds` | `60`                                                           | The session-start run is skipped when the last run is newer                                                                                                                                                |
| `budgetedFiles.files`              | `[]`                                                           | The budgeted files ([Budgeted files](#budgeted-files)); a bad row is left out                                                                                                                              |

Paths are absolute or start with `~/` (the home of the user the hook runs as). An example is in
[machine.example.json](../common/machine.example.json).

### Harness speed settings (`harnessEnv`)

With `--settings` the drop-in also carries an `"env"`: Claude Code environment variables for every session on the
machine, so tool outputs stay small (fewer compactions) and a stuck request does not hold an agent for 10 minutes.
Each variable is in the Claude Code docs ([env-vars](https://code.claude.com/docs/en/env-vars)). Defaults
(`agent_guards.config.HARNESS_ENV`):

| Variable                 | Default  | Claude Code's own default, and why                                                                                                                                                                                                                 |
| ------------------------ | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `BASH_MAX_OUTPUT_LENGTH` | `12000`  | 30000 characters of Bash output read back (the `bashOutputMaxChars` setting wins over it)                                                                                                                                                          |
| `MAX_MCP_OUTPUT_TOKENS`  | `15000`  | 25000 tokens of an MCP tool's answer; over it the answer goes to a file and the agent needs one more Read. A `t3_thread_read` page (at most 30000 bytes, about 7500 tokens) fits twice                                                             |
| `API_TIMEOUT_MS`         | `300000` | 600000. The time a request has to get its response headers; it also caps the first-byte watchdog of a large request (which otherwise grows with the request) and bounds a whole non-streaming fallback answer, so it stays at 5 minutes, not lower |
| `DISABLE_AUTOUPDATER`    | off      | Claude Code updates itself in the background. The kit ships no update path, so turning that off would keep a machine on its version, security fixes too: set it to `"1"` only on a machine that updates Claude Code another way                    |

A machine changes them in its machine file, as rows (not an object keyed by the name: the machine file refuses keys
that look like a secret, and `MAX_MCP_OUTPUT_TOKENS` is one):

```json
"agent-guards": { "harnessEnv": [{ "name": "API_TIMEOUT_MS", "value": "400000" },
                                 { "name": "BASH_MAX_OUTPUT_LENGTH", "value": null },
                                 { "name": "DISABLE_AUTOUPDATER", "value": "1" }] }
```

A row's value (text or a whole number) replaces the default, `null` takes the variable out, and any other variable
name can be added, except:

- a name that looks like a secret (the drop-in is readable by every user);
- a variable T3 sets for each session it starts: `CLAUDE_CODE_PROMPT_CACHE_TTL`,
  `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL`, `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, and `FORCE_PROMPT_CACHING_5M`, which
  overrides both TTLs. Managed `env` wins over T3's per-launch env, and T3 does not read managed settings, so one here
  would silently replace T3's value and T3 would show the wrong one. Set those in T3.

Those, a bad row and a name given twice are left out and named by the installer and `agent-guards self-check`. With no
machine file, no section or no `harnessEnv`, the defaults apply; a machine file that cannot be read gives the
defaults too, with a warning (speed, not safety: the install goes on). The installer never replaces a value the
machine already sets in managed settings: a variable that `managed-settings.json` or another
`managed-settings.d/*.json` file sets is left out of the drop-in, and the installer says which. Managed `env` wins
over a user's or a project's `env` and over the variable in the shell, so a machine that wants another value sets it
here. A change takes effect on the next install (with no option, the last `--settings` choice is kept) and in
sessions started after it; until then `agent-guards self-check` names each variable where the drop-in and the machine
file differ. `--no-settings` removes the env with the hooks.

**State and logs.** Each hook keeps going when its state folder or log cannot be written (a full disk, a folder
that is not writable): the answer never depends on it. `memory-index-guard` writes its state whole (a temporary
file, then a rename). `bg-guard` counts under a lock, so two Stop hooks at once count two blocks.
`actions-disable-guard` appends one line per refusal. `agent-slots` and `facts-hook` write nothing; the three speed hooks write only an empty marker file per session in `~/.cache/agent-guards/notices` when the machine file is broken (so they say it once; kept 7 days).

## Install

As root, from a release commit of the fork (the shared [bootstrap](../common/bootstrap.sh) checks that it is on the
protected `ci-release` branch first):

```sh
sh fork-kit-bootstrap.sh --kit agent-guards --repo OWNER/FORK --sha RELEASE_SHA [--settings | --no-settings]
```

The installer ([sbin/agent-guards-install](sbin/agent-guards-install), on the shared
[kit_install.py](../common/kit_install.py)) copies the release to `/usr/local/libexec/agent-guards/versions/<sha>/`,
self-tests the copy, and links `/usr/local/bin/<hook>`, `/usr/local/bin/agent-guards`, `/usr/local/bin/facts`, `/usr/local/bin/leak-scan` and
the ready-made commands (`/usr/local/bin/fork-ci-why`, `fork-clone`, `fork-precheck`) to it. It is safe to run
again and to stop at any step. `facts` is a common name: when `/usr/local/bin/facts` is something other than the kit's
link, the installer leaves it alone and says so (a warning; the install goes on, and uninstall does not remove it or
wait for it to stop running). Installing a release from before `facts` was added leaves `/usr/local/bin/facts` as a
link to a file that is not there (`facts` then says "No such file") until a newer release is installed again or the
kit is uninstalled.

`--settings` also writes the hooks' entries as a Claude Code **managed settings drop-in**,
`/etc/claude-code/managed-settings.d/agent-guards.json`. Every Claude Code session of every user on the machine
reads it, and only root can change it. It is written after the links, so every hook it names is there. Sessions
already running keep the hooks they started with. `--no-settings` removes it; the choice is kept, so a run with
neither keeps the last one (a first install: no drop-in). The installer refuses to overwrite a drop-in of that name
it did not write.

Uninstall refuses while a settings file the kit did not write (a user's `~/.claude/settings.json`, or the project
`.claude/settings*.json` of a folder a running session works in) still names a hook: removing the file would make
that entry fail. Otherwise it removes the drop-in first, then refuses while a Claude Code session started before
that still runs (it has the hooks loaded); run it again when those have ended. It finds sessions by the real path of
their program (`/proc/<pid>/exe`, the script node runs), so a renamed link to Claude Code counts too. When it once
saw a hand-wired entry, or the drop-in was never on, every session older than the uninstall counts, since such a
session may have read an entry that is gone now. Run uninstall from a terminal: from inside a session that has the
hooks it refuses, because that session would lose them.
To take the hooks out of new sessions at once and keep the files, run the installer with `--no-settings` (the
rollback).

Without `--settings`, put the entries in a settings file by hand: `agent-guards hooks` prints the `"hooks"` object.
A hook that is in both the drop-in and a user's settings runs twice. That is harmless for the refusing hooks, but
`bg-guard` then counts two blocks per stop, so remove the old entries soon after.

## Check

```sh
agent-guards self-check                      # the machine file section, the hook files and links, the drop-in, an open approval, ways to root
agent-guards check                           # run every hook wired in the drop-in: one case it must refuse, one it must pass
agent-guards check --settings ~/.claude/settings.json      # the same for hooks wired in any settings file
agent-guards-install self-check              # the installed files are the ones the installer wrote
```

`check` runs each wired command the way Claude Code does (`/bin/sh -c`, the event on stdin) and prints PASS or FAIL
for each case, and MISSING for a hook that is not wired. It changes nothing on the machine: the memory index and the
sessions are made up in a temporary folder, the hooks run with `HOME` there (their logs and caches go with it), and
the state files in configured folders are removed afterwards. For `bg-guard` it starts a `sleep` in the background
under a stand-in parent named `claude`. As root, `check --settings FILE` reads the file only when it is safe to run
what it names: root-owned, not writable by group or others, no link on the way.

## Budgeted files

Files that agents load or rely on (an orchestrator's state file, its queue, a decisions file, the memory index) grew
far past their limits because agents appended to them by hand. A budgeted file is kept small by tooling instead:
`budgeted-files` (the command) writes or rolls it, and `budgeted-files-guard` (the hook) refuses the hand edits that
would break its budget. The files are listed in the machine file, `budgetedFiles.files`, one row each with a `name`, a
`kind` and, but for a memory index, a `path` and a byte cap `maxBytes`:

- **`generated`**: `parts`, each `{"name", "heading", "maxLines" (30), "sources"}`. A part sits between two marker
  lines (`<!-- budgeted-files:<part> begin ... -->`, `<!-- budgeted-files:<part> end -->`); text outside them is
  hand-written and kept. `budgeted-files generate` writes each part from its sources, one `line` per item (a template
  of `{field}` names, dotted for nested fields), with `- +N more` past `maxLines` and fewer lines while the file is over
  its cap. A source is a folder of JSON files (`{"type": "dir", "path", "glob": "*.json"}`: the slot filler's `queue/`
  and `queue/started/`; fields `_file` and `_age` are added), or open PRs or issues with a label
  (`{"type": "prs" | "issues", "repo", "label", "limit": 100}`; a PR's `{checks}` is green, red, pending or no checks,
  of the check named `check` or of all). Every source takes `where` (`{"field": [values]}`: only those items) and `sort`
  (a field, `-` before it for the largest first). An agent never edits a part: the hook refuses it and names the source.
  The generator runs from a user timer (`systemd/budgeted-files.timer`, every 2 minutes: `systemctl --user link` both
  units from the installed copy, then `systemctl --user enable --now budgeted-files.timer`) and at session start.
- **`capped-notes`**: hand-written notes, each starting at a line that matches `noteStart` (`^## `), the newest
  `last` (appended) or `first`. The hook refuses a write that puts the file over its cap (one that makes it smaller
  passes). `budgeted-files roll NAME` moves the oldest notes to `<archiveDir>/<stem>.archive-<date><ext>` (`archiveDir`:
  `archive/` beside the file), keeping the newest under `keepBytes` (3/4 of the cap). Archives are read-only, never
  loaded, and never deleted by the kit; the hook refuses a write to one, and `check` names one that is gone.
- **`memory-index`**: listed only, with `paths` (globs, default `~/.claude/projects/*/memory/MEMORY.md`):
  memory-index-guard keeps its own cap (`memoryIndex.maxChars`), and `budgeted-files check` reports it with the rest.

`budgeted-files check` prints each file's size against its cap and what is wrong (over, broken marker lines, a stale
part, an archive gone); exit 1 when anything is. `budgeted-files generate --print` lists every line of each part, uncut.

The state question, as the kit answers it:

| Case                               | What happens                                                                                                                                                                                                                  |
| ---------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| A run stops half-way               | Every write is a temporary file in the same folder, fsync, rename: the old file or the new one, never half. A roll writes the archive first and skips notes an archive already holds, so a roll run again moves nothing twice |
| Two runs at once                   | One lock per file (flock in `stateDir`): a second generate skips the file (the first writes the same text), a second roll waits up to 10 s                                                                                    |
| Run twice                          | The file is written only when its text changed (no time in it), so a second run leaves it as it is                                                                                                                            |
| A source that cannot be read       | The part keeps its last good text with a `> stale:` line that names the source and when it first failed; `check` reports it                                                                                                   |
| An old source                      | A `dir` source with `freshFile` (the slot filler's last-run file, say) older than `staleAfterMinutes` (10) gets a `> note:` line                                                                                              |
| An empty source                    | `- (none)`; a file of the folder that is not JSON is left out and named in a note                                                                                                                                             |
| A part a person edited by hand     | The generator writes it again from the sources and keeps the edited file in `stateDir/hand-edits/`; the hook blocks the session that did it, naming the source                                                                |
| Marker lines broken by hand        | The file is left as it is, `generate` exits 1 and `check` reports it until the lines are put back                                                                                                                             |
| A file changed while it is written | The rename happens only if the file is still as it was read; else it is read again (three tries)                                                                                                                              |

## General vs project

Everything in this kit is general. What a project or a machine adds is only its facts in the machine file: the
capacity command's name, the memory budget, the orchestrator's session file and queue, a script of its own that
must not run with a given flag, where its state tables are, and which files are budgeted (their paths, caps, parts
and sources: folders, repos and labels). The speed hooks' limits (how long a wait, how
big a Read, how many one-read turns) are machine settings with general defaults; the wait tools their messages name
(`t3_background_wait`, `watch_pull_request`) are the host's, with Claude Code's own Monitor and `run_in_background`
beside them. The tables themselves live with the machine or the
project they describe, never in the kit. Nothing in the hooks names a project, a person or a path of one machine.

## Ready-made commands

Pipelines agents used to rebuild each time, several turns each, as one command ([COMMANDS.md](COMMANDS.md), code in
[lib/agent_guards/kitcmds.py](lib/agent_guards/kitcmds.py); `<command> --help` for the usage):

- `fork-ci-why <pr>`: each failing required check on the pull request's head, its job link and only its log's error
  lines (ANSI colours and timestamps stripped). The PR is read from the fork (`-R` for another repository), never
  from the repository `gh` would pick, and its URL is the first line printed. Needs `gh` signed in.
- `fork-clone <name> [branch]`: a blob-less clone into the work folder (`$FORK_WORK_DIR`, else `~/work`); the install
  is offline from the package store when another clone there has the same `pnpm-lock.yaml` and its own installed
  `node_modules` (never a link to that clone's `node_modules`: a workspace's links would point into the other
  clone), else one install. Run again, it fast-forwards the checked-out branch when it is clean and has no commits of
  its own (else a note says it is left as it was) and installs again when `pnpm-lock.yaml` is not the one installed.
- `fork-precheck`: `vp fmt` and `vp lint` on the files changed against the base (the default base is fetched first,
  and the base's commit and age are printed); then the fork checks behind most "Fork checks" reds (every
  `run: node .github/scripts/fork-*.cjs` step of `.github/workflows/fork-checks.yml`, today the schema,
  upstream-files and seam checks; the workflow is the one list, and a script it names any other way fails closed),
  run as that workflow runs them, with the base
  branch's scripts and the same arguments (base: the merge-base, head: `HEAD`'s commits), printing only a failing
  check's lines (a check it cannot run fails; `--no-fork-checks` skips them); then the test files the change touches
  (a source file's own `NAME.test.*` beside it, else in the nearest `tests/` folder: its own folder's, then each one
  above), once `t3-capacity` says OK where it is installed. Only its exit 1 (NOT OK) gives exit 3, "run it again
  later", and only when no step had failed (then it is exit 1); any other exit of `t3-capacity` (2: a wrong call, as
  `--kind` to one that takes only MB) gives exit 2 and says so, or exit 1 when a step had already failed.
  `fork-precheck --push` is the step before every push ([agent rules](../../docs/fork/agent-rules.md)), runnable
  from a checkout without the kit installed (`fork-kit/agent-guards/bin/fork-precheck --push`): it fetches the base
  when it is a remote branch (a failed fetch fails), then checks only the committed files (what the push sends) with
  `vp fmt --check` (it writes nothing) and `vp lint`, and runs the fork checks; no tests, so no capacity check. A
  checked file with uncommitted changes fails: fmt and lint read the disk, not the commit. A stacked PR: `--base` its
  base branch. Exit 1 means CI would be red on one of these.

COMMANDS.md is a state table that `facts` reads on every machine with the kit, after the configured ones, so
`facts --index` and the session-start context list the commands with no setting ([FACTS.md](FACTS.md)).

**Run again, stopped half-way, old state.** The commands keep no state of their own. `fork-clone` reuses a folder
only when it is a clone of the same repository (another folder is left alone and named); it clones into
`.<name>.partial` and renames that to `<name>` only when the clone is complete, so a clone stopped half-way is removed
and made again on the next run (a lock, `.<name>.lock`, keeps two runs for one name apart), and a marker in the
clone's `.git` (`fork-clone-pending`) until its install has finished makes the next run install again; another
(`fork-clone-installed`) holds the sha256 of the `pnpm-lock.yaml` installed, so a branch with another lockfile is
installed again (a clone from before that record installs once more). A
`fork-precheck` stopped half-way has only formatted files in the working tree, as `vp fmt` would. With no
`t3-capacity` the tests run, with a note saying no capacity check was made.

## Tests

`tests/*.test.py`, run by the fork's CI (`.github/fork-ci-tests.txt`), with no root, no network and no installed
kit. They cover each hook's refuse and pass cases, and what happens when state is missing or old. That means: a
machine file that is missing, empty, garbled or not root-owned; a log or state folder that is missing or not
writable; two hooks at once; very long commands; and commands that only mention a guarded word (echo, a heredoc
into a file, a commit message). The settings entries are run as `/bin/sh -c` with the hook missing and with the
hook failing. `tests/fast.test.py` runs the hooks' cases through the fast path and through the hook, and expects the
same answer.
[tests/kitcmds.test.py](tests/kitcmds.test.py) runs the ready-made commands with stand-ins for `gh`, `vp`, `pnpm` and
`t3-capacity` on PATH and real git repositories in a temporary folder (no network).
