# shellcheck shell=bash
# git_retry ARGS...: `git ARGS`, tried again only after a connection error, so a moment's network trouble between a
# runner and GitHub (a run once waited 132 s for a connection, then failed its Checkout) does not fail the job.
#
# A connection error: git's words say the connection failed (refused, reset, timed out, a name that did not resolve, TLS,
# an HTTP 429 or 5xx, a transfer cut off), or the try reached its time limit. Any other failure (a ref or commit the
# remote does not have, a login, a missing repository, a bad argument) fails at once, with git's exit status: trying it
# again would only say the same later. git's own words reach stderr as they are; its stdout is passed through untouched.
#
# Bounds: 4 tries, waiting 5, 10 and 20 s between them (GIT_RETRY_WAITS, seconds separated by spaces: one try more than
# waits), each try at most GIT_RETRY_TRY seconds (90) and all of them, waits included, at most GIT_RETRY_TOTAL seconds
# (150): no try starts once the total is spent. A caller with a bigger fetch sets bigger bounds for its call
# (`GIT_RETRY_TRY=300 GIT_RETRY_TOTAL=360 git_retry fetch ...`). GIT_RETRY_STDIN: a file each try reads as its stdin
# (for `fetch --stdin`; a stdin redirected to the call itself would be used up by the first try).
#
# One source: this file. A step that runs before the checkout (the checkout itself) or must not run the checkout's code
# (the secret scan) holds a copy of the function instead of sourcing it; a fork-ci action sources this file from its own
# repository (the caller's pinned SHA) and holds no copy; fork-git-retry.test.py holds every copy to this
# text, checks that every git fetch in the fork's workflows and scripts goes through it, and runs it against a local
# remote that refuses connections first.
git_retry() {
  local net real waits err lock code=0 limit try=1 end=$((SECONDS + ${GIT_RETRY_TOTAL:-150}))
  net='Failed to connect|Could(n.t| not) resolve|Connection (refused|reset|timed out)|Operation timed out|Network is unreachable'
  net+='|Temporary failure in name resolution|Recv failure|Send failure|SSL_ERROR_SYSCALL|SSL_(connect|read)|gnutls_handshake'
  net+='|TLS connect error|returned error: (429|5[0-9][0-9])|RPC failed|early EOF|unexpected disconnect|hung up unexpectedly'
  net+='|was not closed cleanly|transfer closed with|Empty reply from server|SSL connection timeout'
  net+='|GnuTLS recv error|HTTP2 framing layer|Resolving timed out'
  real='not our ref|find remote ref|no such remote ref|unadvertised object|Authentication failed|could not read (Username|Password)'
  real+='|Repository not found|returned error: 4([01][0-9]|2[0-8]|[3-9][0-9])|not appear to be a git repository|invalid refspec'
  read -r -a waits <<< "${GIT_RETRY_WAITS:-5 10 20}"
  while :; do
    limit=$((end - SECONDS))
    ((limit < ${GIT_RETRY_TRY:-90})) || limit=${GIT_RETRY_TRY:-90}
    ((limit > 0)) || limit=1
    code=0
    if [[ -n "${GIT_RETRY_STDIN:-}" ]]; then
      { err="$(LC_ALL=C timeout -k 5 "$limit" git "$@" 2>&1 >&3 3>&- < "$GIT_RETRY_STDIN")" || code=$?; } 3>&1
    else
      { err="$(LC_ALL=C timeout -k 5 "$limit" git "$@" 2>&1 >&3 3>&-)" || code=$?; } 3>&1
    fi
    [[ -z "$err" ]] || printf '%s\n' "$err" >&2
    ((code)) || return 0
    if ((code != 124 && code != 137)) && { ! grep -qE "$net" <<< "$err" || grep -qE "$real" <<< "$err"; }; then
      return "$code"
    fi
    if ((try > ${#waits[@]})) || ((SECONDS + ${waits[try - 1]} + 5 > end)); then
      echo "::error::git $1: a connection error on try $try, the last one (git_retry: no tries or time left)" >&2
      return "$code"
    fi
    echo "::warning::git $1: a connection error on try $try (exit $code); trying again in ${waits[try - 1]} s" >&2
    sleep "${waits[try - 1]}"
    try=$((try + 1))
    # A checkout cut off half-way leaves index.lock behind, and every later try would fail on it. It goes only when lsof
    # says no process has it open. Without lsof nothing tells (a git of another user, or under another name, may hold it):
    # it stays, and the next try fails on it.
    lock=""
    [[ "$1" != checkout ]] || lock="$(git rev-parse --git-path index.lock 2> /dev/null)" || lock=""
    if [[ -n "$lock" && -e "$lock" ]]; then
      if ! command -v lsof > /dev/null; then
        echo "::warning::git_retry: $lock stays: with no lsof, nothing tells whether a process has it open" >&2
      elif [[ -z "$(lsof -t -- "$lock" 2> /dev/null || true)" ]]; then
        echo "::warning::git_retry: removing $lock, left by the try that was cut off (no process has it open)" >&2
        rm -f -- "$lock"
      fi
    fi
  done
}

# A partial clone (a fetch with --filter=blob:none, as actions/checkout does for a sparse checkout) has no file contents
# but those it checked out: git fetches any other blob from the promisor remote when a command first reads it (a
# checkout, diff, show, cat-file, merge), once and with no retry, so a moment's network trouble fails that command
# ("could not fetch <id> from promisor remote"). A step that reads such blobs fetches them up front with
# git_fetch_blobs, through git_retry; a checkout's own reads go through `git_retry checkout`.

# git_promisor: prints the promisor remote (extensions.partialclone or, as `git clone --filter` and `git fetch --filter`
# leave it, the remote marked `promisor = true`, in any spelling git takes for true); fails in a full clone.
git_promisor() {
  local name
  name="$(git config --get extensions.partialclone || true)"
  [[ -n "$name" ]] || name="$(git config --type=bool --get-regexp '^remote\..*\.promisor$' \
    | awk '$2 == "true" { sub(/^remote\./, "", $1); sub(/\.promisor$/, "", $1); print $1; exit }' || true)"
  [[ -n "$name" ]] && printf '%s\n' "$name"
}

# git_raw_blobs: the blob ids (not gitlinks) on both sides of the `--raw` lines on stdin (git diff, diff-tree, log).
git_raw_blobs() { awk '/^:/ { if ($1 ~ /^:(100|120)/) print $3; if ($2 ~ /^(100|120)/) print $4 }'; }

# git_fetch_blobs IDS [ASKED]: fetches in one batch, through git_retry, the blobs file IDS names (one id a line; an
# all-zero id, the side a change does not have, is left out) that are not here yet, so reading them later fetches
# nothing. ASKED, if given, gets the ids it asked for. A blob already here is not asked for (listing the objects here
# never fetches); in a full clone, which has every blob, it does nothing. The list it asks for is kept in the git
# directory (each call writes it anew), not in TMPDIR: a sourced helper sets no EXIT trap of its callers'.
git_fetch_blobs() {
  local promisor ids
  promisor="$(git_promisor)" || { [[ -z "${2:-}" ]] || : > "$2"; return 0; }
  ids="$(git rev-parse --absolute-git-dir)/fork-fetch-blobs.ids" || return
  LC_ALL=C comm -23 <(awk '$0 !~ /^0+$/' "$1" | LC_ALL=C sort -u) \
    <(git cat-file --batch-all-objects --batch-check='%(objectname)' | LC_ALL=C sort -u) > "$ids" || return
  [[ -z "${2:-}" ]] || cp "$ids" "$2" || return
  [[ -s "$ids" ]] || return 0
  GIT_RETRY_STDIN="$ids" git_retry -c fetch.negotiationAlgorithm=noop fetch --quiet "$promisor" --no-tags \
    --no-write-fetch-head --recurse-submodules=no --filter=blob:none --stdin
}
