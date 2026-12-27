# T3 Fleet

T3 Fleet is a fork of [T3 Code](https://github.com/pingdotgg/t3code) that coordinates coding agents across the computers you own and the AI subscriptions you already pay for.

[Download the fork](https://github.com/scuttletoby/t3code/releases/latest) · [Choose the right file and set up your first account](../docs/fork/README.md#install-the-fork-today)

We built it because we kept running into the same problem. With five agents working across two computers, we'd wait twenty minutes for a change before spotting a question in another tab. The agent had been waiting for us the whole time.

T3 Code already brings your agents together on desktop, web, and phone. In T3 Fleet, you talk to one assistant across all your projects. It passes your request to the right project and brings questions back to you in one place. While you're away, the fork assigns work to machines with room to spare, paces your subscriptions through the week, and merges pull requests as their checks pass.

## What makes it different

### From one conversation to several agents

- **One assistant across projects.** Come back to the same chat on the web or your phone. Each project has an agent called an orchestrator that coordinates the work. Your assistant can start it, send it instructions, and check on progress. Worker threads stay out of the way. Questions, approvals, and decisions go to **Waiting on you**.
- **Shared threads, any number of people.** Work in the same thread with as many people as you like. Everyone can watch the agents work live and steer them. Each person's turns run on their own subscription.
- **Work that resumes when something changes.** Each orchestrator splits up tasks and delegates them in the background. It can put another orchestrator in charge of a specific job, like managing the pull request queue. Agents wake up when a pull request, check, file, or service changes, or when a slot opens up. They don't have to poll for updates.
- **A fresh session for a long thread.** At a natural break in the work or before the prompt cache expires, a thread can hand off to a fresh session to avoid repeated compaction. It keeps its ID, running sub-agents, pull request watches, and anything it's waiting for.

### Where the work runs

- **One pool of machines.** Link your laptop, desktop, and Linux or Windows servers. The fork sends each job to a machine that has what it needs and enough free memory. It learns how much memory jobs use, adjusts the number of agent slots as you work, and caps build resources to keep each machine responsive.
- **A model for each task.** Run Claude, Codex, Gemini, and local models side by side. You can give hard architecture decisions to your strongest model and routine work to a cheaper one. The server enforces those rules.
- **A share of each plan for your own work.** The fork reserves part of each rolling allowance for you and spreads agent work evenly across the window. If an account is using its allowance too quickly, delegated work can run at a lower effort level, move to another account, or wait.
- **Accounts in the order you choose.** When one runs low, work moves to the next account between tool calls so nothing runs twice. Once the limit resets, paused threads resume one slot at a time.
- **The whole fleet at a glance.** Check usage across providers and see free slots and memory on each linked machine. The numbers keep updating even when the app window is closed.

### From the first test to the nightly review

- **Try a change as you go.** Playtest on a live test server as many times as you like, then open a single pull request when the change feels right.
- **Give each job its own space.** Self-hosted CI runners start on demand. Each build or test job gets its own container and memory limit so a runaway job can't take down the host.
- **Set rules for agents.** Hooks and CI enforce per-thread tool permissions, model policies, and resource limits. They also scan for secrets and leaks and check that fixes address the root cause.
- **Merge when checks pass.** During the day, a push runs only the checks relevant to the changed code. The built-in queue merges pull requests as they pass.
- **Review the day's changes overnight.** The full test suite runs while several models independently review everything that merged that day. Confirmed findings go straight into the queue as pull requests with fixes.

### Choose what to turn on

Open **Settings → Fork** to see what's active. A fresh setup enables the Assistant, handoffs for long Assistant and orchestrator conversations, agent limits and **Waiting on you**. An orchestrator can use an extra model turn to write handoff notes. Automatic server installs, machine placement and account switching start off.

The desktop app can download several updates a day. You choose when to restart. See [updates](../docs/fork/README.md#updates) to turn off desktop checks.

## How it stacks up

T3 Code already lets you use several AI providers, run agents in parallel worktrees, and schedule background work. Here's how the tools compare when you want to coordinate that work across your own accounts and machines.

| Feature                                                         | **This fork** | T3 Code        | Claude Code | Codex              | Cursor             | Copilot            |
| --------------------------------------------------------------- | ------------- | -------------- | ----------- | ------------------ | ------------------ | ------------------ |
| Uses your own subscriptions from several providers in one app   | Yes           | Yes            | No          | No                 | Partly<sup>2</sup> | Partly<sup>2</sup> |
| Paces each plan over its usage window and saves a share for you | Yes           | No<sup>1</sup> | No          | No                 | No                 | No                 |
| Moves work to your next account when one runs low               | Yes           | No             | No          | No                 | No                 | No                 |
| Hands long threads to a fresh session to avoid compaction       | Yes           | No             | No          | No                 | No                 | No                 |
| Limits agent count based on each machine's free memory          | Yes           | No             | No          | No                 | No                 | No                 |
| Chooses a linked machine that meets the job's needs             | Yes           | Partly         | No          | No                 | Partly<sup>3</sup> | No                 |
| Has a built-in queue that merges pull requests when checks pass | Yes           | No             | No          | No                 | No                 | No                 |
| Is open source and runs on your own machines                    | Yes           | Yes            | No          | Partly<sup>4</sup> | No                 | No                 |

This comparison is from December 2026. Please tell us if something has changed. It covers the Claude Code CLI and Desktop app, the Codex CLI, app, and cloud, Cursor including its Cloud Agents, and the GitHub Copilot coding agent.

1. T3 Code resumes paused threads when a usage limit resets. It doesn't pace usage across rolling windows or switch accounts when one runs low.
2. Cursor and GitHub Copilot (through Agent HQ) offer models from several providers. They bill you through their own plans and don't use your separate personal subscriptions.
3. Cursor Self-Hosted Machines run the work on your hardware. Cursor hosts the orchestration.
4. The Codex CLI is open source under Apache-2.0. The Codex app and cloud are closed source.

## Things we dream about

Most of these ideas aren't planned yet. Here's how we imagine using them.

- **A whole team on one project.** You share the project's threads, orchestrator, queue, and history. You can hand work to a teammate or an agent, and either can pick up where you left off. The team pools its machines for agents, builds, and test servers. AI subscriptions stay with each person and are never shared.

  The whole team gets the same model rules, usage pacing, memory caps on each machine, review rules, and merge queue that one person gets today. Everyone can see who's using what. You set limits on what others can run on your machines, and your code and secrets stay there unless you agree to share them.

- **A one-minute morning briefing.** Your phone shows what merged overnight, what the audit caught and fixed, and how much of each plan you have left this week. Over breakfast, you tap through interactive previews and make the two decisions waiting for you.
- **Close the laptop mid-refactor.** The agent pauses between tool calls and moves its worktree and session to your home server. Ten seconds later it picks up exactly where it left off, without losing a test run.
- **A second opinion by default.** For a risky change, one provider writes the patch, another tries to break it with new edge-case tests, and a third judges the diff. They bring you in only when they disagree.
- **The right model for your deadline.** You ask for a quick prototype before your meeting ends or a solid fix by morning. The fleet picks models and accounts, balancing rolling limits, off-peak allowances, and local GPUs so work keeps moving.
- **A spare computer that pitches in.** When you connect a spare desktop or GPU rig, the fleet benchmarks its memory, disk, and local models. It joins the pool for builds and sandboxes. As soon as you sit down to play a game, the fleet stops sending it new jobs and lets the current ones finish.
- **A staging server that catches regressions.** Once CI passes, an agent deploys the build to staging and watches logs, latency, or frame times. At the first sign of trouble it rolls back the build and gives you a report on what went wrong, along with a failing regression test.

## Current state and setup

This page describes the full system we're building toward.

- [What's live, what's in progress, and where to enable each feature](../docs/fork/about.md)
- [Installation and all fork settings](../docs/fork/README.md)
- [Every change from upstream](../FORK_CHANGES.md)

_T3 Fleet is an unofficial fork of T3 Code, not affiliated with or endorsed by T3 Tools, Inc._
