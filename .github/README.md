# Fleet Fork

**Turn the machines you already own and the AI subscriptions you already pay for into one team that keeps shipping while you step away.**

Coding agents are a joy when you watch one thread at a time. The moment you try to run five agents across two computers on weekly plan limits, you become the glue: babysitting terminals, juggling accounts, chasing down which tab asked a question twenty minutes ago, and nursing a laptop whose fans just hit takeoff speed.

We got tired of being the glue, so we built this fork on top of [T3 Code](https://github.com/pingdotgg/t3code) to do the coordination for us. You talk to one assistant. It routes work to each project's orchestrator, spreads agents across whichever machines have free memory, paces your subscriptions so they last the week, and lands green pull requests while you are off doing something else. _(Built as an unofficial fork of T3 Code, not affiliated with or endorsed by T3 Tools, Inc.)_

## Many machines, one team that stays out of your way

Upstream T3 Code already gives every coding agent one fast home across desktop, web, and phone. This fork is what happens when you want those agents to run like a small engineering team that coordinates itself instead of waiting on you to copy-paste between tabs.

- **One assistant, one calm inbox.** Talk to a single long-lived assistant across every project, styled like a chat on web and phone. It checks status, starts and messages each project's orchestrator, and tucks noisy worker threads out of sight so only real questions, approvals, and decisions reach **Waiting on you**.
- **Orchestrators and lanes that wake on real events.** Every project gets an orchestrator and dedicated sub-orchestrator lanes (like a pull request queue) that fan work out in the background. Agents wait on pull requests, checks, files, services, or free slots without polling loops, and wake the instant something actually changes.
- **Handoffs instead of mushy compacted threads.** Long threads lose the plot when they get compacted over and over. At natural task boundaries, or before a prompt cache goes cold, a thread hands off to a fresh session with the same ID, keeping its running sub-agents, watched pull requests, and waits intact.
- **Every machine acts like one pool.** Link your desktop, laptop, and Linux or Windows servers. Placement rules send jobs to a box that has what the task needs and memory to spare, while live agent slots, learned memory costs, and capped build slices keep every machine responsive.
- **Two people, one shared thread.** Work together in the same conversation while each person runs turns locally on their own machine and subscription: no shared logins, no burning through someone else's quota, and full control over what gets published.
- **Fresh upstream builds without babysitting.** A daily sync rebases onto upstream T3 Code's newest release, runs the suite, ships only when green, and lets unattended servers update themselves once every thread goes quiet.

## Every subscription, picked for the job and paced for the week

If you already pay for Claude, Codex, Gemini, or run local GPU models, you shouldn't have to guess which account has room or watch one runaway loop eat a whole week's quota before Tuesday afternoon.

- **The right model for each job.** Run Claude, Codex, Gemini, and local models side by side under one policy. Hard architecture gets your strongest model, routine chores run cheaper, and the server enforces the match instead of hoping a prompt sticks.
- **Plans that actually last the week.** Usage-aware pacing reserves headroom for _you_ in every rolling window and spreads agent work evenly across the rest. When an account gets ahead of pace, delegated work lowers its effort, moves to another account, or waits before a limit ever trips.
- **Ordered failover without a stampede.** When one account runs low, work moves cleanly down your account order, handing off between tool calls so nothing runs twice. After a reset, paused threads come back one slot at a time instead of slamming the machine all at once.
- **One view across every account and box.** See live usage, free slots, and memory across every linked machine and provider in one place, refreshed in the background even when no app window is open.

## Ship fast by day, check everything at night

Prompts are polite suggestions. If you want agents working while you sleep, the guard rails have to live in code that cannot be talked past.

- **Fast-lane merge conveyor by day.** Push a branch, run only the checks that changed code can actually touch, and let the merge queue land green pull requests without a human clicking merge all afternoon.
- **Nightly audits with independent eyes.** Overnight, the full test suite runs alongside independent multi-model review lenses over everything that landed during the day, turning real findings straight into queued fix pull requests.
- **Hard guard rails in hooks and CI.** Per-thread tool profiles, model policies, secret and leak scanners, root-cause checks, and capacity slices run as enforced gates, not reminders in a system prompt.
- **Walled sandboxes on your own hardware.** On-demand self-hosted CI runners give every build and test job its own container and memory cap, so a runaway job never takes down the box hosting it.
- **Playtest before you polish.** Try unfinished changes live on a test server round after round without opening ten throwaway pull requests, then ship one clean pull request once it feels right.
- **Opt-in all the way down.** Every fork feature layers thinly onto upstream T3 Code and starts off by default. Turn on one switch in **Settings → Fork**, or run the whole stack end to end.

## How it stacks up

Plenty of good tools now let you drive multiple AI subscriptions in one app, spin up parallel worktrees, or schedule background agents. What is still rare is putting the whole loop under one open-source roof: cross-provider delegation, rolling-window subscription pacing with ordered failover, live hardware capacity guards, and your own fast-lane CI and merge conveyor.

Here is how this fork compares with the tools people most often weigh it against: the big coding agents and the closest multi-agent orchestrators.

| Feature                      | **This fork** | T3 Code            | Claude Code | Codex              | Cursor             | Copilot            | Conductor | Vibe Kanban    | Gas Town |
| ---------------------------- | ------------- | ------------------ | ----------- | ------------------ | ------------------ | ------------------ | --------- | -------------- | -------- |
| Multi-provider subscriptions | **Yes**       | Yes                | No          | No                 | Partly             | Partly<sup>2</sup> | Yes       | Yes            | Yes      |
| Cross-provider delegation    | **Yes**       | Yes                | Partly      | Partly             | Partly             | Partly             | No        | No             | Yes      |
| Usage pacing and failover    | **Yes**       | Partly<sup>1</sup> | No          | No                 | No                 | No                 | No        | No             | No       |
| Scheduled tasks              | **Yes**       | Yes                | Yes         | Yes                | Yes                | Yes                | No        | No             | Partly   |
| Multi-machine fleet          | **Yes**       | Partly             | Partly      | Partly             | Partly<sup>3</sup> | No                 | Partly    | No<sup>4</sup> | Partly   |
| Own CI and merge conveyor    | **Yes**       | No                 | No          | No                 | No                 | No                 | No        | No             | Yes      |
| Capacity and hard guards     | **Yes**       | Partly             | Partly      | Partly             | Partly             | Partly             | No        | No             | Partly   |
| Self-hosted, open source     | **Yes**       | Yes                | No          | Partly<sup>5</sup> | No                 | No                 | No        | Yes            | Yes      |

Compared as of December 2026; tell us if something changed. Claude Code covers the CLI and Desktop app, Codex covers the CLI, app, and cloud, Cursor covers its Cloud Agents, and Copilot means the GitHub Copilot coding agent.

<sub><sup>1</sup> Upstream T3 Code resumes paused threads after a usage limit resets, but does not pace rolling windows or fail over across accounts. <sup>2</sup> GitHub Copilot Agent HQ runs multiple providers (including Claude and Codex) under GitHub billing rather than separate personal subscriptions. <sup>3</sup> Cursor Self-Hosted Machines run compute on your hardware while orchestration stays vendor-hosted. <sup>4</sup> Vibe Kanban is local-first; Bloop AI wound down its hosted services, and the open-source app continues locally. <sup>5</sup> The Codex CLI is open source (Apache-2.0); the Codex app and cloud are closed.</sub>

## Things we dream about

None of these are planned or promised. They are just the ideas we keep daydreaming about when we imagine where a personal fleet of machines and agents could go next.

- **A morning briefing that feels like a good standup.** Wake up to a sixty-second digest on your phone: what landed overnight, what the nightly audit caught and fixed, how much weekly headroom is left across your plans, and the two decisions actually waiting on you, with interactive previews you can tap through over coffee.
- **Lid-close live migration.** Shut your laptop mid-refactor and have the running agent pause cleanly between tool calls, hand its worktree and session state over to a home server, and keep going ten seconds later without dropping a step or losing a test run.
- **Cross-provider sparring by default.** For risky changes, let one provider write the patch, a completely different provider try to break it with fresh edge-case tests, and a third judge the diff — only calling you over if they genuinely disagree.
- **Invisible subscription arbitrage.** Instead of picking models and accounts by hand, tell the fleet your deadline and bar ("solid by morning" vs. "quick prototype while I'm in a meeting") and let it quietly balance rolling windows, off-peak quotas, and local GPUs so nothing ever hits a wall.
- **Plug-in hardware that joins the pool by itself.** Plug a spare desktop or GPU rig into your network and have the fleet benchmark its RAM, disk, and local models, fold it into the build and sandbox pool, and drain it politely the second you sit down to play a game on that machine.
- **Self-healing staging rollouts.** An agent that doesn't stop at green CI: it rolls a build onto a staging target, watches real logs, latency, or frame times, rolls itself back the instant something twitches, and hands you a post-mortem with a failing regression test already written.
- **Shared project rooms for tiny teams.** Two or three friends drop into one shared project where everyone's machines and subscriptions pitch into the same orchestrator, keeping credentials private on each host while letting everyone steer, playtest, and ship together from desktop or phone.

## Current state and setup

This pitch describes the full system this fork is building toward. For what is live today, what is in progress, and where to turn each feature on, see [docs/fork/about.md](../docs/fork/about.md). For fork installation and every setting, see [docs/fork/README.md](../docs/fork/README.md). For every change over upstream, see [FORK_CHANGES.md](../FORK_CHANGES.md).
