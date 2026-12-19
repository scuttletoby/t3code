#!/usr/bin/env bash
# Is a pull request on the owner's light lane (owner 12-18)? The entry point of fork-light-lane.py, with the same
# arguments: on any event but synchronize (whose sender is the pusher) it first looks up who pushed the head commit to
# the pull request's branch (the newest push of that commit in the repository activity list) and passes that
# account's id on as --pusher-id; the script decides and prints light=true or light=false, also to GITHUB_OUTPUT.
# The lookup lives here, not in the script: every fork script that calls gh is a shell script behind
# fork-gh-guard.sh. Never fails in a workflow: a lookup that fails or finds nothing passes no pusher, so not light.
# Callers: fork-tests.yml (the changes job's light step and a head run's resolve step) and fork-checks.yml (the
# check job's light step). Test: fork-contracts.test.py (light-owner).
set -uo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/fork-gh-guard.sh"

args=("$@")
action='' repo='' branch='' sha=''
while (($#)); do
  case "$1" in
    --action) action="${2-}" ;;
    --repo) repo="${2-}" ;;
    --branch) branch="${2-}" ;;
    --head-sha) sha="${2-}" ;;
    *)
      shift
      continue
      ;;
  esac
  shift $(($# > 1 ? 2 : 1))
done

pusher=''
if [[ "$action" != synchronize && -n "$repo" && -n "$branch" && "$sha" =~ ^[0-9a-f]{40}$ ]]; then
  if ! pusher=$(gh api -X GET "repos/$repo/activity" -f "ref=refs/heads/$branch" -f per_page=100 \
    --jq "[.[] | select(.after == \"$sha\")][0].actor.id // empty"); then
    echo "::warning::fork-light-lane: cannot read the activity of $branch: not light" >&2
    pusher=''
  fi
fi
exec python3 -I "$(dirname "${BASH_SOURCE[0]}")/fork-light-lane.py" "${args[@]}" --pusher-id "$pusher"
