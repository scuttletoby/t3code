# provider-parity: flag fork-kit tools that guide or guard only Claude agents

Owner rule (12-18, permanent): everything that guides or guards agents applies to every provider T3 runs (Claude,
Codex, Antigravity/Gemini, and any later one). New agent tooling is cross-provider from day one.

`provider-parity` scans each `fork-kit/<kit>` folder (tests aside). A kit counts as **Claude-only** when it names a
Claude-only place or mechanism (`~/.claude`, `CLAUDE.md`, `CLAUDE_CONFIG_DIR`, managed settings, Claude Code hook
events such as `PreToolUse`) and never names another provider as a whole word (Codex, Gemini, Antigravity, OpenCode,
Cursor; `endCursor` or a bare `AGENTS.md` does not count).

- A Claude-only kit not in [`claude-only.json`](claude-only.json) fails: deliver it to every provider (for rules:
  [`agent-rules-sync`](../agent-rules-sync/README.md); Codex reads `~/.codex`, Antigravity and Gemini `~/.gemini`), or,
  if it truly has no counterpart (a Claude account login), list it with the reason, where the reviewer sees it.
- A listed kit that is no longer Claude-only, or is gone, fails too: drop its line.
- The list only shrinks: a kit listed now but not in the base's copy fails. The base is the merge commit's first
  parent when HEAD is one (a pull request's CI checkout), else the merge base with `origin/main`, or `--base <rev>`.
  With no base or no list there yet, that one comparison is skipped with a note.

It is a coarse first line, per kit: a kit that already names another provider passes even when one new part of it is
Claude-only. Reviews ask the question for those, and the 12-18 cross-provider audit covers the kits that exist.

```sh
fork-kit/provider-parity/provider-parity            # exit 0 in step, 1 with findings printed
python3 -I -B fork-kit/provider-parity/tests/provider_parity.test.py
```

The test runs it on this checkout in Fork tests, so a pull request that adds a Claude-only kit goes red.
