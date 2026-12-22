Lens post format (the merge gate counts a lens report only in this shape; fork-kit/review/COMMENTS.md has the rules
and checked examples):

```
lens: <name> · reviewer: <who> · read at: <the full 40-character head sha>
covered: <what the lens read>
checks: <what it ran or tried>
state: <the answer to the state question>
blocker: none
major: none
minor: <a small thing>; <another>
```

- The header is the first line of the comment, nothing before it. `<name>` is the lens name you were given; `read at`
  takes the full 40-character sha of the head you read (a short sha reads nothing).
- `blocker:` and `major:` lines are both required, each `none` or the finding. `minor:` never blocks.
- On a bug fix (the packet or brief has a Root cause section) add a `cause:` line after `state:` with its answers.
- A re-read after a fix adds a round marker to the name: `lens: <name> r2`. A recap of an earlier round reads
  `round 1, fixed: <what>`, never `Major 1: fixed` (that reads as an open major).
- One lens per comment, posted as a NEW comment and never edited after posting (an edited or hidden comment reads
  nothing). Check it first: `python3 -I fork-kit/review/lib/review_kit.py check [--settings <the
  project's kit settings>] --head <sha> comment.md`.
