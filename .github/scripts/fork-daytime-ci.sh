#!/usr/bin/env bash
set -euo pipefail

case "$1" in
  classify)
    echo 'paths=' >> "$GITHUB_OUTPUT"
    if ! git cat-file -e "$BASE:fork-ci/actions/pr-queue/daytime.py" 2>/dev/null; then
      echo 'Daytime CI: no pilot selector on the base.'
      exit 0
    fi
    kit=$(mktemp -d)
    trap 'rm -rf "${kit:?}"' EXIT
    if ! git archive "$BASE" fork-ci/actions/pr-queue | tar -xf - -C "$kit"; then
      echo 'Daytime CI: could not read the base selector.'
      exit 0
    fi
    python3 -I "$kit/fork-ci/actions/pr-queue/daytime.py" "$BASE" "$HEAD_SHA" "$GITHUB_SHA" \
      .github/fork-pr-queue.json | tee -a "$GITHUB_STEP_SUMMARY" | sed -n '/^paths=/p' >> "$GITHUB_OUTPUT"
    ;;
  docs)
    guides=$(jq -er 'select(type == "array" and length > 0) | .[]' <<< "$DAYTIME_PATHS")
    mapfile -t paths <<< "$guides"
    python3 -I fork-ci/actions/doc-check/doc_check.py --files "${paths[@]}" | tee "$RUNNER_TEMP/daytime-docs"
    grep -Eq "^doc_check: ${#paths[@]} file\\(s\\), 0 problem\\(s\\)," "$RUNNER_TEMP/daytime-docs"
    echo 'checked=true' >> "$GITHUB_OUTPUT"
    ;;
  *)
    echo 'usage: fork-daytime-ci.sh classify|docs' >&2
    exit 2
    ;;
esac
