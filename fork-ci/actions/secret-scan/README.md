# secret-scan

The fork's own secret scan, for any repository: [gitleaks](https://github.com/gitleaks/gitleaks), pinned by version
and SHA-256, over every commit a pull request or a push to any branch or tag adds, and on a schedule (or by hand) over
the whole history of every ref. The job log (public on a public repository) gets no gitleaks finding output: each
finding is listed by rule, file, line and short commit id only, never with its value, its commit's author or message,
or anything else gitleaks matched (gitleaks' own report stays in a temporary file). The scan is the fork's
[`fork-secret-scan.sh`](../../../.github/scripts/fork-secret-scan.sh) from the pinned release, so a pull request cannot
change the script (it can change the calling workflow: see "Not covered"). Its header has every range and every case
it refuses.

`fork-adopt project apply` writes the workflow below as `.github/workflows/fork-secret-scan.yml` (see
[adopt](../../../fork-kit/adopt/README.md)); `project plan` names any other workflow of the project that runs gitleaks
as a local copy to replace. The file is generated as-is: `project plan` reports any edit (an `upstream` input, say) as
`needs reconciliation`.

```yaml
name: Secret scan
on:
  pull_request:
  push:
  schedule:
    - cron: "17 4 * * 1"
  workflow_dispatch:
permissions:
  contents: read
jobs:
  scan:
    name: Secret scan
    if: ${{ !github.event.deleted }}
    runs-on: ubuntu-latest
    timeout-minutes: 30
    steps:
      - uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6
        with:
          ref: ${{ github.event.pull_request.head.sha || github.sha }}
          fetch-depth: 0
          filter: blob:none
          persist-credentials: false
      - uses: scuttletoby/t3code/fork-ci/actions/secret-scan@<release sha> # ci/vN
```

Every push is scanned, to any branch or tag: a branch is public from its first push, and a key pushed and then
force-pushed away or deleted within the week is still served by its commit id. A branch with a pull request gets a
push run and a pull request run. Run it once by hand after adopting: a `workflow_dispatch` run reads the whole history.

| Input      | Default        | Meaning                                                                                                                                                                                  |
| ---------- | -------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mode`     | `event`        | `event`: a pull request's or a push's added commits; a `schedule` or `workflow_dispatch` run, the whole history. `history`: the whole history on any event.                              |
| `upstream` | empty          | `owner/name` of a repository this one follows (a GitHub fork's parent): its commits are left out of every range. Empty: none, and no warning about it.                                   |
| `token`    | `github.token` | reads GitHub's activity record of a pull request's branch, so a head a force push replaced is scanned too (a failed read fails the job), and the scan's own fetches from this repository |

| Event                           | What is scanned                                                                                                                                                                                                       |
| ------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pull_request`                  | every commit the head has that the default branch has not, and every earlier head of the branch                                                                                                                       |
| `push`, default branch          | the commits the push adds (`before..after`); with no earlier tip (a new repository's first push) or one that cannot be fetched, the tip's whole history, with gitleaks' built-in settings (a push cannot set its own) |
| `push`, any other branch or tag | every commit the pushed tip has that the default branch has not                                                                                                                                                       |
| `schedule`, by hand             | every ref but pull request heads, whole history, with each commit's message, author and committer                                                                                                                     |

## Settings

Optional: a `.gitleaks.toml` (and `.gitleaksignore`) on the **default branch**; a pull request's own copy is never
read, so it cannot allow its own finding. Without one, gitleaks' built-in settings apply, with a warning: they skip
whole paths (lock files, `.svg`, `node_modules`). A reviewed fake key in a test: allow its exact value in
`.gitleaks.toml`, or put a `gitleaks:allow` comment on its line.

## Fails, never passes silently

- the gitleaks download fails (after 5 tries) or its checksum differs: the install step fails, nothing is unpacked;
- a finding; settings gitleaks cannot load; a shallow checkout; a commit content that cannot be fetched; gitleaks
  scanning fewer commits than the range holds; an octopus merge in the range;
- the earlier heads of a pull request's branch cannot be listed (a pull request from this repository).

Credentials: as in the fork's own scan (#317), the action first takes any token the checkout kept out of the git config
(and fails if one is left), so no fetch sends it; the generated workflow keeps none (`persist-credentials: false`). The
scan's fetches from this repository then get the `token` input for this repository's URL only, in the scan step's
environment, never in a file: a private repository's fetches work, and the upstream fetch carries no token.

## Not covered

- What a pull request can change: a `pull_request` run takes the workflow from the pull request, and a push run from
  the commit pushed, so a branch can change the pin, the inputs or the `if:` of its own runs (never the script of a
  release). Review changes to `.github/workflows/fork-secret-scan.yml` as code; pushes to the default branch and the
  weekly run use the reviewed file.
- `.gitleaks.toml` is not checked: an allowlist on the default branch that matches everything (`.*`) passes every
  finding. The fork checks its own copy in its tests; review this file like code.
- A failed weekly run alerts no one: it shows in the Actions tab, and GitHub may email whoever last changed the
  schedule. The fork's own sweep opens an issue; this one does not.
- A pull request from another repository (a fork): its head and every commit it adds are scanned, but not the heads a
  force push replaced there (this repository's activity record holds only its own branches).
- The scheduled run reads every ref, but not the tips GitHub's activity record lists that no ref holds any more (the
  fork's own sweep reads those too, with a record of the ones gone).
- Ref names, pull request titles, bodies and comments, and compressed contents (the script's header lists all of it).

Tests: `bash .github/scripts/fork-secret-scan.test.sh` (the scan, `GITLEAKS_BIN=path` for the real gitleaks) and
`python3 .github/scripts/fork-release-downloads.test.py` (the pinned download, its retries and its checksum).
