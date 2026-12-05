#!/usr/bin/env bash
# The follow config: one file, .github/fork-follow.json at HEAD (the series head in a follow run,
# the commit being released in a release run), names what fork-follow follows, so a fork sets it
# up with a file instead of repository variables. Checked by fork-follow-config.cjs; tests:
# fork-follow-config.test.sh, and the plan and resolve cases in fork-follow.test.sh and
# fork-release.test.sh.
#
#   {"version": 1, "upstream": "owner/name", "seriesBranch": "main", "channel": "nightly"}
#
# Every key but version may be left out. Which value is used, first that is set:
#   upstream      UPSTREAM, the file, then the GitHub parent (the workflow, fork-release.sh)
#   seriesBranch  SERIES_BRANCH, the file, then main
#   channel       FORK_FOLLOW_CHANNEL, the file, then nightly (fork-channel.sh)
# A variable wins so an owner can switch a fork for a run without a commit; the plan says on
# stderr when a variable and the file disagree. Not upstream: the seam check counts from the file's
# upstream only (fork-seam-check.cjs), and the workflows set UPSTREAM to the GitHub parent
# (fork-follow.yml; fork-release.sh resolve), so an UPSTREAM that differs from the file's is
# refused: a follow or release from one repository with seams counted from another.
# No file at HEAD keeps the variables and defaults. A file that cannot be used is refused whole,
# never read in part.
#
# Sourced by fork-follow.sh and fork-release.sh: fork_follow_config sets UPSTREAM and
# FORK_FOLLOW_CHANNEL from the file where they are unset (or empty), and SERIES_BRANCH too. On a
# refused file it returns 1 with the reason in fork_follow_config_error and changes nothing.
# Run as `fork-follow-config.sh print`: the values that apply, as upstream=, series_branch= and
# channel= lines for $GITHUB_OUTPUT (an empty upstream: the GitHub parent's); exit 1 on a refused
# file, the reason on stderr.

fork_follow_config_path=.github/fork-follow.json

fork_follow_config() {
  local here out key value upstream="" branch="" channel=""
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  fork_follow_config_error="" fork_follow_config_notes=""
  git cat-file -e "HEAD:$fork_follow_config_path" 2> /dev/null || return 0
  if ! out="$(git show "HEAD:$fork_follow_config_path" | node "$here/fork-follow-config.cjs" 2>&1)"; then
    fork_follow_config_error="$fork_follow_config_path at HEAD cannot be used: ${out:-its check failed}. Nothing was read from it."
    return 1
  fi
  while IFS='=' read -r key value; do
    case "$key" in
      upstream) upstream="$value" ;;
      seriesBranch) branch="$value" ;;
      channel) channel="$value" ;;
    esac
  done <<< "$out"
  if [[ -n "${UPSTREAM:-}" && -n "$upstream" && "$UPSTREAM" != "$upstream" ]]; then
    fork_follow_config_error="UPSTREAM ($UPSTREAM, the GitHub parent in a workflow run) is not $fork_follow_config_path's upstream ($upstream), which the seam check counts from: name one repository in both (set the file's upstream to $UPSTREAM, or make $upstream this fork's parent). Nothing was read from it."
    return 1
  fi
  fork_follow_config_pick UPSTREAM upstream "$upstream"
  fork_follow_config_pick SERIES_BRANCH seriesBranch "$branch"
  fork_follow_config_pick FORK_FOLLOW_CHANNEL channel "$channel"
  export UPSTREAM SERIES_BRANCH FORK_FOLLOW_CHANNEL
}

# fork_follow_config_pick VARIABLE KEY VALUE: the file's VALUE where VARIABLE is unset or empty; a
# note when both are set and differ.
fork_follow_config_pick() {
  local current="${!1:-}"
  [[ -n "$3" ]] || return 0
  if [[ -z "$current" ]]; then
    printf -v "$1" '%s' "$3"
  elif [[ "$current" != "$3" ]]; then
    fork_follow_config_notes+="$1 ($current) is used, not $fork_follow_config_path's $2 ($3)."$'\n'
  fi
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  set -euo pipefail
  [[ "${1:-}" == print ]] || { echo "usage: $0 print" >&2; exit 2; }
  fork_follow_config || { echo "$fork_follow_config_error" >&2; exit 1; }
  printf '%s' "$fork_follow_config_notes" >&2
  printf 'upstream=%s\nseries_branch=%s\nchannel=%s\n' "${UPSTREAM:-}" "${SERIES_BRANCH:-main}" "${FORK_FOLLOW_CHANNEL:-nightly}"
fi
