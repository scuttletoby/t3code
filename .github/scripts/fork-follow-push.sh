#!/usr/bin/env bash
# The pushes of fork-follow.yml, all made with FORK_PUSH_TOKEN, one subcommand each (tests:
# fork-follow.test.sh). Every refusal writes its reason to $REPORT, prints a ::error:: line and
# exits non-zero; nothing falls back to another token.
#
#   check            Fails unless FORK_PUSH_TOKEN is set, accepted by GitHub and may push here.
#   candidate SHA    Force-pushes SHA as the branch fork-follow/candidate.
#   advance PREV SHA Moves SERIES_BRANCH from PREV to SHA with a lease. First keeps PREV as the tag
#                    fork-follow/pre-<BASE_TAG>-<PREV, 12 hex>, so the old series stays reachable,
#                    then tags SHA as fork-follow/synced/<SHA>: the push run of a tagged commit never
#                    uses the fleet (upstream code runs GitHub-hosted only; tag_prefix in
#                    .github/fork-fleet.json, which must say the same). Already at SHA (a re-run) tags
#                    it and is success; moved elsewhere is a refusal.
#   upstream TAG SHA Keeps SHA, the upstream commit of TAG that a stopped plan was rebasing onto, as
#                    the ref refs/fork-follow/upstream/TAG (created once, never moved: an existing one
#                    at another commit is a refusal). Not a branch or tag: GitHub starts no workflow
#                    for it and no pull request can use it, so upstream's workflow files in that
#                    commit (also the ones the fork deletes) never run here; a push still takes the
#                    commits it reaches as the fork's own, so a series rebased by hand pushes only its
#                    own commits. Keeps at most UPSTREAM_REFS_KEEP (3) such refs, deleting the oldest.
#   cleanup          Deletes the branch fork-follow/candidate, and the refs/fork-follow/upstream/*
#                    whose commit the series (SERIES_HEAD, default HEAD) contains, then all but the newest
#                    UPSTREAM_REFS_KEEP of the others; a failure is only a warning.
#
# Environment: FORK_PUSH_TOKEN, FORK_PUSH_ENVIRONMENT (the GitHub Environment that should hold the
# token; named when it is missing), REPOSITORY (owner/name; GITHUB_REPOSITORY in a run), PUSH_URL
# (default https://github.com/$REPOSITORY.git), SERIES_BRANCH (default main), SERIES_HEAD (cleanup), BASE_TAG (advance),
# REPORT. Output (candidate_pushed, moved, backup_tag) goes to $GITHUB_OUTPUT, else stdout.
#
# The token reaches git through GIT_CONFIG_* variables as an HTTP header: never in a URL, a command
# line or .git/config, so git's error messages (copied into reports) cannot contain it.
set -euo pipefail

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:?REPOSITORY or GITHUB_REPOSITORY}}"
PUSH_URL="${PUSH_URL:-https://github.com/$REPOSITORY.git}"
SERIES_BRANCH="${SERIES_BRANCH:-main}"
REPORT="${REPORT:-fork-follow-report.md}"
OUTPUT="${GITHUB_OUTPUT:-/dev/stdout}"
CANDIDATE_BRANCH=fork-follow/candidate
UPSTREAM_REF_PREFIX=refs/fork-follow/upstream/
UPSTREAM_REFS_KEEP=3 # kept upstream commits for hand rebases still in progress, newest by tag name
SYNCED_TAG_PREFIX=fork-follow/synced/
err="$(mktemp)"
trap 'rm -f "$err"' EXIT

die() {
  printf '%s\n' "$@" > "$REPORT"
  printf '::error::%s\n' "$1" >&2
  [[ $# -lt 2 ]] || printf '%s\n' "${@:2}" >&2
  exit 1
}

git_said() { printf '%s\n' '```' "$(tail -n 15 "$err")" '```'; }
fetch_hint() { printf '`git fetch origin %s`' "$1"; }

# The arguments go into a refspec and a report: a commit is 40 hex digits, a tag a plain ref name.
valid_sha() { [[ "$1" =~ ^[0-9a-f]{40}$ ]] || die "Not a commit id (40 hex digits): '$1'; nothing was pushed."; }
valid_tag() {
  [[ "$1" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]*$ ]] && git check-ref-format "$UPSTREAM_REF_PREFIX$1" \
    || die "Not a plain tag name: '$1'; nothing was pushed."
}

with_token() {
  if [[ -z "${FORK_PUSH_TOKEN:-}" && -n "${FORK_PUSH_ENVIRONMENT:-}" ]]; then
    die "The secret FORK_PUSH_TOKEN is missing in the Environment $FORK_PUSH_ENVIRONMENT (or the Environment does not exist yet), so this run cannot push." \
      "Under Settings > Environments, create $FORK_PUSH_ENVIRONMENT (a run that names a missing Environment makes an empty one with no rules)," \
      "limit its deployment branches to $SERIES_BRANCH, and add the secret FORK_PUSH_TOKEN there: a fine-grained token for $REPOSITORY only, with Contents and Workflows read and write." \
      "Keep it out of the repository secrets: a workflow file on any pushed branch can read those, while an Environment limited to $SERIES_BRANCH gives it only to runs from $SERIES_BRANCH." \
      "GITHUB_TOKEN cannot replace it: it may not push commits that change workflow files."
  fi
  [[ -n "${FORK_PUSH_TOKEN:-}" ]] \
    || die "The secret FORK_PUSH_TOKEN is missing, so this run cannot push." \
      "Add it under Settings > Secrets and variables > Actions: a fine-grained token for $REPOSITORY only, with Contents and Workflows read and write." \
      "GITHUB_TOKEN cannot replace it: it may not push commits that change workflow files."
  local header
  header="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$FORK_PUSH_TOKEN" | base64 -w0)"
  [[ "${GITHUB_ACTIONS:-}" != true ]] || echo "::add-mask::$header"
  export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader GIT_CONFIG_VALUE_0="$header"
  export GIT_TERMINAL_PROMPT=0
}

remote_ref() { # prints the remote's commit for exactly this ref, or nothing; fails if the remote cannot be read
  # ls-remote matches a pattern against the end of each name (refs/heads/x/<ref> too): keep the exact one.
  git ls-remote "$PUSH_URL" "$1" 2> "$err" | awk -v r="$1" '$2 == r { print $1 }'
}

cmd_check() {
  with_token
  git ls-remote "$PUSH_URL" HEAD > /dev/null 2> "$err" \
    || die "GitHub refused FORK_PUSH_TOKEN: it is expired, revoked, or not valid for $REPOSITORY." \
      "Renew it (a fine-grained token for $REPOSITORY only, Contents and Workflows read and write) and update the secret. git said:" \
      "$(git_said)"
  # A dry run asks for push access (receive-pack) without changing anything.
  git push --dry-run "$PUSH_URL" "$(git rev-parse HEAD):refs/heads/fork-follow/token-check" > /dev/null 2> "$err" \
    || die "FORK_PUSH_TOKEN may not push to $REPOSITORY." \
      "Give the token Contents read and write (and Workflows read and write) on $REPOSITORY. git said:" "$(git_said)"
  echo "FORK_PUSH_TOKEN is accepted and may push to $REPOSITORY."
}

cmd_candidate() {
  local sha="${1:?SHA}"
  valid_sha "$sha"
  with_token
  git push --force "$PUSH_URL" "$sha:refs/heads/$CANDIDATE_BRANCH" > /dev/null 2> "$err" \
    || die "Could not push the candidate ${sha:0:12} to $CANDIDATE_BRANCH." \
      "If the rebase brought workflow file changes, the token also needs Workflows read and write. git said:" "$(git_said)"
  echo "candidate_pushed=true" >> "$OUTPUT"
  echo "Pushed ${sha:0:12} to $CANDIDATE_BRANCH."
}

delete_upstream_ref() { # delete_upstream_ref REF SHA WHY: only while REF is still at SHA; a failure is a warning
  git push --force-with-lease="$1:$2" "$PUSH_URL" ":$1" > /dev/null 2> "$err" \
    || echo "::warning::Could not delete $1 ($3): $(tail -n 3 "$err" | tr '\n' ' ')"
}

prune_upstream_refs() { # prune_upstream_refs contained|bound [TAG]: see cleanup and upstream above; never TAG's ref
  local mode="$1" keep_ref="$UPSTREAM_REF_PREFIX${2:-}" refs sha ref i limit="$UPSTREAM_REFS_KEEP"
  local -a others=()
  [[ -z "${2:-}" ]] || limit=$((limit - 1)) # TAG's ref is one of the kept
  if ! refs="$(git ls-remote --refs "$PUSH_URL" "${UPSTREAM_REF_PREFIX}*" 2> "$err")"; then
    echo "::warning::Could not read the kept upstream commits ($UPSTREAM_REF_PREFIX*); none deleted."
    return 0
  fi
  while read -r sha ref; do
    [[ -n "$ref" && "$ref" != "$keep_ref" ]] || continue
    # ls-remote matches by suffix: a branch or tag named like keep/refs/fork-follow/upstream/x is not ours.
    [[ "$ref" == "$UPSTREAM_REF_PREFIX"* ]] || continue
    # Only a commit the series has: one this checkout does not know is kept.
    if [[ "$mode" == contained ]] && git merge-base --is-ancestor "$sha" "${SERIES_HEAD:-HEAD}" 2> /dev/null; then
      delete_upstream_ref "$ref" "$sha" "the series contains it"
    else
      others+=("$ref $sha")
    fi
  done <<< "$refs"
  ((${#others[@]} > limit)) || return 0
  mapfile -t others < <(printf '%s\n' "${others[@]}" | sort -t ' ' -k1,1V)
  for ((i = 0; i < ${#others[@]} - limit; i++)); do
    read -r ref sha <<< "${others[i]}"
    delete_upstream_ref "$ref" "$sha" "only the newest $UPSTREAM_REFS_KEEP are kept"
  done
}

not_kept() { # not_kept TAG SHA REASON: the refusal of cmd_upstream, naming any older kept commit
  local older
  # Best effort, and never a silent exit (set -e, pipefail): the refusal below is what matters.
  older="$(git ls-remote --refs "$PUSH_URL" "${UPSTREAM_REF_PREFIX}*" 2> /dev/null \
    | awk -v own="$UPSTREAM_REF_PREFIX$1" -v pfx="$UPSTREAM_REF_PREFIX" 'index($2, pfx) == 1 && $2 != own { print "`" $2 "`" }' | sort -V | paste -sd, - | sed 's/,/, /g')" \
    || older=""
  if [[ -n "$older" ]]; then
    older="**Only other upstream commits are kept**: $older. Fetching one that $1 contains still keeps the push from sending the upstream commits up to it."
  else
    older="No other upstream commit is kept on the fork."
  fi
  die "Could not keep the commit of $1 (${2:0:12}) as $UPSTREAM_REF_PREFIX$1: $3" \
    "A series rebased by hand onto $1 then pushes every upstream commit since its old base too." "$older" \
    "git said:" "$(git_said)"
}

cmd_upstream() {
  local tag="${1:?TAG}" sha="${2:?SHA}" ref now
  valid_tag "$tag"
  valid_sha "$sha"
  ref="$UPSTREAM_REF_PREFIX$tag"
  with_token
  now="$(remote_ref "$ref")" || not_kept "$tag" "$sha" "could not read it."
  if [[ -z "$now" ]]; then
    # Created only where there is none: a lease on "absent".
    git push --force-with-lease="$ref:" "$PUSH_URL" "$sha:$ref" > /dev/null 2> "$err" \
      || not_kept "$tag" "$sha" "the push failed."
  elif [[ "$now" != "$sha" ]]; then
    : > "$err"
    not_kept "$tag" "$sha" "it already holds ${now:0:12} (upstream moved the tag?) and is never moved: a hand rebase may be using it."
  fi
  printf '%s\n' "This run kept the commit of $tag (${sha:0:12}) on this fork as \`$ref\` (the push succeeded). Before pushing a series rebased by hand onto $tag, run $(fetch_hint "$ref"): the push then sends only the series' own commits. It is not a branch: no workflow runs on it and no pull request can use it." > "$REPORT"
  prune_upstream_refs bound "$tag"
  echo "Kept ${sha:0:12} ($tag) as $ref."
}

tag_synced() { # tag_synced SHA OUTCOME: the tag keeping the push run of SHA off the fleet, made before main is SHA
  git push "$PUSH_URL" "$1:refs/tags/$SYNCED_TAG_PREFIX$1" > /dev/null 2> "$err" \
    || die "Could not tag ${1:0:12} as $SYNCED_TAG_PREFIX$1, $2." \
      "Without the tag, the push run of a synced commit may use the fleet; upstream code runs on GitHub-hosted runners only. git said:" "$(git_said)"
}

cmd_advance() {
  local prev="${1:?PREV}" sha="${2:?SHA}" now backup
  : "${BASE_TAG:?BASE_TAG}"
  with_token
  now="$(remote_ref "refs/heads/$SERIES_BRANCH")" \
    || die "Could not read $SERIES_BRANCH of $REPOSITORY, so it was not moved. git said:" "$(git_said)"
  if [[ "$now" == "$sha" ]]; then
    tag_synced "$sha" "so a re-run of its push run could use the fleet" # an earlier run moved it
    echo "moved=already" >> "$OUTPUT"
    echo "$SERIES_BRANCH is already at ${sha:0:12}."
    return 0
  fi
  [[ "$now" == "$prev" ]] \
    || die "$SERIES_BRANCH moved since the plan (now ${now:-missing}, planned from ${prev:0:12}), so it was not moved to ${sha:0:12}." \
      "A fork pull request merged meanwhile, or someone pushed it. Start a new run of the workflow the same way (with the same series_ref and series_sha, if it had them), not a re-run, which keeps this run's older commit: the new run brings the change in."
  backup="fork-follow/pre-$BASE_TAG-${prev:0:12}"
  git push "$PUSH_URL" "$prev:refs/tags/$backup" > /dev/null 2> "$err" \
    || die "Could not keep the old series ${prev:0:12} as tag $backup, so $SERIES_BRANCH was not moved. git said:" "$(git_said)"
  echo "backup_tag=$backup" >> "$OUTPUT"
  tag_synced "$sha" "so $SERIES_BRANCH was not moved"
  git push --force-with-lease="refs/heads/$SERIES_BRANCH:$prev" "$PUSH_URL" "$sha:refs/heads/$SERIES_BRANCH" > /dev/null 2> "$err" \
    || die "Could not move $SERIES_BRANCH from ${prev:0:12} to ${sha:0:12}." \
      "If a rule protects $SERIES_BRANCH, the token's user must be allowed to bypass it. The old series is kept as tag $backup. git said:" "$(git_said)"
  echo "moved=true" >> "$OUTPUT"
  echo "Moved $SERIES_BRANCH from ${prev:0:12} to ${sha:0:12} (old series kept as tag $backup)."
}

cmd_cleanup() {
  with_token
  local now
  if ! now="$(remote_ref "refs/heads/$CANDIDATE_BRANCH")"; then
    echo "::warning::Could not read $CANDIDATE_BRANCH; it may be left over (the next run force-pushes over it)."
  elif [[ -n "$now" ]] && ! git push "$PUSH_URL" --delete "refs/heads/$CANDIDATE_BRANCH" > /dev/null 2> "$err"; then
    echo "::warning::Could not delete $CANDIDATE_BRANCH (the next run force-pushes over it): $(tail -n 3 "$err" | tr '\n' ' ')"
  fi
  prune_upstream_refs contained
  return 0
}

case "${1:-}" in
  check) cmd_check ;;
  candidate) cmd_candidate "${@:2}" ;;
  advance) cmd_advance "${@:2}" ;;
  upstream) cmd_upstream "${@:2}" ;;
  cleanup) cmd_cleanup ;;
  *) echo "usage: $0 check | candidate SHA | upstream TAG SHA | advance PREV SHA | cleanup" >&2; exit 2 ;;
esac
