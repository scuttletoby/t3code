# merge-hold-lib.sh: the one hold check of the merge conveyor. Sourced (not run) by the conveyor's scripts before they
# start a merge (merge-fast.sh carries a word-for-word copy). Merges are held when
#   (a) the file $MH_DIR/merge-hold exists: a hold by hand (its text is the reason) or release-at-tip.sh, or
#   (b) a run of $MH_WORKFLOW (the workflow that moves the base branch; its guard refuses when anything merged during
#       its run) in $MH_REPO is in_progress or queued, or
#   (c) that cannot be read (gh api failed or answered nonsense, or a setting is missing): fail closed, hold.
# State: nothing is stored except the parked marker below; every check reads the file and GitHub afresh, so a run
# again, a hold lifted by hand or a run that ended is seen on the next check.
# Settings (env): MH_DIR (the hold file's folder), MH_REPO, MH_WORKFLOW (the project's config: workflows.movesBase),
# all three needed; optional: MH_LOG (conveyor.log), MH_SLEEP (s between checks while waiting),
# MH_PARKED (a marker file present while merge_hold_wait waits; release-at-tip.sh treats such a merge unit as idle).
# Tests: tests/merge-hold.test.sh (fake gh first on PATH).
MH_DIR="${MH_DIR:-}"; MH_REPO="${MH_REPO:-}"; MH_WORKFLOW="${MH_WORKFLOW:-}"
MH_LOG="${MH_LOG:-$MH_DIR/conveyor.log}"; MH_SLEEP="${MH_SLEEP:-30}"; MH_PARKED="${MH_PARKED:-}"

mh_runs(){ # <status>: "<count> <newest run id>" of $MH_WORKFLOW runs with that status; non-zero on API error or no setting
  [ -n "${MH_REPO:-}" ] && [ -n "${MH_WORKFLOW:-}" ] || return 1
  timeout 60 env -u GH_TOKEN -u GITHUB_TOKEN gh api \
    "repos/$MH_REPO/actions/workflows/$MH_WORKFLOW/runs?status=$1&per_page=1" \
    --jq '"\(.total_count) \(.workflow_runs[0].id // "")"'
}

merge_held(){ # prints the reason and returns 0 while merges must wait; returns 1 (prints nothing) when free
  local f="${MH_DIR:-}/merge-hold" r st v
  [ -n "${MH_DIR:-}" ] || { echo "MH_DIR not set (the hold file's folder): holding to be safe"; return 0; }
  if [ -e "$f" ]; then
    r=$(head -c 300 "$f" 2>/dev/null | tr -s '\n\t' '  '); r=${r% }
    echo "merge-hold file: ${r:-(no reason written)}"; return 0
  fi
  for st in in_progress queued; do
    if ! v=$(mh_runs "$st" 2>/dev/null); then
      echo "${MH_WORKFLOW:-MH_WORKFLOW} runs not readable (gh api status=$st failed): holding to be safe"; return 0
    fi
    case "${v%% *}" in
      0) ;;
      ''|*[!0-9]*) echo "$MH_WORKFLOW runs not readable (status=$st answered '$v'): holding to be safe"; return 0;;
      *) echo "$MH_WORKFLOW run ${v#* } is $st (it moves the base branch)"; return 0;;
    esac
  done
  return 1
}

mh_log(){ echo "$(date -u +%FT%TZ) $*" >>"$MH_LOG"; }

merge_hold_wait(){ # <who>: waits while held. Returns 0 if it waited (re-check what you were about to merge), 1 if
  # not held. Logs "held (<who>): <reason>" once per new reason and "hold lifted (<who>)" at the end.
  local why last="" waited=1
  while why=$(merge_held); do
    if [ "$why" != "$last" ]; then mh_log "held ($1): $why"; echo "held: $why"; last=$why; fi
    [ -z "$MH_PARKED" ] || : >"$MH_PARKED"
    waited=0; sleep "$MH_SLEEP"
  done
  [ -z "$MH_PARKED" ] || rm -f "$MH_PARKED"
  [ "$waited" = 1 ] || mh_log "hold lifted ($1)"
  return $waited
}
