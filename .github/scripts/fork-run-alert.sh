#!/usr/bin/env bash
# Report a job or workflow result (tests: fork-run-alert.test.sh). A failed schedule run
# alerts no one (GitHub mails only the user who last edited the cron line), so a workflow's last
# job runs this with the result of the job it watches:
#
#   fork-run-alert.sh --title TITLE --result RESULT [--by-step] [--message TEXT] [--repo OWNER/NAME]
#
# RESULT is a job result as `needs.<job>.result` gives it. success: closes the open issue named
# TITLE, if any, and exits 0. Anything else (failure, cancelled, skipped, empty): opens that issue,
# or comments on it when it is open already (one issue, a comment per failed run), and exits 1, so
# the run stays red. It only ever touches an open issue GitHub Actions itself opened with exactly
# that title, never one someone else opened. RUN_URL (optional) goes into the issue. The issue
# body is TEXT, then the result and the run, then (on a failure, when GITHUB_RUN_ID names this run,
# as in every Actions run) the errors of the run's failed jobs. OWNER/NAME: --repo, or else
# GITHUB_REPOSITORY.
# --by-step groups failures by job and first failed step, falling back to the job or the
# workflow when details are missing. A good run closes all those alerts. Serialize callers
# sharing TITLE so concurrent runs cannot both see an empty list. Here the watched jobs
# already failed the run. Exit nonzero only for a reporting error so the release pool sees
# the original failures alone.
# Needs gh (with a token that has issues: write) and jq. fork-interaction-limit.sh's `report` does
# the same for its own check.
set -uo pipefail
# Refuses outside a GitHub Actions run or a test under the gh stub (fork-gh-guard.sh).
. "$(dirname "${BASH_SOURCE[0]}")/fork-gh-guard.sh"
# Without -e a missing guard file is only bash's error, and the script would go on to call gh
# unguarded (a checkout that leaves it out, #239): its absence is a refusal of its own.
if ! declare -F fork_gh_refusal > /dev/null; then
  echo "::error::fork-run-alert: fork-gh-guard.sh is missing beside this script, so no gh call is made (check it out with it)" >&2
  exit 2
fi

# The issue author: the bot's user login, as the REST list's creator filter and user.login give it.
# A person cannot take a login with brackets.
BOT_LOGIN="github-actions[bot]"

die() { echo "fork-run-alert: $*" >&2; exit 2; }
title="" result="" message="" repo="${GITHUB_REPOSITORY:-}"
result_given="" by_step=false
while (( $# )); do
  case "$1" in
    --by-step) by_step=true ;;
    --title) title="${2-}"; shift ;;
    --result) result="${2-}"; result_given=1; shift ;;
    --message) message="${2-}"; shift ;;
    --repo) repo="${2-}"; shift ;;
    *) die "unknown argument: $1 (see the header of $0)" ;;
  esac
  shift || die "a value is missing after the last option"
done
[[ -n "$title" && -n "$result_given" ]] || die "--title and --result are required (see the header of $0)"
[[ "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || die "no repository: pass --repo OWNER/NAME"

failed=true
[[ "$result" == success ]] && failed=false
body="$(mktemp)"
trap 'rm -f "$body"' EXIT
{
  if [[ "$failed" == true ]]; then
    echo "**${message:-The watched job did not succeed.}**"
    echo
    echo "Result: \`${result:-none}\`."
  else
    echo "The watched job succeeded again (result: \`success\`)."
  fi
  [[ -z "${RUN_URL:-}" ]] || { echo; echo "Run: $RUN_URL"; }
} > "$body"

# Why it failed (#1547): the error annotations of this run's failed jobs, as the run page shows
# them. Without them the issue reads the same for a finding and a broken step, and the step's own
# ::error lines are easy to miss (`gh run view --log` can drop a step's output). An annotation is
# already public on the run page; the scan logs findings redacted. "Process completed with exit
# code N" is kept only for a job with no other error. Indented, so it is code: no markdown, no
# @mention. A failed read says so and changes nothing else.
reasons() {
  local id name msgs
  while IFS=$'\t' read -r id name; do
    [[ "$id" =~ ^[0-9]+$ ]] || continue
    msgs="$(gh api --paginate "repos/$repo/check-runs/$id/annotations?per_page=100" \
      --jq '.[] | select(.annotation_level == "failure") | .message | gsub("[\r\n]+"; " ")')" || return 1
    if grep -qv '^Process completed with exit code [0-9]*\.$' <<< "$msgs"; then
      msgs="$(grep -v '^Process completed with exit code [0-9]*\.$' <<< "$msgs")"
    fi
    { echo "$name:"; sed 's/^/  /' <<< "${msgs:-(no error message)}"; } | awk 'NR <= 20 { print "    " substr($0, 1, 1500) }'
  done <<< "$jobs"
}
jobs=""
if [[ "$failed" == true && "${GITHUB_RUN_ID:-}" =~ ^[0-9]+$ ]]; then
  # Read once. Even if annotations are unavailable, the job and step identify the cause.
  jobs="$(gh api --paginate "repos/$repo/actions/runs/$GITHUB_RUN_ID/jobs?filter=latest&per_page=100" \
    --jq '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out")
      | [.id, ([.name, (.steps[]? | select(.conclusion == "failure") | .name)][:2] | join(" / "))] | @tsv')" || jobs=""
  if why="$(reasons)" && [[ -n "$why" ]]; then
    printf '\nWhy (the errors of the run'"'"'s failed jobs):\n\n%s\n' "$why" >> "$body"
  else
    printf '\nThe errors of run %s could not be read: see the run.\n' "$GITHUB_RUN_ID" >> "$body"
  fi
fi

note=""
reported=true
# The list itself, not search (its index can lag), and only issues GitHub Actions opened. Every
# page, filtered by title on each: a first page (`--limit 100`) of other open bot issues would
# hide the alert's own, and the next failure would open a second one (#239). The REST list holds
# pull requests too; they are left out.
prefix="$(jq -Rn --arg t "$title" '$t')"
match=".title == $prefix"
if [[ "$by_step" == true ]]; then
  match="($match or (.title | startswith($prefix + \" - \")))"
fi
if ! open="$(gh api --paginate "repos/$repo/issues?state=open&creator=github-actions%5Bbot%5D&per_page=100" \
  --jq ".[] | select(.pull_request == null and $match and .user.login == \"$BOT_LOGIN\") | {number,title} | @json")"; then
  note="Could not list the issues of $repo, so no issue was opened, updated or closed."
  failed=true
  reported=false
elif [[ "$failed" == true ]]; then
  titles="$title"
  if [[ "$by_step" == true && -n "$jobs" ]]; then
    titles="$(cut -f2- <<< "$jobs" | awk -v prefix="$title - " '{print substr(prefix $0,1,240)}' | sort -u)"
  fi
  while IFS= read -r subject; do
    issue="$(jq -rs --arg t "$subject" 'map(select(.title == $t))[0].number // empty' <<< "$open")" || die "bad issue list"
    if [[ -n "$issue" ]]; then
      if gh issue comment "$issue" --repo "$repo" --body-file "$body" > /dev/null; then
        note+="Commented on issue #$issue. "
      else
        note+="Could not comment on issue #$issue. "
        reported=false
      fi
    elif url="$(gh issue create --repo "$repo" --title "$subject" --body-file "$body")"; then
      note+="Opened $url."
      # After the create, not in it: a repository without these labels still gets its issue (#1255).
      gh issue edit "$url" --repo "$repo" --add-label "type:bug,size:small,area:ci" > /dev/null || note+=" Could not label it."
    else
      note+="Could not open an issue."
      reported=false
    fi
  done <<< "$titles"
else
  # Read the complete list before closing any issue so pagination cannot skip a cause.
  numbers="$(jq -r '.number' <<< "$open")" || die "bad issue list"
  for issue in $numbers; do
    if gh issue close "$issue" --repo "$repo" --comment "$(cat "$body")" > /dev/null; then
      note+="Closed issue #$issue. "
    else
      note+="Could not close issue #$issue. "
      failed=true
    fi
  done
fi
{
  cat "$body"
  [[ -z "$note" ]] || printf '\n%s\n' "$note"
} >> "${GITHUB_STEP_SUMMARY:-/dev/stdout}"
if [[ "$failed" == true ]]; then
  if [[ "$by_step" == true && "$result" != success && "$reported" == true ]]; then
    echo "$note"
    exit 0
  fi
  if [[ "$result" == success ]]; then echo "::error::$note" >&2
  else echo "::error::${message:-The watched job did not succeed} (result: ${result:-none}). $note" >&2; fi
  exit 1
fi
echo "$title: the watched job succeeded. $note"
exit 0
