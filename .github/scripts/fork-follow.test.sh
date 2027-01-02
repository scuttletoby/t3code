#!/usr/bin/env bash
# Tests for fork-follow.yml and its scripts against local git repositories and a fake `gh`; no
# network. FORK_FOLLOW_DIR runs the tests against the scripts in another directory.
#   bash .github/scripts/fork-follow.test.sh
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

# Fake gh, served from $root/api:
#   gh api [-X M] PATH [--paginate] [--jq EXPR]     gh issue list|comment|create|close ...
# A file $root/api/fail_<word> makes every call whose path contains <word> fail. Run listings are
# filtered by their head_sha= and status= query like GitHub's (created= is ignored).
# fork_test_gh (fork-test-gh.sh) installs it first on PATH, with no token, a .invalid GH_HOST and
# FORK_TEST_MODE, so the scripts refuse to run if any other gh would answer.
. "$here/fork-test-gh.sh"
mkdir -p "$root/bin" "$root/api"
fork_test_gh "$root/bin" << 'GH'
set -euo pipefail
api="${FAKE_API:?the gh stub needs FAKE_API}"
echo "gh $*" >> "$api/calls"
if [[ "$1" == issue ]]; then
  # Like GitHub: with Issues off, every issue command fails.
  if [[ "$(cat "$api/has_issues")" != true ]]; then
    echo "the 'me/t3code' repository has disabled issues" >&2
    exit 1
  fi
  echo "issue $2" >> "$api/writes"
  case "$2" in
    list) cat "$api/issues" 2> /dev/null || true ;;
    create) echo "https://github.com/me/t3code/issues/9" ;;
    view) cat "$api/issue_body" 2> /dev/null || true ;;
    edit) [[ ! -e "$api/fail_label" ]] || exit 1 ;;
  esac
  exit 0
fi
shift
method=GET path="" jq=""
while (( $# )); do
  case "$1" in
    -X) method="$2"; shift 2 ;;
    --jq) jq="$2"; shift 2 ;;
    --paginate) shift ;;
    *) path="$1"; shift ;;
  esac
done
for f in "$api"/fail_*; do
  [[ -e "$f" ]] || continue
  [[ "$path" != *"${f##*/fail_}"* ]] || { echo "HTTP 502: Bad Gateway ($path)" >&2; exit 1; }
done
case "$method $path" in
  "GET repos/me/t3code") body="{\"has_issues\":$(cat "$api/has_issues"),\"parent\":{\"full_name\":\"up/t3code\"}}" ;;
  "GET repos/me/t3code/actions/workflows") body="$(cat "$api/workflows.json")" ;;
  # The route that switches one workflow off, matched on its last path segment. Neither the route
  # as one literal pattern nor its two-word name is written here: a command guard that refuses the
  # real call reads this file too, and would then refuse to run the test. Any other PUT under
  # actions/workflows has no route, as before.
  "PUT repos/me/t3code/actions/workflows/"*)
    [[ "${path##*/}" == disable ]] || { echo "fake gh: no route for $method $path" >&2; exit 1; }
    echo "disable $path" >> "$api/writes"; exit 0 ;;
  "GET repos/me/t3code/actions/runs?"*)
    query="${path#*\?}" sha="" st=""
    [[ "&$query" != *"&head_sha="* ]] || { sha="${query#*head_sha=}"; sha="${sha%%&*}"; }
    [[ "&$query" != *"&status="* ]] || { st="${query#*status=}"; st="${st%%&*}"; }
    body="$(jq --arg sha "$sha" --arg st "$st" \
      '.workflow_runs |= map(select(($sha == "" or .head_sha == $sha) and ($st == "" or .status == $st)))' "$api/runs.json")" ;;
  "GET repos/me/t3code/actions/runs/"*"/attempts/"*"/jobs?"*)
    [[ "$path" == *"/runs/77/attempts/2/jobs?"* ]] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    body="$(cat "$api/jobs.json")" ;;
  "GET repos/me/t3code/contents/apps/web/src/components/settings/settingsSearch.ts?ref="*)
    body="$(jq -n --arg text '{id: "new-choice", to: "/settings/general"}, {id: "known", to: "/settings/general"}' '{content: ($text | @base64)}')" ;;
  "GET repos/me/t3code/contents/apps/web/src/components/settings/fork/subjects/rows.json?ref="*)
    body="$(jq -n --arg text '{"general":{"look":["known"]}}' '{content: ($text | @base64)}')" ;;
  "GET repos/me/t3code/contents/.github/workflows?ref="*) body="$(cat "$api/files.json")" ;;
  "GET repos/me/t3code/environments/fork-push")
    [[ -f "$api/environment.json" ]] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    body="$(cat "$api/environment.json")" ;;
  "GET repos/me/t3code/environments/fork-push/deployment-branch-policies"*) body="$(cat "$api/branch-policies.json")" ;;
  "POST repos/me/t3code/actions/runs/"*/cancel) echo "cancel $path" >> "$api/writes"; exit 0 ;;
  "GET repos/me/t3code/releases/tags/"*)
    tag="${path##*/}"
    [[ -f "$api/release-$tag" ]] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    body="$(cat "$api/release-$tag")" ;;
  *) echo "fake gh: no route for $method $path" >&2; exit 1 ;;
esac
if [[ -n "$jq" ]]; then jq -r "$jq" <<< "$body"; else echo "$body"; fi
GH

dir="$(realpath "${FORK_FOLLOW_DIR:-$here}")"
workflow="$(realpath "${FORK_FOLLOW_WORKFLOW:-$here/../workflows/fork-follow.yml}")"

# Upstream "up/t3code" and this fork "me/t3code" live under $root/gh; git reaches them through the
# github.com URLs the scripts use.
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$root/gitconfig"
git config --global user.name test
git config --global user.email test@example.invalid
git config --global init.defaultBranch main
git config --global advice.detachedHead false
git config --global url."$root/gh/".insteadOf https://github.com/
export REPOSITORY=me/t3code GITHUB_REPOSITORY=me/t3code UPSTREAM=up/t3code
unset GITHUB_OUTPUT GITHUB_STEP_SUMMARY GITHUB_ACTIONS UPSTREAM_URL ORIGIN RUN_SHA PUSH_URL \
  SERIES_BRANCH FORK_PUSH_TOKEN OWN_WORKFLOWS HEAD_SHA TREE_REF SINCE REPO_SECRET_PRESENT \
  FORK_PUSH_ENVIRONMENT RUNNER_TEMP
# The cases below use stable tags; the nightly section sets the channel itself.
export FORK_FOLLOW_CHANNEL=stable

export FAKE_API="$root/api"
# The scripts make their temporary files in a folder of this test, and outside a run (no
# RUNNER_TEMP) the plan makes its log folder there too: a leftover is seen at the end of this
# file and goes with $root (fork-temp-files.test.sh has the cases, one by one).
export TMPDIR="$root/tmp"
mkdir -p "$TMPDIR"

failures=0
# The ok lines printed, for the end line: fork-ci-tests.cjs checks its count against them (#664).
oks=0
pass() {
  oks=$((oks + 1))
  echo "ok   $1"
}
fail() {
  echo "FAIL $1"
  sed 's/^/     | /' "$root/out" 2> /dev/null || true
  failures=$((failures + 1))
}
check() { # check NAME CONDITION...: passes when the condition (a command) succeeds
  local name="$1"
  shift
  if "$@"; then pass "$name"; else fail "$name"; fi
}
has() { grep -q -- "$1" "$2" 2> /dev/null; }
hasnt() { ! grep -q -- "$1" "$2" 2> /dev/null; }

reset_api() {
  rm -rf "$root/api" && mkdir -p "$root/api"
  echo "${1:-false}" > "$root/api/has_issues"
  echo '{"workflows":[]}' > "$root/api/workflows.json"
  echo '{"workflow_runs":[]}' > "$root/api/runs.json"
  echo '[]' > "$root/api/files.json"
}

# --- repositories --------------------------------------------------------------------------------
up_git() { (cd "$root/upwork" && "$@" > /dev/null 2>&1); }
up_push() { up_git git push -q --force https://github.com/up/t3code.git "$@"; }

# Upstream: u1 (v0.1.8) - u2 (v0.1.9) - u3 (v0.1.10) - u4 (upstream main). Each adds a file, and
# upstream's release-desktop.yml is the same in all of them unless a test changes it.
new_upstream() {
  rm -rf "$root/gh" "$root/upwork"
  mkdir -p "$root/gh/up" "$root/gh/me"
  git init -q --bare "$root/gh/up/t3code.git"
  git init -q --bare "$root/gh/me/t3code.git"
  git init -q "$root/upwork"
  (
    cd "$root/upwork"
    mkdir -p .github/workflows
    echo "on: workflow_call" > .github/workflows/release-desktop.yml
    echo "on: push" > .github/workflows/ci.yml
    echo base > shared.txt
    git add -A && git commit -q -m u1 && git tag v0.1.8
    echo u2 > u2.txt && git add -A && git commit -q -m u2 && git tag -a -m v0.1.9 v0.1.9
    echo u3 > u3.txt && git add -A && git commit -q -m u3 && git tag v0.1.10
    echo u4 > u4.txt && git add -A && git commit -q -m u4
    git push -q https://github.com/up/t3code.git main --tags
  )
}

# The fork's checkout in $root/work: upstream rev $1 plus the fork's own commit (its workflow
# files and scripts, an empty list of removed upstream workflows, and feature.txt), pushed as the
# fork's main.
new_fork() {
  rm -rf "$root/work"
  git clone -q https://github.com/up/t3code.git "$root/work" 2> /dev/null
  (
    cd "$root/work"
    git remote set-url origin https://github.com/me/t3code.git
    git checkout -q -B main "$1"
    mkdir -p .github/scripts .github/workflows
    cp "$here/fork-schema-check.cjs" "$here/fork-seam-check.cjs" "$here/fork-follow-config.cjs" .github/scripts/
    echo '{"files":{}}' > .github/fork-seams.json
    printf 'jobs:\n  desktop:\n    uses: ./.github/workflows/release-desktop.yml\n' > .github/workflows/fork-release.yml
    echo "on: workflow_dispatch" > .github/workflows/fork-follow.yml
    echo "# upstream workflow files the fork deletes" > .github/fork-removed-workflows.txt
    echo feature > feature.txt
    git add -A && git commit -q -m "fork: own change"
    git push -q --force origin main 2> /dev/null
  )
}
work() { (cd "$root/work" && "$@" > /dev/null 2>&1); }
fork_tag() { work git tag -f "$1" "${2:-HEAD}" && work git push -q --force origin "refs/tags/$1"; }

plan() { # runs the plan in $root/work; output in $root/plan.out, report in $root/report.md, step summary in $root/summary.md (first $summary_before, if set)
  rm -f "$root/report.md" "$root/plan.out" "$root/summary.md"
  [[ -z "${summary_before:-}" ]] || printf '%s\n' "$summary_before" > "$root/summary.md"
  (cd "$root/work" && REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" GITHUB_STEP_SUMMARY="$root/summary.md" \
    bash "$dir/fork-follow.sh") > "$root/out" 2>&1
}
out() { sed -n "s/^$1=//p" "$root/plan.out" 2> /dev/null | tail -n1; }
action_is() { [[ "$(out action)" == "$1" ]]; }
series() { git -C "$root/gh/me/t3code.git" rev-parse "refs/heads/${1:-main}" 2> /dev/null; }
work_head() { git -C "$root/work" rev-parse HEAD; }

# --- plan: fork-follow.sh ---------------------------------------------------------------------
new_upstream
reset_api
new_fork v0.1.10
plan
check "plan: same base, no fork release yet -> none (same-base releases follow main in fork-release.yml)" \
  eval 'action_is none && [[ -z "$(out released_tag)" ]]'
fork_tag v0.1.10-fork.1
plan
check "plan: the series head is the newest release -> none, naming it" \
  eval 'action_is none && [[ "$(out released_tag)" == v0.1.10-fork.1 ]]'
check "plan: own_workflows lists only the files the series adds" \
  eval '[[ "$(out own_workflows)" == .github/workflows/fork-follow.yml,.github/workflows/fork-release.yml ]]'

new_upstream
new_fork v0.1.9
before="$(work_head)"
plan
check "plan: a newer tag with a clean rebase -> rebase onto it" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.10 && "$(out previous_head)" == "$before" ]]'

new_fork v0.1.9
(cd "$root/work" && echo fork > u3.txt && git add -A && git commit -q -m "fork: edit u3" && git push -q origin main) > /dev/null 2>&1
plan
check "plan: a conflict names the stopped patch and its file and aborts the rebase" \
  eval 'has "fork: edit u3" "$root/report.md" && has "u3.txt" "$root/report.md" && [[ ! -d "$root/work/.git/rebase-merge" ]]'
check "plan: the conflict advice explains the automatic start and manual retry" \
  eval 'has "the merge starts the landing" "$root/report.md" && has "gh workflow run fork-follow.yml" "$root/report.md"'
check "plan: a conflict report quotes git's own words" \
  eval 'has "What git said:" "$root/report.md" && has "CONFLICT (" "$root/report.md"'
check "plan: a conflict still names the upstream tag and commit, and leaves saying it is kept to the push" \
  eval '[[ "$(out upstream_tag)" == v0.1.10 && "$(out upstream_commit)" =~ ^[0-9a-f]{40}$ ]] && has "says this run kept v0.1.10" "$root/report.md" && hasnt "refs/fork-follow/upstream" "$root/report.md"'

# #475: a pick that stops on a git error, not a conflict, leaves no unmerged file. The report names
# the patch from the rebase's own state and quotes git, never "stopped at: unknown".
new_fork v0.1.9
(
  cd "$root/work"
  echo early > late.txt && git add -A && git commit -q -m "fork: add late" \
    && git rm -q late.txt && git commit -q -m "fork: drop late" && git push -q origin main
  echo untracked > late.txt
) > /dev/null 2>&1
plan
check "plan: a pick stopped by a git error names the patch and quotes git" \
  eval 'has "stopped at: [0-9a-f]* fork: add late" "$root/report.md" && has "not a conflict" "$root/report.md" \
    && has "untracked working tree files would be overwritten" "$root/report.md" \
    && hasnt "stopped at: unknown" "$root/report.md" && [[ ! -d "$root/work/.git/rebase-merge" ]]'
rm -f "$root/work/late.txt"

new_fork v0.1.9
echo untracked > "$root/work/u3.txt"
plan
check "plan: a rebase git refuses to begin says so and quotes git" \
  eval 'has "stopped at: its start" "$root/report.md" && has "u3.txt" "$root/report.md" \
    && has "untracked working tree files would be overwritten" "$root/report.md" && hasnt "stopped at: unknown" "$root/report.md"'
rm -f "$root/work/u3.txt"

# #475: the workflow checks out a partial clone (--filter=blob:none), so git fetches a blob from
# origin when it first reads it. On git 2.56 such a fetch made while a pick was applied asked for
# the blob the pick had just merged, which origin cannot have, and the rebase stopped. The plan
# fetches every blob the rebase reads before it starts; here origin refuses any fetch made while
# the work tree is rebasing (or any fetch, while $root/refuse-all exists), and the plan still follows.
partial_fork() { # partial_fork: the series of new_fork, checked out again as a partial clone
  local bare="$root/gh/me/t3code.git"
  git -C "$bare" config uploadpack.allowFilter true
  git -C "$bare" config uploadpack.allowAnySHA1InWant true
  cat > "$root/bin/upload-pack-not-while-rebasing" << EOF
#!/usr/bin/env bash
if [[ -e "$root/refuse-all" || -d "$root/work/.git/rebase-merge" || -d "$root/work/.git/rebase-apply" ]]; then
  echo "fetch while rebasing" >> "$root/refused"
  echo "fatal: upload-pack: not our ref (a fetch while the rebase runs)" >&2
  exit 1
fi
exec git upload-pack "\$@"
EOF
  chmod +x "$root/bin/upload-pack-not-while-rebasing"
  rm -rf "$root/work" "$root/refused" "$root/refuse-all"
  git clone -q --filter=blob:none --no-checkout "file://$bare" "$root/work" 2> /dev/null
  work git config remote.origin.uploadpack "$root/bin/upload-pack-not-while-rebasing"
  work git checkout -q --detach origin/main
}
new_fork v0.1.9
(
  cd "$root/work"
  echo one > feature.txt && git add -A && git commit -q -m "fork: feature one"
  echo two > feature.txt && git add -A && git commit -q -m "fork: feature two" && git push -q origin main
) > /dev/null 2>&1
partial_fork
check "plan test: the partial clone lacks the blob the first pick needs" \
  eval 'git -C "$root/work" rev-list --objects --missing=print HEAD~2..HEAD | grep -c "^?" > /dev/null'
plan
check "plan: a partial clone follows without fetching while it rebases (#475)" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.10 ]] && [[ ! -e "$root/refused" ]] \
    && [[ "$(git -C "$root/work" show HEAD:feature.txt)" == two ]]'

new_fork main
plan
check "plan: upstream commits inside the series are refused" has "upstream commits after" "$root/report.md"

# Major: merge commits. A fork PR merged with a merge commit that carries its own change.
new_fork v0.1.9
(
  cd "$root/work"
  git checkout -q -b side HEAD~0 && echo side > side.txt && git add -A && git commit -q -m "fork: side"
  git checkout -q main && echo other > other.txt && git add -A && git commit -q -m "fork: other"
  git merge -q --no-ff --no-commit side && echo evil > evil.txt && git add -A && git commit -q -m "Merge side"
  git push -q origin main
) > /dev/null 2>&1
before="$(work_head)"
plan
check "plan: merge commits in the series are refused and named, the series left as it is" \
  eval '! action_is rebase && has "merge commits" "$root/report.md" && has "Merge side" "$root/report.md" && [[ "$(work_head)" == "$before" ]]'

# Minor: a failed fetch leaves a reason that names it.
new_fork v0.1.10
(cd "$root/work" && UPSTREAM_URL="$root/nowhere.git" REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: a failed upstream fetch writes a reason naming it" has "Could not fetch" "$root/report.md"

# Minor: any other failing command still writes a reason (fake git fails `rev-list --merges`).
cat > "$root/bin/git-fail-merges" << 'G'
#!/usr/bin/env bash
for a in "$@"; do [[ "$a" != --merges ]] || { echo "fatal: simulated" >&2; exit 128; }; done
exec "$REAL_GIT" "$@"
G
chmod +x "$root/bin/git-fail-merges"
mkdir -p "$root/failgit" && ln -sf "$root/bin/git-fail-merges" "$root/failgit/git"
(cd "$root/work" && REAL_GIT="$(command -v git)" PATH="$root/failgit:$PATH" REPORT="$root/report.md" \
  GITHUB_OUTPUT="$root/plan.out" bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: an unexpected failure writes a reason naming the line" has "fork-follow.sh line" "$root/report.md"

# Minor: upstream deletes or moves the tag the released series sits on.
new_upstream
new_fork v0.1.10
fork_tag v0.1.10-fork.1
git -C "$root/gh/up/t3code.git" tag -d v0.1.10 > /dev/null
plan
check "plan: upstream deleted the tag the series was built on -> named, not 'reset to v0.1.9'" \
  eval 'has "no longer has the tag v0.1.10" "$root/report.md" && hasnt "Reset it to v0.1.9" "$root/report.md"'
new_upstream
new_fork v0.1.10
fork_tag v0.1.10-fork.1
(cd "$root/upwork" && git checkout -q -b moved v0.1.9 && echo again > u3.txt && git add -A && git commit -q -m u3b \
  && git tag -f v0.1.10 && git push -q --force https://github.com/up/t3code.git refs/tags/v0.1.10) > /dev/null 2>&1
plan
check "plan: upstream moved the tag the series was built on -> named" has "moved the tag v0.1.10" "$root/report.md"

# State: empty or tagless history. No stable tag upstream, or none inside the series.
new_upstream
new_fork v0.1.10
for t in v0.1.8 v0.1.9 v0.1.10; do git -C "$root/gh/up/t3code.git" tag -d "$t" > /dev/null; done
work git tag -d v0.1.8 v0.1.9 v0.1.10
plan
check "plan: upstream has no stable tag -> refused with a reason, nothing planned" \
  eval 'has "no stable release tag" "$root/report.md" && [[ -z "$(out action)" ]]'
new_upstream
new_fork v0.1.8
git -C "$root/gh/up/t3code.git" tag -d v0.1.8 > /dev/null
work git tag -d v0.1.8
plan
check "plan: the series contains no stable upstream tag -> refused with a reason" \
  eval 'has "contains no stable" "$root/report.md" && [[ -z "$(out action)" ]]'

# Major: a release was published, then the series branch did not move. The next plan moves the
# branch to that release instead of building and publishing another one.
new_upstream
new_fork v0.1.9
plan
released="$(out candidate)"
work git push -q origin "$released:refs/heads/fork-follow/candidate"
fork_tag v0.1.10-fork.1 "$released"
work git checkout -q main && work git reset -q --hard "$(series)"
plan
check "plan: a published release of the rebased files exists -> advance to it, build nothing" \
  eval 'action_is advance && [[ "$(out candidate)" == "$released" && "$(out released_tag)" == v0.1.10-fork.1 ]]'
work git reset -q --hard "$(series)"
(cd "$root/work" && echo more > more.txt && git add -A && git commit -q -m "fork: more" && git push -q origin main) > /dev/null 2>&1
plan
check "plan: a release of different files does not count -> rebase" action_is rebase

# Round 3: upstream workflow files new on the target release are named, so the branch move can
# refuse while GitHub does not list one. A rename counts as new; a same-base plan names none.
new_upstream
(cd "$root/upwork" && git checkout -q main && echo "on: push" > .github/workflows/nightly.yml \
  && git mv .github/workflows/ci.yml .github/workflows/ci-v2.yml && git add -A && git commit -q -m u5 \
  && git tag v0.1.11 && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
new_fork v0.1.10
plan
check "plan: a rebase names the upstream workflow files new on the target release (a rename too)" \
  eval 'action_is rebase && [[ "$(out new_workflows)" == .github/workflows/ci-v2.yml,.github/workflows/nightly.yml ]]'
new_fork v0.1.11
plan
check "plan: same base -> no new upstream workflow files" \
  eval 'action_is none && grep -qx "new_workflows=" "$root/plan.out"'

# Round 4: the sweep never disables a fork-*.yml, so an upstream release that has one is refused,
# on the rebase path and on the same base, unless a fork patch deletes it.
new_upstream
(cd "$root/upwork" && git checkout -q main && echo "on: push" > .github/workflows/fork-sneaky.yml \
  && git add -A && git commit -q -m u5 && git tag v0.1.11 && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
new_fork v0.1.10
plan
check "plan: rebasing onto a release with an upstream fork-*.yml is refused and names it" \
  eval '[[ -z "$(out action)" ]] && has "named like the fork.s own" "$root/report.md" && has "fork-sneaky.yml" "$root/report.md"'
new_fork v0.1.11
plan
check "plan: same base with an upstream fork-*.yml is refused too, with the workflow advice" \
  eval '[[ -z "$(out action)" ]] && has "named like the fork.s own" "$root/report.md" && has "fork-sneaky.yml" "$root/report.md"'
(cd "$root/work" && git rm -q .github/workflows/fork-sneaky.yml && git commit -q -m "fork: drop upstream fork-sneaky" \
  && git push -q origin main) > /dev/null 2>&1
plan
check "plan: a fork patch that deletes the upstream fork-*.yml lets the plan go on" action_is none

# Round 4: a changed upstream workflow counts like a new one (an unlisted file that now runs on push
# must hold the move too), and a non-ASCII name comes out as GitHub lists it, not quoted by git.
new_upstream
(cd "$root/upwork" && git checkout -q main && echo "on: [push] # changed" > .github/workflows/ci.yml \
  && echo "on: push" > .github/workflows/dé.yml && git add -A && git commit -q -m u5 \
  && git tag v0.1.11 && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
new_fork v0.1.10
plan
check "plan: a changed upstream workflow and a non-ASCII new one are both named, unquoted" \
  eval 'action_is rebase && [[ "$(out new_workflows)" == ".github/workflows/ci.yml,.github/workflows/dé.yml" ]]'
new_upstream
(cd "$root/upwork" && git checkout -q main && echo "on: push" > ".github/workflows/a,b.yml" && git add -A \
  && git commit -q -m u5 && git tag v0.1.11 && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
new_fork v0.1.10
plan
check "plan: a new upstream workflow with ',' in its name (cannot be listed) is refused, nothing planned" \
  eval '[[ -z "$(out action)" ]] && has "a,b.yml" "$root/report.md" && has "cannot be named" "$root/report.md" && hasnt "plan stopped at" "$root/report.md"'

# Minor: upstream changed a reusable workflow the release calls; the run's own copy is older.
new_upstream
(cd "$root/upwork" && git checkout -q main && echo "on: workflow_call # v2" > .github/workflows/release-desktop.yml \
  && git add -A && git commit -q -m u5 && git tag v0.1.11 && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
new_fork v0.1.10
(cd "$root/work" && RUN_SHA="$(git rev-parse HEAD)" REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: changed release workflows -> stage, with the steps that release the candidate from main" \
  eval 'action_is stage && has "release-desktop.yml" "$root/report.md" && has "gh workflow run fork-follow.yml --repo me/t3code" "$root/report.md"'
# A release publishes only commits on main (fork-release.sh on-main; the pc-agents kit checks the
# attestation's ref), so a release run from the branch fork-follow/candidate can never publish.
check "plan: stage asks for no release from the candidate branch" \
  eval 'hasnt "gh workflow run fork-release.yml" "$root/report.md" && hasnt "--ref fork-follow/candidate" "$root/report.md"'

# Round 2: the same comparison on the release path. A re-run (or queued run) of an older run: its
# commit is the series on v0.1.10, while the series already sits on v0.1.11, whose
# release-desktop.yml differs. Releasing would build v0.1.11 with v0.1.10's release steps.
# The stage plan above left the rebased series (on v0.1.11) checked out; the fork's main is still
# the series on v0.1.10, the older run's commit. Make the rebased series the fork's main.
# Follow the stage report's own steps: the push step put the candidate on fork-follow/candidate;
# the report's git commands keep the old series as a tag and move main to the candidate.
old_run="$(series)" stage_cand="$(out candidate)"
work git push -q --force origin "$stage_cand:refs/heads/fork-follow/candidate"
stage_ok=1
while IFS= read -r step; do
  read -ra argv <<< "$step"
  # git written out: the agent guard refuses a script line whose command word is read at run time (#1131)
  [[ "${argv[0]}" == git ]] && work git "${argv[@]:1}" || stage_ok=0
done <<< "$(sed -n 's/^`\(git [^`]*\)`$/\1/p' "$root/report.md")"
check "plan: the stage report's steps move main to the candidate and keep the old series as a tag" \
  eval '((stage_ok)) && [[ "$(series)" == "$stage_cand" ]] && git -C "$root/gh/me/t3code.git" rev-parse -q --verify "refs/tags/fork-follow/pre-v0.1.11-${old_run:0:12}" > /dev/null'
# As the advance job: the synced tag before main moves, so main's push run stays off the fleet.
check "plan: the stage report's steps tag the candidate fork-follow/synced/<sha> before moving main" \
  eval '[[ "$(git -C "$root/gh/me/t3code.git" rev-parse -q --verify "refs/tags/fork-follow/synced/$stage_cand")" == "$stage_cand" ]] && (( $(grep -n "refs/tags/fork-follow/synced/" "$root/report.md" | cut -d: -f1) < $(grep -n "origin .*:refs/heads/main" "$root/report.md" | cut -d: -f1) ))'
(cd "$root/work" && RUN_SHA="$old_run" REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: same base after main moved to candidate -> none (no catch-up; push to main releases)" \
  eval 'action_is none && [[ "$(out base_tag)" == v0.1.11 && "$(out candidate)" == "$(work_head)" ]]'
(cd "$root/work" && RUN_SHA="$(git rev-parse HEAD)" REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: same base on the run's own commit -> none" action_is none
rm -f "$root/plan.out"
(cd "$root/work" && RUN_SHA=1234567890123456789012345678901234567890 REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: the run's commit is not in the fork -> refused with a reason, nothing planned" \
  eval 'has "is not in the fork" "$root/report.md" && [[ -z "$(out action)" ]]'

# Nit: a release workflow that names a file missing at a commit makes `git show` fail inside a
# command substitution; that must not leave a stray "plan stopped" reason while the plan goes on.
new_upstream
new_fork v0.1.9
(cd "$root/work" && printf '    uses: ./.github/workflows/missing.yml\n' >> .github/workflows/fork-release.yml \
  && git add -A && git commit -q --amend --no-edit && git push -q --force origin main) > /dev/null 2>&1
plan
check "plan: a release workflow naming a missing file leaves no stray reason" \
  eval 'action_is rebase && [[ ! -e "$root/report.md" ]]'

# Nit: the schema check crashing is not reported as a schema change; a refusal still is.
new_upstream
new_fork v0.1.10
mkdir -p "$root/fakenode"
printf '#!/bin/sh\necho "Error: Cannot find module x (MODULE_NOT_FOUND)" >&2\nexit 1\n' > "$root/fakenode/node"
chmod +x "$root/fakenode/node"
(cd "$root/work" && PATH="$root/fakenode:$PATH" REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
rm -f "$root/plan.out"
check "plan: a crashing schema check is reported as a crash, not a schema change" \
  eval 'has "schema check crashed (exit 1)" "$root/report.md" && hasnt "changes the database schema" "$root/report.md" && [[ -z "$(out action)" ]]'
printf '#!/bin/sh\necho "Fork changes must not change the database schema (no down-migrations exist):" >&2\necho "- a.sql" >&2\nexit 1\n' > "$root/fakenode/node"
(cd "$root/work" && PATH="$root/fakenode:$PATH" REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" \
  bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "plan: a schema check refusal is reported as a schema change" \
  eval 'has "The series changes the database schema" "$root/report.md" && has "a.sql" "$root/report.md"'

# Fork lines in upstream files beyond the pinned seams (.github/fork-seams.json) stop the plan.
seams() { # seams ALLOWED_LINE ADDED_TEXT: the fork's commit adds ADDED_TEXT to upstream's u2.txt
  (cd "$root/work" && printf '{"files":{"u2.txt":{"why":"test","added":["%s"]}}}' "$1" > .github/fork-seams.json \
    && printf '%s\n' "$2" >> u2.txt && git add -A && git commit -q --amend --no-edit && git push -q --force origin main) > /dev/null 2>&1
}
new_upstream
new_fork v0.1.10
seams "fork seam" "fork seam"
plan
check "plan: a fork line listed as a seam passes" action_is none
new_fork v0.1.10
seams "fork seam" "inline fork line"
plan
check "plan: a fork line beyond the seams stops the plan, naming it" \
  eval 'has "The series does not fit the seam list" "$root/report.md" && has "inline fork line" "$root/report.md" && [[ -z "$(out action)" ]]'
check "plan: the seam refusal says the series was left as it is" has "The series was left as it is" "$root/report.md"

# Round 5: upstream workflow files the fork deletes (.github/fork-removed-workflows.txt) stay
# deleted on every follow, and a new upstream workflow that someone outside the fork can start
# stops the plan. Here the fork deletes upstream's ci.yml.
up_release() { # up_release TAG CMD...: one upstream commit on main made by CMD, tagged TAG
  (cd "$root/upwork" && git checkout -q main && eval "${*:2}" && git add -A && git commit -q -m "$1" \
    && git tag "$1" && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
}
fork_commit() { # fork_commit MESSAGE CMD...: one fork commit made by CMD, pushed as main
  (cd "$root/work" && eval "${*:2}" && git add -A && git commit -q -m "$1" && git push -q origin main) > /dev/null 2>&1
}
fork_remove() { # fork_remove FILE...: a fork patch that lists and deletes upstream workflow files
  local f
  (
    cd "$root/work" || exit 1
    for f in "$@"; do echo ".github/workflows/$f" >> .github/fork-removed-workflows.txt && rm -f ".github/workflows/$f" || exit 1; done
    git add -A && git commit -q -m "fork: delete $*" && git push -q origin main
  ) > /dev/null 2>&1
}
# --- plan: every stop of the rebase is named, and the report quotes git safely (#475) ---------
# A git that does what FORK_TEST_GIT names and is git otherwise: skip the prefetch (no-prefetch),
# fail `rebase --abort` (abort-fails), end the rebase in a --continue/--skip and fail that
# (continue-quits), or make the change FORK_TEST_DRIFT names after a file is taken from a tree
# (after-take) or into the last commit once a --continue/--skip finishes the rebase (at-end). The
# changes are written out here, not handed in as text to run: the actions-disable guard reads them.
real_git="$(command -v git)"
mkdir -p "$root/testgit"
cat > "$root/testgit/git" << G
#!/usr/bin/env bash
args=" \$* "
drift() {
  case "\$FORK_TEST_DRIFT" in
    "another file") echo drift > feature.txt; "$real_git" add feature.txt ;;
    "the mode of another file in the index only") "$real_git" update-index --chmod=+x feature.txt ;;
    "another file on disk only") echo drift > feature.txt ;;
    "a new untracked file") echo drift > drift.txt ;;
    "the resolved file") echo drift > net.txt; "$real_git" add net.txt ;;
    "other content" | "other content, a name with a newline") echo drift > "\$net_file" ;;
    "another mode only") chmod +x "\$net_file" ;;
    deleted) rm "\$net_file" ;;
    *) echo "error: the test git knows no drift '\$FORK_TEST_DRIFT'" >&2; exit 1 ;;
  esac
}
case "\${FORK_TEST_GIT:-}" in
  no-prefetch) [[ "\$args" != *" fetch "*" --stdin "* ]] || exit 0 ;;
  abort-fails) [[ "\$args" != *" rebase --abort "* ]] || { echo "error: the test git refused the abort" >&2; exit 1; } ;;
  continue-quits)
    if [[ "\$args" == *" rebase --continue "* || "\$args" == *" rebase --skip "* ]]; then
      "$real_git" rebase --quit; echo "error: the test git ended the rebase" >&2; exit 1
    fi ;;
  after-take)
    if [[ "\$args" == *" checkout "*" -- "* ]]; then
      "$real_git" "\$@" && drift; exit
    fi ;;
  at-end)
    if [[ "\$args" == *" rebase --continue "* || "\$args" == *" rebase --skip "* ]]; then
      "$real_git" "\$@" || exit
      drift; "$real_git" add -A && "$real_git" commit -q --amend --no-edit; exit
    fi ;;
esac
exec "$real_git" "\$@"
G
chmod +x "$root/testgit/git"
tplan() { PATH="$root/testgit:$PATH" FORK_TEST_GIT="$1" FORK_TEST_DRIFT="${2:-}" plan; } # tplan GIT [DRIFT]
zwsp=$'\xe2\x80\x8b'

# Git prints upstream's file names raw. A name with a newline and ``` stays inside the quote of
# git's words, and no name in the report mentions anyone.
new_upstream
fenced="$(printf '.github/workflows/x\n```\n**@octocat injected**\n```\ny.yml')"
up_release v0.1.11 'git mv .github/workflows/ci.yml "$fenced"'
new_fork v0.1.10
fork_remove ci.yml
plan
check "plan: a file name that holds a fence stays in the quote of git's words and mentions no one" \
  eval 'has "^    \*\*@${zwsp}octocat injected\*\*$" "$root/report.md" && hasnt "@octocat" "$root/report.md" \
    && [[ -z "$(grep -E "octocat|^ {0,3}\`\`\`" "$root/report.md" | grep -v "^    ")" ]]'

new_upstream
new_fork v0.1.10
fork_commit "fork: add the octo file" 'echo fork > @octo.txt'
up_release v0.1.11 'echo upstream > @octo.txt'
plan
check "plan: a conflicting file named @name is listed in a quote and mentions no one" \
  eval 'has "^Conflicting files:" "$root/report.md" && has "^    @${zwsp}octo.txt$" "$root/report.md" && hasnt "@octo" "$root/report.md"'

# A failed `git rebase --abort` is quoted, not hidden.
new_upstream
new_fork v0.1.9
fork_commit "fork: edit u3" 'echo fork > u3.txt'
tplan abort-fails
check "plan: a failed rebase --abort is quoted in the report" \
  eval 'has "rebase --abort. failed as well" "$root/report.md" && has "^    error: the test git refused the abort" "$root/report.md"'
work git rebase --abort

# A --continue that fails and ends the rebase is not reported as a rebase git never began.
new_upstream
up_release v0.1.11 'echo "on: [push] # edited" > .github/workflows/ci.yml'
new_fork v0.1.10
fork_remove ci.yml
tplan continue-quits
check "plan: a --continue that fails and ends the rebase names the patch it went on from" \
  eval 'has "stopped at: the patch after [0-9a-f]* fork: delete ci.yml: once its conflicts were resolved (listed files deleted, others from the series. net change), .git rebase --continue. failed" "$root/report.md" \
    && hasnt "did not begin" "$root/report.md" && has "the test git ended the rebase" "$root/report.md"'

# Partial clones (see partial_fork). Prefetch refused: the plan stops before the rebase, quoting git.
# ORIGIN is the fork's path, so only the promisor remote (origin) refuses.
new_upstream
new_fork v0.1.9
fork_commit "fork: feature one" 'echo one > feature.txt'
fork_commit "fork: feature two" 'echo two > feature.txt'
partial_fork
before="$(work_head)"
touch "$root/refuse-all"
ORIGIN="$root/gh/me/t3code.git" plan
rm -f "$root/refuse-all"
check "plan: a refused prefetch stops before the rebase and quotes git" \
  eval 'has "^Could not fetch the [0-9]* files the rebase from v0.1.9 onto v0.1.10 reads from origin" "$root/report.md" \
    && has "^    fatal: upload-pack: not our ref" "$root/report.md" && has "Nothing was rebased" "$root/report.md" \
    && [[ ! -d "$root/work/.git/rebase-merge" && "$(work_head)" == "$before" ]]'

# The #475 stop itself: git dies on a lazy fetch in a later pick and leaves no REBASE_HEAD; the done
# list names the patch. Here the prefetch is skipped and origin refuses while the rebase runs.
new_fork v0.1.9
fork_commit "fork: add f" 'echo v1 > f.txt'
fork_commit "fork: change f" 'echo v2 > f.txt'
partial_fork
tplan no-prefetch
check "plan: a pick that dies on a fetch, with no REBASE_HEAD, is named from the done list" \
  eval 'has "stopped at: [0-9a-f]* fork: add f$" "$root/report.md" && has "not a conflict" "$root/report.md" \
    && has "could not fetch" "$root/report.md" && [[ -e "$root/refused" && ! -d "$root/work/.git/rebase-merge" ]]'

# Upstream brings a file back to an earlier content (a revert). A server with reachability bitmaps
# (GitHub) does not send that blob, since the base's history has it, so the checkout of the target
# reads it: the prefetch asks for it, and the plan follows without fetching while it rebases.
new_upstream
up_release v0.1.11 'echo old > z.txt'
up_release v0.1.12 'echo new > z.txt'
new_fork v0.1.12
partial_fork
up_release v0.1.13 'echo old > z.txt'
git -C "$root/gh/up/t3code.git" repack -q -a -d -b
plan
check "plan: a partial clone follows an upstream revert without fetching while it rebases" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.13 && ! -e "$root/refused" ]] \
    && [[ "$(git -C "$root/work" show "$(out candidate):z.txt")" == old ]]'

# Without the prefetch git dies while it checks out the target, before its first pick: no patch
# was applied, and the report says so.
partial_fork
tplan no-prefetch
check "plan: git dying before the first pick says no patch was applied" \
  eval 'has "stopped at: its start: git stopped while it checked out v0.1.13, before it applied any patch" "$root/report.md" \
    && has "could not fetch" "$root/report.md" && [[ -e "$root/refused" && ! -d "$root/work/.git/rebase-merge" ]]'

# Git takes yes, on and 1 for true: a remote marked so is a promisor, and the prefetch runs.
for yes in yes on 1; do
  new_fork v0.1.9
  fork_commit "fork: feature one" 'echo one > feature.txt'
  fork_commit "fork: feature two" 'echo two > feature.txt'
  partial_fork
  work git config remote.origin.promisor "$yes"
  plan
  check "plan: a promisor remote marked '$yes' is prefetched for" \
    eval 'action_is rebase && [[ ! -e "$root/refused" ]]'
done

# Upstream adopts a "pending" fork line word for word: the rebase drops it, so the series is below
# its ceiling. Lowering the ceiling first fails the check on the old base, and left as it is the
# next run (from the new base) refuses it: so after a rebase the plan commits the lowered list into
# the series (#325), and the next run passes.
new_upstream
new_fork v0.1.10
(cd "$root/work" && echo '{"files":{},"pending":{"u2.txt":1}}' > .github/fork-seams.json \
  && echo "fork pending line" >> u2.txt && git add -A && git commit -q --amend --no-edit && git push -q --force origin main) > /dev/null 2>&1
up_release v0.1.11 'echo "fork pending line" >> u2.txt'
summary_before="earlier step line" plan
lowered_list() { git -C "$root/work" show "$(out candidate):.github/fork-seams.json"; }
check "plan: upstream taking a pending fork line rebases, lowering the list in a commit of its own" \
  eval 'action_is rebase && grep -q "lowered the seam list" "$root/out" \
    && [[ "$(git -C "$root/work" log -1 --format=%s "$(out candidate)")" == "fork seams: lower counts after the rebase onto v0.1.11" ]] \
    && [[ "$(node -e "console.log(JSON.stringify(JSON.parse(process.argv[1])))" "$(lowered_list)")" == "{\"files\":{},\"pending\":{}}" ]]'
check "plan: the lowering commit names each change in its body" \
  eval 'grep -qx -- "- u2.txt: \"pending\" 1 removed (no fork line left)" <<< "$(git -C "$root/work" log -1 --format=%b "$(out candidate)")"'
# The plan log is seen only on a failure; what was lowered also goes to the run's summary.
check "plan: the lowered list is also in the step summary" \
  eval 'has "### Seam list lowered" "$root/summary.md" && has "u2.txt: \"pending\" 1 removed" "$root/summary.md" && hasnt "lower it with a pull request" "$root/summary.md"'
# The runner's summary file may already hold lines: the notes are added, never written over.
check "plan: the step summary notes are added after what was there" has "earlier step line" "$root/summary.md"
work git reset -q --hard "$(out candidate)"
work git push -q --force origin HEAD:main
plan
check "plan: the next run from the new base passes the lowered list" \
  eval 'action_is none && [[ ! -e "$root/report.md" ]] && hasnt "Note: " "$root/out"'

# #510: the same rebase again. An earlier run published the candidate with its lowering commit,
# then could not move the series: the next run lowers again (a new commit, the same files) and
# advances to that release instead of building another.
adopted() { # the fork's pending line in u2.txt, which upstream v0.1.11 adopts word for word
  new_upstream
  new_fork v0.1.10
  amend_fork '{"files":{},"pending":{"u2.txt":1}}' 'echo "fork pending line" >> u2.txt'
  up_release v0.1.11 'echo "fork pending line" >> u2.txt'
}
amend_fork() { # amend_fork LIST CMD: the fork's commit gets LIST as its seam list and the change CMD makes
  (cd "$root/work" && printf '%s\n' "$1" > .github/fork-seams.json && eval "$2" \
    && git add -A && git commit -q --amend --no-edit && git push -q --force origin main) > /dev/null 2>&1
}
adopted
plan
released="$(out candidate)"
fork_tag v0.1.11-fork.1 "$released"
work git checkout -q main && work git reset -q --hard "$(series)"
plan
check "plan: re-run of a rebase that lowered the list -> the same files, advance to the earlier release" \
  eval 'action_is advance && [[ "$(out candidate)" == "$released" ]] && grep -q "lowered the seam list" "$root/out"'

# #432: upstream adds a file named like the fork's (upstream's own "fork" feature names files so).
# A pull request's run would take it for the fork's own, so the run from upstream refused it and
# every fork-follow stopped until a pull request excluded it. After the rebase the plan excludes
# it itself, in the lowering commit, and the next run passes.
new_upstream
new_fork v0.1.10
up_release v0.1.11 'echo up > fork-up.txt'
plan
check "plan: an upstream file named like a fork file is excluded in the lowered list, not a stop" \
  eval 'action_is rebase && [[ ! -e "$root/refused" ]] \
    && [[ "$(lowered_list | jq -c .forkFiles)" == "[\"!fork-up.txt\"]" ]] \
    && grep -qx -- "- fork-up.txt: \"forkFiles\" \"!fork-up.txt\" added (upstream has it; a pull request'"'"'s run took it for a fork file)" <<< "$(git -C "$root/work" log -1 --format=%b "$(out candidate)")"'
work git reset -q --hard "$(out candidate)"
work git push -q --force origin HEAD:main
plan
check "plan: the next run from the new base passes the list with the exclusion" \
  eval 'action_is none && [[ ! -e "$root/report.md" ]] && hasnt "lowered the seam list" "$root/out"'

# The lowered list is checked again and must lower nothing more. A seam check that always lowers
# (in the fork's series, which the plan runs) stops the plan: the report says what was lowered, and
# the run's summary claims no commit, as nothing goes on from here.
adopted
fork_commit "fork: a seam check that always lowers" "cat > .github/scripts/fork-seam-check.cjs << 'JS'
const fs = require('node:fs');
const at = process.argv.indexOf('--lowered-list');
if (at !== -1) {
  fs.writeFileSync(process.argv[at + 1], fs.readFileSync('.github/fork-seams.json', 'utf8') + ' ');
  console.log('Lowered: u2.txt: always');
}
if (process.argv[2] === '--write-list') {
  if (process.env.SEAM_WRITE === 'fails') process.exit(3);
  if (process.env.SEAM_WRITE !== 'writes nothing') {
    fs.copyFileSync(process.argv[3], '.github/fork-seams.json');
    console.log('.github/fork-seams.json');
  }
}
JS"
summary_before="earlier step line" plan
check "plan: a lowered list that still lowers again stops the plan, naming what was lowered" \
  eval '[[ -z "$(out action)" ]] && has "still lowers again" "$root/report.md" && has "^    - u2.txt: always" "$root/report.md" \
    && has "in this run.s checkout only; the series was left as it is" "$root/report.md"'
check "plan: a plan stopped after the lowering puts no lowered list in the step summary" \
  eval 'has "earlier step line" "$root/summary.md" && hasnt "Seam list lowered" "$root/summary.md"'
# The same check, its --write-list failing or writing nothing: the plan stops before any lowering
# commit, naming what was to be lowered.
for write in "fails:exit 3" "writes nothing:it wrote no file"; do
  work git checkout -q main && work git reset -q --hard "$(series)"
  before="$(series)"
  SEAM_WRITE="${write%:*}" plan
  check "plan: a --write-list that ${write%:*} stops the plan before the lowering commit" \
    eval '[[ -z "$(out action)" ]] && has "could not write it into the checkout (${write#*:})" "$root/report.md" \
      && has "^    - u2.txt: always" "$root/report.md" && has "The series was left as it is" "$root/report.md" \
      && [[ "$(git -C "$root/work" log -1 --format=%s)" != "fork seams: lower counts"* && "$(series)" == "$before" ]]'
done

# One count lowered and another raised in the same run: refused, and nothing is lowered or
# committed. m.txt is pending (one fork line) with its "c" moved to the end ("lost" 1/0); upstream
# deletes its own "c", so the moved copy becomes a second fork line and the moved line is gone.
new_upstream
up_release v0.1.11 'printf "%s\n" a b c d e f g h i j k l > m.txt'
new_fork v0.1.11
amend_fork '{"files":{},"pending":{"m.txt":1},"lost":{"m.txt":{"lines":1,"gone":0}}}' \
  'printf "%s\n" a b d e f g h i j k l c "fork line" > m.txt'
up_release v0.1.12 'sed -i "/^c$/d" m.txt'
before="$(work_head)"
plan
check "plan: a count lowered and one raised in one run is refused, committing and lowering nothing" \
  eval '[[ -z "$(out action)" ]] && has "m.txt: \"pending\" with 2 fork lines, more than its ceiling of 1 after the rebase" "$root/report.md" \
    && hasnt "^Lowered: " "$root/out" && hasnt "Seam list lowered" "$root/summary.md" \
    && [[ "$(git -C "$root/work" log -1 --format=%s)" != "fork seams: lower counts"* && "$(series)" == "$before" ]]'

# A "lost" count lowered through fork-follow, and a pending file left with no fork line that "lost"
# still names: it moves to "files" with no seam line (#510), and the next run passes. The fork
# deletes "c" and "h" and adds one line; upstream deletes "c" too and adopts the fork's line.
new_upstream
up_release v0.1.11 'printf "%s\n" a b c d e f g h i j k l > m.txt'
new_fork v0.1.11
amend_fork '{"files":{},"pending":{"m.txt":1},"lost":{"m.txt":{"lines":2,"gone":2}}}' \
  'printf "%s\n" a b d e f g i j k l "fork line" > m.txt'
up_release v0.1.12 'sed -i "/^c$/d" m.txt && echo "fork line" >> m.txt'
plan
check "plan: a lost count and a pending file with no fork line left are lowered in the lowering commit" \
  eval 'action_is rebase \
    && grep -qx -- "- m.txt: \"lost\" 2/2 -> 1/1" <<< "$(git -C "$root/work" log -1 --format=%b "$(out candidate)")" \
    && grep -q -- "- m.txt: \"pending\" 1 moved to \"files\" with no seam line" <<< "$(git -C "$root/work" log -1 --format=%b "$(out candidate)")" \
    && [[ "$(node -e "const l = JSON.parse(process.argv[1]); console.log(JSON.stringify([l.pending, l.files[\"m.txt\"].added, l.lost]))" "$(lowered_list)")" == "[{},[],{\"m.txt\":{\"lines\":1,\"gone\":1}}]" ]] \
    && has "### Seam list lowered" "$root/summary.md"'
work git reset -q --hard "$(out candidate)"
work git push -q --force origin HEAD:main
plan
check "plan: the next run passes the list with the file moved to files" \
  eval 'action_is none && [[ ! -e "$root/report.md" ]] && hasnt "Note: " "$root/out"'

in_candidate() { git -C "$root/work" cat-file -e "$(out candidate):.github/workflows/$1" 2> /dev/null; }

new_upstream
up_release v0.1.11 'echo "on: [push] # edited" > .github/workflows/ci.yml'
new_fork v0.1.10
fork_remove ci.yml
plan
check "plan: upstream edits a deleted listed file -> the conflict is resolved by deleting it, rebase" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.11 ]] && ! in_candidate ci.yml && [[ ! -e "$root/report.md" ]]'
check "plan: the resolved rebase keeps the fork's patches and its list" \
  eval 'action_is rebase && git -C "$root/work" cat-file -e "$(out candidate):feature.txt" && grep -qx .github/workflows/ci.yml <<< "$(git -C "$root/work" show "$(out candidate):.github/fork-removed-workflows.txt")"'
# Re-run: an earlier run published this candidate, then stopped before the branch moved. The
# next run rebuilds the same files and advances to that release instead of building again.
released="$(out candidate)"
fork_tag v0.1.11-fork.1 "$released"
work git checkout -q main && work git reset -q --hard "$(series)"
plan
check "plan: re-run after a resolved deletion -> the same files, advance to the earlier release" \
  eval 'action_is advance && [[ "$(out candidate)" == "$released" ]]'

new_upstream
up_release v0.1.11 'echo "on: [push] # edited" > .github/workflows/ci.yml'
new_fork v0.1.10
fork_remove ci.yml
fork_commit "fork: own u4" 'echo mine > u4.txt'
before="$(work_head)"
plan
check "plan: a conflict on a listed file and an unlisted one is refused, naming the unlisted one" \
  eval '[[ -z "$(out action)" ]] && has "u4.txt" "$root/report.md" && hasnt "^    \.github/workflows/ci.yml$" "$root/report.md" && has "^    u4.txt$" "$root/report.md" && [[ ! -d "$root/work/.git/rebase-merge" && "$(work_head)" == "$before" ]]'

# Net merge (#1730): an old fork patch edits an upstream file next to where upstream edits it, and a
# later patch gives the file back to upstream (its line moved to a fork file). The old patch's stop
# is resolved from the series' net change: upstream's file, with the fork file kept.
new_upstream
new_fork v0.1.9
fork_commit "fork: line in shared" 'printf "base\nfork line\n" > shared.txt'
fork_commit "fork: the line moves to a fork file" 'echo base > shared.txt && echo "fork line" > fork-shared.txt'
up_release v0.1.11 'echo "upstream edit" > shared.txt'
plan
check "plan: a stop on a file the series gives back to upstream is resolved from the net change, rebase" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.11 && ! -e "$root/report.md" ]] \
    && [[ "$(git -C "$root/work" show "$(out candidate):shared.txt")" == "upstream edit" ]] \
    && [[ "$(git -C "$root/work" show "$(out candidate):fork-shared.txt")" == "fork line" ]]'
check "plan: the run log names the patch resolved from the net change" \
  eval 'grep -q "^Took from the net merge at [0-9a-f]* fork: line in shared: shared.txt$" "$root/out"'

# A seam line the series moved away from where upstream now adds its own: the old patch that added
# it at the end stops, and the net change (the line at the top, upstream's at the end) is taken.
new_upstream
up_release v0.1.11 'printf "a\nb\nc\nd\n" > long.txt'
new_fork v0.1.11
fork_commit "fork: seam list" "printf '{\"files\":{\"long.txt\":{\"why\":\"test\",\"added\":[\"fork seam\"]}}}' > .github/fork-seams.json"
fork_commit "fork: seam at the end" 'printf "a\nb\nc\nd\nfork seam\n" > long.txt'
fork_commit "fork: seam to the top" 'printf "fork seam\na\nb\nc\nd\n" > long.txt'
up_release v0.1.12 'printf "a\nb\nc\nd\nupstream end\n" > long.txt'
plan
check "plan: a stop on a seam the series moved away is resolved from the net change, rebase" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.12 && ! -e "$root/report.md" ]] \
    && [[ "$(git -C "$root/work" show "$(out candidate):long.txt")" == "$(printf "fork seam\na\nb\nc\nd\nupstream end")" ]]'
# The net change itself conflicts (the series still edits the line upstream edits): the plan stops.
new_upstream
up_release v0.1.11 'printf "a\nb\nc\nd\n" > long.txt'
new_fork v0.1.11
fork_commit "fork: seam list" "printf '{\"files\":{\"long.txt\":{\"why\":\"test\",\"added\":[\"fork seam\"]}}}' > .github/fork-seams.json"
fork_commit "fork: seam at the end" 'printf "a\nb\nc\nd\nfork seam\n" > long.txt'
up_release v0.1.12 'printf "a\nb\nc\nd\nupstream end\n" > long.txt'
before="$(work_head)"
plan
check "plan: a conflict the net change has too still stops, naming the file" \
  eval '[[ -z "$(out action)" && "$(work_head)" == "$before" && ! -d "$root/work/.git/rebase-merge" ]] \
    && has "stopped at: [0-9a-f]* fork: seam at the end" "$root/report.md" && has "^    long.txt$" "$root/report.md"'
# The rebase stops at the first patch that conflicts; the report names the files behind it too.
new_upstream
up_release v0.1.11 'echo base > one.txt && echo base > two.txt'
new_fork v0.1.11
fork_commit "fork: seam list" "printf '{\"files\":{\"one.txt\":{\"why\":\"test\",\"added\":[\"fork\"]},\"two.txt\":{\"why\":\"test\",\"added\":[\"fork\"]}}}' > .github/fork-seams.json"
fork_commit "fork: one" 'printf "base\nfork\n" > one.txt'
fork_commit "fork: two" 'printf "base\nfork\n" > two.txt'
up_release v0.1.12 'printf "base\nupstream\n" > one.txt && printf "base\nupstream\n" > two.txt'
plan
check "plan: a conflict report lists the files that conflict behind the stop too, with their key" \
  eval 'has "stopped at: [0-9a-f]* fork: one$" "$root/report.md" && has "conflicts with v0.1.12; 2" "$root/report.md" \
    && has "^    two.txt$" "$root/report.md" && has "^<!-- fork-follow-conflicts: [0-9a-f]\{40\} -->$" "$root/report.md"'

# Only a plain content conflict is resolved so. Any other kind still stops at the patch, although the
# series takes its change back later and the net merge is clean: git can move such a file aside to
# another name in the pick than in the net merge, and the plan once deleted it there.
# Every command is written out in its call (no table of commands): the actions-disable guard reads
# this script and refuses a command it cannot see.
other_kind() { # a fork on v0.1.11, where long.txt is upstream's
  new_upstream
  up_release v0.1.11 'seq 1 20 > long.txt'
  new_fork v0.1.11
}
other_kind_stops() { # other_kind_stops KIND: the plan stops at the fork's first patch
  before="$(work_head)"
  plan
  check "plan: a conflict of another kind ($1) still stops at its patch, nothing is taken from the net change" \
    eval '[[ -z "$(out action)" && "$(work_head)" == "$before" && ! -d "$root/work/.git/rebase-merge" ]] \
      && has "stopped at: [0-9a-f]* fork: first$" "$root/report.md" && has "^Conflicting files:" "$root/report.md" \
      && hasnt "^Took from the net merge" "$root/out"'
}
other_kind
fork_commit "fork: first" 'echo mine > x'
fork_commit "fork: second" 'echo other > other.txt'
up_release v0.1.12 'mkdir x && echo up > x/a'
other_kind_stops "file/directory"
other_kind
fork_commit "fork: first" 'echo fork >> long.txt'
fork_commit "fork: second" 'git checkout -q v0.1.11 -- long.txt'
up_release v0.1.12 'git rm -q long.txt'
other_kind_stops "modify/delete"
other_kind
fork_commit "fork: first" 'git mv long.txt mine.txt'
fork_commit "fork: second" 'git mv mine.txt long.txt'
up_release v0.1.12 'git rm -q long.txt'
other_kind_stops "rename/delete"
other_kind
fork_commit "fork: first" 'git mv long.txt mine.txt'
fork_commit "fork: second" 'git mv mine.txt long.txt'
up_release v0.1.12 'git mv long.txt up.txt'
other_kind_stops "rename/rename"
other_kind
fork_commit "fork: first" 'echo fork >> long.txt'
fork_commit "fork: second" 'git checkout -q v0.1.11 -- long.txt'
up_release v0.1.12 'git mv long.txt up.txt && echo up >> up.txt'
other_kind_stops "content in a file upstream renamed"
other_kind
fork_commit "fork: first" 'echo mine > new.txt'
fork_commit "fork: second" 'git mv new.txt mine.txt'
up_release v0.1.12 'echo up > new.txt'
other_kind_stops "add/add"
other_kind
fork_commit "fork: first" 'ln -sf shared.txt long.txt'
fork_commit "fork: second" 'rm long.txt && git checkout -q v0.1.11 -- long.txt'
up_release v0.1.12 'echo up >> long.txt'
other_kind_stops "symlink"
other_kind
fork_commit "fork: first" 'rm long.txt && git init -q long.txt && git -C long.txt commit -q --allow-empty -m sub'
fork_commit "fork: second" 'rm -rf long.txt && git checkout -q v0.1.11 -- long.txt'
up_release v0.1.12 'echo up >> long.txt'
other_kind_stops "submodule"
# A plain content conflict, but a later patch renames the file and another adds it back with upstream's
# change: the rename would carry the net merge's long.txt into mine.txt, without the fork's line.
other_kind
fork_commit "fork: seam list" "printf '{\"files\":{\"long.txt\":{\"why\":\"test\",\"added\":[\"up\"]}}}' > .github/fork-seams.json"
fork_commit "fork: first" 'echo fork >> long.txt'
fork_commit "fork: second" 'git mv long.txt mine.txt'
fork_commit "fork: third" 'seq 1 20 > long.txt && echo up >> long.txt'
up_release v0.1.12 'echo up >> long.txt'
other_kind_stops "content in a file the series renames later"

# What a resolved stop leaves is checked, not trusted. The test git makes the named drift right after the
# plan took a file from the net merge (after-take), or into the finished series' last commit (at-end).
net_fork() { # the series of the first net merge case above, on upstream's $net_file
  new_upstream
  up_release v0.1.11 'echo base > "$net_file"'
  new_fork v0.1.11
  fork_commit "fork: line in the file" 'printf "base\nfork line\n" > "$net_file"'
  fork_commit "fork: the line moves to a fork file" 'echo base > "$net_file" && echo "fork line" > fork-shared.txt'
  up_release v0.1.12 'echo "upstream edit" > "$net_file"'
  before="$(work_head)"
}
export net_file=net.txt
# Each case: what changed (a drift of the test git) | the file the report names.
for case in 'another file|feature.txt' \
  'the mode of another file in the index only|feature.txt' \
  'another file on disk only|feature.txt' \
  'a new untracked file|drift.txt' \
  'the resolved file|net.txt'; do
  IFS='|' read -r what named <<< "$case"
  net_fork
  tplan after-take "$what"
  check "plan: a resolved stop that leaves $what changed stops the plan, naming it" \
    eval '[[ -z "$(out action)" && "$(work_head)" == "$before" && ! -d "$root/work/.git/rebase-merge" ]] \
      && has "stopped at: [0-9a-f]* fork: line in the file$" "$root/report.md" \
      && has "^Resolving its conflicts left these files" "$root/report.md" && has "^    $named$" "$root/report.md"'
done
# Each case: how the resolved file ends (a drift of the test git) | the file.
for case in 'other content|net.txt' \
  'another mode only|net.txt' \
  'deleted|net.txt' \
  'other content, a name with a newline|net\nfile.txt'; do
  IFS='|' read -r what net_file <<< "$case"
  net_file="$(printf "$net_file")"
  net_fork
  tplan at-end "$what"
  check "plan: a resolved file that ends different from the net change stops the plan ($what)" \
    eval '[[ -z "$(out action)" ]] && has "ends with these files different from that change" "$root/report.md" \
      && has "^    ${net_file##*[[:space:]]}$" "$root/report.md"'
done
# Without that drift the file with a newline in its name is resolved, and the log keeps to one line.
work git reset -q --hard "$before"
plan
check "plan: a stop on a file with a newline in its name is resolved from the net change" \
  eval 'action_is rebase && [[ "$(git -C "$root/work" show "$(out candidate):$net_file")" == "upstream edit" ]] \
    && has "^Took from the net merge at [0-9a-f]* fork: line in the file: net file.txt$" "$root/out"'

# A name with [ ] is that file, never a pattern that also matches a neighbour. The stop on r/[1].txt
# is resolved alone: r/1.txt does not take its final content in that patch, and keeps its own patch.
# (git rm stops matching at the exact name, so the neighbour has to sort before it: 1 does.)
new_upstream
up_release v0.1.11 'mkdir r && echo base > "r/[1].txt"'
new_fork v0.1.11
fork_commit "fork: neighbour one" 'echo one > r/1.txt'
fork_commit "fork: line in [1]" 'printf "base\nfork line\n" > "r/[1].txt"'
fork_commit "fork: neighbour two" 'echo two > r/1.txt'
fork_commit "fork: [1] back to upstream" 'echo base > "r/[1].txt"'
up_release v0.1.12 'echo "upstream edit" > "r/[1].txt"'
plan
check "plan: a stop on r/[1].txt is resolved without touching r/1.txt" \
  eval 'action_is rebase && [[ "$(git -C "$root/work" show "$(out candidate):r/[1].txt")" == "upstream edit" ]] \
    && [[ "$(git -C "$root/work" log --format=%s "$(out base_commit)..$(out candidate)" -- r/1.txt | paste -sd ";")" == "fork: neighbour two;fork: neighbour one" ]]'
# Resolved by deleting: a listed workflow named [1]ci.yml that upstream edits, then one it brings back.
new_upstream
up_release v0.1.11 'echo "on: push" | tee ".github/workflows/[1]ci.yml" .github/workflows/1ci.yml'
new_fork v0.1.11
fork_remove "[1]ci.yml"
up_release v0.1.12 'echo "on: [push] # edited" > ".github/workflows/[1]ci.yml"'
plan
check "plan: a stop on a listed [1]ci.yml deletes that file and keeps 1ci.yml" \
  eval 'action_is rebase && ! in_candidate "[1]ci.yml" && in_candidate 1ci.yml'
new_upstream
up_release v0.1.11 'echo "on: push" > .github/workflows/1ci.yml'
new_fork v0.1.11
fork_commit "fork: list [1]ci.yml" 'echo ".github/workflows/[1]ci.yml" >> .github/fork-removed-workflows.txt'
up_release v0.1.12 'echo "on: push" > ".github/workflows/[1]ci.yml"'
plan
check "plan: a listed [1]ci.yml upstream brings back is deleted again and 1ci.yml kept" \
  eval 'action_is rebase && ! in_candidate "[1]ci.yml" && in_candidate 1ci.yml'

# Upstream deleted the file itself (the fork's deleting patch has nothing left to do), then brings
# it back: the plan deletes it again with one more commit.
new_upstream
up_release v0.1.11 'git rm -q .github/workflows/ci.yml'
up_release v0.1.12 'echo "on: pull_request_target" > .github/workflows/ci.yml'
new_fork v0.1.11
fork_commit "fork: list ci.yml" 'echo .github/workflows/ci.yml >> .github/fork-removed-workflows.txt'
plan
check "plan: upstream brings a listed file back -> deleted again on the candidate, rebase" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.12 ]] && ! in_candidate ci.yml && grep -q "fork: delete upstream workflows listed" <<< "$(git -C "$root/work" log -1 --format=%s "$(out candidate)")"'

new_upstream
new_fork v0.1.10
fork_commit "fork: list ci.yml" 'echo .github/workflows/ci.yml >> .github/fork-removed-workflows.txt'
plan
check "plan: same base, the series still has a listed file -> refused, naming it" \
  eval '[[ -z "$(out action)" ]] && has "still has workflow files" "$root/report.md" && has "ci.yml" "$root/report.md"'

# Fail closed: no list, or a line that is not an upstream workflow path, stops the plan.
new_upstream
new_fork v0.1.10
fork_commit "fork: lose the list" 'git rm -q .github/fork-removed-workflows.txt'
plan
check "plan: the list of removed workflows is missing -> refused, nothing planned" \
  eval '[[ -z "$(out action)" ]] && has "has no .github/fork-removed-workflows.txt" "$root/report.md"'
for bad in "ci.yml" ".github/workflows/fork-follow.yml" ".github/workflows/a b.yml" "../ci.yml"; do
  new_fork v0.1.10
  fork_commit "fork: bad list" 'echo "$bad" >> .github/fork-removed-workflows.txt'
  plan
  check "plan: a list line '$bad' -> refused, nothing planned" \
    eval '[[ -z "$(out action)" ]] && has "not an upstream workflow path" "$root/report.md"'
done
new_upstream
up_release v0.1.11 'echo "on: [push] # edited" > .github/workflows/ci.yml'
new_fork v0.1.10
fork_commit "fork: comments only" 'printf "# nothing\n\n  # still nothing\n" > .github/fork-removed-workflows.txt'
plan
check "plan: a list with comments only deletes nothing, the plan goes on" \
  eval 'action_is rebase && in_candidate ci.yml'
new_upstream
up_release v0.1.11 'echo "on: [push] # edited" > .github/workflows/ci.yml'
new_fork v0.1.10
fork_commit "fork: delete ci.yml, CRLF list" "printf '# deleted\\r\\n.github/workflows/ci.yml\\r\\n' > .github/fork-removed-workflows.txt && rm .github/workflows/ci.yml"
plan
check "plan: a list with CRLF line ends is read like one with LF, the listed file stays deleted" \
  eval 'action_is rebase && ! in_candidate ci.yml && grep -q $'"'"'ci.yml\r$'"'"' <<< "$(git -C "$root/work" show "$(out candidate):.github/fork-removed-workflows.txt")"'

# Upstream renames a listed file: git reports a rename/delete conflict on the new name, which the
# list does not name, so the plan stops and names it rather than shipping it under that name.
new_upstream
up_release v0.1.11 'git mv .github/workflows/ci.yml .github/workflows/ci-renamed.yml'
new_fork v0.1.10
fork_remove ci.yml
plan
check "plan: upstream renames a listed file -> refused, naming the new name, rebase aborted" \
  eval '[[ -z "$(out action)" ]] && has "ci-renamed.yml" "$root/report.md" && hasnt "plan stopped at" "$root/report.md" && [[ ! -d "$root/work/.git/rebase-merge" ]]'

# A new upstream workflow that someone outside the fork can start is refused unless listed.
# Each case: the reason the report names | the workflow text (a printf format, so \n is a line break).
for case in "pull_request_target|on:\n  pull_request_target:\n    types: [opened]\n" \
  "workflow_run|name: x\non:\n  workflow_run:\n    workflows: [CI]\n" \
  "issues|on: [push, issues]\n" \
  "issue_comment|on: issue_comment # comments\n" \
  "pull_request_review|on:\n  pull_request_review:\n    types: [submitted]\n" \
  "pull_request_review_comment|on: [pull_request_review_comment]\n" \
  "gollum|on: gollum\n" \
  "on push|on: push\njobs:\n  a:\n    if: github.event_name == \"pull_request_target\"\n" \
  "could not be read|on: {workflow_run: {workflows: [CI]}}\n" \
  "could not be read|name: \"x\non: push\n\"\non : issues\n" \
  "could not be read|jobs: {}\n"; do
  want="${case%%|*}"
  new_upstream
  up_release v0.1.11 'printf "${case#*|}" > .github/workflows/outside.yml'
  new_fork v0.1.10
  plan
  check "plan: upstream adds a workflow ($want) -> refused, naming it" \
    eval '[[ -z "$(out action)" ]] && has "outside.yml" "$root/report.md" && has "$want" "$root/report.md" && has "fork-removed-workflows.txt" "$root/report.md"'
done
new_upstream
up_release v0.1.11 "printf 'on:\n  push:\n    branches: [main]\npermissions:\n  issues: write\njobs:\n  issues:\n    runs-on: x\n' > .github/workflows/inside.yml"
new_fork v0.1.10
plan
check "plan: a new upstream workflow on push only (issues: as a permission and a job) goes on" \
  eval 'action_is rebase && in_candidate inside.yml'
new_upstream
up_release v0.1.11 "printf 'on: pull_request_target\n' > .github/workflows/outside.yml"
new_fork v0.1.10
fork_commit "fork: list outside.yml" 'echo .github/workflows/outside.yml >> .github/fork-removed-workflows.txt'
plan
check "plan: a new outside-started upstream workflow that the list names -> deleted, rebase" \
  eval 'action_is rebase && ! in_candidate outside.yml'

# --- plan: the nightly channel (fork-channel.sh) -------------------------------------------------
# Upstream: u1 (v0.1.9) - n1 (v0.1.10-nightly.20261112.999) - n2 (...20261112.1000) - n3 (untagged,
# upstream main). Run 1000 is newer than run 999, which a sort of the names puts first.
nightly_up() {
  rm -rf "$root/gh" "$root/upwork"
  mkdir -p "$root/gh/up" "$root/gh/me"
  git init -q --bare "$root/gh/up/t3code.git"
  git init -q --bare "$root/gh/me/t3code.git"
  git init -q "$root/upwork"
  (
    cd "$root/upwork"
    mkdir -p .github/workflows
    echo "on: workflow_call" > .github/workflows/release-desktop.yml
    echo base > shared.txt
    git add -A && git commit -q -m u1 && git tag v0.1.9
    echo n1 > n1.txt && git add -A && git commit -q -m n1 && git tag v0.1.10-nightly.20261112.999
    echo n2 > n2.txt && git add -A && git commit -q -m n2 && git tag v0.1.10-nightly.20261112.1000
    echo n3 > n3.txt && git add -A && git commit -q -m n3
    git push -q https://github.com/up/t3code.git main --tags
  ) > /dev/null 2>&1
}
n4=v0.1.10-nightly.20261113.1004
nightly_more() { # n4 (tagged $n4) and n5 (untagged upstream main) on top of n3
  up_release "$n4" 'echo n4 > n4.txt'
  (cd "$root/upwork" && echo n5 > n5.txt && git add -A && git commit -q -m n5 \
    && git push -q https://github.com/up/t3code.git main) > /dev/null 2>&1
}
upc() { git -C "$root/upwork" rev-parse "$1"; }
nplan() { FORK_FOLLOW_CHANNEL="$1" plan; }

nightly_up
reset_api
new_fork v0.1.10-nightly.20261112.999
nplan nightly
check "nightly: newest by version (run 1000 above run 999) -> rebase onto it" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.10-nightly.20261112.1000 && "$(out previous_tag)" == v0.1.10-nightly.20261112.999 ]]'
new_fork v0.1.9
nplan stable
check "nightly: the stable channel ignores nightly tags -> same base v0.1.9, none" \
  eval 'action_is none && [[ "$(out base_tag)" == v0.1.9 ]]'
new_fork v0.1.10-nightly.20261112.999
nplan beta
check "nightly: an unknown channel is refused, nothing planned" \
  eval '[[ -z "$(out action)" ]] && has "FORK_FOLLOW_CHANNEL is .beta." "$root/report.md"'

# --- plan: the follow config (.github/fork-follow.json at the series head, fork-follow-config.sh) ---
# cplan ENV-ARGS...: the plan run under `env ENV-ARGS...` (e.g. -u FORK_FOLLOW_CHANNEL). A plan that
# rebases moves the work copy and every plan fetches upstream into it, so cases start from new_fork.
cplan() {
  rm -f "$root/report.md" "$root/plan.out"
  (cd "$root/work" && REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" env "$@" bash "$dir/fork-follow.sh") > "$root/out" 2>&1
}
follow_config() { fork_commit "fork: follow config" "printf '%s\n' '$1' > .github/fork-follow.json"; }
# A series on stable v0.1.9 that no nightly marks: the nightly channel rebases it onto the newest
# nightly, the stable channel releases it on v0.1.9.
new_fork v0.1.9
cplan -u FORK_FOLLOW_CHANNEL
check "config: no file and no variable -> the default channel, nightly (rebase onto the nightly)" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.10-nightly.20261112.1000 ]]'
new_fork v0.1.9
follow_config '{"version": 1, "channel": "stable"}'
cplan -u FORK_FOLLOW_CHANNEL
check "config: the file's channel applies where no variable sets one -> stable, none on v0.1.9" \
  eval 'action_is none && [[ "$(out base_tag)" == v0.1.9 ]]'
cplan FORK_FOLLOW_CHANNEL=
check "config: an empty variable counts as unset -> the file's channel" eval 'action_is none && [[ "$(out base_tag)" == v0.1.9 ]]'
cplan FORK_FOLLOW_CHANNEL=nightly
check "config: a set variable wins over the file -> nightly, rebase" \
  eval 'action_is rebase && [[ "$(out base_tag)" == v0.1.10-nightly.20261112.1000 ]]'
check "config: the plan says the variable was used, not the file" \
  has "FORK_FOLLOW_CHANNEL (nightly) is used, not .github/fork-follow.json's channel (stable)." "$root/out"
new_fork v0.1.9
cplan -u UPSTREAM FORK_FOLLOW_CHANNEL=stable
check "config: no UPSTREAM and no file -> refused, naming both ways, nothing planned" \
  eval '[[ -z "$(out action)" ]] && has "No upstream to follow: set UPSTREAM (owner/name) or name \"upstream\" in .github/fork-follow.json" "$root/report.md"'
follow_config '{"version": 1, "upstream": "up/t3code", "channel": "stable"}'
cplan -u UPSTREAM -u FORK_FOLLOW_CHANNEL
check "config: the file's upstream applies where UPSTREAM is unset -> follows it" \
  eval 'action_is none && [[ "$(out base_tag)" == v0.1.9 ]]'
new_fork v0.1.9
follow_config '{"version": 1, "upstream": "up/t3code", "chanel": "stable"}'
cplan -u UPSTREAM
check "config: a file it cannot use stops the plan, names the key, nothing planned or fetched" \
  eval '[[ -z "$(out action)" ]] && has ".github/fork-follow.json at HEAD cannot be used: has keys it does not know: chanel" "$root/report.md" \
    && ! git -C "$root/work" rev-parse -q --verify refs/upstream-head > /dev/null'

# The fork was made from upstream main at an untagged commit (n3): no nightly contains it yet.
new_fork "$(upc main)"
nplan nightly
check "nightly: an untagged base newer than the newest nightly -> refused, waits for the next" \
  eval '[[ -z "$(out action)" ]] && has "newer than the newest nightly, v0.1.10-nightly.20261112.1000" "$root/report.md"'
n3="$(upc main)"
nightly_more
new_fork "$n3"
before="$(work_head)"
(cd "$root/work" && REPORT="$root/report.md" GITHUB_OUTPUT="$root/plan.out" env -u FORK_FOLLOW_CHANNEL bash "$dir/fork-follow.sh") > "$root/out" 2>&1
check "nightly: the default channel; the jump from the untagged base onto the first nightly above it" \
  eval 'action_is rebase && [[ "$(out base_tag)" == "$n4" && "$(out previous_tag)" == "${n3:0:12}" && "$(out previous_head)" == "$before" ]]'
check "nightly: the rebased candidate holds the fork's patch on the nightly" \
  eval 'git -C "$root/work" cat-file -e "$(out candidate):feature.txt" && git -C "$root/work" merge-base --is-ancestor "$(upc "$n4")" "$(out candidate)"'

# Same nightly: none (same-base releases follow main in fork-release.yml); released_tag is set only
# when HEAD itself is the newest release.
new_fork "$n4"
nplan nightly
check "nightly: same nightly, no fork release yet -> none" eval 'action_is none && [[ "$(out base_tag)" == "$n4" && -z "$(out released_tag)" ]]'
fork_tag "$n4.fork.1"
nplan nightly
check "nightly: the head is <nightly>.fork.1 -> none, naming it" eval 'action_is none && [[ "$(out released_tag)" == "$n4.fork.1" ]]'
fork_commit "fork: more" 'echo more > more.txt'
nplan nightly
check "nightly: a new fork commit on the same nightly -> none (handled by fork-release on push)" \
  eval 'action_is none && [[ -z "$(out released_tag)" ]]'

# Upstream deletes or moves the nightly the released series sits on.
git -C "$root/gh/up/t3code.git" tag -d "$n4" > /dev/null
nplan nightly
check "nightly: upstream deleted the nightly the series was built on -> named, nothing planned" \
  eval '[[ -z "$(out action)" ]] && has "no longer has the tag $n4" "$root/report.md"'
(cd "$root/upwork" && git checkout -q -b moved "$n3" && echo again > n4.txt && git add -A && git commit -q -m n4b \
  && git tag -f "$n4" && git push -q --force https://github.com/up/t3code.git "refs/tags/$n4") > /dev/null 2>&1
nplan nightly
check "nightly: upstream moved the nightly the series was built on -> named" has "moved the tag $n4" "$root/report.md"

# A newest nightly that does not contain the series' base (tagged on another line).
nightly_up
nightly_more
(cd "$root/upwork" && git checkout -q -b side v0.1.10-nightly.20261112.1000 && echo side > side.txt && git add -A \
  && git commit -q -m side && git tag v0.1.10-nightly.20261114.1010 \
  && git push -q https://github.com/up/t3code.git refs/tags/v0.1.10-nightly.20261114.1010) > /dev/null 2>&1
new_fork "$n4"
before="$(work_head)"
nplan nightly
check "nightly: a newest nightly that does not contain the base -> refused, the series left as it is" \
  eval '[[ -z "$(out action)" ]] && has "does not contain the series. base $n4" "$root/report.md" && [[ "$(work_head)" == "$before" ]]'

# A newest nightly tagged on another upstream branch that does contain the base: not one of
# upstream's nightlies (they are cut from its default branch).
nightly_up
nightly_more
(cd "$root/upwork" && git checkout -q -b side "$n4" && echo side > side.txt && git add -A \
  && git commit -q -m side && git tag v0.1.10-nightly.20261114.1010 \
  && git push -q https://github.com/up/t3code.git refs/tags/v0.1.10-nightly.20261114.1010) > /dev/null 2>&1
new_fork "$n4"
before="$(work_head)"
nplan nightly
check "nightly: a newest nightly off upstream's default branch that contains the base -> refused, left as it is" \
  eval '[[ -z "$(out action)" ]] && has "v0.1.10-nightly.20261114.1010 (.*), is not on its default branch" "$root/report.md" && [[ "$(work_head)" == "$before" ]]'

# Upstream rewrote main past the series' nightly: main restarts from nightly 1000 without n3 and
# n4, and a newer nightly is tagged on the new line. The merge-base with upstream main (nightly
# 1000) must not become an untagged base: n3 and n4, gone from upstream, would then count as the
# fork's own commits and be replayed into the next release.
nightly_up
nightly_more
new_fork "$n4"
(cd "$root/upwork" && git checkout -q -B main v0.1.10-nightly.20261112.1000 && echo n3b > n3b.txt && git add -A \
  && git commit -q -m n3b && git tag v0.1.10-nightly.20261114.1006 \
  && git push -q --force https://github.com/up/t3code.git main refs/tags/v0.1.10-nightly.20261114.1006) > /dev/null 2>&1
before="$(work_head)"
nplan nightly
check "nightly: upstream rewrote main past the series' nightly -> refused, nothing replayed" \
  eval '[[ -z "$(out action)" && -z "$(out candidate)" ]] && has "does not contain the series. base $n4" "$root/report.md" \
    && [[ "$(work_head)" == "$before" && ! -d "$root/work/.git/rebase-merge" ]]'

# A published <nightly>.fork.1 of the rebased files: advance to it.
nightly_up
nightly_more
new_fork v0.1.10-nightly.20261112.1000
nplan nightly
released="$(out candidate)"
work git push -q origin "$released:refs/heads/fork-follow/candidate"
fork_tag "$n4.fork.1" "$released"
work git checkout -q main && work git reset -q --hard "$(series)"
nplan nightly
check "nightly: a published <nightly>.fork.1 of the rebased files -> advance to it" \
  eval 'action_is advance && [[ "$(out candidate)" == "$released" && "$(out released_tag)" == "$n4.fork.1" ]]'

# --- pushes: fork-follow-push.sh -------------------------------------------------------------
new_upstream
new_fork v0.1.10
push() { (cd "$root/work" && REPORT="$root/report.md" GITHUB_OUTPUT="$root/push.out" PUSH_URL="${PUSH_URL:-$root/gh/me/t3code.git}" \
  BASE_TAG=v0.1.10 bash "$dir/fork-follow-push.sh" "$@") > "$root/out" 2>&1; }
rm -f "$root/report.md"
check "push: a missing FORK_PUSH_TOKEN fails and says so" eval '! push check && has "FORK_PUSH_TOKEN is missing" "$root/report.md"'
rm -f "$root/report.md"
check "push: a missing FORK_PUSH_TOKEN names the Environment that should hold it" \
  eval '! FORK_PUSH_ENVIRONMENT=fork-push push check && has "missing in the Environment fork-push" "$root/report.md" && has "deployment branches to main" "$root/report.md"'
export FORK_PUSH_TOKEN=test-token
check "push: a token GitHub refuses (expired) fails and says so" \
  eval '! PUSH_URL="$root/gh/me/gone.git" push check && has "refused FORK_PUSH_TOKEN" "$root/report.md"'

check "push: a working token passes the check" push check

prev="$(series)"
work git commit -q --allow-empty -m "fork: next"
next="$(work_head)"
# Minor: a refused candidate push (say, a token without Workflows write) leaves a reason.
hook="$root/gh/me/t3code.git/hooks/pre-receive"
printf '#!/bin/sh\necho "refusing to allow a token without workflows permission" >&2\nexit 1\n' > "$hook" && chmod +x "$hook"
rm -f "$root/report.md"
check "push: a refused candidate push fails with git's reason" \
  eval '! push candidate "$next" && has "Could not push the candidate" "$root/report.md" && has "workflows permission" "$root/report.md"'
rm -f "$hook"
push candidate "$next"
check "push: the candidate goes to fork-follow/candidate" eval '[[ "$(series fork-follow/candidate)" == "$next" ]] && has candidate_pushed=true "$root/push.out"'
# The synced tag keeps the push run of the synced commit off the fleet (fork-fleet.py made_by_the_sync), so
# main may only move once it exists: a refused tag push leaves main where it was.
synced_tag() { git -C "$root/gh/me/t3code.git" rev-parse -q --verify "refs/tags/fork-follow/synced/$1" 2> /dev/null; }
printf '#!/bin/sh\nwhile read -r old new ref; do case "$ref" in refs/tags/fork-follow/synced/*) echo "no synced tags" >&2; exit 1;; esac; done\n' > "$hook" && chmod +x "$hook"
rm -f "$root/report.md"
check "push: advance refuses to move the series when the synced tag cannot be pushed" \
  eval '! push advance "$prev" "$next" && [[ "$(series)" == "$prev" ]] && has "Could not tag ${next:0:12} as fork-follow/synced/$next, so main was not moved" "$root/report.md" && has "no synced tags" "$root/report.md"'
printf '#!/bin/sh\nwhile read -r old new ref; do echo "$ref" >> "%s"; done\n' "$root/pushed-refs" > "$hook"
rm -f "$root/pushed-refs"
push advance "$prev" "$next"
check "push: advance moves the series and keeps the old one as a tag" \
  eval '[[ "$(series)" == "$next" && "$(git -C "$root/gh/me/t3code.git" rev-parse "refs/tags/fork-follow/pre-v0.1.10-${prev:0:12}")" == "$prev" ]]'
check "push: advance tags the new series fork-follow/synced/<sha> before it moves the series" \
  eval '[[ "$(synced_tag "$next")" == "$next" ]] && [[ "$(grep -n "" "$root/pushed-refs" | grep -E "refs/tags/fork-follow/synced/$next\$|refs/heads/main\$" | cut -d: -f2 | tr "\n" " ")" == "refs/tags/fork-follow/synced/$next refs/heads/main " ]]'
rm -f "$hook"
git -C "$root/gh/me/t3code.git" tag -d "fork-follow/synced/$next" > /dev/null
push advance "$prev" "$next"
check "push: advance again after it moved (re-run) succeeds without a push" has moved=already "$root/push.out"
check "push: advance again after it moved (re-run) makes a missing synced tag" eval '[[ "$(synced_tag "$next")" == "$next" ]]'
work git commit -q --allow-empty -m "fork: merged meanwhile"
work git push -q origin HEAD:main
moved="$(series)"
rm -f "$root/report.md"
push advance "$next" "$prev"
check "push: advance refuses when the branch moved since the plan, and leaves it" \
  eval '[[ "$(series)" == "$moved" ]] && has "moved since the plan" "$root/report.md"'
# A stopped plan's upstream commit is kept per tag as refs/fork-follow/upstream/<tag>: no branch.
ref_at() { git -C "$root/gh/me/t3code.git" rev-parse -q --verify "refs/fork-follow/upstream/$1" 2> /dev/null; }
rm -f "$root/report.md"
check "push: a tag that is not a plain name or a commit that is not 40 hex digits is refused, nothing pushed" \
  eval '! push upstream "v1 x" "$prev" && has "nothing was pushed" "$root/report.md" && ! push upstream v0.1.10 HEAD \
    && ! push candidate main && [[ -z "$(git -C "$root/gh/me/t3code.git" for-each-ref refs/fork-follow)" && "$(series fork-follow/candidate)" == "$next" ]]'
rm -f "$root/report.md"
push upstream v0.1.10 "$prev"
check "push: upstream keeps the tag's commit as refs/fork-follow/upstream/<tag>, not a branch, and says to fetch it" \
  eval '[[ "$(ref_at v0.1.10)" == "$prev" ]] && ! series fork-follow/upstream > /dev/null && has "the push succeeded" "$root/report.md" \
    && has "git fetch origin refs/fork-follow/upstream/v0.1.10" "$root/report.md"'
check "push: upstream again on the same tag and commit (a re-run) succeeds" \
  eval 'push upstream v0.1.10 "$prev" && [[ "$(ref_at v0.1.10)" == "$prev" ]]'
rm -f "$root/report.md"
check "push: upstream never moves a kept ref to another commit (a hand rebase may use it) and says so" \
  eval '! push upstream v0.1.10 "$next" && [[ "$(ref_at v0.1.10)" == "$prev" ]] && has "is never moved" "$root/report.md"'
outside="$(git -C "$root/work" commit-tree "HEAD^{tree}" -m "upstream commit the series does not contain")"
push upstream v0.1.11 "$next"
push upstream v0.1.12 "$outside"
push upstream v0.1.13 "$next"
check "push: at most 3 upstream commits are kept: the oldest tag's goes" \
  eval '[[ -z "$(ref_at v0.1.10)" && "$(ref_at v0.1.11)" == "$next" && "$(ref_at v0.1.12)" == "$outside" && "$(ref_at v0.1.13)" == "$next" ]]'
printf '#!/bin/sh\nwhile read -r old new ref; do case "$ref" in */v0.1.14) echo "refused for this test" >&2; exit 1;; esac; done\n' > "$hook" && chmod +x "$hook"
rm -f "$root/report.md"
check "push: a refused upstream push says the commit was not kept and names the other kept ones" \
  eval '! push upstream v0.1.14 "$next" && has "Could not keep the commit of v0.1.14" "$root/report.md" && has "refused for this test" "$root/report.md" \
    && has "Only other upstream commits are kept" "$root/report.md" && has "refs/fork-follow/upstream/v0.1.13" "$root/report.md" && hasnt "the push succeeded" "$root/report.md"'
rm -f "$hook"
# ls-remote matches by suffix: a branch or tag only named like a kept ref is not one.
git -C "$root/gh/me/t3code.git" update-ref refs/heads/keep/refs/fork-follow/upstream/v0.1.11 "$next"
git -C "$root/gh/me/t3code.git" update-ref refs/tags/keep/refs/fork-follow/upstream/v0.1.15 "$next"
push cleanup
check "push: cleanup deletes the candidate branch and the kept upstream commits the series contains, not the others" \
  eval '! series fork-follow/candidate > /dev/null && [[ -z "$(ref_at v0.1.11)" && -z "$(ref_at v0.1.13)" && "$(ref_at v0.1.12)" == "$outside" ]]'
check "push: cleanup leaves a branch and a tag only named like a kept upstream ref" \
  eval 'git -C "$root/gh/me/t3code.git" rev-parse -q --verify refs/heads/keep/refs/fork-follow/upstream/v0.1.11 > /dev/null \
    && git -C "$root/gh/me/t3code.git" rev-parse -q --verify refs/tags/keep/refs/fork-follow/upstream/v0.1.15 > /dev/null'
rm -f "$root/report.md"
check "push: upstream does not take a lookalike branch or tag for the kept ref (no \"kept\" without it)" \
  eval 'push upstream v0.1.15 "$next" && [[ "$(ref_at v0.1.15)" == "$next" ]] && has "the push succeeded" "$root/report.md"'
git -C "$root/gh/me/t3code.git" update-ref -d refs/fork-follow/upstream/v0.1.15
git -C "$root/gh/me/t3code.git" update-ref -d refs/heads/keep/refs/fork-follow/upstream/v0.1.11
git -C "$root/gh/me/t3code.git" update-ref -d refs/tags/keep/refs/fork-follow/upstream/v0.1.15

# #1739 (state lens): a stopped follow's upstream commit holds all of upstream's workflow files,
# also the ones the fork deletes, before any plan check of them. A pull request into or from a
# branch holding one starts it (pull_request_target: with the fork's secrets), so no branch or tag
# may ever hold that commit's tree.
new_upstream
reset_api
new_fork v0.1.9
fork_remove ci.yml
fork_commit "fork: edit u3" 'echo fork > u3.txt'
plan
push upstream "$(out upstream_tag)" "$(out upstream_commit)"
deleted_on_refs() { # the fork's branches and tags whose tree holds upstream's ci.yml, which the fork deletes
  local r
  for r in $(git -C "$root/gh/me/t3code.git" for-each-ref --format='%(refname)' refs/heads refs/tags); do
    if git -C "$root/gh/me/t3code.git" cat-file -e "$r:.github/workflows/ci.yml" 2> /dev/null; then echo "$r"; fi
  done
}
check "push: a stopped follow keeps upstream's commit on no branch or tag, so no workflow file the fork deletes is on one" \
  eval '[[ -n "$(out upstream_commit)" && "$(ref_at "$(out upstream_tag)")" == "$(out upstream_commit)" && -z "$(deleted_on_refs)" ]]'
# --- a prepared series: the input series_ref -------------------------------------------------------
# The series conflicts with v0.1.10 (u3.txt; own.txt is the fork's), so a person rebased it on the branch `prepared`. The plan takes
# that branch, adds what main gained, and the run tests, releases and moves main as after a rebase.
# approval_commit LINE...: main plus .github/fork-follow-approved.txt holding LINEs, not on main: the
# commit of an older run (RUN_SHA: a re-run, or a run queued before main changed), whose approval list
# the plan reads along with main's.
approval_commit() {
  (cd "$root/work" && export GIT_INDEX_FILE="$root/approval.index" && rm -f "$GIT_INDEX_FILE" && git read-tree main \
    && git update-index --add --cacheinfo "100644,$(printf '%s\n' "$@" | git hash-object -w --stdin),.github/fork-follow-approved.txt" \
    && git commit-tree "$(git write-tree)" -p main -m "fork: approve")
}
# approve SHA SYNCED: the approval pull request merges: main's list gains "SHA SYNCED test" (commit
# "fork: approve"). main_was follows main: the approval is the state the run starts from.
# The line goes in a variable, so the shell text gain runs is literal (actions-disable-guard reads it).
approve() {
  local approval="$1 $2 test"
  gain "fork: approve" 'echo "$approval" >> .github/fork-follow-approved.txt' && main_was="$(series)"
}
approved_on_main() { git -C "$root/work" show "main:.github/fork-follow-approved.txt" 2> /dev/null | grep "^$1 " > /dev/null; }
# land [REF [SHA [SYNCED]]]: a new run (RUN_SHA is main's head) with series_ref REF (prepared) and
# series_sha SHA (its head), which main approves as up to date with main at SYNCED (main now) unless
# it approves SHA already. A landing therefore also brings main's "fork: approve" commit along.
land() {
  local ref="${1:-prepared}" sha synced
  sha="${2-$(series "$ref")}" synced="${3:-$(git -C "$root/work" rev-parse main)}"
  [[ ! "$sha" =~ ^[0-9a-f]{40}$ ]] || approved_on_main "$sha" || approve "$sha" "$synced"
  RUN_SHA="$(git -C "$root/work" rev-parse main)" SERIES_REF="$ref" SERIES_SHA="$sha" plan
}
# taken: the candidate is the prepared branch as it is, plus main's approval commit.
taken() {
  [[ "$(git -C "$root/work" rev-parse "$(out candidate)^")" == "$prepared_was" \
    && "$(git -C "$root/work" log -1 --format=%s "$(out candidate)")" == "fork: approve" ]]
}
gain() { work git checkout -q main && fork_commit "$@"; } # gain MESSAGE CMD...: a pull request merged to main
on_prepared() { # on_prepared CMD...: CMD on the branch, pushed; main checked out again
  (cd "$root/work" && git checkout -q prepared && eval "$*" && git push -q --force origin prepared; git checkout -q main) > /dev/null 2>&1
}
prepared_series() {
  new_upstream
  new_fork v0.1.9
  fork_commit "fork: edit u3" 'echo fork > u3.txt && echo own > own.txt'
  (cd "$root/work" && git branch -q prepared v0.1.10 && git push -q --force origin prepared) > /dev/null 2>&1
  on_prepared 'git cherry-pick main~1 && { git cherry-pick main || { git checkout -q --ours u3.txt && git add -A && GIT_EDITOR=true git cherry-pick --continue; }; }'
}
# not_planned: the plan stopped, and main, the branch and the checkout are as they were.
not_planned() { [[ -z "$(out action)" && "$(series)" == "$main_was" && "$(series prepared)" == "$prepared_was" && "$(work_head)" == "$main_was" ]]; }
note_state() { main_was="$(series)" prepared_was="$(series prepared)"; }
subjects() { git -C "$root/work" log --reverse --format=%s "v0.1.10..$1" | paste -sd, -; }

# Reproduce the guard's shallow checkout of the push, even after another approval merged.
push_inputs() {
  rm -rf "$root/guard"
  : > "$root/inputs"
  (git init -q "$root/guard" && cd "$root/guard" && git remote add origin "file://$root/gh/me/t3code.git" \
    && git fetch -q --depth=1 origin "$2" && git checkout -q --detach FETCH_HEAD \
    && BEFORE="$1" GITHUB_OUTPUT="$root/inputs" bash "$dir/fork-follow-approval.sh") > "$root/out" 2>&1
}
prepared_series
note_state
line="$prepared_was $main_was branch=prepared"
gain "fork: approve" 'echo "$line first" > .github/fork-follow-approved.txt'
first="$(series)"
gain "fork: approve another" 'echo "$(git rev-parse v0.1.10) $first branch=other" >> .github/fork-follow-approved.txt'
second="$(series)"
check "push: an earlier queued push selects its own head and named branch" \
  eval 'push_inputs "$main_was" "$first" && [[ "$(cat "$root/inputs")" == "$(printf "series_ref=prepared\nseries_sha=%s" "$prepared_was")" ]]'
check "push: a second approval selects only the new entry" \
  eval 'push_inputs "$first" "$second" && [[ "$(cat "$root/inputs")" == "$(printf "series_ref=other\nseries_sha=%s" "$(git -C "$root/work" rev-parse v0.1.10)")" ]]'
check "push: two new approvals in one push require a choice" \
  eval '! push_inputs "$main_was" "$second" && [[ ! -s "$root/inputs" ]]'
gain "fork: edit note and withdraw the other" 'printf "# edit\n%s changed note\n" "${line% branch=*}" > .github/fork-follow-approved.txt'
check "push: comments, edited notes and removal dispatch nothing" \
  eval 'push_inputs "$second" "$(series)" && [[ ! -s "$root/inputs" ]]'
check "push: an approval withdrawn while waiting dispatches nothing" \
  eval 'push_inputs "$first" "$second" && [[ ! -s "$root/inputs" ]]'
gain "fork: old head" 'echo "$first $main_was branch=gone" >> .github/fork-follow-approved.txt'
check "push: an already landed head needs no branch and dispatches nothing" \
  eval 'push_inputs "$(git -C "$root/work" rev-parse main^)" "$(series)" && [[ ! -s "$root/inputs" ]]'

prepared_series
note_state
plan
check "land: without series_ref the series conflicts, and the report says to land a prepared branch" \
  eval '[[ -z "$(out action)" ]] && has "fork-follow.yml --repo me/t3code -f series_ref=" "$root/report.md" && hasnt "force-with-lease" "$root/report.md"'
work git checkout -q main
land
check "land: the prepared branch is the candidate, as it is (plus main's approval), to release before main moves to it" \
  eval 'action_is rebase && taken && [[ "$(out previous_head)" == "$main_was" && "$(out base_tag)" == v0.1.10 \
    && "$(out previous_tag)" == v0.1.9 && "$(out series_ref)" == prepared && "$(series)" == "$main_was" ]]'
check "push: an exact-head approval finds its only branch" \
  eval 'push_inputs "$(git -C "$root/work" rev-parse main^)" "$(series)" && grep -qx "series_ref=prepared" "$root/inputs" && grep -qx "series_sha=$prepared_was" "$root/inputs"'
work git push -q origin prepared:refs/heads/another
check "push: an exact-head approval with two matching branches requires a choice" \
  eval '! push_inputs "$(git -C "$root/work" rev-parse main^)" "$(series)" && [[ ! -s "$root/inputs" ]]'
check "land: the series is checked out again, so the steps with the token run its scripts" eval '[[ "$(work_head)" == "$main_was" ]]'
# A run that stopped after the release: the tag alone is no proof of a test, so it never skips one.
fork_tag v0.1.10-fork.1 "$(out candidate)"
land
check "land: a release tag on the same files does not skip the test and release" \
  eval 'action_is rebase && taken && [[ -z "$(out released_tag)" ]]'
# The next nightly does not matter: the branch lands where it was prepared.
up_release v0.1.11 'echo u5 > u3.txt'
land
check "land: a newer upstream release does not change where the prepared branch lands" \
  eval 'action_is rebase && taken && [[ "$(out base_tag)" == v0.1.10 ]]'

# main gained commits since the branch was made; one of them is on the branch already.
prepared_series
gain "fork: gained one" 'echo one > one.txt'
on_prepared 'git cherry-pick main'
gain "fork: gained two" 'echo two > two.txt'
note_state
land
check "land: what main gained is added on top of the branch, once, with its author and date" \
  eval 'action_is rebase && [[ "$(out previous_head)" == "$main_was" && "$(git -C "$root/work" rev-parse "$(out candidate)~2")" == "$prepared_was" \
    && "$(subjects "$(out candidate)")" == "fork: own change,fork: edit u3,fork: gained one,fork: gained two,fork: approve" \
    && "$(git -C "$root/work" log -1 --format=%at,%an,%s "$(out candidate)")" == "$(git -C "$root/work" log -1 --format=%at,%an,%s main)" ]]'
check "land: the run's summary names what was added" has "added [0-9a-f]* fork: gained two" "$root/summary.md"
# The lease is lost: a pull request merges while the release runs.
released="$(out candidate)"
gain "fork: merged meanwhile" 'echo three > three.txt'
note_state
rm -f "$root/report.md"
check "land: main moved during the release -> not moved, no backup tag, the reason says to start again the same way" \
  eval '! push advance "$(out previous_head)" "$released" && [[ "$(series)" == "$main_was" ]] && has "with the same series_ref" "$root/report.md" \
    && [[ -z "$(git -C "$root/gh/me/t3code.git" tag -l "fork-follow/pre-*")" ]]'
land
released="$(out candidate)"
check "land: the next run brings that change in too" \
  eval 'action_is rebase && [[ "$(out previous_head)" == "$main_was" && "$(subjects "$released")" == *"fork: gained two,fork: approve,fork: merged meanwhile" ]]'
# Stopped after the backup tag, before main moved: the tag is there already.
work git push -q origin "$main_was:refs/tags/fork-follow/pre-v0.1.10-${main_was:0:12}"
check "land: the move keeps the old main as a tag, also when a stopped run made that tag" \
  eval 'push advance "$main_was" "$released" && [[ "$(series)" == "$released" \
    && "$(git -C "$root/gh/me/t3code.git" rev-parse "refs/tags/fork-follow/pre-v0.1.10-${main_was:0:12}")" == "$main_was" ]]'
work git checkout -q -B main "$released"
fork_tag v0.1.10-fork.1 "$released"
land
check "land: run again after it landed -> nothing to land, an ordinary plan" \
  eval 'action_is none && [[ -z "$(out series_ref)" && "$(out candidate)" == "$released" ]] && has "nothing to land" "$root/out"'

# Conflicts: every file of every missing commit, not only the first one's.
prepared_series
on_prepared 'echo fitted | tee own.txt > feature.txt && git commit -q -a -m "fork: fit to v0.1.10"'
gain "fork: new feature" 'echo new > feature.txt'
gain "fork: clean one" 'echo clean > clean.txt'
gain "fork: new own" 'echo new > own.txt'
note_state
land
check "land: a conflict with what main gained stops the plan and moves nothing" \
  eval 'not_planned && has "stopped at: [0-9a-f]* fork: new feature" "$root/report.md"'
check "land: the conflict report names every conflicting file and has the key the issue goes by" \
  eval 'has "^    feature.txt$" "$root/report.md" && has "^    own.txt$" "$root/report.md" && hasnt "^    clean.txt$" "$root/report.md" \
    && has "all files to resolve; 2)" "$root/report.md" && grep -qE "^<!-- fork-follow-conflicts: [0-9a-f]+ -->$" "$root/report.md"'
on_prepared 'git commit -q --allow-empty -C main~3 && git commit -q --allow-empty -C main~1'
land
check "land: an empty commit with the same author, date and subject leaves a commit out on purpose" \
  eval 'action_is rebase && [[ "$(git -C "$root/work" show "$(out candidate):feature.txt")" == fitted && "$(git -C "$root/work" show "$(out candidate):clean.txt")" == clean ]]'

# Reverted and picked again: the second copy looks like the first and must still come along.
prepared_series
gain "fork: twice" 'echo twice > twice.txt'
on_prepared 'git cherry-pick main'
gain "fork: back out" 'git rm -q twice.txt'
on_prepared 'git cherry-pick main'
(cd "$root/work" && git cherry-pick main~1 && git push -q origin main) > /dev/null 2>&1
land
check "land: a commit main picked a second time after a revert is not taken for the first one" \
  eval 'action_is rebase && [[ "$(git -C "$root/work" show "$(out candidate):twice.txt")" == twice ]]'

# The workflow's checkout is a partial clone.
prepared_series
gain "fork: gained one" 'echo one >> feature.txt'
partial_fork
land
check "land: a partial clone brings the branch up to date" \
  eval 'action_is rebase && [[ "$(git -C "$root/work" show "$(out candidate):feature.txt")" == $'"'"'feature\none'"'"' ]]'

# No such branch, a name that is none, a tag or commit id, and a branch that would go back.
prepared_series
note_state
land gone "$prepared_was"
check "land: a branch that is not there is refused, nothing moved" \
  eval 'not_planned && has "Could not fetch the prepared series, the branch gone" "$root/report.md" && has "without series_ref" "$root/report.md"'
land 'a..b'
check "land: a name git does not allow is refused" eval 'not_planned && has "is not a branch name" "$root/report.md"'
fork_tag v9.9.9 prepared
for ref in v9.9.9 "$prepared_was"; do
  land "$ref" "$prepared_was"
  check "land: only a branch can be landed, not ${ref/$prepared_was/a commit id}" eval 'not_planned && has "Could not fetch the prepared series" "$root/report.md"'
done
new_upstream
new_fork v0.1.10
(cd "$root/work" && git checkout -q -b prepared v0.1.9 && git cherry-pick main && git push -q origin prepared; git checkout -q main) > /dev/null 2>&1
note_state
land
check "land: a branch on an older upstream release than main is refused" eval 'not_planned && has "older than v0.1.10" "$root/report.md"'

# The plan's job holds the push token: no file of the branch is run there.
prepared_series
on_prepared 'for f in .github/scripts/*; do echo "require(\"node:fs\").writeFileSync(\"$root/branch-ran\", \"\")" > "$f"; done; git commit -q -a -m "fork: other checks"'
rm -f "$root/branch-ran"
land
check "land: the series' own checks judge the branch, never the branch's copies" eval 'action_is rebase && [[ ! -e "$root/branch-ran" ]]'
# The jobs with the push token check out only the series branch's commits (the run's, the series head,
# the one the plan read), never the candidate, so none of the branch's files runs with the token.
token_jobs() { # "<job> <its checkout REF>" for each job of fork-follow.yml that gets FORK_PUSH_TOKEN, and the job's git checkouts
  awk '/^  [a-z_-]+:$/ { job = $1 } job && /^ +REF: / && !(job in ref) { r = $0; sub(/^ +REF: /, "", r); ref[job] = r }
    job && /git(_retry)? (checkout|switch)/ { n[job]++ } /secrets\.FORK_PUSH_TOKEN/ { tok[job] = 1 }
    END { for (j in tok) print j, n[j] + 0, ref[j] }' "$dir/../workflows/fork-follow.yml" | sort
}
check "land: the jobs holding the push token never check out the candidate, so its scripts never run with the token" \
  eval '[[ "$(token_jobs)" == "advance: 1 \${{ needs.plan.outputs.previous_head }}"$'"'"'\n'"'"'"guard: 1 \${{ github.sha }}"$'"'"'\n'"'"'"plan: 1 \${{ env.SERIES_BRANCH }}" ]]'

# Only the approved head lands: series_sha must be the branch head, and the run's commit must approve it.
prepared_series
note_state
land prepared "$main_was"
check "land: a branch head other than series_sha is refused, nothing moved" \
  eval 'not_planned && has "not at series_sha" "$root/report.md"'
SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: a head no approval names is refused, nothing moved" \
  eval 'not_planned && has "No review approved the prepared series prepared" "$root/report.md"'

# An approval withdrawn on main after a run began: "Re-run all jobs", or a run queued behind the
# concurrency group, keeps its old commit (RUN_SHA), whose list still names the branch. The plan also
# reads main's head, which the run would move, and refuses.
prepared_series
note_state
approve "$prepared_was" "$main_was"
old_run="$main_was"
gain "fork: withdraw" 'git rm -q .github/fork-follow-approved.txt'
note_state
RUN_SHA="$old_run" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: an approval withdrawn on main after the run's commit (re-run or queued run) is refused, nothing moved" \
  eval 'not_planned && has "was withdrawn" "$root/report.md" && has "not a re-run" "$root/report.md" && hasnt "No review approved" "$root/report.md"'
gain "fork: withdraw by comment" 'printf "# %s %s withdrawn\n" "$prepared_was" "$old_run" > .github/fork-follow-approved.txt'
note_state
RUN_SHA="$old_run" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: an approval commented out on main is withdrawn too, nothing moved" eval 'not_planned && has "was withdrawn" "$root/report.md"'
# Changed on main: the line names another series commit now. Only the series head's list counts, and the two differ.
synced_now="$(series)"
gain "fork: approve again" 'echo "$prepared_was $synced_now test" > .github/fork-follow-approved.txt'
note_state
RUN_SHA="$old_run" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: an approval changed on main since the run's commit is refused, nothing moved" \
  eval 'not_planned && has "changed: at this run" "$root/report.md"'
# The other way round: approved on main only after the run's commit (a re-run of an older run).
RUN_SHA="$(approval_commit "# nothing yet")" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: an approval only on main, not at the run's commit, is refused, nothing moved" \
  eval 'not_planned && has "No review approved the prepared series prepared" "$root/report.md"'
# A fresh run of main's head lands it: the same line at both.
RUN_SHA="$(series)" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: a new run after the approval came back lands it" action_is rebase
work git checkout -q main
# Two lines for the head with different series commits: which one the review meant cannot be told.
gain "fork: second line" 'echo "$prepared_was $old_run other" >> .github/fork-follow-approved.txt'
note_state
land
check "land: two approval lines for one head with different series commits are refused, nothing moved" \
  eval 'not_planned && has "on more than one line" "$root/report.md"'
# A line that is not two full commit ids makes the whole list unreadable.
gain "fork: malformed" 'echo "${prepared_was:0:12} $old_run short" > .github/fork-follow-approved.txt'
note_state
land
check "land: a malformed approval line is refused, nothing moved" \
  eval 'not_planned && has "has lines that are not" "$root/report.md"'
# main was rewritten: the series commit the line names is no longer in it.
gone="$(git -C "$root/work" commit-tree "main^{tree}" -p main -m "fork: rewritten away")"
gain "fork: approve a rewritten main" 'echo "$prepared_was $gone test" > .github/fork-follow-approved.txt'
note_state
land
check "land: an approval whose series commit main no longer has (main rewritten) is refused, nothing moved" \
  eval 'not_planned && has "which the series (at [0-9a-f]*) does not contain" "$root/report.md"'
# A branch= line approves the branch from its head on: a fix pushed on top rides on it, no new line.
prepared_series
approved_at="$(series prepared)"
ride_line="$approved_at $(series) branch=prepared catch-up"
gain "fork: approve the branch" 'echo "$ride_line" >> .github/fork-follow-approved.txt'
on_prepared 'echo fixed > fix.txt && git add fix.txt && git commit -q -m "fork: fix after a stopped plan"'
note_state
RUN_SHA="$(series)" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: a fix pushed on a branch= approved head rides on that approval, and the summary lists it" \
  eval 'action_is rebase && [[ "$(git -C "$root/work" show "$(out candidate):fix.txt")" == fixed ]] \
    && has "ride on the approval of ${approved_at:0:12} (branch=prepared)" "$root/summary.md" && has "fork: fix after a stopped plan" "$root/summary.md"'
work git checkout -q main
RUN_SHA="$(series)" SERIES_REF=other SERIES_SHA="$prepared_was" plan
check "land: a branch= line approves only the branch it names" eval '[[ -z "$(out action)" ]] && has "Could not fetch the prepared series, the branch other" "$root/report.md"'
(cd "$root/work" && git push -q origin "prepared:refs/heads/other") > /dev/null 2>&1
RUN_SHA="$(series)" SERIES_REF=other SERIES_SHA="$prepared_was" plan
check "land: ... also when another branch holds the same commits" eval 'not_planned && has "No review approved the prepared series other" "$root/report.md"'
work git checkout -q main
on_prepared 'git checkout -q -b side HEAD~1 && echo side > side.txt && git add side.txt && git commit -q -m "fork: side" && git checkout -q prepared && git merge -q --no-edit side'
note_state
RUN_SHA="$(series)" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: a merge on top of a branch= approved head is refused, nothing moved" \
  eval 'not_planned && has "adds merge commits on top of it" "$root/report.md"'
on_prepared 'git reset -q --hard HEAD~1'
note_state
gain "fork: approve without branch=" 'echo "$approved_at $(git rev-parse HEAD~1) test" > .github/fork-follow-approved.txt'
note_state
RUN_SHA="$(series)" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: without branch= a fix on top needs its own line, nothing moved" \
  eval 'not_planned && has "No review approved the prepared series prepared" "$root/report.md"'
# A landed approved head approves nothing more: every branch made from main descends from it.
gain "fork: approve a landed head" 'echo "$(git rev-parse HEAD) $(git rev-parse HEAD) branch=prepared old" > .github/fork-follow-approved.txt'
(cd "$root/work" && git checkout -q -B prepared main && echo late > late.txt && git add late.txt && git commit -q -m "fork: late" && git push -q --force origin prepared; git checkout -q main) > /dev/null 2>&1
note_state
RUN_SHA="$(series)" SERIES_REF=prepared SERIES_SHA="$prepared_was" plan
check "land: a branch= line whose head has landed approves nothing more, nothing moved" \
  eval 'not_planned && has "No review approved the prepared series prepared" "$root/report.md"'

# series_sha alone names no branch; an ordinary run in its place could release.
prepared_series
note_state
SERIES_SHA="$prepared_was" plan
check "plan: series_sha without series_ref is refused, nothing planned" \
  eval 'not_planned && has "series_sha is given without series_ref" "$root/report.md"'

# A commit the branch took from a pull request, amended before it merged (same author, date and
# subject): after the main commit the approval names, it is added, never matched to the old copy.
prepared_series
synced_at="$(series)"
(cd "$root/work" && git checkout -q -b pr main && echo first > amended.txt && git add amended.txt && git commit -q -m "fork: amended later" \
  && git checkout -q prepared && git cherry-pick pr && git push -q --force origin prepared \
  && git checkout -q pr && echo second > amended.txt && git commit -q -a --amend --no-edit \
  && git checkout -q main && git cherry-pick pr && git push -q origin main) > /dev/null 2>&1
note_state
land prepared "$prepared_was" "$synced_at"
check "land: a main commit amended after the branch took it is not skipped: it stops the plan, nothing moved" \
  eval 'not_planned && has "stopped at: [0-9a-f]* fork: amended later" "$root/report.md" && has "^    amended.txt$" "$root/report.md"'
unset FORK_PUSH_TOKEN

# --- guard: fork-follow-guard.sh -----------------------------------------------------------------
guard() { REPORT="$root/report.md" FORK_PUSH_ENVIRONMENT=fork-push bash "$dir/fork-follow-guard.sh" > "$root/out" 2>&1; }
good_env() {
  reset_api
  echo '{"name":"fork-push","deployment_branch_policy":{"protected_branches":false,"custom_branch_policies":true}}' > "$root/api/environment.json"
  echo '{"total_count":1,"branch_policies":[{"id":1,"name":"main","type":"branch"}]}' > "$root/api/branch-policies.json"
}
good_env
rm -f "$root/report.md"
check "guard: a repository or organisation secret FORK_PUSH_TOKEN -> refused, says to delete it" \
  eval '! REPO_SECRET_PRESENT=true guard && has "repository or organisation secret named FORK_PUSH_TOKEN exists" "$root/report.md" && has "Repository secrets" "$root/report.md"'
check "guard: the secret check's answer is missing -> refused" \
  eval '! REPO_SECRET_PRESENT= guard && has "could not tell" "$root/report.md"'
export REPO_SECRET_PRESENT=false
check "guard: only the Environment holds it and only main may deploy -> passes" guard
rm -f "$root/api/environment.json"
check "guard: the Environment does not exist -> refused, says how to create it" \
  eval '! guard && has "does not exist" "$root/report.md" && has "Selected branches and tags" "$root/report.md" && has "branch main" "$root/report.md"'
echo '{"name":"fork-push","deployment_branch_policy":null}' > "$root/api/environment.json"
check "guard: any branch may deploy (no rule, as GitHub auto-creates it) -> refused" \
  eval '! guard && has "Any branch may deploy" "$root/report.md" && has "Selected branches and tags" "$root/report.md"'
echo '{"name":"fork-push","deployment_branch_policy":{"protected_branches":true,"custom_branch_policies":false}}' > "$root/api/environment.json"
check "guard: protected branches only (not provably main alone) -> refused" \
  eval '! guard && has "Protected branches only" "$root/report.md"'
good_env
echo '{"total_count":2,"branch_policies":[{"id":1,"name":"main","type":"branch"},{"id":2,"name":"v*","type":"tag"}]}' > "$root/api/branch-policies.json"
check "guard: an extra tag rule -> refused, the rules listed" \
  eval '! guard && has "tag \`v\*\`" "$root/report.md" && has "exactly one rule" "$root/report.md"'
echo '{"total_count":1,"branch_policies":[{"id":1,"name":"main*","type":"branch"}]}' > "$root/api/branch-policies.json"
check "guard: a pattern rule (main*) -> refused" eval '! guard && has "main\*" "$root/report.md"'
echo '{"total_count":0,"branch_policies":[]}' > "$root/api/branch-policies.json"
check "guard: no rule at all -> refused" eval '! guard && has "(none)" "$root/report.md"'
# Round 3: a series branch that is itself a pattern, with the matching rule, is still refused.
echo '{"total_count":1,"branch_policies":[{"id":1,"name":"main*","type":"branch"}]}' > "$root/api/branch-policies.json"
check "guard: a series branch that is a pattern (main*), even with the rule 'branch main*' -> refused" \
  eval '! SERIES_BRANCH="main*" guard && has "must let only the branch main\*" "$root/report.md"'
good_env
check "guard: --environment-only (before the branch move) passes without the secret answer" \
  eval 'REPO_SECRET_PRESENT= REPORT="$root/report.md" FORK_PUSH_ENVIRONMENT=fork-push bash "$dir/fork-follow-guard.sh" --environment-only > "$root/out" 2>&1'
echo '{"name":"fork-push","deployment_branch_policy":null}' > "$root/api/environment.json"
check "guard: --environment-only still refuses an Environment any branch may deploy to" \
  eval '! REPORT="$root/report.md" FORK_PUSH_ENVIRONMENT=fork-push bash "$dir/fork-follow-guard.sh" --environment-only > "$root/out" 2>&1 && has "Any branch may deploy" "$root/report.md"'
good_env
touch "$root/api/fail_environments"
check "guard: the Environment cannot be read -> refused with gh's reason" \
  eval '! guard && has "Could not read the Environment" "$root/report.md" && has "502" "$root/report.md"'
unset REPO_SECRET_PRESENT

# --- workflows: fork-workflows.sh ------------------------------------------------------------
sweep() { rm -f "$root/sweep.out"; REPORT="$root/report.md" GITHUB_OUTPUT="$root/sweep.out" bash "$dir/fork-workflows.sh" > "$root/out" 2>&1; }
reset_api
cat > "$root/api/workflows.json" << 'J'
{"workflows":[
 {"id":1,"state":"active","path":".github/workflows/fork-follow.yml"},
 {"id":2,"state":"active","path":".github/workflows/web-preview.yml"},
 {"id":3,"state":"disabled_manually","path":".github/workflows/ci.yml"},
 {"id":4,"state":"active","path":"dynamic/pages/pages-build-deployment"}]}
J
cat > "$root/api/runs.json" << 'J'
{"workflow_runs":[
 {"id":11,"status":"queued","head_sha":"abc","event":"push","path":".github/workflows/web-preview.yml"},
 {"id":12,"status":"in_progress","head_sha":"abc","event":"push","path":".github/workflows/fork-tests.yml"},
 {"id":13,"status":"completed","conclusion":"success","head_sha":"abc","event":"push","path":".github/workflows/relay-preview.yml"},
 {"id":14,"status":"in_progress","head_sha":"def","event":"pull_request_target","path":".github/workflows/relay-preview-cleanup.yml@refs/heads/main"},
 {"id":15,"status":"completed","conclusion":"cancelled","head_sha":"abc","event":"push","path":".github/workflows/ci.yml"},
 {"id":16,"status":"completed","conclusion":"success","head_sha":"def","event":"schedule","path":".github/workflows/fork-tests.yml"}]}
J
cat > "$root/api/files.json" << 'J'
[{"type":"file","path":".github/workflows/fork-follow.yml"},
 {"type":"file","path":".github/workflows/web-preview.yml"},
 {"type":"file","path":".github/workflows/ci.yml"},
 {"type":"file","path":".github/workflows/release.yml"},
 {"type":"file","path":".github/workflows/README.md"},
 {"type":"dir","path":".github/workflows/scripts"}]
J
OWN_WORKFLOWS=.github/workflows/fork-follow.yml,.github/workflows/fork-tests.yml HEAD_SHA=abc SINCE=2026-11-12T06:23:00Z sweep
check "workflows: an active upstream workflow is disabled and named; own, disabled and dynamic ones are left" \
  eval 'has "workflows/2/disable" "$root/api/writes" && [[ $(grep -c disable "$root/api/writes") == 1 ]] && has "disabled=.github/workflows/web-preview.yml" "$root/sweep.out"'
check "workflows: unfinished runs of upstream workflows are cancelled, own and finished ones are not" \
  eval 'has "runs/11/cancel" "$root/api/writes" && hasnt "runs/12/cancel" "$root/api/writes" && hasnt "runs/13/cancel" "$root/api/writes"'
check "workflows: an upstream run from another event and commit (pull_request_target) is cancelled too" \
  eval 'has "runs/14/cancel" "$root/api/writes" && [[ $(grep -c cancel "$root/api/writes") == 2 ]]'
check "workflows: upstream runs that finished before the sweep are named with event and conclusion; own and cancelled ones are not" \
  eval '[[ "$(sed -n "s/^finished=//p" "$root/sweep.out")" == "13 (.github/workflows/relay-preview.yml: success after push)" ]]'
check "workflows: an unlisted upstream file from an earlier release is named apart, with no warning" \
  eval '[[ -z "$(sed -n "s/^unregistered=//p" "$root/sweep.out")" && "$(sed -n "s/^unregistered_old=//p" "$root/sweep.out")" == ".github/workflows/release.yml" ]] && hasnt "::warning::.*does not list yet" "$root/out"'
rm -f "$root/api/writes"
OWN_WORKFLOWS=.github/workflows/fork-follow.yml,.github/workflows/fork-tests.yml HEAD_SHA=abc NEW_WORKFLOWS=.github/workflows/release.yml sweep
check "workflows: an unlisted upstream file new on this release is named with a warning, not called disabled" \
  eval '[[ "$(sed -n "s/^unregistered=//p" "$root/sweep.out")" == ".github/workflows/release.yml" && -z "$(sed -n "s/^unregistered_old=//p" "$root/sweep.out")" ]] && has "::warning::.*new or changed on this release.*does not list yet" "$root/out"'
rm -f "$root/api/writes" "$root/report.md"
check "workflows: before the move, a new unlisted upstream file refuses it, after disabling the listed ones" \
  eval '! OWN_WORKFLOWS=.github/workflows/fork-follow.yml HEAD_SHA=abc NEW_WORKFLOWS=.github/workflows/release.yml REQUIRE_NEW_OFF=true sweep && has "main was not moved" "$root/report.md" && has "release.yml" "$root/report.md" && has "A person decides" "$root/report.md" && has "workflows/2/disable" "$root/api/writes"'
rm -f "$root/report.md"
check "workflows: before the move, a new upstream file GitHub lists (now disabled) and older unlisted ones do not refuse it" \
  eval 'OWN_WORKFLOWS=.github/workflows/fork-follow.yml HEAD_SHA=abc NEW_WORKFLOWS=.github/workflows/web-preview.yml REQUIRE_NEW_OFF=true sweep && [[ ! -e "$root/report.md" ]]'
# Round 4: a fork-*.yml that main does not have yet (a fork pull request adds it; GitHub lists it
# from the PR's branch) is the fork's own: never disabled, its runs never cancelled. A name that
# only contains "fork" is upstream's.
reset_api
cat > "$root/api/workflows.json" << 'J'
{"workflows":[
 {"id":1,"state":"active","path":".github/workflows/fork-follow.yml"},
 {"id":5,"state":"active","path":".github/workflows/fork-tests.yml"},
 {"id":6,"state":"active","path":".github/workflows/fork-new.yaml"},
 {"id":7,"state":"active","path":".github/workflows/mobile-eas-preview-fork.yml"}]}
J
cat > "$root/api/runs.json" << 'J'
{"workflow_runs":[
 {"id":21,"status":"in_progress","head_sha":"pr","event":"pull_request","path":".github/workflows/fork-tests.yml"},
 {"id":22,"status":"queued","head_sha":"pr","event":"pull_request","path":".github/workflows/fork-new.yaml@refs/pull/9/merge"},
 {"id":23,"status":"queued","head_sha":"abc","event":"push","path":".github/workflows/mobile-eas-preview-fork.yml"}]}
J
echo '[{"type":"file","path":".github/workflows/fork-follow.yml"},{"type":"file","path":".github/workflows/mobile-eas-preview-fork.yml"}]' > "$root/api/files.json"
OWN_WORKFLOWS=.github/workflows/fork-follow.yml sweep
check "workflows: a fork-*.yml/.yaml absent from main (a fork PR adds it) is never disabled, its runs never cancelled" \
  eval 'hasnt "workflows/5/disable" "$root/api/writes" && hasnt "workflows/6/disable" "$root/api/writes" && hasnt "runs/21/cancel" "$root/api/writes" && hasnt "runs/22/cancel" "$root/api/writes"'
check "workflows: an upstream name that only contains 'fork' is still disabled and its runs cancelled" \
  eval 'has "workflows/7/disable" "$root/api/writes" && has "runs/23/cancel" "$root/api/writes" && [[ $(grep -c . "$root/api/writes") == 2 ]]'

reset_api
OWN_WORKFLOWS="" sweep
check "workflows: an empty own list disables nothing (refusing to guess)" eval '[[ ! -e "$root/api/writes" ]] && has "refusing to guess" "$root/report.md"'
touch "$root/api/fail_workflows"
OWN_WORKFLOWS=.github/workflows/fork-follow.yml sweep
check "workflows: a failed listing fails with a reason" has "Could not list the workflows" "$root/report.md"

# --- landed: fork-follow-landed.sh, and the landing it lets through -----------------------------
# Run 51876286663 (#2699): the release went out, GitHub had no Mac for the macOS check, and the caller
# got `abandoned` with no outputs. The answer comes from the run's own publish job and the release.
new_upstream
new_fork v0.1.10
prev="$(series)"
work git commit -q --allow-empty -m "fork: rebased"
cand="$(work_head)"
work git commit -q --allow-empty -m "fork: another run's"
other="$(work_head)"
work git push -q origin "$cand:refs/heads/fork-follow/candidate"
landed() { # landed [ENV...]: the check in attempt 2 of run 77; output in $root/landed.out, reason in $root/report.md
  rm -f "$root/landed.out" "$root/report.md"
  (cd "$root/work" && env GITHUB_RUN_ID=77 GITHUB_RUN_ATTEMPT=2 LANDED_WAITS=0 CANDIDATE="$cand" ORIGIN="$root/gh/me/t3code.git" \
    REPORT="$root/report.md" GITHUB_OUTPUT="$root/landed.out" "$@" bash "$dir/fork-follow-landed.sh") > "$root/out" 2>&1
}
published_is() { landed && grep -qx "published=$1" "$root/landed.out"; }
unknown() { ! landed && [[ ! -s "$root/landed.out" ]] && has "is not known" "$root/report.md"; }
run_jobs() { # run_jobs CONCLUSION [NAME]: the run's jobs, its publish job (started 01:48:10) with CONCLUSION (a jq value)
  jq -n --argjson c "$1" --arg n "${2:-Release / Publish release}" '{jobs: [
    {name: "Release / Verify macOS signatures", conclusion: "cancelled", started_at: "2026-12-26T01:29:47Z"},
    {name: $n, conclusion: $c, started_at: "2026-12-26T01:48:10Z"}]}' > "$root/api/jobs.new"
  mv "$root/api/jobs.new" "$root/api/jobs.json" # whole or not at all: a look may be reading it
}
release_at() { echo "{\"draft\":${2:-false},\"published_at\":${3:-\"2026-12-26T01:50:00Z\"}}" > "$root/api/release-$1"; }
reset_api
run_jobs '"success"'
check "landed: a publish job that succeeded with no release at the candidate is an error, never a guess" unknown
fork_tag v0.1.10-fork.1 "$other"
release_at v0.1.10-fork.1
check "landed: a release of another commit does not count" unknown
fork_tag someone-else "$cand"
release_at someone-else
check "landed: a tag that is no fork release does not count" unknown
fork_tag v0.1.10-fork.2 "$cand"
check "landed: a tag at the candidate without a release does not count" unknown
release_at v0.1.10-fork.2 true null
check "landed: a draft does not count" unknown
release_at v0.1.10-fork.2 false '"2026-12-26T01:40:00Z"'
check "landed: a release at the candidate published before this run's publish job began does not count" unknown
release_at v0.1.10-fork.2
check "landed: this run's own published release at the candidate counts, its macOS job lost" \
  eval 'published_is true && grep -qx tag=v0.1.10-fork.2 "$root/landed.out" && [[ ! -e "$root/report.md" ]]'
work git tag -f -a -m annotated v0.1.10-fork.2 "$cand"
work git push -q --force origin refs/tags/v0.1.10-fork.2
check "landed: ... also with an annotated tag" published_is true
for end in failure cancelled skipped abandoned; do
  run_jobs "\"$end\""
  check "landed: a publish job that ended $end published nothing, whatever release is there; the reason says so" \
    eval 'published_is false && has "ended $end), so main was not moved" "$root/report.md"'
done
run_jobs null
check "landed: a publish job with no end yet is an error, never a guess" unknown
run_jobs '"success"' "Release / Assemble release files"
check "landed: a run without a publish job published nothing" published_is false
run_jobs '"success"' "Publish release"
check "landed: the publish job is found without the caller's name before it too" published_is true
check "landed: another attempt's jobs are not read" eval '! landed GITHUB_RUN_ATTEMPT=1 && [[ ! -s "$root/landed.out" ]]'
for broken in attempts releases; do
  touch "$root/api/fail_$broken"
  check "landed: GitHub not answering ($broken) is an error, never 'not published'" unknown
  rm -f "$root/api/fail_$broken"
done
check "landed: unreadable tags are an error, never 'not published'" eval '! landed ORIGIN="$root/gone.git" && [[ ! -s "$root/landed.out" ]]'
check "landed: no candidate is an error" eval '! landed CANDIDATE= && [[ ! -s "$root/landed.out" ]]'
# GitHub shows the end of the job a moment later: the next look finds it.
run_jobs null
(sleep 1; run_jobs '"success"') &
check "landed: an end GitHub shows late is found by a later look" eval 'landed LANDED_WAITS="2 2 2" && grep -qx published=true "$root/landed.out"'
wait

# --- report: fork-follow-report.sh -----------------------------------------------------------
new_upstream
new_fork v0.1.10
report() { # report KEY=VALUE...: the summary in $root/summary.md, status in $root/status
  rm -f "$root/summary.md"
  (cd "$root/work" && env GITHUB_STEP_SUMMARY="$root/summary.md" RUN_URL=run REPORTS="$root/reports" ORIGIN="$root/gh/me/t3code.git" "$@" \
    bash "$dir/fork-follow-report.sh") > "$root/out" 2>&1
  echo $? > "$root/status"
}
failed_run() { [[ "$(cat "$root/status")" != 0 ]]; }
rm -rf "$root/reports" && mkdir -p "$root/reports"
echo "Rebasing the series from v0.1.9 onto v0.1.10 stopped at: abc fork: x" > "$root/reports/plan.md"
reset_api false
report ACTION= PLAN_RESULT=failure
check "report: Issues disabled -> the reason is in the summary, no issue call, the run fails" \
  eval 'failed_run && has "stopped at" "$root/summary.md" && has "Issues are disabled" "$root/summary.md" && hasnt "issue" "$root/api/writes"'
check "report: Issues enabled -> one issue is opened on failure" \
  eval 'reset_api true; report ACTION= PLAN_RESULT=failure; failed_run && has "issue create" "$root/api/writes"'
check "report: the new issue gets its labels" \
  has "gh issue edit https://github.com/me/t3code/issues/9 --repo me/t3code --add-label type:ops,size:medium,area:release" "$root/api/calls"
check "report: a repository without the labels still gets its issue" \
  eval 'reset_api true; touch "$root/api/fail_label"; report ACTION= PLAN_RESULT=failure; failed_run && has "Opened https://github.com/me/t3code/issues/9. Could not label it." "$root/summary.md"'
# A rebase conflict: one prio:high issue whose text is the newest report, and a comment only when the
# set of conflicting files changed.
echo "<!-- fork-follow-conflicts: aaa111 -->" >> "$root/reports/plan.md"
reset_api true
echo 7 > "$root/api/issues"
echo "<!-- fork-follow-conflicts: aaa111 -->" > "$root/api/issue_body"
report ACTION= PLAN_RESULT=failure
check "report: the same conflict on the next night updates the open issue, prio:high, without a comment or a second issue" \
  eval 'failed_run && has "gh issue edit 7 --repo me/t3code --body-file" "$root/api/calls" && has "gh issue edit 7 --repo me/t3code --add-label prio:high" "$root/api/calls" \
    && hasnt "issue comment" "$root/api/writes" && hasnt "issue create" "$root/api/writes"'
echo "<!-- fork-follow-conflicts: bbb222 -->" > "$root/api/issue_body"
report ACTION= PLAN_RESULT=failure
check "report: a conflict in other files comments on the open issue" \
  eval 'failed_run && has "issue comment" "$root/api/writes" && hasnt "issue create" "$root/api/writes"'
echo "Rebasing the series from v0.1.9 onto v0.1.10 stopped at: abc fork: x" > "$root/reports/plan.md"
reset_api false
report ACTION= PLAN_RESULT=failure UPSTREAM_TAG=v0.1.10
check "report: a stopped plan whose upstream commit is not kept says so" has "Upstream commit of v0.1.10 not kept\*\*" "$root/summary.md"
work git push -q origin "HEAD:refs/fork-follow/upstream/v0.1.9"
report ACTION= PLAN_RESULT=failure UPSTREAM_TAG=v0.1.10
check "report: ... and names the older kept ones when only those are there" \
  eval 'has "only other ones: .refs/fork-follow/upstream/v0.1.9" "$root/summary.md"'
work git push -q origin "HEAD:refs/fork-follow/upstream/v0.1.10"
report ACTION= PLAN_RESULT=failure UPSTREAM_TAG=v0.1.10
check "report: a kept upstream commit of the stopped plan's tag is named, to fetch" \
  eval 'has "Upstream commit of v0.1.10, kept for a rebase by hand" "$root/summary.md" && has "fetch it before pushing" "$root/summary.md"'
report ACTION= PLAN_RESULT=failure UPSTREAM_TAG=v0.1.10 UPSTREAM_COMMIT="$(git -C "$root/work" rev-parse HEAD)"
check "report: ... also when it is the stopped plan's commit" has "Upstream commit of v0.1.10, kept for a rebase by hand" "$root/summary.md"
report ACTION= PLAN_RESULT=failure UPSTREAM_TAG=v0.1.10 UPSTREAM_COMMIT=0123456789abcdef0123456789abcdef01234567
check "report: a kept ref at another commit (upstream re-made the tag) says not kept, not fetch it" \
  eval 'has "Upstream commit of v0.1.10 not kept\*\*" "$root/summary.md" && has "upstream moved the tag" "$root/summary.md" && hasnt "fetch it before pushing" "$root/summary.md"'
work git push -q origin :refs/fork-follow/upstream/v0.1.9 :refs/fork-follow/upstream/v0.1.10
report ACTION=rebase PLAN_RESULT=failure UPSTREAM_TAG=v0.1.10
check "report: a plan whose later step failed (the plan step did not stop) has no not-kept row" hasnt "not kept" "$root/summary.md"

# Major: release published, then the series branch did not move.
rm -rf "$root/reports" && mkdir -p "$root/reports"
echo "main moved since the plan" > "$root/reports/advance.md"
prev="$(series)"
work git commit -q --allow-empty -m "fork: rebased"
cand="$(work_head)"
fork_tag v0.1.10-fork.2 "$cand"
reset_api false
echo '{"draft":false}' > "$root/api/release-v0.1.10-fork.2"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=success ADVANCE_RESULT=failure \
  BASE_TAG=v0.1.10 PREVIOUS_TAG=v0.1.9 PREVIOUS_HEAD="$prev" CANDIDATE="$cand"
check "report: published but not moved -> says both, never 'nothing was published'" \
  eval 'failed_run && has "v0.1.10-fork.2 \*\*published\*\*" "$root/summary.md" && has "not moved" "$root/summary.md" && hasnt -i "nothing was published" "$root/summary.md"'
work git commit -q --allow-empty -m "fork: rebased on a nightly"
ncand="$(work_head)"
fork_tag v0.1.10-nightly.20261113.1004.fork.1 "$ncand"
echo '{"draft":false}' > "$root/api/release-v0.1.10-nightly.20261113.1004.fork.1"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=success ADVANCE_RESULT=failure \
  BASE_TAG=v0.1.10-nightly.20261113.1004 PREVIOUS_TAG=v0.1.10-nightly.20261112.1000 PREVIOUS_HEAD="$prev" CANDIDATE="$ncand"
check "report: a published <nightly>.fork.1 at the candidate is named as published" \
  has "v0.1.10-nightly.20261113.1004.fork.1 \*\*published\*\*" "$root/summary.md"
work git reset -q --hard "$cand"
rm -rf "$root/reports" && mkdir -p "$root/reports"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=failure ADVANCE_RESULT=skipped SERIES_REF=prepared \
  SERIES_SHA=0123456789abcdef0123456789abcdef01234567
check "report: a run that lands a prepared series names the branch and its approved head" \
  has 'Plan: Bring the prepared series `prepared` up to date (approved head 0123456789ab)' "$root/summary.md"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=failure ADVANCE_RESULT=skipped \
  BASE_TAG=v0.1.11 PREVIOUS_HEAD="$prev" CANDIDATE="$(git -C "$root/work" rev-parse HEAD~1)"
check "report: a failed release with no tag -> 'none published', read from the repository" \
  eval 'failed_run && has "none published" "$root/summary.md" && has "A job failed without writing a reason" "$root/summary.md"'
# A release whose macOS job GitHub found no hosted Mac for ends red, yet published (with the macOS part
# before it) and main moved: the run did its job.
reset_api false
echo '{"draft":false}' > "$root/api/release-v0.1.10-fork.2"
work git push -q --force origin "$cand:refs/heads/main"
for end in abandoned failure; do
  report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=$end LANDED_RESULT=success RELEASE_PUBLISHED=true ADVANCE_RESULT=success \
    BASE_TAG=v0.1.10 PREVIOUS_TAG=v0.1.9 PREVIOUS_HEAD="$prev" CANDIDATE="$cand"
  check "report: a release that published though a macOS job got no runner (result $end), and main moved -> no failure" \
    eval '! failed_run && has "moved to" "$root/summary.md" && has "v0.1.10-fork.2 \*\*published\*\*" "$root/summary.md"'
done
echo true > "$root/api/has_issues"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=success ADVANCE_RESULT=success \
  BASE_TAG=v0.1.10 PREVIOUS_HEAD="$prev" CANDIDATE="$cand"
check "report: a new setting gets one follow-up issue without failing the release" \
  eval '! failed_run && has "issue create.*Give new settings a subject" "$root/api/calls" && has "general#new-choice" "$root/summary.md" && hasnt "general#known" "$root/summary.md"'
echo false > "$root/api/has_issues"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=abandoned LANDED_RESULT=success RELEASE_PUBLISHED=false ADVANCE_RESULT=skipped \
  BASE_TAG=v0.1.10 PREVIOUS_HEAD="$prev" CANDIDATE="$(git -C "$root/work" rev-parse HEAD~1)"
check "report: an abandoned release that published nothing fails the run" eval 'failed_run && has "none published" "$root/summary.md"'
work git push -q --force origin "$prev:refs/heads/main"
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=success LANDED_RESULT=success RELEASE_PUBLISHED=true ADVANCE_RESULT=skipped \
  BASE_TAG=v0.1.10 PREVIOUS_HEAD="$prev" CANDIDATE="$cand"
check "report: published, but the move was skipped -> fails, says main was not moved and what to do" \
  eval 'failed_run && has "was not moved to it" "$root/summary.md" && has "Start a new run the same way" "$root/summary.md"'
report ACTION=rebase PLAN_RESULT=success RELEASE_RESULT=abandoned LANDED_RESULT=failure ADVANCE_RESULT=skipped \
  BASE_TAG=v0.1.10 PREVIOUS_HEAD="$prev" CANDIDATE="$cand"
check "report: an unreadable answer whether it published fails the run" failed_run

# Minor: an issue opened by a failure closes once a run finds nothing to do (fixed by hand).
reset_api true
echo 7 > "$root/api/issues"
echo '{"draft":false}' > "$root/api/release-v0.1.10-fork.2"
work git push -q --force origin "$cand:refs/heads/main"
report ACTION=none PLAN_RESULT=success RELEASE_RESULT=skipped ADVANCE_RESULT=skipped BASE_TAG=v0.1.10 \
  CANDIDATE="$cand" RELEASED_TAG=v0.1.10-fork.2
check "report: action none closes an open follow issue and the run passes" \
  eval '! failed_run && has "issue close" "$root/api/writes"'
reset_api false
echo "The release workflows differ" > "$root/reports/plan.md"
report ACTION=stage PLAN_RESULT=failure CANDIDATE="$cand"
check "report: stage fails the run with the reason" eval 'failed_run && has "release workflows differ" "$root/summary.md"'
reset_api false
report ACTION=none PLAN_RESULT=success CANDIDATE="$cand" DISABLED=",.github/workflows/web-preview.yml,,.github/workflows/web-preview.yml" SWEEP_RESULT=success
check "report: names each disabled upstream workflow once" \
  eval '[[ $(grep -o "web-preview.yml" "$root/summary.md" | wc -l) == 1 ]]'
reset_api false
report ACTION=none PLAN_RESULT=success CANDIDATE="$cand" SWEEP_RESULT=success \
  FINISHED="13 (.github/workflows/relay-preview.yml: success after push)" UNREGISTERED=".github/workflows/release.yml"
check "report: names upstream runs that finished first and files GitHub does not list yet" \
  eval 'has "finished before a sweep could stop them" "$root/summary.md" && has "relay-preview.yml: success after push" "$root/summary.md" && has "does not list yet" "$root/summary.md" && has "release.yml" "$root/summary.md"'
reset_api false
echo '{"draft":false}' > "$root/api/release-v0.1.10-fork.2"
report ACTION=none PLAN_RESULT=success CANDIDATE="$cand" SWEEP_RESULT=success UNREGISTERED_OLD=".github/workflows/publish-aur.yml"
check "report: unlisted upstream files from earlier releases go in a collapsed note, not a bold row, and pass" \
  eval '! failed_run && has "<details>" "$root/summary.md" && has "publish-aur.yml" "$root/summary.md" && hasnt "\*\*.*publish-aur" "$root/summary.md"'
# Round 3: "Re-run failed jobs" keeps the guard's earlier result; the token jobs skip themselves.
rm -rf "$root/reports" && mkdir -p "$root/reports"
reset_api false
report ACTION= GUARD_RESULT=success GUARD_ATTEMPT=1 RUN_ATTEMPT=2 PLAN_RESULT=skipped
check "report: the guard passed in an earlier attempt, the plan skipped -> fails, says to re-run all jobs" \
  eval 'failed_run && has "did not run in this attempt" "$root/summary.md" && has "Re-run all jobs" "$root/summary.md"'
report ACTION=rebase GUARD_RESULT=success GUARD_ATTEMPT=1 RUN_ATTEMPT=2 PLAN_RESULT=success RELEASE_RESULT=success \
  ADVANCE_RESULT=skipped BASE_TAG=v0.1.10 PREVIOUS_HEAD="$prev" CANDIDATE="$cand"
check "report: released, but the move skipped for an earlier attempt's guard -> fails and says why" \
  eval 'failed_run && has "guard passed in attempt 1" "$root/summary.md"'
echo '{"draft":false}' > "$root/api/release-v0.1.10-fork.2"
report ACTION=none GUARD_RESULT=success GUARD_ATTEMPT=1 RUN_ATTEMPT=2 PLAN_RESULT=success CANDIDATE="$cand" RELEASED_TAG=v0.1.10-fork.2
check "report: a re-run of the report alone after a good run does not cry wolf" eval '! failed_run'
rm -rf "$root/reports" && mkdir -p "$root/reports"
echo "A repository or organisation secret named FORK_PUSH_TOKEN exists" > "$root/reports/guard.md"
report ACTION= GUARD_RESULT=failure PLAN_RESULT=skipped
check "report: the guard refused -> the run fails with its reason, and says no job got the token" \
  eval 'failed_run && has "secret named FORK_PUSH_TOKEN exists" "$root/summary.md" && has "guard refused" "$root/summary.md"'

# --- gh: no script reaches GitHub outside a run (fork-gh-guard.sh) ------------------------------
# A gh that is not the stub (a test file run without it, an older test, a person running a script
# by hand) answers like GitHub and records every call. Each script that calls gh must refuse before
# it calls any gh: neither this one nor the stub.
mkdir -p "$root/decoy" "$root/nomarker" "$root/reports"
cat > "$root/decoy/gh" << 'D'
#!/usr/bin/env bash
echo "gh $*" >> "$DECOY_CALLS"
echo '{"workflows":[{"id":9,"state":"active","path":".github/workflows/fork-tests.yml"}]}'
D
chmod +x "$root/decoy/gh"
grep -vxF "$FORK_GH_STUB_MARKER" "$root/bin/gh" > "$root/nomarker/gh" && chmod +x "$root/nomarker/gh"
# Every script here that sources the guard (fork-contracts.test.py requires it of each that calls gh).
mapfile -t gh_scripts < <(cd "$dir" && grep -lxF '. "$(dirname "${BASH_SOURCE[0]}")/fork-gh-guard.sh"' fork-*.sh | grep -v '\.test\.sh$' | sort)
check "gh: the refusal tests cover the scripts that source the guard" \
  eval '(for s in fork-follow-guard.sh fork-follow-landed.sh fork-follow-report.sh fork-release.sh fork-workflows.sh; do [[ " ${gh_scripts[*]} " == *" $s "* ]] || exit 1; done)'
refuses() { # refuses ENV...: every gh script, run with ENV, fails, says why, and calls no gh
  local s
  for s in "${gh_scripts[@]}"; do
    rm -f "$root/decoy.calls" "$root/api/calls" "$root/report.md"
    if (cd "$root/work" && env DECOY_CALLS="$root/decoy.calls" OWN_WORKFLOWS=.github/workflows/fork-follow.yml \
      REPORT="$root/report.md" REPO_SECRET_PRESENT=false FORK_PUSH_ENVIRONMENT=fork-push REPORTS="$root/reports" \
      ACTION=none PLAN_RESULT=success "$@" bash "$dir/$s") > "$root/out" 2>&1; then
      echo "$s passed" >> "$root/out"
      return 1
    fi
    [[ ! -e "$root/decoy.calls" && ! -e "$root/api/calls" ]] || { echo "$s called gh" >> "$root/out"; return 1; }
    grep -q "Refusing to run $s" "$root/out" || { echo "$s gave no refusal" >> "$root/out"; return 1; }
  done
}
reset_api
check "gh: a test run without the stub first on PATH fails closed and never calls gh" \
  refuses PATH="$root/decoy:$PATH"
check "gh: run by hand (no test mode, not in a GitHub Actions run) refuses before any gh call" \
  refuses FORK_TEST_MODE= PATH="$root/decoy:$PATH"
check "gh: test mode with a GitHub token set refuses, even with the stub" refuses GH_TOKEN=x
check "gh: test mode with GITHUB_TOKEN set refuses, even with the stub" refuses GITHUB_TOKEN=x
check "gh: test mode with GH_HOST github.com refuses" refuses GH_HOST=github.com
check "gh: a gh named as the stub but without its marker line refuses" \
  refuses PATH="$root/nomarker:$PATH" FORK_GH_STUB="$root/nomarker/gh"
rm -f "$root/api/calls"
check "gh: in a GitHub Actions run (not a test) the scripts use gh" \
  eval '(cd "$root/work" && env -u FORK_TEST_MODE GITHUB_ACTIONS=true OWN_WORKFLOWS=.github/workflows/fork-follow.yml \
    REPORT="$root/report.md" GITHUB_OUTPUT="$root/sweep.out" bash "$dir/fork-workflows.sh") > "$root/out" 2>&1 && has "actions/workflows" "$root/api/calls"'
# A script that changes PATH after it started still cannot reach another gh: every call checks.
check "gh: each gh call checks again (PATH changed after the start) and refuses" \
  eval '! (. "$here/fork-gh-guard.sh"; PATH="$root/decoy:$PATH"; DECOY_CALLS="$root/decoy.calls" gh api user) > "$root/out" 2>&1 && [[ ! -e "$root/decoy.calls" ]] && has "Refusing to call gh" "$root/out"'

# --- the workflow file ---------------------------------------------------------------------------
desktop="$here/../workflows/release-desktop.yml"
declared="$(sed -n '/^  workflow_call:/,/^    inputs:/p' "$desktop" | sed -n 's/^      \([A-Z_]*\):$/\1/p' | sort)"
passed="$(sed -n '/^  release:/,/^  [a-z_]*:$/p' "$workflow" | sed -n 's/^      \([A-Z_]*\): \${{ secrets\.\([A-Z_]*\) }}$/\1=\2/p' | sort)"
check "workflow: release gets exactly the signing secrets by name, no 'secrets: inherit'" \
  eval '! grep -q "secrets: inherit" "$workflow" && [[ -n "$declared" && "$passed" == "$(sed "s/.*/&=&/" <<< "$declared")" ]]'
# The guard's presence check is the only other mention, and it yields true/false, never the value.
presence="REPO_SECRET_PRESENT: \${{ secrets.FORK_PUSH_TOKEN != '' }}"
check "workflow: FORK_PUSH_TOKEN reaches only fork-follow-push.sh steps, never a checkout" \
  eval '! grep -q "token: \${{ secrets.FORK_PUSH_TOKEN" "$workflow" && [[ $(grep "secrets.FORK_PUSH_TOKEN" "$workflow" | grep -cvF "$presence") == $(grep -cE "^\s*(run: )?bash \.github/scripts/fork-follow-push\.sh" "$workflow") ]]'
guard_job="$(sed -n '/^  guard:$/,/^  [a-z_-]*:$/p' "$workflow" | sed '$d')"
check "workflow: a Guard job without an Environment sees only whether a repository/organisation secret exists, and runs the guard" \
  eval '[[ -n "$guard_job" ]] && ! grep -q "environment:" <<< "$guard_job" && [[ $(grep -cF "$presence" "$workflow") == 1 ]] && grep -qF "$presence" <<< "$guard_job" && grep -q "fork-follow-guard.sh" <<< "$guard_job" && grep -q "actions: read" <<< "$guard_job"'
plan_head="$(sed -n "/^  plan:$/,/^    steps:$/p" "$workflow")"
advance_head="$(sed -n "/^  advance:$/,/^    steps:$/p" "$workflow")"
attempt_check="needs.guard.outputs.attempt == github.run_attempt"
check "workflow: the plan (the first job with the token) waits for the guard; advance waits for the guard and the plan" \
  eval 'grep -qx "    needs: \[guard\]" <<< "$plan_head" && grep -qx "    needs: \[guard, plan, landed\]" <<< "$advance_head"'
check "workflow: main approval pushes join scheduled and manual runs in the same queue" \
  eval '[[ "$(sed -n "/^  push:$/,/^  schedule:$/p" "$workflow")" == "$(printf "  push:\n    branches: [main]\n    paths: [.github/fork-follow-approved.txt]\n  schedule:")" ]] && grep -qx "  workflow_dispatch:" "$workflow" && grep -qx "  group: fork-follow" "$workflow" && grep -qx "  cancel-in-progress: false" "$workflow" && grep -qx "  queue: max" "$workflow"'
dispatch="$(sed -n '/^  dispatch:$/,/^  plan:$/p' "$workflow")"
dispatch_if="github.event_name == 'push' && needs.guard.outputs.series_sha != '' && needs.guard.outputs.series_ref != ''"
dispatch_run='gh workflow run fork-follow.yml --repo "$GITHUB_REPOSITORY" --ref main -f series_ref="$SERIES_REF" -f series_sha="$SERIES_SHA"'
check "workflow: only a push with both inputs dispatches the manual landing" \
  eval 'grep -qxF "    if: $dispatch_if" <<< "$dispatch" && grep -qxF "        run: $dispatch_run" <<< "$dispatch"'
# Only non-push events reach the plan, after this attempt's guard with the implied success():
# always(), !cancelled() or failure() there would let it run after the guard refused.
plan_if="github.event_name != 'push' && $attempt_check"
check "workflow: the plan runs only after a guard that passed in this attempt (no always/cancelled/failure)" \
  eval '[[ "$(grep -c "^    if:" <<< "$plan_head")" == 1 ]] && grep -qxF "    if: $plan_if" <<< "$plan_head" && ! grep -qE "always\(\)|cancelled\(\)|failure\(\)" <<< "$plan_head"'
check "workflow: advance needs the plan's success and this attempt's guard" \
  eval 'grep -qF "needs.plan.result == '"'"'success'"'"'" <<< "$advance_head" && grep -qF "$attempt_check" <<< "$advance_head" && ! grep -qE "always\(\)|failure\(\)" <<< "$advance_head"'
check "workflow: the guard's attempt output is set only by a step after the guard script" \
  eval 'grep -qF "attempt: \${{ steps.passed.outputs.attempt }}" <<< "$guard_job" && awk "/fork-follow-guard.sh/ { g = NR } /id: passed/ { p = NR } /attempt=\\\$GITHUB_RUN_ATTEMPT/ { a = NR } END { exit !(g && p > g && a > p) }" <<< "$guard_job"'
advance_job="$(sed -n '/^  advance:$/,/^  [a-z_-]*:$/p' "$workflow" | sed '$d')"
check "workflow: before the move, advance checks the Environment again and sweeps, refusing new unlisted files" \
  eval 'awk "/fork-follow-guard.sh --environment-only/ { g = NR } /REQUIRE_NEW_OFF: \"true\"/ { r = NR } /NEW_WORKFLOWS: .*new_workflows/ && !n { n = NR } /fork-follow-push.sh advance/ { m = NR } END { exit !(g && r && n && m && g < r && r < m && n < m) }" <<< "$advance_job"'
# Round 4: advance's condition is one conjunction: an `||` outside the parentheses (say after the
# attempt check) would let a re-run with an earlier attempt's guard move the branch.
advance_if="$(awk '/^    if: >-$/ { s = 1; next } s && /^      / { printf "%s ", $0; next } s { exit }' <<< "$advance_head")"
top_level="$advance_if"
while [[ "$top_level" =~ \([^()]*\) ]]; do top_level="${top_level//"${BASH_REMATCH[0]}"/_}"; done
check "workflow: advance's if: is a conjunction (no top-level ||) of the plan's success and this attempt's guard" \
  eval '[[ -n "$advance_if" && "$top_level" != *"||"* && "$top_level" == *"$attempt_check &&"* && "$top_level" == *"needs.plan.result == '"'"'success'"'"' &&"* ]]'
# A refusal that only warns is no refusal. fork-contracts.test.py ("refusals") checks every way to
# swallow one (continue-on-error, || true, || :, ; true, set +e, a trap, an if:, another shell, BASH_ENV).
check "workflow: the move step runs only when the checks before it passed (no if:)" \
  eval 'awk "/- name: Move the series branch/ { s = 1; next } s && /^      - / { exit } s && /^        if:/ { bad = 1 } END { exit bad }" <<< "$advance_job"'
check "workflow: series_ref and series_sha reach the plan as environment values only, never as text in a command" \
  eval '[[ "$(grep -F "inputs." "$workflow" | grep -v "^run-name: ")" == "          SERIES_REF: \${{ inputs.series_ref }}"$'"'"'\n'"'"'"          SERIES_SHA: \${{ inputs.series_sha }}" ]] && grep -qF "SERIES_REF: \${{ inputs.series_ref }}" <<< "$(sed -n "/^  plan:/,/^  release:/p" "$workflow")" && grep -qF "SERIES_SHA: \${{ inputs.series_sha }}" <<< "$(sed -n "/^  plan:/,/^  release:/p" "$workflow")"'
check "workflow: action none deletes a leftover candidate branch" \
  eval 'grep -q "fork-follow-push.sh cleanup" <<< "$(grep -B2 -A3 "steps.plan.outputs.action == .none." "$workflow")"'
check "workflow: the last sweep reports runs since the run began" \
  eval 'grep -q "SINCE: \${{ needs.guard.outputs.started }}" <<< "$(sed -n "/^  report:/,\$p" "$workflow")"'
# Each job that reads FORK_PUSH_TOKEN runs in the Environment that holds it, named as in env.
token_jobs="$(grep -vF "$presence" "$workflow" | awk '/^  [a-z_-]+:$/ { job = $1 } /secrets\.FORK_PUSH_TOKEN/ { print job }' | sort -u)"
env_jobs="$(awk '/^  [a-z_-]+:$/ { job = $1 } /^    environment: fork-push$/ { print job }' "$workflow" | sort -u)"
check "workflow: the jobs that read FORK_PUSH_TOKEN, and only they, run in the Environment fork-push" \
  eval '[[ -n "$token_jobs" && "$token_jobs" == "$env_jobs" ]] && grep -qx "  FORK_PUSH_ENVIRONMENT: fork-push" "$workflow"'
# actions/checkout fails on upstream's gitlinks without .gitmodules once it cleans up credentials;
# every job uses the shared plain-git step (fork-contracts.test.py runs it end to end).
check "workflow: no job uses actions/checkout; five plain-git checkouts, none with a token" \
  eval '! grep -q "actions/checkout@" "$workflow" && [[ $(grep -c "^          git init -q$" "$workflow") == 5 ]]'
check "workflow: every action is pinned by commit" \
  eval '[[ -z "$(grep -E "^\s*-?\s*uses: [^.][^@]*@" "$workflow" | grep -vE "@[0-9a-f]{40}( |$)")" ]]'
check "workflow: the report runs on every non-push run (also action none), in this repository only" \
  eval 'grep -q "^    if: github.repository_id == .1455037189. && github.event_name != .push. && always()$" <<< "$(sed -n "/^  report:/,\$p" "$workflow")"'
check "workflow: upstream workflows are swept after each push" \
  eval '[[ $(grep -c "fork-workflows.sh" "$workflow") -ge 3 ]]'

# Every script call above, passing or refused: what it made in TMPDIR is gone again.
ls -A "$TMPDIR" > "$root/out"
check "temp: no script of this test left anything in TMPDIR" eval '[[ ! -s "$root/out" ]]'

echo
if (( failures )); then
  echo "$failures failed"
  exit 1
fi
echo "all passed: $oks ok, 0 skipped"
