# Leak guard: nothing personal in the public fork

The fork is public. Names, addresses, machine names and private paths must never reach its PRs, issues, comments,
releases or commits. `leak-guard` (a hook) refuses a post or a push that holds one; `leak-scan` (a command) reports
old text that does. Both match the text against a **private pattern file** that never enters a repo.

## The pattern file

Where: `/etc/fork-kit/leak-patterns` by default, or the machine file's `agent-guards.leakGuard.patternsFile`. Keep
it outside every git checkout (`agent-guards self-check` names a file inside one as a problem), owned by root and
readable by the agents' user, so an agent can read it but not weaken it (self-check warns when the agents' user can
write it):

```sh
sudo install -m 0644 -o root -g root /dev/null /etc/fork-kit/leak-patterns
sudoedit /etc/fork-kit/leak-patterns
```

One pattern per line:

```text
# comments and blank lines are skipped
Alex Example          plain text, in any case, not inside a longer word ("Alex" is not found in "Alexander")
alex@example.org
/home/alex
re:box-\d+\.lan       a Python regular expression, in any case
```

A file that is there but cannot be used whole (unreadable, bigger than 1 MB, a line that is no valid pattern)
makes the guard refuse every post and push, naming the line, until it is fixed. No file: nothing is checked, and
self-check says so.

## What the hook checks

A post is a `gh` command that can write (not `view`, `list`, `status`, `checks`, `diff`, `download`, `search`, ...;
`gh api` only with `-f`/`-F`/`--input` or a `-X` other than GET; not `gh event listen` or `gh event subscription
create|list|view|delete` with only their own flags: they send a PR URL, event names and an id, kept for the account
alone, so they pass even when the PR URL names a private repo; not `gh project item-add|item-archive|item-delete|
item-edit|item-list|field-list|link|unlink` with only id, number, date, owner, URL and repo flags: a card shows no text
of the command; `--text`, `--title`, `--body` and `--value` are posts), `git commit`, `push`, `tag`, `notes`, `merge`,
`commit-tree`, or curl, wget or http sending data to github. It is found also behind a wrapper and its options
(`env -u GH_TOKEN gh`, `sudo -u USER`, `timeout -k 5 30`, `nice -n 5`, `xargs -I X`, `stdbuf`, `flock`, ...), after a
shell keyword (`if`, `!`, `then`, `do`, `while`, `until`, `{`), on a line continued with a backslash, inside
`bash -c '...'`, `sh -c` and `eval`, inside `$(...)` and backquotes (quoted or not), and as the command of
`ssh HOST CMD`, `find ... -exec CMD ;` and `wsl -e CMD`, and inside `$(...)` in a heredoc with an unquoted end
word. A heredoc ends where bash ends it (the end word with its quotes and backslashes taken off: `<<"E"OF`,
`<<EO\F` end at `EOF`); the lines after one that never ends are read as commands, and an end word with an escape
in `$'...'` is refused. For a command that holds a post that is read (see below
for the repos that go unread), it reads:

- the command's words (quotes taken off, heredocs included, also with `%XX` URL-encoding decoded), leaving out only
  words that are no text: the folder of `cd DIR`, `pushd DIR`, `git -C DIR`, `--git-dir`/`--work-tree`, the target
  of a `>` redirect or of `tee`, the paths `git add`/`rm`/`mv` stage (the push that sends them reads them), and the
  name of a file it reads (below). The whole command is checked, so a match in a part that posts nothing (a `grep`
  before the post) refuses too: the answer says to run that part on its own;
- the text, never the path, of the files the post reads, up to 5 MB each: the ones it names (`--body-file f`,
  `-F f`, `-F body=@f`, `< f`, `git commit -F f`, read in the folder of `git -C DIR`), files read inside `$(...)` or
  backquotes, and those of the commands piped into it (`cat f | gh pr comment 1 --body-file -`). A post that names a
  file the guard cannot read before the command runs is refused: no such file, a name built from a variable
  (`"$Q/body.md"`), a folder it cannot know (`cd "$Q"`, `popd`, `cd -`), or a file an earlier part of the same
  command writes with another program (`cp`, `mv`, `curl -o`, `sed -i`, a redirect of a program's output; a copy
  over a clean file is not read in its old form). A file written by `echo`, `printf` or a heredoc (`cat > f <<EOF`)
  passes: its text is in the command and read there. The answer says to write the file in a call of its own;
- for `git push`: exactly what that push sends, the commits of its refspecs (`HEAD`, a branch, `HEAD:refs/heads/x`,
  a sha, `--all`, `--tags`) that the remote does not have yet (`git log <sources> --not --remotes=<remote>`, plus
  the public tips below): their message, author and committer, file paths, the files (blobs) they add that the
  remote does not have (each read once; when the new files pass 1 MB, all that the remote's own tips reach is
  subtracted, not only the edge commits, so a rebased series sends only what is really new: the tips the remote
  lists to anyone, one `git ls-remote` asked as below, never a tracking ref by its name; no answer: nothing is
  subtracted and the push is read whole; a binary one is read too, as text;
  each distinct pair of adjacent lines is read once, as the many versions of a file a rebase sends share most
  lines, so an `re:` pattern is found across one line break, not two; a blob that
  matches is then checked line by line, so only a line a commit adds refuses), and the message and tagger
  of an annotated tag it pushes (named, `--tags`, or with `--follow-tags` the annotated tags on the commits it
  pushes). File paths are read in a pass of their own, so a binary file, an empty file and a renamed one count, and
  what a merge commit adds itself (a conflict fix) is read with `--cc`. The push's own config is read too:
  `push.followTags`, `remote.<name>.mirror` and `push.default=matching` widen a plain `git push` the way git does.
  Other local branches and tags are not read. A push from a folder the guard cannot know (`cd "$Q" && git push`) is
  refused. Git runs with no pager, external diff, textconv or fsmonitor, so the repo's own config runs nothing. More
  than `maxPushBytes` of distinct new text (default 20 MB) or four times that in new file versions, one file over
  5 MB ("not scanned: too big"; one edit to such a file too, as the file is read whole), or a push it cannot
  read within 30 s of its settings entry's 600 s (50 s under an entry from before #1891, which gives 60 s), is refused, never let through: push in parts, oldest first, or
  `git fetch` the refs the remote already has (a clone without them, shallow or never fetched, is read whole).

**Public tips: proof by commit, never by name.** A push of more than 50 commits (an upstream landing) also skips
what a repo of `leakGuard.publicRepos` (`owner/name`, exact; empty by default) already has: the guard asks each
one `git ls-remote --heads --tags https://github.com/<owner>/<name>.git` as anyone would (no git config, no URL
rewrite, no credentials, no prompt), and a branch or tag tip it lists that this clone has counts as public, with
everything it reaches. A ref's name or a remote's URL proves nothing: refs another remote's fetch refspec, a
`set-url` or `update-ref` wrote are read unless their commit is such a tip. No network, a failure, a private repo
listed by mistake or no answer within 10 s: that repo proves nothing and the push is read whole (and refused when
too big). **A fork that lands a public upstream lists it here**: without it, a landing that carries an upstream file
over 5 MB is refused however it is split, and the refusal of a push of more than 50 commits for its size or time
says so (as does `agent-guards self-check`). The push's own remote counts through its tracking refs for which
commits are read, as before, and through the tips it lists to anyone for which files are.

**Which repos go unread: fail closed.** `leakGuard.privateRepos` lists the **private** repos private text may go
to (`owner/name`, exact, no globs; for example `["example/private-notes", "example-org/private-app"]`). A post or
push goes unread only when **every** repo it may go to is on that list **and the guard is sure of it**. Every other
repo, a repo the guard cannot parse, and a target it cannot tell for certain are read. **Empty or missing (the
default): every post and push is read**, a private repo's too, and a refusal says to list the private repos. A
wrong guess therefore costs a refused post (visible, fixed with one line in the machine file), never a leak.

Keep the list to repos that are private and stay private. A repo that is made public must come off the list the
same day (the guard does not look visibility up). A renamed or transferred repo: list its new name, and its old
names too only while they are still private (GitHub redirects the old name, and old checkouts and `-R` still use
it).

`leakGuard.repos` was the old list of **public** repos. It is no longer read, and it is never read as a private
list: a machine file that still has it reads every post (as if no repo were private), `agent-guards self-check`
names it as a problem, and a refusal says to move to `privateRepos`.

Where a post goes, and when the guard is sure:

- `gh` with `-R`/`--repo` (`OWNER/NAME`, `github.com/OWNER/NAME` or a GitHub URL; also `-ROWNER/NAME`,
  `-R=OWNER/NAME`, before or after the subcommand; `.git` at the end is taken off), or naming its PR or issue by URL
  (`gh pr comment https://github.com/OWNER/NAME/pull/1`): those repos, every one of them counting.
  `gh issue develop --branch-repo` counts on top: the issue's own repo (`-R`, the URL, else the base repo below)
  gets the branch name too. A URL inside the posted text names none. Another host (`-R ghe.example.com/o/x`), an
  `-R` inside a group of short options (`-wR o/x`), one right after an option that may take it as its value (`-d` in
  `gh label create`), or a brace bash expands (`{-Ro/x,}`): not known;
- `gh api repos/OWNER/NAME/...` (or `https://api.github.com/repos/...`): that repo; it wins over `GH_REPO`, as in gh;
- the base repo, for a gh post with neither, and for `{owner}`/`{repo}` in a `gh api` endpoint: `GH_REPO=x` right
  before `gh` with no wrapper between (`env -i`, `env -u GH_REPO` and `sudo` drop it: not known); else the folder's
  remote, **only in the plain case**: the command has no `cd`/`pushd`, no subshell `( )`, no `bash -c`/`eval`, does
  not change git's remotes or config (`git remote`, `git config`, `gh repo set-default`, a write to `.git/` or a
  config file, `source`, `export`, `read`, `printf -v`), and does not name `GH_REPO` (but that prefix), `GH_HOST`,
  `GIT_DIR`, `GIT_WORK_TREE`, `GIT_CONFIG_*` or `XDG_CONFIG_HOME` anywhere; the guard's own environment has no
  `GH_REPO`/`GH_HOST`; and the checkout has exactly one remote, with one url, whose fetch URL, push URL and the URLs
  git makes of them (`insteadOf`, `pushInsteadOf`) are all the same plain GitHub repo, with no `gh-resolved` naming
  another one. An ssh host alias (`git@gh-work:o/x`) is no plain GitHub URL. Anything else: not known. So the
  placeholders are not judged like `-R`: they pass only in that plain case. `:owner`/`:repo` (gh fills these too)
  are always read;
- not known at all: `GH_HOST` set anywhere, an alias or extension (`gh pc 1 -b ...`), a word gh may read from a
  variable (`$R`, `"$@"`) other than an option's value, `xargs`, a post run by `ssh HOST`, `wsl -e` or
  `find -exec` (another machine's folder and config), another endpoint (`graphql`, `user/...`), `--hostname`,
  `gh gist`, `gh repo`, `gh copilot`, `gh extension`;
- `git push`: the remote's URLs as git rewrites them (all the same plain GitHub repo), or a URL given to it with no
  url rewrite set. A push is plainer than a gh post: a sticky `cd DIR &&`, `env NAME=value`, and steps that leave
  git alone (`git add`, `git status`, a build or test command, a file named `config/x.yml`, a message with
  "config" in it) are fine; not known: `git -c`, `--git-dir`, `GIT_CONFIG_*`, a remote or config change (`git
  remote`, `git config`, a write to `.git/`, to a config file git reads or to a file the guard cannot name first),
  `export`/`source`/`eval` and the like, and, for a push that names no remote, `git checkout`/`switch`/`rebase`/
  `branch` before it. When only that keeps a private push from going unread and the push holds a match, the
  refusal says to run the push in a call of its own (nothing about taking details out). A push after a step that
  makes or moves commits, branches or tags (`git commit`, `merge`, `pull`, `rebase`, `reset`, `checkout`, a new
  tag, `gh pr checkout`, `npm version`, a `fetch` when it sends a remote-tracking ref) is refused unless it goes
  to a private repo for sure: the guard reads the commits before the command runs, so it would miss new ones. A
  remote that is no GitHub repo (a local path) is read;
- `git commit` and the like: the checkout's remotes (the push that sends the commit is read on its own); curl and
  the like: the github URL they name.

A `cd` the guard cannot be sure sticks (in a subshell, a pipeline, after `&&` or `||`, inside `bash -c`, under
`if`/`do`) leaves the folder not known for what follows: a body file there cannot be read and a push from there is
refused. Operators written together (`(true); gh ...`, `true;(gh ...)`, `)&&`, `)|`) are split like any others.

**The fork's own GitHub tools.** T3 Code gives agents MCP tools that post to GitHub. A second settings entry runs
the hook for `mcp__<server>__create_issue`, `comment_on_issue` and `pull_request_create`, `_update`, `_respond`,
`_review` and `_merge`: every text of the call's input (values and keys, at any depth, also `%XX`-decoded) is read,
for the repos of each of its `repository` and `scope` (`OWNER/NAME`), `url` (a GitHub item or repo URL) and `key`
(`OWNER/NAME#N`) it is given; one that does not parse is not known. Where these do not decide a call of T3's own
server (`t3-code`), the guard takes the target T3 itself uses, from T3's own database
(`$T3CODE_HOME/userdata/statev2.sqlite`, else `~/.t3`; opened read-only, and only after a pattern matched):

- a new PR: the repo of the thread's worktree, else of the project's folder. `pull_request_create` has no repo field.
- an issue with no `url`/`scope`, or a PR by `number` alone: the repo of the project's folder (of `projectId`, when
  given). A project with an issue tracker bound in Settings posts there first: not known.
- a PR with no `number`: the branch's PR, so the worktree's and the project's repo. T3 ignores a `repository` then.

Claude Code's hooks have the thread's id. Codex's and Antigravity's have only its folder, so every thread and project
of that folder counts. A folder's repo is known only with exactly one GitHub remote, as for a plain `gh`. Everything
else is not known, so read: no database or one of another version, an `environmentId`, a field the guard does not
know, `GH_REPO`, `GH_HOST` or a git folder set in the hook's environment, and another server's tool that names no
repo. Other tools run unread.

On a match it refuses (exit 2) with the pattern file's **line number** only: the refusal never holds the pattern or
the matched text, so it can be pasted anywhere. It writes nothing (no log). Commands that post nothing (echo, grep,
read-only gh, a file written locally) always run, and the fast path passes a command that names no posting program
(gh, git, curl, wget, http, xh) without starting the hook.

Like the other guards it stops mistakes, not a hostile agent. Not seen: a `GH_REPO` or git setting exported by the
shell profile of the agent's Bash tool but not in the hook's own environment, and a shell alias or function named
`gh`. Not read: text built at run time (a split string such
as `'Alex Ex''ample'` is read as one word, but `"Alex Ex$x"` is not), other encodings than `%XX` (base64, `\u`
escapes), a program it does not know (`python3 -c` that posts), a commit made by a script, a command run on another
machine by other means than `ssh HOST CMD`, and the MCP tools of other names or servers that post (only the names
above are read). The push check takes what the remote has from the local remote-tracking refs: a ref that is stale
(the remote branch was force-pushed over or deleted, and not pruned) hides commits the push sends again, and a remote
never fetched makes it read old history. A refusal of a commit says to run `git fetch` first. `--follow-tags` reads
the annotated tags on every commit it pushes, also old ones the remote has. The repo's permissions
and review are the wall; this catches the slip before it is public.

## What happens on a match

The agent takes the detail out and runs the command again. If it is already in a commit, amend or rebase that
commit before pushing (the push check reads every commit the push sends).

## Old text: leak-scan

```sh
leak-scan --repo OWNER/FORK [--commits 300]     # exit 0 clean, 1 matches, 2 could not read
```

It reads, through the caller's gh login, every issue and PR (title and body), issue and PR comments, review comments,
releases, and the newest commits of the default branch (message, author, committer), and prints one line per match:
`MATCH <url> (<what>): pattern line <n>`. It changes nothing. Not read: PR review bodies, wikis, edit history.

Run it on a schedule as the agents' user, for example a crontab line:

```cron
17 6 * * * /usr/local/bin/leak-scan --repo OWNER/FORK >> ~/.local/state/leak-scan.log 2>&1
```

**Removing old text.** An edited issue, PR or comment keeps its old version in GitHub's edit history, visible to
anyone. To remove a detail, delete the comment (or ask GitHub support for an issue or PR body) and post it again
without it. A pushed commit stays reachable until the branch is rewritten and GitHub's caches expire; for a secret
(a token) rotate it instead.
