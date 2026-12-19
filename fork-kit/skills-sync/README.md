# skills-sync: every coding agent on a machine sees the same project skills

A project keeps its agent skills (folders with a `SKILL.md`) in its repository. Each coding agent reads skills from
its own user folder, so a skill linked by hand into one agent's folder is missing for the others (a design agent on
Codex or Antigravity never sees a skill linked only for Claude Code). `skills-sync` links every skill of the
configured source folders into every agent's user folder, and keeps the links in step when skills are added,
moved or removed.

Python 3 standard library only; Linux and macOS (Windows needs extra rights for directory links: not supported
yet). Run it from a checkout of the fork or a copy of `bin/skills-sync`; `install` copies itself for the timer.

```sh
skills-sync apply   --config CONFIG [--dry-run] [--quiet]   # exit 1: a link failed, a source is missing, a skill is malformed
skills-sync check   --config CONFIG     # exit 1 when a link is due or a skill is malformed; writes nothing
skills-sync list    --config CONFIG     # each agent folder's entries, link targets and skill checks
skills-sync install --config CONFIG [--every 1h]   # Linux: systemd user timer + path unit, runs apply now
skills-sync uninstall                   # removes the units; the links stay
```

## The config

Kept outside the fork (project facts, private paths):

```json
{
  "version": 1,
  "sources": [{ "dir": "~/projects/app/Skills", "exclude": ["vendored-docs"] }],
  "onlyFor": { "account-switch": ["claude"] },
  "providers": { "claude": ["~/.claude/skills", "~/.claude-work/skills"] }
}
```

- `sources`: folders whose direct sub-folders with a `SKILL.md` are skills; the first source wins a name clash.
  Point it at a checkout that follows the main branch, not a worktree.
- `onlyFor`: a skill that only makes sense for some providers (the keys below).
- `providers`: replaces a provider's folder list (`[]` turns it off). Default folders:

| Key           | Folder                                               | Read by                                                                                                                   |
| ------------- | ---------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| `claude`      | `$CLAUDE_CONFIG_DIR/skills`, else `~/.claude/skills` | Claude Code                                                                                                               |
| `agents`      | `~/.agents/skills`                                   | Codex (its user folder; `~/.codex/skills` is deprecated), Gemini CLI, Antigravity 1.5.16+                                 |
| `antigravity` | `~/.gemini/config/skills`                            | Antigravity (wins over `~/.agents/skills` on a name clash); T3 links it into its private Antigravity profile and lists it |

Not written on purpose: `~/.codex/skills` (deprecated; also holds Codex's `.system` skills), `~/.gemini/skills`
(Gemini CLI reads `~/.agents/skills` as the same tier) and `~/.gemini/antigravity/skills` (legacy IDE folder).

## Where each agent looks (checked 2026-12)

- **Claude Code**: `~/.claude/skills/<name>/SKILL.md` (or `$CLAUDE_CONFIG_DIR`), project `.claude/skills`, plugins.
- **Codex** (`openai/codex` `codex-rs/ext/skills/src/host_roots.rs`): user `~/.agents/skills` and deprecated
  `$CODEX_HOME/skills`, system `$CODEX_HOME/skills/.system`, admin `/etc/codex/skills`, project `.codex/skills`
  and `.agents/skills` from the working folder up to the repository root. Directory links are followed (not for
  system skills), hidden folders are skipped, scan depth 6. `name` and `description` are required (max 64 and
  1024 characters); optional `agents/openai.yaml` for UI metadata.
- **Gemini CLI** (`docs/cli/skills.md`, `skillLoader.ts`): user `~/.gemini/skills` and `~/.agents/skills`,
  workspace `.gemini/skills` and `.agents/skills` (trusted folders only), one level deep; `name` and
  `description` required; `skills.enabled` / `skills.disabled` settings.
- **Antigravity** (agy 1.5.18, `antigravity.google/docs/skills`): user `~/.gemini/config/skills`, then
  `~/.agents/skills` (since 1.5.16), plus `~/.gemini/antigravity-cli/skills` and `~/.gemini/skills`; workspace
  `.agents/skills` (and `.agent`, `_agents`, `_agent`) up to the repository root. `description` required, `name`
  defaults to the folder name; at most 24,000 bytes of `SKILL.md` are preloaded.

`apply` and `check` hold each skill to the rules all four share: a front matter block with `name` (1-64 lowercase
letters, digits and hyphens) and `description` (at most 1024 characters); a warning when the name differs from the
folder or `SKILL.md` is over 24,000 bytes.

## Safe to run again, to stop, and on old state

- Only symbolic links are created, replaced or removed. A real file or folder is never touched; a name clash with
  one is reported as `kept`.
- A link is owned when the state file (`$XDG_STATE_HOME/skills-sync/links.json`) recorded it with its current
  target, or when it points straight into a configured source folder (so hand-made links into a source are adopted).
  Any other link, for example into a worktree, is kept and reported; it is owned again once it points into a source.
- An owned link is repointed when its skill moves to another source and removed when the skill is gone, excluded
  or not meant for that provider.
- A new link is made as a hidden temporary link and renamed over the old one, so a folder always holds the old link
  or the new one. A run stopped half-way leaves at most that temporary link (removed by the next run) and an older
  state file (rebuilt by the next run). Runs take a lock, so the timer, the path unit and a hand run never overlap.

## Timer

`install` (Linux) copies the tool to `$XDG_DATA_HOME/skills-sync/skills-sync` and writes three user units:
`skills-sync.service` (one `apply --quiet`), `skills-sync.timer` (2 minutes after boot, then every `--every`) and
`skills-sync.path` (runs it when a source folder gains or loses an entry, which is what a pull that adds or removes
a skill does). Running `install` again rewrites only changed units. Logs: `journalctl --user -u skills-sync`.

## Tests

```sh
python3 -I -B fork-kit/skills-sync/tests/skills_sync.test.py
```
