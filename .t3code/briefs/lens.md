Pull request #{pr} at head {head}, lens {lens}.

Review it as one lens of the review skill (fork-kit/review/SKILL.md): read the diff at exactly that head, the code
around it, the issues it names and its CI results. Ask the state question of every change that stores, retries,
migrates or deploys: what happens when it runs again, stops half-way, or meets old or empty state?

## Rules

- Read the repo's AGENTS.md first. You only read: no commits, no pushes, no labels, no merges.
- The fork scuttletoby/t3code is PUBLIC: nothing personal in comments (no names, IPs, machine ids, home paths,
  tokens). Never comment or open anything upstream (pingdotgg/t3code).
- A head that moved or a pull request that closed gets no comment: say so in your result.
- Final report: the comment link and your verdict in one line.
