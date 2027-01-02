# Pi

Run your existing [Pi](https://pi.dev) (**0.84.3+**, Node.js **22.19+**) installation in T3 Code while keeping Pi's models, auth, extensions, skills, and native session history.

## Set up Pi

1. Install Pi on the server machine (via Pi's installer or `npm install -g --ignore-scripts @earendil-works/pi-coding-agent`).
2. Run `pi` and `/login` in a terminal on the server (over SSH for remote hosts, or set your model provider's API key in the Pi instance's environment variables).
3. Open **Settings → Providers**, enable **Pi**, and refresh. Set **Binary path** if `pi` isn't on `PATH`.

- In **Launch arguments**, `--provider` must be paired with `--model`. Flags that alter Pi's execution mode or session selection are rejected because T3 Code manages them.
- Update installer-managed Pi with `pi update`, or via your package manager (e.g. `nix profile upgrade pi`).

## Features and extensions

- **Models, thinking & speed**: Discovers Pi models, thinking levels, and `serviceTiers` (exposed as a speed picker).
- Anthropic's Claude Fable 5.2, Claude Mythos 5.2, and Claude Opus 5.5 get a Fast option without a custom Pi model definition. Fast on Anthropic's Messages API sends `speed`; other selected tiers send `service_tier`. Standard leaves the endpoint's default.
- **Native sessions**: Resume, rollback, and same-instance forks use Pi's native session files; switching providers uses a [portable handoff](./portable-handoffs.md).
- **Skills & extensions**: Pi user and trusted project skills appear in `$`. Extension `select`, `confirm`, `input`, and `editor` dialogs render in the composer, notifications appear in the activity log, and status text appears near the composer.
- **Subagents**: T3 Code's `delegate_task` creates full child threads; Pi's example `subagent` extension also displays task progress/results (read-only).

## Permission modes

These rules describe **Anywhere**, the default [Pi folder limit](./permission-modes.md#pi-folder-limit).

- **Supervised**: Asks before commands, file edits, and extension tools (reads proceed).
- **Auto-accept edits**: Allows verified workspace edits by Pi's built-in edit and write tools. Other edits, commands, and extension tools ask for approval.
- **Full access**: Allows all tool calls without prompts.

**Auto** is not supported (behaves as Supervised). Changing modes restarts the Pi session and resumes the same conversation. Note that permissions govern Pi tool calls—not an OS sandbox.

### Folder checks

**Ask outside the project** uses the project folder and the folders added to the project, with the **Project folders** button beside the prompt or under **Settings → Projects → Repositories**. A worktree uses its own checkout and the repositories in its task folder. The next tool call uses the current setting. If you choose the limit while Pi works, its file tools refuse the rest of that message and Pi runs them again. A call already running continues.

What asks:

- **Files outside.** Pi checks read, write, edit, grep, find and ls when it plans a call and again right before the call runs. It resolves links and checks the parent of a new file. Uncertain paths ask too. Inside, the thread’s permission mode still applies.
- **Files that something runs later.** Writing `.git`, `.pi`, `.agents`, `t3.json`, Git hook folders, files that Git’s settings include, or the settings, hook and MCP files of other agents asks in every mode and says why. T3 also looks up where these really are, so a file that one of them links to asks too. The same holds for the Git settings and the agents’ settings in your home folder when they lead into the project, also for a Git settings file that is not there yet, and for the accounts that **Settings → Providers** names. If Git is missing or does not answer, every change asks.
- **T3’s and Pi’s own folders, and T3’s settings file.** Reading them asks too, even when the project contains them or the settings file is a link into it.
- **Files with a second name (hard links).** The other name can be outside the project. pnpm creates such files, so reading a dependency can ask. A search that would print one asks first. So does a search T3 cannot check, for example before Pi has downloaded ripgrep.
- **A search program in the project.** If this computer would start an `rg` or `fd` from the project folder for a search, the search asks and names it.
- **Every command**, and extension or MCP tools whose reach T3 cannot see. An approved command can read or change files anywhere, use the network and start other programs. T3 tools and Pi’s subagent tool are blocked because they act outside this check.

Project extensions, packages, skills, MCP servers and settings are off: Pi starts with `--no-approve`, whatever you trusted before. This also holds when T3 looks up slash commands or lets Pi write a title or commit message. A session that was open when you chose the limit restarts before T3 uses it for its next turn, or to resume, rewind or fork. Until then the project’s extensions stay loaded, and work Pi still had running ends with the restart. Your own global extensions still load. To use the project’s own, choose **Anywhere** and start a new thread.

What it does not stop: this is a question, not a wall. It helps prevent mistakes and is no sandbox. Another program can still swap a folder in the moment between the last check and the file opening. Build scripts, CI files and instruction files such as `AGENTS.md` can be changed without a question and used later. So can a script that a hook, `t3.json` or `.mcp.json` calls: only the file that names it is protected. With your home folder as the project, everything in it counts as inside. The check does not hide credentials or the clipboard. Online models receive the contents of files they read. For confidential work, follow your organization’s rules.

If T3 cannot read a limit you chose, Pi does not start. The message names the settings file and how to repair it. If only one project lost its limit, Pi stops in that project, and the message names it. A project that you remove and add again at the same folder keeps its limit, also under another name of that folder, as an added folder, or when you move a project there. **Anywhere** is not kept: the project then starts with your default. While T3 cannot read the saved limits, it adds and moves no project.

## Troubleshooting

- **Untrusted project folder**: If Pi skips project extensions/skills/MCP, run `pi` in that folder on the server (with the same `PI_CODING_AGENT_DIR` if set), run `/trust`, and start a new thread in that worktree. Add `--no-approve` to launch arguments to keep project files disabled without the notice.
- **Discovery fails**: T3 Code keeps Pi usable with `Pi default` so an interactive session can handle startup prompts.
- **Context window**: Enable **Settings → Appearance → Thread details → Context window** (some model providers report usage only after the first reply completes).
