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

This pitch describes the full system this fork is building toward. For what is live today, what is in progress, and where to turn each feature on, see [docs/fork/about.md](docs/fork/about.md). For fork installation and every setting, see [docs/fork/README.md](docs/fork/README.md). For every change over upstream, see [FORK_CHANGES.md](FORK_CHANGES.md).

---

<p align="center">
  <a href="https://t3.codes">
    <img src="./assets/prod/t3-black-web-icon-192x192.png" width="80" height="80" alt="T3 Code logo" />
  </a>
</p>

<h1 align="center">T3 Code</h1>

<p align="center">The open-source control plane for coding agents.</p>

<p align="center">
  <a href="https://t3.codes/download"><strong>Download</strong></a> ·
  <a href="https://apps.apple.com/us/app/t3-code-remote-claude-more/id6787819824">iOS</a> ·
  <a href="https://play.google.com/store/apps/details?id=com.t3tools.t3code">Android</a> ·
  <a href="https://app.t3.codes">Web</a> ·
  <a href="./docs/README.md">Docs</a> ·
  <a href="https://discord.gg/jn4EGJjrvv">Discord</a>
</p>

<p align="center">
  <a href="https://t3.codes">
    <img src="./.github/readme/hero.webp" width="100%" alt="T3 Code on desktop with a finished Claude thread, next to the phone app asking to approve a command from Codex" />
  </a>
</p>

T3 Code runs the coding agents on your machine and gives them one fast interface. Start a thread at your desk, then approve the next step from your phone.

It works with Claude Code, Codex, OpenCode, Grok Build, Antigravity, Kiro, Pi, Muse Code, fx, and any [ACP](./docs/user/providers-acp.md) agent. If an agent is set up on your computer, T3 Code can control it.

## What you get

- **Your subscriptions.** T3 Code does not resell tokens. It drives the agents you are already signed in to.
- **Every agent in one place.** Change models in the middle of a thread. Let Claude hand a task to Codex.
- **Desktop, web, and phone.** One server, and every client shows the same threads. There are apps for iOS and Android.
- **Remote ready.** Run agents on any machine. Connect over your local network, Tailscale, or [T3 Connect](./docs/user/remote-access.md).
- **Git built in.** Each thread can work in its own worktree. Review the diff, then commit, push, and open a pull request with one button.
- **Fast.** Performance is a feature here. We measure it, and we treat a dropped frame as a bug.
- **Open.** Source code is MIT licensed. If you don't like something, fork it under your own branding (see [Trademarks and forks](#trademarks-and-forks)).

## Install

### Desktop app

[Download T3 Code](https://t3.codes/download) for macOS, Windows, or Linux. You can also use a package manager:

| Platform       | Command                                                              |
| -------------- | -------------------------------------------------------------------- |
| macOS          | `brew install --cask t3-code`                                        |
| Windows        | `winget install T3Tools.T3Code` or `scoop install extras/t3code`     |
| Arch Linux     | `yay -S t3code-bin`                                                  |
| Nix            | `nix profile add github:NixOS/nixpkgs/nixos-unstable#t3code`         |
| Debian, Ubuntu | `.deb` from [Releases](https://github.com/pingdotgg/t3code/releases) |

If you haven't added the Extras bucket, run `scoop bucket add extras` before installing with Scoop.

### Command line

This installs the `t3` command. Run `t3` to start the server and open the web app.

```bash
curl -fsSL https://t3.codes/install.sh | sh
```

On Windows, in PowerShell:

```powershell
irm https://t3.codes/install.ps1 | iex
```

To try it once without an install, run `npx t3@latest`.

### Phone

Get the app from the [App Store](https://apps.apple.com/us/app/t3-code-remote-claude-more/id6787819824) or [Google Play](https://play.google.com/store/apps/details?id=com.t3tools.t3code). Then follow [remote access](./docs/user/remote-access.md) to connect it to your computer.

### Sign in to an agent

T3 Code needs one agent that is installed and signed in. For example, install [Claude Code](https://claude.com/product/claude-code) and run `claude auth login`, or install [Codex CLI](https://developers.openai.com/codex/cli) and run `codex login`.

[Provider setup](./docs/user/install.md#providers) has the steps for each agent. [Install T3 Code](./docs/user/install.md) covers nightly builds, AppImage, WSL, and NixOS.

## "Wait, what are you selling me?"

Nothing. We built T3 Code because we wanted the best possible development experience with agents. We were inspired by existing solutions like the Codex desktop app, Conductor, Claude Desktop and Cursor Glass, but none met our bar.

We wanted something performant, remote-ready, and truly open. If we ever go the wrong direction, we want you to have everything you need to fork the source code and build the tool that you want, under your own name and branding.

## Documentation

- [Install and first run](./docs/user/install.md)
- [Remote access from a phone or another machine](./docs/user/remote-access.md)
- [Permission modes](./docs/user/permission-modes.md)
- [Source control](./docs/user/source-control.md)
- [Connect outside agents over MCP](./docs/user/outside-agents.md)
- [FAQ](./docs/user/faq.md)

[All docs](./docs/README.md) has the full list.

## Contributing

We have limited review capacity. Small, focused fixes are the most likely to be merged. Features need an approved discussion first.

- Read [CONTRIBUTING.md](./CONTRIBUTING.md) before you report a bug or open a pull request.
- Put feature requests in [Ideas](https://github.com/pingdotgg/t3code/discussions/categories/ideas).
- Build from source with the [development runbook](./docs/operations/00_development.md#first-checkout). The [architecture overview](./docs/internals/01_architecture.md) explains how it works.
- Get help in [Discord](https://discord.gg/jn4EGJjrvv).

## License

The source code in this repository is licensed under the [MIT License](./LICENSE).

## Trademarks and forks

The MIT license applies **only to the source code**. It does not grant any rights to T3 Tools, Inc.'s trademarks, branding, or trade dress, including the **T3 Code** name, wordmark, logos, and application icons.

If you fork, redistribute, or build on T3 Code's source code:

- **Use your own branding.** Replace the T3 Code name, wordmark, logos, and application icons in any public fork, redistributed build, website, package, or app store listing.
- **Be explicitly clear that your project is unofficial.** Do not use the T3 Code name, wordmark, logo, or branding in your own projects without making it unmistakably clear that your project is unofficial and not affiliated with or endorsed by T3 Tools, Inc.

Using our name, wordmark, logo, or branding in a way that suggests official status or affiliation is trademark infringement and unlawful. **Any project indicating or implying that it is an official version of T3 Code when it is not will be pursued to the full extent of the law.**

See [TRADEMARK.md](./TRADEMARK.md) for the full trademark and branding policy.
