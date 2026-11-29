# labels: one general label set, project labels on top

Every repository that adopts the fork kit gets the same small **general** set of issue labels (kind, size, priority,
status and the merge conveyor's two), written once in [general.json](general.json). A project adds its own labels and
says which groups an issue must have in the `labels` section of its `.t3code/issues.json`, the file the
[owner-questions](../../fork-ci/actions/owner-questions/README.md) action already reads. Like the review kit it installs
nothing: run it from a checkout of the fork.

| Command   | What                                                                                                           |
| --------- | -------------------------------------------------------------------------------------------------------------- |
| `sync`    | creates the missing labels and fixes colour, description and the name's case; never deletes; lists the rest    |
| `relabel` | applies a reviewed list of label changes (and retitles) to open issues, checking each result against the rules |
| `check`   | prints the config's labels and groups (no GitHub access)                                                       |

`sync` and `relabel` are dry runs unless `--apply`. Both read the repository in one bulk read (all pages) and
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
| (none)   | `fork:merge-ready`, `fork:merge-blocked` (pull requests, the merge conveyor)                         |              |

Tools check some of these by name, so the names stay: `status:needs-owner-decision` is the owner-question rule's
default label, `fork:merge-*` the conveyor's. "Ready" is no label: an open issue with no `status:*` label.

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

Tests (no network, no host changes):

```
python3 -I -B fork-kit/labels/tests/labels.test.py
```
