#!/usr/bin/env bash
# Tests for fork-run-alert.sh against a fake gh; nothing reaches GitHub.
#   bash .github/scripts/fork-run-alert.test.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

# The fake gh keeps the open issues in $STUB_STATE/issues.json (number, title, author as gh's JSON
# shows it; the bot is app/github-actions). `issue list` filters by --author as GitHub's list does
# (the bot is github-actions[bot] there), keeps the first --limit (default 30) and applies --jq.
# `api repos/O/R/issues?...` is the REST list: each issue with user.login (the bot is
# github-actions[bot]), filtered by creator=, one page of 100 unless --paginate, then --jq.
# list.fail / create.fail / close.fail make that call fail. Every call is logged to calls, each
# issue body to bodies.
. "$here/fork-test-gh.sh"
mkdir -p "$root/bin" "$root/state"
fork_test_gh "$root/bin" <<'GH'
set -uo pipefail
s="${STUB_STATE:?}"
echo "gh $*" >> "$s/calls"
case "$1 ${2:-}" in
  "issue list")
    [[ -e "$s/list.fail" ]] && exit 1
    author="" q="." limit=30
    while (( $# )); do
      case "$1" in --author) author="$2"; shift ;; --jq) q="$2"; shift ;; --limit) limit="$2"; shift ;; esac
      shift
    done
    [[ "$author" == "github-actions[bot]" ]] && author=app/github-actions
    jq -r --arg a "$author" --argjson l "$limit" "[.[] | select(\$a == \"\" or .author.login == \$a)][:\$l] | $q" "$s/issues.json" 2> /dev/null || true
    ;;
  "api "*)
    path="" q="." pages=1
    shift
    while (( $# )); do
      case "$1" in --jq) q="$2"; shift ;; --paginate) pages=1000 ;; repos/*) path="$1" ;; esac
      shift
    done
    # A run's jobs (jobs.json) and a check run's annotations (annotations-ID.json); runs.fail fails them.
    if [[ "$path" =~ ^repos/owner/repo/(actions/runs/[0-9]+/jobs|check-runs/([0-9]+)/annotations)\? ]]; then
      [[ -e "$s/runs.fail" ]] && exit 1
      f="$s/jobs.json"
      [[ -z "${BASH_REMATCH[2]}" ]] || f="$s/annotations-${BASH_REMATCH[2]}.json"
      jq -r "$q" "$f"
      exit
    fi
    [[ -e "$s/list.fail" ]] && exit 1
    [[ "$path" == repos/owner/repo/issues\?* && "$path" == *state=open* ]] || { echo "fake gh: unexpected api path $path" >&2; exit 97; }
    creator="$(sed -nE 's/.*[?&]creator=([^&]*).*/\1/p' <<< "$path" | sed 's/%5B/[/g; s/%5D/]/g')"
    [[ -e "$s/issues.json" ]] || echo '[]' > "$s/issues.json"
    jq -r --arg c "$creator" --argjson n "$((pages * 100))" \
      "[.[] | .user = {login: (if .author.login == \"app/github-actions\" then \"github-actions[bot]\" else .author.login end)}
        | select(\$c == \"\" or .user.login == \$c) | del(.author)][:\$n] | $q" "$s/issues.json" 2> /dev/null || true
    ;;
  "issue create")
    [[ -e "$s/create.fail" ]] && exit 1
    t="" prev=""
    for a in "$@"; do
      [[ "$prev" == --title ]] && t="$a"
      [[ "$prev" == --body-file ]] && cat "$a" >> "$s/bodies"
      prev="$a"
    done
    [[ -e "$s/issues.json" ]] || echo '[]' > "$s/issues.json"
    jq --arg t "$t" '. + [{number: (7 + ([.[] | select(.author.is_bot)] | length)), title: $t, author: {login: "app/github-actions", is_bot: true}}]' \
      "$s/issues.json" > "$s/issues.tmp" && mv "$s/issues.tmp" "$s/issues.json"
    echo "https://github.example.invalid/o/r/issues/7"
    ;;
  "issue comment")
    prev=""
    for a in "$@"; do [[ "$prev" == --body-file ]] && cat "$a" >> "$s/bodies"; prev="$a"; done
    ;;
  "issue edit") [[ ! -e "$s/edit.fail" ]] || { echo "could not add label: 'type:bug' not found" >&2; exit 1; } ;;
  "issue close")
    [[ -e "$s/close.fail" ]] && exit 1
    [[ ! -e "$s/close-$3.fail" ]] || exit 1
    jq --argjson n "$3" 'map(select(.number != $n))' "$s/issues.json" > "$s/issues.tmp" && mv "$s/issues.tmp" "$s/issues.json"
    ;;
  *) echo "fake gh: unexpected call: gh $*" >&2; exit 97 ;;
esac
GH

script="$here/fork-run-alert.sh"
export STUB_STATE="$root/state" GITHUB_REPOSITORY=owner/repo RUN_URL=https://github.example.invalid/o/r/actions/runs/1
unset GITHUB_STEP_SUMMARY GITHUB_RUN_ID
TITLE="Secret sweep failed"
fails=0

reset() { rm -rf "${root:?}/state"; mkdir -p "$root/state"; }
run() { # run RESULT [ARGS...]: as in a GitHub Actions run; sets rc and out
  local result="$1"
  shift
  set +e
  out="$(GITHUB_ACTIONS=true bash "$script" --title "$TITLE" --result "$result" "$@" 2>&1)"
  rc=$?
  set -e
}
stranger_issue() { # an open issue someone else opened, with the very same title
  jq -n --arg t "$TITLE" '[{number: 5, title: $t, author: {login: "stranger", is_bot: false}}]' > "$root/state/issues.json"
}
calls() { cat "$root/state/calls" 2> /dev/null || true; }
# The ok lines printed, for the end line: fork-ci-tests.cjs checks its count against them (#664).
oks=0
expect() { # expect LABEL 'CONDITION' (shell, evaluated)
  if eval "$2"; then
    oks=$((oks + 1))
    echo "ok   $1"
  else
    echo "FAIL $1 (rc=$rc)"
    printf '     %s\n' "$out"
    fails=$((fails + 1))
  fi
}
rc_is() { [[ "$rc" == "$1" ]]; }
says() { grep -qF -- "$1" <<< "$out"; }
called() { grep -qF -- "$1" <<< "$(calls)"; }
not_called() { ! grep -qF -- "$1" <<< "$(calls)"; }
issues() { jq length "$root/state/issues.json" 2> /dev/null || echo 0; }

reset; run failure --message "The daily secret sweep failed"
expect "a failed job opens an issue and stays red" \
  'rc_is 1 && called "gh issue create --repo owner/repo --title Secret sweep failed" && says "Opened https://github.example.invalid/o/r/issues/7"'
expect "the new issue gets its labels" \
  'called "gh issue edit https://github.example.invalid/o/r/issues/7 --repo owner/repo --add-label type:bug,size:small,area:ci" && ! says "Could not label it"'
expect "the issue says what failed, the result and the run" \
  'grep -qF "The daily secret sweep failed" "$root/state/bodies" && grep -qF "failure" "$root/state/bodies" && grep -qF "$RUN_URL" "$root/state/bodies"'
expect "it lists the bot's issues, every page, never through search" \
  'called "gh api --paginate repos/owner/repo/issues?state=open&creator=github-actions%5Bbot%5D" && not_called "search"'
# #1547: the comment carries why the run failed (its failed jobs' error annotations), so a broken
# step does not read like a finding; "Process completed" only where a job has nothing else.
jq -n '{jobs: [{id: 21, name: "Secret sweep / Secret scan", conclusion: "failure"},
  {id: 22, name: "Secret sweep / Secret scan tests", conclusion: "skipped"}, {id: 23, name: "Other", conclusion: "failure"}]}' > "$root/state/jobs.json"
jq -n '[{annotation_level: "warning", message: "a warning"}, {annotation_level: "failure", message: "Process completed with exit code 2."},
  {annotation_level: "failure", message: "Secret scan: gitleaks could not start (exit 126)\n@someone"}]' > "$root/state/annotations-21.json"
jq -n '[{annotation_level: "failure", message: "Process completed with exit code 1."}]' > "$root/state/annotations-23.json"
: > "$root/state/bodies"
GITHUB_RUN_ID=11 run failure
expect "a failure's comment says why: each failed job's errors, indented as code" \
  'rc_is 1 && grep -qxF "    Secret sweep / Secret scan:" "$root/state/bodies" && grep -qxF "      Secret scan: gitleaks could not start (exit 126) @someone" "$root/state/bodies" && grep -qxF "      Process completed with exit code 1." "$root/state/bodies" && [[ "$(grep -c "exit code 2\|a warning\|tests:" "$root/state/bodies")" -eq 0 ]]'
: > "$root/state/bodies"; touch "$root/state/runs.fail"
GITHUB_RUN_ID=11 run failure
expect "...and when the run's errors cannot be read, it says so and still comments" \
  'rc_is 1 && called "gh issue comment 7" && grep -qF "The errors of run 11 could not be read" "$root/state/bodies"'
rm -f "$root/state/runs.fail"
run failure
expect "a second failure comments on the open issue, never a second one" \
  'rc_is 1 && called "gh issue comment 7" && [[ "$(calls | grep -c "issue create")" -eq 1 ]] && [[ "$(issues)" -eq 1 ]]'
run success
expect "a success closes the issue" 'rc_is 0 && called "gh issue close 7" && [[ "$(issues)" -eq 0 ]]'
run success
expect "a success with no issue does nothing more" 'rc_is 0 && [[ "$(calls | grep -c "issue close")" -eq 1 ]]'
reset
jq -n '{jobs: [{id: 31, name: "Preflight", conclusion: "failure",
    steps: [{name: "Schema", conclusion: "failure"}]}, {id: 32, name: "Build", conclusion: "failure"}]}' > "$root/state/jobs.json"
for id in 31 32; do echo '[]' > "$root/state/annotations-$id.json"; done
GITHUB_RUN_ID=11 run failure --by-step
GITHUB_RUN_ID=12 run failure --by-step
expect "two release causes keep separate issues and a repeat updates each" \
  'rc_is 0 && [[ "$(issues)" == 2 ]] && called "Preflight / Schema" && called "issue comment 7" && called "issue comment 8"'
touch "$root/state/close-8.fail"
run success --by-step
expect "a partial close stays red and leaves the remaining alert" 'rc_is 1 && [[ "$(issues)" == 1 ]]'
rm -f "$root/state/close-8.fail"
run success --by-step
run success --by-step
expect "the next good release finishes the close and a repeat does nothing" \
  'rc_is 0 && [[ "$(issues)" == 0 ]] && [[ "$(calls | grep -c "issue close")" == 3 ]]'

reset; touch "$root/state/edit.fail"; run failure
expect "a repository without the labels still gets its one issue" \
  'rc_is 1 && [[ "$(issues)" -eq 1 ]] && says "Opened https://github.example.invalid/o/r/issues/7. Could not label it."'
for result in cancelled skipped ""; do
  reset; run "$result"
  expect "a job result '${result:-(empty)}' is a failure: an issue" 'rc_is 1 && called "issue create"'
done

reset; stranger_issue; run failure
expect "a stranger's issue with the same title is never commented on" \
  'rc_is 1 && not_called "issue comment 5" && called "issue create"'
run success
expect "a success closes its own issue and never the stranger's" \
  'rc_is 0 && called "issue close 7" && not_called "issue close 5" && [[ "$(issues)" -eq 1 ]]'
reset; stranger_issue; run success
expect "a success with only a stranger's issue closes nothing" 'rc_is 0 && not_called "issue close"'

# #239: more than 100 open issues of the bot before the alert's own: it is still found (the title
# filter applies to every page, not to the first 100), so no second alert issue is opened.
reset
jq -n --arg t "$TITLE" '[range(100; 230) | {number: ., title: "Another alert \(.)", author: {login: "app/github-actions"}}]
  + [{number: 7, title: $t, author: {login: "app/github-actions"}}]' > "$root/state/issues.json"
run failure
expect "the alert issue after 130 other bot issues gets the comment, never a duplicate" \
  'rc_is 1 && called "gh issue comment 7" && not_called "issue create"'
run success
expect "...and a success closes it" 'rc_is 0 && called "gh issue close 7"'
# An open pull request with the same title (the REST list holds pull requests too) is not the issue.
reset
jq -n --arg t "$TITLE" '[{number: 9, title: $t, author: {login: "app/github-actions"}, pull_request: {url: "x"}}]' > "$root/state/issues.json"
run failure
expect "a pull request with the alert's title is never commented on" 'rc_is 1 && not_called "comment 9" && called "issue create"'

reset; touch "$root/state/list.fail"; run success
expect "an issue list that fails fails the run, even on a success" 'rc_is 1 && says "Could not list the issues"'
reset; touch "$root/state/create.fail"; run failure
expect "an issue that cannot be opened: still red, and says so" 'rc_is 1 && says "Could not open an issue"'
reset; run failure; touch "$root/state/close.fail"; run success
expect "a close that fails fails the run with that reason" 'rc_is 1 && says "Could not close issue #7"'

reset
set +e
out="$(GITHUB_ACTIONS=true bash "$script" --title "$TITLE" 2>&1)"; rc=$?
set -e
expect "no --result: refused, nothing called" 'rc_is 2 && [[ -z "$(calls)" ]]'
set +e
out="$(GITHUB_ACTIONS=true GITHUB_REPOSITORY="" bash "$script" --title "$TITLE" --result failure 2>&1)"; rc=$?
set -e
expect "no repository: refused, nothing called" 'rc_is 2 && [[ -z "$(calls)" ]]'
set +e
out="$(env -u GITHUB_ACTIONS FORK_TEST_MODE= bash "$script" --title "$TITLE" --result failure 2>&1)"; rc=$?
set -e
expect "outside GitHub Actions and outside a test: the gh guard refuses before any call" 'rc_is 1 && [[ -z "$(calls)" ]]'

# #239: the gh guard missing next to the script (a sparse checkout that leaves it out): a clear
# refusal (exit 2) before any gh call, never a run without the guard.
reset
mkdir -p "$root/alone"
cp "$script" "$root/alone/fork-run-alert.sh"
set +e
out="$(GITHUB_ACTIONS=true bash "$root/alone/fork-run-alert.sh" --title "$TITLE" --result failure 2>&1)"; rc=$?
set -e
expect "no fork-gh-guard.sh beside it: refused with that reason, nothing called" \
  'rc_is 2 && says "fork-gh-guard.sh" && says "missing" && [[ -z "$(calls)" ]]'

if [[ $fails -gt 0 ]]; then
  echo "$fails failed"
  exit 1
fi
echo "all passed: $oks ok, 0 skipped"
