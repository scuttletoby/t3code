# check-record

A composite action with two commands that answer one question: **which parts of this run were already tested on the
same inputs, by a run we can trust?** `write`, at the end of a run, records what each part (a job, or a group of
checks) tested and how it ended. `plan`, at the start of a later run (a push, a re-label, a merge train, main, a
release), reads such a record and names the parts that may skip. Every part it cannot prove runs.

It is the general half. The project half is a JSON config in the calling repository: the parts and the files each
one reads, the workflow, and how old a record may be. How the record travels from one run to the next (an artifact,
and where the producer publishes its sha256) is the caller's workflow.

## What a part's reuse needs

`plan` reads the config from the **base** commit (`git show <base>:<config>`), never from the candidate, so a pull
request cannot loosen its own rules. Then, in this order, any "no" means every part runs:

1. Reuse is on (`enabled` is not `false`; anything but `true` or `false` is a config error) and the event is not one
   of `fresh_events` (default `schedule`): the daily run stays cold, so it finds what reuse could hide.
2. A record was given, it is version 1, and its sha256 is the one the producing run published (`--record-sha256`).
3. **The producer:** the run JSON (`GET /repos/{repo}/actions/runs/{id}/attempts/{attempt}`, the record's attempt) is this repository's configured workflow,
   the same run id, attempt and event the record names, `completed`, not from another repository's pull request, and
   started within `max_age_hours` (default 24). For a pull request its `head_sha` is the record's head; for a push,
   merge group or schedule it is the tested commit. A dispatch is not compared: its `head_sha` is the ref it was
   started on, not what it tested, so it proves nothing (a train dispatched on main that tests a merge commit). A
   record of any other event, or a run whose head repository GitHub no longer names, is refused.
4. **The workflow and the files that write records** (`producer`, default `^\.github/`, the workflow and the config
   always) are the same as at the base in two commits: the one the run's workflow came from (the merge commit for a
   pull request, `head_sha` for every other event) and the one it tested, whose scripts and local actions it ran. For a
   pull request they must also be the same at the run's `head_sha` as where that head left the base branch. Those two
   commits come from GitHub and git, not from the record, so a pull request that edits the workflow, a script it runs
   or the config cannot vouch for its own results, not even with a record that names a clean commit as the tested one.
   For a train, this needs [a writer of its own](#what-the-record-writer-needs).
5. The config is the one the record was written with (the same blob).

Then, part by part, a part runs when:

- the config says `always` (the secret scan of every commit, history checks, packaging: what depends on more than the
  tree);
- the record lacks it, or it was not `success` (a partly green or cancelled run reruns only what did not pass), or its
  coverage was `selected`, not `full`;
- its **inputs digest** differs. The digest covers the git blob of every file its `inputs` match, the config's
  `shared` inputs, the `producer` files, the workflow and the config, its own definition and the digests of the parts
  it runs `after` (the dependency graph). So a change of a script the workflow runs reruns every part, and `producer`
  files need no second listing in `shared`. It is computed on the candidate commit: on a pull request, GitHub's merge
  commit, so a moved base reruns only the parts whose inputs the base changed;
- the run that really ran it started over `max_age_hours` ago, or the record does not say when (a carried result ages
  from its own run, not from the run that carried it);
- a tool it names (`tools`) has another version than in the run that really ran it, or an empty one (both sides pass the
  same `name=version` lines);
- a part it runs `after` runs;
- an artifact it kept is not under `--artifacts` with the recorded sha256.

Anything unreadable (no config on the base, a broken record, a git error, a commit this checkout does not have) is
"every part runs", with the reason. One malformed part in a record runs; the others are still checked on their own.

## What the record writer needs

Everything in a record but the run's own fields is the word of the code that wrote it. `plan` checks part of that word
for a pull request, a push and a merge group, whose `head_sha` GitHub reports, but only the `producer` files: a change
outside them that runs in the writer's job (an install script in `package.json`) could still alter the writer. For a
**dispatch** (a merge train) it can check nothing: the run JSON does not say what a dispatch tested, so a writer that
ran from the tested commit could name any other one. So a workflow that writes records, **on every event**, must:

- run `command: write` in a job of its own, which checks out the repository only for its git objects and runs nothing
  from the tested commit: no script, no local action (`uses: ./…`), no install step;
- pin this action there to a release commit by its full SHA, never a path of the checkout. Listing the action's folder
  in `producer` does not replace that;
- take the results from `needs.<job>.result` and the tested commit from the event, the dispatch's own input or the
  trusted job that made the merge, not from an output or file of a job that ran the tested commit;
- publish the `sha256` from that same job.

Without these, do not give its records to `plan`.

A pull request whose commits reached the base branch by a **fast-forward** (no merge commit, no squash) is one of the
base's first parents itself, so the base's history no longer says where its commits began: `plan` trusts no pull
request record whose head is such a commit.

Known limit: the run JSON does not reliably say which branch a pull request run merged into. A pull request **into a
branch other than the trusted one** takes its workflow from that branch, so the caller must not give such a run's
record to `plan`.

## Carrying results forward

A run that reused parts passes its plan file to `write` (`plan` input). The record then carries each reused part, with
`reused_from` naming the run that really ran it, `created_at` the start of that run and `tools` its tool versions, as
long as its digest on this run's tested commit is still the one the plan reused. So a result made on a pull request
reaches the merge train, the push to main and the release, and each one checks it again against its own base, until the
result is `max_age_hours` old. A plan names the commit it was made for: `write` carries nothing from a plan for another
commit, or from one that is missing or broken, and still records the parts this run ran.

## Selection against full runs

`compare --selected A --full B` reads two records of the same tree: every part the full run failed that the other
counted as passed (ran, reused or skipped) is a miss, exit 1. Run it on a sample of same-tree full runs before narrowing
further; after any miss, turn reuse off (`enabled: false`) and fix the inputs map first. Records of different trees, or
a "full" record that is no full run (no parts, or selected, reused, cancelled, skipped or missing ones), exit 2.

## Before a push

`affected --config C --base origin/main [--fast]` prints, one per line, the parts the change from the merge base to
`HEAD` reaches, by the same digests CI uses, and with `--fast` only the parts marked `fast`, each with its `command`.
A pre-push hook can run those first. Its answer is advice for the machine: CI never trusts a local result.

## Config

```json
{
  "version": 1,
  "repo": "owner/repo",
  "workflow": ".github/workflows/ci.yml",
  "max_age_hours": 24,
  "fresh_events": ["schedule"],
  "shared": ["^package\\.json$", "^pnpm-lock\\.yaml$"],
  "producer": ["^\\.github/", "^tools/ci/"],
  "parts": {
    "lint": { "inputs": ["^src/"], "fast": true, "command": "npm run lint" },
    "build": { "inputs": ["^src/", "^build/"], "tools": ["node"] },
    "unit": { "inputs": ["^tests/"], "after": ["build"], "tools": ["node"] },
    "secrets": {
      "inputs": ["."],
      "always": true,
      "why": "every commit of the change, not only its tree"
    }
  }
}
```

`inputs`, `shared` and `producer` are Python regular expressions (`re.search` on each repository path). Unknown keys,
an `after` that names no part, an `enabled` that is not `true` or `false`, a `max_age_hours` that is no finite number, a
`fresh_events` that is no list of names, or a circle of `after`s are config errors: every part runs. Any
change of the config makes the next run full.

## Usage

Pin a release commit by its full SHA, never a commit of main ([why](../../README.md#pinning)):

```yaml
jobs:
  plan:
    outputs:
      reuse: ${{ steps.plan.outputs.reuse }}
    steps:
      - uses: actions/checkout@<sha> # the default ref: on pull_request GitHub's merge commit
        with: { fetch-depth: 0 }
      # The caller's half: find the newest record of this head or tree, download it with the run JSON, read the sha256
      # its run published (for instance in the result job's last step name), and fetch the record's tested commit and
      # the run's head_sha when the checkout lacks them. Nothing found: leave them empty.
      - id: plan
        uses: scuttletoby/t3code/fork-ci/actions/check-record@<release sha> # ci/vN
        with:
          command: plan
          # The trusted branch itself, on every event. Never github.sha: on merge_group, or a dispatch of a feature
          # branch, that is the candidate, which would bring its own config and be compared with itself.
          base: origin/main
          record: ${{ steps.find.outputs.record }}
          record-sha256: ${{ steps.find.outputs.sha256 }}
          run-json: ${{ steps.find.outputs.run_json }}
          tools: |
            node=${{ steps.versions.outputs.node }}
          out: plan.json
  lint:
    needs: plan
    if: ${{ !cancelled() && !contains(fromJSON(needs.plan.outputs.reuse || '[]'), 'lint') }}
```

Always test "is it in `reuse`", never "is it in `run`": a failed or skipped plan leaves `reuse` empty, and empty means
run. At the end, `command: write` with `head`, `base`, the run's own run JSON, one `part=<needs.<job>.result>` line
per part that ran, and `plan: plan.json`, gives the record and its `sha256` output. Its `base` is the one the tested
commit was built on: `HEAD^1` for a merge commit, else an ancestor of the head. Upload the record only when that output
is not empty.

## State

- **Run again:** the same inputs write the same bytes, and the same record plans the same way. A record reads no
  clock: its start times are the runs' `created_at`, from their run JSON.
- **Stopped half-way:** the record and the plan are written to a temporary file and renamed, so a stop leaves the old
  file or none. A record cut short on download is unreadable, so every part runs. `write` without a readable plan
  records what this run ran and carries nothing.
- **Refused:** a `write` that cannot prove its record removes an older one at `out`, so no caller uploads that as this
  run's. When it cannot remove it, the step fails.
- **Old or empty:** no record, an empty one, another version, a run over `max_age_hours`, or another config: every
  part runs. So does a part whose record entry has no `created_at`, or that names a tool and has no `tools`.
- **Forged or odd:** a record that is not the one its run published, or whose pull request changed the writer, reuses
  nothing. A value of the wrong type is a reason to run, not a crash, and text from a record is put on one line, so it
  cannot write a step output of its own.

## Tests

[check_record.test.py](check_record.test.py) builds real commits (a base, a head, GitHub's merge commit) and replays a
re-label, a cancelled run, a moved base, a dispatch whose `head_sha` is not what it tested, a partly green run, a
changed script (in the candidate, in what a train tested, and in a pull request whose record names another commit), the
carry from a pull request to main with its age and tools, and the state questions above.
