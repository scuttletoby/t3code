#!/bin/bash
{ # parse-whole (12-18): bash runs this group only after reading all of it, so an edit to this file while a
  # run is going (22:03 + 22:27, "syntax error near ;;") cannot change or break that run. Keep the final "exit; }".
# merge-fast.sh: the merge conveyor's FAST LANE (owner 12-18: dev environment, changes land fast; reviews and full
# suites move to the nightly audit). merge-conveyor.sh runs this instead of merge-train.sh while the file
# $S/merge-lane holds "fast" (rollback: rm merge-lane -> the train, the gate judge and full runs again).
# Each run, under the conveyor's lock (fd 9), rounds until a round merges nothing (at most MF_MAX merges a run):
#   open PRs on main from this repository, not draft, without a hands-off label (fork:hold, do-not-touch,
#   status:needs-owner-decision); fork:merge-first ones first, then lowest number first. In a public repo
#   (MF_OWNER_ONLY, default the fork) only the owner's PRs (author scuttletoby or an owner App scuttletoby-*-agents)
#   take the lane (owner 12-18): anyone else's PR is never labelled, merged or bypassed here (full checks and
#   reviews, by hand), only logged once per head (merge-fast-outside). Per PR:
#   - CONFLICTING: catch-up-rebase --pr N (the slot filler's, under its own lock): replays the PR's own changes onto
#     main where git can, else queues ONE resolver writer. Asked once per PR head + main tip (merge-fast-conflicts);
#     no label change, the PR is never parked: once its new head is green it merges here.
#   - GREEN (every check's newest run passed or skipped, fork-ci-result among them: mergeT.sh's CK and verdict) and
#     MERGEABLE: the hold is read again (merge-hold-lib.sh), then one JSON line in review-deferred.jsonl (the nightly
#     audit's list of merges that skipped review; once per head) and one gate line "review deferred-nightly" in
#     conveyor.log, then `gh pr merge --squash --match-head-commit <head>`, then label review:deferred-nightly (after
#     the merge: a label on an open PR starts a labeled run without the required checks, and GitHub may then refuse
#     the merge; refused with "base branch policy prohibits" on a head read green = one --admin merge, the owner
#     bypass, with a PR comment and bypass:"merge-policy" in the jsonl). No lens judge, no full run on
#     main's tip, no branch update: strict up-to-date is off (ruleset 27224171) and the PR's own CI is the merge proof.
#   - RED and MERGEABLE (owner 12-18 addendum: a failure the change did not cause never makes a PR wait): see red()
#     below. Once per head and set of failed runs: `gh run rerun --failed` (flaky test, lost runner, infra: the cheap
#     fix first; never a superseded run: a newer run of its workflow is on the head). Still red after it: each failed check is judged (classify): UNRELATED when (a) the same job fails
#     at the same step in main's newest completed MF_MAIN_WORKFLOW run (main is red there too: the change did not
#     cause it), or (b) it is not a test/build/lint job (MF_TEST_JOBS) and shows an infra sign (cancelled, timed out,
#     startup failure, no failed step, or a failed setup step: runner, quota, checkout). A test job that did not run
#     is never unrelated: tests of the changed code must pass. Never judged unrelated, whatever the cause: the secret
#     scan (public repo floor), the schema, outside-PR and issue-name checks, Changes. Every failed check unrelated
#     and the full tier ran: OWNER BYPASS: a PR comment that
#     lists each check, its cause and evidence, one follow-up issue per check (label ci:unrelated-failure; an open
#     one with the same title gets a comment instead), a jsonl line with bypass, then `gh pr merge --admin
#     --match-head-commit`, then labels review:deferred-nightly + ci:bypass-unrelated. Unrelated but no full run (no
#     fork-full-result ran): as CHEAP below, fork:merge-ready (when off and not taken off) and one head run (the affected
#     tests must run).
#     Any related failure: left red (the slot filler's fix-red). A PR that merges green after the conveyor's rerun
#     gets a "flaky" follow-up issue for the checks that failed first. Only while $S/merge-fast-bypass holds "on"
#     (rm it = red PRs are left red again).
#   - CHEAP (fork-ci-result green, no passed fork-full-result: a run from before every push ran the full run, #1858,
#     whose re-run keeps its old workflow file, a stacked PR retargeted to main, or a run whose full part was skipped)
#     and MERGEABLE: fork:merge-ready when it is off and was not taken off (once per head, $FF), then at most ONE head
#     run per head ($HR): `gh workflow run MF_FULL_WORKFLOW --ref <the PR's branch> -f ref=<head> -f head=true` (12-19:
#     no label starts a run any more; the head run tests the PR's merge commit and posts fork-full-result on the head,
#     which makes it GREEN). A head run is the full suite (every job), so at most MF_HEAD_RUNS (2) are sent per conveyor call (failed dispatches do not count), and
#     none while a run of that workflow on the head is unfinished. A finished head run (workflow_dispatch) on the head,
#     whoever sent it, with the head still CHEAP (no passed fork-full-result): logged once ("ended"), never re-sent
#     (push, or re-run it by hand). A refusal that cannot change for that commit (its workflow file has no
#     `head` input or no workflow_dispatch): "refused", logged once. Any other failed dispatch: logged once per head
#     ("error"), tried again quietly each run. A head that moved before the dispatch: next run.
#   - anything else (pending, UNKNOWN mergeable, head moved): left for a later run. Nothing is relabelled.
#   - fork:merge-ready is the merge switch (12-19, #2166: merged 12 min after an agent took the label off to hold it).
#     A GREEN merge and an owner bypass happen only while it is on. Off (taken_off): someone took it off when the
#     conveyor put it on at this head ($FF) or the label's newest event is a removal that is not the conveyor's own
#     ($SELF: lines from before 12-19, when the CHEAP path took it off to put it back) = HELD on every path, new heads
#     too (a push to a held PR: the label is not put back): no label, rerun, head run, bypass or merge; auto-merge
#     turned off; logged once per head ($RO). Never on (no label event at all on the PR): the label goes on, once per
#     head ($FF), on every path (CHEAP, GREEN, bypass): the label is on unless someone takes it off (12-19: #1858 only
#     removed the extra run, not this policy; a new PR's first verdict is GREEN now, so this is where it gets the
#     label). An agent or the owner holds a PR with fork:hold, do-not-touch, status:needs-owner-decision, a draft, or by
#     taking the label off; the GREEN merge reads the PR again right before (fresh). A $SELF line ends once any run
#     sees the label on. Unknown = nothing labelled or merged this run, next run (logged once per head): label events
#     unreadable, or the label off while its newest event says it was put on (GitHub's lists disagree). The conveyor's and
#     the agents' login is the same account, so a removal is told apart by $SELF, not by its actor. Putting the label
#     back merges it. Right before every merge call (green, --admin retry, bypass) the PR is read again (fresh): same
#     head, same verdict, mergeable, fork:merge-ready on, no hold label; before each --admin call the hold is read again.
# State question: run again = the same PRs judged anew (a merged PR is gone from the list; the conflict file asks
# catch-up once per head+tip). Stopped half-way: at worst a jsonl line without a merge (the line has merged:false
# until the merge is read back; the next run merges it and writes a merged line). A bypass comment, its follow-up
# issues and jsonl line are posted once per head and kind ($PO): a stop or a refused merge after them never posts them
# twice; their words stay true without a merge ("cleared for", "merging"). A head run is recorded ($HR) only after
# GitHub took the dispatch, and none is sent while GitHub lists a run of that workflow on the head unfinished or a
# finished head run there: a stop before or after the dispatch, a lost $HR, or a run not listed yet (seconds) costs at
# most one second run of that head, never a loop. A $SELF line left by a
# stop in the old off/on path (before 12-19) still puts the label back. Empty or old state: a missing
# merge-fast-conflicts file only means catch-up is asked again (it keeps its own one-try-per-head record); a missing
# $FF, $RO or $SELF only means the label events are read again (a removal still holds; an old "never" line no longer
# holds: the label goes on); a missing $HR is rebuilt from GitHub's run list; their lines name a head, so old lines never match a new head (an old $FF line of a head
# still CHEAP, labelled for a full run that never came, gets its head run). $RO, $PO, $SELF and $HR keep only open
# PRs' lines (trimmed at each full PR list).
# A hold (merge-hold file, fork-follow running) stops it before every merge.
# Settings (env): MF_DIR (state folder), MF_REPO, MF_HEAD_RUNS (2: head runs sent per conveyor call), MF_OWNER_ONLY (public repos, space-separated), MF_MAX (20), MF_CU_BIN + MF_CU_CONFIG (catch-up-rebase, its config), MF_SLEEP,
# MF_MAIN_WORKFLOW (main's full run, for red()), MF_FULL_WORKFLOW (the PR workflow whose head run, inputs ref + head, posts fork-full-result).
# Agent-readable on purpose (no command word made at run time): actions-disable-guard lets agents run its test.
# Test: merge-fast.test.sh (fake gh).
set -u
S="${MF_DIR:-$HOME/.local/state/t3fork-orch}"; R="${MF_REPO:-scuttletoby/t3code}"; LOG="$S/conveyor.log"
gh_(){ env -u GH_TOKEN -u GITHUB_TOKEN gh "$@"; }
DEFER=review:deferred-nightly; HOLD_LABELS='["fork:hold","do-not-touch","status:needs-owner-decision"]'
MAX="${MF_MAX:-20}"; SLEEP="${MF_SLEEP:-5}"; JL="$S/review-deferred.jsonl"; CF="$S/merge-fast-conflicts"; FF="$S/merge-fast-full"
RO="$S/merge-fast-ready-off"; READY=fork:merge-ready   # RO: "<n> <head>[ unreadable| unknown]": held / logged there ("never": old, ignored)
SELF="$S/merge-fast-self-off"   # "<n> <head>": the conveyor took fork:merge-ready off there to put it back (old CHEAP path, before 12-19; read only)
HR="$S/merge-fast-head-runs"; FULLWF="${MF_FULL_WORKFLOW:-fork-tests.yml}"   # HR: "<n> <head>[ refused| ended| error]": head run sent / refused for good / ended still CHEAP (logged) / dispatch error logged
HEADMAX="${MF_HEAD_RUNS:-2}"; HRN=0   # head runs GitHub took in this conveyor call
case "$HEADMAX" in ''|*[!0-9]*) HEADMAX=2;; esac
PO="$S/merge-fast-posted"   # "<n> <head> <bypass|policy>": that bypass's comment (+ issues, jsonl line) is posted
declare -A TK=()   # taken_off's answer per "<n> <head>" this run
CU_BIN="${MF_CU_BIN:-$HOME/.local/lib/slot-filler/catch-up-rebase}"; CU_CFG="${MF_CU_CONFIG:-$HOME/.config/slot-filler/config.json}"
BYP=ci:bypass-unrelated; IL=ci:unrelated-failure; RF="$S/merge-fast-reruns"; MAINWF="${MF_MAIN_WORKFLOW:-fork-tests-daily.yml}"
TESTJOBS="${MF_TEST_JOBS:-Test|Typecheck|Build|Lint}"   # jq regex: jobs whose own failure is never infra-bypassed (not "Check record": a record writer)
NEVER='^(Secret|Outside pull request|Changes$)'   # never bypassed: the public fork's secret scan, outside PRs, the job selector
# Night-only (owner 12-18, "playtest mode"): these checks and steps do not block a fast-lane merge; the nightly audit runs
# them on main and fixes or files what they find. A failed check whose name is in NIGHT_CHECKS, or whose failed step is in
# NIGHT_STEPS, counts as unrelated at once (no rerun first: they are not flaky, they are not run by day).
NIGHT_CHECKS='^(No database schema changes|Issues named)$'
# A step that runs many fork test files: night-only when every file its log names as failed ("##[error]<file> failed
# (exit N)", fork-ci-tests.cjs) is a night-only check's test (the seam check's).
NIGHT_TEST_STEPS='^Fork script tests$'
NIGHT_TESTS='^[.]github/scripts/fork-seam-check[.]test[.]cjs$'
NIGHT_STEPS='^(Fork lines in upstream files|Refuse schema and migration changes|Refuse changes to upstream files the fork leaves alone|Test the check|Lint fork workflows \(actionlint\)|Lint the fleet launcher \(shellcheck\)|Compare upstream.s test jobs with the recorded copy|Compare upstream.s setup-ci-deps with the fork.s copy|Require fork-checks to pass on the head commit|Check that app code reads no fork-owned path)$'
AGG='^fork-(ci|full)-result'   # results of the other jobs: judged through them
log(){ echo "$(date -u +%FT%TZ) $*" | tee -a "$LOG"; }
# The hold check: mh_runs + merge_held copied word for word from merge-hold-lib.sh (merge-fast.test.sh fails when they
# differ). Copied, not sourced: a sourced file is one level too deep for actions-disable-guard, and agents run the test.
MH_DIR="$S"; MH_REPO="$R"
mh_runs(){ # <status>: "<count> <newest run id>" of fork-follow.yml runs with that status; non-zero on API error
  timeout 60 env -u GH_TOKEN -u GITHUB_TOKEN gh api \
    "repos/$MH_REPO/actions/workflows/fork-follow.yml/runs?status=$1&per_page=1" \
    --jq '"\(.total_count) \(.workflow_runs[0].id // "")"'
}

merge_held(){ # prints the reason and returns 0 while merges must wait; returns 1 (prints nothing) when free
  local f="$MH_DIR/merge-hold" r st v
  if [ -e "$f" ]; then
    r=$(head -c 300 "$f" 2>/dev/null | tr -s '\n\t' '  '); r=${r% }
    echo "merge-hold file: ${r:-(no reason written)}"; return 0
  fi
  for st in in_progress queued; do
    if ! v=$(mh_runs "$st" 2>/dev/null); then
      echo "fork-follow runs not readable (gh api status=$st failed): holding to be safe"; return 0
    fi
    case "${v%% *}" in
      0) ;;
      ''|*[!0-9]*) echo "fork-follow runs not readable (status=$st answered '$v'): holding to be safe"; return 0;;
      *) echo "fork-follow.yml run ${v#* } is $st (it moves main)"; return 0;;
    esac
  done
  return 1
}

# The green verdict: the newest run per check (newest-checks.jq beside this script; the train's mergeT.sh has the same CK).
CK=$(cat "$(dirname "$(readlink -f "$0")")/newest-checks.jq" 2>/dev/null)
[ -n "$CK" ] || { log "fast: newest-checks.jq missing or empty: nothing merged"; exit 1; }
TAIL='(if .state!="OPEN" then .state elif ($a|any(.c=="CK_ERROR")) then "RED" elif ($a|length)<5 then "PENDING" elif ($a|map(select(.n=="fork-ci-result"))|length)==0 then "PENDING" elif ($a|map(select(.s!="COMPLETED"))|length)>0 then "PENDING" elif ($a|map(select(.c!="SUCCESS" and .c!="SKIPPED" and .c!="NEUTRAL"))|length)>0 then "RED" else "GREEN" end)+" "+.headRefOid+" "+.mergeable'
# Fast lane addition: GREEN also needs a passed fork-full-result (the PR's run of the build, typecheck and tests its
# change affects). Green without it = CHEAP (a run from before every push ran it, #1858): one head run gives it one.
TAIL=${TAIL/else \"GREEN\" end/elif (\$a|any(.n==\"fork-full-result\" and .c==\"SUCCESS\")) then \"GREEN\" else \"CHEAP\" end}
case "$TAIL" in *'"CHEAP"'*) ;; *) log "fast: verdict line not as expected: nothing merged"; exit 1;; esac
F='number,isDraft,isCrossRepository,baseRefName,labels,headRefOid,mergeable,state,statusCheckRollup,author'
# Public repos: the fast lane (green merge, fork:merge-ready, owner bypass) is the owner's only (owner 12-18). gh prints
# an App author as "app/<slug>", GraphQL as "<slug>", the REST API as "<slug>[bot]": all three match.
OWNER_ONLY="${MF_OWNER_ONLY-scuttletoby/t3code}"; OF="$S/merge-fast-outside"   # MF_OWNER_ONLY set and empty = no public repo
OWNER_RE='^(scuttletoby|(app/)?scuttletoby-[a-z0-9-]+-agents([[]bot[]])?)$'
case " $OWNER_ONLY " in *" $R "*) OO=true;; *) OO=false;; esac

candidates(){ # -> lines "<number> <verdict> <head> <mergeable> <fork:merge-ready on>", merge-first then lowest number;
  # an outside author's PR in a public repo: "<number> OUTSIDE <head> <login> false" (never judged)
  local j f o; j=$(gh_ pr list -R "$R" --state open --base main --limit 100 --json "$F") || return 1
  # Keep only open PRs' lines in the per-PR records (a full list only: under the limit).
  if [ "$(jq length <<<"$j")" -lt 100 ]; then
    o=" $(jq -r '[.[].number]|join(" ")' <<<"$j") "
    for f in "$RO" "$PO" "$SELF" "$HR"; do
      [ -s "$f" ] || continue
      awk -v o="$o" 'index(o, " " $1 " ")' "$f" >"$f.tmp" && mv -f "$f.tmp" "$f"
    done
  fi
  jq -r --argjson hl "$HOLD_LABELS" --argjson oo "$OO" --arg ore "$OWNER_RE" "
    [.[] | select((.isDraft|not) and (.isCrossRepository|not) and .baseRefName==\"main\")
         | select(([.labels[].name] - \$hl | length) == (.labels|length))
         | (.author.login // \"\") as \$au
         | {n: .number, first: ([.labels[].name]|index(\"fork:merge-first\") != null), r: ([.labels[].name]|index(\"fork:merge-ready\") != null),
            v: (if \$oo and ((\$au|ascii_downcase|test(\$ore))|not) then \"OUTSIDE \"+.headRefOid+\" \"+(if \$au==\"\" then \"unknown\" else \$au end) else (($CK) as \$a | $TAIL) end)}]
    | sort_by((if .first then 0 else 1 end), .n) | .[] | \"\(.n) \(.v) \(.r)\"" <<<"$j"
}
tip(){ gh_ api repos/$R/commits/main --jq .sha 2>/dev/null; }
fresh(){ # <n>: the PR read now, "<verdict> <head> <mergeable> <fork:merge-ready on> <hold label on>"; run right before
  # every merge call: a merge goes ahead only on "<expected verdict> <head> MERGEABLE true false".
  gh_ pr view "$1" -R "$R" --json state,headRefOid,mergeable,statusCheckRollup,labels \
    --jq "($CK) as \$a | $TAIL+\" \"+([.labels[].name]|index(\"$READY\") != null|tostring)+\" \"+([.labels[].name]|any(IN($HOLD_LABELS[]))|tostring)"
}
taken_off(){ # <n> <head>, fork:merge-ready off: 0 = held (someone took it off: $RO line, logged once, auto-merge
  # off); 1 = not taken off (never on, or the conveyor's own removal); 2 = unknown (label events unreadable: logged
  # once per head; nothing is labelled, re-run, bypassed or merged this run; also when the label is off but its
  # newest event put it on). 1 means no label event at all, or the newest a removal of the conveyor's own ($SELF).
  # One answer per head per run.
  local n=$1 h=$2 e why a=""
  [ -z "${TK[$n $h]:-}" ] || return "${TK[$n $h]}"
  if grep -qxF "$n $h" "$RO" 2>/dev/null; then TK[$n $h]=0; return 0; fi   # held, logged before
  if grep -qxF "$n $h" "$FF" 2>/dev/null; then why="the conveyor put it on at this head"
  else
    e=$(gh_ api "repos/$R/issues/$n/events?per_page=100" --paginate \
          --jq ".[]|select((.event==\"labeled\" or .event==\"unlabeled\") and .label.name==\"$READY\")|.event" 2>/dev/null) || {
      grep -qxF "$n $h unreadable" "$RO" 2>/dev/null || { echo "$n $h unreadable" >>"$RO"
        log "#$n fast: $READY is off at ${h:0:12} and its label events are unreadable: nothing labelled or merged, next run"; }
      TK[$n $h]=2; return 2; }
    if [ -z "$e" ] || { [ "$(tail -n 1 <<<"$e")" = unlabeled ] && grep -qxF "$n $h" "$SELF" 2>/dev/null; }; then TK[$n $h]=1; return 1; fi
    if [ "$(tail -n 1 <<<"$e")" != unlabeled ]; then   # off, but its newest event puts it on: GitHub's lists disagree
      grep -qxF "$n $h unknown" "$RO" 2>/dev/null || { echo "$n $h unknown" >>"$RO"
        log "#$n fast: $READY is off at ${h:0:12} but its newest label event puts it on: nothing labelled or merged, next run"; }
      TK[$n $h]=2; return 2
    fi
    why="its newest label event is a removal"
  fi
  echo "$n $h" >>"$RO"; TK[$n $h]=0
  gh_ pr merge "$n" -R "$R" --disable-auto >/dev/null 2>&1 && a="; auto-merge turned off"
  log "#$n fast: held: $READY taken off at ${h:0:12} ($why$a): not labelled, re-run, bypassed or merged; put the label back to merge"
  return 0
}
add_ready(){ # <n> <head> <what>: put fork:merge-ready on (the merge switch; it starts no run); recorded once it is on.
  # Non-zero when the write failed (tried again next run).
  if gh_ pr edit "$1" -R "$R" --add-label "$READY" >/dev/null 2>&1; then
    echo "$1 $2" >>"$FF"; sed -i "/^$1 $2\$/d" "$SELF" 2>/dev/null
    log "#$1 fast: $3 at ${2:0:12}: $READY added"
  else log "#$1 fast: could not add $READY at ${2:0:12}: next run"; return 1; fi
}
head_run(){ # <n> <head> <what>: at most one full run of $FULLWF at this head (its head run, as schedule-kick's:
  # dispatched on the PR's branch, it tests the PR's merge commit and posts its checks on the head). $HR: "<n> <head>"
  # once GitHub took it; "refused" / "ended" (a finished workflow_dispatch run of it on the head, whoever sent it) /
  # "error", each logged once (header). Non-zero when nothing was sent or recorded (tried again next run).
  local n=$1 h=$2 br o runs
  grep -qE "^$n $h (refused|ended)\$" "$HR" 2>/dev/null && return 0
  runs=$(gh_ run list -R "$R" --workflow "$FULLWF" --commit "$h" -L 20 --json status,event,conclusion 2>/dev/null) || return 1
  jq -e 'type == "array"' <<<"$runs" >/dev/null 2>&1 || return 1
  jq -e 'any(.[]; .status != "completed")' <<<"$runs" >/dev/null && return 1   # a run on this head is not finished
  if jq -e 'any(.[]; .event == "workflow_dispatch")' <<<"$runs" >/dev/null; then   # a head run ended, still CHEAP
    sed -i "/^$n $h\( error\)\?\$/d" "$HR" 2>/dev/null; echo "$n $h ended" >>"$HR"   # logged once, never re-sent
    log "#$n fast: a workflow_dispatch run of $FULLWF at ${h:0:12} (its head run) ended without a passed fork-full-result: not sent again (push, or re-run it by hand)"
    return 0
  fi
  grep -qxF "$n $h" "$HR" 2>/dev/null && return 0   # sent, not listed yet
  [ "$HRN" -lt "$HEADMAX" ] || return 1   # a head run is the full suite: at most MF_HEAD_RUNS per conveyor call
  br=$(gh_ pr view "$n" -R "$R" --json headRefName,headRefOid --jq "select(.headRefOid==\"$h\")|.headRefName" 2>/dev/null)
  [ -n "$br" ] || { log "#$n fast: head moved or unreadable before its head run at ${h:0:12}: next run"; return 1; }
  if o=$(gh_ workflow run "$FULLWF" -R "$R" --ref "$br" -f ref="$h" -f head=true 2>&1); then
    HRN=$((HRN + 1))   # only runs GitHub took count: a head that keeps failing never blocks the others
    sed -i "/^$n $h error\$/d" "$HR" 2>/dev/null; echo "$n $h" >>"$HR"
    log "#$n fast: $3 at ${h:0:12}: head run of $FULLWF dispatched (the full suite runs on the PR's merge commit)"; return 0
  fi
  o=$(tr -s '\n' ' ' <<<"$o" | cut -c1-200)
  case "$o" in
    *"Unexpected inputs"*|*"does not have 'workflow_dispatch' trigger"*)   # that commit's workflow file: cannot change
      sed -i "/^$n $h error\$/d" "$HR" 2>/dev/null; echo "$n $h refused" >>"$HR"
      log "#$n fast: head run of $FULLWF refused at ${h:0:12} ($o): not tried again at this head; a push brings the new workflow file";;
    *) grep -qxF "$n $h error" "$HR" 2>/dev/null || { echo "$n $h error" >>"$HR"
         log "#$n fast: error: could not dispatch the head run at ${h:0:12} ($o): tried again each run, logged once"; }
       return 1;;
  esac
}
ready_off(){ # <n> <head>: a head that would merge (green, or a bypass) but fork:merge-ready is off. Never merges here.
  local n=$1 h=$2
  taken_off "$n" "$h"; [ $? = 1 ] || return 0
  if grep -qxF "$n $h" "$SELF" 2>/dev/null; then add_ready "$n" "$h" "the conveyor's own label removal"; return 0; fi
  # Never on (no label event at all): the label is on unless someone takes it off. Once per head ($FF); the merge
  # follows on a later pass, after fresh() reads the PR again.
  grep -qxF "$n $h" "$FF" 2>/dev/null || add_ready "$n" "$h" "ready, never labelled"
}

BODY="$S/merge-fast-body.md"   # comment and issue texts go through this file (--body-file)
follow_up(){ # <title> <body>: one open issue per title (label $IL); an open one with that title gets a comment
  local l num; l=$(gh_ issue list -R "$R" --state open --label "$IL" --limit 100 --json number,title) || return 1
  num=$(jq -r --arg t "$1" '[.[]|select(.title==$t)|.number][0] // empty' <<<"$l"); echo "$2" >"$BODY"
  if [ -n "$num" ]; then gh_ issue comment "$num" -R "$R" --body-file "$BODY" >/dev/null && echo "#$num"
  else gh_ issue create -R "$R" --title "$1" --label "$IL" --label area:ci --label size:small --label type:ops --body-file "$BODY"; fi
}
MAINJOBS=""
main_jobs(){ # jobs {n,c,f} of main's newest completed $MAINWF run (once per conveyor run); empty = unknown
  [ -n "$MAINJOBS" ] && { echo "$MAINJOBS"; return; }
  local id; id=$(gh_ api "repos/$R/actions/workflows/$MAINWF/runs?branch=main&status=completed&per_page=1" --jq '.workflow_runs[0].id // empty' 2>/dev/null)
  [ -n "$id" ] || return 0
  MAINJOBS=$(gh_ api "repos/$R/actions/runs/$id/jobs?per_page=100" --jq "[.jobs[]|{n:(.name|split(\" / \")|last),c:.conclusion,f:([.steps[]?|select(.conclusion==\"failure\")|.name][0]//\"\"),u:.html_url}]" 2>/dev/null)
  echo "$MAINJOBS"
}
classify(){ # <check name> <job id> -> "night <why>" | "main <evidence>" | "infra <evidence>" | "related <why>"
  local j c f m
  if [[ "$1" =~ $NIGHT_CHECKS ]]; then echo "night-only check (owner 12-18): the nightly audit runs it"; return; fi
  j=$(gh_ api "repos/$R/actions/jobs/$2" --jq '"\(.conclusion)\t\([.steps[]?|select(.conclusion=="failure")|.name][0]//"")"' 2>/dev/null) \
    || { echo "related job $2 unreadable"; return; }
  c=${j%%$'\t'*}; f=${j#*$'\t'}
  if [ -n "$f" ] && [[ "$f" =~ $NIGHT_STEPS ]]; then echo "night-only step ($f, owner 12-18): the nightly audit runs it"; return; fi
  if [ -n "$f" ] && [[ "$f" =~ $NIGHT_TEST_STEPS ]]; then
    local t ft="" lst; lst=$(gh_ api "repos/$R/actions/jobs/$2/logs" --allow-escape-sequences 2>/dev/null | sed -n 's/.*##\[error\]\([^ ]*\) failed (exit [0-9]*).*/\1/p' | sort -u)
    while IFS= read -r t; do
      [ -n "$t" ] || continue; [[ "$t" =~ $NIGHT_TESTS ]] || { ft=""; break; }; ft+="${ft:+, }$t"
    done <<<"$lst"
    [ -n "$ft" ] && { echo "night-only test ($ft in step $f, owner 12-18): the nightly audit runs it"; return; }
  fi
  m=$(main_jobs | jq -r --arg n "${1##*/ }" --arg f "$f" '[.[]?|select(.n==$n and .c=="failure" and .f==$f and $f!="")|.u][0] // empty' 2>/dev/null)
  if [ -n "$m" ]; then echo "main fails at the same step ($f) on main: $m"; return; fi
  # Any job, test jobs too (owner 12-18): failing while setting up or checking out (runner, network) ran nothing of the
  # change; the rerun failed the same way, so it is infra. The nightly audit runs the full suites.
  if [ -n "$f" ] && [[ "$f" =~ ^(Set\ up\ job|Set\ up\ runner|Initialize\ containers|Checkout|Run\ actions/checkout) ]]; then
    echo "infra ${c} at step $f (the job stopped before running anything of the change; failed again after a rerun)"; return
  fi
  if ! jq -en --arg n "$1" --arg t "$TESTJOBS" '$n|test($t)' >/dev/null \
     && { [[ "$c" =~ ^(cancelled|timed_out|startup_failure)$ ]] || [ -z "$f" ] \
          || [[ "$f" =~ ^(Set\ up\ job|Set\ up\ runner|Initialize\ containers|Run\ actions/|Checkout) ]]; }; then
    echo "infra ${c} ${f:+at step $f }(not a test job; failed again after a rerun)"; return
  fi
  echo "related ${c}${f:+ at step $f}"
}
red(){ # <n> <head> <fork:merge-ready on>: rerun once, then bypass when every failure is unrelated (header)
  local n=$1 h=$2 rd=$3 j fl fj full rids jids sup xr sk old k i nm jid cause bad=0 ev="" now
  [ "$(head -c 2 "$S/merge-fast-bypass" 2>/dev/null)" = on ] || return 0   # switch: "on" in merge-fast-bypass
  if [ "$rd" != true ]; then taken_off "$n" "$h"; [ $? = 1 ] || return 0; fi   # held: no rerun, no judging (CI cost)
  j=$(gh_ pr view "$n" -R "$R" --json state,headRefOid,mergeable,statusCheckRollup) || return 0
  fl=$(jq -c --arg agg "$AGG" "($CK) as \$a | [\$a[]|select(.s==\"COMPLETED\" and (.c|IN(\"SUCCESS\",\"SKIPPED\",\"NEUTRAL\")|not) and (.n|test(\$agg)|not))|{n,c,j:(.i.v//null),r:(.i.r//null)}]" <<<"$j") || return 0
  full=$(jq -r "($CK) as \$a | \$a|any(.n==\"fork-full-result\" and .c!=\"SKIPPED\")" <<<"$j")
  # Only an aggregate is red (#2186, 12-19: every job it needs passed, its own Checkout failed): judge the aggregate
  # itself (rerun, then classify: fail closed). fork-full-result needs fork-ci-result, so its red follows from that one.
  [ "$fl" != "[]" ] || fl=$(jq -c --arg agg "$AGG" "($CK) as \$a | [\$a[]|select(.s==\"COMPLETED\" and (.c|IN(\"SUCCESS\",\"SKIPPED\",\"NEUTRAL\")|not) and (.n|test(\$agg)))|{n,c,j:(.i.v//null),r:(.i.r//null)}] | if any(.n|test(\"^fork-ci-result\")) then map(select(.n|test(\"^fork-ci-result\"))) else . end" <<<"$j") || return 0
  [ "$fl" != "[]" ] || return 0
  if jq -e --arg nv "$NEVER" 'any(.[]; .n|test($nv))' <<<"$fl" >/dev/null; then
    k="$n $h never"; grep -qxF "$k" "$RF" 2>/dev/null || { echo "$k" >>"$RF"; log "#$n fast: red at ${h:0:12} in a check that is never bypassed ($(jq -r '[.[].n]|join(", ")' <<<"$fl")): left red"; }
    return 0
  fi
  rids=$(jq -r '[.[].r|select(.!=null)]|unique|map(tostring)|join(",")' <<<"$fl"); rids=${rids:--}
  # Superseded runs (12-18, #2124/#2126): a run older than the newest run of its workflow on this head that ran
  # something (opened, then labeled fork:merge-ready: the labeled run cancels the opened one). Never re-run: it shares
  # the PR's concurrency group, so its rerun and the newer run's cancel each other. Its jobs are not waited for either.
  sup=$(jq -c '[.statusCheckRollup[]?|select(.context==null)|{w:(.workflowName//""),r:([(.detailsUrl//"")|capture("/actions/runs/(?<r>[0-9]+)")][0].r),ran:((.status=="COMPLETED" and .conclusion=="SKIPPED")|not)}|select(.r!=null)|.r|=tonumber]|group_by(.w)|map(([.[]|select(.ran).r]|max) as $m|[.[]|select($m!=null and .r<$m).r])|add//[]|unique' <<<"$j" 2>/dev/null) || sup='[]'
  jids=$(jq -r --argjson sp "$sup" '[.[]|select(.r==null or (.r as $r|$sp|any(.==$r)|not))|.j|select(.!=null)]|map(tostring)|join(",")' <<<"$fl"); jids=${jids:--}
  xr=$(jq -r --argjson sp "$sup" '[.[].r|select(.!=null)|select(. as $r|$sp|any(.==$r)|not)]|unique|map(tostring)|join(" ")' <<<"$fl")
  k="$n $h $rids"   # line: <n> <head> <failed runs> rerun <failed jobs> <failed checks>, then <key> judged <verdict>
  grep -q "^$k judged related" "$RF" 2>/dev/null && return 0   # a bypass is judged again until it merges ($PO: posted once)
  fj=$(jq -r '.[]|[.n,(.j|tostring)]|@tsv' <<<"$fl")
  night=1   # every failed check night-only: no rerun, judged now
  grep -q "^$k rerun " "$RF" 2>/dev/null && night=0
  [ "$night" = 1 ] && while IFS=$'\t' read -r nm jid; do
    if [ "$jid" = null ] && ! [[ "$nm" =~ $NIGHT_CHECKS ]]; then night=0; break; fi
    case "$(classify "$nm" "$jid")" in night*) ;; *) night=0; break;; esac
  done <<<"$fj"
  if [ "$night" = 0 ] && ! grep -q "^$k " "$RF" 2>/dev/null; then
    echo "$k rerun $jids $(jq -r '[.[].n]|join(",")' <<<"$fl" | tr ' ' '_')" >>"$RF"
    for i in $xr; do gh_ run rerun "$i" -R "$R" --failed >/dev/null 2>&1 || log "#$n fast: rerun of run $i refused"; done
    sk=$(jq -r --argjson sp "$sup" '[.[].r|select(.!=null)|select(. as $r|$sp|any(.==$r))]|unique|map(tostring)|join(", ")' <<<"$fl")
    [ -z "$sk" ] || log "#$n fast: superseded runs not re-run (a newer run of their workflow is on this head): $sk"
    log "#$n fast: red at ${h:0:12} ($(jq -r '[.[].n]|join(", ")' <<<"$fl")): failed jobs re-run once (flaky/infra first)"
    return 0
  fi
  # Judge only the rerun's own jobs: a failed job id from before the rerun still showing = its attempt has not started.
  if [ "$night" = 0 ]; then
    old=$(grep "^$k rerun " "$RF" | tail -1 | cut -d' ' -f5)
    for i in ${jids//,/ }; do case ",$old," in *",$i,"*) [ "$i" = - ] || return 0;; esac; done
  fi
  while IFS=$'\t' read -r nm jid; do
    if [ "$jid" = null ] && ! [[ "$nm" =~ $NIGHT_CHECKS ]]; then cause="related no job record"; else cause=$(classify "$nm" "$jid"); fi
    case "$cause" in related*) bad=1;; esac
    ev+="- \`$nm\`: $cause"$'\n'
  done <<<"$fj"
  if [ "$bad" = 1 ]; then
    echo "$k judged related" >>"$RF"; log "#$n fast: red at ${h:0:12} after the rerun, caused by the change: left red. $(tr '\n' ' ' <<<"$ev")"; return 0
  fi
  if [ "$full" != true ]; then   # no full run on this head: as CHEAP (the label when off, then one head run)
    if [ "$rd" != true ] && ! grep -qxF "$n $h" "$FF" 2>/dev/null; then
      add_ready "$n" "$h" "only unrelated failures without a full run" || return 0
    fi
    head_run "$n" "$h" "only unrelated failures without a full run"; return 0
  fi
  [ "$rd" = true ] || { ready_off "$n" "$h"; return 0; }
  if why=$(merge_held); then log "fast: held before #$n: $why"; exit 0; fi
  now=$(fresh "$n") || return 0
  [ "$now" = "RED $h MERGEABLE true false" ] || { log "#$n fast: changed before the bypass ($now): next run"; return 0; }
  grep -qxF "$k judged bypass" "$RF" 2>/dev/null || echo "$k judged bypass" >>"$RF"
  local iss="" t one why
  if ! grep -qxF "$n $h bypass" "$PO" 2>/dev/null; then   # once per head: a stop or a refused merge never posts it twice
  while IFS= read -r one; do
    [ -n "$one" ] || continue
    t=${one#- \`}; t=${t%%\`: *}; case "$one" in *"\`: night"*) t="Night-only check failed at a fast-lane merge: $t";; *) t="CI unrelated failure: $t";; esac
    case "$one" in *"\`: night"*) why="This check is night-only (owner 12-18): it does not block a fast-lane merge, and the nightly audit runs it on main and fixes or files what it finds. Check whether this PR caused the failure.";;
      *) why="Fix the cause so the check is green again; until then the fast lane bypasses it only where main fails the same way.";; esac
    iss+=" $(follow_up "$t" "PR #$n (head ${h:0:12}) was cleared for an owner CI bypass merge (the fast lane merges it while fork:merge-ready is on at that head) because this check failed for a reason the change did not cause or a night-only reason:
$one
$why" 2>/dev/null | grep -o '[0-9]*$' | sed 's/^/#/')"
  done <<<"$ev"
  { echo "**CI bypass (owner, unrelated failure)** at ${h:0:12}: every failed check is night-only (owner 12-18: the nightly audit runs it) or failed for a reason this change did not cause (the merge conveyor's fast lane rule). The conveyor merges it with the owner bypass while fork:merge-ready is on at this head; review deferred to the nightly audit."; echo "$ev"; echo "Follow-up issue(s):${iss:- none could be filed}"; } >"$BODY"
  gh_ pr comment "$n" -R "$R" --body-file "$BODY" >/dev/null 2>&1 || { log "#$n fast: could not comment the bypass: not merged"; return 0; }
  jq -nc --arg r "$R" --argjson n "$n" --arg h "$h" --arg at "$(date -u +%FT%TZ)" --arg ev "$ev" \
    '{repo:$r, pr:$n, head:$h, at:$at, review:"deferred-nightly", bypass:"unrelated-failure", evidence:$ev, merged:false}' >>"$JL"
  echo "$n $h bypass" >>"$PO"
  fi
  log "#$n gate: review deferred-nightly + owner CI bypass (unrelated failure) at ${h:0:12}:$iss"
  # Right before the --admin call: the hold, then the PR (label, head, verdict) again.
  if why=$(merge_held); then log "fast: held before the bypass merge of #$n: $why"; exit 0; fi
  now=$(fresh "$n"); if [ "$now" != "RED $h MERGEABLE true false" ]; then
    log "#$n fast: changed right before the bypass merge (${now:-unreadable}): not merged, next run"; return 0
  fi
  mo=$(gh_ pr merge "$n" -R "$R" --squash --admin --match-head-commit "$h" 2>&1); rc=$?
  sleep "$SLEEP"
  mc=$(gh_ pr view "$n" -R "$R" --json state,mergeCommit --jq '"\(.state) \(.mergeCommit.oid // "")"' 2>/dev/null)
  case "$mc" in
    MERGED\ ?*) jq -nc --arg r "$R" --argjson n "$n" --arg h "$h" --arg m "${mc#MERGED }" --arg at "$(date -u +%FT%TZ)" \
                  '{repo:$r, pr:$n, head:$h, merge:$m, at:$at, review:"deferred-nightly", bypass:"unrelated-failure", merged:true}' >>"$JL"
                log "#$n merged (fast lane, owner CI bypass): ${mc#MERGED }"; merged=$((merged + 1)); did=1
                gh_ pr edit "$n" -R "$R" --add-label "$DEFER" --add-label "$BYP" >/dev/null 2>&1 || log "#$n fast: bypass labels not added (comment + jsonl have it)";;
    *) log "#$n fast: bypass merge rc=$rc ($(tr -s '\n' ' ' <<<"$mo" | cut -c1-200)), state now '${mc:-unreadable}': next run";;
  esac
}
flaky(){ # <n> <head>: merged green after the conveyor's rerun: one flaky follow-up per check that failed first
  local c line; line=$(grep "^$1 $2 .* rerun " "$RF" 2>/dev/null | tail -1); [ -n "$line" ] || return 0
  for c in $(tr ',' ' ' <<<"${line##* }"); do
    follow_up "CI flaky: ${c//_/ }" "\`${c//_/ }\` failed on PR #$1 (head ${2:0:12}) and passed when the merge conveyor re-ran it once, unchanged. Make it deterministic." >/dev/null 2>&1 \
      || log "#$1 fast: flaky issue for ${c//_/ } not filed"
  done
}
merged=0; round=0
while [ "$merged" -lt "$MAX" ]; do
  round=$((round + 1)); did=0
  # A failed list (GitHub rate limit, network) is transient: exit 0 and back off ~3 min via conveyor-idle (no unit failure).
  rows=$(candidates) || { log "fast: PR list failed: next run"; : >"$S/conveyor-idle"; exit 0; }
  while read -r n v h m rd; do
    [ -n "${n:-}" ] || continue
    # fork:merge-ready seen on: any removal of the conveyor's own recorded in $SELF is over (put back, by anyone), so a
    # later removal at this head is a person's hold.
    [ "$rd" = true ] && sed -i "/^$n $h\$/d" "$SELF" 2>/dev/null
    case "$v $m" in
      "OUTSIDE "*)
        grep -qxF "$n $h" "$OF" 2>/dev/null && continue
        echo "$n $h" >>"$OF"
        log "#$n fast: author $m is not the owner (public repo $R): not fast-merged, labelled or bypassed (full checks and reviews)";;
      *" CONFLICTING")
        t=$(tip); [ -n "$t" ] || continue
        grep -qxF "$n $h $t" "$CF" 2>/dev/null && continue
        echo "$n $h $t" >>"$CF"
        if [ ! -r "$CU_BIN" ]; then log "#$n fast: conflicts with main at ${h:0:12}: $CU_BIN missing, nobody queued"; continue; fi
        out=$(timeout 600 python3 -I -B "$CU_BIN" --config "$CU_CFG" --pr "$n" 2>&1 | tail -1)
        log "#$n fast: conflicts with main at ${h:0:12}: catch-up-rebase --pr $n: ${out:-no output}";;
      "CHEAP MERGEABLE")
        # fork:merge-ready when off (once per head; never put back after someone took it off: a push to a held PR
        # lands here; an old $SELF line puts it back), then one head run per head (no label starts a run, #1858). A
        # failed label write: neither, next run.
        if [ "$rd" != true ]; then
          taken_off "$n" "$h"; [ $? = 1 ] || continue
          grep -qxF "$n $h" "$FF" 2>/dev/null || add_ready "$n" "$h" "cheap run green" || continue
        fi
        head_run "$n" "$h" "cheap run green";;
      "GREEN MERGEABLE")
        [ "$rd" = true ] || { ready_off "$n" "$h"; continue; }   # fork:merge-ready is the merge switch
        if why=$(merge_held); then log "fast: held before #$n: $why"; exit 0; fi
        # Read again right before the merge: same head, still green, still mergeable, fork:merge-ready on, no hold label.
        now=$(fresh "$n") || continue
        [ "$now" = "GREEN $h MERGEABLE true false" ] || { log "#$n fast: changed before the merge ($now): next round"; continue; }
        # The record comes first: the jsonl line (once per head) and the gate line. The label follows the merge: a label
        # on an open PR starts a `labeled` Fork tests run without the required checks, and GitHub then blocks the merge.
        at=$(date -u +%FT%TZ)
        grep -qF "\"pr\":$n,\"head\":\"$h\"," "$JL" 2>/dev/null || jq -nc --arg r "$R" --argjson n "$n" --arg h "$h" --arg at "$at" \
          '{repo:$r, pr:$n, head:$h, at:$at, review:"deferred-nightly", merged:false}' >>"$JL" \
          || { log "#$n fast: could not write $JL: not merged (the audit record comes first)"; continue; }
        log "#$n gate: review deferred-nightly (fast lane, no lens judged) at ${h:0:12}"
        mo=$(gh_ pr merge "$n" -R "$R" --squash --match-head-commit "$h" 2>&1); rc=$?
        sleep "$SLEEP"
        mc=$(gh_ pr view "$n" -R "$R" --json state,mergeCommit --jq '"\(.state) \(.mergeCommit.oid // "")"' 2>/dev/null)
        case "$mc" in
          MERGED\ ?*) jq -nc --arg r "$R" --argjson n "$n" --arg h "$h" --arg m "${mc#MERGED }" --arg at "$(date -u +%FT%TZ)" \
                        '{repo:$r, pr:$n, head:$h, merge:$m, at:$at, review:"deferred-nightly", merged:true}' >>"$JL"
                      log "#$n merged (fast lane): ${mc#MERGED }"; merged=$((merged + 1)); did=1; flaky "$n" "$h"
                      gh_ pr edit "$n" -R "$R" --add-label "$DEFER" >/dev/null 2>&1 || log "#$n fast: $DEFER label not added (the jsonl has it)"
                      [ "$merged" -lt "$MAX" ] || break;;
          *) log "#$n fast: merge rc=$rc ($(tr -s '\n' ' ' <<<"$mo" | cut -c1-200)), state now '${mc:-unreadable}': next run"
             # GitHub's "base branch policy prohibits" on a head this run read green (every check's newest run, the
             # five the ruleset requires among them): seen on heads whose newest Fork tests run is a label's, which
             # has none of the required checks. Owner bypass (approved 12-18): one --admin merge at the same head,
             # recorded in a PR comment, the jsonl and the log.
             case "$mo" in *"base branch policy prohibits"*)
               # Read again before the comment and right before the --admin merge (the label may come off meanwhile).
               now=$(fresh "$n"); [ "$now" = "GREEN $h MERGEABLE true false" ] || { log "#$n fast: changed before the admin merge (${now:-unreadable}): next run"; continue; }
               if ! grep -qxF "$n $h policy" "$PO" 2>/dev/null; then   # once per head
               { echo "**CI bypass (owner, merge policy)** at ${h:0:12}: every check's newest run passed (fork-ci-result and"
                 echo "fork-full-result at this head), but GitHub refused the merge (the base branch policy prohibits the merge)."
                 echo "The conveyor merges it with the owner bypass while fork:merge-ready is on at this head; review deferred to the nightly audit."; } >"$BODY"
               gh_ pr comment "$n" -R "$R" --body-file "$BODY" >/dev/null 2>&1 || { log "#$n fast: could not comment the bypass: not merged"; continue; }
               echo "$n $h policy" >>"$PO"
               fi
               if why=$(merge_held); then log "fast: held before the admin merge of #$n: $why"; exit 0; fi
               now=$(fresh "$n"); [ "$now" = "GREEN $h MERGEABLE true false" ] || { log "#$n fast: changed right before the admin merge (${now:-unreadable}): not merged, next run"; continue; }
               mo=$(gh_ pr merge "$n" -R "$R" --squash --admin --match-head-commit "$h" 2>&1); rc=$?
               sleep "$SLEEP"
               mc=$(gh_ pr view "$n" -R "$R" --json state,mergeCommit --jq '"\(.state) \(.mergeCommit.oid // "")"' 2>/dev/null)
               case "$mc" in
                 MERGED\ ?*) jq -nc --arg r "$R" --argjson n "$n" --arg h "$h" --arg m "${mc#MERGED }" --arg at "$(date -u +%FT%TZ)" \
                               '{repo:$r, pr:$n, head:$h, merge:$m, at:$at, review:"deferred-nightly", bypass:"merge-policy", merged:true}' >>"$JL"
                             log "#$n merged (fast lane, owner bypass: merge policy): ${mc#MERGED }"; merged=$((merged + 1)); did=1
                             gh_ pr edit "$n" -R "$R" --add-label "$DEFER" --add-label "$BYP" >/dev/null 2>&1
                             [ "$merged" -lt "$MAX" ] || break;;
                 *) log "#$n fast: admin merge rc=$rc ($(tr -s '\n' ' ' <<<"$mo" | cut -c1-200)): next run";;
               esac;;
             esac;;
        esac;;
      "RED MERGEABLE")
        red "$n" "$h" "$rd"; [ "$merged" -lt "$MAX" ] || break;;
      *) :;;   # pending, UNKNOWN, behind: a later run
    esac
  done <<<"$rows"
  [ "$did" = 1 ] || break
done
# Nothing merged: the idle marker spaces the next look ~3 min (merge-conveyor.sh); merged: look again in a minute.
[ "$merged" -gt 0 ] || : >"$S/conveyor-idle"
exit 0
exit; }
