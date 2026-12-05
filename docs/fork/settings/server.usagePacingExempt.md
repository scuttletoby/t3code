# `server.usagePacingExempt`

Default: `{"lenses":false,"issueLabels":[]}`, which leaves the machine as upstream's. Decided in [#1638](https://github.com/scuttletoby/t3code/issues/1638).

Starts the [usage pacing gate](server.usagePacingGate.md) lets through while their account is ahead of
its even pace, when it would otherwise hold them or lower their effort. Only explicit signals count,
set by the server code that starts the task, never read from a brief:

- `lenses: true`: a lens reviewer `lens_start` starts for a pull request whose head it has just
  confirmed open (also the start after `afterCi`).
- `issueLabels: ["speed-first"]`: a task the [slot filler](../../../fork-kit/slot-filler/README.md)
  starts for a queue item whose `issue` (else `pr`) carries one of these labels (any case). The labels
  are read from GitHub in the parent's project repository (`gh api repos/<repo>/issues/<n>`), kept
  5 minutes, a failed read 1 minute. A label that cannot be read, an unknown number or a project that
  is not on GitHub is not exempt: the task is held as before.

An agent's own `delegate_task` call carries no such signal and is paced as before; so is a task sent
to or from a linked machine (that machine's gate decides it). An exempt start still runs on its
account and still takes its agent slot; its usage counts toward the pace of everything else. An
exemption never reaches into an account's reserve (`usagePacing` `reservePercent`) or a full window:
there the task is held as before. The reply says `exempt (why)`; with `"advise"` the note says what
`"enforce"` would exempt, and a start that is not exempt says why.

Nothing is stored: after a restart the label cache starts empty. A label removed while a task runs
leaves that task running; its next start is held once the cache reads the new list (within 5 minutes).

Set: **Settings → Fork**, section Plan usage pacing, under Advanced, "Exempt lens reviewers" and
"Exempt issue labels", or in `settings.json`:
`"usagePacingExempt": { "lenses": true, "issueLabels": ["speed-first"] }`.
