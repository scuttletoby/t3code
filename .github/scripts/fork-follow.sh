#!/usr/bin/env bash
# Plan step of fork-follow.yml: decides what the run does, and rebases the fork's patch series onto
# a newer upstream tag of the followed channel when there is one (FORK_FOLLOW_CHANNEL, nightly by
# default, or stable; fork-channel.sh). Run in a full clone with the series checked out.
# It pushes and publishes nothing itself. Tests: fork-follow.test.sh.
#
# A prepared series (SERIES_REF, the workflow's input series_ref): a branch of this fork that holds
# the series rebased by hand, after a conflict this plan could not resolve. The plan takes it as the
# candidate instead of rebasing the series itself. It stays on the upstream tag it was prepared on
# (a newer one is the next run's work), and first gets every commit the series has and it lacks,
# matched by author, author date and subject, which a rebase keeps and a resolved conflict does not
# change (a patch id it does change). Any conflict there stops the plan. A branch the series already
# contains has landed: the run goes on as one without SERIES_REF. Nothing on the branch is run here
# (the checks are the series' own copies, and the series is checked out again at the end), because
# the workflow's next steps hold the push token.
# It lands only what a review approved: SERIES_SHA (the input series_sha) must be the branch head,
# and the approval list (a file of the series branch, changed by merged pull requests) must name that
# commit, with the series commit the branch was brought up to date with, both at this run's own
# commit (RUN_SHA) and at the series head it read, so a withdrawn approval also stops a re-run
# (approved_series). A "branch=<series_ref>" line also approves later heads of that branch that
# descend from its head without a merge (fix commits after a stopped plan), so a fix needs no new
# approval round. The series' commits after that one are always added,
# never matched: a commit amended after the branch took it then stops the plan or is brought in.
#
# Nightly: the series may sit on a commit of upstream's default branch that no nightly tag marks
# (it was made from that branch). Its base is then that commit, and the plan rebases it onto the
# newest nightly, which must contain it; while no nightly does, the plan refuses and waits.
#
# Environment: FORK_FOLLOW_CHANNEL, UPSTREAM (owner/name; either may come from .github/fork-follow.json
# at the series head instead, fork-follow-config.sh), UPSTREAM_URL (git URL of upstream,
# default GitHub), ORIGIN (git remote or URL of this fork, default origin), RUN_SHA (the commit
# this run's workflow files come from, default HEAD), REPOSITORY (owner/name of this fork, for the
# advice in reports), SERIES_REF and SERIES_SHA (above; empty for none), REPORT (file that receives the reason when the run cannot go on).
#
# Output, key=value lines to $GITHUB_OUTPUT (stdout without it):
#   action         none     the series already sits on upstream's newest tag (same-base releases
#                           follow main in fork-release.yml on push; fork-follow is upstream catch-up only)
#                  rebase   rebased onto a newer tag: release the candidate, then move the series
#                  advance  rebased onto a newer tag, and a published fork release already has the
#                           candidate's exact files: move the series to that release, build nothing
#                  stage    the release workflows of this run's commit differ from the candidate's
#                           (upstream changed them, or this is a re-run of an older run): push the
#                           candidate and stop; $REPORT says how to move main to it, so that a new
#                           run releases it from main with its own files
#   base_tag, base_commit  the upstream tag (and its commit) the candidate sits on
#   previous_tag, previous_head  where the series was (rebase, advance, stage)
#   candidate      the commit to release or to move the series to
#   released_tag   the fork release that already has the candidate's files (none, advance)
#   dropped        subjects of patches that became empty on the new base (';'-separated)
#   own_workflows  workflow files the series itself adds (','-separated); every other one is
#                  upstream's and gets disabled
#   upstream_tag, upstream_commit  the newer upstream tag (and its commit) the plan rebases onto,
#                  written before the rebase, so a plan that stops after it still names them: the
#                  workflow then keeps that commit as refs/fork-follow/upstream/<tag> for a hand
#                  rebase (fork-follow-push.sh upstream)
#   series_ref, series_sha  the prepared branch the candidate was made from, and its approved head (only then)
#   new_workflows  upstream workflow files added or changed between the series' old base and the
#                  new one (','-separated; empty without a new base). The branch move refuses while
#                  one of them is not listed by GitHub yet, so it cannot be disabled before main has
#                  it (a changed file may now run on push).
#
# Removed upstream workflows: .github/fork-removed-workflows.txt (read from the series head) lists
# upstream workflow files the fork deletes. A rebase conflict on listed files only is resolved by
# deleting them; any listed file the rebased candidate still has (upstream re-added it) is deleted
# by one more commit. On the same base the series must not have one. A missing or malformed list
# stops the plan: it never ships the files because it could not read which ones to delete.
# A workflow file the new upstream release adds that someone outside the fork can start (see
# outside_events) and that the list does not delete stops the plan too, naming it.
#
# Net merge (#1730): a patch that stops on a plain content conflict in a file whose net change over
# the whole series merges cleanly onto the target takes that merge's file (the series' net change on
# the new base) and the rebase goes on. Any other kind of conflict (net_resolvable) stops the plan.
# An old patch that once edited an upstream file, whose fork lines have since moved to fork files or
# behind a seam upstream did not touch, then no longer stops a follow. Resolving a stop must change
# no other path, and the rebased head must hold exactly the merge's file (mode and content) for each
# one so resolved; otherwise the plan stops.
set -Eeuo pipefail

# Every path given to git is a name, never a pattern: upstream has names with [ ] in them, and as a
# glob one would also match (and delete or reset) its neighbours. Nothing here or in the checks it
# starts needs a glob.
export GIT_LITERAL_PATHSPECS=1

REPORT="${REPORT:-fork-follow-report.md}"
OUTPUT="${GITHUB_OUTPUT:-/dev/stdout}"
ORIGIN="${ORIGIN:-origin}"
REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:-this repository}}"
reported=""

# quoted TEXT...: the lines of TEXT as they are, for a report GitHub renders (an issue comment): a
# blank line, then every line indented by four spaces, a code block that no line in TEXT can end. A
# fence could be ended: git prints upstream's file names raw, and a name may hold a newline and ```.
quoted() { printf '\n'; printf '%s\n' "$@" | sed 's/^/    /'; }

# The report names files and patches that upstream and the series chose. Every @ in it gets a
# zero-width space after it, so a name like @someone mentions no one when the report is posted.
zwsp=$'\xe2\x80\x8b'
fail() {
  printf '%s\n' "$@" | sed "s/@/@$zwsp/g" > "$REPORT"
  cat "$REPORT" >&2
  reported=1
  exit 1
}

# A command that fails outside fail() (set -e) still leaves a reason that names the step.
on_error() {
  local status="$1" line="$2" command="$3"
  # Only the script's own shell reports: a command substitution inherits the trap (set -E), and a
  # failure there that matters fails the line that uses it, which is reported here.
  ((BASH_SUBSHELL == 0)) || return 0
  [[ -z "$reported" ]] || return 0
  reported=1
  printf '%s\n' "The plan stopped at fork-follow.sh line $line (exit $status): \`$command\`" \
    "This is not one of the planned refusals; see the run log." > "$REPORT"
  cat "$REPORT" >&2
}
trap 'on_error "$?" "$LINENO" "$BASH_COMMAND"' ERR

# The logs of the steps below. In a run they go to RUNNER_TEMP, which is the runner's. Anywhere
# else the plan makes a folder of its own and removes it however it ends (also on TERM, INT and
# HUP; a subshell does not inherit the trap). Only KILL leaves it, and its name says whose it was.
return_to="" # the series, while a prepared one is checked out in its place
finish() {
  [[ -n "${RUNNER_TEMP:-}" ]] || rm -rf "$logs" || true
  # The workflow's later steps run the scripts of this checkout with the push token, so a prepared
  # branch never stays checked out: without the series back, the step fails and they do not run.
  [[ -z "$return_to" ]] || git checkout -q --force --detach "$return_to" \
    || { echo "::error::Could not check out the series ($return_to) again after planning the prepared one." >&2; exit 1; }
}
if [[ -n "${RUNNER_TEMP:-}" ]]; then
  logs="$RUNNER_TEMP"
else
  logs="$(mktemp -d "${TMPDIR:-/tmp}/fork-follow.XXXXXX")"
fi
trap finish EXIT

head="$(git rev-parse HEAD)"
main_head="$head" # the series branch's own head: a prepared series changes head, never this
run_sha="${RUN_SHA:-$head}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
. "$here/fork-channel.sh"
# The follow config at the series head (fork-follow-config.sh): fills UPSTREAM and the channel where
# no variable sets them. A file it cannot use stops the plan before anything is fetched.
. "$here/fork-follow-config.sh"
fork_follow_config || fail "$fork_follow_config_error"
printf '%s' "$fork_follow_config_notes" >&2
[[ -n "${UPSTREAM:-}" ]] || fail "No upstream to follow: set UPSTREAM (owner/name) or name \"upstream\" in $fork_follow_config_path. Nothing was planned."
upstream_url="${UPSTREAM_URL:-https://github.com/$UPSTREAM.git}"
# git_retry (fork-git-retry.sh): each fetch below is tried again after a connection error, never after another error.
# Upstream's tags come with their files (that remote is no promisor), so a try may take minutes.
. "$here/fork-git-retry.sh"
GIT_RETRY_TRY=300 GIT_RETRY_TOTAL=360
fork_channel_init || fail "FORK_FOLLOW_CHANNEL is '$FORK_FOLLOW_CHANNEL'; it must be nightly or stable. Nothing was planned."

# Read-only fetches into refs this run alone uses: upstream's tags and default branch, and this
# fork's tags (its releases). Pruned, so a tag deleted since an earlier fetch here is gone too.
git_retry fetch --quiet --prune --no-tags "$upstream_url" "+refs/tags/v*:refs/upstream-tags/v*" "+HEAD:refs/upstream-head" \
  > "$logs/fetch.log" 2>&1 \
  || fail "Could not fetch the tags and default branch of $UPSTREAM ($upstream_url):" "$(quoted "$(tail -n 20 "$logs/fetch.log")")"
git_retry fetch --quiet --prune --no-tags "$ORIGIN" "+refs/tags/v*:refs/fork-tags/v*" > "$logs/fetch.log" 2>&1 \
  || fail "Could not fetch the tags of this fork ($ORIGIN):" "$(quoted "$(tail -n 20 "$logs/fetch.log")")"

# Newest first by version (fork-channel.sh), not by name or by when a tag was made.
upstream_tags="$(git for-each-ref --format='%(refname:strip=2)' refs/upstream-tags | { grep -E "$channel_re" || true; } | newest_first)"
fork_tags="$(git for-each-ref --format='%(refname:strip=2)' refs/fork-tags | { grep -E "$fork_re" || true; } | newest_first)"
target_tag="$(sed -n 1p <<< "$upstream_tags")"
[[ -n "$target_tag" ]] || fail "$UPSTREAM has no $channel release tag ($channel_form)."
up() { git rev-parse "refs/upstream-tags/$1^{commit}"; }

# find_base COMMIT: where COMMIT sits on upstream. Sets base_tag and base, the newest upstream tag of
# the channel it contains and that tag's commit. Nightly: or a later commit of upstream's default
# branch that no nightly tag marks; base is then that commit, base_tag its short hash and untagged 1,
# and only a rebase can move the series onto a tag.
find_base() {
  local tag fork_point
  base_tag="" base="" untagged=""
  for tag in $upstream_tags; do
    if git merge-base --is-ancestor "$(up "$tag")" "$1"; then
      base_tag="$tag"
      base="$(up "$tag")"
      break
    fi
  done
  if [[ "$channel" == nightly ]] && fork_point="$(git merge-base "$1" refs/upstream-head)" \
    && [[ "$fork_point" != "$base" ]] \
    && { [[ -z "$base_tag" ]] || git merge-base --is-ancestor "$base" "$fork_point"; }; then
    untagged=1
    base="$fork_point"
    base_tag="${base:0:12}"
  fi
  [[ -n "$base_tag" ]] || fail "The series ($(git rev-parse "$1")) contains no $channel $UPSTREAM tag."
}

as_fork() { git -c user.name=t3code-fork -c user.email=noreply@users.noreply.github.com "$@"; }

# The workflow checks out with --filter=blob:none, so git fetches a missing blob from the promisor
# remote when it first reads it. While applying a pick, git 2.56 (the ubuntu-26.04 runners) asked
# that remote in one batch for the blob the pick itself had just merged; no server has it, so the
# fetch failed ("not our ref") and the pick stopped with a git error, not a conflict (#475). Before
# a rebase or a pick, fetch in one batch every blob it reads: each patch's two sides, the series'
# own, and both sides of every file upstream changed. It then has nothing to fetch. A blob already
# here is not asked for. The upstream fetch above sends every blob of the target except those the
# base's history already has (a file upstream brought back to an earlier content), so whatever is
# asked for is in the series or the base's history, which the remote has; a gitlink never is.
# git_promisor, git_raw_blobs and git_fetch_blobs: fork-git-retry.sh.
promisor_remote() { promisor="$(git_promisor)"; } # sets promisor; fails in a full clone, which has every blob
fetch_blobs() { # fetch_blobs WHO_READS OUTCOME: fetches the blobs $logs/prefetch.read names that are not here yet
  git_fetch_blobs "$logs/prefetch.read" "$logs/prefetch.ids" > "$logs/prefetch.log" 2>&1 \
    || fail "Could not fetch the $(wc -l < "$logs/prefetch.ids") files $1 from $promisor (this checkout has no file contents of its own):" \
      "$(quoted "$(tail -n 20 "$logs/prefetch.log")")" "" "$2"
}

# net_merge BASE OURS THEIRS: merges THEIRS' change since BASE into OURS in one merge, outside the
# checkout. Sets net_tree, the result (empty when git failed), and net_conflicts, the files it leaves
# conflicted.
net_merge() {
  local status=0 out
  net_tree=""
  net_conflicts=()
  git merge-tree --write-tree -z --name-only --no-messages --merge-base="$1" "$2" "$3" \
    > "$logs/net-merge.out" 2> "$logs/net-merge.log" || status=$?
  ((status <= 1)) || return 0
  mapfile -d '' -t out < "$logs/net-merge.out"
  if [[ "${out[0]:-}" =~ ^[0-9a-f]{40,64}$ ]]; then
    net_tree="${out[0]}"
    net_conflicts=("${out[@]:1}")
  fi
}
# files_to_resolve INTRO FILES: sets resolve_lines, the part of a conflict report that names every
# file to resolve (FILES, one per line). Its last line is the key fork-follow-report.sh tells one set
# of conflicts from another by.
files_to_resolve() {
  local all
  all="$(LC_ALL=C sort -u <<< "$2")"
  resolve_lines=("$1 $(wc -l <<< "$all" | tr -d ' ')):" \
    "$(quoted "$all")" "" "<!-- fork-follow-conflicts: $(git hash-object --stdin <<< "$all") -->")
}

# --- a prepared series (SERIES_REF) ---------------------------------------------------------------
# own_log COMMIT OTHER...: the fork's own commits COMMIT has and no OTHER has, oldest first, as
# "<commit><tab><author date, author, subject>".
own_log() {
  git log --reverse --topo-order --format='%H%x09%at%x09%an%x09%ae%x09%s' "$1" --not "${@:2}" refs/upstream-head --glob='refs/upstream-tags/*'
}
# unmatched HAVE WANT: the commits of the own_log file WANT that no line of HAVE matches by author,
# author date and subject. Counted, not only looked up: a change reverted and then picked again
# keeps its author, date and subject, and the later copy is still missing when HAVE has only the first.
unmatched() {
  awk '{ key = substr($0, index($0, "\t") + 1) }
    FILENAME == ARGV[1] { have[key]++; next }
    have[key] > 0 { have[key]--; next }
    { print substr($0, 1, index($0, "\t") - 1) }' "$1" "$2"
}
# missing_commits: the series' commits the prepared branch lacks, oldest first: those up to $synced
# (the series commit the approval says the branch was brought up to date with) that it has no match
# for, then every one after $synced. A commit after it may match one of the branch by its key and
# still differ: amended before a rebase merge, after the branch picked the first version. Added, it
# conflicts or brings the difference in; matched, it would be lost without a word.
# Also writes $logs/extra: the branch's own commits that match none of the series, what the landing
# brings beyond the series (for the run's summary).
missing_commits() {
  own_log "$prepared" "$main_head" > "$logs/prepared.own"
  own_log "$synced" "$prepared" > "$logs/series.own"
  own_log "$main_head" "$synced" "$prepared" > "$logs/series.after"
  { unmatched "$logs/prepared.own" "$logs/series.own"; cut -f1 "$logs/series.after"; } > "$logs/missing"
  own_log "$main_head" "$prepared" > "$logs/series.all"
  unmatched "$logs/series.all" "$logs/prepared.own" > "$logs/extra"
}
# take_prepared: checks out the prepared series with the commits it lacks on top. All of them are
# merged outside the checkout first, so a conflict is reported with every file and changes nothing.
take_prepared() {
  local commit merges tip="$prepared" picks=() conflicts="" first=""
  merges="$(git rev-list --merges "$main_head" --not "$prepared" refs/upstream-head --glob='refs/upstream-tags/*')"
  [[ -z "$merges" ]] || fail "The series has merge commits that the prepared series $SERIES_REF lacks:" \
    "$(quoted "$(git log --no-walk --format='%h %s' $merges)")" "" \
    "A change made in a merge itself cannot be brought over, so nothing was moved. Merge fork pull requests only with squash or rebase."
  missing_commits
  if [[ -s "$logs/missing" ]] && promisor_remote; then
    {
      git log --raw --no-renames --no-abbrev --format= "$(sed -n 1p "$logs/missing")^..$main_head" | git_raw_blobs
      git diff-tree -r --no-renames "$main_head" "$prepared" | git_raw_blobs
    } > "$logs/prefetch.read"
    fetch_blobs "bringing $SERIES_REF up to date reads" "Nothing was moved."
  fi
  while IFS= read -r commit; do
    net_merge "$commit^" "$tip" "$commit"
    [[ -n "$net_tree" ]] || fail "Git could not merge $(git log -1 --format='%h %s' "$commit") onto the prepared series $SERIES_REF:" \
      "$(quoted "$(tail -n 20 "$logs/net-merge.log")")" "" "Nothing was moved."
    if ((${#net_conflicts[@]})); then
      conflicts+="$(printf '%s\n' "${net_conflicts[@]}")"$'\n'
      [[ -n "$first" ]] || first="$(git log -1 --format='%h %s' "$commit")"
    elif [[ "$net_tree" == "$(git rev-parse "$tip^{tree}")" ]]; then
      landed_summary+=("- already has the change of $(git log -1 --format='%h %s' "$commit")")
      continue
    fi
    picks+=("$commit")
    landed_summary+=("- added $(git log -1 --format='%h %s' "$commit")")
    # After a conflict too: the later ones are judged with this change in place.
    tip="$(as_fork commit-tree -p "$tip" -m "fork-follow: merged outside the checkout" "$net_tree")"
  done < "$logs/missing"
  if [[ -n "$conflicts" ]]; then
    local next_head="Then approve the new head with the series commit it is now up to date with ($approval_file, by a pull request), and start the follow workflow with it again:"
    [[ -z "$branch_wide" ]] || next_head="Push them as plain commits on top (no rebase, no merge): the approval of ${approved_head:0:12} (branch=$SERIES_REF) covers the new head, so start the follow workflow with it again, no new approval:"
    files_to_resolve "Conflicting files (all files to resolve;" "${conflicts%$'\n'}"
    fail "Bringing the prepared series $SERIES_REF up to date with the series stopped at: $first" "" \
      "${resolve_lines[@]}" "" \
      "Nothing was moved. The branch lacks these commits of the series, oldest first:" \
      "$(quoted "$(git log --no-walk=unsorted --format='%h %s' "${picks[@]}")")" "" \
      "On the branch, \`git cherry-pick\` each one, resolve, run the tests and push the branch. Keep each commit's author, date and subject (a cherry-pick does): they are how this plan sees that the branch has it." \
      "For a commit the branch leaves out on purpose, add \`git commit --allow-empty -C <commit>\`. $next_head" \
      "\`gh workflow run fork-follow.yml --repo $REPOSITORY -f series_ref=$SERIES_REF -f series_sha=<the new head>\`"
  fi
  # The checks of the series, not the branch's copies of them (fork-follow.sh's header).
  rm -rf "$logs/series-scripts"
  mkdir "$logs/series-scripts"
  cp -R "$here/." .github/scripts/. "$logs/series-scripts/"
  here="$logs/series-scripts" tools="$logs/series-scripts"
  return_to="$main_head"
  # Through git_retry: the checkout fetches the files the prefetch above did not (all of them when nothing was missing),
  # as many as a whole tree's checkout, so with its longer tries.
  GIT_RETRY_TRY=300 GIT_RETRY_TOTAL=600 git_retry checkout -q --detach "$prepared" > "$logs/prepared.log" 2>&1 \
    || fail "Could not check out the prepared series $SERIES_REF:" "$(quoted "$(tail -n 20 "$logs/prepared.log")")" "" "Nothing was moved."
  if ((${#picks[@]})); then
    as_fork cherry-pick --allow-empty "${picks[@]}" > "$logs/prepared.log" 2>&1 \
      && [[ "$(git rev-parse 'HEAD^{tree}')" == "$(git rev-parse "$tip^{tree}")" ]] \
      || fail "The commits of the series merge onto the prepared series $SERIES_REF, but picking them gave another result. Git said:" \
        "$(quoted "$(tail -n 20 "$logs/prepared.log")")" "" "Nothing was moved."
  fi
  head="$(git rev-parse HEAD)"
}
# have_run_sha: this run's commit is here (fetched if the checkout lacks it: a re-run, or main moved).
have_run_sha() {
  git cat-file -e "$run_sha^{commit}" 2> /dev/null && return 0
  git_retry fetch --quiet --no-tags "$ORIGIN" "$run_sha" > "$logs/fetch.log" 2>&1 \
    || fail "This run's commit $run_sha is not in the fork, so the plan cannot read its release workflows or its approvals." \
      "Start a new run (\`gh workflow run fork-follow.yml --repo $REPOSITORY\`) instead of re-running this one."
}
# approved_series: fails unless the approval list names the prepared head, with the same series commit,
# both at this run's commit and at the series head this plan read (main_head, the commit it would
# move); sets synced, that series commit. A re-run, or a run queued before a change, keeps its old
# commit: the series head is read fresh, so an approval withdrawn or changed there since stops it.
# The list is reviewed: it reaches the series branch by a merged pull request (the fork's rule, kept
# by the merge queue; the branch's ruleset does not require one), and the run's commit is the series
# branch's (the Environment that holds the push token deploys to that branch only). Lines:
# "<prepared head> <series commit it is up to date with> <note>"; '#' starts a comment. A line that
# is not of that form, or two lines that name the head with different series commits, stop the plan.
# A line whose note starts with "branch=<series_ref>" approves that branch from its head on: a later
# head of the branch rides on it (fix commits pushed on top, so no new approval round per fix). The
# upstream code stays the approved head's: the ride must descend from it without a merge, and a
# landed head (in the series) approves nothing more. The riding commits are listed in the summary.
approval_file=.github/fork-follow-approved.txt
# approval_at COMMIT WHERE: sets approved to "<approved head> <series commit>" from $approval_file at
# COMMIT: the line naming the prepared head, else the nearest unlanded branch= line of SERIES_REF
# whose head the prepared one descends from ("" when none). WHERE names the commit, for the reports.
approved=""
approval_at() {
  local list bad head commit count nearest=""
  list="$(git show "$1:$approval_file" 2> /dev/null)" || list=""
  bad="$(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' <<< "$list" | grep -vE '^[0-9a-f]{40}[[:space:]]+[0-9a-f]{40}([[:space:]]|$)' || true)"
  [[ -z "$bad" ]] || fail "$approval_file (at $2 ${1:0:12}) has lines that are not \"<prepared head> <series commit> <note>\" (two full commit ids):" \
    "$(quoted "$bad")" "" "It cannot be read, so the prepared series $SERIES_REF was not approved. Nothing was moved."
  approved="$(sed 's/#.*//' <<< "$list" | awk -v s="$prepared" '$1 == s { print $1, $2 }' | sort -u)"
  if [[ -z "$approved" ]]; then
    while read -r head commit; do
      git merge-base --is-ancestor "$head" "$prepared" 2> /dev/null || continue
      ! git merge-base --is-ancestor "$head" "$main_head" 2> /dev/null || continue
      count="$(git rev-list --count "$head..$prepared")"
      if [[ -z "$nearest" ]] || ((count < nearest)); then
        nearest="$count" approved="$head $commit"
      elif ((count == nearest)); then
        approved+=$'\n'"$head $commit"
      fi
    done < <(sed 's/#.*//' <<< "$list" | awk -v b="branch=$SERIES_REF" '$3 == b { print $1, $2 }' | sort -u)
  fi
  [[ "$approved" != *$'\n'* ]] || fail "$approval_file (at $2 ${1:0:12}) approves the prepared series $SERIES_REF (${prepared:0:12}) on more than one line, with different series commits:" \
    "$(quoted "$approved")" "" "Which one the review approved cannot be told, so nothing was moved. Keep one line for it (by a pull request), then start the follow workflow again."
}
approved_head="" branch_wide=""
approved_series() {
  local at_run merges
  have_run_sha
  approval_at "$run_sha" "this run's commit"
  at_run="$approved"
  [[ -n "$at_run" ]] || fail "No review approved the prepared series $SERIES_REF at ${prepared:0:12}: $approval_file at this run's commit (${run_sha:0:12}) does not name it." \
    "A prepared series lands only once a review has read it. Add the line \`$prepared <series commit the branch is up to date with> branch=$SERIES_REF <note>\` to $approval_file by a pull request" \
    "(\`branch=\` lets later fix commits pushed on top of that head land without another approval);" \
    "once it has merged, start the follow workflow again with the same series_ref and series_sha. Nothing was moved."
  approval_at "$main_head" "the series head"
  [[ -n "$approved" ]] || fail "The approval of the prepared series $SERIES_REF (${prepared:0:12}) was withdrawn: $approval_file names it at this run's commit (${run_sha:0:12}), but not at the series head (${main_head:0:12}), which this run would move." \
    "A re-run, or a run queued before that change, keeps its own older commit; the series head decides. Nothing was moved." \
    "If the branch should still land, approve it again by a pull request; once that has merged, start a new run (not a re-run):" \
    "\`gh workflow run fork-follow.yml --repo $REPOSITORY -f series_ref=$SERIES_REF -f series_sha=$prepared\`"
  [[ "$approved" == "$at_run" ]] || fail "The approval of the prepared series $SERIES_REF (${prepared:0:12}) changed: at this run's commit (${run_sha:0:12}) it is \"$at_run\" (approved head, series commit), at the series head (${main_head:0:12}) \"$approved\"." \
    "A re-run, or a run queued before that change, keeps its own older commit; the series head decides. Nothing was moved. Start a new run (not a re-run), which reads both at the series head:" \
    "\`gh workflow run fork-follow.yml --repo $REPOSITORY -f series_ref=$SERIES_REF -f series_sha=$prepared\`"
  approved_head="${at_run%% *}" synced="${at_run#* }"
  branch_wide="$(git show "$main_head:$approval_file" | sed 's/#.*//' | awk -v h="$approved_head" -v b="branch=$SERIES_REF" '$1 == h && $3 == b { print 1; exit }')"
  merges="$(git rev-list --merges "$approved_head..$prepared")"
  [[ -z "$merges" ]] || fail "The prepared series $SERIES_REF (${prepared:0:12}) rides on the approval of its head ${approved_head:0:12} (branch=$SERIES_REF), but adds merge commits on top of it:" \
    "$(quoted "$(git log --no-walk --format='%h %s' $merges)")" "" \
    "A merge can bring in upstream code the approval did not cover, so nothing was moved. Push fixes as plain commits on top of the approved head, or approve the new head by a pull request."
  git cat-file -e "$synced^{commit}" 2> /dev/null && git merge-base --is-ancestor "$synced" "$main_head" \
    || fail "The approval of the prepared series $SERIES_REF (${prepared:0:12}) says it is up to date with the series at ${synced:0:12}, which the series (at ${main_head:0:12}) does not contain." \
      "The series was rewritten since, or the line names a wrong commit. Bring the branch up to date with the series again and approve its new head. Nothing was moved."
}
tools=.github/scripts
landing="" # whether the candidate is a prepared series
landed_summary=()
# series_sha alone names no branch: an ordinary run in its place could release, so refuse it.
[[ -n "${SERIES_REF:-}" || -z "${SERIES_SHA:-}" ]] \
  || fail "series_sha is given without series_ref, so there is no prepared series to land: '$SERIES_SHA'. Nothing was planned." \
    "Start the follow workflow with both: \`gh workflow run fork-follow.yml --repo $REPOSITORY -f series_ref=<branch> -f series_sha=$SERIES_SHA\`."
if [[ -n "${SERIES_REF:-}" ]]; then
  git check-ref-format "refs/heads/$SERIES_REF" \
    || fail "series_ref is not a branch name, so there is no prepared series to land: '$SERIES_REF'. Nothing was planned."
  [[ "${SERIES_SHA:-}" =~ ^[0-9a-f]{40}$ ]] \
    || fail "series_sha must be the approved head of $SERIES_REF, a full commit id (40 hex digits), not '${SERIES_SHA:-}'. Nothing was planned."
  # refs/heads only: a tag, a commit id or a pull request's head is never landed.
  git_retry fetch --quiet --no-tags "$ORIGIN" "+refs/heads/$SERIES_REF:refs/fork-follow-prepared" > "$logs/fetch.log" 2>&1 \
    || fail "Could not fetch the prepared series, the branch $SERIES_REF of this fork:" "$(quoted "$(tail -n 20 "$logs/fetch.log")")" "" \
      "Nothing was moved. If it landed earlier and the branch was deleted, start the follow workflow without series_ref."
  prepared="$(git rev-parse "refs/fork-follow-prepared^{commit}")"
  [[ "$prepared" == "$SERIES_SHA" ]] \
    || fail "The prepared series $SERIES_REF is at ${prepared:0:12}, not at series_sha ${SERIES_SHA:0:12}: it moved after it was approved, or series_sha names another commit." \
      "Nothing was moved. Approve the head the branch has now, then start the follow workflow with it as series_sha."
  if git merge-base --is-ancestor "$prepared" "$main_head"; then
    echo "The series already contains the prepared series $SERIES_REF (${prepared:0:12}): nothing to land, so this run follows upstream as usual." >&2
  else
    approved_series
    find_base "$main_head"
    main_base="$base" main_base_tag="$base_tag"
    landing=1
    take_prepared
  fi
fi

# The newest fork release in the series' history names the upstream tag the series was built on.
# If upstream deleted or moved that tag, the base found below would be an older tag (or upstream's
# rewritten commits would count as the fork's own), so stop and name the tag instead.
last_release=""
for tag in $fork_tags; do
  if git merge-base --is-ancestor "refs/fork-tags/$tag^{commit}" HEAD; then
    last_release="$tag"
    break
  fi
done
if [[ -n "$last_release" ]]; then
  built_on="${last_release%[-.]fork.*}"
  if ! git rev-parse --quiet --verify "refs/upstream-tags/$built_on^{commit}" > /dev/null; then
    fail "$UPSTREAM no longer has the tag $built_on, which the series was built on (fork release $last_release is in its history)." \
      "Upstream deleted or renamed that release. Decide by hand which upstream release the series should sit on; the series was left as it is."
  fi
  if ! git merge-base --is-ancestor "$(up "$built_on")" HEAD; then
    fail "$UPSTREAM moved the tag $built_on, which the series was built on (fork release $last_release is in its history), to a commit the series does not contain." \
      "Decide by hand whether to rebase onto the moved tag; the series was left as it is."
  fi
fi

find_base HEAD
if [[ -n "$landing" ]]; then
  [[ -z "$untagged" ]] || fail "The prepared series $SERIES_REF sits on $UPSTREAM commit $base_tag, which no nightly tag marks, so no release could name it." \
    "Rebase the branch onto a nightly tag and start the follow workflow with it again. Nothing was moved."
  if [[ "$base" != "$main_base" ]] && git merge-base --is-ancestor "$base" "$main_base"; then
    fail "The prepared series $SERIES_REF sits on $base_tag, older than $main_base_tag, which the series is on already." \
      "Landing it would take the fork back to older upstream code, so nothing was moved. Rebase the branch onto $main_base_tag or newer, or start the follow workflow without series_ref."
  fi
  target_tag="$base_tag" # it lands where it was prepared
fi

# Every commit between that tag and the series head must be the fork's own. Upstream commits there
# mean the branch is not a patch series (for example it still equals upstream's default branch).
series_count="$(git rev-list --count "$base..HEAD")"
own_count="$(git rev-list --count "$base..HEAD" --not refs/upstream-head)"
if [[ "$series_count" != "$own_count" ]]; then
  fail "The series holds $((series_count - own_count)) upstream commits after $base_tag." \
    "Reset it to $base_tag plus the fork's own commits. The series was left as it is."
fi

# A rebase flattens merge commits, and a change made in a merge itself (a conflict resolved in the
# merge, an edited merge) would be lost without a trace. The series must be plain commits.
merges="$(git rev-list --merges "$base..HEAD")"
if [[ -n "$merges" ]]; then
  fail "The series holds merge commits after $base_tag:" \
    "$(git log --no-walk --format='- %h %s' $merges)" "" \
    "A rebase would flatten them and drop any change made in the merge itself, so the series was left as it is." \
    "Rebuild it as plain commits: check that \`git show --remerge-diff <merge>\` prints no change for each merge (or keep that change as its own commit)," \
    "run \`git rebase --onto $base_tag $base_tag <series branch>\` and force-push it. Merge fork pull requests only with squash or rebase."
fi

# The schema check exits 1 both when it refuses and when node crashes; only a refusal prints this.
schema_refusal="Fork changes must not change the database schema"
schema_check() { # schema_check BASE WHAT: fails with the check's output, a refusal or a crash
  local status=0
  node "$tools/fork-schema-check.cjs" "$1" HEAD > "$logs/schema-check.log" 2>&1 || status=$?
  ((status != 0)) || return 0
  if ((status == 1)) && grep -qF "$schema_refusal" "$logs/schema-check.log"; then
    fail "$2 changes the database schema:" "$(quoted "$(cat "$logs/schema-check.log")")"
  fi
  fail "The schema check crashed (exit $status), so it did not say whether the series touches the database schema:" \
    "$(quoted "$(tail -n 20 "$logs/schema-check.log")")" "" "The series was left as it is."
}
schema_check "$base" "The series"

# Fork lines in upstream files (the seam list: .github/fork-seams.json and its entry files under
# docs/fork/seams/): only the pinned seams, so every fork setting stays in the fork's own files.
# Exit 1 is a refusal; anything else is a crash. BASE is an upstream commit, which --from-upstream
# says (the series' own list judges it, even when upstream is a fork with a list of its own). After
# a rebase (--after-rebase), a "pending" ceiling or "lost" count above the file's lines is only a
# note: upstream taking a fork line drops it in the rebase, and the next run (from the new base)
# would refuse it. So the series gets a commit that lowers each one (#325), and excludes in
# "forkFiles" each upstream file a pull request's run would take for the fork's own (#432); a count
# that rose is still refused, as raising one is the owner's review.
seam_refusal="Fork changes to upstream files must stay within the seam lines"
# What a lowering commit changed, for the run's summary: written only once the plan has finished,
# as a later check can still stop it and then nothing is pushed.
lowered_summary=()
seam_run() { # seam_run BASE [--after-rebase]: the check's exit status; its output in seam-check.log
  local status=0 lower=()
  rm -f "$logs/seam-lowered.json"
  [[ -z "${2:-}" ]] || lower=("$2" --lowered-list "$logs/seam-lowered.json")
  node "$tools/fork-seam-check.cjs" --from-upstream ${lower[@]+"${lower[@]}"} "$1" HEAD > "$logs/seam-check.log" 2>&1 || status=$?
  return "$status"
}
seam_check() { # seam_check BASE WHAT [--after-rebase]
  local status=0
  seam_run "$1" ${3:+"$3"} || status=$?
  if ((status == 0)) && [[ -f "$logs/seam-lowered.json" ]]; then
    local lowered
    lowered="$(grep '^Lowered: ' "$logs/seam-check.log" | sed 's/^Lowered: /- /')"
    # Into the series' own list files: .github/fork-seams.json and one entry file per upstream file
    # (docs/fork/seams/), only those that change.
    local written status_write=0
    written="$(node "$tools/fork-seam-check.cjs" --write-list "$logs/seam-lowered.json")" || status_write=$?
    if ((status_write != 0)) || [[ -z "$written" ]]; then
      local why="exit $status_write"
      ((status_write != 0)) || why="it wrote no file"
      fail "$2 needed a lower seam list, and the seam check could not write it into the checkout ($why):" \
        "$(quoted "$lowered")" "" "The series was left as it is."
    fi
    local written_files
    mapfile -t written_files <<< "$written"
    git add -A -- "${written_files[@]}"
    as_fork commit -q -m "fork seams: lower counts after the rebase onto $target_tag" -m "$lowered"
    printf '%s\n' "$2 lowered the seam list in a commit of its own (${written_files[*]}):" "$lowered" >&2
    lowered_summary=("### Seam list lowered: $2" "" "$lowered" "" \
      "Committed on top of the rebased series (the candidate); the fork lines or upstream lines these counted are gone, and each excluded file is upstream's." "")
    # The lowered list is judged again: it must pass and lower nothing more.
    status=0
    seam_run "$1" ${3:+"$3"} || status=$?
    if ((status == 0)) && [[ -f "$logs/seam-lowered.json" ]]; then
      fail "$2 needed a lower seam list, and the list fork-follow lowered still lowers again, so the run stopped:" \
        "$(quoted "$lowered")" "" "The check of the lowered list said:" \
        "$(quoted "$(cat "$logs/seam-check.log")")" "" "The lowering commit was made in this run's checkout only; the series was left as it is."
    fi
  fi
  if ((status == 0)); then
    local notes
    notes="$(grep '^Note: ' "$logs/seam-check.log" || true)"
    [[ -n "$notes" ]] || return 0
    printf '%s\n' "$notes" >&2
    # The log is seen only when the plan fails: the notes go to the run's summary too.
    if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
      printf '%s\n' "### Seam check notes: $2" "" "$(sed 's/^Note: /- /' <<< "$notes")" "" \
        "A ceiling or count still named here (one fork-follow could not lower) is refused by the next run; fix it with a pull request to main (docs/fork/updates.md)." \
        "" >> "$GITHUB_STEP_SUMMARY"
    fi
    return 0
  fi
  if ((status == 1)) && grep -qF "$seam_refusal" "$logs/seam-check.log"; then
    fail "$2 does not fit the seam list (.github/fork-seams.json and docs/fork/seams/):" "$(quoted "$(cat "$logs/seam-check.log")")" "" \
      "The series was left as it is."
  fi
  fail "The seam check crashed (exit $status), so it did not say whether the series stays within the seams:" \
    "$(quoted "$(tail -n 20 "$logs/seam-check.log")")" "" "The series was left as it is."
}
# The sweep (fork-workflows.sh) takes every .github/workflows/fork-*.y[a]ml as the fork's own, even
# one the series does not have yet, and never disables it. A file of that name that the upstream
# release has and the candidate keeps would stay enabled, so the plan refuses it.
fork_named() { # fork_named COMMIT: its .github/workflows/fork-*.y[a]ml files, one per line
  git -c core.quotepath=off ls-tree -r -z --name-only "$1" -- .github/workflows \
    | tr '\0' '\n' | { grep -E '^\.github/workflows/fork-[^/]*\.ya?ml$' || true; }
}
refuse_upstream_fork_named() { # refuse_upstream_fork_named UPSTREAM_COMMIT TAG CANDIDATE
  local named
  named="$(comm -12 <(fork_named "$1" | sort) <(fork_named "$3" | sort))"
  [[ -z "$named" ]] || fail "$UPSTREAM $2 has workflow files named like the fork's own (fork-*.yml), and the candidate keeps them:" \
    "$(quoted "$named")" "" \
    "The workflow sweep never disables a fork-* workflow, so they would run in the fork. The series was left as it is." \
    "Add a fork patch that deletes them (or rename the fork's rule in fork-workflows.sh and fork-follow.sh), then start the follow workflow again."
}

# Before the seam check, which also refuses an upstream file named like the fork's, so the report
# says what to do about a workflow (as after a rebase, below).
refuse_upstream_fork_named "$base" "$base_tag" "$head"
if [[ -n "$landing" ]]; then
  # Rebased, only not by this run: it gets the same lowering commit a rebase here would.
  seam_check "$base" "The prepared series $SERIES_REF" --after-rebase
  head="$(git rev-parse HEAD)"
else
  seam_check "$base" "The series"
fi

# The upstream workflow files the fork deletes, from the series head. Fail closed: without a
# readable list the plan cannot keep them deleted, so it stops instead of shipping them.
removed_file=.github/fork-removed-workflows.txt
removed_re='^\.github/workflows/[^/,[:space:]]+\.ya?ml$'
git cat-file -e "$head:$removed_file" 2> /dev/null \
  || fail "The series has no $removed_file, the list of upstream workflow files the fork deletes." \
    "Without it the plan cannot keep them deleted, so it stopped; the series was left as it is." \
    "Restore the file with a fork patch (an empty list holds only comment lines)."
removed=()
while IFS= read -r line || [[ -n "$line" ]]; do
  line="${line%$'\r'}"
  [[ "$line" =~ ^[[:space:]]*(#.*)?$ ]] && continue
  if [[ ! "$line" =~ $removed_re || "$line" =~ ^\.github/workflows/fork- ]]; then
    fail "$removed_file has a line that is not an upstream workflow path (.github/workflows/<name>.yml, not fork-*):" \
      "\`$line\`" "The series was left as it is. Fix the line with a fork patch."
  fi
  removed+=("$line")
done < <(git show "$head:$removed_file")
is_removed() { local p; for p in "${removed[@]}"; do [[ "$p" != "$1" ]] || return 0; done; return 1; }
present_removed() { # present_removed COMMIT: the listed files COMMIT has, one per line
  local p
  for p in "${removed[@]}"; do
    git cat-file -e "$1:$p" 2> /dev/null && printf '%s\n' "$p"
  done
  return 0
}

# Events someone outside the fork can start a workflow with. GitHub runs such a workflow before
# the sweep can see and disable it, so a new one must not reach the series. Directly: an outside
# pull request (pull_request_target, main's copy), a review or a review comment on a pull request
# from a fork/* branch (pull_request_review, pull_request_review_comment: that branch's copy, with
# the repository's token), an issue or a comment (issues, issue_comment), a discussion
# (discussion, discussion_comment), a star (watch), a fork, a wiki edit if the wiki is open
# (gollum). Indirectly: a workflow of a given name that an outside pull request can add
# (workflow_run), and the checks, commit statuses and deployments that apps post on an outside
# pull request's commits (check_run, check_suite, status, deployment_status). pull_request from
# another fork gets a read-only token and no secrets, so the sweep is enough for it. The rest need
# write access or more.
outside_events='^(pull_request_target|pull_request_review|pull_request_review_comment|issues|issue_comment|discussion|discussion_comment|watch|fork|gollum|workflow_run|check_run|check_suite|status|deployment_status)$'
refuse_outside_workflows() { # refuse_outside_workflows UPSTREAM_BASE UPSTREAM_TARGET TAG CANDIDATE
  local path list=() found=() events status
  workflow_paths A "$1" "$2"
  IFS=, read -r -a list <<< "$paths"
  for path in "${list[@]}"; do
    [[ "$path" == *.yml || "$path" == *.yaml ]] || continue
    git cat-file -e "$4:$path" 2> /dev/null || continue
    git show "$4:$path" > "$logs/workflow.yml"
    status=0
    events="$(node "$here/fork-workflow-triggers.cjs" "$logs/workflow.yml" 2> "$logs/triggers.log")" || status=$?
    if ((status != 0)); then
      found+=("$path: its triggers could not be read ($(tr '\n' ' ' < "$logs/triggers.log"| sed 's/ *$//'))")
    elif grep -qE "$outside_events" <<< "$events" || grep -qwE 'pull_request_target|workflow_run' "$logs/workflow.yml"; then
      found+=("$path: on $(paste -sd ',' <<< "$events" | sed 's/,/, /g')")
    fi
  done
  ((${#found[@]} == 0)) || fail "$UPSTREAM $3 adds workflow files that someone outside the fork can start, or whose triggers could not be read:" \
    "$(quoted "${found[@]}")" "" \
    "The workflow sweep cannot stop the first run of such a file, so the series was left as it is." \
    "Add each one to $removed_file with a fork patch (the next follow then deletes it) and start the follow workflow again;" \
    "or, to keep one, rebase onto $3 on a branch of its own, change the file's triggers there and land that branch (series_ref, see fork-follow.yml)."
}

# The newest fork release of a tag (<tag>-fork.N or <tag>.fork.N): "<tag> <commit>", or nothing.
latest_release() {
  local last sep=-
  [[ "$(fork_sep "$1")" != . ]] || sep='\.'
  last="$(grep -E "^${1//./\\.}${sep}fork\.[0-9]+$" <<< "$fork_tags" | head -n1 || true)"
  [[ -z "$last" ]] || echo "$last $(git rev-parse "refs/fork-tags/$last^{commit}")"
}

# Workflow paths, read NUL-separated with core.quotepath=off, so a name with non-ASCII bytes, a
# quote or a backslash comes out as GitHub lists it. The lists are ','-joined, so a name with a ','
# or a newline cannot be named and the plan refuses it. These run in the plan's own shell (no
# command substitution), so a refusal stops the plan.
workflow_paths() { # workflow_paths FILTER FROM TO: sets paths, the ','-joined files FROM..TO shows as FILTER
  local path
  paths=""
  git -c core.quotepath=off diff -z --no-renames --name-only --diff-filter="$1" "$2" "$3" -- .github/workflows \
    > "$logs/paths" || fail "Could not list the workflow files that differ between ${2:0:12} and ${3:0:12}."
  while IFS= read -r -d '' path; do
    if [[ "$path" == *[,$'\n']* ]]; then
      fail "A workflow file between ${2:0:12} and ${3:0:12} has a ',' or a newline in its name, so it cannot be named to the workflow sweep:" \
        "$(quoted "$path")" "" "The series was left as it is. Rename or delete it with a fork patch."
    fi
    paths+="${paths:+,}$path"
  done < "$logs/paths"
}
own_workflows() { # own_workflows UPSTREAM_COMMIT TIP: sets own_list, the workflow files the series adds
  workflow_paths A "$1" "$2"
  own_list="$paths"
}
new_workflows() { # new_workflows FROM TO: sets new_list, the upstream workflow files added or changed
  local path list=()
  workflow_paths AM "$1" "$2" # a rename counts as new
  IFS=, read -r -a list <<< "$paths"
  new_list=""
  for path in "${list[@]}"; do
    [[ "$path" != *.yml && "$path" != *.yaml ]] || new_list+="${new_list:+,}$path"
  done
}

# The release job runs the reusable workflows of this run's commit (RUN_SHA), not the candidate's.
# They differ after upstream changed them, and on a re-run (or a queued run) of a run whose commit
# is older than the series. Building then would mix two versions of the release steps.
have_run_sha
called() { # the release workflow and every local workflow it calls, at commit $1, one per line
  local queue=(.github/workflows/fork-release.yml) seen="" file used
  while ((${#queue[@]})); do
    file="${queue[0]}"
    queue=("${queue[@]:1}")
    grep -qxF -- "$file" <<< "$seen" && continue
    seen+="$file"$'\n'
    while read -r used; do
      [[ -z "$used" ]] || queue+=("$used")
    done <<< "$({ git show "$1:$file" 2> /dev/null || true; } \
      | sed -n 's|^[[:space:]-]*uses:[[:space:]]*["'\'']\{0,1\}\./\(\.github/workflows/[^[:space:]@#"'\'']*\).*|\1|p')"
  done
  printf '%s' "$seen"
}
changed_release_workflows() { # lists the release workflow files that differ between RUN_SHA and $1
  local file
  while read -r file; do
    [[ -n "$file" ]] || continue
    if [[ "$(git rev-parse --quiet --verify "$run_sha:$file" || true)" != "$(git rev-parse --quiet --verify "$1:$file" || true)" ]]; then
      printf -- '- %s\n' "$file"
    fi
  done <<< "$(sort -u <<< "$(called "$run_sha")"$'\n'"$(called "$1")")"
}
stage_report() { # stage_report CANDIDATE TAG CHANGED
  # A release publishes only commits on main (fork-release.sh on-main, and the pc-agents kit checks
  # the build attestation's ref), so the candidate is released from main, by this workflow: main is
  # moved to it first, as the advance job does (the old series kept as a tag, the candidate tagged
  # fork-follow/synced/ so main's push run stays off the fleet), then a new run has the
  # candidate's own release workflows and plans "release".
  {
    printf '%s\n' \
      "The release workflows differ between this run's commit (${run_sha:0:12}) and the candidate ${1:0:12} on $2:" \
      "${3%$'\n'}" "" \
      "A run uses the reusable workflows of its own commit, so this run would build the candidate with other release steps than its own; it built nothing." \
      "A release publishes only commits on main, so the candidate is not released from another branch."
    if [[ "$1" == "$main_head" ]]; then
      printf '%s\n' "The series is at the candidate already: start a new run (not a re-run of this one), which has its release workflows:" \
        "\`gh workflow run fork-follow.yml --repo $REPOSITORY\`"
    else
      printf '%s\n' "The candidate is on the branch fork-follow/candidate. Move main to it as this workflow's advance does (the old series kept as a tag), then start a new run: it has the candidate's release workflows, releases it from main and disables the upstream workflows that the push started." \
        "\`git fetch origin fork-follow/candidate main\`" \
        "\`git push origin $main_head:refs/tags/fork-follow/pre-$2-${main_head:0:12}\`" \
        "\`git push origin $1:refs/tags/fork-follow/synced/$1\`" \
        "\`git push --force-with-lease=main:$main_head origin $1:refs/heads/main\`" \
        "\`gh workflow run fork-follow.yml --repo $REPOSITORY\`"
    fi
  } > "$REPORT"
}

# hand_over: decides between rebase, advance and stage for $candidate, which sits on $target_tag
# ($target) while the series sits on $base_tag ($base), and writes the plan.
hand_over() {
  # A published fork release of the target with exactly these files exists (an earlier run published
  # it, then could not move the series): move the series to it rather than build it again. Never for a
  # prepared series: whoever can push the branch can push such a tag too, and the series must not
  # move to their commit untested. It is tested and released again, as the next fork release.
  read -r released_tag released_commit <<< "$(latest_release "$target_tag")" || true
  action=rebase
  if [[ -z "$landing" && -n "${released_commit:-}" ]] \
    && [[ "$(git rev-parse "$released_commit^{tree}")" == "$(git rev-parse "$candidate^{tree}")" ]]; then
    action=advance
    candidate="$released_commit"
  else
    released_tag=""
    changed="$(changed_release_workflows "$candidate")"
    if [[ -n "$changed" ]]; then
      action=stage
      stage_report "$candidate" "$target_tag" "$changed"
    fi
  fi
  own_workflows "$target" "$candidate"
  new_workflows "$base" "$target"
  {
    echo "action=$action"
    echo "base_tag=$target_tag"
    echo "base_commit=$target"
    echo "previous_tag=$base_tag"
    echo "previous_head=$main_head"
    echo "candidate=$candidate"
    echo "released_tag=${released_tag:-}"
    echo "dropped=$dropped"
    [[ -z "$landing" ]] || printf '%s\n' "series_ref=$SERIES_REF" "series_sha=$prepared"
    echo "own_workflows=$own_list"
    echo "new_workflows=$new_list"
  } >> "$OUTPUT"
  # The plan has finished: the lowering commit is in the candidate it hands on.
  if ((${#lowered_summary[@]})) && [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '%s\n' "${lowered_summary[@]}" >> "$GITHUB_STEP_SUMMARY"
  fi
  if [[ -n "$landing" && -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    landing_summary >> "$GITHUB_STEP_SUMMARY"
  fi
}
# landing_summary: what the landing brings, for the run's summary: the approval, the series' commits
# added on top, the branch's commits the series does not have (the review's subject), and the
# branch's changes to the seam list, which the branch's own list judged (a raised count is the
# owner's review).
seam_lists=(.github/fork-seams.json docs/fork/seams)
landing_summary() {
  local seam_diff
  ((${#landed_summary[@]})) || landed_summary=("- it has every commit of the series already")
  printf '%s\n' "### Prepared series $SERIES_REF (${prepared:0:12}), brought up to date" "" \
    "Approved in $approval_file at this run's commit ${run_sha:0:12} and at the series head ${main_head:0:12}, up to date with the series at ${synced:0:12}; every series commit after that one was added, not matched." "" \
    "${landed_summary[@]}" ""
  if [[ "$approved_head" != "$prepared" ]]; then
    printf '%s\n' "#### Commits that ride on the approval of ${approved_head:0:12} (branch=$SERIES_REF)" "" \
      "Pushed on top of the approved head, without a merge, so the upstream code is the approved head's; no review read these before the landing." ""
    quoted "$(git log --reverse --format='%h %an: %s' "$approved_head..$prepared")"
    printf '%s\n' ""
  fi
  printf '%s\n' "#### Commits of the branch that the series does not have"
  if [[ -s "$logs/extra" ]]; then
    quoted "$(git log --no-walk=unsorted --format='%h %an: %s' $(cat "$logs/extra"))"
  else
    printf '%s\n' "" "None: each of its commits matches one of the series."
  fi
  printf '%s\n' "" "Commits are matched by author, author date and subject only; their contents were not compared here, so a matched commit may still differ from the series' one. The review reads the branch itself, at the approved head."
  seam_diff="$(git diff --no-color --unified=0 "$main_head" "$prepared" -- "${seam_lists[@]}" | grep -E '^[-+][^-+]' | head -n 200 || true)"
  printf '%s\n' "" "#### Seam list changes of the branch against the series"
  if [[ -n "$seam_diff" ]]; then
    printf '%s\n' "" "A raised count here was judged by the branch's own list; raising one is the owner's review."
    quoted "$seam_diff"
  else
    printf '%s\n' "" "None."
  fi
  printf '\n'
}

# Nightly: the newest nightly must contain the series' base. A nightly tag moved or added to an older
# commit would otherwise take the series backwards, and an untagged base newer than every nightly
# has no tag a release could name yet.
target="$(up "$target_tag")"
if [[ "$channel" == nightly ]] && ! git merge-base --is-ancestor "$base" "$target"; then
  if [[ -n "$untagged" ]] && git merge-base --is-ancestor "$target" "$base"; then
    fail "The series sits on $UPSTREAM commit $base_tag, which is newer than the newest nightly, $target_tag." \
      "A fork release names the upstream tag it sits on, so the series was left as it is; a run after the next nightly follows it."
  fi
  fail "$UPSTREAM's newest nightly, $target_tag (${target:0:12}), does not contain the series' base $base_tag (${base:0:12})." \
    "Upstream moved or deleted a nightly tag, or tagged another branch. The series was left as it is; decide by hand which nightly it should sit on."
fi
# Upstream cuts nightlies from its default branch. A nightly-shaped tag on another branch that
# contains the base would pass the check above and bring that branch's code to every install.
if [[ "$channel" == nightly ]] && ! git merge-base --is-ancestor "$target" refs/upstream-head; then
  fail "$UPSTREAM's newest nightly, $target_tag (${target:0:12}), is not on its default branch, so it is not one of upstream's nightlies (or upstream rewrote that branch)." \
    "The series was left as it is; decide by hand which nightly it should sit on."
fi

if [[ -z "$untagged" && "$target_tag" == "$base_tag" ]]; then
  # The candidate here is the series head itself, so a listed file in it is refused, not deleted.
  kept="$(present_removed "$head")"
  [[ -z "$kept" ]] || fail "The series still has workflow files that $removed_file lists as deleted:" \
    "$(quoted "$kept")" "" \
    "The plan does not release them. Delete them with a fork patch (or take them off the list), then start the follow workflow again."
  if [[ -n "$landing" ]]; then
    refuse_outside_workflows "$main_base" "$base" "$base_tag" "$head"
    candidate="$head" dropped="" base="$main_base" base_tag="$main_base_tag"
    hand_over
    exit 0
  fi
  read -r released_tag released_commit <<< "$(latest_release "$base_tag")" || true
  if [[ "${released_commit:-}" != "$head" ]]; then
    released_tag=""
  fi
  # Same-base releases follow main directly in fork-release.yml on push; fork-follow handles
  # upstream catch-up only so the two never race on <base_tag>.fork.N tags.
  action=none
  own_workflows "$base" HEAD
  {
    echo "action=$action"
    echo "base_tag=$base_tag"
    echo "base_commit=$base"
    echo "candidate=$head"
    echo "released_tag=${released_tag:-}"
    echo "own_workflows=$own_list"
    echo "new_workflows="
  } >> "$OUTPUT"
  exit 0
fi

# A newer upstream release: replay the series onto it. Patches upstream now has become empty and
# are dropped. A stop whose conflicts are all on listed (deleted) workflow files is resolved by
# deleting them: upstream edited or brought back a file the fork deletes.
before="$(git log --format=%s "$base..HEAD")"

# Every blob the rebase reads, fetched before it starts (fetch_blobs, above).
if promisor_remote; then
  {
    git rev-list --objects --missing=print "$base..HEAD" | sed -n 's/^?//p'
    git log --raw --no-renames --no-abbrev --format= "$base..HEAD" | git_raw_blobs
    git diff-tree -r --no-renames "$base" "$target" | git_raw_blobs
  } > "$logs/prefetch.read"
  fetch_blobs "the rebase from $base_tag onto $target_tag reads" "Nothing was rebased; the series was left as it is."
fi
# From here a stop leaves the series to a person, whose push of the hand-rebased series would also
# send every upstream commit since the old base; the workflow puts them on the fork first.
{
  echo "upstream_tag=$target_tag"
  echo "upstream_commit=$target"
} >> "$OUTPUT"

# Git's own words for a stop: the last rebase command's output without progress lines, its last
# 20 lines. The output of earlier steps (a resolved listed file) stays in their own logs.
git_said() {
  tr '\r' '\n' < "$last_log" \
    | awk '!/^(Rebasing \([0-9]+\/[0-9]+\)|Auto packing the repository|See "git help gc")/ && NF' | tail -n 20
}
rebasing() { [[ -d "$(git rev-parse --git-path rebase-merge)" || -d "$(git rev-parse --git-path rebase-apply)" ]]; }
# The series' net change merged onto the target in one merge, before the rebase moves HEAD: its
# tree, and the files that merge leaves conflicted (never resolved from it). With no tree (git
# failed), nothing is resolved from it.
series_head="$(git rev-parse HEAD)"
net_merge "$base" "$target" "$series_head"
# regular_at TREE PATH: whether TREE has a regular file at exactly PATH; sets entry to its
# "<mode> <blob>". A folder, a link, a submodule, no such name or a git error is a no.
regular_at() {
  entry=""
  IFS= read -r -d '' entry < <(git ls-tree -z "$1" -- "$2" 2> /dev/null) || return 1
  [[ "${entry#*$'\t'}" == "$2" && "$entry" =~ ^(100644|100755)" blob "([0-9a-f]+)$'\t' ]] || return 1
  entry="${BASH_REMATCH[1]} ${BASH_REMATCH[2]}"
}
# net_resolvable PATH STAGES: whether the stop on PATH (STAGES: its unmerged index entries) is a
# plain content conflict that the net merge has clean; sets entry to the net merge's file. Both
# merges must be a three-way merge of regular files that all have this very name: the index holds
# exactly the patch's parent, HEAD and the patch at PATH, and the base, the target, the series head
# and the net merge have PATH too. Any other conflict (file/directory, a rename, a delete, both
# added, a link, a submodule) has a name missing there or another type. Git can move such a file
# to a name of its own, another one in each merge, so the net merge says nothing about it.
# Nor may any patch of the series delete or rename PATH: the replay of a later rename would carry
# the net merge's content into another file, over the fork's lines there, and nothing compares it.
net_resolvable() {
  local p tree deleted want="" stage=0
  [[ -n "$net_tree" ]] || return 1
  for p in ${net_conflicts[@]+"${net_conflicts[@]}"}; do [[ "$p" != "$1" ]] || return 1; done
  deleted="$(git log --no-renames --diff-filter=D --format=%h "$base..$series_head" -- "$1")" || return 1
  [[ -z "$deleted" ]] || return 1
  for tree in REBASE_HEAD^ HEAD REBASE_HEAD; do
    regular_at "$tree" "$1" || return 1
    stage=$((stage + 1))
    want+="$entry $stage;"
  done
  [[ "$2" == "$want" ]] || return 1
  for tree in "$base" "$target" "$series_head" "$net_tree"; do regular_at "$tree" "$1" || return 1; done
}
# step_state: the checkout's whole state, sorted NUL-ended records "<what><tab><path>": every index
# entry ("<mode> <blob> <stage>"), every file that differs from the index, every untracked file.
step_state() {
  {
    git ls-files -s -z
    git diff -z --name-only --no-renames | LC_ALL=C sed -z 's/^/changed\t/'
    git ls-files -o -z | LC_ALL=C sed -z 's/^/untracked\t/'
  } | LC_ALL=C sort -zu
}
# The files taken from the net merge and what it has for each ("<mode> <blob>").
net_resolved=()
net_entries=()
step_differs="" # files a resolved stop left otherwise than it should
rebase_ok=0
last_log="$logs/rebase.log"
if as_fork rebase --empty=drop --onto "$target" "$base" > "$last_log" 2>&1; then
  rebase_ok=1
fi
steps=0
resumed="" # the patch whose listed files were deleted last, and the command that went on from it
while ((!rebase_ok)) && rebasing && ((steps++ <= series_count)); do
  # The unmerged index entries ("<mode> <blob> <stage>", sorted by path), gathered by path.
  unmerged=()
  stages=()
  while IFS= read -r -d '' record; do
    path="${record#*$'\t'}"
    if ((${#unmerged[@]} == 0)) || [[ "${unmerged[-1]}" != "$path" ]]; then
      unmerged+=("$path")
      stages+=("")
    fi
    stages[-1]+="${record%%$'\t'*};"
  done < <(git ls-files -u -z)
  ((${#unmerged[@]})) || break
  from_net=()
  from_net_entries=()
  for i in "${!unmerged[@]}"; do
    is_removed "${unmerged[i]}" && continue
    net_resolvable "${unmerged[i]}" "${stages[i]}" || break 2
    from_net+=("${unmerged[i]}")
    from_net_entries+=("$entry")
  done
  last_log="$logs/rebase-step-$steps.log"
  resumed="$(git log -1 --format='%h %s' REBASE_HEAD 2> /dev/null || echo "a patch")"
  : > "$last_log"
  step_state > "$logs/step-before"
  { git ls-files -u -z && printf 'changed\t%s\0' "${unmerged[@]}"; } | LC_ALL=C sort -z > "$logs/step-conflicts"
  # A command that fails here leaves another state than the one checked for below.
  for path in "${unmerged[@]}"; do
    if is_removed "$path"; then
      git rm -q --ignore-unmatch -- "$path" >> "$last_log" 2>&1 || true
    else
      git checkout "$net_tree" -- "$path" >> "$last_log" 2>&1 || true
    fi
  done
  # The checkout must now be as before, with the conflicts gone and the net merge's files in their
  # place: no other path may differ, in the index or on disk.
  {
    LC_ALL=C comm -z -23 "$logs/step-before" "$logs/step-conflicts"
    for i in "${!from_net[@]}"; do printf '%s 0\t%s\0' "${from_net_entries[i]}" "${from_net[i]}"; done
  } | LC_ALL=C sort -z > "$logs/step-expected"
  step_state > "$logs/step-after"
  if ! cmp -s "$logs/step-expected" "$logs/step-after"; then
    # comm puts a tab before each record only the second file has.
    step_differs="$(LC_ALL=C comm -z -3 "$logs/step-expected" "$logs/step-after" \
      | LC_ALL=C sed -z 's/^\t\{0,1\}[^\t]*\t//' | LC_ALL=C sort -zu | tr '\0' '\n')"
    break
  fi
  if ((${#from_net[@]})); then
    net_resolved+=("${from_net[@]}")
    net_entries+=("${from_net_entries[@]}")
    printf 'Took from the net merge at %s: %s\n' "$resumed" "${from_net[*]//$'\n'/ }" >&2
  fi
  if git diff --cached --quiet HEAD; then
    resumed+=$'\n'--skip
    GIT_EDITOR=true as_fork rebase --skip >> "$last_log" 2>&1 && rebase_ok=1
  else
    resumed+=$'\n'--continue
    GIT_EDITOR=true as_fork rebase --continue >> "$last_log" 2>&1 && rebase_ok=1
  fi
done
if ((!rebase_ok)); then
  # With no rebase left, git either never began it or ended it in a --continue/--skip above.
  # REBASE_HEAD names a patch that stopped on a conflict. A pick that stopped on a git error has
  # none; the last line of the rebase's done list is then the patch it was applying. With no done
  # list git stopped before its first pick, while it checked out the target.
  done_list="$(git rev-parse --git-path rebase-merge/done)"
  if ! rebasing && [[ -n "$resumed" ]]; then
    stopped="the patch after ${resumed%$'\n'*}: once its conflicts were resolved (listed files deleted, others from the series' net change), \`git rebase ${resumed##*$'\n'}\` failed and left no rebase state that names the patch"
  elif ! rebasing; then
    stopped="its start: git did not begin the rebase, so no patch was applied"
  elif git rev-parse -q --verify REBASE_HEAD > /dev/null; then
    stopped="$(git log -1 --format='%h %s' REBASE_HEAD)"
  elif [[ -d "$(git rev-parse --git-path rebase-merge)" && ! -s "$done_list" ]]; then
    stopped="its start: git stopped while it checked out $target_tag, before it applied any patch"
  else
    picked="$(awk '$1 ~ /^(pick|p)$/ { c = $2 } END { print c }' "$done_list" 2> /dev/null || true)"
    stopped="$(git log -1 --format='%h %s' "${picked:-none}" 2> /dev/null)" \
      || stopped="a patch git did not name (its output is below)"
  fi
  conflicts="$(git diff --name-only --diff-filter=U)"
  said="$(git_said)"
  aborted=()
  git rebase --abort > "$logs/rebase-abort.log" 2>&1 \
    || aborted=("\`git rebase --abort\` failed as well, so this checkout is still rebasing. It said:" \
      "$(quoted "$(tail -n 20 "$logs/rebase-abort.log")")" "")
  if [[ -n "$step_differs" ]]; then
    why=("Resolving its conflicts left these files otherwise than as they were (or, for a conflicting file, as the series' net change has it), so the plan did not go on:" \
      "$(quoted "$step_differs")")
  elif [[ -n "$conflicts" ]]; then
    why=("Conflicting files:" "$(quoted "$conflicts")")
  else
    why=("Git stopped with an error, not a conflict: no file is left unmerged.")
  fi
  # The stop names the first patch's files only. The net merge names every file a person must
  # resolve, so a fix of the first one is not taken for the whole repair. The last line is the key
  # fork-follow-report.sh tells one set of conflicts from another by.
  if [[ -n "$conflicts" && -z "$step_differs" ]]; then
    all="$conflicts"
    for path in ${net_conflicts[@]+"${net_conflicts[@]}"}; do
      is_removed "$path" || all+=$'\n'"$path" # a listed file is deleted, not resolved
    done
    files_to_resolve "All files to resolve (that stop's, and every file where the series' net change conflicts with $target_tag;" "$all"
    why+=("" "${resolve_lines[@]}")
  fi
  fail "Rebasing the series from $base_tag onto $target_tag stopped at: $stopped" "" \
    "${why[@]}" "" "What git said:" "$(quoted "${said:-(git printed nothing)}")" "" ${aborted[@]+"${aborted[@]}"} \
    "The series was left as it is. To follow by hand: \`git fetch https://github.com/$UPSTREAM.git tag $target_tag\`" \
    "and, if the report below says this run kept $target_tag's commit on the fork, the fetch it names (your push then sends only the series' own commits)," \
    "\`git rebase --onto $target_tag $base_tag <a new branch at the series>\`, resolve, run the tests, push that branch (not the series branch)," \
    "get its head approved (a pull request adds \`<head> <series commit it is up to date with> <note>\` to $approval_file)," \
    "and once that merged start the follow workflow with it (\`gh workflow run fork-follow.yml --repo $REPOSITORY -f series_ref=<that branch> -f series_sha=<its head>\`):" \
    "it adds what the series gained meanwhile, tests and releases the result, then moves the series to it and keeps the old one as a tag."
fi
# Each file resolved from the net merge must end as that merge has it, mode and content: a later
# patch that applied cleanly on top of it could have changed it again. The plan never ships such a
# file; it stops.
differs=()
for i in "${!net_resolved[@]}"; do
  regular_at HEAD "${net_resolved[i]}" && [[ "$entry" == "${net_entries[i]}" ]] || differs+=("${net_resolved[i]}")
done
if ((${#differs[@]})); then
  fail "Rebasing the series from $base_tag onto $target_tag resolved conflicts from the series' net change, but the rebased series ends with these files different from that change:" \
    "$(quoted "$(printf '%s\0' "${differs[@]}" | LC_ALL=C sort -zu | tr '\0' '\n')")" "" \
    "The series was left as it is. To follow by hand: \`git fetch https://github.com/$UPSTREAM.git tag $target_tag\`," \
    "\`git rebase --onto $target_tag $base_tag <a new branch at the series>\`, resolve, run the tests, push that branch (not the series branch)," \
    "get its head approved in $approval_file by a pull request, and start the follow workflow with it (\`gh workflow run fork-follow.yml --repo $REPOSITORY -f series_ref=<that branch> -f series_sha=<its head>\`)."
fi
# Upstream brought back a listed file where no fork patch deletes it any more (the deleting patch
# became empty and was dropped once upstream had deleted the file itself): delete it again.
kept="$(present_removed HEAD)"
if [[ -n "$kept" ]]; then
  mapfile -t kept_list <<< "$kept"
  git rm -q -- "${kept_list[@]}"
  as_fork commit -q -m "fork: delete upstream workflows listed in $removed_file" \
    -m "Upstream $target_tag has them again: $(paste -sd ' ' <<< "$kept")"
fi
schema_check "$target" "After rebasing onto $target_tag, the series"
candidate="$(git rev-parse HEAD)"
# Before the seam check, which also refuses an upstream file named like the fork's, so the report
# says what to do about a workflow.
refuse_upstream_fork_named "$target" "$target_tag" "$candidate"
seam_check "$target" "After rebasing onto $target_tag, the series" --after-rebase
candidate="$(git rev-parse HEAD)" # The seam check may have committed a lowered list.
refuse_outside_workflows "$base" "$target" "$target_tag" "$candidate"
dropped="$(comm -23 <(sort <<< "$before") <(git log --format=%s "$target..HEAD" | sort) | paste -sd ';' -)"

hand_over
