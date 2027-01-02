# labels: one general label set, project labels on top

Every repository that adopts the fork kit gets the same small **general** set of issue labels (kind, size, priority,
status and the merge conveyor's three), written once in [general.json](general.json). A project adds its own labels and
says which groups an issue must have in the `labels` section of its `.t3code/issues.json`, the file the
[owner-questions](../../fork-ci/actions/owner-questions/README.md) action already reads. Like the review kit it installs
nothing: run it from a checkout of the fork.

| Command   | What                                                                                                             |
| --------- | ---------------------------------------------------------------------------------------------------------------- |
| `sync`    | creates the missing labels and fixes colour, description and the name's case; never deletes; lists the rest      |
| `relabel` | applies a reviewed list of label changes (and retitles) to open issues, checking each result against the rules   |
| `status`  | `size:big` on an issue with sub-issues, `status:blocked` from GitHub's "blocked by" links, `status:needs-labels` |
| `claim`   | claims an open issue for an agent run: `status:in-progress` and one claim comment                                |
| `release` | takes a claim off                                                                                                |
| `stale`   | releases claims older than `--hours` (24) that no open pull request mentions                                     |
| `check`   | prints the config's labels and groups (no GitHub access)                                                         |

`sync`, `relabel`, `status` and `stale` are dry runs unless `--apply`. Both read the repository in one bulk read (all pages) and
compare before they write, so a second run changes nothing and a run stopped half-way is finished by the next one.

```
python3 -I fork-kit/labels/labels.py --config .t3code/issues.json sync --repo owner/name
python3 -I fork-kit/labels/labels.py --config .t3code/issues.json sync --repo owner/name --apply
python3 -I fork-kit/labels/labels.py --config .t3code/issues.json relabel --repo owner/name --tsv list.tsv
```

`gh api` runs with the caller's token (`GH_TOKEN` or `gh auth`); writing needs `issues: write`.

## The general set

The names and colours are SkyRPG's, so a project that already uses them needs no relabel.

| Group    | Labels                                                                                               | Rule         |
| -------- | ---------------------------------------------------------------------------------------------------- | ------------ |
| `type`   | `type:bug`, `type:feature`, `type:tech-debt`, `type:ops`, `type:test`, `type:docs`, `type:refactor`  | at most one  |
| `size`   | `size:small` (about an hour), `size:medium` (contained), `size:big` (multi-part, usually sub-issues) | at most one  |
| `prio`   | `prio:high`, `prio:medium`, `prio:low`                                                               | at most one  |
| `status` | `status:needs-owner-decision`, `status:blocked`, `status:in-progress`, `status:needs-labels`         | set by tools |
| (none)   | `question:visual` (owner question about a look: its pictures are in the issue; `agent-guards` asks)  |              |
| (none)   | `fork:merge-ready`, `fork:merge-blocked`, `fork:merge-first` (pull requests, the merge conveyor)     |              |

`fork-adopt github plan` and `apply` create the missing ones in an adopting repository from this same list
([adopt](../adopt/README.md)). Tools check some of these by name, so the names stay: `status:needs-owner-decision` is the owner-question rule's
default label, `fork:merge-*` the conveyor's. "Ready" is no label: an open issue with no `status:*` label.
`fork:merge-first` goes on a `fork:merge-ready` pull request that should land before the others (for example the fix of
a flaky test that keeps turning trains red): once it is green the conveyor tests and merges it alone first, then
builds its usual trains.

A group counts every label on the issue whose name starts with one of its prefixes, also one the config does not list
(a project's `plugin:<id>` labels from its own registry), without regard to case.

## The project's section

```json
{
  "labels": {
    "required": ["type", "size", "area"],
    "unset": { "prio": "prio:medium" },
    "groups": { "area": { "prefixes": ["area:"] } },
    "project": [
      { "name": "area:ci", "color": "bfdadc", "description": "Fork CI, runners, merge path" }
    ]
  }
}
```

| Key        | Meaning                                                                                                      |
| ---------- | ------------------------------------------------------------------------------------------------------------ |
| `project`  | the project's own labels: `name`, `color` (six hex digits, no `#`), `description` (at most 100 characters)   |
| `groups`   | more groups: `prefixes` (a label is in the group when its name starts with one) and an optional `max`        |
| `required` | the groups every open issue needs at least one label of                                                      |
| `unset`    | for an optional group, the label tools read an issue without one as (the fork: no `prio:*` counts as medium) |

Every key may be left out; an empty section means the general set alone with nothing required. Refused, with a plain
message and nothing written: a missing file, an empty or broken file, a file with no `labels` section (a project that
has not adopted the set: nothing is guessed), an unknown key at any level, a wrong type, a project label or group
that is the general set's, a label defined twice (case does not matter: GitHub's names do not tell it apart), a
required or unset group that does not exist, an unset label that is not one of its group's, and an unset required
group.

## sync

Reads the repository's labels once, then:

- **creates** each config label the repository lacks (one made by someone between the read and the write is
  updated in place, never made twice);
- **updates** one whose colour (compared without case), description or name's case differs;
- **lists** the labels the config does not know (upstream's, GitHub's defaults) and leaves them alone. It never
  deletes a label, so no issue loses one.

## relabel

A tab-separated list, one issue a row: `number`, the labels to add, the labels to remove (each separated by commas,
an empty cell for none) and an optional new title. A first line starting with `number` is a header; a line starting
with `#` and no digit is a comment; `#12` is issue 12.

```
number	add	remove	title
12	type:bug,size:small,area:ci	question
#14	type:feature,size:big,area:ui		Owner question: which way?
```

It reads the open issues once and works out each row against the issue as it is now. A row whose issue is no longer
open is skipped (closed after the review). It **refuses the whole list, before any write**, when a row adds a label
the config does not have or the repository lacks (run `sync --apply` first), names a pull request, or would leave an
issue breaking the rules (a required group missing, more than a group's `max`). The dry run prints each change, each
open issue the list does not cover with what it lacks, and the refusals. With `--apply` it writes only the
differences: a label someone took off since the read is already off, no error.

Owner questions are not labelled through this list: the owner-questions action puts its label on and takes it off,
and a label put on by a person's token would read as the question asked again.

## status

GitHub records the links; the labels follow them, so a listing by label finds them (D3 of #1255). One bulk read of the
open issues, then per issue:

- **sub-issues** put `size:big` on and take any other `size:*` off. `size:big` is never taken off here: an issue
  with no sub-issues may still be big.
- **"blocked by" links** put `status:blocked` on while one of the blocking issues is open, and take it off once every
  one is closed. The list of blockers is read only for an issue whose summary shows links or that has the label
  already. A `status:blocked` with no links behind it (waiting on an outside fix) was a person's and stays.
- **required groups** (the config's `labels.required`): `status:needs-labels` goes on while one of them has no label
  (counted after the changes above, so `size:big` from sub-issues fills the size group), also on an issue a person
  filed on github.com, and comes off once each group has one. With no required groups it is neither put on nor taken
  off (another lint may own it there).

It refuses, before any write, to put on a label the repository lacks (run `sync --apply` first). Pull requests are
not touched. The [issue-labels](../../fork-ci/actions/issue-labels/README.md) action runs it (and `stale`) from a
workflow.

## Claims

An agent run that works on an issue claims it, so another run (or a person) can see it is taken (D4):

```
python3 -I fork-kit/labels/labels.py claim --repo owner/name --issue 12 --run <run id>     # 0 claimed, 3 taken
python3 -I fork-kit/labels/labels.py release --repo owner/name --issue 12 --run <run id>   # at the run's end, no PR
python3 -I fork-kit/labels/labels.py stale --repo owner/name --apply                       # hourly: over 24 h, no PR
```

- **A claim** is `status:in-progress` and one comment with a hidden marker naming the run (letters, digits and
  `._:/#-`, at most 200). The label is the claim, the comment says whose. Only a comment by someone who can write the
  repository (`OWNER`, `MEMBER`, `COLLABORATOR`) or by a bot counts: on a public repository anyone can comment.
- **A claim writes the comment first, then the label.** The same run again changes nothing. **Another run's claim**
  is refused with exit status 3, nothing written, and so is a **`status:in-progress` with no claim comment**: a
  person's, left alone.
- **A claim comment on an issue without the label** is a run between its two writes while it is younger than 10
  minutes (`PENDING`), and left over after (the label was taken off by hand, or a claim or release stopped half-way):
  the next claim deletes it. **Two runs at once** each write their comment and read again; the older comment wins,
  and the other run takes its comment back and gets 3 before it touches the label. If the label cannot be put on,
  the comment is taken back. (A label write that errors but was applied, such as a timeout, still takes the
  comment back: the label is then left with no comment, a person's to every check, until `release` without `--run`.)
- **A label put on by hand over a left-over claim comment** (a release stopped between its two writes, then a person
  labels it) is a person's: when the timeline's last `labeled` event for `status:in-progress` is more than 10 minutes
  after the oldest claim comment, another run's claim is refused as a person's and `stale` leaves it. (A run stalled
  more than 10 minutes between its comment and its label reads the same way to other runs; its own claim and
  `release --run` still work.)
- **release** takes the label off, then the comments, so a claim that reads in between sees only a comment with no
  label. With `--run`, only that run's claim: another run's is left (exit 3), and so is a label with no claim comment
  (whose it is cannot be told). Without `--run` it takes off whatever is there. Nothing to take off is no error.
- **stale** releases each claim whose comment is older than `--hours` and whose issue no open pull request mentions
  (GitHub's cross-reference events). A `status:in-progress` with no claim comment was put on by a person and stays.
  It releases with the run and the comment it judged: a claim made since (the old run released, a run claimed
  again) is left and counted as "changed since the read".

Each of them reads before it writes, so a run stopped half-way is finished by the next.

Tests (no network, no host changes):

```
python3 -I -B fork-kit/labels/tests/labels.test.py
python3 -I -B fork-kit/labels/tests/status.test.py
```
