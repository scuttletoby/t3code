#!/usr/bin/env bash
# Did this run of fork-follow.yml publish the candidate? (tests: fork-follow.test.sh)
#
# The answer decides whether the series branch moves, so it is read from GitHub, never from the
# release call's result or outputs: when a job of a called workflow gets no hosted runner (a Mac
# shortage), GitHub gives the caller the result "abandoned" (its docs name only success, failure,
# cancelled and skipped) and none of the called workflow's outputs, also when its publish job
# succeeded and set them (#2699, runs 51868285391 and 51876286663).
#
# published=true needs both:
#   - this attempt's own "Publish release" job ended in success: it runs only after the tests, the
#     builds and the macOS guard passed, so red tests, a failed publish or a commit that another run
#     released (publish is skipped then) never count;
#   - a published release of the fork, not a draft, whose tag is exactly CANDIDATE and which went
#     out after that job started.
# published=false (exit 0, the reason in $REPORT): the job did not succeed or never was. An answer
# that cannot be read, or a publish job that succeeded with no such release, fails: nobody guesses.
#
# Environment: CANDIDATE, REPOSITORY (owner/name; GITHUB_REPOSITORY in a run), GITHUB_RUN_ID,
# GITHUB_RUN_ATTEMPT, SERIES_BRANCH (default main), ORIGIN (git URL of this fork, default GitHub),
# REPORT, LANDED_WAITS (seconds between tries: GitHub may show the job's end or the new tag late).
# Output: published=, tag= to $GITHUB_OUTPUT, else stdout.
set -euo pipefail
# Refuses outside a GitHub Actions run unless a test runs it under the gh stub (fork-gh-guard.sh).
. "$(dirname "${BASH_SOURCE[0]}")/fork-gh-guard.sh"
# fork_re: the names of the fork's releases.
. "$(dirname "${BASH_SOURCE[0]}")/fork-channel.sh"

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:?REPOSITORY or GITHUB_REPOSITORY}}"
ORIGIN="${ORIGIN:-https://github.com/$REPOSITORY.git}"
SERIES_BRANCH="${SERIES_BRANCH:-main}"
REPORT="${REPORT:-fork-follow-report.md}"
OUTPUT="${GITHUB_OUTPUT:-/dev/stdout}"
read -r -a waits <<< "${LANDED_WAITS-5 15 30}"

die() {
  printf '%s\n' "$1" > "$REPORT"
  printf '::error::%s\n' "$1" >&2
  exit 1
}

[[ "${CANDIDATE:-}" =~ ^[0-9a-f]{40}$ ]] || die "No candidate commit ('${CANDIDATE:-}'), so $SERIES_BRANCH was not moved."

# Each look sets state: no (nothing was published), yes (with tag), or unsure (with why; try again).
look() {
  local jobs count conclusion started refs tags name release draft published_at
  state=unsure tag=""
  # A called workflow's job is listed with the caller's job name before its own ("Release / ...").
  jobs="$(gh api "repos/$REPOSITORY/actions/runs/${GITHUB_RUN_ID:?}/attempts/${GITHUB_RUN_ATTEMPT:?}/jobs?per_page=100" --paginate \
    --jq '.jobs[] | select(.name | test("^(.+ / )?Publish release$")) | "\(.conclusion) \(.started_at)"')" \
    || { why="could not read this run's jobs"; return 0; }
  count="$(grep -c . <<< "$jobs" || true)"
  if ((count == 0)); then
    state=no why="it has no job \"Publish release\""
    return 0
  fi
  ((count == 1)) || { why="it lists $count jobs named \"Publish release\""; return 0; }
  read -r conclusion started <<< "$jobs"
  case "$conclusion" in
    success) ;;
    null) why="its job \"Publish release\" has no end yet"; return 0 ;;
    *) state=no why="its job \"Publish release\" ended $conclusion"; return 0 ;;
  esac
  [[ "$started" =~ ^[0-9]{4}(-[0-9]{2}){2}T[0-9:]{8}Z$ ]] || { why="its job \"Publish release\" has no start time ('$started')"; return 0; }

  # The fork's release tags at exactly the candidate (lightweight, or annotated and peeled).
  refs="$(git ls-remote "$ORIGIN" 'refs/tags/v*')" || { why="could not read the tags of $REPOSITORY"; return 0; }
  tags="$(awk -v sha="$CANDIDATE" '$1 == sha { t = $2; sub("refs/tags/", "", t); sub(/\^\{\}$/, "", t); print t }' <<< "$refs" \
    | { grep -E "$fork_re" || true; } | sort -u)"
  why="its job \"Publish release\" succeeded, but no published release it made has its tag at ${CANDIDATE:0:12}"
  for name in $tags; do
    release="$(gh api "repos/$REPOSITORY/releases/tags/$name" --jq '"\(.draft) \(.published_at)"')" \
      || { why="could not read the release of $name"; continue; }
    read -r draft published_at <<< "$release"
    # Both times are GitHub's, ISO 8601 in UTC: text order is time order.
    if [[ "$draft" == false && "$published_at" =~ ^[0-9]{4}- && ! "$published_at" < "$started" ]]; then
      state=yes tag="$name"
      return 0
    fi
  done
}

for ((try = 0; ; try++)); do
  look
  [[ "$state" == unsure ]] && ((try < ${#waits[@]})) || break
  echo "Not sure yet: $why; looking again in ${waits[try]} s." >&2
  sleep "${waits[try]}"
done

case "$state" in
  yes)
    printf '%s\n' "published=true" "tag=$tag" >> "$OUTPUT"
    echo "This run published $tag at ${CANDIDATE:0:12}."
    ;;
  no)
    echo "published=false" >> "$OUTPUT"
    echo "This run published no release of ${CANDIDATE:0:12} ($why), so $SERIES_BRANCH was not moved." | tee "$REPORT"
    ;;
  *) die "Whether this run published ${CANDIDATE:0:12} is not known ($why), so $SERIES_BRANCH was not moved. Once GitHub shows the release, start a new run the same way (with the same series_ref and series_sha, if it had them)." ;;
esac
