#!/usr/bin/env bash
# Tests for fork-follow-config.sh and fork-follow-config.cjs, the follow config. Run:
#   bash .github/scripts/fork-follow-config.test.sh
# The plan and resolve cases that read it are in fork-follow.test.sh and fork-release.test.sh.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT
# No script here calls gh: a stub that fails every call, first on PATH (fork-test-gh.sh).
. "$here/fork-test-gh.sh"
fork_test_gh "$root/bin" << 'GH'
echo "fake gh: fork-follow-config.sh calls no gh" >&2
exit 1
GH
script="$here/fork-follow-config.sh"
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$root/gitconfig"
git config --global user.name test
git config --global user.email test@example.invalid
git config --global init.defaultBranch main
unset UPSTREAM SERIES_BRANCH FORK_FOLLOW_CHANNEL

failures=0
# The ok lines printed, for the end line: fork-ci-tests.cjs checks its count against them (#664).
oks=0
pass() {
  oks=$((oks + 1))
  echo "ok   $1"
}
fail() {
  echo "FAIL $1"
  sed 's/^/     | /' "$root/out" "$root/err" 2> /dev/null || true
  failures=$((failures + 1))
}
check() { # check NAME CONDITION...: passes when the condition (a command) succeeds
  local name="$1"
  shift
  if "$@"; then pass "$name"; else fail "$name"; fi
}

# repo [FILE_TEXT]: a fresh repository in $root/repo whose one commit holds FILE_TEXT as the
# config (none without it).
repo() {
  rm -rf "$root/repo"
  git init -q "$root/repo"
  (
    cd "$root/repo"
    mkdir -p .github
    echo x > x.txt
    [[ $# -eq 0 ]] || printf '%s\n' "$1" > .github/fork-follow.json
    git add -A && git commit -q -m one
  )
}
# print [VAR=VALUE...]: `fork-follow-config.sh print` in $root/repo with those variables; stdout in
# $root/out, stderr in $root/err, its exit status in $root/status.
print() {
  (cd "$root/repo" && env "$@" bash "$script" print) > "$root/out" 2> "$root/err"
  echo $? > "$root/status"
}
printed() { [[ "$(cat "$root/status")" == 0 && "$(cat "$root/out")" == "$1" ]]; }
refused() { # refused PATTERN: exit 1, nothing on stdout, PATTERN in the reason
  [[ "$(cat "$root/status")" == 1 && ! -s "$root/out" ]] && grep -q -- "$1" "$root/err"
}
nl=$'\n'

# --- which value is used -----------------------------------------------------------------------
repo
print
check "no file: the defaults (the GitHub parent's upstream, main, nightly)" \
  printed "upstream=${nl}series_branch=main${nl}channel=nightly"
print UPSTREAM=a/b SERIES_BRANCH=dev FORK_FOLLOW_CHANNEL=stable
check "no file: the variables" printed "upstream=a/b${nl}series_branch=dev${nl}channel=stable"

repo '{"version": 1, "upstream": "up-stream/lib.js", "seriesBranch": "fork/main", "channel": "stable"}'
print
check "a full file: its values" printed "upstream=up-stream/lib.js${nl}series_branch=fork/main${nl}channel=stable"
check "a full file and no variables: no note" eval '[[ ! -s "$root/err" ]]'
print SERIES_BRANCH=dev FORK_FOLLOW_CHANNEL=nightly
check "a variable wins over the file, key by key" printed "upstream=up-stream/lib.js${nl}series_branch=dev${nl}channel=nightly"
check "a variable that differs from the file is noted, naming both" \
  eval 'grep -qF "SERIES_BRANCH (dev) is used, not .github/fork-follow.json'"'"'s seriesBranch (fork/main)." "$root/err" \
    && grep -qF "FORK_FOLLOW_CHANNEL (nightly) is used, not .github/fork-follow.json'"'"'s channel (stable)." "$root/err"'
# Not upstream: the workflows pass the GitHub parent as UPSTREAM and the seam check counts from the
# file's upstream, so one that differs would follow one repository and count from another.
print UPSTREAM=a/b FORK_FOLLOW_CHANNEL=nightly
check "an UPSTREAM that differs from the file's upstream is refused, naming both" \
  refused "UPSTREAM (a/b, the GitHub parent in a workflow run) is not .github/fork-follow.json's upstream (up-stream/lib.js), which the seam check counts from"
# GitHub ignores case in owner/name: the parent's spelling is the same repository.
print UPSTREAM=Up-Stream/LIB.js
check "an UPSTREAM that differs from the file's only in case is the same repository, not refused" \
  eval '[[ "$(cat "$root/status")" == 0 ]] && grep -qx "upstream=Up-Stream/LIB.js" "$root/out"'
print UPSTREAM= SERIES_BRANCH= FORK_FOLLOW_CHANNEL=
check "an empty variable counts as unset (the workflow passes empty repository variables)" \
  printed "upstream=up-stream/lib.js${nl}series_branch=fork/main${nl}channel=stable"
print UPSTREAM=up-stream/lib.js
check "a variable equal to the file: no note" eval '[[ ! -s "$root/err" ]]'

repo '{"version": 1}'
print
check "a file with only the version: the defaults" printed "upstream=${nl}series_branch=main${nl}channel=nightly"
repo '{"version": 1, "channel": "stable"}'
print
check "a key left out keeps its default" printed "upstream=${nl}series_branch=main${nl}channel=stable"

# No follow config: the seam check counts from the old fork-upstream.json's url, so an UPSTREAM
# that names another repository is refused; the same repository (any case, ".git") is not.
old_file() { # old_file URL: a repository whose HEAD has the old file with that url and no follow config
  repo
  (cd "$root/repo" && printf '{"url": "%s"}\n' "$1" > .github/fork-upstream.json && git add -A && git commit -q -m old)
}
old_file_refused() {
  old_file https://github.com/someone-else/t3code.git
  print UPSTREAM=pingdotgg/t3code
  refused "is not the repository at https://github.com/someone-else/t3code.git, which the old .github/fork-upstream.json" \
    || return 1
  old_file https://github.com/PingDotGG/t3code.git
  print UPSTREAM=pingdotgg/t3code
  printed "upstream=pingdotgg/t3code${nl}series_branch=main${nl}channel=nightly"
}
check "no follow config: an old fork-upstream.json naming another repository than UPSTREAM is refused, the same one is not" \
  old_file_refused

# HEAD's file, not the working tree's: a run follows what was committed.
repo '{"version": 1, "channel": "stable"}'
echo '{"version": 1, "channel": "nightly"}' > "$root/repo/.github/fork-follow.json"
print
check "the file at HEAD is read, not an uncommitted edit" printed "upstream=${nl}series_branch=main${nl}channel=stable"
rm "$root/repo/.github/fork-follow.json"
print
check "a file deleted from the working tree only is still read from HEAD" \
  printed "upstream=${nl}series_branch=main${nl}channel=stable"

# --- refused files -----------------------------------------------------------------------------
refuses() { # refuses NAME FILE_TEXT PATTERN
  repo "$2"
  print
  check "refused: $1" refused "$3"
}
refuses "not JSON" '{"version": 1,' "is not valid JSON"
refuses "an empty file" '' "is not valid JSON"
refuses "an array" '[1]' "must be one JSON object"
refuses "null" 'null' "must be one JSON object"
refuses "a misspelt key, named with the known ones" '{"version": 1, "chanel": "stable"}' \
  "keys it does not know: chanel (known: version, upstream, seriesBranch, channel)"
refuses "no version" '{"channel": "stable"}' 'must say "version": 1'
refuses "version 2" '{"version": 2}' 'must say "version": 1'
refuses "version as a string" '{"version": "1"}' 'must say "version": 1'
refuses "a channel it does not know" '{"version": 1, "channel": "beta"}' '"channel" must be nightly or stable'
refuses "upstream without an owner" '{"version": 1, "upstream": "t3code"}' '"upstream" must be owner/name'
refuses "upstream with two slashes" '{"version": 1, "upstream": "a/b/c"}' '"upstream" must be owner/name'
refuses "upstream as a URL" '{"version": 1, "upstream": "https://github.com/a/b"}' '"upstream" must be owner/name'
refuses "upstream owner starting with -" '{"version": 1, "upstream": "-a/b"}' "owner GitHub would not accept"
refuses "upstream owner with a double -" '{"version": 1, "upstream": "a--b/c"}' "owner GitHub would not accept"
refuses "upstream name .." '{"version": 1, "upstream": "a/.."}' "name GitHub would not accept"
refuses "upstream name with a space" '{"version": 1, "upstream": "a/b c"}' "name GitHub would not accept"
refuses "upstream as a number" '{"version": 1, "upstream": 5}' '"upstream" must be a string'
refuses "a wildcard branch (the push guard needs one branch)" '{"version": 1, "seriesBranch": "release/*"}' \
  '"seriesBranch" may hold only'
refuses "an empty branch" '{"version": 1, "seriesBranch": ""}' '"seriesBranch" must be a branch name'
refuses "a branch starting with -" '{"version": 1, "seriesBranch": "-main"}' "not a name git accepts"
refuses "a branch with .." '{"version": 1, "seriesBranch": "a..b"}' "not a name git accepts"
refuses "a branch ending .lock" '{"version": 1, "seriesBranch": "main.lock"}' "not a name git accepts"
refuses "a branch with //" '{"version": 1, "seriesBranch": "a//b"}' "not a name git accepts"
refuses "a branch part starting with ." '{"version": 1, "seriesBranch": "a/.b"}' "not a name git accepts"
refuses "a branch with a newline" '{"version": 1, "seriesBranch": "a\nupstream=x/y"}' '"seriesBranch" may hold only'
repo '{"version": 1, "channel": "beta"}'
print
check "a refused file names itself and says nothing was read from it" \
  refused ".github/fork-follow.json at HEAD cannot be used: .*Nothing was read from it."

# A refused file is refused whole: a good key in it is not used.
repo '{"version": 1, "upstream": "good/one", "channel": "beta"}'
(
  cd "$root/repo" || exit 1
  . "$script"
  if fork_follow_config; then exit 1; fi
  [[ -z "${UPSTREAM:-}" && -z "${FORK_FOLLOW_CHANNEL:-}" && "$fork_follow_config_error" == *'"channel" must be'* ]]
) > "$root/out" 2> "$root/err"
status=$?
check "sourced: a refused file returns 1 and sets nothing, not even its good keys" eval '[[ $status == 0 ]]'

# Sourced, a good file fills only what is unset and exports it.
repo '{"version": 1, "upstream": "up/t3code", "channel": "stable"}'
(
  cd "$root/repo" || exit 1
  FORK_FOLLOW_CHANNEL=nightly
  . "$script"
  fork_follow_config || exit 1
  [[ "$UPSTREAM" == up/t3code && "$FORK_FOLLOW_CHANNEL" == nightly ]] || exit 1
  [[ "$(bash -c 'echo "$UPSTREAM"')" == up/t3code ]]
) > "$root/out" 2> "$root/err"
status=$?
check "sourced: fills what is unset, keeps a set variable, exports the result" eval '[[ $status == 0 ]]'

# Outside a repository, or in one with no commit yet: no file.
rm -rf "$root/repo" && mkdir "$root/repo"
print
check "outside a repository: the defaults" printed "upstream=${nl}series_branch=main${nl}channel=nightly"
git init -q "$root/repo"
print
check "a repository with no commit: the defaults" printed "upstream=${nl}series_branch=main${nl}channel=nightly"

(cd "$root" && bash "$script") > "$root/out" 2> "$root/err"
status=$?
check "run without print: usage, exit 2" eval '[[ $status == 2 ]] && grep -q usage "$root/err"'

echo
if ((failures)); then
  echo "$failures failed"
  exit 1
fi
echo "all passed: $oks ok, 0 skipped"
