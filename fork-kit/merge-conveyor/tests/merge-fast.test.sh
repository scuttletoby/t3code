#!/bin/bash
# Tests for merge-fast.sh (the conveyor's fast lane). A fake gh first on PATH reads
# open PRs from $FAKE/prs.json, records labels and merges in files, answers the hold query with 0 runs. Nothing real is
# merged or labelled; catch-up-rebase is a stub that logs its call. Every run reads the fork's own config
# (.github/merge-conveyor.json) unless a test gives another (CFG); the fake answers for that config's repository,
# base branch and workflows (REPO, BASE, MOVESWF, NIGHTWF).
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd); FORK_CFG="$HERE/../../.github/merge-conveyor.json"
ROOT=$(mktemp -d "${TMPDIR:-/tmp}/merge-fast-test.XXXXXX"); trap 'rm -rf "${ROOT:?}"' EXIT
ORIG_PATH=$PATH; pass=0; fail=0
use_config(){ CFG=$1; REPO=$(jq -r .repository "$1"); BASE=$(jq -r .baseBranch "$1")
  MOVESWF=$(jq -r .workflows.movesBase "$1"); NIGHTWF=$(jq -r .workflows.baseNightly "$1"); export REPO BASE MOVESWF NIGHTWF; }
ok(){ if [ "$2" = "$3" ]; then pass=$((pass+1)); echo "ok   $1"; else fail=$((fail+1)); echo "FAIL $1: got '$2' want '$3'"; fi; }
setup(){
  T="$ROOT/$1"; mkdir -p "$T/bin" "$T/s"; export FAKE="$T/fake"; mkdir -p "$FAKE"; : >"$FAKE/calls.log"; : >"$FAKE/merged"
  echo tip1 >"$FAKE/tip"; use_config "$FORK_CFG"
  echo '{"workflow_runs":[{"id":900}]}' >"$FAKE/nightly.json"
  cat >"$T/bin/gh" <<'GH'
#!/bin/bash
echo "$*" >>"$FAKE/calls.log"; args=("$@")
flag(){ local i; for ((i = 0; i < ${#args[@]}; i++)); do [ "${args[i]}" = "$1" ] && { echo "${args[i+1]}"; return 0; }; done; return 1; }
prs(){ jq -c --rawfile m "$FAKE/merged" '[.[] | .number as $k | if (($m|split("\n")) | index($k|tostring)) then .state="MERGED" | .mergeCommit={oid:"m\(.number)"} else . end]' "$FAKE/prs.json"; }
case "$*" in
  "api repos/$REPO/actions/workflows/$MOVESWF/runs?status="*)
    jq -rn "{total_count:0,workflow_runs:[]}|$(flag --jq)";;
  "api repos/$REPO/commits/$BASE"*) cat "$FAKE/tip";;
  "pr list"*) prs | jq -c '[.[]|select(.state=="OPEN")]';;
  "pr view"*) prs | jq -c "$(cat "$FAKE/view_pre" 2>/dev/null || echo .)" | jq -r --argjson n "$3" ".[]|select(.number==\$n)|$(flag --jq || echo .)";;
  "pr edit"*) [ -e "$FAKE/edit_fail" ] && exit 1; [ -e "$FAKE/add_fail" ] && case " $* " in *" --add-label "*) exit 1;; esac; [ -e "$FAKE/remove_fail" ] && case " $* " in *" --remove-label "*) exit 1;; esac; for ((i = 0; i < ${#args[@]}; i++)); do [ "${args[i]}" = --add-label ] && echo "$3 ${args[i+1]}" >>"$FAKE/labels"; done; true;;
  "pr merge "*" --disable-auto"*) echo "$3" >>"$FAKE/disable_auto";;
  "pr merge"*) [ -e "$FAKE/merge_fail" ] && exit 1
    case " $* " in *" --admin "*) ;; *) [ -e "$FAKE/merge_behind" ] && { echo "X the head branch is not up to date with the base branch" >&2; exit 1; }
      [ -e "$FAKE/merge_policy" ] && { [ -e "$FAKE/off_on_refuse" ] && cp "$FAKE/off_on_refuse" "$FAKE/view_pre"; echo "X the base branch policy prohibits the merge." >&2; exit 1; };; esac
    echo "$3" >>"$FAKE/merged"
    a=""; case " $* " in *" --admin "*) a=" admin";; esac; echo "$3 $(flag --match-head-commit)$a" >>"$FAKE/merge_calls";;
  "pr comment"*) { echo -n "$3 "; cat "$(flag --body-file)"; } >>"$FAKE/comments"
    if [ -e "$FAKE/lost_reply" ]; then jq -n --rawfile b "$(flag --body-file)" '[[{body:$b}]]' >"$FAKE/posted"; exit 1; fi
    [ -e "$FAKE/off_on_comment" ] && echo "map(if .number==$3 then .labels|=map(select(.name!=\"fork:merge-ready\")) else . end)" >"$FAKE/view_pre"; true;;
  "run rerun"*) echo "$3" >>"$FAKE/reruns";;
  "run list"*) c=$(flag --commit); cat "$FAKE/runs/$c.json" 2>/dev/null || echo '[]';;
  "workflow run"*) f="$FAKE/dispatch_fail"; [ -e "$f.$(flag --ref)" ] && f="$f.$(flag --ref)"
    [ -e "$f" ] && { cat "$f" >&2; exit 1; }; echo "$*" >>"$FAKE/dispatches";;
  "api repos/$REPO/actions/jobs/"*/logs*) j=${2%/logs}; cat "$FAKE/jobs/${j##*/}.log" 2>/dev/null;;
  "api repos/$REPO/actions/jobs/"*) j=${2##*/}; jq -r "$(flag --jq)" "$FAKE/jobs/$j.json";;
  "api repos/$REPO/actions/workflows/$NIGHTWF/runs"*) jq -r "$(flag --jq)" "$FAKE/nightly.json";;
  "api repos/$REPO/actions/runs/900/jobs"*) jq -r "$(flag --jq)" "$FAKE/mainjobs.json";;
  "api repos/$REPO/issues/"*/comments*) cat "$FAKE/posted";;
  "api repos/$REPO/issues/"*/events*) e=${2#repos/$REPO/issues/}; e=${e%%/*}
    if [ -e "$FAKE/events/$e.json" ]; then jq -r "$(flag --jq)" "$FAKE/events/$e.json" 2>/dev/null; else echo '[]' | jq -r "$(flag --jq)"; fi;;
  "api -X PUT repos/$REPO/pulls/"*/update-branch*) [ -e "$FAKE/update_fail" ] && { echo "HTTP 422: merge conflict" >&2; exit 1; }
    p=${4#repos/$REPO/pulls/}; echo "${p%%/*} $(flag -f)" >>"$FAKE/updates";;
  "issue list"*) cat "$FAKE/issues.json" 2>/dev/null || echo "[]";;
  "issue create"*) n=$(( $(jq length "$FAKE/issues.json" 2>/dev/null || echo 0) + 100 ))
    jq --arg t "$(flag --title)" --argjson n "$n" --arg body "$(cat "$(flag --body-file)")" '. + [{number:$n,title:$t,body:$body}]' "$FAKE/issues.json" 2>/dev/null >"$FAKE/i.tmp" \
      || jq -n --arg t "$(flag --title)" --argjson n "$n" --arg body "$(cat "$(flag --body-file)")" '[{number:$n,title:$t,body:$body}]' >"$FAKE/i.tmp"; mv "$FAKE/i.tmp" "$FAKE/issues.json"
    echo "https://github.com/o/r/issues/$n";;
  "issue comment"*) echo "$3" >>"$FAKE/issue_comments";;
  *) echo "unexpected gh $*" >&2; exit 1;;
esac
GH
  chmod +x "$T/bin/gh"; export PATH="$T/bin:$ORIG_PATH"
  cat >"$T/catchup.py" <<'CU'
import os, sys
open(os.environ["FAKE"] + "/catchup.calls", "a").write(" ".join(sys.argv[3:]) + "\n"); print("queued")
CU
}
# pr <number> <green|cheap|red|pending> <mergeable> [labels JSON] [draft] [failed check] [its job id] [cheapfail]:
# one open PR with five checks (fork:merge-ready on when the full tier ran, as on GitHub; label "-ready" = off), plus a passed fork-full-result unless cheap (a cheap-tier run: fork-full-result skipped
# under its raw name). A failed check (job id default 1000*n+1) fails fork-ci-result and fork-full-result too.
pr(){
  local c=SUCCESS s=COMPLETED t=$2
  case "$2" in red) c=FAILURE;; pending) s=IN_PROGRESS; c="";; esac
  [ -n "${6:-}" ] && c=FAILURE
  jq -nc --argjson n "$1" --arg c "$c" --arg s "$s" --arg m "$3" --arg t "$t" --argjson l "${4:-[]}" --argjson d "${5:-false}" \
    --arg fc "${6:-}" --argjson fj "${7:-0}" --arg cf "${8:-}" '
    def run($name; $i): {__typename:"CheckRun",name:$name,status:"COMPLETED",conclusion:"SUCCESS",workflowName:"Fork tests",
      startedAt:"2026-12-18T10:00:00Z",completedAt:"2026-12-18T10:01:00Z",
      detailsUrl:"https://github.com/o/r/actions/runs/\(100+$n)/job/\(1000*$n+$i)"};
    {number:$n,author:{login:"scuttletoby",is_bot:false},isDraft:$d,isCrossRepository:false,baseRefName:"main",state:"OPEN",headRefOid:"head\($n)",headRefName:"b\($n)",mergeable:$m,
     labels:([$l[]|select(.!="-ready")] + (if $t!="cheap" and $cf=="" and ($l|index("-ready")|not) and ($l|index("fork:merge-ready")|not)
       then ["fork:merge-ready"] else [] end) | map({name:.})),
     statusCheckRollup:([run("a";1),run("b";2),run("c";3),run("Secret scan";4)]
       | (if $fc=="" or any(.[]; .name==$fc) then . else . + [run($fc;7)] end)
       | map(if .name==$fc then .conclusion="FAILURE" | .detailsUrl="https://github.com/o/r/actions/runs/\(100+$n)/job/\($fj)" else . end)
       + [run("fork-ci-result";5) | .status=$s | .conclusion=(if $c=="" then null else $c end)]
       + (if $t=="cheap" or $cf!="" then [run("fork-full-result${{ x }}";6) | .conclusion="SKIPPED"]
          else [run("fork-full-result";6) | .conclusion=(if $fc!="" then "FAILURE" else "SUCCESS" end)] end))}'
}
# The kit's merge-fast.sh runs on a state folder of its own.
fast(){ MF_CONFIG="$CFG" MF_DIR="$T/s" MF_CU_BIN="$T/catchup.py" MF_CU_CONFIG=/dev/null MF_SLEEP=0 bash "$HERE/merge-fast.sh" >>"$T/out" 2>&1; echo "rc=$?"; }

# 1. Green + mergeable merge (merge-first first, then low number), each with the deferred label and audit lines;
#    red, pending, draft, held-label and UNKNOWN PRs are left alone; nothing is relabelled.
setup basic
jq -s . <(pr 3 green MERGEABLE) <(pr 5 green MERGEABLE '["fork:merge-first"]') <(pr 6 red MERGEABLE) \
  <(pr 7 pending MERGEABLE) <(pr 12 cheap MERGEABLE) <(pr 8 green MERGEABLE '[]' true) <(pr 9 green MERGEABLE '["fork:hold"]') \
  <(pr 10 green UNKNOWN) <(pr 11 green BEHIND) >"$FAKE/prs.json"
ok "basic: exit" "$(fast)" "rc=0"
ok "basic: merged in order, at the head read" "$(tr '\n' ' ' <"$FAKE/merge_calls")" "5 head5 3 head3 "
ok "basic: deferred label before each merge, merge-ready on the cheap-tier green" "$(tr '\n' ' ' <"$FAKE/labels")" "5 review:deferred-nightly 3 review:deferred-nightly 12 fork:merge-ready "
ok "basic: audit lines (2 per merge)" "$(jq -c '[.pr,.merged]' "$T/s/review-deferred.jsonl" | tr '\n' ' ')" "[5,false] [5,true] [3,false] [3,true] "
ok "basic: gate line" "$(grep -c 'gate: review deferred-nightly' "$T/s/conveyor.log")" "2"
ok "basic: no idle marker after a merge" "$([ -e "$T/s/conveyor-idle" ] && echo yes || echo no)" "no"
ok "basic: run again merges nothing more" "$(fast; wc -l <"$FAKE/merge_calls")" "rc=0
2"
ok "basic: merge-ready once per head" "$(grep -c '^12 ' "$FAKE/labels")" "1"
ok "basic: one head run for the cheap head, on its branch, none again" "$(cat "$FAKE/dispatches")" "workflow run fork-tests.yml -R scuttletoby/t3code --ref b12 -f ref=head12 -f head=true"
ok "basic: idle marker when nothing merged" "$([ -e "$T/s/conveyor-idle" ] && echo yes || echo no)" "yes"
ok "basic: no update from main for a PR that merges as it is" "$(grep -c update-branch "$FAKE/calls.log")" "0"

# 1b. A label write that fails (rate limit) logs no success and is tried again next run.
setup labelfail
jq -s . <(pr 12 cheap MERGEABLE) >"$FAKE/prs.json"
: >"$FAKE/edit_fail"; fast >/dev/null
ok "label fail: no success logged, no head run yet" "$(grep -c 'merge-ready added' "$T/s/conveyor.log") $(cat "$FAKE/dispatches" 2>/dev/null | wc -l)" "0 0"
rm -f -- "$FAKE/edit_fail"; fast >/dev/null
ok "label fail: added on the next run, then the head run" "$(tr '\n' ' ' <"$FAKE/labels")$(cat "$FAKE/dispatches" | wc -l)" "12 fork:merge-ready 1"

# 2. Conflicting: catch-up asked once per head + main tip, never relabelled or parked; asked again when main moves.
setup conflict
jq -s . <(pr 4 green CONFLICTING) <(pr 6 red CONFLICTING) >"$FAKE/prs.json"
fast >/dev/null; fast >/dev/null
ok "conflict: catch-up once per head+tip" "$(tr '\n' ' ' <"$FAKE/catchup.calls")" "--pr 4 --pr 6 "
echo tip2 >"$FAKE/tip"; fast >/dev/null
ok "conflict: asked again after main moved" "$(wc -l <"$FAKE/catchup.calls")" "4"
ok "conflict: no label, no merge" "$(cat "$FAKE/labels" "$FAKE/merge_calls" 2>/dev/null | wc -l)" "0"

# 2b. Green, but GitHub refuses the merge while it reads BEHIND (a base that requires up to date): GitHub's update
#     branch once per head + main tip, no admin merge, no label; asked again after main moved.
setup behind
jq -s . <(pr 3 green MERGEABLE | jq -c '.mergeStateStatus="BEHIND"') >"$FAKE/prs.json"; touch "$FAKE/merge_behind"
fast >/dev/null; fast >/dev/null; echo tip2 >"$FAKE/tip"; fast >/dev/null
ok "behind: one update per head + tip, no admin merge, no label" "$(tr '\n' ' ' <"$FAKE/updates")$(cat "$FAKE/merge_calls" "$FAKE/labels" 2>/dev/null | wc -l)" "3 expected_head_sha=head3 3 expected_head_sha=head3 0"

# 3. Hold file: nothing labelled or merged. 4. Merge refused: the next run tries again.
setup hold
jq -s . <(pr 3 green MERGEABLE) >"$FAKE/prs.json"; echo "by hand" >"$T/s/merge-hold"
ok "hold: exit" "$(fast)" "rc=0"
ok "hold: no label, no merge" "$(cat "$FAKE/labels" "$FAKE/merge_calls" 2>/dev/null | wc -l)" "0"
rm "$T/s/merge-hold"; touch "$FAKE/merge_fail"; fast >/dev/null
ok "merge refused: not counted" "$(jq -c 'select(.merged)' "$T/s/review-deferred.jsonl" | wc -l)" "0"
rm "$FAKE/merge_fail"; fast >/dev/null
ok "merge refused: next run merges" "$(cat "$FAKE/merge_calls")" "3 head3"

# 5b. Judge the first red. A failure shared with main can merge, an unrun test or an unknown failure cannot.
job(){ jq -nc --arg c "$2" --arg f "$3" '{conclusion:$c,steps:([{name:"Set up job",conclusion:"success"}]+(if $f=="" then [] else [{name:$f,conclusion:"failure"}] end))}' >"$FAKE/jobs/$1.json"; }
setup red; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"
jq -nc '{jobs:[{name:"Tests / Test 1",conclusion:"failure",steps:[{name:"Run tests",conclusion:"failure"}],html_url:"https://x/main/1"},
              {name:"Tests / Test 2",conclusion:"success",steps:[],html_url:"https://x/main/2"}]}' >"$FAKE/mainjobs.json"
for x in 2001:"Run tests" 2101:"Run tests" 2401:"Run tests" 2501:"Checkout"; do job "${x%%:*}" failure "${x#*:}"; done
job 2301 failure ""   # no failed step or other infra sign
job 2601 cancelled ""; job 2701 timed_out ""; job 2801 cancelled ""
jq -s . <(pr 20 green MERGEABLE '[]' false "Test 1" 2001) <(pr 21 green MERGEABLE '[]' false "Test 2" 2101) \
  <(pr 22 green MERGEABLE '[]' false "Secret scan" 2201) <(pr 23 green MERGEABLE '[]' false "c" 2301) \
  <(pr 24 green MERGEABLE '[]' false "Test 1" 2401 cheapfail) <(pr 25 green MERGEABLE '[]' false "Test Web 1" 2501) \
  <(pr 26 green MERGEABLE '[]' false "Record" 2601) <(pr 27 green MERGEABLE '[]' false "Publish" 2701) \
  <(pr 28 green MERGEABLE '[]' false "Test 3" 2801) >"$FAKE/prs.json"
fast >/dev/null
ok "red: no rerun calls or records" "$(grep -c '^run rerun ' "$FAKE/calls.log") $(grep -hc ' rerun ' "$T/s/merge-fast-reruns")" "0 0"
ok "red: main failure and explicit non-test infra merge immediately, unrun tests and unknowns stay red" "$(tr '\n' ' ' <"$FAKE/merge_calls")" "20 head20 admin 26 head26 admin 27 head27 admin "
ok "red: bypass labels, merge-ready for the cheap tier" "$(sort "$FAKE/labels" | tr '\n' ' ')" "20 ci:bypass-unrelated 20 review:deferred-nightly 24 fork:merge-ready 26 ci:bypass-unrelated 26 review:deferred-nightly 27 ci:bypass-unrelated 27 review:deferred-nightly "
ok "red: evidence in the PR" "$(grep -c 'main fails at the same step (Run tests)\|infra cancelled\|infra timed_out' "$FAKE/comments") $(grep -c 'rerun' "$FAKE/comments")" "3 0"
ok "red: follow-up issues" "$(jq -r '[.[].title]|join("|")' "$FAKE/issues.json")" "CI unrelated failure: Test 1|CI unrelated failure: Record|CI unrelated failure: Publish"
ok "red: jsonl has the bypass" "$(jq -c 'select(.bypass)|[.pr,.merged]' "$T/s/review-deferred.jsonl" | tr '\n' ' ')" "[20,false] [20,true] [26,false] [26,true] [27,false] [27,true] "
fast >/dev/null
ok "red: one judgement per head and failed run set, one cheap dispatch" "$(grep -cE 'actions/jobs/(2101|2401) ' "$FAKE/calls.log") $(cut -d' ' -f7 "$FAKE/dispatches")" "2 b24"
# The run ID survived, but a replacement job has a different failure. Never carry the old bypass across.
job 2402 failure "New failure"
jq 'map(if .number==24 then .labels=[{name:"fork:merge-ready"}] |
  .statusCheckRollup |= map(if .name=="Test 1" then .detailsUrl |= sub("2401$"; "2402")
    elif (.name|startswith("fork-full-result")) then .name="fork-full-result" | .conclusion="FAILURE" else . end)
  else . end)' "$FAKE/prs.json" >"$T/new.json"
mv "$T/new.json" "$FAKE/prs.json"; fast >/dev/null
ok "red: new job on the same run cannot inherit the bypass" "$(grep -c 'actions/jobs/2402 ' "$FAKE/calls.log") $(wc -l <"$FAKE/merged")" "1 3"
jq 'map(select(.number==21)) | .[].statusCheckRollup[].detailsUrl |= sub("/121/"; "/321/")' "$FAKE/prs.json" >"$T/new.json"
mv "$T/new.json" "$FAKE/prs.json"; fast >/dev/null
ok "red: a different failed run on the same head is judged" "$(grep -c 'actions/jobs/2101 ' "$FAKE/calls.log")" "2"

# 5b2. Night-only failures (owner 12-18): a night-only check, or a failed night-only step, is bypassed at once (no rerun);
#      the secret scan never is.
#      The night-only test file is a made-up name (nightTests): a real test's path here would pull it, and all it names,
#      into this test's traced reads.
setup night; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"
jq '.checks.nightTests="^night/only[.]test[.]js$"' "$FORK_CFG" >"$T/night.json"; use_config "$T/night.json"
echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
job 3101 failure "Lint fork workflows (actionlint)"
job 3501 failure "Check pull request seams"
job 3601 failure "Check pull request upstream approvals"
job 3301 failure "Fork script tests"; printf 'x\n##[error]night/only.test.js failed (exit 1)\n' >"$FAKE/jobs/3301.log"
job 3401 failure "Fork script tests"; printf '##[error]night/only.test.js failed (exit 1)\n##[error]day/other.test.js failed (exit 1)\n' >"$FAKE/jobs/3401.log"
jq -s . <(pr 30 green MERGEABLE '[]' false "No database schema changes" 3001) \
  <(pr 31 green MERGEABLE '[]' false "Workflow lint and upstream drift" 3101) \
  <(pr 32 green MERGEABLE '[]' false "Secret scan" 3201) <(pr 33 green MERGEABLE '[]' false "Workflow lint and upstream drift" 3301) \
  <(pr 34 green MERGEABLE '[]' false "Workflow lint and upstream drift" 3401) \
  <(pr 35 green MERGEABLE '[]' false "Workflow lint and upstream drift" 3501) \
  <(pr 36 green MERGEABLE '[]' false "Workflow lint and upstream drift" 3601) >"$FAKE/prs.json"
fast >/dev/null
ok "night: only night failures bypassed, secrets and PR guards stay red" "$(tr '\n' ' ' <"$FAKE/merge_calls")" "30 head30 admin 31 head31 admin 33 head33 admin "
ok "night: recorded in the PR as night-only" "$(grep -c 'CI bypass (owner, unrelated failure).*Workflow lint and upstream drift.: night-only step (Lint fork workflows' <(tr '\n' ' ' <"$FAKE/comments"))" "1"
ok "night: follow-up issue titles" "$(jq -r '[.[].title]|join("|")' "$FAKE/issues.json")" "Night-only check failed at a fast-lane merge: No database schema changes|Night-only check failed at a fast-lane merge: Workflow lint and upstream drift"
ok "night: daytime tests, seams and approvals stay red on first failure" "$(grep -cE '#3[456] fast: red at .*left red' "$T/s/conveyor.log")" "3"

# 5b3. Superseded run (12-18, #2124/#2126): opened run 140 (cancelled matrix job, a failed job of its own), labeled
#      run 240 newer. The old cancellation is gone but its distinct failure still counts.
setup superseded; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"; echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
sp(){ # <Lint job id>: PR 40's rollup
  jq -nc --argjson lj "$1" 'def r($n; $c; $run; $j): {__typename:"CheckRun",name:$n,status:"COMPLETED",conclusion:$c,workflowName:"Fork tests",
      startedAt:"2026-12-18T10:00:00Z",completedAt:"2026-12-18T10:01:00Z",detailsUrl:"https://github.com/o/r/actions/runs/\($run)/job/\($j)"};
    [{number:40,author:{login:"scuttletoby"},isDraft:false,isCrossRepository:false,baseRefName:"main",state:"OPEN",headRefOid:"head40",mergeable:"MERGEABLE",labels:[],
      statusCheckRollup:[r("Test ${{ matrix.shard }}";"CANCELLED";140;4001), r("Check record";"FAILURE";140;4003),
        r("a";"SUCCESS";240;4010), r("Secret scan";"SUCCESS";240;4011), r("Test 1";"SUCCESS";240;4013), r("Lint";"FAILURE";240;$lj),
        r("fork-ci-result";"FAILURE";240;4015), r("fork-full-result";"FAILURE";240;4016)]}]' >"$FAKE/prs.json"; }
job 4012 failure "Check"; job 4003 failure "Write record"; sp 4012; fast >/dev/null
ok "superseded: judge both failures, ignore the old cancellation" "$(grep -oE 'actions/jobs/40[0-9]+ ' "$FAKE/calls.log" | sort | tr -d '\n')" "actions/jobs/4003 actions/jobs/4012 "

# 5b4. Only the aggregate is red (#2186, 12-19): every other job passed, fork-ci-result failed at Checkout and
#      fork-full-result followed it. Judged through fork-ci-result: bypassed for infra; a fork-ci-result
#      failing at its own check step stays red.
setup aggonly; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"; echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
ag(){ # <n> <fork-ci-result job id>: one PR whose only reds are the two aggregates
  jq -nc --argjson n "$1" --argjson cj "$2" 'def r($m; $c; $j): {__typename:"CheckRun",name:$m,status:"COMPLETED",conclusion:$c,workflowName:"Fork tests",
      startedAt:"2026-12-18T10:00:00Z",completedAt:"2026-12-18T10:01:00Z",detailsUrl:"https://github.com/o/r/actions/runs/\(100+$n)/job/\($j)"};
    {number:$n,author:{login:"scuttletoby"},isDraft:false,isCrossRepository:false,baseRefName:"main",state:"OPEN",headRefOid:"head\($n)",mergeable:"MERGEABLE",labels:[{name:"fork:merge-ready"}],
      statusCheckRollup:[r("a";"SUCCESS";1), r("b";"SUCCESS";2), r("Test 1";"SUCCESS";3), r("Secret scan";"SUCCESS";4),
        r("fork-ci-result";"FAILURE";$cj), r("fork-full-result";"FAILURE";$cj+1)]}'; }
job 5011 failure "Checkout"; job 5111 failure "Require every job green"
jq -s . <(ag 50 5011) <(ag 51 5111) >"$FAKE/prs.json"; fast >/dev/null
ok "aggregate only: Checkout = infra, bypassed; its own check step left red" "$(tr '\n' ' ' <"$FAKE/merge_calls")" "50 head50 admin "
ok "aggregate only: judged through fork-ci-result alone" "$(jq -r '[.[].title]|join("|")' "$FAKE/issues.json") $(grep -c '#51 fast: red at head51.*left red' "$T/s/conveyor.log")" "CI unrelated failure: fork-ci-result 1"

# 5c. GitHub refuses a head read green ("base branch policy prohibits"): one --admin merge, recorded first.
setup policy
jq -s . <(pr 3 green MERGEABLE) >"$FAKE/prs.json"; touch "$FAKE/merge_policy"
ok "policy: exit" "$(fast)" "rc=0"
ok "policy: admin merge at the head" "$(cat "$FAKE/merge_calls")" "3 head3 admin"
ok "policy: PR comment before the merge" "$(grep -c '^3 .*CI bypass (owner, merge policy)' "$FAKE/comments")" "1"
ok "policy: jsonl bypass line" "$(jq -c 'select(.bypass)|[.pr,.bypass,.merged]' "$T/s/review-deferred.jsonl")" '[3,"merge-policy",true]'

# 5f. fork:merge-ready is the merge switch (12-19, #2166 merged after an agent took it off to hold it). Taken off after
#     the PR was listed (the re-read before the merge call sees it): no merge, no PR comment. Off at list time: held,
#     logged once per head, auto-merge off (the conveyor's own label at that head, or a newest label event "unlabeled"),
#     green never labelled (no label event): labelled once, merges once on (12-19: the label is on unless someone
#     takes it off). Put back: merges. Green, merge-policy --admin retry and the unrelated-failure bypass.
setup readyoff; mkdir -p "$FAKE/events"; echo on >"$T/s/merge-fast-bypass"; echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
UNL='[{"event":"labeled","label":{"name":"fork:merge-ready"}},{"event":"unlabeled","label":{"name":"fork:merge-ready"}}]'
off(){ jq -c --argjson n "$1" 'map(if .number==$n then .labels|=map(select(.name!="fork:merge-ready")) else . end)'; }
echo "41 head41" >"$T/s/merge-fast-full"   # the conveyor labelled 41 at this head
for x in 42 44; do echo "$UNL" >"$FAKE/events/$x.json"; done
# 40 green, 41 green (conveyor's label, taken off), 42 green (someone's label, taken off), 43 green never labelled,
# 44 night-only red (bypass) taken off, 46 night-only red. Closed PRs' records (999, 998) are trimmed.
echo "999 head999" >"$T/s/merge-fast-ready-off"; echo "998 head998 bypass" >"$T/s/merge-fast-posted"
jq -s . <(pr 40 green MERGEABLE) <(pr 41 green MERGEABLE '["-ready"]') <(pr 42 green MERGEABLE '["-ready"]') \
  <(pr 43 green MERGEABLE '["-ready"]') <(pr 44 green MERGEABLE '["-ready"]' false "No database schema changes" 4401) \
  <(pr 46 green MERGEABLE '[]' false "No database schema changes" 4601) >"$FAKE/prs.json"
# Listed with the label, gone when read again right before the merge call: 40 (green) and 46 (bypass).
echo 'map(if .number==40 or .number==46 then .labels|=map(select(.name!="fork:merge-ready")) else . end)' >"$FAKE/view_pre"
ok "ready off: exit" "$(fast)" "rc=0"
ok "ready off: nothing merged" "$(cat "$FAKE/merge_calls" 2>/dev/null | wc -l)" "0"
ok "ready off: no bypass comment or issue" "$(cat "$FAKE/comments" "$FAKE/issues.json" 2>/dev/null | wc -l)" "0"
ok "ready off: taken off after listing = changed" "$(grep -c '#4[06] fast: changed before the' "$T/s/conveyor.log")" "2"
ok "ready off: held (conveyor's label, someone's label, bypass), auto-merge off" "$(grep -o '#4[0-9] fast: held: fork:merge-ready taken off' "$T/s/conveyor.log" | cut -c1-3 | tr '\n' ' ')$(tr '\n' ' ' <"$FAKE/disable_auto")" "#41 #42 #44 41 42 44 "
ok "ready off: the conveyor's own record needs no event read" "$(grep -c 'issues/41/events' "$FAKE/calls.log")" "0"
ok "ready off: green never labelled = labelled, not held" "$(grep -c '#43 fast: held' "$T/s/conveyor.log") $(cat "$FAKE/labels" 2>/dev/null)" "0 43 fork:merge-ready"
jq 'map(if .number==43 then .labels+=[{name:"fork:merge-ready"}] else . end)' "$FAKE/prs.json" >"$FAKE/p.tmp" && mv "$FAKE/p.tmp" "$FAKE/prs.json"
ok "ready off: closed PRs' records trimmed" "$(cat "$T/s/merge-fast-ready-off" "$T/s/merge-fast-posted" | grep -c '^99[89] ')" "0"
rm "$FAKE/view_pre"; off 40 <"$FAKE/prs.json" | off 46 >"$FAKE/p.tmp" && mv "$FAKE/p.tmp" "$FAKE/prs.json"
for x in 40 46; do echo "$UNL" >"$FAKE/events/$x.json"; done; fast >/dev/null; fast >/dev/null
ok "ready off: run again: only the labelled one merged, held once per head" "$(cat "$FAKE/merge_calls" 2>/dev/null) $(grep -c 'held: fork:merge-ready taken off' "$T/s/conveyor.log") $(grep -c '#43 fast: held' "$T/s/conveyor.log")" "43 head43 5 0"
ok "ready off: a taken-off label is never put back" "$(grep -vc '^43 ' "$FAKE/labels")" "0"
# The label back on: green and bypass merge at the head (43 too, once someone labels it).
jq 'map(.labels+=[{name:"fork:merge-ready"}])' "$FAKE/prs.json" >"$FAKE/p.tmp" && mv "$FAKE/p.tmp" "$FAKE/prs.json"; fast >/dev/null
ok "ready off: label back = merged" "$(sort "$FAKE/merge_calls" | tr '\n' ' ')" "40 head40 41 head41 42 head42 43 head43 44 head44 admin 46 head46 admin "

# 5g. A held PR gets a new head (the push of its fix runs the cheap tier; red too): the label is not put back, nothing is
#     re-run; the label back by hand merges. Unreadable label events: nothing labelled or merged, logged once per head.
#     The conveyor's own removal (an old $SELF line: before 12-19 CHEAP took the label off to put it back) is no hold.
#     A cheap head with the label on gets its head run; the label is never taken off.
setup readypush; mkdir -p "$FAKE/events"; echo on >"$T/s/merge-fast-bypass"; echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
for x in 47 48; do echo "$UNL" >"$FAKE/events/$x.json"; done; echo 'not json' >"$FAKE/events/50.json"
jq -s . <(pr 47 cheap MERGEABLE) <(pr 48 green MERGEABLE '["-ready"]' false "c" 4801) <(pr 50 green MERGEABLE '["-ready"]') \
  <(pr 49 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
touch "$FAKE/add_fail"; fast >/dev/null; rm "$FAKE/add_fail"
ok "ready push: held PR's new cheap head: no label, no rerun, no head run" "$(cat "$FAKE/labels" "$FAKE/reruns" 2>/dev/null | grep -cvE '^49 ') $(grep -o '#4[78] fast: held' "$T/s/conveyor.log" | tr '\n' ' ')$(cut -d' ' -f7 "$FAKE/dispatches" | tr '\n' ' ')" "0 #47 fast: held #48 fast: held b49 "
ok "ready push: label on a cheap head is never taken off" "$(grep -c 'remove-label' "$FAKE/calls.log")" "0"
echo "$UNL" >"$FAKE/events/49.json"; jq 'map(if .number==49 then .labels=[] else . end)' "$FAKE/prs.json" >"$FAKE/p.tmp" && mv "$FAKE/p.tmp" "$FAKE/prs.json"
echo "49 head49" >"$T/s/merge-fast-self-off"; fast >/dev/null
ok "ready push: the conveyor's own removal is put back, not held" "$(cat "$FAKE/labels") $(grep -c '#49 fast: held' "$T/s/conveyor.log")" "49 fork:merge-ready 0"
ok "ready push: unreadable events: no label or merge, logged once" "$(cat "$FAKE/merge_calls" 2>/dev/null | wc -l) $(grep -c '#50 .*label events are unreadable' "$T/s/conveyor.log")" "0 1"
# Off, but the newest label event puts it on (GitHub's lists disagree): unknown, nothing labelled or merged, logged once.
echo '[{"event":"labeled","label":{"name":"fork:merge-ready"}}]' >"$FAKE/events/53.json"
jq -s . <(pr 53 green MERGEABLE '["-ready"]') <(pr 54 cheap MERGEABLE) >"$FAKE/prs.json"; cp "$FAKE/events/53.json" "$FAKE/events/54.json"
: >"$FAKE/labels"; fast >/dev/null; fast >/dev/null
ok "ready push: off but newest event on = unknown: no label, merge or head run, logged once per head" "$(cat "$FAKE/labels" "$FAKE/merge_calls" 2>/dev/null | wc -l) $(grep -c '#5[34] fast: fork:merge-ready is off at .* newest label event puts it on' "$T/s/conveyor.log") $(cat "$FAKE/dispatches" 2>/dev/null | grep -c ' b5[34] ')" "0 2 0"
jq -s . <(pr 47 green MERGEABLE) >"$FAKE/prs.json"; fast >/dev/null
ok "ready push: label back by hand (its full run green) = merged" "$(cat "$FAKE/merge_calls")" "47 head47"
# An old $SELF line (the conveyor's re-add failed before 12-19), the label seen on (a person put it on), the head run
# went green, then the person took it off at that head: a hold (the label seen on ends the conveyor's own removal).
setup selfover; mkdir -p "$FAKE/events"
jq -s . <(pr 60 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
echo "60 head60" >"$T/s/merge-fast-self-off"; fast >/dev/null
jq -s . <(pr 60 pending MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"; fast >/dev/null
echo "$UNL" >"$FAKE/events/60.json"; jq -s . <(pr 60 green MERGEABLE '["-ready"]') >"$FAKE/prs.json"; fast >/dev/null
ok "ready push: a person's removal after the conveyor's failed re-add is a hold" "$(cat "$FAKE/labels" 2>/dev/null | wc -l) $(cat "$FAKE/merge_calls" 2>/dev/null | wc -l) $(grep -c '#60 fast: held' "$T/s/conveyor.log")" "0 0 1"
# 5i. Head runs (12-19, #1858: no label starts a run). 61: old state, labelled at this head for a full run that never
#     came ($FF line, still CHEAP): gets one. 62: the head moved before the dispatch: nothing sent or recorded. A failed
#     dispatch (network, 5xx) is tried next run; a refusal that cannot change for that commit (no `head` input) is
#     recorded and logged once; neither is ever re-sent once recorded. Any other failed dispatch: logged once, retried.
setup headrun; echo "61 head61" >"$T/s/merge-fast-full"
jq -s . <(pr 61 cheap MERGEABLE '["fork:merge-ready"]') <(pr 62 cheap MERGEABLE '["fork:merge-ready"]') <(pr 63 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
echo 'map(if .number==62 then .headRefOid="head62b" else . end)' >"$FAKE/view_pre"
echo "HTTP 502: Bad Gateway" >"$FAKE/dispatch_fail"; fast >/dev/null; fast >/dev/null
ok "head run: failed dispatch: an error, logged once per head, tried each run" "$(tr '\n' ' ' <"$T/s/merge-fast-head-runs")$(grep -c 'error: could not dispatch the head run' "$T/s/conveyor.log") $(grep -c '^workflow run' "$FAKE/calls.log")" "61 head61 error 63 head63 error 2 4"
rm "$FAKE/dispatch_fail"; fast >/dev/null
ok "head run: sent next run, not for the moved head, error line gone" "$(cut -d' ' -f7 "$FAKE/dispatches" | tr '\n' ' ')$(grep -c '#62 fast: head moved' "$T/s/conveyor.log") $(tr '\n' ' ' <"$T/s/merge-fast-head-runs")" "b61 b63 3 61 head61 63 head63 "
mkdir -p "$FAKE/runs"; echo '[{"status":"in_progress","event":"workflow_dispatch","conclusion":""}]' >"$FAKE/runs/head61.json"
fast >/dev/null; ok "head run: once per head" "$(wc -l <"$FAKE/dispatches")" "2"
# 61's head run ended, the head still CHEAP: logged once ("ended"), never re-sent.
echo '[{"status":"completed","event":"workflow_dispatch","conclusion":"success"},{"status":"completed","event":"pull_request","conclusion":"success"}]' >"$FAKE/runs/head61.json"
fast >/dev/null; fast >/dev/null
ok "head run: ended still CHEAP: logged once, not re-sent" "$(grep -c '#61 fast: a workflow_dispatch run of fork-tests.yml at head61 (its head run) ended without' "$T/s/conveyor.log") $(grep -c '^61 head61 ended$' "$T/s/merge-fast-head-runs") $(wc -l <"$FAKE/dispatches")" "1 1 2"
# A run of the workflow on the head still going (the push's own run): none sent. A finished head run there (lost $HR,
# or sent by schedule-kick): none sent, "ended" logged once. At most MF_HEAD_RUNS (2) sent a run.
setup headcap; mkdir -p "$FAKE/runs"
jq -s . <(pr 66 cheap MERGEABLE '["fork:merge-ready"]') <(pr 67 cheap MERGEABLE '["fork:merge-ready"]') <(pr 68 cheap MERGEABLE '["fork:merge-ready"]') \
  <(pr 69 cheap MERGEABLE '["fork:merge-ready"]') <(pr 70 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
echo '[{"status":"in_progress","event":"pull_request","conclusion":""}]' >"$FAKE/runs/head66.json"
echo '[{"status":"completed","event":"workflow_dispatch","conclusion":"success"}]' >"$FAKE/runs/head67.json"
fast >/dev/null
ok "head run: none while a run is unfinished or after a finished head run; 2 a run" "$(cut -d' ' -f7 "$FAKE/dispatches" | tr '\n' ' ')$(grep -c '#67 fast: a workflow_dispatch run .* ended without' "$T/s/conveyor.log")" "b68 b69 1"
fast >/dev/null; ok "head run: the rest next run" "$(cut -d' ' -f7 "$FAKE/dispatches" | tr '\n' ' ')" "b68 b69 b70 "
# Failed dispatches do not use up the cap (71, 72 fail every run; 73, 75 are sent); run list answering no JSON: none sent (74).
setup headcapfail; mkdir -p "$FAKE/runs"; echo 'not json' >"$FAKE/runs/head74.json"
jq -s . <(pr 71 cheap MERGEABLE '["fork:merge-ready"]') <(pr 72 cheap MERGEABLE '["fork:merge-ready"]') <(pr 73 cheap MERGEABLE '["fork:merge-ready"]') \
  <(pr 74 cheap MERGEABLE '["fork:merge-ready"]') <(pr 75 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
for b in b71 b72; do echo "HTTP 403: Resource not accessible by integration" >"$FAKE/dispatch_fail.$b"; done
fast >/dev/null
ok "head run: failed dispatches do not count against the cap; no JSON = none sent" "$(cut -d' ' -f7 "$FAKE/dispatches" | tr '\n' ' ')" "b73 b75 "
setup headrefused; jq -s . <(pr 64 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
echo "could not create workflow dispatch event: HTTP 422: Unexpected inputs provided: [\"head\"]" >"$FAKE/dispatch_fail"
fast >/dev/null; fast >/dev/null
ok "head run: refused for good: recorded, logged once, sent no more" "$(cat "$T/s/merge-fast-head-runs") $(grep -c 'refused at' "$T/s/conveyor.log") $(grep -c 'workflow run' "$FAKE/calls.log")" "64 head64 refused 1 1"
ok "head run: refused for good: one clean update from main per head + tip, the head as its lease" "$(cat "$FAKE/updates")" "64 expected_head_sha=head64"
ok "head run: closed PRs' lines trimmed" "$(jq -s . <(pr 65 green MERGEABLE) >"$FAKE/prs.json"; fast >/dev/null; cat "$T/s/merge-fast-head-runs" | wc -l)" "0"

# 5h. The label comes off between the bypass comment and the --admin call (bypass and merge policy): no --admin merge;
#     put back: merges, and the comment is not posted twice.
setup readycomment; echo on >"$T/s/merge-fast-bypass"; echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
jq -s . <(pr 51 green MERGEABLE '[]' false "No database schema changes" 5101) <(pr 52 green MERGEABLE) >"$FAKE/prs.json"
touch "$FAKE/merge_policy" "$FAKE/off_on_comment"   # the commented PR's label is gone when read again
fast >/dev/null
ok "ready comment: commented, no --admin merge" "$(cut -d' ' -f1 "$FAKE/comments" | grep -E '^5[12]$' | sort | tr '\n' ' ')$(cat "$FAKE/merge_calls" 2>/dev/null | wc -l)" "51 52 0"
rm "$FAKE/off_on_comment" "$FAKE/view_pre"; fast >/dev/null
ok "ready comment: label back = merged, no second comment" "$(sort "$FAKE/merge_calls" | tr '\n' ' ')$(cut -d' ' -f1 "$FAKE/comments" | grep -cE '^5[12]$')" "51 head51 admin 52 head52 admin 2"

# GitHub accepted the issue and comment, but the reply never reached the conveyor.
setup resume; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"; job 5301 failure "Checkout"
jq -s . <(pr 53 green MERGEABLE '[]' false "Record" 5301) >"$FAKE/prs.json"
touch "$FAKE/lost_reply"; fast >/dev/null
ok "resume: no merge without confirmed comment" "$(wc -l <"$FAKE/merged")" "0"
rm "$FAKE/lost_reply"; fast >/dev/null
ok "resume: judgement, follow-up, comment and merge each happen once"   "$(grep -c 'actions/jobs/5301 ' "$FAKE/calls.log") $(grep -c '^issue create' "$FAKE/calls.log") $(grep -c '^issue comment' "$FAKE/calls.log") $(grep -c '^pr comment' "$FAKE/calls.log") $(cat "$FAKE/merge_calls")" "1 1 0 1 53 head53 admin"

# A failed read must leave the head red without saving a verdict. Restore only the missing responses.
setup unreadable; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"
job 5501 failure "Run tests"
jq -s . <(pr 54 green MERGEABLE '[]' false "Record" 5401) <(pr 55 green MERGEABLE '[]' false "Test 1" 5501) >"$FAKE/prs.json"
fast >/dev/null
ok "resume: unreadable job and base jobs leave no merge or verdict" "$(wc -l <"$FAKE/merged") $(grep -c ' judged ' "$T/s/merge-fast-reruns")" "0 0"
job 5401 failure "Checkout"
cp "$ROOT/red/fake/mainjobs.json" "$FAKE/mainjobs.json"
fast >/dev/null
ok "resume: both failures qualify once the job and base jobs can be read" "$(tr '\n' ' ' <"$FAKE/merge_calls")" "54 head54 admin 55 head55 admin "

setup unreadablelog; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"; use_config "$ROOT/night/night.json"
echo '{"jobs":[]}' >"$FAKE/mainjobs.json"
job 5601 failure "Fork script tests"
jq -s . <(pr 56 green MERGEABLE '[]' false "Workflow lint and upstream drift" 5601) >"$FAKE/prs.json"
fast >/dev/null
ok "resume: unreadable test log leaves no merge or verdict" "$(wc -l <"$FAKE/merged") $(grep -c ' judged ' "$T/s/merge-fast-reruns")" "0 0"
cp "$ROOT/night/fake/jobs/3301.log" "$FAKE/jobs/5601.log"
fast >/dev/null
ok "resume: the recovered log proves the failure is night-only" "$(cat "$FAKE/merge_calls")" "56 head56 admin"

# No failed files and no nightly run are valid answers. An unavailable run list is not.
setup unreadablerun; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"
job 5701 failure "Fork script tests"; : >"$FAKE/jobs/5701.log"
jq -s . <(pr 57 green MERGEABLE '[]' false "Workflow lint and upstream drift" 5701) >"$FAKE/prs.json"
rm "$FAKE/nightly.json"; fast >/dev/null; fast >/dev/null
ok "resume: repeated run list failures logged once without a verdict" "$(grep -c '#57 fast: .*unreadable' "$T/s/conveyor.log") $(grep -c ' judged ' "$T/s/merge-fast-reruns")" "1 0"
echo '{"workflow_runs":[]}' >"$FAKE/nightly.json"; fast >/dev/null; fast >/dev/null
ok "resume: empty log and no completed run give a lasting verdict" "$(grep -c '^57 head57 157 judged related$' "$T/s/merge-fast-reruns") $(grep -c "workflows/$NIGHTWF/runs" "$FAKE/calls.log") $(wc -l <"$FAKE/merged")" "1 3 0"

# 5d. Owner-only fast lane in the public fork (owner 12-18): an outside author's PR, green, red or cheap, is never merged,
#     labelled, re-run or bypassed (logged once per head); an owner App's PR (gh prints "app/<slug>") merges. In a
#     private repo (ownerOnly false) the lane is everyone's.
setup outside
au(){ jq -c --arg a "$1" '.author.login=$a'; }
jq -s . <(pr 3 green MERGEABLE | au someone) <(pr 4 red MERGEABLE | au someone) <(pr 5 cheap MERGEABLE | au someone) \
  <(pr 6 green MERGEABLE | au app/scuttletoby-t3-agents) >"$FAKE/prs.json"
ok "outside: exit" "$(fast)" "rc=0"
ok "outside: only the owner App's PR merged" "$(tr '\n' ' ' <"$FAKE/merge_calls")" "6 head6 "
ok "outside: no label, rerun or comment on an outside PR" "$(cat "$FAKE/labels" "$FAKE/reruns" "$FAKE/comments" 2>/dev/null | grep -cE '^[345] ')" "0"
ok "outside: logged once per head" "$(fast >/dev/null; grep -c 'is not the owner' "$T/s/conveyor.log")" "3"
setup private
jq -s . <(pr 3 green MERGEABLE | au someone) >"$FAKE/prs.json"; jq '.ownerOnly=false' "$FORK_CFG" >"$T/private.json"; use_config "$T/private.json"
ok "outside: a private repo merges anyone's green PR" "$(fast >/dev/null; cat "$FAKE/merge_calls")" "3 head3"

# 7. Another project's facts, all from its config (#2229): its repository, base branch, labels, owners, workflows and
#    check names; nothing of the fork's is read, written or named. 1 ready, 3 merge-first, 2 held by its hold label,
#    4 by an author its owners do not match, 5 a cheap head (its ready label, then a head run of its PR workflow).
setup other
jq '.repository="acme/widgets" | .baseBranch="trunk" | .owners="^me$"
  | .labels={ready:"q:go",first:"q:first",hold:["q:wait"],deferred:"q:later",bypassed:"q:bypassed",followUp:"q:flaky",followUpExtra:[]}
  | .workflows={pullRequest:"ci.yml",baseNightly:"nightly.yml",movesBase:"sync.yml"}
  | .checks+={result:"ci-result",fullResult:"full-result",minimum:4,aggregates:"^(ci|full)-result"}' "$FORK_CFG" >"$T/other.json"
use_config "$T/other.json"
acme(){ jq -c '.author.login=(if .number==4 then "scuttletoby" else "me" end) | .baseRefName="trunk"
  | .labels|=map(.name|=(if .=="fork:merge-ready" then "q:go" elif .=="fork:merge-first" then "q:first" elif .=="fork:hold" then "q:wait" else . end))
  | .statusCheckRollup|=map(select(.name!="c") | .name|=sub("^fork-(?<x>ci|full)-result"; "\(.x)-result"))'; }
jq -s . <(pr 1 green MERGEABLE | acme) <(pr 2 green MERGEABLE '["fork:hold"]' | acme) <(pr 3 green MERGEABLE '["fork:merge-first"]' | acme) \
  <(pr 4 green MERGEABLE | acme) <(pr 5 cheap MERGEABLE | acme) >"$FAKE/prs.json"
fast >/dev/null
ok "config: another project's labels, repository, branch, owners, workflows and checks" \
  "$(tr '\n' ' ' <"$FAKE/merge_calls")| $(tr '\n' ' ' <"$FAKE/labels")| $(cat "$FAKE/dispatches")| $(jq -r .repo "$T/s/review-deferred.jsonl" | sort -u)| $(grep -c 'author scuttletoby is not the owner' "$T/s/conveyor.log")| $(cat "$FAKE/calls.log" "$T/s/conveyor.log" | grep -cE 'scuttletoby/t3code|fork:|fork-(tests|follow|ci|full)')" \
  "3 head3 1 head1 | 3 q:later 1 q:later 5 q:go | workflow run ci.yml -R acme/widgets --ref b5 -f ref=head5 -f head=true| acme/widgets| 1| 0"
setup noconfig
jq -s . <(pr 1 green MERGEABLE) >"$FAKE/prs.json"; use_config "$FORK_CFG"; CFG="$T/missing.json"
ok "config: missing or unreadable = nothing read or merged, exit 1" "$(fast) $(wc -l <"$FAKE/calls.log") $(grep -c 'merge-conveyor config' "$T/s/conveyor.log")" "rc=1 0 1"

# 8. One pass reads each thing once (#2229 follow-up, API savings): the PR list's rows serve every PR (no `pr view` but
#    the re-reads right before a merge call or a head run's dispatch, and the merge read-back), main's tip once until a
#    merge moves it, main's jobs once, each job once. 80, 81: red as on main with old rerun records; 82: a night-only step (bypass at once); 83:
#    judged related before (left red); 84, 85: conflicting; 86: a cheap head (its head run).
setup reads; mkdir -p "$FAKE/jobs"; echo on >"$T/s/merge-fast-bypass"
jq -nc '{jobs:[{name:"Tests / Test 1",conclusion:"failure",steps:[{name:"Run tests",conclusion:"failure"}],html_url:"https://x/main/1"}]}' >"$FAKE/mainjobs.json"
for x in 8001 8101; do job "$x" failure "Run tests"; done; job 8201 failure "Lint fork workflows (actionlint)"
printf '%s\n' "80 head80 180 rerun 8001 Test_1" "81 head81 181 rerun 8101 Test_1" "83 head83 183 rerun 8300 Test_2" \
  "83 head83 183 judged related" >"$T/s/merge-fast-reruns"
jq -s . <(pr 80 green MERGEABLE '[]' false "Test 1" 8001) <(pr 81 green MERGEABLE '[]' false "Test 1" 8101) \
  <(pr 82 green MERGEABLE '[]' false "Lint" 8201) <(pr 83 green MERGEABLE '[]' false "Test 2" 8301) \
  <(pr 84 green CONFLICTING) <(pr 85 green CONFLICTING) <(pr 86 cheap MERGEABLE '["fork:merge-ready"]') >"$FAKE/prs.json"
fast >/dev/null
calls(){ grep -cE "$1" "$FAKE/calls.log"; }
ok "reads: one pass reads each PR, main's tip, main's jobs and each job once" \
  "merged=$(tr '\n' ' ' <"$FAKE/merge_calls")lists=$(calls '^pr list') views=$(calls '^pr view') tips=$(calls "commits/$BASE") mainruns=$(calls "workflows/$NIGHTWF/runs") mainjobs=$(calls 'runs/900/jobs') job8201=$(calls 'actions/jobs/8201 ')" \
  "merged=80 head80 admin 81 head81 admin 82 head82 admin lists=2 views=10 tips=1 mainruns=1 mainjobs=1 job8201=1"

# 5e. Parse-whole (12-18: the conveyor failed twice on a live edit): the script is one { ...; exit; } group.
pw=yes   # line 2 opens the group, the last line closes it (exit status only: no script text is handed on)
[[ "$(sed -n 2p "$HERE/merge-fast.sh")" == '{ # parse-whole '* ]] || pw=no; [ "$(tail -n 1 "$HERE/merge-fast.sh")" = 'exit; }' ] || pw=no
ok "parse-whole: merge-fast.sh opens and closes the group" "$pw" "yes"

# 6. The hold check is merge-hold-lib.sh's, word for word.
for f in mh_runs merge_held; do
  ok "hold: $f same as merge-hold-lib.sh" "$(sed -n "/^$f(){/,/^}/p" "$HERE/merge-fast.sh" | md5sum)" "$(sed -n "/^$f(){/,/^}/p" "$HERE/merge-hold-lib.sh" | md5sum)"
done

[ "$fail" = 0 ] || [ -z "${MF_TEST_SHOW:-}" ] || tail -n 20 "$ROOT"/*/out
if [ "$fail" = 0 ]; then echo "all passed: $pass ok, 0 skipped"; else echo "pass=$pass fail=$fail"; exit 1; fi
