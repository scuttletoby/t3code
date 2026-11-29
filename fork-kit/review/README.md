# review: a general review skill for the fork's merge gate

A skill and its tools for reviewing pull requests in a project that uses the merge gate
([fork-ci/actions/pr-queue](../../fork-ci/actions/pr-queue/README.md)): lenses picked by the changed paths, the state
question every time, one or two independent lenses, at most two lens rounds, root-cause fixes, and attacks that leave
failing tests. Unlike the other kits it installs nothing on a host: an agent reads the skill and runs the tools from a
checkout of the fork.

| File                                               | What                                                                                         |
| -------------------------------------------------- | -------------------------------------------------------------------------------------------- |
| [SKILL.md](SKILL.md)                               | the review skill: tiers, state question, order, rounds, minors, lenses, runners, posting     |
| [REVIEW.md](REVIEW.md)                             | how a project adopts it: the review block, lens prompts, the gate, settings, adapter         |
| [COMMENTS.md](COMMENTS.md)                         | the lens comment format, with examples checked against the gate's own parser                 |
| [review-kit.example.json](review-kit.example.json) | the kit settings (`.github/review-kit.json` in the project; optional)                        |
| [lib/review_kit.py](lib/review_kit.py)             | `plan` (which lenses a change needs), `check` (how the gate reads a comment), `doc`, `merge` |
| [lens-packet](lens-packet)                         | one Markdown file a lens reads first: PR, issues, diff, context, lens prompt, its rounds     |
| [eval/](eval/README.md)                            | the model eval: which model and effort finds the confirmed bugs, from one config file        |

The kit holds no project facts: which paths are critical and which lenses they need are the project's `review` block
(read by the gate), and who runs a lens is the project's kit settings. The kit imports the gate's own parser
(`config.py`, `lens.py`, `review_judge.py`, `head_check.py`), so it cannot read a comment or a path differently from
the gate; it needs the fork's `fork-ci/` folder beside it.

## Which fork version

The kit imports the gate's code from the fork checkout it runs in, not from the release the project's gate pins. A
newer checkout can read comments, paths or the config differently from the pinned gate (a new rule, a new config
key). So run the kit from a checkout at the pinned release: `git -C <fork checkout> checkout <the project's ci/vN
tag>` (the gate's pin is in the project's workflow, gate README "Use it"), and move it when the pin moves.

Tests (no network, no host changes):

```
python3 -I -B fork-kit/review/tests/comments.test.py
python3 -I -B fork-kit/review/tests/plan.test.py
python3 -I -B fork-kit/review/tests/eval.test.py
python3 -I -B fork-kit/review/tests/packet.test.py
python3 -I -B fork-kit/review/tests/merge.test.py
```

## Merge

`review_kit.py merge --repo OWNER/NAME --pr N [--head SHA] [--dry-run]` merges one pull request only when the head
gate would pass its head now ([lib/review_merge.py](lib/review_merge.py), issue
[#1287](https://github.com/scuttletoby/t3code/issues/1287)). Whoever merges (the merge conveyor, a person, an agent)
runs it in place of `gh pr merge`. A project whose gate check is not required by its ruleset has nothing else that holds
an unreviewed head at merge time.

- It judges with the gate's own code: `head_check.decide` in bare mode on the base tip and the head, fetched by sha,
  with the queue config the kit settings name, read from the base tip. In `enforce` the path rules name the lenses of
  the head's weight, and every one must have read this head (or an override must vouch for it). A critical change with
  one of its two lenses, or a seam-list-only change with only the code lens, is held.
- Fail closed: it merges only after a pass. It holds (exit 1, and says why) when a required lens has not read the
  head, a finding or round is open, the config at the base tip is missing, has no `review` block or is refused,
  GitHub or git cannot be read, the pull request is a draft, closed, into another branch, or at another head than
  `--head`, or anything fails.
- The merge is `gh pr merge N --<merge_method> --match-head-commit <judged head>`: a push after the judgement is
  refused by GitHub. It is no auto-merge, so GitHub's required checks must already pass, or the merge is refused and
  the pull request is held. Run it again later: every run judges from scratch and keeps no state.
- `--dry-run` judges and says `would merge`, exit 0, and merges nothing. Exit 2 is a bad call.

It does not replace the required check: a `gh pr merge` that skips it is not stopped. That wall is the gate App's check
required by the ruleset ([gate trust](../../docs/fork/gate-trust.md), the owner's steps).
