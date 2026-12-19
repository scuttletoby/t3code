#!/usr/bin/env bash
# Is a pull request on the owner's light lane (owner 12-18)? The entry point of fork-light-lane.py, with the same
# arguments: on any event but synchronize (whose sender is the pusher) it first looks up who pushed the head commit to
# the pull request's branch (the newest push of that commit in the repository activity list) and passes that
# account's id on as --pusher-id; the script decides and prints light=true or light=false, also to GITHUB_OUTPUT.
# The lookup lives here, not in the script: every fork script that calls gh is a shell script behind
# fork-gh-guard.sh. It looks only when the script says the decision needs it (a trusted author, an event other than
# synchronize). A push reaches the activity list some seconds after its pull request event, so a lookup that fails or
# does not find the push yet is tried again after each wait of LIGHT_LOOKUP_WAITS (seconds, default 5 10 20); a
# refusal (HTTP 401, 403, 404) is not. Never fails in a workflow: no pusher found passes none, so not light.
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

script="$(dirname "${BASH_SOURCE[0]}")/fork-light-lane.py"
pusher=''
# The script first says whether the decision needs the pusher (--ask): only a trusted author's pull request on an
# event other than synchronize does, so any other costs no API call and no wait.
if [[ "$(python3 -I "$script" "${args[@]}" --ask 2>/dev/null)" == ask && -n "$repo" && -n "$branch" ]]; then
  err=$(mktemp) || err=''
  trap '[[ -z "$err" ]] || rm -f -- "$err"' EXIT
  read -r -a waits <<< "${LIGHT_LOOKUP_WAITS-5 10 20}"
  for ((try = 0; ; try++)); do
    if pusher=$(gh api -X GET "repos/$repo/activity" -f "ref=refs/heads/$branch" -f per_page=100 \
      --jq "[.[] | select(.after == \"$sha\")][0].actor.id // empty" 2> "${err:-/dev/null}"); then
      [[ -z "$pusher" ]] || break
      why="the push of $sha to $branch is not in its activity list"
    else
      pusher='' why="cannot read the activity of $branch"
      [[ -z "$err" ]] || cat "$err" >&2
      # Refused or not there (no access, no such repository or branch): waiting does not change that.
      if [[ -n "$err" ]] && grep -qE 'HTTP 40[134]' "$err"; then
        echo "::warning::fork-light-lane: $why (refused, not tried again): not light" >&2
        break
      fi
    fi
    if ((try >= ${#waits[@]})); then
      echo "::warning::fork-light-lane: $why after $((try + 1)) tries: not light" >&2
      break
    fi
    sleep "${waits[try]}"
  done
  # exec below runs no EXIT trap: the file goes here.
  [[ -z "$err" ]] || rm -f -- "$err"
  trap - EXIT
fi
exec python3 -I "$script" "${args[@]}" --pusher-id "$pusher"
