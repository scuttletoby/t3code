# Set up a project for the fork

`fork-adopt` ([#850](https://github.com/scuttletoby/t3code/issues/850)) helps you start a new project or check an
existing one against the same setup. Run it from a checkout of the fork. The project's index records its own
commands, check names, Apps and policy file locations. Shared behavior comes from the fork.

## Set up the checkout

From the project's root, point `ADOPT` at `fork-kit/adopt/adopt.py` in a fork checkout containing these commands.
Set `PROJECT` and `FORK` to their GitHub `owner/name` values. The test command is an argument list. Add `commands.build`
if CI needs a separate build step before tests. Commands run on GitHub-hosted Ubuntu in the starter workflow.

```sh
python3 -I "$ADOPT" project init --repo "$PROJECT" --fork "$FORK" --test-json '["make","test"]' > project-template.json
python3 -I "$ADOPT" project plan --template project-template.json
python3 -I "$ADOPT" project apply --template project-template.json
```

For an existing project, pass `--workflow .github/workflows/ci.yml --required-check Tests` in place of `--test-json`.
Repeat `--required-check` for each check. `init` imports an existing `.github/fork-ci.json` pin if present. For a project
that pins releases only in its workflow, pass its current tag with `--pin-tag ci/vN`. The tag and SHA must match a
commit on the fork's protected `ci-release` branch. Check the generated plan before committing it to the project.

`project apply` creates the index and missing starter workflows. Existing files are checked for drift and kept if they
differ. Resolve the differences in your template or keep your existing CI by naming it. The generated index is
`.t3code/project.json`; delete the temporary input template after committing the index. `project check` validates the
index offline and names each file whose fork CI sha or tag is not the index's (workflow pins, the scheduled workflow's
checkout, `.github/fork-ci.json`, the `pinFiles` below), with both values; with `--template` it validates that file
only. `project plan` checks the checkout. The index's `policies` map names the project's `review`, `capacity` and
`models` config files; `project init` names `.github/review-kit.json`, `.t3code/capacity-kinds.json` and
`.t3code/model-policy.json`, so point a key at the project's own file instead if it has one, or drop the key.
`project apply` writes a starter for each named file that is missing and never changes one that exists: the
[review kit](../review/README.md)'s defaults (`{"version": 1}`), a [heavy](../heavy/README.md) kinds file with a
`review` and a `test-run` kind, and a [model-guard](../model-guard/README.md) policy with `"mode": "off"` and no rows.
The model policy is read from a root-owned machine path, so copy it there once its rows are filled in. Two keys cannot
name one file, nor a file fork-adopt writes. Private host settings and credentials stay outside the project index.

The optional `precheck` key names the commands `fork-precheck` ([agent-guards](../agent-guards/COMMANDS.md)) runs in
place of vp's: `"precheck": {"lint": [["npm", "run", "lint"], ["npx", "tsc", "--noEmit"]], "test": [["npm", "test"]]}`.
Each key is a list of argument lists, run in order from the checkout's top with no file names added; `lint` replaces
`vp fmt` and `vp lint` (`fork-precheck --push` runs it too, so give commands that only check), `test` replaces
`vp test run`. A project that is not a vp project and sets neither (an index from before the key, or `[]`) gets a note
that no command is configured, not a failure. A pinned release that does not know the key refuses the index in
`project check`; a pin update still keeps it. Add it once the pin is at a release that knows it.

The last step validates and renders the project's [tool-fit kickoff report](../toolfit/SKILL.md). If there is no report
at `.t3code/tool-fit.json` (or the `toolFitReport` path in your index), the command reports that the kickoff audit
remains and exits 2. Run `project audit` again once an agent has collected evidence and written the report. An audit
needs evidence from the project and its tools, so an empty project file never passes as a completed audit.

## Secret scan

`project plan` offers `.github/workflows/fork-secret-scan.yml`, which runs the fork's
[secret-scan action](../../fork-ci/actions/secret-scan/README.md) pinned to the index's release: gitleaks (pinned by
version and checksum) over the commits of each pull request and of each push to any branch or tag, and weekly or by
hand over the whole history. Run it once by hand after `project apply` to scan the history. A `.gitleaks.toml` on the
default branch is optional, and not checked: review it like code. `github-template` makes its `Secret scan` check
required, so a pull request with a finding cannot merge. When another workflow of the project runs gitleaks itself (a
gitleaks action or image in a `uses:`, or a gitleaks command in a `run:`; a mention, a comment or a step's name is
not one), `plan` and `apply` print `replace local copy: <file>` and `plan` exits 2 until that job is removed.

The scan needs a pin whose release has the secret-scan action: `apply` refuses an older one, and so do `plan` and
`apply` whenever the index names `secretScan` at all. Such a release's `project.py` does not know the key, and the
scheduled pin update runs that `project.py`, so with the key in the index it would stop every week at "unknown key"
and never move the pin. Update the pin first (`project pin --write`), then set the key. From this release on, a pin
update keeps index keys it does not know, so a newer key cannot stop it again. With a pin that has the action,
`"secretScan": false` leaves the scan out (a project keeping a scan of its own).

Opting out after adoption: `plan` never deletes a file it generated, so with `"secretScan": false` the existing
workflow keeps running and `plan` no longer mentions it. In this order: set `"secretScan": false` in the index, then
regenerate the GitHub template and `github apply` it, which drops the required `Secret scan` check; then remove
`.github/workflows/fork-secret-scan.yml` and the index change in one pull request. Done the other way round, that pull
request (which no longer has the workflow) waits on a required check nothing reports.

What the scan does not cover (a pull request can change its own run's workflow, a failed weekly run alerts no one):
the action's README, "Not covered".

## Set up or bring GitHub up to date

After the project CI workflow exists on the default branch and reports the expected check, generate the GitHub
template from the index. Review the template against `github show`, especially on an existing project. Then apply
only the settings you want to manage. The starter template requires project CI, protects release branches and tags,
and gives the workflow token read access by default.

```sh
python3 -I "$ADOPT" project github-template > github-template.json
python3 -I "$ADOPT" github plan --repo "$PROJECT" --template github-template.json
python3 -I "$ADOPT" github apply --repo "$PROJECT" --template github-template.json
```

The template requires `Secret scan` unless the index has `"secretScan": false`, whatever the pin. On a pin older than
the secret-scan action nothing reports that check until `project pin --write` and `project apply` have put the scan on
the default branch: do those first, or every pull request (the scheduled pin update's included) waits on it.

With `"labels": true` (the generated template has it) `plan` and `apply` also bring the fork kit's general label
set, [`fork-kit/labels/general.json`](../labels/general.json) (the labels fork CI, the merge conveyor and the
owner-question rule read), to the repository: each missing label is a change to create. A label the repository has is
kept: one whose colour, description or name's case differs is listed as left alone, and changes only with
`--update-labels`. Labels the set does not know are counted, never touched. A label someone creates between the read
and the write is kept, never made twice. The project's own labels stay with the [labels kit](../labels/README.md).

`github apply` prints its plan, applies the named ruleset and Actions differences, then reads them again. GitHub App
creation and secret values are owner steps. Put required App slugs in the index's `apps` list and run `project apps` for
numbered links. Use `project apps --verify-app SLUG` with that App's JWT supplied via `GH_TOKEN` to verify repository
access. Use `github plan` with your normal admin authentication to verify which secret names are present. No secret
value is read, written or printed by adopt.

| GitHub command | What it does                                                                                                          |
| -------------- | --------------------------------------------------------------------------------------------------------------------- |
| `show`         | Prints the repository's rulesets, Actions settings, and existing secret names in template format.                     |
| `check`        | Validates the template offline.                                                                                       |
| `plan`         | Prints differences without writing.                                                                                   |
| `apply`        | Re-reads the live state, prints its plan, changes what differs and verifies. Run it again after an interrupted apply. |

`plan` and `apply` exit 0 when nothing remains, 2 when something differs or needs an owner step, and 1 on an error.
Use an admin-authorized `gh` login for the target repository. Rulesets with an ambiguous matching name or a different
target need reconciliation before applying. Unnamed rulesets, unrelated settings, and secret values stay with the owner.

## Keep fork CI current

The generated workflow opens one pin PR for the latest verified release and warns when the project's pin is more than
`forkCi.warnAfter` versions behind (default three). Set the repository secret `FORK_ADOPT_TOKEN` to a token
allowed to read the fork and push branches and open PRs on the project. Give the token Actions workflow write access
when the bump changes workflow files. A token that can trigger the project's usual PR checks is required. Set
`forkCi.scheduled` to `false` before generating files if another service owns pin updates. Generate the scheduled
workflow with a pin that contains this adopter, or bump an older pin manually with `project pin --write` first.

`project pin` shows the update plan. `project pin --write` updates the index, matching fork workflow pins, and the blob
IDs in `.github/fork-ci.json` if the project uses that file. A project that keeps the fork CI commit in other files too
(a `.github/checkout-state.json` `uses:` entry, review-kit links in `.github/lenses/*.md` or a review skill) lists them
in the index's `pinFiles` (paths or globs), and the update moves them with the rest. A fork reference is
`<fork>/<path>@<version>` or a link `<fork>/blob/<version>/...` (or `/tree/`), the version a `ci/vN` tag, a sha or a
short sha. On each line that holds one, the old tag becomes the new tag and the old sha, or a prefix of it, the new sha
cut to the same length, as the review gate's pin-only check reads a link line. A loose tag or sha belongs to the
nearest reference before it (else after it): one that belongs to another repository's reference stays, as do other
text and the line ends. The update refuses a pattern that names no file, a listed file that is not UTF-8 or holds no
fork reference, and one pinned to a third tag or sha. In `check`, each fork reference must be at the index's pin, and
on its line the loose tags must include the index's tag (an older tag there is history) and the loose shas the index's
sha or a prefix of it. The scheduled update runs the pinned release's `project.py`, so add `pinFiles` once the pin is at
a release that knows the key (`project check` refuses it otherwise). `project pin --open-pr` is the scheduled
workflow's entry point. It expects a clean checkout at the current default branch tip. An interrupted run can reuse its
own already-pushed branch if it contains the same changes. A PR does not merge itself.

A machine-side timer can run `project pin --open-pr --service --json` in each project's checkout on every release.
`--service` lets it run when `forkCi.scheduled` is `false` (the service owns pin updates there). The last line of
`pin --json` (plan or `--open-pr`) is one JSON object: `{"status": ..., "from": "ci/vN", "to": "ci/vM" or null, "pr":
url or null, "hold": the index's hold or null}`. `status` is `current` (`to` is `from`), `held` (`to` is null; nothing
read or changed), `planned` (plan only, exit 2), `opened` (a new PR), `exists` (a PR an earlier run opened) or
`disabled` (`--open-pr` without `--service` while `scheduled` is `false`). An error prints `adopt: ...` and no JSON
line, exit 1. Run it again after any stop: an existing PR or pushed branch is reused, and `--write` finishes its
pending release.

These index keys shape the update:

| Key                 | Meaning                                                                                                                                                                                                                                                                                                                                                                    |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `forkCi.hold`       | `{"until": "YYYY-MM-DD", "why": "..."}`, both required: the project stays on its pin through that UTC date. `pin`, `--write` and `--open-pr` print `held until <date>: <why>` and change nothing; after the date they update as usual, say the hold ran out and keep the hold in the index as it is. A hold without an end date is refused.                                |
| `forkCi.bumpLabels` | label names `--open-pr` puts on the pin PR (`gh pr create --label`), and adds to the PR an earlier run opened when one is missing; for a merge queue that picks up labelled PRs. The labels must exist in the project.                                                                                                                                                     |
| `pinConfigs`        | extra JSON pin files shaped like `.github/fork-ci.json` (`repo`, `sha`, `tag`, `files` blob map), project-relative paths (not the index, the pin file, a workflow or a `pinFiles` entry). Each must exist (a missing one is named and stops the run); the update moves it like the pin file, each blob id read again at the new sha, and `check` compares it the same way. |
| `pinFiles`          | text files with fork references (above).                                                                                                                                                                                                                                                                                                                                   |
| `pinRunsOn`         | the scheduled workflow's runner (below).                                                                                                                                                                                                                                                                                                                                   |

A workflow line that holds the pin outside a `uses:` step, such as `KIT_TREE: "<sha>:fork-kit/schedule-kick" # ci/vN`,
moves when it has the old full sha and a `# <old tag>` comment; a line with the old sha beside another tag stays, and
`check` names any such line whose sha or tag is not the index's. `forkCi.hold` and `forkCi.bumpLabels` are checked
strictly, so a pinned release that does not know them refuses the index (it never ignores a hold): add them once the
pin is at a release that knows them. A release before `pinConfigs` keeps the key but does not move those files.

The scheduled workflow runs on `ubuntu-latest`. `"pinRunsOn"` in the index names another runner: one label, or a list
of labels the runner must all carry (`"pinRunsOn": ["self-hosted", "light"]`). That runner needs `git` 2.31 or newer
(the step stops on an older one), `bash`, `gh` and `python3` on its path. Git gets `FORK_ADOPT_TOKEN` from `gh`
through the step's environment only (`GIT_CONFIG_*`, which also skips any credential helper the runner has); both
checkouts keep no credentials. So nothing is written to the runner's git config, and a self-hosted runner keeps no
token after the job. The step stops when `FORK_ADOPT_TOKEN` is missing or empty, as `gh` would then use the runner's
own login. It is a top-level key, so a pinned release whose pin update keeps index keys it does not know (see the
secret scan above) moves the pin with it set.

Use a runner that never runs pull request code, or one thrown away after each job: code that ran earlier as the
runner's user (a git hook left in the work folder, for example) can read the token while the step pushes. Two things
on the runner bypass the step's token, and the step cannot see them: a `.netrc` entry for github.com (git tries it
before any helper) and a `url.*.pushInsteadOf` rewrite in the runner's git config. Keep both off that runner.

A pin workflow generated before `pinRunsOn` ran `gh auth setup-git`, which writes a credential helper into the
runner user's global git config. `plan` names that file `needs reconciliation`: delete it and run `apply` again. On a
self-hosted runner that ran it, also remove both helpers it wrote:

```sh
git config --global --unset-all credential.https://github.com.helper
git config --global --unset-all credential.https://gist.github.com.helper
```

## Simplify first

Run `show` on the repositories you have and trim the output. Each secret comes out with an empty `"why"`, and
`check` refuses a template until every secret says what needs it, so each secret you keep has to earn its place.
What a template leaves out is never a change: `plan` lists such rulesets and secrets as "left alone", and dropping
them is a person's decision.

`show` leaves out push rulesets (target `push`), which a template cannot hold yet, and says so for each one on
stderr. So its output, once every `"why"` is filled in, passes `check`, and `plan` lists the push rulesets as left
alone.

## The template

[github.example.json](github.example.json) is the general starting point. Main needs CI before merge (rename the
`CI` check to your project's required check). Release branches and tags cannot be force-pushed or deleted, and tags
cannot be moved. Nobody may bypass any of them, and the CI check holds when a branch is created. The workflow token
is read-only by default and cannot approve pull requests.

| Key        | Meaning                                                                                                                                                                                                                                                                                |
| ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `rulesets` | the repository's own rulesets, in GitHub's shape: `name`, `target` (`branch`, `tag`), `enforcement` (`active` by default, `evaluate`, `disabled`), `conditions.ref_name.include` and `exclude`, `rules` (`type` and optional `parameters`), `bypass_actors` (`[]`, nobody, by default) |
| `actions`  | `enabled`, `allowed_actions` (`all`, `local_only`, `selected`), `default_workflow_permissions` (`read`, `write`), `can_approve_pull_request_reviews`; only the ones named are compared                                                                                                 |
| `secrets`  | Actions secrets the repository needs: `name` and `why`; their values are never read or written (`plan` says which ones to add by hand)                                                                                                                                                 |
| `labels`   | `true`: the fork kit's general label set (above); left out or `false`: labels are not read or compared                                                                                                                                                                                 |

Every key may be left out. A template is refused with a plain message when it has an unknown key at any level
(except inside a rule's `parameters`, which are GitHub's own), a wrong type, an empty rule list, a ruleset or rule
type named twice, a rule type that is not one of GitHub's (with the nearest one named) or that belongs to push
rulesets, a push ruleset, a `pull_request` rule that does not name `required_approving_review_count`, a bypass actor
that does not name all of `actor_id` (a number, or `null` for organisation admins and deploy keys), `actor_type` and
`bypass_mode`, a secret name GitHub would refuse, a secret named twice (case does not count), or a secret with an
empty `why`. An empty include list is allowed, as GitHub allows it (the ruleset then applies to nothing).

## How plan compares

- Rulesets are matched by name. A missing ruleset is created. For one that exists, `target`, `enforcement`, the
  include and exclude lists (order does not count) and the rules are compared. A rule the template names but the
  ruleset lacks is added, and a rule the ruleset has but the template does not name is removed.
- A rule's `parameters` count only for the keys the template names, so GitHub's filled-in defaults are not
  differences. A list (such as `required_status_checks`) must have the same length, and each item must match a
  different item in GitHub's list, in any order. Fields GitHub adds to an item (such as a check's `integration_id`)
  do not count.
- Three settings that weaken a rule are never left alone because the template leaves them out:
  - `bypass_actors` are always compared: left out, they mean `[]` (nobody may bypass, GitHub's own default), so a
    ruleset that lets admins, organisation admins or an App bypass is a change. Each actor the template names must
    name who and how, so it cannot match any actor.
  - A `required_status_checks` or `workflows` rule's `do_not_enforce_on_create` left out means `false` (the check
    holds when a branch is created).
  - A `pull_request` rule must name `required_approving_review_count`, so a ruleset that needs fewer approvals is a
    change.

  Any other rule parameter the template leaves out is not compared, whatever its value (for example a
  `pull_request` rule's `require_code_owner_review`): name it to hold it. The example names the first two.

- Rulesets inherited from an organisation are not read. Only the repository's own rulesets count.
- Secret names match without regard to case, as GitHub's do.
