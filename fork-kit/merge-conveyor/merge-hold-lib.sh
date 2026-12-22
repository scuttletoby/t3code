# merge-hold-lib.sh: the one hold check of the merge conveyor. Sourced (not run) by merge-conveyor.sh, merge-train.sh,
# merge-chain-serial.sh and mergeT.sh before they start a merge. Merges are held when
#   (a) the file $MH_DIR/merge-hold exists: a hold by hand (its text is the reason) or release-at-tip.sh, or
#   (b) a fork-follow.yml run of $MH_REPO is in_progress or queued (it moves main; its guard refuses when anything
#       merged during its run), or
#   (c) that cannot be read (gh api failed or answered nonsense): fail closed, hold.
# State: nothing is stored except the parked marker below; every check reads the file and GitHub afresh, so a run
# again, a hold lifted by hand or a fork-follow run that ended is seen on the next check.
# Settings (env, all optional): MH_DIR, MH_REPO, MH_LOG (conveyor.log), MH_SLEEP (s between checks while waiting),
# MH_PARKED (a marker file present while merge_hold_wait waits; release-at-tip.sh treats such a merge unit as idle).
# Tests: merge-hold.test.sh (fake gh first on PATH).
MH_DIR="${MH_DIR:-$HOME/.local/state/t3fork-orch}"; MH_REPO="${MH_REPO:-scuttletoby/t3code}"
MH_LOG="${MH_LOG:-$MH_DIR/conveyor.log}"; MH_SLEEP="${MH_SLEEP:-30}"; MH_PARKED="${MH_PARKED:-}"

mh_runs(){ # <status>: "<count> <newest run id>" of fork-follow.yml runs with that status; non-zero on API error
  timeout 60 env -u GH_TOKEN -u GITHUB_TOKEN gh api \
    "repos/$MH_REPO/actions/workflows/fork-follow.yml/runs?status=$1&per_page=1" \
    --jq '"\(.total_count) \(.workflow_runs[0].id // "")"'
}

merge_held(){ # prints the reason and returns 0 while merges must wait; returns 1 (prints nothing) when free
  local f="$MH_DIR/merge-hold" r st v
  if [ -e "$f" ]; then
    r=$(head -c 300 "$f" 2>/dev/null | tr -s '\n\t' '  '); r=${r% }
    echo "merge-hold file: ${r:-(no reason written)}"; return 0
  fi
  for st in in_progress queued; do
    if ! v=$(mh_runs "$st" 2>/dev/null); then
      echo "fork-follow runs not readable (gh api status=$st failed): holding to be safe"; return 0
    fi
    case "${v%% *}" in
      0) ;;
      ''|*[!0-9]*) echo "fork-follow runs not readable (status=$st answered '$v'): holding to be safe"; return 0;;
      *) echo "fork-follow.yml run ${v#* } is $st (it moves main)"; return 0;;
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
