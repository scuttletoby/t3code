#!/usr/bin/env bash
# The guards of fork-release.yml, one subcommand each, so they can be tested without a run
# (fork-release.test.sh). Every refusal exits non-zero with a ::error:: line; nothing falls back.
#
#   resolve                 Preflight: picks base tag, version and tag for HEAD (key=value lines):
#                           <base>-fork.N on a stable base, <base>.fork.N on a nightly one.
#   remove-drafts TAG       Refuses a published TAG, then deletes drafts with TAG left by earlier runs.
#   draft TAG SHA NOTES     Creates the draft release TAG of commit SHA (NOTES: a file) and uploads every
#                           file of RELEASE_FILES to it (id=<the draft>). Each upload is tried again
#                           after a server or connection error.
#   publish ID TAG VERSION  Refuses a draft that does not hold every file of RELEASE_FILES as it is
#                           here (uploaded, same size and sha256), a published TAG, a published release that is not below
#                           VERSION, or an upstream base that is no longer released (a nightly
#                           withdrawn during the build), then publishes draft ID as the latest release.
#   tidy MODE               After a publish: old builds leave the releases list (#3240; tidy_plan says which). MODE
#                           list (or empty) only names them, delete removes them. Tags always stay. Nothing
#                           goes before .github/scripts/fork-release-tidy.json names a floor, and nothing older than it.
#   check-bundle DIR        The server bundle DIR (apps/server/dist) outside DIR/client must name
#                           REPOSITORY as its release repository.
#   check-archives DIR      The `t3` program of every CLI archive in DIR must name REPOSITORY.
#   on-main SHA             Before a publish: SHA must be on this fork's main, unless WORKFLOW_REF
#                           (github.workflow_ref) is fork-follow.yml on main, which publishes the
#                           rebased candidate it built itself before it moves main there.
#   mac-lost                Assemble, when this run built no verified macOS: every macOS job of it
#                           that did not succeed was skipped or never got a runner, else it refuses.
#   mac-carry DIR SUMS      Assemble: puts the newest published release's whole macOS part in DIR
#                           (its latest-mac.yml and macOS files, checked against its SHA256SUMS) and
#                           their SHA256SUMS lines in SUMS.
#   mac-state TAG           A macOS follow-up's preflight: tag, version, ref and macos=done|finish|build
#                           for release TAG, which must be the latest and built from HEAD.
#   mac-sums TAG DIR        Writes DIR/SHA256SUMS: release TAG's lines less macOS, plus DIR's macOS files.
#   mac-add TAG VERSION DIR Adds macOS VERSION (DIR, or a swap a stopped run left) to release TAG while
#                           it is the latest; does nothing once a newer release is.
#
# Environment: RELEASE_FILES (draft and publish: the release's files, one path pattern a line, each of
# which must match), FORK_FOLLOW_CHANNEL (nightly or stable, default nightly: which upstream tags a base
# may be; fork-channel.sh), REPOSITORY (owner/name of this fork; GITHUB_REPOSITORY in a run), UPSTREAM
# (owner/name; this fork's parent when unset; .github/fork-follow.json at HEAD may name it, and must
# name the same repository when both are set, fork-follow-config.sh), UPSTREAM_URL (git URL of
# upstream, default GitHub), ORIGIN (git remote or URL of this fork, default origin). Output goes to $GITHUB_OUTPUT, else stdout.
set -euo pipefail
# Refuses outside a GitHub Actions run unless a test runs it under the gh stub (fork-gh-guard.sh).
. "$(dirname "${BASH_SOURCE[0]}")/fork-gh-guard.sh"
# The channel, the fork's release names and version_gt.
. "$(dirname "${BASH_SOURCE[0]}")/fork-channel.sh"
# The follow config at HEAD (upstream and channel where no variable sets them).
. "$(dirname "${BASH_SOURCE[0]}")/fork-follow-config.sh"
# git_retry (fork-git-retry.sh): upstream's fetch is tried again after a connection error, never after another error.
# Its tags come with their files (that remote is no promisor), so a try may take minutes.
. "$(dirname "${BASH_SOURCE[0]}")/fork-git-retry.sh"
GIT_RETRY_TRY=300 GIT_RETRY_TOTAL=360

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:?REPOSITORY or GITHUB_REPOSITORY}}"
ORIGIN="${ORIGIN:-origin}"
OUTPUT="${GITHUB_OUTPUT:-/dev/stdout}"

die() {
  printf '::error::%s\n' "$*" >&2
  exit 1
}

# --- GitHub API calls that are tried again (#3165) ---------------------------------------------
# One server error must not throw away a finished build. Bounds: 4 tries, waiting 5, 15 and 45 s
# between them (GH_RETRY_WAITS), a try at most GH_TRY seconds (60; an upload 300), and no try starts or
# goes on once this script has run GH_RETRY_TOTAL seconds (1800, well inside the callers' job limits).
GH_RETRY_TOTAL="${GH_RETRY_TOTAL:-1800}"
gh_out="" gh_err=""

# gh_try ARGS...: one `gh api ARGS`; its stdout is in gh_out, its stderr in gh_err. Fails with 1 when
# another try may help (a 5xx, an HTML page, no answer, a rate limit, a name a half upload still
# holds), with 2 when it will not (any other 4xx, no time left).
gh_try() {
  local why code=0 limit=$((GH_RETRY_TOTAL - SECONDS))
  why="$(fork_gh_refusal)" # timeout runs the gh program, not the guard's gh function
  [[ -z "$why" ]] || die "Refusing to call gh: $why"
  ((limit < ${GH_TRY:-60})) || limit=${GH_TRY:-60}
  gh_out="" gh_err="no time left (GH_RETRY_TOTAL: $GH_RETRY_TOTAL s)"
  ((limit > 0)) || return 2
  # stdout, then a separator and stderr.
  gh_out="$({
    err="$(timeout -k 5 "$limit" gh api "$@" 2>&1 >&3 3>&-)" || code=$?
    printf '\x1e%s' "$err"
    exit "$code"
  } 3>&1)" || code=$?
  gh_err="${gh_out##*$'\x1e'}" gh_out="${gh_out%$'\x1e'*}"
  gh_out="${gh_out%$'\n'}"
  ((code)) || return 0
  ((code != 124 && code != 137)) || gh_err="no answer in $limit s"
  if [[ "$gh_err" == *"invalid character '<'"* ]]; then
    gh_err="an HTML page instead of an answer" # gh with --jq says no more, not even the status
  elif [[ "$gh_err" =~ HTTP\ 4[0-9][0-9] && ! "$gh_err" =~ HTTP\ (408|429) \
    && ! "$gh_err $gh_out" =~ already_exists|rate\ limit ]]; then
    return 2
  fi
  return 1
}

# gh_pause TRY WHAT: waits after failed try number TRY; fails when no tries or time are left.
gh_pause() {
  local waits
  read -r -a waits <<< "${GH_RETRY_WAITS:-5 15 45}"
  (($1 <= ${#waits[@]} && SECONDS + ${waits[$1 - 1]:-0} < GH_RETRY_TOTAL)) || return 1
  echo "::warning::$2: try $1 failed (${gh_err%%$'\n'*}); trying again in ${waits[$1 - 1]} s" >&2
  sleep "${waits[$1 - 1]}"
}

# gh_retry ARGS...: gh_try until it succeeds. Only for calls that may safely run twice.
gh_retry() {
  local try=1 code
  while :; do
    code=0
    gh_try "$@" || code=$?
    ((code)) || return 0
    if ((code != 1)) || ! gh_pause "$try" "GitHub"; then
      printf '%s\n' "$gh_err" >&2
      return 1
    fi
    try=$((try + 1))
  done
}

# A 404 is a delete whose answer was lost.
gh_delete() { gh_retry -X DELETE "$1" || [[ "$gh_err" == *"HTTP 404"* ]]; }

# The follow config at HEAD, before anything reads UPSTREAM or the channel. Resolve only: publish
# gets resolve's upstream as UPSTREAM.
follow_config() {
  fork_follow_config || die "$fork_follow_config_error"
  printf '%s' "$fork_follow_config_notes" >&2
}

stable_version_re='^v[0-9]+\.[0-9]+\.[0-9]+$'
# A fork version, with or without the leading v (fork_re in fork-channel.sh).
fork_version_re="^v?${fork_re#^v}"
# The updaters' own rule for a release on another track (cliReleaseChannelOf): the version ends in
# -nightly.YYYYMMDD.N or -preview.YYYYMMDD.N. A fork release of a nightly does not, so it counts.
other_track_re='^v[^-+]+-(nightly|preview)\.[0-9]{8}\.[0-9]+$'

# Prints the releases of this fork through a jq filter; a failed listing stops everything.
releases() {
  gh_retry "repos/$REPOSITORY/releases" --paginate --jq "$1" \
    || die "Could not list the releases of $REPOSITORY; nothing was changed."
  [[ -z "$gh_out" ]] || printf '%s\n' "$gh_out"
}

# A published (non-draft) release or a tag with this name means the version is taken: "Re-run failed
# jobs" reuses the preflight's version, and publishing again would replace a live release's files.
refuse_published() {
  local tag="$1" published
  if git ls-remote --exit-code --tags "$ORIGIN" "refs/tags/$tag" > /dev/null; then
    die "Tag $tag already exists, so $tag is published or being published. Start a new run (Re-run all jobs) for the next number; nothing was changed."
  else
    # 2 means no such ref; anything else is a failed lookup, which must not read as "free".
    [[ $? == 2 ]] || die "Could not list the tags of $ORIGIN."
  fi
  published="$(releases ".[] | select((.draft | not) and .tag_name == \"$tag\") | .id")"
  if [[ -n "$published" ]]; then
    die "A published release ($published) already has tag $tag. Start a new run (Re-run all jobs); nothing was changed."
  fi
}

upstream_repo() { # prints UPSTREAM, or this fork's parent
  local upstream="${UPSTREAM:-}"
  if [[ -z "$upstream" ]]; then
    upstream="$(gh api "repos/$REPOSITORY" --jq '.parent.full_name // empty')"
    [[ -n "$upstream" ]] || die "$REPOSITORY is not a fork, so there is no upstream release to build on."
  fi
  printf '%s\n' "$upstream"
}

# The upstream tag a fork version is built on: X.Y.Z-fork.N on vX.Y.Z, X.Y.Z-nightly.D.R.fork.N on
# vX.Y.Z-nightly.D.R.
fork_base_tag() { local v="v${1#v}"; if [[ "$v" == *-nightly.* ]]; then printf '%s\n' "${v%.fork.*}"; else printf '%s\n' "${v%-fork.*}"; fi; }

# Only released upstream versions, checked by preflight and again right before publishing (a
# nightly upstream withdraws during the build must not reach auto-updating installs).
# Stable tag: never above the release upstream marks latest. Nightly tag: upstream published a
# release of that tag itself (a nightly is a pre-release, which "latest" never names; a tag whose
# release is missing or still a draft was not released; this fork's token cannot see another
# repository's drafts, so a draft reads as missing).
require_released() { # require_released UPSTREAM TAG
  local upstream="$1" tag="$2" draft upstream_latest
  if [[ "$tag" == *-nightly.* ]]; then
    draft="$(gh api "repos/$upstream/releases/tags/$tag" --jq '.draft')" \
      || die "Could not read $upstream's release of $tag (it has none, or the lookup failed). Only released upstream versions are built and published."
    [[ "$draft" == false ]] || die "$upstream's release of $tag is not published (draft: $draft). Only released upstream versions are built and published."
  else
    upstream_latest="$(gh api "repos/$upstream/releases/latest" --jq '.tag_name')"
    [[ "$upstream_latest" =~ $stable_version_re ]] \
      || die "$upstream's latest release is '$upstream_latest', not a stable vX.Y.Z tag."
    if version_gt "$tag" "$upstream_latest"; then
      die "$tag sorts above $upstream's latest release $upstream_latest. Only released upstream versions are built and published."
    fi
  fi
}

# The server's updater (packages/shared/src/cliRelease.ts newestCliReleaseVersion) takes the
# newest-created non-draft release on its channel, not the highest version. So every new release
# must be above every published one, or `t3 update` would see a downgrade and stall until a higher
# build exists. Stable channel = any vX.Y.Z[-...] tag except upstream-style nightly and preview builds.
#
# A higher version is not newer code for one pair: upstream names a nightly after the release it
# leads up to, so vX.Y.Z-nightly.D.R (older than vX.Y.Z) still sorts above a published X.Y.Z-fork.N.
# Its fork build would install older upstream code over the stable one, which may lack migrations
# that build already ran. So a nightly build of the same X.Y.Z as a published stable fork release
# must contain that release's upstream tag (GitHub's compare of the two upstream tags).
refuse_older() { # refuse_older VERSION UPSTREAM [PUBLISHED_TAGS]
  local version="$1" upstream="$2" other published mine status
  mine="v${version#v}"
  if (( $# >= 3 )); then
    published="$3"
  else
    published="$(releases '.[] | select(.draft | not) | .tag_name')"
  fi
  for other in $published; do
    [[ "$other" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-.*)?$ ]] || continue
    [[ ! "$other" =~ $other_track_re ]] || continue
    [[ "$other" =~ $stable_version_re || "$other" =~ $fork_version_re ]] \
      || die "Published release $other is on the server's stable channel but has no X.Y.Z, X.Y.Z-fork.N or X.Y.Z-nightly.D.N.fork.N version, so $version cannot be ordered against it; nothing was changed."
    version_gt "$version" "$other" \
      || die "$other is published and not below $version. The server updates to the newest-created release, so publishing $version would show every server a downgrade. Build a newer upstream release instead; to go back, install the older release with t3 update --version X --allow-downgrade. Nothing was changed."
    if [[ "$mine" == *-nightly.* && "$other" != *-nightly.* && "$other" == *-fork.* \
      && "${mine%%-*}" == "${other%%-*}" ]]; then
      status="$(gh api "repos/$upstream/compare/$(fork_base_tag "$other")...$(fork_base_tag "$mine")" --jq '.status')" \
        || die "Could not compare $upstream $(fork_base_tag "$other") with $(fork_base_tag "$mine"), so $version cannot be ordered against the published $other; nothing was changed."
      [[ "$status" == ahead || "$status" == identical ]] \
        || die "$other is published and built on $upstream $(fork_base_tag "$other"), which $(fork_base_tag "$mine") does not contain ($status). Upstream names a nightly after the release it leads up to, so $version sorts above $other but holds older upstream code; every install would update to it. Build a nightly that contains $(fork_base_tag "$other") instead. Nothing was changed."
    fi
  done
}

cmd_resolve() {
  # The GitHub parent, as fork-follow.yml passes it to fork-follow: the follow config's upstream
  # must name the same repository (fork-follow-config.sh), so release and fork-follow agree.
  if [[ -z "${UPSTREAM:-}" ]]; then
    UPSTREAM="$(gh api "repos/$REPOSITORY" --jq '.parent.full_name // empty')" \
      || die "Could not look up the parent of $REPOSITORY; nothing was changed."
  fi
  follow_config
  local upstream
  upstream="$(upstream_repo)"
  local url="${UPSTREAM_URL:-https://github.com/$upstream.git}"
  local head channel channel_re channel_form
  fork_channel_init || die "FORK_FOLLOW_CHANNEL is '$FORK_FOLLOW_CHANNEL'; it must be nightly or stable."
  head="$(git rev-parse HEAD)"

  # Read-only fetch of upstream's tags and default branch into refs this run alone uses.
  git_retry fetch --quiet --prune --no-tags "$url" "+refs/tags/v*:refs/upstream-tags/v*" "+HEAD:refs/upstream-head"

  # Lists are read into variables first: a failure inside <(...) would go unnoticed.
  local refs tag
  local -a contained=()
  refs="$(git for-each-ref --format='%(refname:strip=2)' refs/upstream-tags)"
  refs="$({ grep -E "$channel_re" <<< "$refs" || true; } | newest_first)"
  for tag in $refs; do
    if git merge-base --is-ancestor "refs/upstream-tags/$tag^{commit}" HEAD; then
      contained+=("$tag")
    fi
  done
  (( ${#contained[@]} > 0 )) || die "$head contains no $channel $upstream release tag ($channel_form)."
  local base_tag="${contained[0]}"
  local base
  base="$(git rev-parse "refs/upstream-tags/$base_tag^{commit}")"

  # The base must be the newest tag of the channel in the series' history, not just the highest: a
  # stray tag on an old commit (say v1.0.0) would otherwise outrank every later real release.
  for tag in "${contained[@]:1}"; do
    git merge-base --is-ancestor "refs/upstream-tags/$tag^{commit}" "$base" \
      || die "$base_tag sorts highest but is not the newest $channel $upstream tag in this history ($tag is not part of it). Delete or fix the stray tag; nothing was built."
  done

  # Nightly: upstream cuts nightlies from its default branch. A nightly-shaped tag on another
  # branch (which the checks above accept when it is the newest one in this history) is not one.
  if [[ "$channel" == nightly ]]; then
    git merge-base --is-ancestor "$base" refs/upstream-head \
      || die "$base_tag is not on $upstream's default branch, so it is not one of upstream's nightlies (or upstream rewrote that branch). Only nightlies of the default branch are built; nothing was built."
  fi

  require_released "$upstream" "$base_tag"

  # Releases only: every commit after the base tag must be the fork's own. Upstream commits there
  # are unreleased upstream code (for example a branch that still equals upstream's default branch).
  local total own
  total="$(git rev-list --count "$base..HEAD")"
  own="$(git rev-list --count "$base..HEAD" --not refs/upstream-head)"
  if [[ "$total" != "$own" ]]; then
    die "$head holds $((total - own)) unreleased $upstream commits after $base_tag. Build a branch of $base_tag plus the fork's own commits."
  fi

  local base_version="${base_tag#v}" version sep tag_refs tag_map last published
  sep="$(fork_sep "$base_tag")"
  tag_refs="$(git_retry ls-remote --tags "$ORIGIN" "v${base_version}${sep}fork.*")" \
    || die "Could not list the tags of $ORIGIN."
  # Map each numbered fork tag on this base to its peeled commit SHA (annotated ^{} overrides plain).
  # Output lines: "<n> <tag> <commit_sha>", sorted newest <n> first.
  tag_map="$(awk -v prefix="v${base_version}${sep}fork." '
    {
      ref = $2
      sub(/^refs\/tags\//, "", ref)
      is_peeled = (sub(/\^\{\}$/, "", ref) > 0)
      if (substr(ref, 1, length(prefix)) != prefix) next
      num = substr(ref, length(prefix) + 1)
      if (num !~ /^[0-9]+$/) next
      if (is_peeled) peeled[ref] = $1
      else plain[ref] = $1
      nums[ref] = num
    }
    END {
      for (ref in nums) {
        sha = (ref in peeled) ? peeled[ref] : plain[ref]
        print nums[ref] " " ref " " sha
      }
    }
  ' <<< "$tag_refs" | sort -rn -k1,1)"
  last="$(awk 'NR == 1 { print $1 }' <<< "$tag_map")"
  version="${base_version}${sep}fork.$(( ${last:-0} + 1 ))"
  published="$(releases '.[] | select(.draft | not) | .tag_name')"
  refuse_older "$version" "$upstream" "$published"

  # Whether HEAD is already covered by a published (non-draft) fork release on this base: either
  # a published tag points directly at HEAD, or the newest published tag on this base is a
  # descendant of HEAD (e.g. an older failed push run re-run after a newer push already released).
  # Stray tags without a published release and drafts never count as already released.
  local already_released=false existing_tag="" top_pub_tag="" top_pub_sha="" tag tag_sha
  if [[ -n "$tag_map" && -n "$published" ]]; then
    while read -r _ tag tag_sha; do
      [[ -n "$tag" ]] || continue
      grep -qxF -- "$tag" <<< "$published" || continue
      if [[ -z "$top_pub_tag" ]]; then
        top_pub_tag="$tag"
        top_pub_sha="$tag_sha"
      fi
      if [[ "$tag_sha" == "$head" ]]; then
        already_released=true
        existing_tag="$tag"
        break
      fi
    done <<< "$tag_map"
    if [[ "$already_released" != true && -n "$top_pub_tag" ]]; then
      if ! git cat-file -e "$top_pub_sha^{commit}" 2> /dev/null; then
        git_retry fetch --quiet --no-tags --filter=blob:none "$ORIGIN" "refs/tags/$top_pub_tag" \
          || die "Could not fetch published release tag $top_pub_tag from $ORIGIN."
      fi
      if git merge-base --is-ancestor "$head" "$top_pub_sha"; then
        already_released=true
        existing_tag="$top_pub_tag"
      fi
    fi
  fi

  {
    echo "ref=$head"
    echo "upstream=$upstream"
    echo "base_tag=$base_tag"
    echo "version=$version"
    echo "tag=v$version"
    echo "already_released=$already_released"
    echo "existing_tag=$existing_tag"
  } >> "$OUTPUT"
  if [[ "$already_released" == true ]]; then
    echo "Commit $(git rev-parse --short HEAD) is already covered by published release $existing_tag (next version if rebuilt: $version)." \
      | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}" >&2
  else
    echo "Building $version from $(git rev-parse --short HEAD) on $upstream $base_tag." \
      | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}" >&2
  fi
}

cmd_remove_drafts() {
  refuse_published "${1:?tag}"
  drop_drafts "$1"
}

drop_drafts() { # drop_drafts TAG
  local tag="$1" id ids
  ids="$(releases ".[] | select(.draft and .tag_name == \"$tag\") | .id")"
  for id in $ids; do
    gh_delete "repos/$REPOSITORY/releases/$id" || die "Could not delete draft $id."
    echo "Removed leftover draft $id for $tag."
  done
  [[ -n "$ids" ]] || echo "No leftover draft for $tag."
}

# electron-builder writes one files[].url per package and a path for older clients.
feed_names() {
  sed -n -e 's/^ *- url: *//p' -e 's/^path: *//p' "$1" | tr -d "'\"" | sort -u
}

# release_files: the files RELEASE_FILES names, in the array files. Every pattern has to match, and a
# name is one GitHub keeps as it is.
release_files() {
  local pattern matches file names name
  local -A shipped=()
  files=()
  while IFS= read -r pattern; do
    [[ -n "$pattern" ]] || continue
    matches="$(compgen -G "$pattern")" || die "RELEASE_FILES: no file matches '$pattern'; nothing was changed."
    mapfile -t -O "${#files[@]}" files <<< "$matches"
  done <<< "${RELEASE_FILES:-}"
  ((${#files[@]})) || die "RELEASE_FILES names no file; nothing was changed."
  for file in "${files[@]}"; do
    [[ -f "$file" && "${file##*/}" =~ ^[0-9A-Za-z._-]+$ ]] || die "'$file' is not a file with a plain name; nothing was changed."
    shipped["${file##*/}"]=1
  done
  for file in "${files[@]}"; do
    case "${file##*/}" in latest.yml|latest-linux.yml|latest-mac.yml) ;; *) continue ;; esac
    names="$(feed_names "$file")"
    [[ -n "$names" ]] || die "$file names no update files."
    while IFS= read -r name; do
      [[ "$name" =~ ^[0-9A-Za-z._-]+$ && -n "${shipped[$name]:-}" ]] || die "$file names an unpublished file: $name"
    done <<< "$names"
  done
}

# The publish job holds the lock. A draft, skipped build or withdrawn release
# must never become the comparison point, even when reusing an old artifact.
release_changes() {
  local sha="$1" previous="" published tag repo="${GITHUB_SERVER_URL:-https://github.com}/$REPOSITORY"
  published="$(releases '.[] | select(.draft == false and .prerelease == false) | "\(.published_at) \(.tag_name)"' | LC_ALL=C sort -r)"
  while read -r _ tag; do
    if [[ "$tag" =~ $fork_re ]]; then previous="$tag"; break; fi
  done <<< "$published"
  [[ -n "$previous" ]] || return 0

  # The workflow checkout is shallow and may be a different commit. Fetch only
  # commit objects in a separate repository, never checking out the released code.
  (
    git init -q --bare "$mac_work/history"
    cd "$mac_work/history"
    git_retry fetch -q --no-tags --filter=tree:0 "$repo.git" "refs/tags/$previous:refs/tags/$previous" "$sha"
    git log --left-right --format='%m%s' "$previous...$sha" > "$mac_work/subjects"
  )
  echo
  echo "<details><summary>What changed in this build</summary>"
  echo
  echo "[All changes since $previous]($repo/compare/$previous...$sha)"
  # An upstream rebase rewrites the fork's commit IDs. Cancel matching
  # subjects on opposite sides once each, retaining genuinely new repeats.
  awk -v headline="$mac_work/headline" '
    NR == FNR { if (/^</) old[substr($0,2)]++; next }
    /^>/ {
      title = substr($0,2)
      if (old[title]-- > 0) next
      app = title ~ /^(feat|fix|perf|revert)(\((web|desktop|mobile|server|app|ui|cli|settings|threads|providers?|chat|assistant|slots|updates?)\))?!?: /
      sub(/^(feat|fix|perf|revert)(\([^)]+\))?!?: /, "", title)
      if (app) user[++u] = title
      else other[++n] = title
    }
    END {
      print (u ? user[1] : other[1]) > headline
      print "\n### In the app\n"
      if (!u) print "No app changes listed."
      for (i=1; i<=u && i<=12; i++) print "- " user[i]
      if (u>12) print "\nSee the comparison above for " u-12 " more."
      if (n) {
        print "\n<details><summary>Other changes (" n ")</summary>\n"
        for (i=1; i<=n && i<=20; i++) print "- " other[i]
        if (n>20) print "\nSee the comparison above for " n-20 " more."
        print "\n</details>"
      }
    }
  ' "$mac_work/subjects" "$mac_work/subjects"
  echo
  echo "</details>"
}

cmd_draft() {
  local tag="${1:?tag}" sha="${2:?commit}" notes="${3:?notes file}" try=1 code file files
  release_files
  mac_temp
  # GitHub refuses notes over 125000 characters: a longer list of changes ends at its last whole line.
  { cat "$notes"; release_changes "$sha"; } > "$mac_work/full"
  # Distinguish frequent releases by their first app change (else the first other change).
  # Keep the full tag in the title: installed desktops use it to identify their release notes.
  local headline="" title="Update files"
  if [[ -s "$mac_work/headline" ]]; then
    read -r headline < "$mac_work/headline"
    if ((${#headline} > 80)); then headline="${headline:0:79}…"; fi
    if [[ -n "$headline" ]]; then title+=" — $headline"; fi
  fi
  cp "$mac_work/full" "$mac_work/notes"
  if (($(stat -c %s "$mac_work/full") > 124000)); then
    head -c 124000 "$mac_work/full" | sed '$d' > "$mac_work/notes"
    echo "(The list is cut here: too long for a release.)" >> "$mac_work/notes"
  fi
  while :; do
    code=0
    gh_try -X POST "repos/$REPOSITORY/releases" -f "tag_name=$tag" -f "target_commitish=$sha" \
      -f "name=$title ($tag)" -F "body=@$mac_work/notes" -F draft=true -F prerelease=false --jq .id || code=$?
    ((code)) || break
    if ((code != 1)) || ! gh_pause "$try" "Draft $tag"; then die "Could not create the draft of $tag: $gh_err"; fi
    drop_drafts "$tag" # the failed try may have made one
    try=$((try + 1))
  done
  rel_id="$gh_out"
  [[ "$rel_id" =~ ^[0-9]+$ ]] || die "GitHub gave no id for the draft of $tag."
  for file in "${files[@]}"; do
    upload_asset "$file" "${file##*/}"
    echo "Uploaded ${file##*/}."
  done
  echo "id=$rel_id" >> "$OUTPUT"
}

# require_whole ID: release ID holds every file of RELEASE_FILES as it is here.
require_whole() {
  local id state size digest name file files missing=0
  local -A held=()
  release_files
  gh_retry "repos/$REPOSITORY/releases/$1/assets?per_page=100" --paginate --jq ".[] | $asset_line" \
    || die "Could not list the files of draft $1; it stays a draft."
  while IFS=$'\t' read -r id state size digest name; do
    [[ -z "$name" ]] || held["$name"]="$state $size $digest"
  done <<< "$gh_out"
  for file in "${files[@]}"; do
    name="${file##*/}"
    # shellcheck disable=SC2086
    asset_whole "$file" ${held[$name]:-missing 0 -} && continue
    echo "::error::$name in the draft is not the file here (state, size, digest: ${held[$name]:-missing})." >&2
    missing=1
  done
  ((missing == 0)) || die "Draft $1 does not hold every file; it stays a draft."
}

cmd_publish() {
  local id="${1:?release id}" tag="${2:?tag}" version="${3:?version}"
  [[ "$version" =~ $fork_version_re ]] || die "'$version' is not a fork version."
  refuse_published "$tag"
  local upstream
  upstream="$(upstream_repo)"
  # Checked again here: a release published since preflight must not end up above this one. After
  # this check VERSION is the highest release, so the server and the desktop updater agree on it.
  refuse_older "$version" "$upstream"
  # And upstream must still have released the base: a nightly withdrawn during the build (release
  # deleted or set back to draft) is not published to auto-updating installs.
  require_released "$upstream" "$(fork_base_tag "$version")"
  require_whole "$id"
  gh_retry -X PATCH "repos/$REPOSITORY/releases/$id" -F draft=false -f make_latest=true --jq .id \
    || die "Could not publish draft $id."
  echo "Published $tag (latest: true)."
  {
    echo "published=true"
    echo "latest=true"
  } >> "$OUTPUT"
}

# tidy_plan LATEST FLOOR: reads the published fork releases (JSON objects) and prints one line each, newest first:
# "remove|keep ID TAG PUBLISHED REASON". A release stays while it is one of these:
# - the latest, or one of the 3 newest: a step back from a bad build, and the pair fork-windows-install.yml tests;
# - replaced less than 3 hours ago: a server that found it waits up to 2 h 10 min for a quiet moment and then
#   downloads that very build (AUTO_UPDATE_MAX_QUIET_WAIT_MS and AUTO_UPDATE_PAUSE_WAIT_MS in autoUpdate.ts);
# - the last build of one of the 7 newest days (UTC) with a release: a way back to before a bad day;
# - the last build on its upstream version: refuse_older compares with it;
# - built from the latest one's commit: fork-follow-report.sh wants a release for each tag there.
# - FLOOR or older: an app from before it can only install its own version on a computer it reaches over SSH
#   (archiveVersion in DesktopSshEnvironment.ts). From FLOOR on, an app takes a newer build when its own is gone.
#   These come last, so "older than the floor" names exactly what only the floor keeps. Without FLOOR all stay.
tidy_plan() {
  jq -rs --arg latest "$1" --arg floor "$2" --argjson now "${FORK_RELEASE_NOW:-$(date +%s)}" '
    sort_by(.published_at) | reverse
    | (map(.published_at[0:10]) | unique | reverse | .[0:7]) as $days
    | (map(select(.tag_name == $latest))[0].target_commitish) as $commit
    | (map(select(.tag_name == $floor))[0].published_at) as $from
    | . as $all | range(length) as $i | $all[$i]
    | .published_at[0:10] as $day | (.tag_name | sub("[-.]fork[.][0-9]+$"; "")) as $base
    | (if .tag_name == $latest then "the latest"
       elif $i < 3 then "one of the 3 newest"
       elif ($all[$i - 1].published_at | fromdateiso8601) > $now - 3 * 3600 then "replaced less than 3 hours ago"
       elif ($days | index($day)) and $all[$i - 1].published_at[0:10] != $day then "the last of its day"
       elif all($all[0:$i][]; .tag_name | startswith($base + ".fork.") or startswith($base + "-fork.") | not)
         then "the last on its upstream version"
       elif .target_commitish == $commit then "the commit of the latest"
       elif $floor == "" then "no floor is set"
       elif .tag_name == $floor then "the floor"
       elif .published_at <= $from then "older than the floor"
       else null end) as $why
    | "\(if $why then "keep" else "remove" end) \(.id) \(.tag_name) \(.published_at) \($why // "-")"'
}

# Runs in the publish job, so under its lock: no other publish or macOS swap is at work. Each delete stands
# alone, oldest first, so a stopped run leaves a shorter list and the next release goes on from there.
cmd_tidy() {
  local mode="${1:-list}" max=30 latest plan verb id tag at why kept=0 held=0 old=() done=0 floor
  local config="${FORK_RELEASE_TIDY_CONFIG:-$(dirname "${BASH_SOURCE[0]}")/fork-release-tidy.json}"
  [[ "$mode" == list || "$mode" == delete ]] || die "tidy: '$mode' is not list or delete; nothing was removed."
  floor="$(jq -er '.floor | strings' "$config")" || die "tidy: could not read the floor in ${config##*/}; nothing was removed."
  [[ -z "$floor" || "$floor" =~ $fork_re ]] || die "tidy: the floor '$floor' is not a fork release tag; nothing was removed."
  plan="$(releases ".[] | select((.draft or .prerelease) | not) | select(.tag_name | test(\"${fork_re//\\/\\\\}\"))
    | {id, tag_name, published_at, target_commitish}")"
  if [[ -z "$floor" ]]; then
    echo "::notice::tidy: ${config##*/} names no floor: nothing was removed."
  elif [[ -n "$plan" ]] && ! jq -es --arg floor "$floor" 'any(.tag_name == $floor)' <<< "$plan" > /dev/null; then
    die "tidy: the floor $floor is not in the list of releases; nothing was removed."
  fi
  latest="$(latest_tag)"
  plan="$(tidy_plan "$latest" "$floor" <<< "$plan")" || die "tidy: could not read the list of releases; nothing was removed."
  # Someone who made an older build the latest is going back: the way there stays whole.
  read -r _ _ tag _ <<< "$plan"
  if [[ "$tag" != "$latest" ]]; then
    echo "::notice::tidy: the latest release is $latest, not the newest (${tag:-none}): nothing was removed."
    return 0
  fi
  while read -r verb id tag at why; do
    if [[ "$verb" == remove ]]; then old=("$id $tag $at" "${old[@]}"); else kept=$((kept + 1)); fi
    if [[ "$why" == "older than the floor" || "$why" == "no floor is set" ]]; then held=$((held + 1)); fi
  done <<< "$plan"
  {
    echo "### Old builds in the releases list"
    echo
    echo "$kept stay ($held of them only for the floor, ${floor:-not set}), ${#old[@]} can go (mode: $mode, at most $max a run, oldest first; tags stay)."
    echo
    echo '```'
    echo "$plan"
    echo '```'
  } | tee -a "${GITHUB_STEP_SUMMARY:-/dev/null}"
  [[ "$mode" == delete ]] || return 0
  for why in "${old[@]:0:max}"; do
    read -r id tag _ <<< "$why"
    gh_delete "repos/$REPOSITORY/releases/$id" || die "Could not remove the release of $tag after $done; the next release goes on."
    done=$((done + 1))
    echo "Removed the release of $tag."
  done
}

# Every release reaches the app's stable track and the auto-updating PC agents, so only reviewed code
# is published: a commit on main, or fork-follow's own candidate (upstream's release plus main's
# commits, rebased by fork-follow.yml on main). The pc-agents kit checks the same through the build
# attestation; this stops it at the source.
cmd_on_main() {
  local sha="${1:?commit}" follow="$REPOSITORY/.github/workflows/fork-follow.yml@refs/heads/main" status
  [[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "'$sha' is not a full commit id."
  if [[ "${WORKFLOW_REF:-}" == "$follow" ]]; then
    echo "Publishing fork-follow's candidate $sha (called by $follow)."
    return
  fi
  # compare/A...B is "ahead" or "identical" exactly when A is part of B's history.
  status="$(gh api "repos/$REPOSITORY/compare/$sha...main" --jq .status)" \
    || die "Could not compare $sha with main; nothing was published."
  case "$status" in
    ahead | identical) echo "$sha is on main." ;;
    *) die "$sha is not on main ($status), so it is not published (workflow ${WORKFLOW_REF:-unknown}). Merge it first, or run without publish." ;;
  esac
}

# FILE holds REPOSITORY as a whole JS string literal. The minifier may write it in any quote: since
# the catch-up to v0.1.17-nightly.20261213.6158 it writes the define as `owner/name`.
names_repository() {
  grep -qaF -e "\"$REPOSITORY\"" -e "'$REPOSITORY'" -e "\`$REPOSITORY\`" "$1"
}

# The web client (DIR/client) names this repository on every Actions build anyway: upstream's
# apps/web/vite.config.ts bakes GITHUB_REPOSITORY into it. Only the server code counts here.
cmd_check_bundle() {
  local dir="${1:?directory}" file files
  [[ -d "$dir" ]] || die "No server bundle at $dir."
  files="$(find "$dir" -path "$dir/client" -prune -o -type f -print)"
  [[ -n "$files" ]] || die "The server bundle $dir holds no files outside client/."
  while IFS= read -r file; do
    if names_repository "$file"; then
      echo "The server bundle names $REPOSITORY (${file#"$dir"/})."
      return 0
    fi
  done <<< "$files"
  die "The server bundle $dir (outside client/) does not name $REPOSITORY as its release repository, so it would update from elsewhere."
}

cmd_check_archives() {
  local dir="${1:?directory}" archive tmp work name stem program found=0
  # One folder for the unpacked archives, removed however the check ends: a refusal exits from
  # inside the loop. Expanded now: the trap runs at exit, after this function's locals are gone.
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/fork-release.XXXXXX")" \
    || die "Could not make a temporary folder in ${TMPDIR:-/tmp}, so the archives in $dir were not checked."
  # shellcheck disable=SC2064
  trap "rm -rf -- $(printf '%q' "$tmp")" EXIT
  shopt -s nullglob
  for archive in "$dir"/t3-*.tar.gz "$dir"/t3-*.zip; do
    found=1
    # Each archive in a folder of its own, so one cannot stand in for another's program.
    work="$(mktemp -d "$tmp/XXXXXX")" \
      || die "Could not make a folder in $tmp to unpack $(basename "$archive"), so it was not checked."
    case "$archive" in
      *.tar.gz) tar -xzf "$archive" -C "$work" ;;
      *.zip) python3 -I -m zipfile -e "$archive" "$work" ;;
    esac
    # Only the `t3` program at <stem>/ (scripts/build-cli-archive.ts): it bundles the server again,
    # and its updater is what counts. client/ names this repository on every Actions build anyway.
    name="$(basename "$archive")"
    stem="${name%.tar.gz}"
    stem="${stem%.zip}"
    program="$work/$stem/t3"
    [[ "$archive" != *.zip ]] || program="$work/$stem/t3.exe"
    [[ -f "$program" ]] \
      || die "$name has no ${program#"$work"/}, so the server program in it cannot be checked."
    names_repository "$program" \
      || die "${program#"$work"/} in $name does not name $REPOSITORY as its release repository, so it would update from elsewhere."
    rm -rf "$work"
    echo "${program#"$work"/} in $name names $REPOSITORY."
  done
  (( found )) || die "No CLI archive in $dir."
}

# --- The macOS part of a release (#2699) -------------------------------------------------------
# A run with no Mac (GitHub had none, or the Mac's heartbeat was too old to judge) publishes the
# server, Linux and Windows at once, with the macOS part of the release before it (mac-carry): its
# latest-mac.yml and the files that names, so a Mac app sees the version it has and never a missing
# file. fork-fleet.py macos-follow then starts a run that builds macOS for the tag (mac-add).
# GitHub keeps one asset per name, so latest-mac.yml and SHA256SUMS change by an upload as NAME.new,
# then delete NAME and rename NAME.new. A stop in between leaves NAME.new, which the next run renames.

mac_file_re='^T3-Code-[0-9A-Za-z.+-]+-arm64\.(zip|dmg)(\.blockmap)?$'
declare -A asset_id=()
stale_ids=()
rel_id=""

latest_tag() {
  gh api "repos/$REPOSITORY/releases/latest" --jq .tag_name \
    || die "Could not read the latest release of $REPOSITORY; nothing was changed."
}

# Release TAG's id, its uploaded assets by name, and the ids of assets whose upload never finished.
read_release() {
  local lines id state name
  lines="$(gh api "repos/$REPOSITORY/releases/tags/$1" --jq '.id, (.assets[] | "\(.id)\t\(.state)\t\(.name)")')" \
    || die "Could not read release $1; nothing was changed."
  rel_id="$(head -n 1 <<< "$lines")"
  asset_id=()
  stale_ids=()
  while IFS=$'\t' read -r id state name; do
    [[ -n "$id" ]] || continue
    if [[ "$state" == uploaded ]]; then asset_id["$name"]="$id"; else stale_ids+=("$id"); fi
  done < <(tail -n +2 <<< "$lines")
}

fetch_asset() { # fetch_asset NAME FILE
  gh api -H 'Accept: application/octet-stream' "repos/$REPOSITORY/releases/assets/${asset_id[$1]}" > "$2" \
    || die "Could not download $1."
}

feed_version() { sed -n 's/^version: *//p' "$1" | head -n 1 | tr -d "'\""; }

# feed_whole FEED VERSION: FEED names VERSION, and every file it names (files[].url and path) is a
# macOS file name that is uploaded.
feed_whole() {
  local name names
  [[ "$(feed_version "$1")" == "$2" ]] || return 1
  names="$(feed_names "$1")"
  [[ -n "$names" ]] || return 1
  while IFS= read -r name; do
    [[ "$name" =~ $mac_file_re && -n "${asset_id[$name]:-}" ]] || return 1
  done <<< "$names"
}

# mac_part VERSION WORK: what release TAG (read_release) needs for macOS VERSION, in mac_state:
# done, finish (a whole feed of VERSION is in place or waits as latest-mac.yml.new; left: a rename,
# or files of another version), or build. mac_feed_ok=1 when latest-mac.yml itself is that feed.
mac_part() {
  local version="$1" work="$2" name
  mac_state=build mac_feed_ok=0
  if [[ -n "${asset_id[latest-mac.yml]:-}" ]]; then
    fetch_asset latest-mac.yml "$work/feed.yml"
    if feed_whole "$work/feed.yml" "$version"; then
      mac_feed_ok=1 mac_state=done
      ((${#stale_ids[@]} == 0)) || mac_state=finish
      for name in "${!asset_id[@]}"; do
        if [[ "$name" == *.new || ("$name" =~ $mac_file_re && "$name" != *"-$version-arm64."*) ]]; then
          mac_state=finish
        fi
      done
      return 0
    fi
  fi
  if [[ -n "${asset_id[latest-mac.yml.new]:-}" ]]; then
    fetch_asset latest-mac.yml.new "$work/feed.yml"
    if feed_whole "$work/feed.yml" "$version"; then
      mac_state=finish
    fi
  fi
}

remove_asset() { # remove_asset NAME
  gh api -X DELETE "repos/$REPOSITORY/releases/assets/${asset_id[$1]}" > /dev/null || die "Could not delete $1."
  unset 'asset_id[$1]'
}

asset_line='"\(.id)\t\(.state)\t\(.size)\t\(.digest // "-")\t\(.name)"'

# asset_whole FILE STATE SIZE DIGEST: GitHub's copy is all of FILE (DIGEST is - where GitHub gives none).
asset_whole() {
  [[ "$2" == uploaded && "$3" == "$(stat -c %s -- "$1")" ]] || return 1
  [[ "$4" == - || "$4" == "sha256:$(sha256sum < "$1" | cut -d' ' -f1)" ]]
}

# Uploads FILE to release rel_id as NAME. A failed try may leave NAME half uploaded (GitHub then
# refuses the name: 422 already_exists) or, when only the answer was lost, whole: before the next
# try a whole one is taken as it is, any other is deleted.
upload_asset() { # upload_asset FILE NAME
  local try=1 code id state size digest name
  while :; do
    code=0
    GH_TRY=300 gh_try -X POST "https://uploads.github.com/repos/$REPOSITORY/releases/$rel_id/assets?name=$2" \
      -H 'Content-Type: application/octet-stream' --input "$1" --jq "$asset_line" || code=$?
    if ((code == 0)); then
      IFS=$'\t' read -r id state size digest name <<< "$gh_out"
      if asset_whole "$1" "$state" "$size" "$digest"; then break; fi
      code=1 gh_err="GitHub holds other bytes than were sent: $state, $size bytes, $digest"
    fi
    if ((code != 1)) || ! gh_pause "$try" "Upload of $2"; then die "Could not upload $2: $gh_err"; fi
    gh_retry "repos/$REPOSITORY/releases/$rel_id/assets?per_page=100" --paginate --jq ".[] | $asset_line" \
      || die "Could not list the uploaded files."
    while IFS=$'\t' read -r id state size digest name; do
      [[ "$name" == "$2" ]] || continue
      if asset_whole "$1" "$state" "$size" "$digest"; then break 2; fi
      gh_delete "repos/$REPOSITORY/releases/assets/$id" || die "Could not delete the half-uploaded $2."
    done <<< "$gh_out"
    try=$((try + 1))
  done
  asset_id["$2"]="$id"
}

# finish_swap NAME: NAME.new, when one waits, takes NAME's place.
finish_swap() {
  [[ -n "${asset_id[$1.new]:-}" ]] || return 0
  [[ -z "${asset_id[$1]:-}" ]] || remove_asset "$1"
  gh api -X PATCH "repos/$REPOSITORY/releases/assets/${asset_id[$1.new]}" -f "name=$1" > /dev/null \
    || die "Could not rename $1.new to $1; the next run finishes it."
  asset_id["$1"]="${asset_id[$1.new]}"
  unset 'asset_id[$1.new]'
  echo "$1 is in place."
}

mac_temp() {
  mac_work="$(mktemp -d "${TMPDIR:-/tmp}/fork-release.XXXXXX")" || die "Could not make a temporary folder."
  # shellcheck disable=SC2064
  trap "rm -rf -- $(printf '%q' "$mac_work")" EXIT
}

# A run of fork-release.yml called from another workflow (fork-follow.yml's `Release` job) shows each
# job with the caller's job name before it ("Release / Verify macOS signatures"), so any such prefix
# is taken; route, publish_macos and follow_up_end ("Route macOS jobs", ...) never match.
cmd_mac_lost() {
  local jobs conclusion runner steps name found=0
  jobs="$(gh api "repos/$REPOSITORY/actions/runs/${GITHUB_RUN_ID:?}/jobs?filter=latest" --paginate \
    --jq '.jobs[] | select(.name | test("^(.+ / )?(Desktop macOS arm64( / .*)?|Verify macOS signatures)$")) | "\(.conclusion)|\(.runner_name // "")|\(.steps | length)|\(.name)"')" \
    || die "Could not read this run's jobs, so nothing tells whether macOS failed in its own code."
  while IFS="|" read -r conclusion runner steps name; do
    [[ -n "$name" ]] || continue
    found=1
    case "$conclusion" in
      success | skipped) continue ;;
      cancelled | failure | abandoned) [[ -z "$runner" && "$steps" == 0 ]] && continue ;;
    esac
    die "$name ended $conclusion on runner '${runner:-none}' after $steps steps: macOS failed in its own code, so nothing is published."
  done <<< "$jobs"
  ((found)) || die "This run lists no macOS job, so nothing tells why macOS was not built."
  echo "No macOS job of this run got a runner: the release carries the macOS part of the one before it."
}

cmd_mac_carry() {
  local dir="${1:?directory}" sums tag version name
  sums="$(realpath -m "${2:?sums file}")"
  mac_temp
  while read -r _ tag; do
    read_release "$tag"
    [[ -n "${asset_id[latest-mac.yml]:-}" && -n "${asset_id[SHA256SUMS]:-}" ]] || continue
    fetch_asset latest-mac.yml "$mac_work/feed.yml"
    version="$(feed_version "$mac_work/feed.yml")"
    [[ -n "$version" ]] && feed_whole "$mac_work/feed.yml" "$version" || continue
    find "$dir" -maxdepth 1 \( -name 'T3-Code-*-arm64.*' -o -name 'latest-mac.yml' \) -delete
    cp "$mac_work/feed.yml" "$dir/latest-mac.yml"
    fetch_asset SHA256SUMS "$mac_work/SHA256SUMS"
    : > "$sums"
    for name in "${!asset_id[@]}"; do
      [[ "$name" =~ $mac_file_re && "$name" == *"-$version-arm64."* ]] || continue
      fetch_asset "$name" "$dir/$name"
      [[ "$name" == *.blockmap ]] && continue
      grep -E "^[0-9a-f]{64}  $(sed 's/[.+]/\\&/g' <<< "$name")\$" "$mac_work/SHA256SUMS" >> "$sums" \
        || die "$tag's SHA256SUMS has no line for $name, so it is not carried."
    done
    (cd "$dir" && sha256sum --check --quiet "$sums") || die "$tag's macOS files do not match its SHA256SUMS."
    grep -q '\.dmg$' "$sums" && grep -q '\.zip$' "$sums" || die "$tag has no macOS zip and dmg to carry."
    echo "Carried the macOS part of $tag (macOS $version)."
    return 0
  done < <(releases '.[] | select(.draft | not) | "\(.created_at) \(.tag_name)"' | sort -r | head -n 10)
  die "None of the 10 newest releases has a whole macOS part to carry, so nothing is published."
}

cmd_mac_state() {
  local tag="${1:?tag}" latest commit head
  [[ "$tag" =~ $fork_version_re && "$tag" == v* ]] || die "'$tag' is not a fork release tag."
  mac_temp
  {
    echo "tag=$tag"
    echo "version=${tag#v}"
  } >> "$OUTPUT"
  latest="$(latest_tag)"
  if [[ "$latest" != "$tag" ]]; then
    echo "::notice::$tag is no longer the latest release ($latest is): nothing to add."
    echo "macos=done" >> "$OUTPUT"
    return 0
  fi
  commit="$(git ls-remote "$ORIGIN" "refs/tags/$tag" "refs/tags/$tag^{}" | awk '{ c = $1 } END { print c }')"
  head="$(git rev-parse HEAD)"
  [[ -n "$commit" && "$commit" == "$head" ]] || die "This run builds $head, not $tag's commit (${commit:-none})."
  read_release "$tag"
  mac_part "${tag#v}" "$mac_work"
  {
    echo "ref=$commit"
    echo "macos=$mac_state"
  } >> "$OUTPUT"
}

cmd_mac_sums() {
  local tag="${1:?tag}" dir="${2:?directory}" from=SHA256SUMS latest
  mac_temp
  latest="$(latest_tag)"
  if [[ "$latest" == "$tag" ]]; then
    read_release "$tag"
    [[ -n "${asset_id[SHA256SUMS]:-}" ]] || from=SHA256SUMS.new
    [[ -n "${asset_id[$from]:-}" ]] || die "$tag has no SHA256SUMS."
    fetch_asset "$from" "$mac_work/old"
  else # mac-add adds nothing then, and tidy may have removed the release
    echo "::notice::$tag is no longer the latest release ($latest is): only the macOS files are listed."
    : > "$mac_work/old"
  fi
  {
    grep -vE '  T3-Code-([^ ]*-arm64\.(zip|dmg)|Mac\.dmg)$' "$mac_work/old" || true
    (cd "$dir" && sha256sum -- T3-Code-*-arm64.zip T3-Code-*-arm64.dmg | sed '/-arm64\.dmg$/ { p; s/  .*/  T3-Code-Mac.dmg/; }')
  } > "$dir/SHA256SUMS"
  cat "$dir/SHA256SUMS"
}

cmd_mac_add() {
  local tag="${1:?tag}" version="${2:?version}" dir="${3:?directory}" latest id name file
  mac_temp
  latest="$(latest_tag)"
  if [[ "$latest" != "$tag" ]]; then
    echo "::notice::$tag is no longer the latest release: its macOS part stays as it is."
    return 0
  fi
  read_release "$tag"
  for id in "${stale_ids[@]}"; do
    gh api -X DELETE "repos/$REPOSITORY/releases/assets/$id" > /dev/null || die "Could not delete a half-uploaded file."
  done
  mac_part "$version" "$mac_work"
  if [[ "$mac_state" == build ]]; then
    [[ -f "$dir/T3-Code-$version-arm64.zip" && -f "$dir/T3-Code-$version-arm64.dmg" && -f "$dir/SHA256SUMS" ]] \
      || die "No macOS $version build in $dir to add."
    [[ "$(feed_version "$dir/latest-mac.yml")" == "$version" ]] || die "$dir/latest-mac.yml does not name $version."
    finish_swap SHA256SUMS
    [[ -z "${asset_id[latest-mac.yml.new]:-}" ]] || remove_asset latest-mac.yml.new
    for file in "$dir"/T3-Code-"$version"-arm64.*; do
      name="$(basename "$file")"
      [[ "$name" =~ $mac_file_re ]] || continue
      [[ -z "${asset_id[$name]:-}" ]] || remove_asset "$name"
      upload_asset "$file" "$name"
    done
    [[ -z "${asset_id[SHA256SUMS.new]:-}" ]] || remove_asset SHA256SUMS.new
    [[ -z "${asset_id[T3-Code-Mac.dmg.new]:-}" ]] || remove_asset T3-Code-Mac.dmg.new
    upload_asset "$dir/T3-Code-$version-arm64.dmg" T3-Code-Mac.dmg.new
    upload_asset "$dir/SHA256SUMS" SHA256SUMS.new
    finish_swap SHA256SUMS
    upload_asset "$dir/latest-mac.yml" latest-mac.yml.new
  fi
  # A newer release may have come while this run built: its feed is the one Mac apps read.
  latest="$(latest_tag)"
  if [[ "$latest" != "$tag" ]]; then
    echo "::notice::$tag stopped being the latest release during this run ($latest is): its feed stays as it is."
    return 0
  fi
  finish_swap SHA256SUMS
  # A feed of VERSION in place stays; a latest-mac.yml.new beside it is left over.
  if ((mac_feed_ok)) && [[ -n "${asset_id[latest-mac.yml.new]:-}" ]]; then remove_asset latest-mac.yml.new; fi
  finish_swap latest-mac.yml
  finish_swap T3-Code-Mac.dmg
  for name in "${!asset_id[@]}"; do
    if [[ "$name" =~ $mac_file_re && "$name" != *"-$version-arm64."* ]]; then remove_asset "$name"; fi
  done
  echo "macOS $version is in $tag."
}

command="${1:-}"
shift || true
case "$command" in
  resolve) cmd_resolve "$@" ;;
  remove-drafts) cmd_remove_drafts "$@" ;;
  draft) cmd_draft "$@" ;;
  publish) cmd_publish "$@" ;;
  tidy) cmd_tidy "$@" ;;
  check-bundle) cmd_check_bundle "$@" ;;
  check-archives) cmd_check_archives "$@" ;;
  on-main) cmd_on_main "$@" ;;
  version-gt) version_gt "$@" ;;
  mac-lost) cmd_mac_lost "$@" ;;
  mac-carry) cmd_mac_carry "$@" ;;
  mac-state) cmd_mac_state "$@" ;;
  mac-sums) cmd_mac_sums "$@" ;;
  mac-add) cmd_mac_add "$@" ;;
  *) die "usage: $0 resolve | remove-drafts TAG | draft TAG SHA NOTES | publish ID TAG VERSION | check-bundle DIR | check-archives DIR | on-main SHA | mac-lost | mac-carry DIR SUMS | mac-state TAG | mac-sums TAG DIR | mac-add TAG VERSION DIR" ;;
esac
