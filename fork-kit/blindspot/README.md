# blindspot: file what the blind-spot explorer found, once, within a budget

The 11-21 audit found 22 gaps, but only because the owner asked. The blind-spot explorer (#869) is a scheduled agent
run that looks for what nobody asked about: repeated manual work, tools copied in more than one place, waste, and
slow or missing feedback loops. It writes what it found as a findings file; `blindspot file` is the only part that
writes to GitHub. It files each new finding as one labelled issue, never the same blind spot twice, at most a fixed
number per run, and when a run found nothing new it posts one short note instead of noise.

This is part 1: the format and the filing. The scheduled agent run that reads transcripts, CI history and the
repositories and writes the findings is part 2. No installer: run from a checkout of the fork. Python 3 standard
library; `file` runs `gh` with the caller's login (`issues: write` on the repository).

```sh
python3 -I fork-kit/blindspot/blindspot.py check findings.json
python3 -I fork-kit/blindspot/blindspot.py file findings.json --dry-run
python3 -I fork-kit/blindspot/blindspot.py file findings.json --max 5 --note-issue 869
python3 -I fork-kit/blindspot/blindspot.py plan findings.json --existing issues.json
```

| Command                           | What it does                                                                                                                                                          |
| --------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `check FINDINGS`                  | refuses findings that break the format: one line per problem on stderr, exit 1; nothing printed when they hold                                                        |
| `file FINDINGS`                   | reads the label's issues, files the new findings, prints one line per finding (`filed`, `known`, `over budget`); `--dry-run` reads only and prints what it would file |
| `plan FINDINGS --existing ISSUES` | what `file` would do, as JSON, from a saved `gh issue list --label blindspot --state all --json number,state,body`                                                    |

Options of `file` and `plan`: `--max N` (default 5) issues per run, `--label NAME` (default `blindspot`) the label
that marks the explorer's issues. `file` also takes `--note-issue N` (the issue that gets the quiet-run note; none:
the note is only printed), `--gh GH` (the `gh` command) and `--lock FILE` (see [one run at a time](#one-run-at-a-time)).
Every command takes `--deny FILE` (see [nothing personal](#nothing-personal-reaches-an-issue)).

Exit codes: 0 fine, 1 refused findings, a GitHub read or write failed, text that must not be posted, or another run
holds the lock, 2 the findings, `--existing` or the deny file cannot be read, are not JSON, the deny file is inside
the repository, or `--max` is below 0.

## Nothing personal reaches an issue

The issues are public, and the explorer reads transcripts and machines. So `check` refuses every text field
(`title`, `what`, `proposal`, `evidence[].what`, `evidence[].where`, `looked[].what`) and the `key` (it goes into the
body) that carries:

- a home path: a `home` or `Users` folder with a name after it, or `root`, anywhere in a path that starts at a root,
  behind any folders and with either slash: `/home/NAME`, `/Users/NAME`, `/root`, `/var/home/NAME`,
  `/mnt/c/Users/NAME`, `C:\Users\NAME`, `\\wsl.localhost\Ubuntu\home\NAME`, `\\wsl$\...`, `../home/NAME`,
  `file:///home/NAME`. A web link counts as a path too (`https://github.com/o/r/blob/main/home/x`): name the file
  as `home/x` instead. A `home` folder inside a relative path (`src/home/page`) is fine.
- an IPv4 address (with dots or dashes, glued to a word, with leading zeros: `ip-10-0-0-5`, `vm10.0.0.5`), an IPv6
  address, or an email address
- something shaped like a secret: `ghp_`/`gho_`/`ghu_`/`ghs_`/`ghr_` and `github_pat_` tokens, `sk-` keys, `AKIA`/`ASIA`
  keys, Slack `xox?-` tokens, private key blocks, a hex run of 32 or more characters (a 40 character commit id is
  allowed only as a word of its own: after a space, a bracket, a quote or `commit/`, so `token=<40 hex>` is refused)
  and a base64 run of 32 or more with upper case, lower case and digits, `+` and `/` included (a run with `/` and no
  `+` counts when 1 in 5 neighbouring letters or more change case, so `apps/web/src/ChatView2Panel` is a path and
  `wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY` is a secret)
- an `@login` mention (`@alice`, `@org/team`), which would notify a real person, and a reference to another
  repository's issue or pull request (`owner/repo#N`, `github.com/owner/repo/issues/N` or `/pull/N`), which would put
  a back-link on it, upstream included. `#N` and references to the findings' own `repo` are fine, and so is either
  one inside a `code span`, where GitHub neither notifies nor links (`` `@types/node` ``).
- a word or phrase of the deny file, in any case and anywhere, inside a longer word too (`buildbox` refuses
  `mybuildbox2`): `--deny FILE`, or the path in `$BLINDSPOT_DENY`. One per line (names, host names, project words);
  blank lines and `#` comments are skipped. The file must be outside this repository, so the words are never
  committed; one inside it is refused with exit 2.

Every check looks at the text as GitHub shows it: HTML entities (`&#47;`) and %-escapes (`%2F`) decoded, NFKC (a
full-width `＠` is `@`), format characters dropped (zero-width spaces and joiners, soft hyphens), and the Cyrillic and
Greek letters that look like Latin ones read as those (`/hоme` with a Cyrillic `о` is `/home`). The deny words are
read the same way.

The refusal names the field and what it found, not the text itself. Just before it writes, `file` checks the exact
title, body and note it is about to post again, and when any of it fails it posts nothing and exits 1.

## One run at a time

`file` holds an exclusive `flock` on a lock file for the whole run: `--lock FILE`, `$BLINDSPOT_LOCK`, or
`$XDG_STATE_HOME/blindspot/file.lock` (`~/.local/state/blindspot/file.lock`). A second run that starts while one
holds it reads and writes nothing and exits 1, so two runs never both file a key or both post the note.
`--dry-run` takes no lock. The lock is per machine: runs on two machines must not overlap, so the explorer runs on one
schedule on one machine (part 2).

## The findings format (version 1)

```json
{
  "version": 1,
  "repo": "owner/name",
  "date": "2026-11-29",
  "looked": [
    { "source": "transcripts", "what": "the last 7 days of agent threads of this project" }
  ],
  "findings": [
    {
      "key": "manual-label-sync",
      "kind": "manual-work",
      "title": "Labels are synced by hand after every new project",
      "what": "Agents ran the same label sync command by hand in four threads.",
      "evidence": [
        {
          "what": "the same labels.py sync command typed by an agent",
          "where": "4 threads, 11-24 to 11-28"
        }
      ],
      "size": "small",
      "type": "ops",
      "proposal": "Run the label sync from the project kickoff step."
    }
  ]
}
```

[findings.example.json](findings.example.json) is a full example. Every key is required unless it says optional; a
key the format does not know is refused, so a typo is never ignored.

| Key                   | Meaning                                                                                                                                                                                                                                                                                                                                                     |
| --------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `version`             | `1`                                                                                                                                                                                                                                                                                                                                                         |
| `repo`                | the repository the issues go to, `owner/name`                                                                                                                                                                                                                                                                                                               |
| `date`                | the day of the run, `YYYY-MM-DD`; names the quiet-run note                                                                                                                                                                                                                                                                                                  |
| `looked`              | at least one place the run read, so a quiet note says what was checked: `source` (`transcripts`, `ci`, `repos`, `machines`, `other`) and `what` (text)                                                                                                                                                                                                      |
| `findings`            | the list, empty for a quiet run                                                                                                                                                                                                                                                                                                                             |
| `findings[].key`      | 3-60 lower case letters, digits and `-`; the same blind spot keeps the same key on every run, and each key is used once per file                                                                                                                                                                                                                            |
| `findings[].kind`     | `manual-work` (repeated manual work: the same commands typed again, owner interventions, "workaround" notes), `copies` (a tool copied in more than one place, or drift between copies), `waste` (re-runs, idle reservations, long CI queues, abandoned worktrees), `feedback-loop` (a slow or missing feedback loop, as in [toolfit](../toolfit/README.md)) |
| `findings[].title`    | the issue title, at most 100 characters                                                                                                                                                                                                                                                                                                                     |
| `findings[].what`     | what the blind spot is, at most 600 characters                                                                                                                                                                                                                                                                                                              |
| `findings[].evidence` | 1-10 things seen: `what` (text) and `where` (a thread, run, file or issue, at most 300 characters); a finding without evidence is a guess and is refused                                                                                                                                                                                                    |
| `findings[].size`     | `small`, `medium`, `big`: becomes the `size:` label                                                                                                                                                                                                                                                                                                         |
| `findings[].type`     | `bug`, `feature`, `tech-debt`, `ops`, `test`, `docs`, `refactor`: becomes the `type:` label                                                                                                                                                                                                                                                                 |
| `findings[].proposal` | optional: what would fix it, at most 600 characters                                                                                                                                                                                                                                                                                                         |

## Filing

- **Once per blind spot.** Each issue's body starts with `<!-- blindspot:KEY -->`. Before filing, `file` lists every
  issue with the label, open or closed, page by page with no cut-off (`gh api --paginate`, not a search), and skips
  a finding whose key one of them carries (`known KEY: #N (state)`). A closed one counts: the owner already decided
  it. Only the marker on the body's first line counts: a key or a marker written further down (quoted in a
  finding's text, or by a person) is not a key.
- **Labels:** the marker label, `size:<size>` and `type:<type>`. They must exist on the repository (the
  [labels](../labels/README.md) kit's general set has the `size:` and `type:` ones; add the marker label as a project
  label). A missing label makes `gh` refuse the issue, and the run stops there.
- **Budget:** at most `--max` new issues per run, in the findings' order (the explorer puts the strongest first). The
  rest are printed as `over budget KEY` and are found again by the next run.
- **A failed write stops the run** with exit 1. What was filed carries its key, so the next run files only the rest.
- **Quiet run:** when no finding is new (none found, or all already filed), no issue is written. With `--note-issue N`
  one short comment goes on issue N, `Blind-spot run of DATE: nothing new.`, with what was looked at and the issues
  found again; its first line is `<!-- blindspot-note:DATE -->`, so a second run on the same day does not post it
  again (a comment that only quotes the marker further down does not count).
  A run that filed something posts no note.

The explorer itself (what it reads, its schedule and its budget of agent time) is part 2.
