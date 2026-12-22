# Adopting the review kit

How a project that uses the fork's merge gate (`fork-ci/actions/pr-queue`) adopts the review skill. The gate's own
guide is its README, sections [Review rules](../../fork-ci/actions/pr-queue/README.md#review-rules) and
[Lens comments](../../fork-ci/actions/pr-queue/README.md#lens-comments); this page is the order of steps and what the
kit adds.

## 1. The review block

Add a `review` block to the queue config (`.github/pr-queue.json` by default), in `"mode": "shadow"` first: the gate
then only reports what it would ask for. Start from the gate's
[review.recommended.json](../../fork-ci/actions/pr-queue/review.recommended.json):

- `rules`: the project's paths, heaviest first; the first rule that matches a path takes it, unless a rule further down that the rule
  names in `except_rules` matches it too (a critical folder's tests and docs left to the light tests-and-docs rule). A rule's `weight` is
  the tier of its paths (`critical`, `normal` or `light`; SKILL.md, "Tier"). Critical paths (stored data,
  migrations, deploy, security, the merge path itself) name **two** lenses; the last rule is the catch-all `**`,
  normal, one lens. A project with its own tier names (a tier per module or plugin) writes one rule per module
  path with the weight its tier maps to; the tier list itself stays in the project's own files.
- `lenses`: each lens's name and its prompt file.
- `min_lenses`: at least 2 for critical, 1 for normal, 0 for light.
- `rounds`: the gate's own cap. Keep `max` at or above the kit's `lens_rounds` (the plan warns otherwise).
- `findings: true`: the gate holds a head while a lens's newest read has an open blocker or major.
- `state_line: true`: the gate parses it but does not enforce it yet; the kit's `check` does, with the gate's own
  rule for what counts as a `state:` line (`review_judge.has_state_line`).
- `pin_only` (optional): `{"lenses": [...]}`, the lenses of a pull request that only moves the fork CI pin (every
  changed line a pin swap; the gate README, "Review rules"). Left out, a pin bump is critical like any workflow
  change. When the project's own tests make its pin pull request also move its links to this kit (lens prompts at
  `blob/ci/vN/...`, its review skill, a comment naming the tag), list those files as globs in `"links": [...]`: a
  line there may only move the pin's tag and sha, and the pin must move in the same change. Writing it is the project's
  decision to review pin bumps with fewer lenses than critical. A rule of the project's own for a workflow (a deploy
  rule) keeps its lenses in a pin-only change, unless `"replaces": [...]` names it: list there a rule over all of
  `.github/**`, which every pin bump touches. The gate checks where each pin line sits, that it names the fork CI
  repository the base names and that the tag goes up; it cannot check the
  release itself, so the `pin_only` lens's prompt must ask it to confirm that the new sha is the commit the new
  `ci/vN` tag names in that repository (on `ci-release`, not an untagged commit or one of a fork), that the move is
  an upgrade, and that the pin file's new blob ids are the release's files (fork-kit's `project pin` checks these
  when it opens the pull request).

Also set the queue config's `lens_format_doc` (a text the gate only quotes in its comments) to where agents read
the format: the kit's [COMMENTS.md](COMMENTS.md) at the fork tag the project pins, or the project's adapter skill
if it links there.

Check it: `python3 -I fork-kit/review/lib/review_kit.py plan --root . [--settings <file>] --changes <file>` with a
`git diff --name-status -z -M` output, or `--base origin/main` on a branch. A config the gate refuses gives a plain
message and exit 2. Run the kit from a fork checkout at the release the project's gate pins (README.md, "Which fork
version").

## 2. Lens prompt files

One file per lens named in the block (`.github/lenses/<lens>.md`). Each one says:

- what this lens looks for (SKILL.md, "Lenses"), and for a data or state lens: attacks with failing tests;
- the state question word for word (the kit settings' `state_question`), answered on a `state:` line;
- the comment format of [COMMENTS.md](COMMENTS.md): the header line first, `covered:`, `checks:`, `state:`,
  `blocker:`, `major:`, `minor:`; a round-2 read adds `r2` to the name and writes a recap as `round 1, fixed: ...`;
- to check the comment with `review_kit.py check [--settings <file>] --head <sha>` before posting, and never to
  edit a posted comment.

Keep the project's own hints (its domain's typical bugs and attacks) in these files, not in the kit.

## 3. The gate

The gate job, its pin and the order to change them (a gate release first, then the pin, then the config) are in the
gate's README, section "Use it". Run it in shadow for a while: read the gate's summary row on real pull requests and
compare it with what the plan says.

## 4. Kit settings

Optional: `.github/review-kit.json`. No file means the defaults. Every key is optional except `version`:

| Key                 | Default                                                                                                                                                                     |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `version`           | `1` (a newer version is refused with a plain message: update the kit)                                                                                                       |
| `queue_config`      | `.github/pr-queue.json`                                                                                                                                                     |
| `runner`            | `{"model": "claude-opus-5-5", "effort": "high"}`: every lens `weight_runners` does not set (hand-started lenses only; `lens_start` uses T3's `runner`)                      |
| `weight_runners`    | `{"critical": {"model": "claude-opus-5-5", "effort": "high"}}`: a runner or non-empty ordered list of runners per weight (`critical`, `normal`, `light`; merges per weight) |
| `lens_runners`      | `{}`: `{"<lens>": <runner>}` for a lens that needs another runner (wins over both without advancing an ordered tier list)                                                   |
| `audit_runner`      | `{"model": "claude-fable-5-2", "effort": "high"}`: the one audit of a pull request still stuck                                                                              |
| `forbidden_efforts` | `["low", "max"]`: a runner with one of these is refused                                                                                                                     |
| `lens_rounds`       | `2`: lens rounds before the orchestrator checks fix diffs itself and stuck means an audit                                                                                   |
| `minors`            | `same-round` (fixed in the PR or dropped; see `MINORS` in lib/review_kit.py) or `issue`                                                                                     |
| `state_question`    | _What happens when this runs again, stops half-way, or meets existing, old or empty state?_                                                                                 |

[review-kit.example.json](review-kit.example.json) shows one. Each runner object requires `"model"` and `"effort"`
(trimmed non-empty strings; `"effort"` must not be in `forbidden_efforts`), and accepts optional `"driver"` (a provider
driver id such as `"claudeAgent"` or `"antigravity"`), `"effort_option"` (reasoning option id such as
`"thought_level"`, default `"effort"`), and `"fallback"` (one fallback runner object used when the primary is out of
usage or its login/provider is unavailable; checked against `forbidden_efforts`, must differ from the primary, and
cannot itself nest another `"fallback"`). When `weight_runners.<weight>` is an ordered list `[runner0, runner1, ...]`,
lenses of that tier are assigned in rule order (`index % len(list)` across the full required lens list before skipping
already-read lenses, so a partial re-run never shifts a lens's slot); a lens in `lens_runners` takes its own runner
without advancing the tier slot. An empty file, an unknown key, an empty runner list or a wrong value is refused with a
plain message naming every problem, so a typo never turns into a silent default. Old kit copies from before ordered
lists or `driver`/`effort_option`/`fallback` refuse configs that use them with exit 2 (fail closed): update the pinned
kit before adding those fields to `.github/review-kit.json`. A project that keeps the file under another name gives it
with `--settings <file>` to every `plan` and `check`; without it, a plan that finds no queue config names any
`.github/*review-kit*.json` it sees as the likely missing `--settings`.

**This file or T3's review rules setting:** T3 has a per-machine setting for the same runners (`server.reviewRules`
and `projectOverride.reviewRules`, docs/fork/settings/). While it is on, T3's `lens_start` tool reads it, and each
decides what it starts: T3's setting the runner of every lens `lens_start` starts on that machine (with this file's
per-lens and per-weight runners, below; at once, or with `afterCi` once the head's CI passes; it starts lenses only for a `review` block in `enforce` mode, and refuses
otherwise), this file every lens an agent starts by hand from the skill and what `plan` prints. When `.github/review-kit.json`
is present on the pull request's base branch, `lens_start` also reads it (with the same schema and shared vectors in
[review-kit.vectors.json](review-kit.vectors.json), refusing malformed files) so project-configured runner lists,
`effort_option` and `fallback` apply automatically: on `usage_pacing_hold` (out of usage) or `provider_unavailable`
(signed out or broken login), `lens_start` immediately starts the lens on its `fallback` runner under the same request
id (never waiting and never duplicating comments, with a note naming the fallback). When the fallback is refused too,
the lens is refused, not waiting: nothing wakes it when either provider comes back, so start it again.

What `lens_start` takes from the file, per lens, first match wins: the file's `lens_runners` entry, T3's own
`lensRunners` entry (the approach lens: T3's `approach` entry; the second reviewer: T3's `secondReviewers`), an
explicit `weight_runners.<weight>` in the file (a list's slot advances only over lenses that reach this step), else
T3's weight runner or `runner`. The file's top-level `runner` and the default critical runner are never used by
`lens_start`: they are the defaults for lenses started by hand, and T3's `runner` is that default on the machine, so a
kit written for hand-started lenses (such as an old `runner` at `medium`) cannot lower T3's runner. A runner the file writes
for a lens or weight below the effort T3 would give that lens is used, and `lens_start` says so in a note. Because T3's
entries come first there, `plan` and `lens_start` can name different runners for one lens, and the shared assignment
vectors pin only the file's own half. `lens_start` reads only `.github/review-kit.json`: a file kept under another
name (`--settings`) never reaches it. Keep the two aligned; the gate does not read either, so a difference changes
cost and recall, never what passes.

## 5. Enforce

When the shadow rows match what the lenses did, set `"mode": "enforce"`. The gate refuses an enforce block whose
rule order would let a lighter rule take a heavier rule's paths.

## What stays in the project

| Project fact                                                     | Where                                                          |
| ---------------------------------------------------------------- | -------------------------------------------------------------- |
| which paths are critical, normal or light; the lenses each needs | the `review` block of the queue config (read by the gate)      |
| its lens prompts, with its domain's typical bugs and attacks     | the lens prompt files the block names                          |
| who runs each lens, rounds, minors, the state question           | `.github/review-kit.json`                                      |
| the override prefix, ready and push commands, lens authors       | the queue config (`override`, `ready_command`, `push_command`) |
| outside reviewers, labels for a filed issue, its own checks      | the project's adapter skill or docs                            |

The general rules (tiers by path, the state question and the failure table, one or two independent lenses, twin lens
names, rounds and the nit-only quick check, minors, attacks with tests, the comment format) are the kit's, so a
project does not keep its own copy.

## The adapter skill

A project's own review skill is a thin adapter. It links the kit's [SKILL.md](SKILL.md) and
[COMMENTS.md](COMMENTS.md) at the fork's `ci/vN` tag the project's gate pins (README.md, "Which fork version"), and
moves that link when the pin moves. It never copies the kit's rules, and it never changes one: a rule that should
differ is changed in the kit. It adds only project facts:

- its tier names and examples, and how they map onto critical, normal and light;
- its commands: build and test, posting a comment, a check of a posted comment (ready and push are the queue
  config's, above);
- its domain lenses: the lens prompt files that hold their attack lists, and their test harnesses and end-to-end
  scenarios;
- its labels (risk labels for filed issues), its outside reviewers, and any effort raised for critical code.
