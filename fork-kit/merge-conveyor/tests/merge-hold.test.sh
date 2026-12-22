#!/bin/bash
# Tests for merge-hold-lib.sh: a fake gh first on PATH answers the fork-follow.yml runs query from files
# (follow_<status> = a count, follow_fail = API error, follow_garbage = nonsense). Nothing real is read or merged.
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
ROOT=$(mktemp -d "${TMPDIR:-/tmp}/merge-hold-test.XXXXXX"); trap 'rm -rf "${ROOT:?}"' EXIT
pass=0; fail=0
export MH_REPO=scuttletoby/t3code MH_WORKFLOW=fork-follow.yml   # the fork's config: repository, workflows.movesBase
setup(){
  T="$ROOT/$1"; mkdir -p "$T/bin" "$T/s"; export FAKE="$T/fake"; mkdir -p "$FAKE"; : >"$FAKE/calls.log"
  cat >"$T/bin/gh" <<'GH'
#!/bin/bash
echo "$*" >>"$FAKE/calls.log"; args=("$@")
flag(){ local i; for ((i = 0; i < ${#args[@]}; i++)); do [ "${args[i]}" = "$1" ] && { echo "${args[i+1]}"; return 0; }; done; return 1; }
case "$*" in
  "api repos/scuttletoby/t3code/actions/workflows/fork-follow.yml/runs?status="*)
    [ -e "$FAKE/follow_fail" ] && { echo "HTTP 502" >&2; exit 1; }
    [ -e "$FAKE/follow_garbage" ] && { echo "oops"; exit 0; }
    a="$*"; s=${a#*status=}; s=${s%%&*}; n=$(cat "$FAKE/follow_$s" 2>/dev/null || echo 0)
    jq -rn --argjson n "$n" "{total_count:\$n,workflow_runs:(if \$n>0 then [{id:46085595929}] else [] end)}|$(flag --jq)";;
  *) echo "unexpected gh $*" >&2; exit 1;;
esac
GH
  chmod +x "$T/bin/gh"; export PATH="$T/bin:$ORIG_PATH"
  cp "$HERE/merge-hold-lib.sh" "$T/s/"
}
check(){ if "${@:2}" >/dev/null 2>&1; then echo "ok   $1"; pass=$((pass+1)); else echo "FAIL $1"; fail=$((fail+1)); fi; }
has(){ grep -E -- "$2" <<<"$1" >/dev/null; }
nogrep(){ ! grep -q -- "$1" "$2"; }
held(){ ( MH_DIR="${MH_DIR-$T/s}"; . "$T/s/merge-hold-lib.sh"; merge_held ); }
ORIG_PATH=$PATH

echo "1. not held: fork-follow idle, no hold file"
setup free; r=$(held); rc=$?
check "merge_held returns 1, prints nothing" [ "$rc:$r" = "1:" ]
check "two API calls (in_progress, queued)" [ "$(wc -l <"$FAKE/calls.log")" = 2 ]

echo "2. fork-follow in_progress"
setup running; echo 1 >"$FAKE/follow_in_progress"; r=$(held); rc=$?
check "held (returns 0), the run named" [ "$rc:$r" = "0:fork-follow.yml run 46085595929 is in_progress (it moves the base branch)" ]
check "one API call (in_progress answered)" [ "$(wc -l <"$FAKE/calls.log")" = 1 ]

echo "3. fork-follow queued"
setup queued; echo 2 >"$FAKE/follow_queued"; r=$(held)
check "held on queued" has "$r" '^fork-follow.yml run 46085595929 is queued'

echo "4. API error: fail closed"
setup apierr; touch "$FAKE/follow_fail"; r=$(held); rc=$?
check "held (returns 0), the error said" [ "$rc:$r" = "0:fork-follow.yml runs not readable (gh api status=in_progress failed): holding to be safe" ]

echo "5. API answers nonsense: fail closed"
setup garbage; touch "$FAKE/follow_garbage"; r=$(held)
check "held on nonsense" has "$r" "^fork-follow.yml runs not readable \(status=in_progress answered 'oops'\)"

echo "5b. a setting missing: fail closed, nothing asked"
setup nosetting; r=$(MH_WORKFLOW= held); rc=$?
check "held (returns 0) without MH_WORKFLOW, no API call" [ "$rc:$r:$(wc -l <"$FAKE/calls.log")" = "0:MH_WORKFLOW runs not readable (gh api status=in_progress failed): holding to be safe:0" ]
r=$(MH_DIR= held); rc=$?
check "held (returns 0) without MH_DIR" [ "$rc:$r" = "0:MH_DIR not set (the hold file's folder): holding to be safe" ]

echo "6. hold file with a reason (by hand)"
setup file; printf 'owner: moving main by hand\nback at 10:00Z\n' >"$T/s/merge-hold"; r=$(held)
check "reason from the file, one line" [ "$r" = 'merge-hold file: owner: moving main by hand back at 10:00Z' ]
check "no API call when the file holds" [ "$(wc -l <"$FAKE/calls.log")" = 0 ]

echo "7. empty hold file (release-at-tip.sh before this change)"
setup empty; : >"$T/s/merge-hold"; r=$(held)
check "placeholder reason" [ "$r" = 'merge-hold file: (no reason written)' ]

echo "8. hold file removed: free again"
rm -f "$T/s/merge-hold"; r=$(held); rc=$?
check "merge_held returns 1" [ "$rc:$r" = "1:" ]

echo "9. merge_hold_wait (serial chain, mergeT.sh): waits while held, logs once, goes on when lifted; parked marker"
setup serial; echo 1 >"$FAKE/follow_in_progress"
( MH_DIR="$T/s" MH_SLEEP=0.2 MH_PARKED="$T/parked"; . "$T/s/merge-hold-lib.sh"; merge_hold_wait "test" >"$T/wait.out"; echo "rc=$?" >>"$T/wait.out" ) &
sleep 1; check "parked marker while waiting" [ -e "$T/parked" ]
check "still waiting (no rc yet)" nogrep '^rc=' "$T/wait.out"
rm -f "$FAKE/follow_in_progress"; wait
echo "  log: $(grep -E 'held \(test\)|hold lifted' "$T/s/conveyor.log" | tr '\n' '|')"
check "one held line for many checks" [ "$(grep -c 'held (test): fork-follow.yml run 46085595929 is in_progress' "$T/s/conveyor.log")" = 1 ]
check "hold lifted logged" has "$(tail -1 "$T/s/conveyor.log")" 'hold lifted \(test\)'
check "returns 0 (it waited)" has "$(cat "$T/wait.out")" '^rc=0$'
check "marker removed" [ ! -e "$T/parked" ]
r=$( MH_DIR="$T/s"; . "$T/s/merge-hold-lib.sh"; merge_hold_wait x; echo "rc=$?" )
check "not held: returns 1 at once" [ "$r" = rc=1 ]

if [ "$fail" = 0 ]; then echo "all passed: $pass ok, 0 skipped"; else echo "$pass passed, $fail failed"; exit 1; fi
