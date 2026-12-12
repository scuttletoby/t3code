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

`review_kit.py merge [--settings FILE] --repo OWNER/NAME --pr N [--head SHA] [--dry-run]` merges one pull request only
when the head gate would pass its head now ([lib/review_merge.py](lib/review_merge.py), issue
[#1287](https://github.com/scuttletoby/t3code/issues/1287)). Whoever merges (the merge conveyor, a person, an agent)
runs it in place of `gh pr merge`. A project whose gate check is not required by its ruleset has nothing else that holds
an unreviewed head at merge time, so its `ready_command` is this command and arms no auto-merge. In this fork that is:

```sh
python3 -I fork-kit/review/lib/review_kit.py merge --settings .github/fork-review-kit.json --repo scuttletoby/t3code --pr N
```

Without `--settings` the kit's default file `.github/review-kit.json` is read, which this fork does not have: the
pull request is held and the held line names the file to pass.

- The base tip is the trust root, not the checkout that runs it. The kit settings (`FILE`, else the default), the queue
  config they name and the review rules are all read at the base tip. Its own code and the gate code it imports
  (`CODE_DIRS`: `fork-kit/review/lib`, `fork-ci/actions/head-check`, `fork-ci/actions/pr-queue`) must equal the base
  tip's files, or the pull request is held. Run it from an up-to-date checkout of the base branch, never from a pull
  request's worktree.
- It judges with the gate's own code: `head_check.decide` in bare mode on the base tip and the head, fetched by sha.
  In `enforce` the path rules name the lenses of the head's weight, and every one must have read this head (or an
  override must vouch for it). A critical change with one of its two lenses, or with one lens read twice (two
  reviewers of merge-path are one lens, `review_judge.unread_lenses`), is held.
- An override vouches for a read. It clears a finding or passes the round cap only when its author is in the review
  block's `override_authors`, and then it clears every lens report older than it, blockers too, in any round. The fork
  lists no one until agents post under their own GitHub App identity (issue #916): until then an orchestrator's vouch
  would read as the owner's decision.
- The change that first lists a login in `override_authors` must also make the gate ignore that login's override
  comments posted before the listing (comment time older than the base commit that adds the login). Agents have posted
  overrides as the owner's login; once it is listed, every one of them on an open pull request would at once clear
  older reports and pass the round cap. The gate reads no listing time today, so that change adds the input and a
  shared `review.vectors.json` case: an override older than the listing of its author does not count.
- Fail closed: it merges only after a pass. It holds (exit 1, and says why) when:
  - a required lens has not read the head, or a finding or round is open;
  - the config at the base tip is missing, has no `review` block or is refused;
  - the running code is not the base tip's;
  - the base config requires `fork-ci-result` and no green run of it on the head had every tooling test. A pull request's
    own run may test only the tooling its change reaches, and is green all the same. The check's `tooling tests` notice
    says `all` only when the run tested the head with every tooling test; nothing else merges. A green check without the
    notice is held too. The held line has the command that starts a full run. A newer red run holds, whatever an older
    one said. So does a newer run that is still going, but only once its `fork-ci-result` exists, at the end of the run:
    until then an older full green run counts;
  - GitHub or git cannot be read (every gh call times out after 120 s);
  - the pull request is a draft, closed, into another branch, or at another head than `--head`;
  - the head or the base tip moved between the judgement and the merge call (both are read again right before it);
  - anything fails.
- A hold turns GitHub's auto-merge off (`gh pr merge N --disable-auto`) when it is on, or when GitHub does not say
  whether it is. The held line says so, or says that turning it off failed.
- The merge is `gh pr merge N --<merge_method> --match-head-commit <judged head>`: a push after the judgement is
  refused by GitHub. It is no auto-merge, so GitHub's required checks must already pass, or the merge is refused and
  the pull request is held. When the merge call fails or times out, the pull request is read again: one GitHub merged
  at the judged head is reported `merged`, exit 0. A run again on a merged pull request says `merged` too (held when
  `--head` names another head). Every run judges from scratch and keeps no verdict.
- Git objects stay between runs in one cache per repository, `$XDG_CACHE_HOME/fork-review-merge/OWNER--NAME.git`
  (`~/.cache` without the variable), so a run fetches only what is new. Runs at the same time may share it. When it
  cannot be used, the run says why in one line and fetches into a new repository. Deleting the folder is safe while no
  run is going. It belongs to the user who merges: git does not hash the stored objects again, so never put it where a
  pull request's job can write.
- `--dry-run` judges the review and says `would merge`, exit 0, and merges nothing. It reads no CI result: a merge queue
  asks it before it starts the full run. Exit 2 is a bad call.

It does not replace the required check: a `gh pr merge` that skips it is not stopped. That wall is the gate App's check
required by the ruleset ([gate trust](../../docs/fork/gate-trust.md), the owner's steps).
