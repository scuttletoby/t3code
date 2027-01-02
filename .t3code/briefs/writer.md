# {task}

Issues: {issues}. Read each issue and its comments first (`gh issue view N -R scuttletoby/t3code --comments`); a plan
step it names is your task. Check main and open pull requests (`gh pr list -R scuttletoby/t3code`) so you do not redo
merged or in-flight work; for a part already on main, name its commit in the pull request and comment the proof on the
issue.

## Rules

- Read the machine's instruction file (home folder) and the repo's AGENTS.md first: the capacity gate before builds
  and test runs, guarded deletes, never a bare `t3` CLI.
- The fork scuttletoby/t3code is PUBLIC: nothing personal in code, commits, pull request text or comments (no names,
  IPs, machine ids, home paths, tokens). Never push, comment or open anything upstream (pingdotgg/t3code).
- Root cause only: no workaround, no rerun-to-green, no hidden skip, no time gate, no "for now" rule. Fork changes stay
  thin add-ons on upstream code (seam rules in docs/fork; announce seam lines as the repo requires; never add an
  owner-approved seam entry yourself).
- Failing test first: one test per behaviour, in the existing test files, each new test red on main. Run only the
  touched tests, once per fix; typecheck once at the end; format and lint the changed files.
- State question for every change that stores, retries, migrates or deploys: what happens when it runs again, stops
  half-way, or meets old or empty state? Answer it in the pull request body.
- Work in a fresh worktree from origin/main, one branch, ONE pull request. Its body has a `## Issues` section, one line
  per issue: `Fixes #N` when finished, `Part of #N: done S2, S3` when partial.
- Every feature works on every kind of machine, or the app refuses and says so. Unless only documentation, tests or CI
  change, the body has a `## Machines` section, one line each for `Windows PC:`, `Windows Server without a window:`,
  `Mac:` and `Linux:`, with `works: how it was proven there` or `refuses: "the sentence the person sees"`. "Not tried",
  "later" and an empty line fail the check, so plan that proof before you build.
- Label `fork:merge-ready` when CI is green. Final report: the pull request link, what each issue got, what is left,
  and what must be installed afterwards (kit release, which machines) for it to be live.
