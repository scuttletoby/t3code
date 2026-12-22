# owner-questions

Lists the open **owner questions** of a project's GitHub repositories, the issues that wait for the owner's decision,
and in `label` mode keeps the rule's label on exactly the ones still waiting. With the label on every waiting question,
a listing by label finds them all, also in a repository with too many open issues to read in full (T3's "Waiting on
you" page reads up to 200 per repository, plus every labelled one).

## The rule

An issue (not a pull request) **asks the owner** when it carries the label, or its title starts with one of the title
prefixes as a word (`Owner question: ...`, not `Owner questions are ...`), or, with `topicQuestionTitles`, it reads
`<Topic> Q<n>: ...` (`Issues page Q1: how far?`). Case does not matter. A comment **answers** it when it starts with
the decision prefix, then an optional ISO date, then `:` or ` (` (`Owner decision: yes`, `Owner decision (in chat):
yes`, `Owner decision 2026-11-14: yes`, bold allowed); `Owner decision needed ...` does not. Only someone who may decide answers: the comment's GitHub `author_association` is
`OWNER`, `MEMBER` or `COLLABORATOR`. Anyone can comment on a public repository, and a stranger's `Owner decision:`
answers nothing. A question asked again (its label put back by a person after the last decision) waits again until a
newer decision; a label this action put on (a bot's, or, with a personal access token, the token's own login's) does
not ask again. The defaults:

| Key                   | Default                       |
| --------------------- | ----------------------------- |
| `label`               | `status:needs-owner-decision` |
| `titlePrefixes`       | `["Owner question"]`          |
| `topicQuestionTitles` | `true`                        |
| `decisionPrefix`      | `Owner decision`              |

This is the rule of T3's own pages and tools (`packages/contracts/src/forkOwnerQuestions.ts`); both copies run the
cases in [`rule-cases.json`](rule-cases.json) (who may decide, the dated form and the re-ask rule), so they cannot
drift. T3's "Waiting on you" page applies the re-ask rule from the issue's label events (T3's GitHub issue read marks a bot's,
so this action's own label does not ask again there either). It applies the author check too: T3's GitHub issue read asks GitHub
who wrote each decision comment (one REST read more, only for an issue that has one), and a decision whose author it
could not read decides nothing there, so the question shows.

Known limits (the first two fail toward "waiting": the label stays, the question shows; the third toward "answered"):

- **An edited comment.** A decision's time is when its comment was written. An older comment edited into a decision
  counts, but not against a person's label put on after it was written: post a new decision instead.
- **A private organisation member.** In an organisation's repository, a member whose membership is private may be
  `CONTRIBUTOR` to the workflow's token, and their decisions then count for nothing. Make the membership public, add
  them as a collaborator, or run with a token of a member of the organisation.
- **A personal access token that is a person's.** The token's own label events are this action's writes, so a label
  that person puts back by hand does not ask again either. Use `GITHUB_TOKEN`, an app's token or a bot account's.

## What it does

- Reads every open issue of each repository (all pages) and the comments of each owner question that has any, and the
  label events of a labelled one that a decider has answered (and once, when a person's label event is found, the
  token's own login: `GET /user`; a 403 there means a token with no user, read as none, but a rate-limited 403 or a
  429 fails the step).
- Writes the waiting questions to the job summary (a table) and the log, and sets the outputs.
- **The template check** (input `template`, default `report`): names the parts of the
  [owner-question template](../../../docs/fork/owner-questions.md) each waiting question's body lacks, in the summary's
  Template column, a `template: owner/repo#N lacks ...` log line and the `incomplete` output. It only reports: it never
  fails the step or writes to an issue, and answered questions are not checked. Only the part names leave the body.
  `off` checks nothing. Its cases are in [`template-cases.json`](template-cases.json).
- **`label` mode:** puts the label on a waiting question that lacks it (a question asked by title), and takes it off an
  answered one that still has it. Nothing else is written, and a second run changes nothing. GitHub creates the label
  on its first use if the repository has none. A label someone took off between the read and the write (a 404) is
  already off: no change, no error.
- **Fails the step** (exit 1, an `::error::` line, no outputs) when the config cannot be read or is not valid, or a
  read or label write fails. It never guesses: a question whose comments could not be read is neither listed nor
  relabelled.

## Config

Optional, in the project's repository (default `.t3code/issues.json`, the file T3's server reads for the same
project). Without it, the action reads the running repository with the defaults.

```json
{
  "repositories": ["owner/web", "owner/docs"],
  "ownerQuestions": { "label": "needs-decision", "titlePrefixes": ["Decision needed"] }
}
```

- `repositories`: the `owner/repo` names to read; default the running repository (`repo` input). An empty list is
  refused.
- `ownerQuestions`: any of the rule's keys, replacing the default; an unknown key or a wrong type is refused. T3's
  pages use the defaults until they read this key, so rename only a project that does not rely on them.

## Inputs and outputs

| Input      | Default                    | Meaning                                                              |
| ---------- | -------------------------- | -------------------------------------------------------------------- |
| `config`   | `.t3code/issues.json`      | the config's path in the checkout                                    |
| `mode`     | `list`                     | `list` reads only; `label` also changes labels                       |
| `template` | `report`                   | `report` names the template parts each waiting question lacks; `off` |
| `repo`     | `${{ github.repository }}` | the repository read when the config names none                       |
| `token`    | `${{ github.token }}`      | reads issues; in `label` mode it needs `issues: write` on every repo |

| Output       | Meaning                                                                                     |
| ------------ | ------------------------------------------------------------------------------------------- |
| `count`      | how many owner questions wait                                                               |
| `changed`    | how many labels `label` mode put on or took off (`0` in `list` mode)                        |
| `questions`  | the waiting questions, a JSON array of `{repo, number, title, url, labelled}`               |
| `incomplete` | the waiting questions that lack template parts, `{repo, number, missing}` (`[]` when `off`) |

All four are empty when the step failed.

## Usage: a thin adapter

A project adds one small workflow; its facts (repositories, wording) stay in its config file. Pin a release commit by
its full SHA ([why](../../README.md#pinning)). The token of a run reaches only its own repository: to label in
another one, pass a token that may write its issues.

```yaml
name: Owner questions
on:
  issues:
    types: [opened, edited, closed, reopened, labeled, unlabeled]
  issue_comment:
    types: [created, edited, deleted]
  workflow_dispatch:
permissions: {}
concurrency:
  group: owner-questions
  cancel-in-progress: false
jobs:
  label:
    # The default branch only: a workflow_dispatch may pick any branch, whose config could rename the label. Issue
    # events run on the default branch.
    if: github.ref == format('refs/heads/{0}', github.event.repository.default_branch)
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions:
      contents: read
      issues: write
    steps:
      - uses: actions/checkout@<sha> # v6
        with:
          sparse-checkout: /.t3code/issues.json
          sparse-checkout-cone-mode: false
      - uses: scuttletoby/t3code/fork-ci/actions/owner-questions@<release sha> # ci/vN
        with:
          mode: label
```

On issue and comment events a new question is labelled at once, and no timer is needed: each run reads every open
question. The workflow runs the default branch's code, and issue text is only data to the action. The fork runs it
from [fork-issue-labels.yml](../../../.github/workflows/fork-issue-labels.yml).

Tests: `owner_questions.test.py` (the shared rule cases, the template cases, the config, both modes and every failure
against a fake `gh api`).
