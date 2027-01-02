#!/usr/bin/env bash
# A main push selects dispatch inputs only. The dispatched plan checks the branch tip and approval again.
set -euo pipefail
. "$(dirname "${BASH_SOURCE[0]}")/fork-git-retry.sh"

file=.github/fork-follow-approved.txt
[[ "${BEFORE:?}" =~ ^[0-9a-f]{40}$ ]]
# Guard checked out the push tip at depth one. Read the actual range, even when main advanced in the queue.
git_retry fetch -q --no-tags --no-recurse-submodules --filter=blob:none --unshallow origin refs/heads/main "$BEFORE"
main="$(git rev-parse FETCH_HEAD)"

approvals() {
  local path
  path="$(git ls-tree --name-only "$1" -- "$file")"
  [[ -n "$path" ]] || return 0
  git show "$1:$file" | awk '
    { sub(/#.*/, "") }
    NF { print $1, $2, ($3 ~ /^branch=/ ? $3 : "-") }
  ' | LC_ALL=C sort -u
}

before="$(approvals "$BEFORE")"
after="$(approvals HEAD)"
current="$(approvals "$main")"
# A note edit (including removing branch=) or moving a line does not approve a new head.
added="$(printf '%s\n' "$before" | awk 'NR == FNR { seen[$1, $2] = 1; next }
  NF && !(($1, $2) in seen)' - <(printf '%s\n' "$after"))"
[[ -n "$added" ]] || exit 0
if [[ "$added" == *$'\n'* ]]; then
  echo "::error::More than one new approval. Start each landing by hand."
  exit 1
fi
read -r sha synced branch <<< "$added"
[[ "$sha" =~ ^[0-9a-f]{40}$ && "$synced" =~ ^[0-9a-f]{40}$ ]]
grep -Fxq -- "$added" <<< "$current" || exit 0
# A queued push or re-run may find the series already landed, even with its branch deleted.
landed="$(git rev-list "$main" | awk -v sha="$sha" '$0 == sha { print }')"
[[ -z "$landed" ]] || exit 0

ref="${branch#branch=}"
if [[ "$branch" == - ]]; then
  # An exact-head approval has no branch name. Never guess between branches at the same head.
  ref="$(git_retry ls-remote --heads origin | awk -v sha="$sha" '$1 == sha { print substr($2, 12) }')"
fi
git check-ref-format "refs/heads/$ref" || { echo "::error::No unique approved branch. Start the landing by hand."; exit 1; }
printf 'series_ref=%s\nseries_sha=%s\n' "$ref" "$sha" >> "$GITHUB_OUTPUT"
