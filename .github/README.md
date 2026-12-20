# Fleet Fork

**Turn every machine and AI subscription you own into one autonomous engineering team.**

Tell one assistant what you want built. It routes the work to each project's orchestrator, fans agents out across all your machines, paces your subscriptions, and lands green pull requests while you are away. Built as an unofficial fork of [T3 Code](https://github.com/pingdotgg/t3code) (not affiliated with or endorsed by T3 Tools, Inc.), it builds on upstream's fast control plane and adds everything it takes to run a whole fleet unsupervised.

## Many machines, one team that never stalls

Upstream T3 Code gives every coding agent one fast interface across desktop, web, and phone. This fork turns that interface into an always-on team that coordinates itself.

- **One assistant, one calm inbox.** Talk to a single long-lived assistant across all your projects. It checks status, starts and messages each project's orchestrator, and folds the noise away so only real decisions reach **Waiting on you**.
- **Orchestrators that delegate and never block.** Every project gets an orchestrator and dedicated lanes that fan work out in the background. Agents wait on pull requests, checks, or timers without polling and wake the instant something changes.
- **Handoffs that never lose context.** Long threads never degrade through endless compaction. At natural task boundaries they hand off to a fresh session in the same thread, keeping every running sub-agent, watched pull request, and wait intact.
- **Every machine acts as one pool.** Link your desktop, laptop, and Linux or Windows servers. Work lands automatically where memory and CPU are free, while live capacity limits and capped build slices keep every box responsive.
- **Two people, one shared thread.** Collaborate in the same conversation while each person runs turns locally on their own machine and subscription. No shared credentials, no wasted token re-reads, and full control over what gets published.
- **Current without babysitting.** A daily sync rebases onto upstream T3 Code's newest release, runs the suite, ships only when green, and updates servers only when idle.

Every agent wakes on real events, never burns tokens polling, and stays as sharp on its thousandth turn as its first.

## Every model, picked for the job and paced for the week

- **The right model for every task.** Run Claude, Codex, Gemini, and local GPU models side by side under one policy. Hard architecture gets your strongest model, routine work runs cheaper, and policy enforces the match per role.
- **Plans that last the week.** Usage-aware pacing reserves headroom for you in every window and spreads agent work evenly across the rest. Background tasks lower their effort, shift accounts, or wait before a limit ever trips.
- **Ordered failover without a stampede.** When one account runs low, work moves cleanly to the next account in your order, pausing between tool calls so nothing runs twice. After a reset, threads resume one slot at a time instead of flooding the machine.
- **One view across every account.** See live usage, free slots, and memory across every linked machine and provider in one place, even when no app window is open.

## Ship fast by day, verify everything at night

Prompts are polite suggestions. Real autonomy needs guard rails that cannot be talked past. By day, a fast-lane merge conveyor lands green pull requests the moment changed-code checks pass. By night, an automated audit runs full test suites and independent multi-model review lenses over everything that landed, turning real findings straight into queued fixes.

- **Guard rails enforced in code, not trusted to prompts.** Per-thread tool profiles, model policies, secret and leak guards, capacity slices, and schema checks run as hard gates in hooks and CI.
- **Walled sandboxes on your own hardware.** Self-hosted CI runners and agent sandboxes give every build and task its own container and memory cap, so a runaway job never takes down a machine.
- **Playtest before you polish.** Try unfinished changes live on a test target round after round, then ship one clean pull request when it feels right.
- **Opt-in by design.** Every fork feature layers cleanly onto upstream T3 Code. Turn on only what you want in **Settings → Fork**, or run the whole stack end to end.

**A multi-machine agent fleet, usage-aware scheduling, and an enforced merge-and-audit pipeline: built on open-source T3 Code so you own the whole stack.**

## Nothing else puts the whole stack together

|                                                                         | This fork | Claude Desktop | Codex App | Cursor | Conductor |
| ----------------------------------------------------------------------- | :-------: | :------------: | :-------: | :----: | :-------: |
| Drive your own subscriptions across multiple providers                  |    ✅     |       ❌       |    ❌     |   🟡   |    ✅     |
| Auto-place agents across your own Linux, macOS, and Windows machines    |    ✅     |       ❌       |    ❌     |   🟡   |    ❌     |
| Usage-aware pacing and ordered failover across your accounts            |    ✅     |       ❌       |    ❌     |   ❌   |    ❌     |
| Shared threads where each person runs locally on their own subscription |    ✅     |       ❌       |    ❌     |   ❌   |    ❌     |
| Fast-lane merge conveyor with nightly multi-model audits                |    ✅     |       ❌       |    ❌     |   🟡   |    ❌     |
| Open-source (MIT) and self-hosted                                       |    ✅     |       ❌       |    ❌     |   ❌   |    ❌     |

<sub>🟡 = partly. Other tools as described on their own sites, December 2026.</sub>

## Current state and setup

This pitch describes the full system this fork is building toward. For what is live today, what is in progress, and where to turn each feature on, see [docs/fork/about.md](../docs/fork/about.md). For fork installation and every setting, see [docs/fork/README.md](../docs/fork/README.md). For every change over upstream, see [FORK_CHANGES.md](../FORK_CHANGES.md).
