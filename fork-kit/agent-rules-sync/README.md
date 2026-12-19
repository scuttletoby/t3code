# agent-rules-sync: one source of global agent rules, in every coding agent's global instruction file

Each coding agent reads its user-wide rules from its own file: Claude Code `~/.claude/CLAUDE.md`, Codex
`~/.codex/AGENTS.md`, Gemini CLI and Antigravity `~/.gemini/GEMINI.md`. Rules written by hand into one of them reach one
provider on one machine; the others drift or never get them. `agent-rules-sync` writes ONE source of rules into every
provider's file on every machine, as a marked block, and keeps it in step on a timer.

Python 3 standard library only; Linux, macOS and Windows. Run it from a checkout of the fork or a copy of
`bin/agent-rules-sync`; `install` copies itself for the timer.

```sh
agent-rules-sync apply   --config CONFIG [--dry-run] [--force] [--quiet]   # exit 1: a file kept or a fetch failed
agent-rules-sync check   --config CONFIG     # exit 1 when a file is not in step, the rules are too long or the fetch failed
agent-rules-sync show    --config CONFIG [--provider P]   # what this machine's files get
agent-rules-sync install --config CONFIG [--every 1h]     # timer; runs apply once now
agent-rules-sync uninstall                  # removes the timer; the files stay as they are
```

## The source

One Markdown file kept outside the fork (it holds the owner's rules; [`rules.example.md`](rules.example.md) shows the
format). Every line goes to every machine and provider, except:

- `<!-- only machines=a,b providers=x,y -->` ... `<!-- /only -->`: only on those machines and/or for those providers
  (nestable; either key may be left out). Machine-specific rules (one host's capacity limits) live here, not in a
  per-machine copy.
- Other HTML comments on lines of their own (one line or several) are notes for whoever edits the source: left out.
- Inside a code block (` ``` ` or `~~~`) every line is text, comments and markers too.
- A `providers=` name that is not one of this machine's targets is reported (exit 1) and its part left out; the run
  goes on, since another machine may have that provider.

An unclosed part, an unknown key, an agent-rules-sync marker in the source or a result that is empty refuses the run
(exit 2) and writes nothing. Keep it short: every agent reads it on every call; over `maxBytes` (default 8000) for
one machine and provider, `apply` and `check` report it.

## The config

One small file per machine and user, also outside the fork ([`config.example.json`](config.example.json)):

- `machine`: this machine's name, matched against `machines=`.
- `source`: `{"file": "<path>"}` (a checkout on this machine; a change is picked up at once on Linux and macOS) or
  `{"github": {"repo": "owner/name", "path": "...", "ref": "main"}}`, fetched with `gh api` and the machine's own
  `gh` login. The last good copy is kept in the state folder (`source.md`): on a failed fetch the files stay as the
  last good copy made them and the run exits 1 (the timer's unit or task shows failed). `label` names the source in
  the block's first line.
- `targets` (optional): replaces one provider's list of files (`[]` turns it off), or adds a provider:
  `"opencode": ["~/.config/opencode/AGENTS.md"]` (the key is what `providers=` matches).
- `stateDir` (optional, default `~/.local/state/agent-rules-sync`): state, cache, backups and log.

Relative paths in the config are read from the config file's folder, and `~` is the home; `$VARS` are not expanded.
No environment variable picks a file or folder,
so the timer and a run by hand always use the same files, state and lock. When `CLAUDE_CONFIG_DIR` or `CODEX_HOME` is
set and its file is not in `targets`, `install` and `check` print a note: add it to `targets`.

## Where each agent looks (the default targets)

| key      | file                  | evidence                                                                                                                                                                                                                                                                                                                                                                                                                                                          |
| -------- | --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `claude` | `~/.claude/CLAUDE.md` | Claude Code memory docs: user memory `~/.claude/CLAUDE.md`, read in every project                                                                                                                                                                                                                                                                                                                                                                                 |
| `codex`  | `~/.codex/AGENTS.md`  | Codex docs (AGENTS.md): global guidance in the Codex home, before the project's files; an `AGENTS.override.md` there would be read instead, so keep none. T3's Codex shadow homes link every entry of `~/.codex` but `auth.json`, `auth.lock` and the models cache ([`CodexHomeLayout.ts`](../../apps/server/src/provider/Drivers/CodexHomeLayout.ts)), so they see the same file; a separate Codex home of an extra instance is one more file in `targets.codex` |
| `gemini` | `~/.gemini/GEMINI.md` | Gemini CLI docs: global context file `~/.gemini/GEMINI.md`. Antigravity (`agy`) reads the same global rules; T3 starts it with a private profile and links (Windows: copies, at every start) `~/.gemini/GEMINI.md` and `AGENTS.md` into it ([`antigravityAuthSupport.ts`](../../apps/server/src/provider/antigravityAuthSupport.ts) `linkAntigravityUserConfig`). Only `GEMINI.md` is written, so agy never reads the rules twice                                 |

A target that is a link is written through: the link stays, its target gets the block.

## How a file is written (the state question)

The block is `<!-- agent-rules-sync:begin generated from <label>: edit the source, not this block -->`, the rules,
`<!-- agent-rules-sync:end -->`. Text outside the block is never changed.

- **No file, or an empty one**: written with the block alone (folders made as needed).
- **A file written by hand (no markers)**: backed up, then the block goes on top and the hand text stays below it.
- **Runs again**: the same rules give the same bytes; nothing is written, not even the state file.
- **The source changed**: the block is replaced in place (backup first); text above or below it stays.
- **The block was edited by hand**: the tool keeps the digest of what it last wrote (`state.json`). A block that
  differs from it is kept, reported, and the run exits 1 (the timer's unit fails, so it is seen) until the edit
  moves into the source, or `apply --force` replaces it.
- **Two providers' files linked to one file**: reported, exit 1, not written (each provider gets its own rules).
- **Broken markers** (two begins, an end before the begin): kept, reported, exit 1; fix by hand.
- **Stops half-way**: each file is written as a whole new file next to it (temp file, then rename), so a file is
  either old or new, never half. A leftover temp file is removed on the next run. A lost or broken `state.json`
  makes a block already there count as ours (it carries the markers), and the next run records it again.
- **Two runs at once**: a lock in the state folder; the second waits (on Windows it retries every second). A file changed by someone else while the run
  read it is left alone (re-read just before the rename) and done on the next run.
- **Source missing, empty for this machine, or never fetched**: nothing is written; files keep their last good rules.
  Rules empty for one provider only: that provider is reported (exit 1), the others are written. Every provider's
  rules are made before any file is written, and `state.json` is saved even when a run stops on an error.
- Backups: `backups/<provider>-<hash>-<name>.<time>` in the state folder, the newest 5 per file.

## Install

`install` copies the tool to `~/.local/share/agent-rules-sync/`, runs `apply` once and sets a timer (`--every`, default
`1h`) that runs `apply --quiet --config <the config>`:

- **Linux**: systemd user units `agent-rules-sync.service` + `.timer`, and a `.path` unit on a file source (applies on
  every change of the source). Needs `loginctl enable-linger` for a user without a login session.
- **macOS**: a launchd agent `fork-kit.agent-rules-sync` (`StartInterval`, plus `WatchPaths` on a file source).
- **Windows**: a scheduled task `agent-rules-sync` for the user, repeating, run with `pythonw` and `gh` without a
  console window, also on battery. It uses the Python that ran `install` (outside a venv).

Running `install` again replaces the timer with the same one. `uninstall` removes it; the files and their blocks
stay. To remove the rules from a file, delete the block by hand after `uninstall`.

## Tests

```sh
python3 -I -B fork-kit/agent-rules-sync/tests/agent_rules_sync.test.py
```

They run the tool on a stand-in home in a temporary folder: fresh files and a second run that changes nothing;
machine and provider parts; a hand-written file, an empty file and a link; edits outside the block; a block edited by
hand (kept, then `--force`); a run stopped half-way (temp file left, state lost); broken markers; a bad, missing or
empty source; rules empty for one provider; relative config paths from another folder; notes, code blocks and a BOM
in the source; a GitHub source with a fake `gh` (no copy yet, fetched, fetched again with new text, fetch failing on
the cached copy); the Linux units with a fake `systemctl`. The macOS plist and the Windows task are only built as
text and looked at for their key parts here; neither `launchctl` nor PowerShell runs in the tests, so a real install
on each is the proof.

## General vs project

General: the tool, the source format and the defaults name no project, person or machine. Project and owner facts
(the rules themselves, the machine names, which repository holds the source) live in the owner's private source and
each machine's config. A provider T3 adds later is one `targets` entry, or a new default here when its global file is
known.
