**This is a fork of [T3 Code](https://github.com/pingdotgg/t3code) for people who run a whole fleet of coding agents on their own machines and plans.** Upstream gives every agent one fast interface. This fork adds what it takes to leave them running: an assistant you talk to, threads that hand off instead of compacting, and limits that protect your machines and your subscriptions. It rebases onto upstream's newest release every day and ships it as `v<upstream>.fork.<n>`. Almost every fork feature starts off, and most are one switch away in **Settings → Fork**.

- **An assistant for all your projects.** One long-lived thread you text like a person. It reads your threads, starts and messages work in any project, and finds each project's orchestrator by itself. It has only T3's read, start and message tools: no shell, no files, no web. Mail and calendar are _coming soon_.
- **Orchestrators that keep going.** Give each project one orchestrator thread. When it grows big or sits idle, it hands off to a fresh session in the same thread with a written note, and keeps its sub-agents, watched pull requests and waits, where compaction would rewrite its context. Lanes split its work across long-lived sub-orchestrators: the lane tools are in, lanes that run by themselves are _coming soon_.
- **A calm sidebar.** The assistant and your orchestrators sit on top, and every other thread folds into one group that counts what is waiting for you. Each device chooses, on web and phone. **Waiting on you** gathers the open owner questions of every connected server, and every provider that is signed out on one of your machines, in one inbox.
- **All your machines, one fleet.** Built on upstream's linked environments. A task delegated to another machine is still followed when the call is cut off, and tells its parent what it waits on. The Usage tab shows every plan across your machines, an orchestrator's side panel shows each machine's agent slots and free memory at a glance, and agents see each machine's CPU and memory before they pick one.
- **Machines that never drown.** Agent slots refuse a new agent above your limit per machine or account, or below a free-memory floor, and an agent can wait for a slot instead of retrying. The slot filler starts queued tasks as slots free up, finished sub-agents give their memory back, and the capacity guard keeps heavy builds and tests inside a capped slice.
- **Plans that last the week.** Usage pacing keeps a share of every usage window free for you and spreads agents evenly over the rest. The pacing gate moves, lowers the effort of or holds delegated work that runs ahead of pace, and the account order moves work to your next account when one is spent. With agent slots on, upstream's resume after a usage limit waits for a free slot, so a reset never starts everything at once.
- **Agents that wait, inside your rules.** Agents wait for a pull request, a file, a system service or your own check and are woken once, instead of polling. You choose which models and efforts they may pick, which tools each thread gets and how review lenses run, and agents start the lenses a pull request still needs. Playtest sessions let you try unfinished work on a test target, round after round.
- **Current without babysitting.** A daily job rebases the fork onto upstream's newest release, runs the tests and releases only when they pass. A server that starts with the computer can update itself once no thread is working.

Every feature with why it is there, where to turn it on, and what is coming: [docs/fork/about.md](docs/fork/about.md). Install and every setting: [docs/fork/README.md](docs/fork/README.md). Every change: [FORK_CHANGES.md](FORK_CHANGES.md).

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

It works with Claude Code, Codex, OpenCode, Grok Build, Antigravity, Kiro, Pi, Muse Code, fx, GitHub Copilot, and any [ACP](./docs/user/providers-acp.md) agent. If an agent is set up on your computer, T3 Code can control it.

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
