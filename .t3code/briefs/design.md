# Design pass: {task}

Issues: {issues}. A design pass writes a plan, no code: no branch, no pull request.

1. Read each issue and its comments (`gh issue view N -R scuttletoby/t3code --comments`), the code and docs it names,
   main's history for it and the open pull requests (`gh pr list -R scuttletoby/t3code`). Re-check every fact against
   main: a comment may be stale.
2. Post ONE comment on the first issue: `## Plan (design pass)`, with
   - **What exists on main** (commit, files), so no step redoes merged or in-flight work;
   - **Steps, in order**, each with its risk (light, normal, critical), a rough size, the files, the failing tests
     that prove it, and its state answer (what happens when it runs again, stops half-way, or meets old or empty
     state);
   - **Needs the owner**: each decision with its recommendation first and why;
   - **Rough cost** in writer-hours and reviews.
3. Keep it small: the smallest change that makes the behaviour correct and unsurprising. Name what is out of scope.

## Rules

- Read the machine's instruction file (home folder) and the repo's AGENTS.md first.
- The fork scuttletoby/t3code is PUBLIC: nothing personal in comments (no names, IPs, machine ids, home paths,
  tokens). Never comment or open anything upstream (pingdotgg/t3code).
- Root cause only: no workaround, no rerun-to-green, no hidden skip, no time gate, no "for now" rule.
- Final report: the comment link, the steps in one line each, and the owner questions.
