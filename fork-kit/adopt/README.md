# adopt: set a repository up for the fork kit from one template

`fork-adopt` ([#850](https://github.com/scuttletoby/t3code/issues/850)) is meant to take the hand work out of
starting a project on the fork. This first part covers the GitHub side and only reads: it lists what a repository
has (rulesets, Actions settings, Actions secret names) and plans what a template would change. Applying the plan,
the Apps checklist, the project's own files and the fork-ci pin bump come in later parts. Like the review and labels
kits, it installs nothing: run it from a checkout of the fork.

| Command        | What                                                                                                    |
| -------------- | ------------------------------------------------------------------------------------------------------- |
| `github show`  | prints the repository's setup in the template's form: the list to trim into a template                  |
| `github plan`  | compares a template with the repository and prints each difference as one numbered line; writes nothing |
| `github check` | checks a template and prints a summary (no GitHub access)                                               |

```
python3 -I fork-kit/adopt/adopt.py github show --repo owner/name > github.json
python3 -I fork-kit/adopt/adopt.py github check --template github.json
python3 -I fork-kit/adopt/adopt.py github plan --repo owner/name --template github.json
```

`plan` exits 0 when nothing differs, 2 when something does, and 1 when the command line, the template or a read is
refused (a usage error is 1 too, never 2). `gh` must be on PATH. `gh api` runs with the caller's token (`GH_TOKEN` or
`gh auth`). Reading rulesets, Actions settings and secret names needs admin on the repository. Every read must succeed: when one is refused, the run stops with the read and GitHub's
message, and no plan is printed. GitHub lists a ruleset's `bypass_actors` only for a caller with write access to it,
so a ruleset read without them stops the run too: who may bypass is never guessed.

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

Every key may be left out. A template is refused with a plain message when it has an unknown key at any level
(except inside a rule's `parameters`, which are GitHub's own), a wrong type, an empty include list or rule list, a
ruleset or rule type named twice, a rule type that is not one of GitHub's (with the nearest one named) or that
belongs to push rulesets, a push ruleset, a secret name GitHub would refuse, a secret named twice (case does not
count), or a secret with an empty `why`.

## How plan compares

- Rulesets are matched by name. A missing ruleset is created. For one that exists, `target`, `enforcement`, the
  include and exclude lists (order does not count) and the rules are compared. A rule the template names but the
  ruleset lacks is added, and a rule the ruleset has but the template does not name is removed.
- A rule's `parameters` count only for the keys the template names, so GitHub's filled-in defaults are not
  differences. A list (such as `required_status_checks`) must have the same length, and each item must match a
  different item in GitHub's list, in any order. Fields GitHub adds to an item (such as a check's `integration_id`)
  do not count.
- A setting that weakens a rule is never left alone because the template leaves it out. `bypass_actors` are always
  compared: left out, they mean `[]` (nobody may bypass, GitHub's own default), so a ruleset that lets admins,
  organisation admins or an App bypass is a change. A `required_status_checks` or `workflows` rule's
  `do_not_enforce_on_create` left out means `false` (the check holds when a branch is created). The example names
  both.
- Rulesets inherited from an organisation are not read. Only the repository's own rulesets count.
- Secret names match without regard to case, as GitHub's do.
