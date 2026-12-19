# checkout

`actions/checkout`, with its fetch and its checkout tried again after a connection error, through `git_retry`
(`.github/scripts/fork-git-retry.sh`, the one source).

A sparse or filtered checkout is a partial clone (`--filter=blob:none`): the fetch brings no file contents, and git
fetches each file the checkout writes from the promisor remote while it writes it. actions/checkout retries its own
fetch, but not that one: a moment's network trouble (`SSL connection timeout`, then `could not fetch <id> from promisor
remote`) fails the job (#2191). Here both go through `git_retry`: a connection error (git's words, or a try over its time
limit) is tried again, 4 tries in at most 150 s; any other error (a ref the repository does not have, a login) fails at
once.

| Input                       | Default                    | Meaning                                                                                |
| --------------------------- | -------------------------- | -------------------------------------------------------------------------------------- |
| `repository`                | `${{ github.repository }}` | `owner/name`                                                                           |
| `ref`                       | empty                      | a commit id, a full ref or a branch; empty: `github.sha` here, else the default branch |
| `token`                     | empty                      | for a private repository; empty fetches without one                                    |
| `path`                      | `.`                        | relative to the workspace; must be empty or absent                                     |
| `fetch-depth`               | `1`                        | commits of history; `0`: all                                                           |
| `filter`                    | empty                      | `--filter`; empty: `blob:none` when `sparse-checkout` is set, else none                |
| `sparse-checkout`           | empty                      | paths or patterns, one per line; empty: every file                                     |
| `sparse-checkout-cone-mode` | `true`                     | `false`: gitignore-style patterns                                                      |

No outputs. The names and meanings are actions/checkout's, so a step moves by changing its `uses:` line only, as long
as it sets no other input.

**Differences from actions/checkout:**

- **Empty path only.** A path that already has files fails at once. A self-hosted runner that reuses its workspace runs
  [git-clean](../git-clean/README.md) first, which empties it.
- **No credentials kept.** The token reaches the step's own git processes only (an `http.extraheader` in their
  environment), never `.git/config`. A later step that reads a file outside the checkout makes git fetch it without
  the token. That works for a public repository; for a private one, fetch the files in this step's place, or use
  actions/checkout.
- **A name is a branch** (`refs/heads/<name>`); give a tag as `refs/tags/<name>`. A commit id is the full 40 hex.
- **A whole tree's checkout** (no `sparse-checkout`) gets longer tries: 300 s each, 600 s in all.
- No submodules, LFS, `clean`, `set-safe-directory` or `show-progress`.

A later step that reads files the checkout did not write (both sides of a diff, say) fetches them first with
`git_fetch_blobs` from the same helper, in one batch, through `git_retry`:

```sh
. .github/scripts/fork-git-retry.sh
git diff --raw --no-renames --no-abbrev HEAD^1 HEAD | git_raw_blobs > "$RUNNER_TEMP/blobs"
git_fetch_blobs "$RUNNER_TEMP/blobs"
```

Needs bash (3.2 is enough), git and `timeout` (GNU coreutils; `gtimeout` on macOS).

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
steps:
  - uses: scuttletoby/t3code/fork-ci/actions/checkout@<release sha> # ci/vN
    with:
      fetch-depth: 2
      sparse-checkout: |
        /.github/
      sparse-checkout-cone-mode: false
```

Tests: `.github/scripts/fork-git-retry.test.py` (the action's step against a local repository that refuses connections
first).
