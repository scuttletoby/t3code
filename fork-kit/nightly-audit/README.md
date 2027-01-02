# nightly-audit: once a night per project, full suites and review lenses over what merged, findings turned into work

The night half of a fast lane. During the day changes merge on green checks alone (the fast lane marks such merges
`review:deferred-nightly`); at night this tool reviews and tests everything that merged, and turns what it finds into
work. One host runs it for several projects; each project's facts live in that project's own repository.

## What one night does

Per project, once a night, inside the project's window (UTC, from its config):

1. **Target**: the head of the project's branch at the start of the night. Everything below is about that one commit.
2. **Full suites**: the project's suite workflows on the target, only when the target is not the last passed commit.
   A run that already tests the target (the project's own scheduled nightly, a push run) is used instead of a new
   one. A stopped (cancelled) run is started again, up to `maxAttempts`; it never counts as a pass. A suite without
   `{sha}` in its inputs tests the branch head its run gets, which may be newer than the target: that head is the
   one that passed, or the one the red brief names, and the log says when it differs from the target. To test the
   target exactly, give the workflow a commit input it checks out and set it to `{sha}`. A red suite queues one fix
   writer (`na-red-<project>-<sha12>` of the commit it tested); when the suite's own alert opened an issue
   (`alertIssue`), the writer fixes through that issue.
3. **Review lenses**: over every first-parent commit after the project's `auditFrom` that no night has covered (see
   [Markers and state](#markers-and-state)), one unit per merged pull request (`(#N)` or `Merge pull request #N`).
   Units whose files are all in `ignorePaths` are skipped. One lens group per unit while that stays within
   `maxGroups` (default 10). Past that, the units of one area (`areas`, else the folder
   most of its files are in, `areaDepth` levels deep, default 1) and one weight are packed in merge order up to
   `groupLines` changed lines (default 1500, what one review pass reads; a bigger PR is a group alone). Areas never
   mix, and critical and normal changes are never in one group. `maxGroups` is the night's cost limit: the groups
   past it (the newest) are deferred to the next night, listed on the report issue.
   - every group: one lens (Opus 5.5 high by default) (`na-<project>-<yyyymmdd>-<group>-a`);
   - a critical group (a path in `criticalPaths`, or one the merge gate's own review rules weigh critical, read from
     `criticalFrom`): a second, independent lens (`...-b`) on the slot filler's `secondSeatJobKind`
     (default `audit-second`). The host setup below gives examples with and without Claude.

   A merged PR that CI's [root-cause](../../fork-ci/actions/root-cause/README.md) check annotated as a bug fix adds
   those notes and the root-cause questions to its group's brief, and a `cause:` line to the report
   ([review skill](../review/SKILL.md#root-cause)); they are read once, when the group is queued.

   Lenses are queued through the [slot filler](../slot-filler/README.md) (`slot-filler --json add`, idempotent by id)
   and report as one comment each on the night's report issue (label `nightly-audit`). A report counts only from
   the lenses' login (`reportAuthors`, else the login this machine's `gh` runs as) and with a header naming its own
   seat (`lens: nightly-a|b`) and the night's target (`read at:`): the item ids can be read off the issue, and a
   report's findings become a writer's brief. At dispatch the filler supplies the selected model ID for the
   `reviewer:` header. The issue shows the launch models for reported seats and lists unread item IDs until their
   reports arrive, even after the window closes. For a retried seat only the first report naming the replacement's
   model counts. A late report from its failed predecessor cannot give out work.

   Text others wrote (titles, paths, findings, errors) stands in every brief as a code span, so the slot filler's
   brief rules read it as data. A finding may name a file only this machine has: the item is then queued for the
   machines that take its brief, and the log names the others (`slot-filler add --allow-brief-refusal`; an older slot
   filler without that option refuses the item as before). An item the slot filler still refuses stops nothing else:
   its group is shown on the report issue as not reviewed, each tick writes its brief anew and tries again (and the
   run ends as failed), and when the window is over the night ends without it. `lastAudited` then stays and the next
   night reviews the group.

4. **Findings become work**. A blocker gets a fix writer as soon as its report is read, even while the other
   reviewer is still working. The remaining findings wait for the group. A later brief names the earlier job so
   the writer can check whether a differently worded finding describes the same problem.
   - new blockers or majors: one fix writer for the group (`na-<project>-<night>-<group>-fix`, the group's new minors
     with them), through the slot filler at `writer.fixPriority` (default 8: before other queued work); it lands
     through the fast lane like any change. A finding two reports name (whitespace and case aside) is one finding;
   - a `decision:` line: one issue labelled `status:needs-owner-decision` (the only thing that reaches the owner);
   - minors of otherwise clean groups: one writer for all of them at the end of the night (`writer.priority`).

   **Additional reports** on seats without a retry are read each tick. A second report of an item (a stand-in ran
   first, a late reviewer) or an edited one still counts after its group or night ends. Its findings not
   given to work yet become one more job (`...-fix-2`, `-3`; its brief names the earlier jobs); minors alone after
   the night ended get a writer of their own at `writer.priority`. Ended nights are watched with one call per tick
   (the repository's issue comments by update time, since the last tick); a late read is noted on the night's issue
   and reopens it when it makes work. A comment of the lenses' login that names an item but cannot be read is shown
   on the issue once per version, never skipped silently. The night reads its issue before it can finish, so it never
   closes over a posted report.

   Writers fix small leftovers in their PR. Only owner decisions, real risks, large or blocked work may
   get separate issues. For everything else each writer posts one comment starting with `<!-- nightly-audit-leftovers -->`
   on the report. The locked audit collects these into one `Nightly audit <night>: leftovers` issue, only when
   needed. Each source link identifies one entry, so edits update it even after the night ends. Closing reports
   leaves leftovers open. A manually closed leftovers issue still receives updates and stays closed.

5. **End of the night** (suites done and every lens reported, also after the window): the markers move, the report
   issue gets a summary, and a clean night closes its issue and the earlier open ones.

## Markers and state

`<stateDir>/<project>/state.json` (default `~/.local/state/nightly-audit/`), written whole and atomically after every
step:

- `lastAudited`: every merge up to here was reviewed (all lens reports in). Moves at the end of a night only, and
  not when the night deferred units or an item was refused (the ledger of reported units carries on until one does not).
- `coveredFrom` (beside the markers): where that reviewed stretch starts; every merge after it up to `lastAudited` was
  reviewed. A night reviews whatever part of `auditFrom..head` lies outside `coveredFrom..lastAudited`, so a gap (an
  `auditFrom` set earlier, or state from before `coveredFrom` existed) is reviewed once and then recorded. Commits come
  from a local blob-less clone, so working out the window costs no GitHub API calls; `maxGroups` caps the lenses.
- `lastPassed`: the full suites passed on this commit. Moves only on a pass of every suite on the same commit.
- `lastDeployed`: the head of the newest successful run of the project's `deployed.workflow`.

Finished nights are kept in `nights/<night>.json`, briefs in `briefs/`, one line per step in `nightly-audit.log`.

## The state question

- **Runs again** (every 10 minutes): each step is written down before and after its side effect. Queued items are
  idempotent by id, the report issue and decision issues are found again by a hidden token, a dispatched run is found
  again by its time when its id was lost. Nothing is queued, filed or dispatched twice.
- **Stops half-way**: the markers move only at the end of a night, so a stopped run, a red or cancelled suite or a
  missing report never advances them. The next step goes on from the saved state.
- **Late and edited reports**: each read report is recorded by URL and version (`read`, `all`, `given`, `jobs` in its
  group), so a run again makes nothing twice and a stop between reading and queueing queues the same job id next
  time. The watch of ended nights starts at the first run of this code (`commentsSince` in `state.json`): reports
  posted before it are not read again, so one handled by hand never gets a second job. A group recorded before this
  code counts its first report per seat as read and, when done, its findings as given.
- **A missed night**: the next night supersedes the open one (a comment on its issue) and covers what is left: units
  already reported are kept in a ledger and never reviewed twice, the markers still point where they were. Lenses it
  already queued still run: the next night keeps those groups with their item ids (the slot filler's daytime gate
  lets an item the open night keeps start) and reads their reports on the old issue. A group superseded a second time
  is queued afresh; the slot filler moves the old night's unstarted lens aside once a later night covers its changes.
- **History rewritten** (a fork that follows its upstream by a rebase): the marker is no longer on the branch. The
  night reviews from where the old and the new history part, and skips each commit whose `git patch-id --stable`
  matches a commit of the old `coveredFrom..lastAudited` (the cache keeps that history under `refs/audited/last`). A
  commit whose patch changed in the rebase is reviewed again. With the old commits gone from the cache it is a full
  baseline as below.
- **Old or empty state**: no state, no last audited commit, or a state file that cannot be read (set aside as
  `state.json.unreadable-<time>`): a full baseline over every commit after `auditFrom`, never less review. With no `auditFrom` there, the night stops with an error instead
  of guessing a time window. State without `coveredFrom` (from older versions) counts as covered from its marker on.
  When `auditFrom` is earlier, the next night also reviews that gap, minus the units the archived nights reported.
- **Another run at the same time**: a lock; the second exits 0 at once.
- Outside a window it reads a project's config at most every 6 hours, so it costs no API calls between nights.

## Project config: `.github/nightly-audit.json` in the project

Read at the target commit; no file means the project is off. See [project.example.json](project.example.json).

| Key                                                | Meaning                                                                                                    |
| -------------------------------------------------- | ---------------------------------------------------------------------------------------------------------- |
| `version`                                          | `1`                                                                                                        |
| `window`                                           | `{"start": "HH:MM" UTC, "hours": 4}`: when a night starts; it finishes whenever its work is done           |
| `suites`                                           | `[{"workflow": "file.yml", "inputs": {...}}]`: dispatched on the branch; `{sha}` in an input is the target |
| `suites[].alertIssue`                              | the exact title of the issue the suite's own workflow opens on a red run (by GitHub Actions)               |
| `deployed`                                         | `{"workflow": "deploy.yml"}` (optional): its newest successful run is `lastDeployed`                       |
| `criticalFrom`                                     | the merge gate's config (`review.rules`), so the night uses the gate's own critical paths                  |
| `criticalPaths`, `ignorePaths`                     | globs in the gate's dialect (`**` whole segments, `*` within one)                                          |
| `areas`, `areaDepth`                               | `{"name": [globs]}`, else folders this deep: how lens groups fold past `maxGroups` units                   |
| `lensPrompt`                                       | a path in the project the lenses also apply                                                                |
| `labels`                                           | the project's required labels on report, decision and leftovers issues                                     |
| `lens`, `writer`                                   | `{"priority": n}`; writer also `capacityMb` and `fixPriority` (blocker/major fixes, default 8)             |
| `auditFrom`                                        | a full commit SHA: every change after it is audited; set it earlier to have a night review older merges    |
| `upstream`, `upstreamBranch`                       | the `owner/name` a fork follows (branch `main`): commits reachable from it are upstream's, never audited   |
| `maxGroups`, `groupLines`, `maxAttempts`, `branch` | see above                                                                                                  |

## Host config: `~/.config/nightly-audit/config.json`

See [nightly-audit.example.json](nightly-audit.example.json). `projects[]`: `name`, `repo`, optional `checkout` (a
path the briefs name), `item` (fields added to every queued item, such as the slot filler's `repo` or
`parentThreadId`), `writerItem` (overrides `item` field by field for writers only), `config` (another path of the
project config). Put `"writerItem": {"machines": ["build"]}` beside `item` and omit `item.machines` to let any
eligible machine review while only `build` writes. `slotFiller`: the filler command (argv, without
`add`). `reportAuthors` (optional): the GitHub logins trusted to post lens reports and
writer leftovers. Defaults to the login `gh api user` names (an App's `name[bot]`).

### Choosing reviewers and fix writers

Set `firstSeatJobKind`, `secondSeatJobKind` and `writerJobKind` on a host `projects[]` entry or in the project's
`.github/nightly-audit.json`. The host wins per key. A tier supplies the model, provider, account and effort.
Other `item` and `writerItem` fields such as machines and priority still apply. The writer setting covers findings,
minors and failed suites. Without overrides, the first reviewer and writers use Opus 5.5 high.

**Example without Claude.** Update the slot filler and its matching `common/` first, then reinstall nightly-audit
as below. Configure signed-in Codex and Antigravity instances in the filler's
[`machines.*.providers`](../slot-filler/README.md) with usage readings. Merge these keys into its `modelTiers`:

```json
{
  "audit-astra": [{ "provider": "codex", "model": "gpt-6.3-astra", "effort": "high" }],
  "audit-neon": [
    { "provider": "antigravity", "model": "gemini-4-neon", "effort": "high" },
    { "provider": "codex", "model": "gpt-6.3-astra", "effort": "high" }
  ]
}
```

Add the three job kinds beside `name` and `repo` in the nightly-audit host project:

```json
{
  "name": "app",
  "repo": "example/app",
  "firstSeatJobKind": "audit-astra",
  "secondSeatJobKind": "audit-neon",
  "writerJobKind": "audit-astra"
}
```

The audit checks the configured kinds before starting the night. An unknown kind stops that project before any
work or marker change. The night saves the kind names and critical groups' family choices. Changing or removing
the settings applies to the next night. Already queued items keep their original requests, including any Claude
items from an older night. Keep the referenced filler tiers available while those items finish.

For critical groups the filler prefers a different family for the second seat. In this example, if Neon is full
or fails with its account out of usage, a fresh Astra reviewer gets the original independent brief and item ID.
The issue says when both reviewers used one family. Set `requiresDifferentFamily` on the second tier to require
a different family. When all allowed accounts are full the item waits, even if a Claude fallback is available
for untiered lenses.

**Original setup.** With no job kinds specified, define `audit-second` in `modelTiers` (Neon high first, then Opus high; not
`requiresDifferentFamily`, which would make the second reviewer wait for Neon):

```json
"audit-second": {"soleReviewer": false, "requiresDifferentFamily": false, "models": [
  {"provider": "antigravity", "model": "gemini-4-neon", "effort": "high", "family": "google", "soleReviewer": false},
  {"provider": "claude", "model": "claude-opus-5-5", "effort": "high", "family": "claude", "soleReviewer": false}]}
```

## Install and use

```sh
fork-kit/nightly-audit/bin/nightly-audit-user-install [--config FILE]   # systemd user timer, every 10 minutes
nightly-audit plan [--project NAME] [--now 2026-12-19T01:05:00Z]        # what a run would do now; changes nothing
nightly-audit status                                                    # markers and the open night per project
```

`status` reads no GitHub and changes nothing; the installer checks the settings with it (a `plan` costs hundreds of
calls of the shared rate limit, #2724). Only the first install starts the timer: an update leaves it on or off as it
was, and keeps the PATH its service has (`--uninstall` first to take a new one). The timer runs a copy: list the kit in
[fork-align's `userKits`](../gardener/README.md#fork-align-every-repository-and-machine-on-the-latest-release) so it
follows each release, or run the installer again from an up-to-date checkout. List `slot-filler` too: fork-align
installs it first, and a new nightly-audit waits until the slot filler is on the same release
([user-kit.json](user-kit.json)). The gardener's install-drift check
reports a copy that is not main's (its `userCopies` option).

Tests: `python3 -I -B fork-kit/nightly-audit/tests/audit.test.py`.
