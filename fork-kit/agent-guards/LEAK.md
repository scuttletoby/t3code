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
`gh api` only with `-f`/`-F`/`--input` or a `-X` other than GET), `git commit`, `push`, `tag`, `notes`, `merge`,
`commit-tree`, or curl, wget or http sending data to github. It is found also behind a wrapper and its options
(`env -u GH_TOKEN gh`, `sudo -u USER`, `timeout -k 5 30`, `nice -n 5`, `xargs -I X`, `stdbuf`, `flock`, ...), after a
shell keyword (`if`, `!`, `then`, `do`, `while`, `until`, `{`), on a line continued with a backslash, inside
`bash -c '...'`, `sh -c` and `eval`, inside `$(...)` and backquotes (quoted or not), and as the command of
`ssh HOST CMD`, `find ... -exec CMD ;` and `wsl -e CMD`. For a command that holds a post to a guarded repo, it reads:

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
  a sha, `--all`, `--tags`) that are not on the remote it pushes to yet (`git log <sources> --not
  --remotes=<remote>`): their message, author and committer, added lines and file paths, and the message and tagger
  of an annotated tag it pushes (named, `--tags`, or with `--follow-tags` the annotated tags on the commits it
  pushes). File paths are read in a pass of their own, so a binary file, an empty file and a renamed one count, and
  what a merge commit adds itself (a conflict fix) is read with `--cc`. The push's own config is read too:
  `push.followTags`, `remote.<name>.mirror` and `push.default=matching` widen a plain `git push` the way git does.
  Other local branches and tags are not read. A push from a folder the guard cannot know (`cd "$Q" && git push`) is
  refused. Git runs with no pager, external diff, textconv or fsmonitor, so the repo's own config runs nothing. More
  than `maxPushBytes` of changes (default 20 MB), or a push it cannot read in 8 s, is refused: push fewer commits at
  once.

**Which repos are guarded.** `leakGuard.repos` lists the **public** repos, the ones whose posts and pushes are read
(`owner/name`, globs allowed, for example `["example/public-fork", "example-org/public-*"]`). A repo that is not on
the list counts as private: a post or push to it is not read, so a project may name itself and its private details
in its own private repo. A post whose repo is not known is read. **Empty (the default), every repo counts as
public**: every post and push is read, a private repo's too, and a refusal says to list the public repos. List
every public repo the machine's agents post to, and add a repo the day it is made public: the guard does not look
visibility up.

Where a post goes, decided the way the program decides it:

- `gh` with `-R`/`--repo` (`OWNER/NAME`, `HOST/OWNER/NAME` or a URL), or naming its PR or issue by URL
  (`gh pr comment https://github.com/OWNER/NAME/pull/1`): those repos; a URL inside the posted text names none;
- `gh` without them: `GH_REPO`, else the folder's GitHub remotes. `GH_REPO=x` right before `gh` is the one gh takes;
  a `GH_REPO` set elsewhere in the command (`export GH_REPO=x;`) or in the agent's environment counts next to the
  folder's remotes;
- `gh api ENDPOINT`: the repo of a `repos/OWNER/NAME/...` endpoint (the endpoint wins over `GH_REPO`, as in gh).
  `{owner}` and `{repo}` placeholders are filled as gh fills them, from `GH_REPO`, else from the folder's remotes,
  so `gh api repos/{owner}/{repo}/issues/1/comments` is judged like `-R`. Another endpoint (`graphql`, `user/...`)
  is not known;
- `git commit` and the like: the checkout's remotes; `git push`: the remote it pushes to; curl and the like: the
  github URL they name.

When a post names several repos (several remotes, `-R` and an item URL), it is read if any of them is guarded. Not
known (a gh post outside a checkout with no `-R`, `gh gist`, a folder from a variable): read.

**The fork's own GitHub tools.** T3 Code gives agents MCP tools that post to GitHub. A second settings entry runs
the hook for `mcp__<server>__create_issue`, `comment_on_issue` and `pull_request_create`, `_update`, `_respond`,
`_review` and `_merge`: every text of the call's input (values and keys, at any depth, also `%XX`-decoded) is read,
for the repo of its `repository` (`OWNER/NAME`) or `url`, else checked as not known. Other tools run unread.

On a match it refuses (exit 2) with the pattern file's **line number** only: the refusal never holds the pattern or
the matched text, so it can be pasted anywhere. It writes nothing (no log). Commands that post nothing (echo, grep,
read-only gh, a file written locally) always run, and the fast path passes a command that names no posting program
(gh, git, curl, wget, http, xh) without starting the hook.

Like the other guards it stops mistakes, not a hostile agent. Not read: text built at run time (a split string such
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
