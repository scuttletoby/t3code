#!/usr/bin/env bash
# Tests for fork-release.sh against local git repositories and a fake `gh`; no network.
#   bash .github/scripts/fork-release.test.sh            (FORK_RELEASE_SH picks another script)
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(mktemp -d)"
trap 'rm -rf "$root"' EXIT

# Fake gh: `gh api [-X M] PATH [--paginate] [--jq EXPR] [-f/-F k=v]...` served from $root/api.
# fork_test_gh (fork-test-gh.sh) installs it first on PATH, with no token, a .invalid GH_HOST and
# FORK_TEST_MODE, so the script refuses to run if any other gh would answer.
. "$here/fork-test-gh.sh"
mkdir -p "$root/bin" "$root/api"
fork_test_gh "$root/bin" <<'GH'
set -euo pipefail
api="${FAKE_API:?the gh stub needs FAKE_API}"
echo "gh $*" >> "$api/calls"
[[ "$1" == api ]] || { echo "fake gh: only api" >&2; exit 2; }
shift
method=GET path="" jq="" fields=() input=""
while (( $# )); do
  case "$1" in
    -X) method="$2"; shift 2 ;;
    --jq) jq="$2"; shift 2 ;;
    --paginate) shift ;;
    -H) shift 2 ;;
    --input) input="$2"; shift 2 ;;
    -f|-F) fields+=("$2"); shift 2 ;;
    *) path="$1"; shift ;;
  esac
done
# A stop: the call that matches $api/stop_at fails, as a run cut off there would never make it.
# Its line 1 is a pattern; line 2, when set, how many matching calls go through first.
if [[ -s "$api/stop_at" ]]; then
  read -r pattern < "$api/stop_at"
  # shellcheck disable=SC2053
  if [[ "$method $path" == $pattern ]]; then
    skip="$(sed -n 2p "$api/stop_at")"
    if (( ${skip:-0} > 0 )); then
      sed -i "2s/.*/$((skip - 1))/" "$api/stop_at"
    else
      rm "$api/stop_at"
      echo "gh: a stop (HTTP 403)" >&2 # no error that is tried again
      exit 1
    fi
  fi
fi
# A passing fault: $api/faults holds lines "KIND PATTERN"; a call takes the first line when it matches.
# half and lost (uploads) leave the file half stored, or whole with the answer lost.
fault=""
if [[ -s "$api/faults" ]]; then
  read -r kind pattern < "$api/faults"
  # shellcheck disable=SC2053
  if [[ "$method $path" == $pattern ]]; then fault="$kind"; sed -i 1d "$api/faults"; fi
fi
# GitHub's HTML error page, in the words of the real gh with --jq (whatever the status).
unicorn() { echo "invalid character '<' looking for beginning of value" >&2; exit 1; }
case "$fault" in
  502) echo "gh: Server Error (HTTP 502)" >&2; exit 1 ;;
  reset) echo 'Post "https://uploads.github.com": read: connection reset by peer' >&2; exit 1 ;;
  html) unicorn ;;
  401) echo "gh: Bad credentials (HTTP 401)" >&2; exit 1 ;;
esac
# Release assets: $api/asset/<id>.{tag,name,state,body}; $api/rel/<tag> holds the release's id.
asset() { cat "$api/asset/$1.$2"; }
record() { # record ID: the asset as GitHub describes it
  jq -n --argjson id "$1" --arg name "$(asset "$1" name)" --arg state "$(asset "$1" state)" \
    --argjson size "$(wc -c < "$api/asset/$1.body")" --arg sum "$(sha256sum < "$api/asset/$1.body" | cut -d' ' -f1)" \
    '{id: $id, name: $name, state: $state, size: $size, digest: (if $state == "uploaded" then "sha256:" + $sum else null end)}'
}
case "$method $path" in
  "GET repos/me/t3code/releases/latest")
    [[ -s "$api/latest" ]] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    body="{\"tag_name\":\"$(head -n 1 "$api/latest")\"}"
    # Each read takes the next line while one is left: the latest release changing during a run.
    if (( $(wc -l < "$api/latest") > 1 )); then sed -i 1d "$api/latest"; fi ;;
  "GET repos/me/t3code/releases/tags/"*)
    tag="${path##*/}"
    [[ -f "$api/rel/$tag" ]] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    body="$(for f in "$api"/asset/*.tag; do
      [[ -e "$f" && "$(cat "$f")" == "$tag" ]] || continue
      id="$(basename "$f" .tag)"
      record "$id"
    done | jq -s --argjson id "$(cat "$api/rel/$tag")" '{id: $id, assets: .}')" ;;
  "GET repos/me/t3code/releases/"*"/assets?per_page=100")
    rid="${path#*/releases/}" tag="$(grep -lx "${rid%%/*}" "$api"/rel/*)"
    body="$(for f in "$api"/asset/*.tag; do
      [[ ! -e "$f" || "$(cat "$f")" != "${tag##*/}" ]] || record "$(basename "$f" .tag)"
    done | jq -s .)" ;;
  "POST repos/me/t3code/releases") # a new draft, id 50, 51, ...
    tag="${fields[0]#tag_name=}" id=$((50 + $(cat "$api/drafts" 2> /dev/null || echo 0)))
    echo $((id - 49)) > "$api/drafts"
    for f in "${fields[@]}"; do
      case "$f" in
        body=@*) cp "${f#body=@}" "$api/notes" ;;
        name=*) echo "${f#name=}" > "$api/title" ;;
      esac
    done
    [[ " ${fields[*]} " == *" prerelease=false "* ]] || exit 2
    jq --argjson id "$id" --arg tag "$tag" '. + [{id: $id, draft: true, tag_name: $tag}]' "$api/releases.json" > "$api/r.tmp"
    mv "$api/r.tmp" "$api/releases.json"
    echo "$id" > "$api/rel/$tag"
    [[ "$fault" != lost ]] || unicorn
    body="{\"id\":$id}" ;;
  "GET repos/me/t3code/releases/assets/"*)
    cat "$api/asset/${path##*/}.body"; exit 0 ;;
  "DELETE repos/me/t3code/releases/assets/"*)
    id="${path##*/}"
    echo "deleted $(asset "$id" name)" >> "$api/writes"
    rm "$api/asset/$id".*; exit 0 ;;
  "PATCH repos/me/t3code/releases/assets/"*)
    id="${path##*/}" name="${fields[0]#name=}"
    echo "renamed $(asset "$id" name) $name" >> "$api/writes"
    printf '%s' "$name" > "$api/asset/$id.name"; exit 0 ;;
  "POST https://uploads.github.com/repos/me/t3code/releases/"*)
    rid="${path#*/releases/}" rid="${rid%%/*}" name="${path##*name=}"
    tag="$(grep -lx "$rid" "$api"/rel/*)"
    for f in $(grep -lx "$name" "$api"/asset/*.name 2> /dev/null || true); do
      [[ "$(cat "${f%.name}.tag")" == "${tag##*/}" ]] || continue
      echo '{"message":"Validation Failed","errors":[{"code":"already_exists"}]}'
      echo "gh: Validation Failed (HTTP 422)" >&2
      exit 1
    done
    id="$(cat "$api/next_asset")"
    echo $((id + 1)) > "$api/next_asset"
    printf '%s' "${tag##*/}" > "$api/asset/$id.tag"
    printf '%s' "$name" > "$api/asset/$id.name"
    echo uploaded > "$api/asset/$id.state"
    cp "$input" "$api/asset/$id.body"
    if [[ "$fault" == half ]]; then echo starter > "$api/asset/$id.state"; unicorn; fi
    echo "uploaded $name" >> "$api/writes"
    [[ "$fault" != lost ]] || unicorn
    body="$(record "$id")" ;;
  "GET repos/me/t3code/actions/runs/"*"/jobs?filter=latest") body="$(cat "$api/jobs.json")" ;;
  "GET repos/me/t3code") body='{"parent":{"full_name":"up/t3code"}}' ;;
  "GET repos/up/t3code/releases/latest") body="{\"tag_name\":\"$(cat "$api/upstream_latest")\"}" ;;
  "GET repos/up/t3code/releases/tags/"*)
    [[ -f "$api/up-release-${path##*/}" ]] || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    body="$(cat "$api/up-release-${path##*/}")" ;;
  "GET repos/up/t3code/compare/"*) # A...B: how upstream tag B relates to tag A, from the local upstream
    range="${path#*/compare/}" up_git="$api/../gh/up/t3code.git"
    a="$(git -C "$up_git" rev-parse -q --verify "refs/tags/${range%%...*}^{commit}")" \
      && b="$(git -C "$up_git" rev-parse -q --verify "refs/tags/${range#*...}^{commit}")" \
      || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    if [[ "$a" == "$b" ]]; then status=identical
    elif git -C "$up_git" merge-base --is-ancestor "$a" "$b"; then status=ahead
    elif git -C "$up_git" merge-base --is-ancestor "$b" "$a"; then status=behind
    else status=diverged; fi
    body="{\"status\":\"$status\"}" ;;
  "GET repos/me/t3code/compare/"*) # SHA...main: how this fork's main relates to SHA
    range="${path#*/compare/}" me_git="$api/../gh/me/t3code.git"
    [[ ! -e "$api/fail_compare" ]] || { echo "HTTP 502: Bad Gateway" >&2; exit 1; }
    a="$(git -C "$me_git" rev-parse -q --verify "${range%%...*}^{commit}")" \
      && b="$(git -C "$me_git" rev-parse -q --verify "refs/heads/${range#*...}^{commit}")" \
      || { echo "gh: Not Found (HTTP 404)" >&2; exit 1; }
    if [[ "$a" == "$b" ]]; then status=identical
    elif git -C "$me_git" merge-base --is-ancestor "$a" "$b"; then status=ahead
    elif git -C "$me_git" merge-base --is-ancestor "$b" "$a"; then status=behind
    else status=diverged; fi
    body="{\"status\":\"$status\"}" ;;
  "GET repos/me/t3code/releases")
    [[ ! -e "$api/fail_list" ]] || { echo "HTTP 502: Bad Gateway" >&2; exit 1; }
    body="$(cat "$api/releases.json")" ;;
  "DELETE repos/me/t3code/releases/"*)
    id="${path##*/}"
    jq --argjson id "$id" 'map(select(.id != $id))' "$api/releases.json" > "$api/r.tmp"
    mv "$api/r.tmp" "$api/releases.json"
    echo "deleted $id" >> "$api/writes"; exit 0 ;;
  "PATCH repos/me/t3code/releases/"*)
    if [[ "${fields[*]}" == "draft=false make_latest=true" ]]; then
      jq -r --argjson id "${path##*/}" '.[] | select(.id == $id) | .tag_name' "$api/releases.json" > "$api/latest"
    fi
    echo "patched ${path##*/} ${fields[*]}" >> "$api/writes"; exit 0 ;;
  *) echo "fake gh: no route for $method $path" >&2; exit 1 ;;
esac
if [[ -n "$jq" ]]; then jq -r "$jq" <<< "$body"; else echo "$body"; fi
GH

script="$(realpath "${FORK_RELEASE_SH:-$here/fork-release.sh}")"

# Upstream "up/t3code" and this fork "me/t3code" live under $root/gh; git reaches them through the
# github.com URLs the workflow uses.
export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL="$root/gitconfig"
git config --global user.name test
git config --global user.email test@example.invalid
git config --global init.defaultBranch main
git config --global advice.detachedHead false
git config --global url."$root/gh/".insteadOf https://github.com/
export REPOSITORY=me/t3code GITHUB_REPOSITORY=me/t3code
unset GITHUB_OUTPUT GITHUB_STEP_SUMMARY UPSTREAM UPSTREAM_URL ORIGIN WORKFLOW_REF
# The cases below use stable tags; the nightly section sets the channel itself.
export FORK_FOLLOW_CHANNEL=stable

export FAKE_API="$root/api"
# Failed calls are tried again without the waits.
export GH_RETRY_WAITS="0 0 0"
# The script makes its temporary files in a folder of this test: a leftover is seen at the end of
# this file and goes with $root (fork-temp-files.test.sh has the cases, one by one).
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
run() { (cd "$1" && shift && "$script" "$@") > "$root/out" 2>&1; }

# The release's files as the publish job has them (RELEASE_FILES), and draft 9 holding them whole.
mkdir -p "$root/files"
echo zip > "$root/files/a-arm64.zip"
echo exe > "$root/files/a-x64.exe"
echo sums > "$root/files/SHA256SUMS"
export RELEASE_FILES="$root/files/*.zip
$root/files/*.exe
$root/files/SHA256SUMS
"
mk_asset() { # mk_asset TAG NAME BODY [STATE]
  local id
  id="$(cat "$root/api/next_asset")"
  echo $((id + 1)) > "$root/api/next_asset"
  printf '%s' "$1" > "$root/api/asset/$id.tag"
  printf '%s' "$2" > "$root/api/asset/$id.name"
  printf '%s\n' "$3" > "$root/api/asset/$id.body"
  echo "${4:-uploaded}" > "$root/api/asset/$id.state"
}
draft_9() { # draft_9 TAG
  mkdir -p "$root/api/asset" "$root/api/rel"
  echo 100 > "$root/api/next_asset"
  echo 9 > "$root/api/rel/$1"
  mk_asset "$1" a-arm64.zip zip
  mk_asset "$1" a-x64.exe exe
  mk_asset "$1" SHA256SUMS sums
}

reset_api() {
  rm -rf "$root/api"/*
  echo '[]' > "$root/api/releases.json"
  echo "${1:-v0.1.9}" > "$root/api/upstream_latest"
}

# Upstream history: u1 (v0.1.8) - u2 (v0.1.9) - u3 (unreleased, upstream main).
new_upstream() {
  rm -rf "$root/gh" "$root/upwork"
  mkdir -p "$root/gh/up" "$root/gh/me"
  git init -q --bare "$root/gh/up/t3code.git"
  git init -q --bare "$root/gh/me/t3code.git"
  git init -q "$root/upwork"
  (
    cd "$root/upwork"
    git commit -q --allow-empty -m u1 && git tag v0.1.8
    git commit -q --allow-empty -m u2 && git tag -a -m v0.1.9 v0.1.9
    git commit -q --allow-empty -m u3
    git push -q https://github.com/up/t3code.git main --tags
  )
}

# The fork's checkout: $1 (an upstream rev) plus one fork commit, pushed as the fork's main.
new_fork() {
  rm -rf "$root/work"
  git clone -q https://github.com/up/t3code.git "$root/work"
  (
    cd "$root/work"
    git remote set-url origin https://github.com/me/t3code.git
    git checkout -q -B main "$1"
    [[ "${2:-}" == bare ]] || git commit -q --allow-empty -m "fork: own change"
    git push -q --force origin main
  )
}

fork_tag() { (cd "$root/work" && git tag "$1" && git push -q origin "refs/tags/$1"); }

expect_resolved() {
  local name="$1" want="$2"
  if run "$root/work" resolve && grep -qx "version=$want" "$root/out"; then pass "$name"; else fail "$name"; fi
}
expect_refused() {
  local name="$1" pattern="$2"
  shift 2
  if ! run "$@" && grep -q "::error::.*$pattern" "$root/out"; then pass "$name"; else fail "$name"; fi
}

# --- resolve -----------------------------------------------------------------------------------
new_upstream
reset_api
new_fork v0.1.9
expect_resolved "resolve: v0.1.9 plus a fork commit is 0.1.9-fork.1" 0.1.9-fork.1
# The follow config at HEAD (fork-follow-config.sh): its channel where no variable sets one.
follow_config() { (cd "$root/work" && mkdir -p .github && printf '%s\n' "$1" > .github/fork-follow.json && git add -A && git commit -q -m "fork: follow config"); }
follow_config '{"version": 1, "channel": "stable"}'
FORK_FOLLOW_CHANNEL='' expect_resolved "resolve: the follow config's channel applies where no variable sets one" 0.1.9-fork.1
follow_config '{"version": 1, "channel": "nightly"}'
FORK_FOLLOW_CHANNEL=stable expect_resolved "resolve: a set FORK_FOLLOW_CHANNEL wins over the follow config" 0.1.9-fork.1
FORK_FOLLOW_CHANNEL='' expect_refused "resolve: the follow config's nightly channel is the one used" "contains no nightly" "$root/work" resolve
follow_config '{"version": 1, "channel": "stable", "upstream": "other/t3code"}'
expect_refused "resolve: a follow config naming another upstream than the GitHub parent is refused" \
  "UPSTREAM (up/t3code, the GitHub parent in a workflow run) is not .github/fork-follow.json's upstream (other/t3code)" "$root/work" resolve
follow_config '{"version": 1, "channel": "stable", "upstream": "up"}'
expect_refused "resolve: a follow config it cannot use is refused before anything is read" \
  'fork-follow.json at HEAD cannot be used: "upstream" must be owner/name' "$root/work" resolve
new_fork v0.1.9
fork_tag v0.1.9-fork.1
fork_tag v0.1.9-fork.x
expect_resolved "resolve: the next build counts the fork's numbered tags" 0.1.9-fork.2

new_fork main bare
expect_refused "resolve: refuses unreleased upstream commits (upstream main)" "unreleased" "$root/work" resolve
new_fork main
expect_refused "resolve: refuses unreleased upstream commits under fork commits" "unreleased" "$root/work" resolve

(cd "$root/upwork" && git tag v1.0.0 v0.1.8 && git push -q https://github.com/up/t3code.git v1.0.0)
new_fork v0.1.9
expect_refused "resolve: refuses a stray higher tag on an old commit" "not the newest" "$root/work" resolve

new_upstream
reset_api v0.1.9
(cd "$root/upwork" && git tag v0.1.10 main && git push -q https://github.com/up/t3code.git v0.1.10)
new_fork v0.1.10
expect_refused "resolve: refuses a base above upstream's latest release" "above up/t3code's latest" "$root/work" resolve
echo v0.1.10 > "$root/api/upstream_latest"
expect_resolved "resolve: accepts it once upstream marks it latest" 0.1.10-fork.1

reset_api v0.1.10
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.10-fork.3"}]' > "$root/api/releases.json"
new_fork v0.1.9
expect_refused "resolve: refuses a build below a published release (older ref after a newer one)" \
  "v0.1.10-fork.3 is published and not below 0.1.9-fork.1" "$root/work" resolve
echo '[{"id":5,"draft":true,"prerelease":false,"tag_name":"v0.1.10-fork.3"}]' > "$root/api/releases.json"
expect_resolved "resolve: a higher draft does not block (updaters skip drafts)" 0.1.9-fork.1

# already_released: empty state, same commit (lightweight + annotated), stray tag, draft only,
# new commit on top of a released commit, and older commit superseded by a newer published release.
new_upstream
reset_api v0.1.9
new_fork v0.1.9
if run "$root/work" resolve && grep -qx "version=0.1.9-fork.1" "$root/out" \
  && grep -qx "already_released=false" "$root/out" && grep -qx "existing_tag=" "$root/out"; then
  pass "resolve: empty state (no tags, no releases) -> already_released=false, fork.1"
else
  fail "resolve: empty state (no tags, no releases) -> already_released=false, fork.1"
fi
fork_tag v0.1.9-fork.1
if run "$root/work" resolve && grep -qx "version=0.1.9-fork.2" "$root/out" \
  && grep -qx "already_released=false" "$root/out"; then
  pass "resolve: stray tag on HEAD without a published release -> already_released=false, fork.2"
else
  fail "resolve: stray tag on HEAD without a published release -> already_released=false, fork.2"
fi
echo '[{"id":5,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.1"}]' > "$root/api/releases.json"
if run "$root/work" resolve && grep -qx "already_released=false" "$root/out"; then
  pass "resolve: draft release on HEAD does not count as already_released"
else
  fail "resolve: draft release on HEAD does not count as already_released"
fi
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.1"}]' > "$root/api/releases.json"
if run "$root/work" resolve && grep -qx "version=0.1.9-fork.2" "$root/out" \
  && grep -qx "already_released=true" "$root/out" && grep -qx "existing_tag=v0.1.9-fork.1" "$root/out"; then
  pass "resolve: published release on HEAD (lightweight tag) -> already_released=true"
else
  fail "resolve: published release on HEAD (lightweight tag) -> already_released=true"
fi
first_commit="$(git -C "$root/work" rev-parse HEAD)"
(cd "$root/work" && git commit -q --allow-empty -m "fork: second change" && git push -q origin main)
if run "$root/work" resolve && grep -qx "version=0.1.9-fork.2" "$root/out" \
  && grep -qx "already_released=false" "$root/out" && grep -qx "existing_tag=" "$root/out"; then
  pass "resolve: new commit on top of a published release -> already_released=false, fork.2"
else
  fail "resolve: new commit on top of a published release -> already_released=false, fork.2"
fi
(cd "$root/work" && git tag -a -m "annotated release" v0.1.9-fork.2 && git push -q origin refs/tags/v0.1.9-fork.2)
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.1"},
       {"id":6,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.2"}]' > "$root/api/releases.json"
if run "$root/work" resolve && grep -qx "already_released=true" "$root/out" \
  && grep -qx "existing_tag=v0.1.9-fork.2" "$root/out"; then
  pass "resolve: published release on HEAD (annotated tag) -> already_released=true"
else
  fail "resolve: published release on HEAD (annotated tag) -> already_released=true"
fi
# Re-running an older commit whose own tag was never published, after a newer descendant published fork.2:
# checkout a fresh clone at an unreleased middle commit so the newer tag's commit is not local yet.
(
  cd "$root/work"
  git checkout -q "$first_commit"
  git commit -q --allow-empty -m "fork: middle unreleased"
  mid="$(git rev-parse HEAD)"
  git commit -q --allow-empty -m "fork: latest published"
  git tag v0.1.9-fork.3
  git push -q --force origin HEAD:main refs/tags/v0.1.9-fork.3
  git checkout -q --detach "$mid"
)
rm -rf "$root/oldwork"
git clone -q --no-tags "https://github.com/me/t3code.git" "$root/oldwork"
(
  cd "$root/oldwork"
  mid="$(git rev-parse HEAD~1)"
  git checkout -q --detach "$mid"
  git branch -D main > /dev/null
  git gc -q --prune=now
)
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.1"},
       {"id":7,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.3"}]' > "$root/api/releases.json"
if run "$root/oldwork" resolve && grep -qx "already_released=true" "$root/out" \
  && grep -qx "existing_tag=v0.1.9-fork.3" "$root/out"; then
  pass "resolve: older unreleased commit covered by a newer published descendant -> already_released=true"
else
  fail "resolve: older unreleased commit covered by a newer published descendant -> already_released=true"
fi

# --- the nightly channel (fork-channel.sh) ----------------------------------------------------
# Upstream: u1 (v0.1.9) - n1 (v0.1.10-nightly.20261113.4630) - u3 (untagged, upstream main).
nt=v0.1.10-nightly.20261113.4630
nightly_upstream() {
  rm -rf "$root/gh" "$root/upwork"
  mkdir -p "$root/gh/up" "$root/gh/me"
  git init -q --bare "$root/gh/up/t3code.git"
  git init -q --bare "$root/gh/me/t3code.git"
  git init -q "$root/upwork"
  (
    cd "$root/upwork"
    git commit -q --allow-empty -m u1 && git tag v0.1.9
    git commit -q --allow-empty -m n1 && git tag "$nt"
    git commit -q --allow-empty -m u3
    git push -q https://github.com/up/t3code.git main --tags
  )
}
up_released() { echo "{\"tag_name\":\"$1\",\"draft\":${2:-false},\"prerelease\":true}" > "$root/api/up-release-$1"; }
nightly_upstream
reset_api
up_released "$nt"
new_fork "$nt"
export FORK_FOLLOW_CHANNEL=nightly
expect_resolved "nightly: a published nightly plus a fork commit is <nightly>.fork.1" "${nt#v}.fork.1"
grep -qx "tag=$nt.fork.1" "$root/out" && pass "nightly: its tag is v<nightly>.fork.1" || fail "nightly: its tag is v<nightly>.fork.1"
fork_tag "$nt.fork.1"
expect_resolved "nightly: the next build counts the <nightly>.fork.N tags" "${nt#v}.fork.2"
echo "[{\"id\":5,\"draft\":false,\"prerelease\":false,\"tag_name\":\"$nt.fork.1\"}]" > "$root/api/releases.json"
if run "$root/work" resolve && grep -qx "already_released=true" "$root/out" \
  && grep -qx "existing_tag=$nt.fork.1" "$root/out"; then
  pass "nightly: published <nightly>.fork.1 on HEAD -> already_released=true"
else
  fail "nightly: published <nightly>.fork.1 on HEAD -> already_released=true"
fi
echo '[]' > "$root/api/releases.json"
unset FORK_FOLLOW_CHANNEL
expect_resolved "nightly: the default channel is nightly" "${nt#v}.fork.2"
export FORK_FOLLOW_CHANNEL=nightly
up_released "$nt" true
expect_refused "nightly: a nightly whose upstream release is a draft is refused" "not published" "$root/work" resolve
rm "$root/api/up-release-$nt"
expect_refused "nightly: a nightly with no upstream release is refused" "Could not read up/t3code's release of $nt" "$root/work" resolve
up_released "$nt"
new_fork main
expect_refused "nightly: untagged upstream commits after the nightly are refused" "unreleased" "$root/work" resolve
new_fork v0.1.9
expect_refused "nightly: a series with no nightly tag is refused" "contains no nightly" "$root/work" resolve
FORK_FOLLOW_CHANNEL=beta expect_refused "nightly: an unknown channel is refused" "FORK_FOLLOW_CHANNEL is 'beta'" "$root/work" resolve

# Ordering: a published fork release of a nightly is on the updaters' stable track, so it blocks
# a lower build; an upstream-style nightly name (another track) does not.
export FORK_FOLLOW_CHANNEL=stable
reset_api v0.1.9
echo "[{\"id\":5,\"draft\":false,\"prerelease\":false,\"tag_name\":\"$nt.fork.1\"}]" > "$root/api/releases.json"
expect_refused "nightly: a published <nightly>.fork.1 blocks a lower build" "$nt.fork.1 is published and not below 0.1.9-fork.1" "$root/work" resolve
echo '[{"id":5,"draft":false,"prerelease":true,"tag_name":"v0.1.11-nightly.20261114.1"}]' > "$root/api/releases.json"
expect_resolved "nightly: an upstream-style nightly release (another track) does not block" 0.1.9-fork.1
export FORK_FOLLOW_CHANNEL=nightly
nightly_upstream
reset_api
up_released "$nt"
new_fork "$nt"
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.10-fork.4"}]' > "$root/api/releases.json"
expect_refused "nightly: a published v0.1.10-fork.4 whose upstream v0.1.10 is gone cannot be ordered -> refused" \
  "Could not compare up/t3code v0.1.10 with $nt" "$root/work" resolve
(cd "$root/upwork" && git tag v0.1.10 "$nt" && git push -q https://github.com/up/t3code.git v0.1.10) > /dev/null 2>&1
expect_resolved "nightly: <nightly>.fork.1 is above a stable fork release of the same X.Y.Z it contains" "${nt#v}.fork.1"
echo "[{\"id\":5,\"draft\":false,\"prerelease\":false,\"tag_name\":\"v0.1.10-nightly.20261113.4631.fork.1\"}]" > "$root/api/releases.json"
expect_refused "nightly: a newer published nightly release blocks an older one" "4631.fork.1 is published and not below" "$root/work" resolve
# A plain X.Y.Z sorts above every pre-release of it, in the app as in semver (compareSemverVersions).
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.10"}]' > "$root/api/releases.json"
expect_refused "nightly: a published plain v0.1.10 blocks a <0.1.10 nightly>.fork.1 (the app ranks it lower)" \
  "v0.1.10 is published and not below ${nt#v}.fork.1" "$root/work" resolve

# A nightly tag on another upstream branch than the default one, even one that is the newest in
# the series' history, is not one of upstream's nightlies.
side=v0.1.10-nightly.20261114.4700
(cd "$root/upwork" && git checkout -q -b side "$nt" && git commit -q --allow-empty -m side && git tag "$side" \
  && git push -q https://github.com/up/t3code.git "refs/tags/$side" && git checkout -q main) > /dev/null 2>&1
echo '[]' > "$root/api/releases.json"
up_released "$side"
new_fork "$side"
expect_refused "nightly: a nightly tag that is not on upstream's default branch is refused" \
  "$side is not on up/t3code's default branch" "$root/work" resolve

# Upstream names a nightly after the release it leads up to: v0.1.9-nightly.20261109.4443 is older
# than v0.1.9, yet its fork build sorts above a published v0.1.9-fork.1. Nightly 4515 is the
# v0.1.9 commit itself. Upstream: o1 (4443) - s1 (v0.1.9 = 4515) - main.
old_n=v0.1.9-nightly.20261109.4443 same_n=v0.1.9-nightly.20261110.4515
rm -rf "$root/gh" "$root/upwork"
mkdir -p "$root/gh/up" "$root/gh/me"
git init -q --bare "$root/gh/up/t3code.git"
git init -q --bare "$root/gh/me/t3code.git"
git init -q "$root/upwork"
(cd "$root/upwork" && git commit -q --allow-empty -m o1 && git tag "$old_n" \
  && git commit -q --allow-empty -m s1 && git tag v0.1.9 && git tag "$same_n" \
  && git commit -q --allow-empty -m u3 && git push -q https://github.com/up/t3code.git main --tags) > /dev/null 2>&1
reset_api v0.1.9
up_released "$old_n"
up_released "$same_n"
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.1"}]' > "$root/api/releases.json"
new_fork "$old_n"
expect_refused "nightly: a build of a nightly older than a published v0.1.9-fork.1's v0.1.9 is refused" \
  "v0.1.9-fork.1 is published and built on up/t3code v0.1.9, which $old_n does not contain" "$root/work" resolve
new_fork "$same_n"
expect_resolved "nightly: a nightly that contains v0.1.9 goes forward from v0.1.9-fork.1" "${same_n#v}.fork.1"
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.1"},
       {"id":9,"draft":true,"prerelease":false,"tag_name":"'"$old_n"'.fork.1"}]' > "$root/api/releases.json"
expect_refused "nightly: publish re-checks that ancestry (v0.1.9-fork.1 published during the build)" \
  "which $old_n does not contain" "$root/work" publish 9 "$old_n.fork.1" "${old_n#v}.fork.1"
[[ ! -e "$root/api/writes" ]] || fail "nightly: nothing written for an older nightly"

# Publish re-checks upstream's release of the nightly: one withdrawn during the build (release
# deleted, or set back to draft) is not published to auto-updating installs.
echo '[{"id":9,"draft":true,"prerelease":false,"tag_name":"'"$same_n"'.fork.1"}]' > "$root/api/releases.json"
rm -f "$root/api/writes"
rm "$root/api/up-release-$same_n"
expect_refused "nightly: publish refuses a nightly whose upstream release was deleted during the build" \
  "Could not read up/t3code's release of $same_n" "$root/work" publish 9 "$same_n.fork.1" "${same_n#v}.fork.1"
[[ ! -e "$root/api/writes" ]] || fail "nightly: nothing written for a withdrawn nightly"
rm -f "$root/api/writes"
up_released "$same_n" true
expect_refused "nightly: publish refuses a nightly whose upstream release went back to draft" \
  "release of $same_n is not published" "$root/work" publish 9 "$same_n.fork.1" "${same_n#v}.fork.1"
[[ ! -e "$root/api/writes" ]] || fail "nightly: nothing written for a nightly back in draft"
rm -f "$root/api/writes"
up_released "$same_n"
draft_9 "$same_n.fork.1"
if run "$root/work" publish 9 "$same_n.fork.1" "${same_n#v}.fork.1" \
  && grep -qx "patched 9 draft=false make_latest=true" "$root/api/writes"; then
  pass "nightly: publish goes ahead while upstream's release of the nightly is published"
else
  fail "nightly: publish goes ahead while upstream's release of the nightly is published"
fi
export FORK_FOLLOW_CHANNEL=stable

# version_gt / newest_first (fork-channel.sh): numbers compare as numbers, forms rank as semver.
. "$(dirname "$script")/fork-channel.sh"
vcase() { # vcase A B WANT: version_gt A B exits WANT
  local got=0
  version_gt "$1" "$2" || got=$?
  [[ "$got" == "$3" ]] && pass "version_gt $1 $2 -> $3" || { : > "$root/out"; fail "version_gt $1 $2 -> $3 (got $got)"; }
}
vcase v0.1.10-nightly.20261112.1000 v0.1.10-nightly.20261112.999 0
vcase v0.1.10-nightly.20261113.1 v0.1.10-nightly.20261112.9999 0
vcase v0.1.10-nightly.20261113.4630.fork.1 v0.1.10-nightly.20261113.4630 0
vcase v0.1.10-nightly.20261113.4630.fork.10 v0.1.10-nightly.20261113.4630.fork.9 0
vcase v0.1.10-nightly.20261113.4630.fork.9 v0.1.10-nightly.20261113.4631 1
vcase 0.1.10-nightly.20261113.1.fork.1 v0.1.10-fork.3 0
# Plain X.Y.Z above every pre-release of it, as compareSemverVersions has it (checked with the app:
# -1 for the first two pairs, 1 for the next two).
vcase v0.1.10-fork.1 v0.1.10 1
vcase v0.1.10-nightly.20261113.1.fork.1 v0.1.10 1
vcase v0.1.10 v0.1.10-fork.1 0
vcase v0.1.10 v0.1.10-nightly.20261113.4630.fork.1 0
vcase v0.1.11 v0.1.10-nightly.20261113.4630.fork.1 0
vcase v0.1.10 v0.1.10 1
vcase v0.1.10-rc.1 v0.1.9 2
got="$(printf '%s\n' v0.1.10-nightly.20261112.999 v0.1.10-nightly.20261112.1000 v0.1.9 v0.1.10-nightly.20261112.1000.fork.2 | newest_first | tr '\n' ' ')"
[[ "$got" == "v0.1.10-nightly.20261112.1000.fork.2 v0.1.10-nightly.20261112.1000 v0.1.10-nightly.20261112.999 v0.1.9 " ]] \
  && pass "newest_first orders by version, not by name" || { echo "$got" > "$root/out"; fail "newest_first orders by version, not by name"; }
printf 'v0.1.9\nv0.1.10-rc.1\n' | newest_first > /dev/null && fail "newest_first fails on a form it cannot order" \
  || pass "newest_first fails on a form it cannot order"
new_upstream

# --- the macOS part (#2699) ------------------------------------------------------------------
# Releases in the fake API: their assets under $root/api/asset, the latest in $root/api/latest.
mac_reset() {
  rm -rf "$root/api/asset" "$root/api/rel" "$root/mac"
  reset_api
  mkdir -p "$root/api/asset" "$root/api/rel"
  echo 100 > "$root/api/next_asset"
}
feed() { # feed VERSION: a latest-mac.yml for macOS VERSION
  printf 'version: %s\nfiles:\n  - url: T3-Code-%s-arm64.zip\n    sha512: x\n  - url: T3-Code-%s-arm64.dmg\n    sha512: y\npath: T3-Code-%s-arm64.zip\n' "$1" "$1" "$1" "$1"
}
sum_of() { printf '%s\n' "$1" | sha256sum | cut -d' ' -f1; }
# mk_published TAG ID MAC [CREATED]: a published release TAG with its server archive and the macOS part
# of version MAC (its own, or one it carries), each file's body its name and MAC.
mk_published() {
  local tag="$1" version="${1#v}" mac="$3" name sums=""
  echo "$2" > "$root/api/rel/$tag"
  mk_asset "$tag" "t3-$version-linux-x64.tar.gz" "server $version"
  sums+="$(sum_of "server $version")  t3-$version-linux-x64.tar.gz"$'\n'
  for name in "T3-Code-$mac-arm64.zip" "T3-Code-$mac-arm64.dmg"; do
    mk_asset "$tag" "$name" "$name"
    mk_asset "$tag" "$name.blockmap" "map $name"
    sums+="$(sum_of "$name")  $name"$'\n'
  done
  mk_asset "$tag" T3-Code-Mac.dmg "T3-Code-$mac-arm64.dmg"
  sums+="$(sum_of "T3-Code-$mac-arm64.dmg")  T3-Code-Mac.dmg"$'\n'
  mk_asset "$tag" latest-mac.yml "$(feed "$mac")"
  mk_asset "$tag" SHA256SUMS "${sums%$'\n'}"
  jq --arg tag "$tag" --argjson id "$2" --arg at "${4:-2026-12-2${2}T00:00:00Z}" \
    '. + [{id: $id, draft: false, prerelease: false, tag_name: $tag, created_at: $at}]' "$root/api/releases.json" > "$root/api/r.tmp"
  mv "$root/api/r.tmp" "$root/api/releases.json"
  echo "$tag" > "$root/api/latest"
}
# mk_build DIR VERSION BUILD: what the follow-up's macOS build of VERSION leaves in DIR (BUILD tells builds apart).
mk_build() {
  rm -rf "$1" && mkdir -p "$1"
  local name
  for name in "T3-Code-$2-arm64.zip" "T3-Code-$2-arm64.dmg"; do
    printf '%s %s\n' "$name" "$3" > "$1/$name"
    printf 'map %s %s\n' "$name" "$3" > "$1/$name.blockmap"
  done
  feed "$2" > "$1/latest-mac.yml"
}
assets_of() { # the uploaded assets of release TAG, by name
  local f
  for f in "$root"/api/asset/*.tag; do
    [[ -e "$f" && "$(cat "$f")" == "$1" ]] || continue
    printf '%s\n' "$(cat "${f%.tag}.name")"
  done | sort
}
body_of() { # body_of TAG NAME
  local f
  for f in "$root"/api/asset/*.tag; do
    if [[ "$(cat "$f")" == "$1" && "$(cat "${f%.tag}.name")" == "$2" ]]; then cat "${f%.tag}.body"; fi
  done
}
# A Mac app's view of release TAG: its feed names VERSION and every file the feed names is there.
feed_ok() { # feed_ok TAG VERSION
  [[ "$(body_of "$1" latest-mac.yml | sed -n 's/^version: //p')" == "$2" ]] || return 1
  local names
  names="$(assets_of "$1")"
  grep -qx "T3-Code-$2-arm64.zip" <<< "$names" && grep -qx "T3-Code-$2-arm64.dmg" <<< "$names"
}
# Whole: that, SHA256SUMS holds each macOS file's hash and the server archive's line, and nothing
# else is left (no NAME.new, no macOS file of another version).
mac_whole() { # mac_whole TAG VERSION
  local name left
  feed_ok "$1" "$2" || return 1
  [[ "$(body_of "$1" T3-Code-Mac.dmg)" == "$(body_of "$1" "T3-Code-$2-arm64.dmg")" ]] || return 1
  [[ "$(grep -c '  T3-Code-Mac.dmg$' <<< "$(body_of "$1" SHA256SUMS)")" == 1 ]] || return 1
  for name in T3-Code-Mac.dmg "T3-Code-$2-arm64.zip" "T3-Code-$2-arm64.dmg"; do
    grep -qx "$(body_of "$1" "$name" | sha256sum | cut -d' ' -f1)  $name" <<< "$(body_of "$1" SHA256SUMS)" || return 1
  done
  grep -q "  t3-${1#v}-linux-x64.tar.gz$" <<< "$(body_of "$1" SHA256SUMS)" || return 1
  left="$(assets_of "$1" | grep -E '\.new$|^T3-Code-' | grep -vE -- "-$2-arm64\.|^T3-Code-Mac\.dmg$" || true)"
  [[ -z "$left" ]]
}
# Runs the follow-up's two steps: mac-sums, then mac-add.
mac_follow() { # mac_follow TAG BUILD_DIR
  run "$root/work" mac-sums "$1" "$2" && run "$root/work" mac-add "$1" "${1#v}" "$2"
}
old=v0.1.9-fork.1 new=v0.1.9-fork.2
new_upstream
new_fork v0.1.9

mac_reset
echo '{"jobs":[{"name":"Desktop macOS arm64 / Build macOS arm64","conclusion":"cancelled","runner_name":null,"steps":[]},
  {"name":"Verify macOS signatures","conclusion":"skipped","runner_name":null,"steps":[]},
  {"name":"Desktop Linux x64 / Build Linux x64","conclusion":"success","runner_name":"r","steps":[{}]}]}' > "$root/api/jobs.json"
export GITHUB_RUN_ID=7
if run "$root/work" mac-lost; then pass "mac-lost: macOS jobs no runner took (GitHub had no Mac) let the release go"; else fail "mac-lost: macOS jobs no runner took (GitHub had no Mac) let the release go"; fi
echo '{"jobs":[{"name":"Desktop macOS arm64 / Build macOS arm64","conclusion":"failure","runner_name":"mac","steps":[{},{}]},
  {"name":"Verify macOS signatures","conclusion":"skipped","runner_name":null,"steps":[]}]}' > "$root/api/jobs.json"
expect_refused "mac-lost: a macOS build that failed in its own code still stops the release" \
  "failed in its own code" "$root/work" mac-lost
# Called from fork-follow.yml, every job name starts with the caller's job name (run 51868285391: the Mac
# build ran, GitHub found no hosted Mac for the signature check and cancelled it).
echo '{"jobs":[{"name":"Release / Route macOS jobs","conclusion":"success","runner_name":"r","steps":[{}]},
  {"name":"Release / Desktop macOS arm64 / Build macOS arm64","conclusion":"success","runner_name":"r","steps":[{}]},
  {"name":"Release / Verify macOS signatures","conclusion":"cancelled","runner_name":"","steps":[]},
  {"name":"Release / Desktop macOS arm64 / Verify","conclusion":"skipped","runner_name":null,"steps":[]},
  {"name":"Release / Add macOS to the release","conclusion":"skipped","runner_name":null,"steps":[]},
  {"name":"Release / Hand the follow-up'"'"'s end to macos_follow","conclusion":"skipped","runner_name":null,"steps":[]}]}' > "$root/api/jobs.json"
if run "$root/work" mac-lost; then pass "mac-lost: a called run's (prefixed) macOS job no runner took lets the release go"; else fail "mac-lost: a called run's (prefixed) macOS job no runner took lets the release go"; fi
sed -i 's/"cancelled"/"abandoned"/' "$root/api/jobs.json"
if run "$root/work" mac-lost; then pass "mac-lost: ... also when GitHub calls that end abandoned"; else fail "mac-lost: ... also when GitHub calls that end abandoned"; fi
echo '{"jobs":[{"name":"Release / Desktop macOS arm64 / Build macOS arm64","conclusion":"success","runner_name":"r","steps":[{}]},
  {"name":"Release / Verify macOS signatures","conclusion":"failure","runner_name":"mac","steps":[{},{}]}]}' > "$root/api/jobs.json"
expect_refused "mac-lost: a called run's (prefixed) macOS check that failed on a runner still stops the release" \
  "Release / Verify macOS signatures ended failure" "$root/work" mac-lost
echo '{"jobs":[{"name":"Release / Route macOS jobs","conclusion":"cancelled","runner_name":"","steps":[]},
  {"name":"Release / Add macOS to the release","conclusion":"skipped","runner_name":null,"steps":[]}]}' > "$root/api/jobs.json"
expect_refused "mac-lost: route and the follow-up's jobs are no macOS build or check" \
  "lists no macOS job" "$root/work" mac-lost
unset GITHUB_RUN_ID

# The newest release lost its feed in a stopped swap: the one before it is carried, whole and checked.
mac_reset
mk_published "$old" 1 0.1.9-fork.1
mk_published "$new" 2 0.1.9-fork.1
rm "$root/api/asset/$(grep -lx latest-mac.yml "$root"/api/asset/*.name | tail -n 1 | xargs basename | cut -d. -f1)".*
mkdir -p "$root/mac/out"
if run "$root/work" mac-carry "$root/mac/out" "$root/mac/sums" \
  && [[ "$(sed -n 's/^version: //p' "$root/mac/out/latest-mac.yml")" == 0.1.9-fork.1 ]] \
  && (cd "$root/mac/out" && sha256sum --check --quiet "$root/mac/sums") && [[ "$(wc -l < "$root/mac/sums")" == 2 ]] \
  && [[ -f "$root/mac/out/T3-Code-0.1.9-fork.1-arm64.zip.blockmap" ]]; then
  pass "mac-carry: carries the newest whole macOS part (feed, files, blockmaps), checked against its SHA256SUMS"
else
  fail "mac-carry: carries the newest whole macOS part (feed, files, blockmaps), checked against its SHA256SUMS"
fi

# A release published with the macOS part it carried, and its own macOS built later.
carried_release() {
  mac_reset
  mk_published "$old" 1 0.1.9-fork.1
  mk_published "$new" 2 0.1.9-fork.1
  fork_tag "$new" 2> /dev/null || true
  rm -f "$root/api/writes"
}
carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
if run "$root/work" mac-state "$new" && grep -qx macos=build "$root/out" && grep -qx "ref=$(git -C "$root/work" rev-parse HEAD)" "$root/out" \
  && mac_follow "$new" "$root/mac/b1" && mac_whole "$new" 0.1.9-fork.2 \
  && ! grep -qE '0\.1\.9-fork\.1|\.new$' <<< "$(assets_of "$new")" && grep -q "one" <<< "$(body_of "$new" T3-Code-0.1.9-fork.2-arm64.zip)"; then
  pass "mac-add: the follow-up puts its macOS in the latest release, then drops the carried files"
else
  fail "mac-add: the follow-up puts its macOS in the latest release, then drops the carried files"
fi
rm -f "$root/api/writes"
if mac_follow "$new" "$root/mac/b1" && [[ ! -e "$root/api/writes" ]] && run "$root/work" mac-state "$new" && grep -qx macos=done "$root/out"; then
  pass "mac-add: runs again: nothing is written, and the state reads done"
else
  fail "mac-add: runs again: nothing is written, and the state reads done"
fi

carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
echo "half POST https://uploads.github.com/*arm64.zip" > "$root/api/faults"
if mac_follow "$new" "$root/mac/b1" && mac_whole "$new" 0.1.9-fork.2 && [[ ! -s "$root/api/faults" ]]; then
  pass "mac-add: a half-uploaded file is deleted and sent again"
else
  fail "mac-add: a half-uploaded file is deleted and sent again"
fi

# Stops half-way (before the feed's swap): Mac apps keep the carried feed, whose files are all there;
# the next follow-up (another build) finishes with its own files.
carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
echo "POST https://uploads.github.com/repos/me/t3code/releases/2/assets?name=latest-mac.yml.new" > "$root/api/stop_at"
mac_follow "$new" "$root/mac/b1" || true
mk_build "$root/mac/b2" 0.1.9-fork.2 two
if feed_ok "$new" 0.1.9-fork.1 && run "$root/work" mac-state "$new" && grep -qx macos=build "$root/out" \
  && mac_follow "$new" "$root/mac/b2" && mac_whole "$new" 0.1.9-fork.2 \
  && grep -q two <<< "$(body_of "$new" T3-Code-0.1.9-fork.2-arm64.dmg)"; then
  pass "mac-add: stopped before the swap, the carried feed still holds; the next run finishes with its own build"
else
  fail "mac-add: stopped before the swap, the carried feed still holds; the next run finishes with its own build"
fi

# Stops inside the swap: latest-mac.yml deleted, latest-mac.yml.new not renamed yet. The next run
# finds the feed missing and finishes the rename itself, without a build.
carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
# The first rename is SHA256SUMS', the second the feed's.
printf '%s\n' "PATCH repos/me/t3code/releases/assets/*" 1 > "$root/api/stop_at"
mac_follow "$new" "$root/mac/b1" || true
before="$(assets_of "$new")"
mkdir -p "$root/mac/empty"
if ! grep -qx latest-mac.yml <<< "$before" && grep -qx latest-mac.yml.new <<< "$before" \
  && run "$root/work" mac-state "$new" && grep -qx macos=finish "$root/out" \
  && run "$root/work" mac-add "$new" 0.1.9-fork.2 "$root/mac/empty" && mac_whole "$new" 0.1.9-fork.2 \
  && ! grep -qE '0\.1\.9-fork\.1|\.new$' <<< "$(assets_of "$new")"; then
  pass "mac-add: stopped inside the swap (no feed), the next run renames the waiting feed without a build"
else
  fail "mac-add: stopped inside the swap (no feed), the next run renames the waiting feed without a build"
fi

# The fixed Mac download is swapped last. A stop here must not trigger a second build
# or leave a stale download after the updater feed has already advanced.
carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
printf '%s\n' "PATCH repos/me/t3code/releases/assets/*" 2 > "$root/api/stop_at"
mac_follow "$new" "$root/mac/b1" || true
if feed_ok "$new" 0.1.9-fork.2 && grep -qx T3-Code-Mac.dmg.new <<< "$(assets_of "$new")" \
  && run "$root/work" mac-state "$new" && grep -qx macos=finish "$root/out" \
  && run "$root/work" mac-add "$new" 0.1.9-fork.2 "$root/mac/empty" && mac_whole "$new" 0.1.9-fork.2; then
  pass "mac-add: a stop after the feed moves is repaired for the download page without rebuilding"
else
  fail "mac-add: a stop after the feed moves is repaired for the download page without rebuilding"
fi

# A newer release first: at the start nothing is written; during the run, the old feed stays.
carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
mk_published v0.1.9-fork.3 3 0.1.9-fork.3
rm -f "$root/api/writes"
if run "$root/work" mac-state "$new" && grep -qx macos=done "$root/out" && run "$root/work" mac-add "$new" 0.1.9-fork.2 "$root/mac/b1" \
  && [[ ! -e "$root/api/writes" ]]; then
  pass "mac-add: a follow-up for a release that is no longer the latest does nothing"
else
  fail "mac-add: a follow-up for a release that is no longer the latest does nothing"
fi
# tidy may have removed that release by the time its Mac build is done.
rm "$root/api/rel/$new"
if mac_follow "$new" "$root/mac/b1" && [[ ! -e "$root/api/writes" ]] && ! grep -qv -- '-arm64\.\|T3-Code-Mac\.dmg$' "$root/mac/b1/SHA256SUMS"; then
  pass "mac-sums: a late Mac build of a release that is gone ends well and writes nothing"
else
  fail "mac-sums: a late Mac build of a release that is gone ends well and writes nothing"
fi
carried_release
mk_build "$root/mac/b1" 0.1.9-fork.2 one
mk_published v0.1.9-fork.3 3 0.1.9-fork.3
printf '%s\n' "$new" v0.1.9-fork.3 > "$root/api/latest"
rm -f "$root/api/writes"
if mac_follow "$new" "$root/mac/b1" && [[ "$(body_of "$new" latest-mac.yml | sed -n 's/^version: //p')" == 0.1.9-fork.1 ]] \
  && ! grep -q "^renamed latest-mac.yml" "$root/api/writes" && mac_whole v0.1.9-fork.3 0.1.9-fork.3; then
  pass "mac-add: a newer release published during the build keeps the old release's feed as it was"
else
  fail "mac-add: a newer release published during the build keeps the old release's feed as it was"
fi
carried_release
(cd "$root/work" && git commit -q --allow-empty -m "fork: later")
expect_refused "mac-state: a follow-up must build the tag's own commit" "not $new's commit" "$root/work" mac-state "$new"
rm -rf "$root/api/asset" "$root/api/rel" "$root/mac"

# --- tidy (#3240) ------------------------------------------------------------------------------
# Newest first: 13 builds of today (now = 12:00Z), one every half hour, then older days and an older base.
export FORK_RELEASE_NOW; FORK_RELEASE_NOW="$(date -ud 2027-01-02T12:00:00Z +%s)"
nb=v0.1.10-nightly.20261222.6600 ob=v0.1.9-nightly.20261219.6478
tidy_list() { # lines "ID TAG PUBLISHED [COMMIT]" on stdin
  reset_api
  jq -Rn '[inputs | split(" ") | {id: (.[0] | tonumber), tag_name: .[1], published_at: .[2], draft: false,
    prerelease: false, target_commitish: (.[3] // "c\(.[0])")}]' > "$root/api/releases.json"
  jq -r '.[0].tag_name' "$root/api/releases.json" > "$root/api/latest"
}
# The oldest one is the floor here, so the rules above it show; the floor has its own tests below.
export FORK_RELEASE_TIDY_CONFIG="$root/tidy.json"
tidy_floor() { jq -n --arg floor "$1" '{floor: $floor}' > "$FORK_RELEASE_TIDY_CONFIG"; }
tidy_floor "$ob.fork.0"
tidy_day() {
  local i
  for ((i = 13; i >= 1; i--)); do
    echo "$((100 + i)) $nb.fork.$((20 + i)) $(date -ud "@$((FORK_RELEASE_NOW - (13 - i) * 1800))" +%FT%TZ)"
  done
  echo "20 $nb.fork.20 2027-01-01T20:00:00Z"
  echo "19 $nb.fork.19 2027-01-01T19:00:00Z"
  for i in 18 17 16 15; do echo "$i $nb.fork.$i 2026-12-$((i + 7))T10:00:00Z"; done
  echo "14 $nb.fork.14 2026-12-20T10:00:00Z"
  echo "13 $nb.fork.13 2026-12-20T09:00:00Z"
  echo "6 $ob.fork.2 2026-12-19T10:00:00Z"
  echo "5 $ob.fork.1 2026-12-19T09:00:00Z"
  echo "1 $ob.fork.0 2026-12-18T09:00:00Z"
}
left() { jq -r 'map(.id) | sort | join(" ")' "$root/api/releases.json"; }
# Today: 107 (replaced at 09:30Z) is the oldest one replaced less than 3 hours ago, 106 was replaced at 09:00Z.
# Then the last build of each of the 7 newest days (to 12-20), and 6, older but the last on its upstream version.
keep="1 6 14 15 16 17 18 20 107 108 109 110 111 112 113"
tidy_day | tidy_list
if run "$root/work" tidy list && [[ ! -e "$root/api/writes" ]] && grep -q "15 stay (0 of them only for the floor, $ob.fork.0), 9 can go (mode: list" "$root/out" \
  && grep -q "^remove 106 $nb.fork.26 .* -$" "$root/out" && grep -q "^keep 107 .* replaced less than 3 hours ago$" "$root/out" \
  && grep -q "^keep 6 .* the last on its upstream version$" "$root/out"; then
  pass "tidy: list names the old builds and removes nothing"
else fail "tidy: list names the old builds and removes nothing"; fi
if run "$root/work" tidy delete && [[ "$(left)" == "$keep" && "$(head -n 1 "$root/api/writes")" == "deleted 5" ]]; then
  pass "tidy: delete keeps the newest, the last 3 hours, each day's last and each upstream version's last, oldest first"
else fail "tidy: delete keeps the newest, the last 3 hours, each day's last and each upstream version's last, oldest first"; fi
if run "$root/work" tidy delete && [[ "$(left)" == "$keep" && "$(wc -l < "$root/api/writes")" == 9 ]]; then
  pass "tidy: a second run finds nothing to do"
else fail "tidy: a second run finds nothing to do"; fi

# A stop half-way: what is gone stays gone, and the next run ends the same as a whole one.
tidy_day | tidy_list
printf '%s\n4\n' "DELETE repos/me/t3code/releases/*" > "$root/api/stop_at"
if ! run "$root/work" tidy delete && grep -q "::error::Could not remove the release of .* after 4" "$root/out" \
  && run "$root/work" tidy delete && [[ "$(left)" == "$keep" ]]; then
  pass "tidy: a stopped run is finished by the next one"
else fail "tidy: a stopped run is finished by the next one"; fi

# Drafts (a release being made), pre-releases and tags of another form are not its business.
tidy_day | tidy_list
jq 'map(if .id == 5 then .draft = true elif .id == 13 then .prerelease = true elif .id == 19 then .tag_name = "tools-v1" else . end)' \
  "$root/api/releases.json" > "$root/api/r.tmp" && mv "$root/api/r.tmp" "$root/api/releases.json"
if run "$root/work" tidy delete && [[ "$(left)" == "1 5 6 13 14 15 16 17 18 19 20 107 108 109 110 111 112 113" ]]; then
  pass "tidy: leaves drafts, pre-releases and other tags alone"
else fail "tidy: leaves drafts, pre-releases and other tags alone"; fi

# Two releases of one commit: a tag without a release there would turn fork-follow's report red.
tidy_day | sed -e '1s/$/ same/' -e '/^102 /s/$/ same/' | tidy_list
if run "$root/work" tidy list && grep -q "^keep 102 .* the commit of the latest$" "$root/out"; then
  pass "tidy: keeps a build of the latest one's commit"
else fail "tidy: keeps a build of the latest one's commit"; fi

tidy_day | tidy_list
echo "$nb.fork.20" > "$root/api/latest"
if run "$root/work" tidy delete && [[ ! -e "$root/api/writes" ]] && grep -q "::notice::.*nothing was removed" "$root/out"; then
  pass "tidy: removes nothing while someone has made an older build the latest"
else fail "tidy: removes nothing while someone has made an older build the latest"; fi
tidy_day | tidy_list
expect_refused "tidy: an unknown mode is refused" "not list or delete" "$root/work" tidy yes
touch "$root/api/fail_list"
expect_refused "tidy: a failed release listing removes nothing" "Could not list the releases" "$root/work" tidy delete
[[ ! -e "$root/api/writes" ]] || fail "tidy: nothing written after a failure"
echo '[]' > "$root/api/releases.json"; rm "$root/api/fail_list"
if run "$root/work" tidy delete && [[ ! -e "$root/api/writes" ]]; then pass "tidy: an empty list is no error"; else fail "tidy: an empty list is no error"; fi

# The floor: 104. 105 and 106 may go; 101-103, 19, 13 and 5 are what only the floor keeps.
floored="1 5 6 13 14 15 16 17 18 19 20 101 102 103 104 107 108 109 110 111 112 113"
tidy_floor "$nb.fork.24"
tidy_day | tidy_list
if run "$root/work" tidy delete && [[ "$(left)" == "$floored" ]] && grep -q "^keep 104 .* the floor$" "$root/out" \
  && grep -q "^keep 103 .* older than the floor$" "$root/out" && grep -q "^remove 105 " "$root/out" \
  && grep -q "22 stay (7 of them only for the floor" "$root/out"; then
  pass "tidy: the floor and everything older stay"
else fail "tidy: the floor and everything older stay"; fi
tidy_day | tidy_list
printf '%s\n1\n' "DELETE repos/me/t3code/releases/*" > "$root/api/stop_at"
if ! run "$root/work" tidy delete && [[ "$(left)" == "${floored/104 /104 106 }" ]] \
  && run "$root/work" tidy delete && [[ "$(left)" == "$floored" ]] && run "$root/work" tidy delete && [[ "$(left)" == "$floored" ]]; then
  pass "tidy: after a stop half-way the next runs end at the same floor"
else fail "tidy: after a stop half-way the next runs end at the same floor"; fi

tidy_day | tidy_list
tidy_floor ""
if run "$root/work" tidy delete && [[ ! -e "$root/api/writes" ]] && grep -q "::notice::.*no floor: nothing was removed" "$root/out" \
  && grep -q "^keep 106 .* no floor is set$" "$root/out" && grep -q ", 0 can go" "$root/out"; then
  pass "tidy: without a floor nothing goes"
else fail "tidy: without a floor nothing goes"; fi
tidy_floor "$nb.fork.99"
expect_refused "tidy: a floor that is not in the list removes nothing" "is not in the list of releases; nothing was removed" "$root/work" tidy delete
tidy_floor main
expect_refused "tidy: a floor that is no release tag removes nothing" "is not a fork release tag; nothing was removed" "$root/work" tidy delete
echo '{"flor": ' > "$FORK_RELEASE_TIDY_CONFIG"
expect_refused "tidy: a config that cannot be read removes nothing" "could not read the floor" "$root/work" tidy delete
rm "$FORK_RELEASE_TIDY_CONFIG"
expect_refused "tidy: a missing config removes nothing" "could not read the floor" "$root/work" tidy delete
[[ ! -e "$root/api/writes" ]] || fail "tidy: nothing written without a usable floor"
unset FORK_RELEASE_NOW FORK_RELEASE_TIDY_CONFIG

# --- remove-drafts -----------------------------------------------------------------------------
new_upstream
reset_api
new_fork v0.1.9
echo '[{"id":7,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.1"},
       {"id":8,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.9"}]' > "$root/api/releases.json"
if run "$root/work" remove-drafts v0.1.9-fork.1 && grep -qx "deleted 7" "$root/api/writes" \
  && ! grep -q "deleted 8" "$root/api/writes" && grep -q "Removed leftover draft 7" "$root/out"; then
  pass "remove-drafts: deletes only that tag's draft and says so"
else
  fail "remove-drafts: deletes only that tag's draft and says so"
fi

reset_api
touch "$root/api/fail_list"
expect_refused "remove-drafts: a failed release listing fails the step" "Could not list the releases" "$root/work" remove-drafts v0.1.9-fork.1
[[ ! -e "$root/api/writes" ]] || fail "remove-drafts: nothing written after a failed listing"

reset_api
fork_tag v0.1.9-fork.1
expect_refused "remove-drafts: refuses a version whose tag exists (re-run failed jobs)" "already exists" \
  "$root/work" remove-drafts v0.1.9-fork.1

reset_api
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.2"}]' > "$root/api/releases.json"
expect_refused "remove-drafts: refuses a version with a published release" "published release" \
  "$root/work" remove-drafts v0.1.9-fork.2

# --- publish -----------------------------------------------------------------------------------
reset_api
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.9-fork.1"},
       {"id":9,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.2"}]' > "$root/api/releases.json"
draft_9 v0.1.9-fork.2
# Direct downloads and updater discovery both read Latest. Stop immediately before
# the single publication, then retry with the previous version still visible.
echo "$old" > "$root/api/latest"
echo "PATCH repos/me/t3code/releases/9" > "$root/api/stop_at"
if ! run "$root/work" publish 9 "$new" "${new#v}" && [[ "$(cat "$root/api/latest")" == "$old" ]] \
  && run "$root/work" publish 9 "$new" "${new#v}" && [[ "$(cat "$root/api/latest")" == "$new" ]] \
  && grep -qx "published=true" "$root/out"; then
  pass "publish: a stop leaves both pages on the old version, retry advances both together"
else
  fail "publish: a stop leaves both pages on the old version, retry advances both together"
fi

reset_api
echo '[{"id":5,"draft":false,"prerelease":false,"tag_name":"v0.1.10-fork.1"},
       {"id":9,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.2"}]' > "$root/api/releases.json"
expect_refused "publish: refuses a version below a published release (server takes the newest created)" \
  "v0.1.10-fork.1 is published and not below 0.1.9-fork.2" "$root/work" publish 9 v0.1.9-fork.2 0.1.9-fork.2
[[ ! -e "$root/api/writes" ]] || fail "publish: nothing written for an older version"

reset_api
echo '[{"id":5,"draft":false,"prerelease":true,"tag_name":"v0.1.10-fork.1"},
       {"id":9,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.2"}]' > "$root/api/releases.json"
expect_refused "publish: a higher prerelease also blocks (the server ignores the prerelease flag)" \
  "not below" "$root/work" publish 9 v0.1.9-fork.2 0.1.9-fork.2

reset_api
echo '[{"id":4,"draft":false,"prerelease":false,"tag_name":"v0.2.0-nightly.20261101.3"},
       {"id":6,"draft":false,"prerelease":false,"tag_name":"notes"},
       {"id":9,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.2"}]' > "$root/api/releases.json"
draft_9 v0.1.9-fork.2
if run "$root/work" publish 9 v0.1.9-fork.2 0.1.9-fork.2 && grep -qx "patched 9 draft=false make_latest=true" "$root/api/writes"; then
  pass "publish: nightly and non-version tags are other channels and do not block"
else
  fail "publish: nightly and non-version tags are other channels and do not block"
fi

reset_api
echo '[{"id":4,"draft":false,"prerelease":false,"tag_name":"v0.1.8-rc.1"}]' > "$root/api/releases.json"
expect_refused "publish: a stable-channel tag it cannot order fails loudly" "cannot be ordered" \
  "$root/work" publish 9 v0.1.9-fork.2 0.1.9-fork.2

reset_api
echo '[{"id":9,"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.1"}]' > "$root/api/releases.json"
expect_refused "publish: re-checks the tag right before un-drafting" "already exists" "$root/work" publish 9 v0.1.9-fork.1 0.1.9-fork.1
[[ ! -e "$root/api/writes" ]] || fail "publish: nothing written when the tag exists"

reset_api
touch "$root/api/fail_list"
expect_refused "publish: a failed release listing fails the step" "Could not list the releases" "$root/work" publish 9 v0.1.9-fork.2 0.1.9-fork.2
[[ ! -e "$root/api/writes" ]] || fail "publish: nothing written after a failed listing"

# A draft that lacks a file, or holds other bytes or half of one, stays a draft.
not_whole() { # not_whole NAME PATTERN FILE: after the commands on stdin, publish refuses over FILE
  reset_api
  draft_9 v0.1.9-fork.2
  . /dev/stdin
  if ! run "$root/work" publish 9 v0.1.9-fork.2 0.1.9-fork.2 && grep -q "::error::$2 in the draft" "$root/out" \
    && grep -q "stays a draft" "$root/out" && [[ ! -e "$root/api/writes" ]]; then pass "$1"; else fail "$1"; fi
}
not_whole "publish: a draft without one of the files stays a draft" a-arm64.zip <<< 'rm "$root"/api/asset/100.*'
not_whole "publish: a half-uploaded file keeps it a draft" a-x64.exe <<< 'echo starter > "$root/api/asset/101.state"'
not_whole "publish: a file of the same size with another digest keeps it a draft" a-x64.exe <<< 'echo exo > "$root/api/asset/101.body"'

# --- draft -------------------------------------------------------------------------------------
echo "- a change" > "$root/notes.md"
new_draft() { # new_draft FAULT...: runs draft for v0.1.9-fork.2 with these faults
  reset_api
  mkdir -p "$root/api/asset" "$root/api/rel"
  echo 100 > "$root/api/next_asset"
  printf '%s\n' "$@" > "$root/api/faults"
  run "$root/work" draft v0.1.9-fork.2 "$(git -C "$root/work" rev-parse HEAD)" "$root/notes.md"
}
draft_whole() { # the one draft of the tag is ID, holds the three files whole, and publishes
  [[ "$(jq -c '[.[].id]' "$root/api/releases.json")" == "[$1]" ]] && grep -qx "id=$1" "$root/out" \
    && [[ "$(assets_of v0.1.9-fork.2 | LC_ALL=C sort | xargs)" == "SHA256SUMS a-arm64.zip a-x64.exe" ]] \
    && run "$root/work" publish "$1" v0.1.9-fork.2 0.1.9-fork.2 && grep -qx "patched $1 draft=false make_latest=true" "$root/api/writes"
}
drafts() { # drafts NAME ID FAULT...
  local name="$1" id="$2"
  shift 2
  if new_draft "$@" && draft_whole "$id"; then pass "$name"; else fail "$name"; fi
}
zip='POST https://uploads.github.com/*name=a-arm64.zip'
drafts "draft: creates one draft with every file of RELEASE_FILES" 50
drafts "draft: an upload answered with a 5xx, an HTML page and a reset connection is sent again" 50 "502 $zip" "html $zip" "reset $zip"
drafts "draft: a half-uploaded file is deleted and sent again" 50 "half $zip"
drafts "draft: a whole file whose answer was lost is kept" 50 "lost $zip"
[[ "$(grep -c "^uploaded a-arm64.zip" "$root/api/writes")" == 1 ]] || fail "draft: a whole file is not sent twice"
drafts "draft: a create whose answer was lost leaves no second draft" 51 "lost POST repos/me/t3code/releases"

uploads() { grep -c "name=a-arm64.zip" "$root/api/calls"; }
if ! new_draft "401 $zip" && [[ "$(uploads)" == 1 ]] && grep -q "::error::Could not upload a-arm64.zip.*HTTP 401" "$root/out"; then
  pass "draft: a 4xx that will not change fails at once"
else
  fail "draft: a 4xx that will not change fails at once"
fi
if ! new_draft "502 $zip" "502 $zip" "502 $zip" "502 $zip" && [[ "$(uploads)" == 4 ]] && [[ ! -e "$root/api/writes" ]]; then
  pass "draft: an upload that keeps failing ends after 4 tries, still a draft"
else
  fail "draft: an upload that keeps failing ends after 4 tries, still a draft"
fi
if ! GH_RETRY_TOTAL=0 new_draft && grep -q "no time left" "$root/out" && [[ ! -e "$root/api/calls" ]]; then
  pass "draft: no call starts once the total time is spent"
else
  fail "draft: no call starts once the total time is spent"
fi
if ! RELEASE_FILES="$RELEASE_FILES$root/files/*.dmg" new_draft && grep -q "no file matches '.*\*.dmg'" "$root/out" && [[ ! -e "$root/api/calls" ]]; then
  pass "draft: a pattern that matches no file fails before anything is written"
else
  fail "draft: a pattern that matches no file fails before anything is written"
fi
# fork.97 had both files in the build directory but only published the AppImage.
echo app > "$root/files/T3-Code-x86_64.AppImage"
echo deb > "$root/files/extra.deb"
printf '%s\n' 'files:' '  - url: T3-Code-x86_64.AppImage' '  - url: extra.deb' 'path: T3-Code-x86_64.AppImage' > "$root/files/latest-linux.yml"
linux_files="$RELEASE_FILES$root/files/*.AppImage
$root/files/latest-linux.yml"
if ! RELEASE_FILES="$linux_files" new_draft && grep -q 'unpublished file: extra.deb' "$root/out" && [[ ! -e "$root/api/calls" ]] \
  && sed -i '/extra.deb/d' "$root/files/latest-linux.yml" && RELEASE_FILES="$linux_files" new_draft; then
  pass "draft: rejects a feed advertising an unshipped package and accepts the AppImage alone"
else
  fail "draft: rejects a feed advertising an unshipped package and accepts the AppImage alone"
fi

for _ in {1..3000}; do echo "- one of many changes, long enough to pass the limit"; done > "$root/notes.md"
if new_draft && (($(wc -c < "$root/api/notes") < 125000)) && [[ "$(tail -n 2 "$root/api/notes")" == "- one of many changes, long enough to pass the limit"$'\n'"(The list is cut"* ]]; then
  pass "draft: notes over GitHub's limit are cut at a whole line"
else
  fail "draft: notes over GitHub's limit are cut at a whole line"
fi

# A missed tag and a draft above the previous release, then a rebase replaying its change.
new_upstream
new_fork v0.1.8
fork_tag v0.1.8-fork.1
new_fork v0.1.9
fork_tag v0.1.9-fork.1
(cd "$root/work" && git commit -q --allow-empty -m "fix(web): show the account" \
  && git commit -q --allow-empty -m "perf(ci): cache builds" && git push -q origin main)
reset_api
mkdir -p "$root/api/asset" "$root/api/rel"
echo 100 > "$root/api/next_asset"
echo '[{"draft":true,"prerelease":false,"tag_name":"v0.1.9-fork.2"},
       {"draft":false,"prerelease":false,"tag_name":"v0.1.8-fork.1","published_at":"2026-01-01"}]' > "$root/api/releases.json"
echo "Install" > "$root/notes.md"
if run "$root/work" draft v0.1.9-fork.3 "$(git -C "$root/work" rev-parse HEAD)" "$root/notes.md" \
  && grep -Fxq 'Update files — show the account (v0.1.9-fork.3)' "$root/api/title" \
  && grep -q 'since v0.1.8-fork.1' "$root/api/notes" && ! grep -q 'own change' "$root/api/notes" \
  && grep -qx -- '- show the account' <<< "$(grep -A2 '^### In the app' "$root/api/notes")" \
  && grep -qx -- '- cache builds' <<< "$(grep -A4 'Other changes' "$root/api/notes")"; then
  pass "draft: shows app changes since the last publication across a rebase, missing release and draft"
else
  fail "draft: shows app changes since the last publication across a rebase, missing release and draft"
fi

# --- on-main -----------------------------------------------------------------------------------
# The fork's main (pushed by new_fork) and a side commit main does not have, also pushed (as the
# branch side) so GitHub's compare would know it.
reset_api
(cd "$root/work" && git checkout -q -B side main && git commit -q --allow-empty -m "side change" \
  && git push -q origin side && git checkout -q main)
side="$(git -C "$root/work" rev-parse side)" tip="$(git -C "$root/work" rev-parse main)"
old="$(git -C "$root/work" rev-parse main~1)"
expect_refused "on-main: a commit not on main is not published" "is not on main (behind)" "$root" on-main "$side"
WORKFLOW_REF="me/t3code/.github/workflows/fork-follow.yml@refs/heads/side" \
  expect_refused "on-main: fork-follow run from another branch does not lift it" "is not on main" "$root" on-main "$side"
WORKFLOW_REF="me/t3code/.github/workflows/fork-release.yml@refs/heads/main" \
  expect_refused "on-main: fork-release run from main does not lift it either" "is not on main" "$root" on-main "$side"
WORKFLOW_REF="other/t3code/.github/workflows/fork-follow.yml@refs/heads/main" \
  expect_refused "on-main: another repository's fork-follow does not lift it" "is not on main" "$root" on-main "$side"
if WORKFLOW_REF="me/t3code/.github/workflows/fork-follow.yml@refs/heads/main" run "$root" on-main "$side" \
  && grep -q "fork-follow's candidate" "$root/out"; then
  pass "on-main: fork-follow on main publishes its own candidate"
else
  fail "on-main: fork-follow on main publishes its own candidate"
fi
# fork-follow's stage report once said to run fork-release.yml from the branch fork-follow/candidate:
# that cannot publish a candidate main does not have. It now says to move main to the candidate and
# start fork-follow again; on main, the candidate passes.
WORKFLOW_REF="me/t3code/.github/workflows/fork-release.yml@refs/heads/fork-follow/candidate" \
  expect_refused "on-main: a release run from fork-follow/candidate cannot publish the candidate" "is not on main" \
  "$root" on-main "$side"
(cd "$root/work" && git push -q --force-with-lease="main:$tip" origin "$side:refs/heads/main")
if WORKFLOW_REF="me/t3code/.github/workflows/fork-release.yml@refs/heads/main" run "$root" on-main "$side" \
  && grep -q "is on main" "$root/out"; then
  pass "on-main: the candidate passes once main was moved to it (the stage report's steps)"
else
  fail "on-main: the candidate passes once main was moved to it (the stage report's steps)"
fi
(cd "$root/work" && git push -q --force origin "$tip:refs/heads/main")
if run "$root" on-main "$tip" && grep -q "is on main" "$root/out"; then pass "on-main: main's tip passes"; else fail "on-main: main's tip passes"; fi
if run "$root" on-main "$old"; then pass "on-main: an older commit of main passes"; else fail "on-main: an older commit of main passes"; fi
expect_refused "on-main: a branch name is not a commit id" "not a full commit id" "$root" on-main side
touch "$root/api/fail_compare"
expect_refused "on-main: a failed compare refuses" "Could not compare" "$root" on-main "$tip"
reset_api

# --- check-archives ----------------------------------------------------------------------------
# Layout of scripts/build-cli-archive.ts: <stem>/t3 (t3.exe in the Windows zip) plus <stem>/client/.
# The web client names this fork on every Actions build (upstream's apps/web/vite.config.ts), so it
# must not count; only the program does.
stage() { # stage DIR STEM PROGRAM PROGRAM_REPO CLIENT_REPO
  mkdir -p "$1/$2/client/assets"
  printf 'x\0const repo = "%s";\0' "$4" > "$1/$2/$3"
  printf 'const u = "%s";' "$5" > "$1/$2/client/assets/index.js"
}
pack() { # pack DIR STEM OUT
  case "$3" in
    *.tar.gz) tar -czf "$3" -C "$1" "$2" ;;
    *.zip) (cd "$1" && python3 -I -m zipfile -c "$3" "$2") ;;
  esac
}
lin=t3-0.1.9-fork.1-linux-x64 win=t3-0.1.9-fork.1-win-x64
mkdir -p "$root/assets-good" "$root/assets-bad" "$root/assets-repro" "$root/assets-noprog" "$root/assets-none"
stage "$root/arch/good" "$lin" t3 me/t3code me/t3code
stage "$root/arch/good" "$win" t3.exe me/t3code me/t3code
pack "$root/arch/good" "$lin" "$root/assets-good/$lin.tar.gz"
pack "$root/arch/good" "$win" "$root/assets-good/$win.zip"
cp "$root/assets-good/$lin.tar.gz" "$root/assets-bad/"
stage "$root/arch/bad" "$win" t3.exe up/t3code up/t3code
pack "$root/arch/bad" "$win" "$root/assets-bad/$win.zip"
# The review's repro: t3 names upstream, the web client names the fork.
stage "$root/arch/repro" "$lin" t3 up/t3code me/t3code
pack "$root/arch/repro" "$lin" "$root/assets-repro/$lin.tar.gz"
# No program at all, but the client names the fork.
mkdir -p "$root/arch/noprog/$lin/client" && printf '"me/t3code"' > "$root/arch/noprog/$lin/client/x.js"
printf '"me/t3code"' > "$root/arch/noprog/$lin/t3.sh"
pack "$root/arch/noprog" "$lin" "$root/assets-noprog/$lin.tar.gz"
if run "$root" check-archives "$root/assets-good"; then pass "check-archives: archives whose program names this fork pass"; else fail "check-archives: archives whose program names this fork pass"; fi
expect_refused "check-archives: an archive naming upstream fails" "$win/t3.exe in $win.zip does not name me/t3code" "$root" check-archives "$root/assets-bad"
expect_refused "check-archives: t3 names upstream, client/ names the fork -> fails" "$lin/t3 in $lin.tar.gz does not name me/t3code" "$root" check-archives "$root/assets-repro"
expect_refused "check-archives: a missing program fails" "has no $lin/t3" "$root" check-archives "$root/assets-noprog"
expect_refused "check-archives: no archive at all fails" "No CLI archive" "$root" check-archives "$root/assets-none"

# --- check-bundle (apps/server/dist with the web client in dist/client) ------------------------
bundle() { # bundle NAME SERVER_REPO CLIENT_REPO
  mkdir -p "$root/dist-$1/client/assets"
  printf 'const repo = "%s";' "$2" > "$root/dist-$1/bin.mjs"
  printf 'const u = "%s";' "$3" > "$root/dist-$1/client/assets/index.js"
}
bundle good me/t3code me/t3code
bundle repro up/t3code me/t3code
mkdir -p "$root/dist-backtick" && printf 'resolve(`me/t3code`);' > "$root/dist-backtick/bin.mjs"
mkdir -p "$root/dist-clientonly/client" && printf '"me/t3code"' > "$root/dist-clientonly/client/x.js"
if run "$root" check-bundle "$root/dist-good"; then pass "check-bundle: a server bundle naming this fork passes"; else fail "check-bundle: a server bundle naming this fork passes"; fi
if run "$root" check-bundle "$root/dist-backtick"; then pass "check-bundle: a minified bundle naming this fork in backticks passes"; else fail "check-bundle: a minified bundle naming this fork in backticks passes"; fi
expect_refused "check-bundle: server names upstream, client/ names the fork -> fails" "outside client/) does not name me/t3code" "$root" check-bundle "$root/dist-repro"
expect_refused "check-bundle: only client/ files -> fails" "no files outside client/" "$root" check-bundle "$root/dist-clientonly"
expect_refused "check-bundle: a missing bundle fails" "No server bundle" "$root" check-bundle "$root/dist-missing"

# --- version order -----------------------------------------------------------------------------
check_gt() {
  if (cd "$root" && "$script" version-gt "$1" "$2") 2> /dev/null; then got=gt; else got=not; fi
  if [[ "$got" == "$3" ]]; then pass "version-gt $1 $2 is $3"; else fail "version-gt $1 $2 is $3"; fi
}
check_gt 0.1.9-fork.10 0.1.9-fork.9 gt
check_gt v0.1.10-fork.1 v0.1.9-fork.12 gt
check_gt 0.1.9-fork.2 0.1.9-fork.2 not
check_gt 0.1.9-fork.2 0.2.0-fork.1 not
check_gt v1.0.0 v0.1.10 gt

# --- gh: never GitHub outside a run (fork-gh-guard.sh) ------------------------------------------
# A gh that is not the stub answers like GitHub and records every call; the script must refuse
# before it calls any gh: neither this one nor the stub.
mkdir -p "$root/decoy"
printf '#!/usr/bin/env bash\necho "gh $*" >> "%s"\necho "[]"\n' "$root/decoy.calls" > "$root/decoy/gh"
chmod +x "$root/decoy/gh"
new_upstream
new_fork v0.1.9
reset_api v0.1.9
refuses() { # refuses NAME ENV...: resolve and remove-drafts, run with ENV, fail, say why, call no gh
  local name="$1" sub ok=true
  shift
  for sub in resolve "remove-drafts v0.1.9-fork.1"; do
    rm -f "$root/decoy.calls" "$root/api/calls"
    # shellcheck disable=SC2086
    if (cd "$root/work" && env "$@" "$script" $sub) > "$root/out" 2>&1; then ok=false; fi
    [[ ! -e "$root/decoy.calls" && ! -e "$root/api/calls" ]] || ok=false
    grep -q "Refusing to run fork-release.sh" "$root/out" || ok=false
  done
  if $ok; then pass "$name"; else fail "$name"; fi
}
refuses "gh: a test run without the stub first on PATH fails closed and never calls gh" PATH="$root/decoy:$PATH"
refuses "gh: run by hand (no test mode, not in a GitHub Actions run) refuses" FORK_TEST_MODE= PATH="$root/decoy:$PATH"
refuses "gh: test mode with a GitHub token set refuses, even with the stub" GH_TOKEN=x
refuses "gh: test mode with GH_HOST github.com refuses" GH_HOST=github.com

# Every call above, passing or refused: what the script made in TMPDIR is gone again.
ls -A "$TMPDIR" > "$root/out"
if [[ ! -s "$root/out" ]]; then pass "temp: the script left nothing in TMPDIR"; else fail "temp: the script left nothing in TMPDIR"; fi

if (( failures )); then
  echo "$failures failed"
  exit 1
fi
echo "all passed: $oks ok, 0 skipped"
