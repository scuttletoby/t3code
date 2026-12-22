# `server.armedSweep`

Default: `{"mode":"off"}`, which leaves the machine as upstream's. Decided in [#880](https://github.com/scuttletoby/t3code/issues/880).

The armed pull request sweep: a red or conflicted pull request with auto-merge on wakes the thread
that owns it within 10 minutes, once per head, with nothing registered.

- Every `intervalSeconds` (default 300, at least 60) T3 makes one GitHub request (`gh api graphql`
  on the server, with its login): the open pull requests by that login (`author:@me`) of each
  repository it knows (each repository a thread links a pull request of; with `scope: "all"` also
  each project's own), one search per repository, and, by id, each one the last sweep followed.
  Never every open pull request, so a linked repository with thousands (an upstream one) costs no
  more. Another request only while a search has another page or more than 100 are followed, at
  most 4. A repository with more than 200 of ours, or whose search GitHub refuses, is read in part
  or left out alone (logged, and said in `wait_list`'s `armedSweep.error`); the rest are judged.
- It follows a pull request while auto-merge is on or it carries the merge conveyor's
  `fork:merge-blocked` label, and wakes for:
  - `blocked`: labelled `fork:merge-blocked` (the conveyor could not merge it), at once, with the
    conflict or failing checks it sees. One followed only for that label is forgotten without a
    word once the label is off and auto-merge was never on;
  - `conflict`: GitHub says it conflicts with its base (it gets no CI runs, so it never goes green);
  - `red`: every check ended and one failed, `rerunGraceMinutes` (default 12) after the last failure
    ended, so the fork-ci re-run ([fork-ci-rerun.md](../../../.github/fork-ci-rerun.md), every 10
    minutes) has had its one try ([#160](https://github.com/scuttletoby/t3code/issues/160)); a
    re-run starts the checks again, which is not red. Use 0 in a project without that re-run.
    When the pull request goes round in circles, its red wake says so and why: the same check red
    on 3 pushes in a row, or 3 pushes since its best head with no fewer failed checks (the loop
    detector of [#860](https://github.com/scuttletoby/t3code/issues/860); a green head starts the
    count again, and a re-run's result replaces its head's). The wake asks for the cause found by
    hand or a new approach, not another fix round like the last ones. A check in
    `aggregateChecks` (default `["fork-ci-result"]`, a job that needs every other job, so it fails
    with any of them) is left out of a head's failures while another check failed on it too, so
    3 red pushes that each fail a different job are not one failure; it counts when it is all that
    failed. `[]` counts every check;
  - `stalled`: not green (checks pending, or none) for `stallMinutes` (default 30) on one head; a
    re-run after a failure gets its own `stallMinutes`, counted from the sweep that first saw it
    running, so a flaky first run is never `stalled` while its one re-run runs;
  - `disarmed`: auto-merge off for 15 minutes (the merge queue turns it off for a moment itself);
  - `closed`: closed without merging. A merge is forgotten without a word.
- The owner is its writer, not the orchestrator above it: a delegated thread that links the pull
  request (`link_pull_request`) wins over its parent's link; otherwise the thread updated last that
  links it. An archived one hands over to its nearest live parent, and when every one is archived,
  the project's orchestrator ([`server.threadRoles`](server.threadRoles.md)) gets it. A
  `blocked` or `conflict` head has one answerer: a thread that links it, while one is live; else
  the slot filler's rebase writer, and nobody is woken while a slot filler steps that repository
  (the pr-steps route, [README](../README.md#pull-request-steps-route-apifork-pr-steps)). With `scope: "all"`, a pull request no
  thread links (armed by hand) goes to the orchestrator too
  ([#162](https://github.com/scuttletoby/t3code/issues/162)); with `linked` (default) it is left out.
- Delivery: one message per thread per sweep, all its pull requests in it, queued after the
  thread's current run and through the agent slot gate. Once per pull request, head and reason, and
  at most `maxWakesPerHead` (default 3) per head; a new head starts again (a pull request whose
  head is capped stays followed). No slot, a send error, or
  no thread to send to: asked again next sweep. A `closed` or `disarmed` pull request stays followed
  until that wake is sent (or the cap holds it), so it is never lost. A send the engine rejected is
  sent again with a new id, at most 3 tries, then given up (logged).
- `wait_list` shows, while the sweep is `dry` or `on`, its last sweep's armed pull requests that are
  not green (`armedSweep.pullRequests`: pull request, head, reason or the failing checks, since
  when and for how many minutes (`notGreenMinutes`), the thread, and whether a wake was sent), the
  longest not green first: scope `thread` those that wake the caller, `project` every one of the
  caller's project, which is the one list of every armed pull request that has sat unmerged.
- `dry`: the same lists and a log line for each wake it would send; it sends nothing and marks
  nothing sent, so turning it `on` sends what is due then.
- State: `fork-armed-sweep.json` in the server's state directory, written atomically. The loop
  check's history, each pull request's last 10 heads whose checks all ended (green, or red and
  which checks failed), is the head ledger `fork-head-ledger.json` beside it, which watched pull
  requests feed too ([`server.childPullRequestWatch`](server.childPullRequestWatch.md)). The
  ledger takes the heads this file kept before it once, when there is no ledger yet; a torn ledger
  or one of another version starts empty, which only delays a loop verdict. A wake is
  written as pending before its send and settled from the engine's receipt after, so a sweep that
  stops half-way neither loses nor repeats one. A missing or unreadable file starts empty (a red
  already there wakes once); a file of a newer T3 stops the sweep and is never overwritten. A
  GitHub error sends nothing and leaves the file as it was (the log says GitHub's reason, for
  example a rate limit or a login). A followed pull request GitHub no longer resolves (a deleted
  repository) is kept, nothing said, and forgotten after 7 days missing. A held server
  (`serve --hold-work`) does not sweep.

Switch on: **Settings → Fork**, section Armed pull request sweep (timing under Advanced), or in
`settings.json`: `"armedSweep": { "mode": "dry", "scope": "linked" }`. A mode other than `dry`
or `on` reads as off, a scope other than `all` as `linked`, a bad number or check list as its
default; a save with a bad value is refused.
