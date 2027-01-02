#!/usr/bin/env bash
# Report job of fork-follow.yml (tests: fork-follow.test.sh). Writes the run's summary and exits
# non-zero when the run needs a person, so trouble shows as a failed run even without issues.
#
# What was pushed and published is read back from the repository (branches, tags, releases), not
# inferred from job results, so the summary never claims a state it did not see. When the
# repository has Issues enabled it also opens or comments on one issue, "Fork cannot follow
# upstream", and closes it once a run succeeds; with Issues disabled it says so and opens none. A
# rebase conflict makes that issue prio:high and replaces its text with the newest report; it gets a
# comment only when other files conflict than in the last run.
#
# Environment (from the run): REPOSITORY, SERIES_BRANCH, RUN_URL, ACTION, GUARD_RESULT,
# GUARD_ATTEMPT (the run attempt the guard passed in), RUN_ATTEMPT, PLAN_RESULT, RELEASE_RESULT,
# LANDED_RESULT and RELEASE_PUBLISHED (the landed job and its `published` output: this run's own release of the
# candidate, fork-follow-landed.sh), ADVANCE_RESULT, BASE_TAG, PREVIOUS_TAG, PREVIOUS_HEAD, CANDIDATE, RELEASED_TAG, UPSTREAM_TAG (the
# newer upstream tag the plan step stopped on; empty when it did not stop) and UPSTREAM_COMMIT (its
# commit), DROPPED, SERIES_REF and SERIES_SHA (the prepared branch the plan took as the candidate, if any, and its approved head), DISABLED,
# CANCELLED, FINISHED, UNREGISTERED, UNREGISTERED_OLD (from the workflow sweeps), SWEEP_RESULT,
# REPORTS (directory of the jobs' reason files), ORIGIN (git URL of this fork, default GitHub).
# Summary to $GITHUB_STEP_SUMMARY, else stdout.
set -uo pipefail
# Refuses outside a GitHub Actions run unless a test runs it under the gh stub (fork-gh-guard.sh).
. "$(dirname "${BASH_SOURCE[0]}")/fork-gh-guard.sh"
# fork_re: the names of the fork's releases.
. "$(dirname "${BASH_SOURCE[0]}")/fork-channel.sh"

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:?REPOSITORY or GITHUB_REPOSITORY}}"
ORIGIN="${ORIGIN:-https://github.com/$REPOSITORY.git}"
SERIES_BRANCH="${SERIES_BRANCH:-main}"
SUMMARY="${GITHUB_STEP_SUMMARY:-/dev/stdout}"
ACTION="${ACTION:-}"
REPORTS="${REPORTS:-}"
title="Fork cannot follow upstream"
short() { [[ -n "$1" ]] && echo "\`${1:0:12}\`" || echo "(none)"; }

failed=false
# A release that published went out whole (fork-release.yml's guards all passed). The release call's
# own result is not success (`abandoned`) when GitHub had no hosted Mac for a macOS job, which the
# macOS follow-up adds later (#2699). Any result but success and skipped is a failure, also a word
# GitHub's docs do not name.
release_result="${RELEASE_RESULT:-skipped}"
[[ "${RELEASE_PUBLISHED:-}" != true ]] || release_result=success
for result in "${GUARD_RESULT:-success}" "${PLAN_RESULT:-}" "$release_result" "${LANDED_RESULT:-skipped}" "${ADVANCE_RESULT:-skipped}"; do
  [[ "$result" == success || "$result" == skipped ]] || failed=true
done
# A plan to move the series is done only once it moved: a skipped move is no success.
not_moved=false
if [[ "${PLAN_RESULT:-}" == success && ( "$ACTION" == advance || "$ACTION" == rebase ) && "${ADVANCE_RESULT:-skipped}" != success ]]; then
  failed=true
  [[ "$ACTION" == rebase && "${RELEASE_PUBLISHED:-}" != true ]] || not_moved=true
fi
[[ "${PLAN_RESULT:-}" == success ]] || failed=true
[[ "$ACTION" != stage ]] || failed=true
[[ "${SWEEP_RESULT:-success}" != failure ]] || failed=true

# A re-run of failed jobs (or of one job) keeps the guard's result from an earlier attempt; the jobs
# that get FORK_PUSH_TOKEN skip themselves then. Say so whenever one of them was skipped for it.
stale_guard=false
if [[ "${GUARD_RESULT:-success}" == success && -n "${GUARD_ATTEMPT:-}" && -n "${RUN_ATTEMPT:-}" \
  && "$GUARD_ATTEMPT" != "$RUN_ATTEMPT" ]]; then
  if [[ "${PLAN_RESULT:-}" == skipped ]] \
    || [[ "${ADVANCE_RESULT:-skipped}" == skipped && ( "$ACTION" == advance || "$ACTION" == rebase ) ]]; then
    stale_guard=true
    failed=true
  fi
fi

# The sweeps' lists arrive joined with ','; drop the empty parts and repeats.
tidy() { tr ',' '\n' <<< "$1" | sed '/^$/d' | awk '!seen[$0]++' | paste -sd, -; }
DISABLED="$(tidy "${DISABLED:-}")"
CANCELLED="$(tidy "${CANCELLED:-}")"
FINISHED="$(tidy "${FINISHED:-}")"
UNREGISTERED="$(tidy "${UNREGISTERED:-}")"
UNREGISTERED_OLD="$(tidy "${UNREGISTERED_OLD:-}")"

state=()
row() { state+=("| $1 | $2 |"); }

# --- what the repository holds now -----------------------------------------------------------
if refs="$(git ls-remote "$ORIGIN" "refs/heads/$SERIES_BRANCH" refs/heads/fork-follow/candidate 'refs/tags/*' \
  'refs/fork-follow/upstream/*' 2>&1)"; then
  at() { awk -v ref="$1" '$2 == ref { print $1 }' <<< "$refs"; }
  series_now="$(at "refs/heads/$SERIES_BRANCH")"
  candidate_now="$(at refs/heads/fork-follow/candidate)"
  if [[ -z "${CANDIDATE:-}" ]]; then
    row "Series branch \`$SERIES_BRANCH\`" "at $(short "$series_now")"
  elif [[ "$series_now" == "$CANDIDATE" && "${PREVIOUS_HEAD:-$CANDIDATE}" != "$CANDIDATE" ]]; then
    row "Series branch \`$SERIES_BRANCH\`" "moved to $(short "$CANDIDATE") (was $(short "$PREVIOUS_HEAD"))"
  elif [[ "$series_now" == "$CANDIDATE" ]]; then
    row "Series branch \`$SERIES_BRANCH\`" "at $(short "$series_now"), unchanged"
  else
    row "Series branch \`$SERIES_BRANCH\`" "**not moved**: at $(short "$series_now")"
  fi
  row "Candidate branch \`fork-follow/candidate\`" "$([[ -n "$candidate_now" ]] && echo "at $(short "$candidate_now")" || echo "absent")"
  # Upstream commits kept for a rebase by hand (fork-follow-push.sh upstream). After a plan that
  # stopped on a newer tag, say whether that tag's commit is kept, or only older ones are.
  kept="$(awk '$2 ~ "^refs/fork-follow/upstream/" { print $2 " at `" substr($1, 1, 12) "`" }' <<< "$refs" | sort -V \
    | sed 's/^[^ ]*/`&`/' | paste -sd, - | sed 's/,/, /g')"
  upstream_ref="refs/fork-follow/upstream/${UPSTREAM_TAG:-}"
  upstream_now="$(at "$upstream_ref")"
  # Only a plan that stopped (no action written) leaves a rebase by hand; a later failed step does not.
  if [[ -n "${UPSTREAM_TAG:-}" && "${PLAN_RESULT:-}" != success && -z "$ACTION" ]]; then
    if [[ -n "$upstream_now" && ( -z "${UPSTREAM_COMMIT:-}" || "$upstream_now" == "${UPSTREAM_COMMIT:-}" ) ]]; then
      row "Upstream commit of $UPSTREAM_TAG, kept for a rebase by hand" \
        "\`$upstream_ref\` at $(short "$upstream_now"): fetch it before pushing the rebased series"
    elif [[ -n "$upstream_now" ]]; then
      row "**Upstream commit of $UPSTREAM_TAG not kept**" "\`$upstream_ref\` holds $(short "$upstream_now"), not $(short "$UPSTREAM_COMMIT") (upstream moved the tag?), and is never moved; fetching it does not keep the push small"
    elif [[ -n "$kept" ]]; then
      row "**Upstream commit of $UPSTREAM_TAG not kept**" "only other ones: $kept; a push of the series rebased onto $UPSTREAM_TAG sends the upstream commits after them too"
    else
      row "**Upstream commit of $UPSTREAM_TAG not kept**" "none is: a push of the series rebased onto it sends upstream's commits too"
    fi
  elif [[ -n "$kept" ]]; then
    row "Upstream commits kept for rebases by hand" "$kept"
  fi
  backups="$(awk '$2 ~ "^refs/tags/fork-follow/pre-" && $2 !~ /\^\{\}$/ { sub("refs/tags/", "", $2); print $2 }' <<< "$refs" | paste -sd, -)"
  [[ -z "$backups" ]] || row "Backups of earlier series (tags)" "${backups//,/, }"
  # Fork release tags that point at the candidate (lightweight, or annotated and peeled).
  tags=""
  if [[ -n "${CANDIDATE:-}" ]]; then
    tags="$(awk -v sha="$CANDIDATE" '$1 == sha { t = $2; sub("refs/tags/", "", t); sub(/\^\{\}$/, "", t); print t }' <<< "$refs" \
      | grep -E "$fork_re" | sort -uV)"
  fi
  if [[ -z "${CANDIDATE:-}" ]]; then
    row "Release" "none: the plan did not pick a commit"
  elif [[ -z "$tags" ]]; then
    if [[ "$ACTION" == none ]]; then
      row "Release" "none yet for $(short "$CANDIDATE") (same-base releases follow \`$SERIES_BRANCH\` in Fork release)"
    else
      row "Release" "**none published** for $(short "$CANDIDATE")"
    fi
  else
    for tag in $tags; do
      if draft="$(gh api "repos/$REPOSITORY/releases/tags/$tag" --jq .draft 2>&1)"; then
        if [[ "$draft" == false ]]; then
          if [[ "$tag" == "${RELEASED_TAG:-}" && "$ACTION" != release ]]; then
            row "Release" "$tag, published earlier"
          else
            row "Release" "$tag **published** at $(short "$CANDIDATE")"
          fi
        else
          row "Release" "$tag tag exists, release is still a draft (not offered to updaters)"
          failed=true
        fi
      elif [[ "$draft" == *"Not Found"* || "$draft" == *"404"* ]]; then
        row "Release" "tag $tag exists without a release"
        failed=true
      else
        row "Release" "unknown: could not read the release of $tag"
        failed=true
      fi
    done
  fi
else
  row "Repository state" "unknown: could not read the branches and tags of $REPOSITORY"
  failed=true
fi
[[ -z "${DISABLED:-}" ]] || row "Upstream workflows disabled" "${DISABLED//,/, }"
[[ -z "${CANCELLED:-}" ]] || row "Their runs cancelled" "${CANCELLED//,/, }"
[[ -z "${FINISHED:-}" ]] || row "**Upstream runs that finished before a sweep could stop them**" "${FINISHED//,/, }"
[[ -z "${UNREGISTERED:-}" ]] \
  || row "**Upstream workflow files new or changed on this release that GitHub does not list yet, so not disabled** (the sweep after an event reaches them disables them; the branch move waits for that)" "${UNREGISTERED//,/, }"
[[ -z "${DROPPED:-}" ]] || row "Patches dropped (empty on $BASE_TAG: upstream has the change)" "${DROPPED//;/, }"

reasons=""
if [[ "$stale_guard" == true ]]; then
  reasons+="This is attempt $RUN_ATTEMPT of the run, but the guard passed in attempt $GUARD_ATTEMPT: \"Re-run failed jobs\" and \"Re-run job\" keep the guard's earlier result without checking again, so the jobs that get FORK_PUSH_TOKEN were skipped. Use \"Re-run all jobs\", or start a new run (\`gh workflow run fork-follow.yml --repo $REPOSITORY\`)."$'\n\n'
fi
if [[ "$not_moved" == true && "$stale_guard" != true ]]; then
  reasons+="The release is out, but \`$SERIES_BRANCH\` was not moved to it (move ${ADVANCE_RESULT:-skipped}). Until it is, a push to \`$SERIES_BRANCH\` cannot release: its version is below the published one. Start a new run the same way (with the same series_ref and series_sha, if it had them)."$'\n\n'
fi
if [[ -n "$REPORTS" && -d "$REPORTS" ]]; then
  for file in "$REPORTS"/*.md; do
    [[ -f "$file" ]] && reasons+="$(cat "$file")"$'\n\n'
  done
fi

# The key of the conflicting files, when the plan stopped on a conflict (fork-follow.sh).
conflicts="$(grep -oE '<!-- fork-follow-conflicts: [0-9a-f]+ -->' <<< "$reasons" | head -n1 || true)"

series_sha="${SERIES_SHA:-?}"
case "$ACTION" in
  none) what="Nothing to do: already on ${BASE_TAG:-?}${RELEASED_TAG:+ (released as $RELEASED_TAG)}; same-base releases follow \`$SERIES_BRANCH\` in Fork release." ;;
  release) what="Release the series on ${BASE_TAG:-?} as it is." ;;
  rebase) if [[ -n "${SERIES_REF:-}" ]]; then
            what="Bring the prepared series \`$SERIES_REF\` up to date (approved head ${series_sha:0:12}), release it on ${BASE_TAG:-?}, then move \`$SERIES_BRANCH\` (on ${PREVIOUS_TAG:-?}) to it."
          else
            what="Rebase the series from ${PREVIOUS_TAG:-?} onto ${BASE_TAG:-?}, release it, then move \`$SERIES_BRANCH\`."
          fi ;;
  advance) what="Move \`$SERIES_BRANCH\` onto ${BASE_TAG:-?}: ${RELEASED_TAG:-?} already has the rebased series." ;;
  stage) what="Push the candidate on ${BASE_TAG:-?}; its release needs its own workflow files." ;;
  *) if [[ "${GUARD_RESULT:-success}" != success ]]; then
       what="None: the guard refused, so no job got FORK_PUSH_TOKEN."
     elif [[ "$stale_guard" == true ]]; then
       what="None: the guard did not run in this attempt, so no job got FORK_PUSH_TOKEN."
     else
       what="The plan did not finish."
     fi ;;
esac

# Without the file there is no body for the summary or the issue: stop here and say so in the run,
# instead of posting an empty one.
body="$(mktemp "${TMPDIR:-/tmp}/fork-follow-report.XXXXXX")" \
  || { echo "::error::Could not make a temporary file in ${TMPDIR:-/tmp}, so nothing was reported." >&2; exit 1; }
# Removed however the report ends (a cancelled run ends it while it waits for GitHub).
trap 'rm -f "$body"' EXIT
{
  if [[ "$failed" == true ]]; then
    echo "## $title"
  else
    echo "## Fork follows upstream"
  fi
  echo
  echo "Plan: $what Run: ${RUN_URL:-?}"
  echo
  if [[ "$failed" == true ]]; then
    if [[ -n "$reasons" ]]; then
      printf '%s' "$reasons"
    else
      echo "A job failed without writing a reason (results: guard ${GUARD_RESULT:-success}, plan ${PLAN_RESULT:-?}, release ${RELEASE_RESULT:-skipped}, landed ${LANDED_RESULT:-skipped}, advance ${ADVANCE_RESULT:-skipped}); see the run."
      echo
    fi
  fi
  echo "| What | State now |"
  echo "|---|---|"
  printf '%s\n' "${state[@]}"
  if [[ -n "$UNREGISTERED_OLD" ]]; then
    echo
    echo "<details><summary>Upstream workflow files from earlier releases that GitHub does not list (not a warning)</summary>"
    echo
    echo "Most of them run only on events this fork never sends (workflow_call, workflow_dispatch, workflow_run), so they stay unlisted. A sweep disables one once an event reaches it: ${UNREGISTERED_OLD//,/, }"
    echo
    echo "</details>"
  fi
} > "$body"

# --- the issue, when the repository has Issues ---------------------------------------------------
note=""
if ! has_issues="$(gh api "repos/$REPOSITORY" --jq .has_issues 2>&1)"; then
  note="Could not read whether $REPOSITORY has Issues, so no issue was opened or closed."
  failed=true
elif [[ "$has_issues" != true ]]; then
  note="Issues are disabled on $REPOSITORY, so no issue was opened or closed; this summary and the run's status are the report."
elif ! issue="$(gh issue list --repo "$REPOSITORY" --state open --search "\"$title\" in:title" \
  --json number,title --jq ".[] | select(.title == \"$title\") | .number" | head -n1)"; then
  note="Could not list the issues of $REPOSITORY, so no issue was opened or closed."
  failed=true
elif [[ "$failed" == true && -n "$issue" && -n "$conflicts" ]]; then
  # A stopped rebase: the issue's own text is always the newest report, and a comment (which
  # notifies) is added only when the set of conflicting files changed, not every night.
  known="$(gh issue view "$issue" --repo "$REPOSITORY" --json body --jq .body)" || known=""
  if ! gh issue edit "$issue" --repo "$REPOSITORY" --body-file "$body" > /dev/null; then
    note="Could not update issue #$issue."
  elif [[ "$known" == *"$conflicts"* ]]; then
    note="Updated issue #$issue: the same files conflict as in the last run."
  else
    gh issue comment "$issue" --repo "$REPOSITORY" --body-file "$body" > /dev/null \
      && note="Updated issue #$issue and commented: other files conflict than in the last run." \
      || note="Updated issue #$issue, but could not comment on it."
  fi
  gh issue edit "$issue" --repo "$REPOSITORY" --add-label "prio:high" > /dev/null || note+=" Could not label it."
elif [[ "$failed" == true && -n "$issue" ]]; then
  gh issue comment "$issue" --repo "$REPOSITORY" --body-file "$body" > /dev/null \
    && note="Commented on issue #$issue." || { note="Could not comment on issue #$issue."; }
elif [[ "$failed" == true ]]; then
  if url="$(gh issue create --repo "$REPOSITORY" --title "$title" --body-file "$body")"; then
    note="Opened $url."
    # After the create, not in it: a repository without these labels still gets its issue (#1255).
    gh issue edit "$url" --repo "$REPOSITORY" --add-label "type:ops,size:medium,area:release${conflicts:+,prio:high}" > /dev/null || note+=" Could not label it."
  else
    note="Could not open an issue."
  fi
elif [[ -n "$issue" ]]; then
  gh issue close "$issue" --repo "$REPOSITORY" --comment "$(cat "$body")" > /dev/null \
    && note="Closed issue #$issue." || { note="Could not close issue #$issue."; failed=true; }
fi

# Only after an upstream update has landed. A missing place or a failed
# advisory check must never block the release or change its result.
report_settings_places() {
  local file path files missing existing subject="Give new settings a subject"
  path="repos/$REPOSITORY/contents/apps/web/src/components/settings"
  files="$(
    for file in settingsSearch.ts fork/subjects/rows.json; do
      gh api "$path/$file?ref=$CANDIDATE" || exit 1
    done | jq -s .
  )" || return 1
  missing="$(node "$(dirname "${BASH_SOURCE[0]}")/fork-settings-places.cjs" <<< "$files")" || return 1
  [[ -n "$missing" ]] || return 0
  printf '\n%s\n' "$missing" >> "$SUMMARY"
  existing="$(gh issue list --repo "$REPOSITORY" --state open --search "\"$subject\" in:title" \
    --json number,title --jq "map(select(.title == \"$subject\"))[0].number // empty")" || return 1
  if [[ -n "$existing" ]]; then
    gh issue edit "$existing" --repo "$REPOSITORY" --body "$missing"
  else
    gh issue create --repo "$REPOSITORY" --title "$subject" --body "$missing"
  fi
}
if [[ "${has_issues:-}" == true && "${ADVANCE_RESULT:-}" == success &&
      -n "${CANDIDATE:-}" && "${series_now:-}" == "$CANDIDATE" ]]; then
  report_settings_places || echo "::warning::Could not check new settings or update their issue."
fi

{
  cat "$body"
  [[ -z "$note" ]] || printf '\n%s\n' "$note"
} >> "$SUMMARY"
[[ "$failed" != true ]]
