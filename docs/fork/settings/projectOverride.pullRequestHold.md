# `projectOverride.pullRequestHold`

Default: not set, which leaves the machine as upstream's. Decided in [#3058](https://github.com/scuttletoby/t3code/issues/3058).

A project's pull request hold check and skip labels: while an open pull request carries one of the
project's skip labels (matched case-insensitively; the default `do-not-touch` skip label of
`/api/fork/pr-steps` is always included) and its only failed check is `check` (cancelled checks do
not count as failures here), neither the supervisor (`target_failed`) nor a pull request watch's
failed-check wake fires. Any other failed check beside it is reported as today, removing the label
restores the normal rule at the next look (also when `check` is still red), and unreadable labels
fall back to the normal rule (report). `/api/fork/pr-steps` also includes these skip labels for the
project's repository. Set it in the settings file:

```json
"projectSettingsOverrides": {
  "<project id>": {
    "pullRequestHold": { "check": "hold-check-name", "labels": ["hold-label"] }
  }
}
```

- `check`: exact name of the project's hold check (non-blank, 1 to 200 characters, no line breaks).
- `labels` (optional): additional skip label names (up to 20, each non-blank, 1 to 50 characters,
  no line breaks), combined with `do-not-touch`.
- **Not set:** behaves as today.
- **Unreadable value** (hand-edited): reads as off (every failure is reported as today) and is kept
  as written until saved anew. A project save that leaves this key out keeps it; `null` clears it.
