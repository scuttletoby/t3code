#!/usr/bin/env bash
# pressure-note (action.yml): runs the release's fork-ci-pressure.py for $PHASE under $TIME_LIMIT seconds. Every
# failure is a warning and exit 0: the numbers are facts for the re-run decision, never a reason to fail the job.
# Every warning goes through warn(): it starts with the words fork-ci-rerun.py (PROBE_WARNS) reads as "the probe may
# have left no note of its own", so a note another step printed is then not read as this job's (pressure_note.test.py).
script="$GITHUB_ACTION_PATH/../../../.github/scripts/fork-ci-pressure.py"
warn() {
  # GitHub's workflow-command escaping of a message: % first, then CR and LF, so an input cannot end the line.
  local m="$1"
  m="${m//'%'/%25}"
  m="${m//$'\r'/%0D}"
  m="${m//$'\n'/%0A}"
  printf '::warning::fork-ci-pressure: %s\n' "$m"
}
case "$PHASE" in
  start | end) ;;
  *) warn "phase must be start or end, not '$PHASE'; no numbers"; exit 0 ;;
esac
case "$TIME_LIMIT" in
  '' | *[!0-9]*) limit_ok='' ;;
  *[!0]*) limit_ok=1 ;; # whole seconds, not all zeros
  *) limit_ok='' ;;     # 0, 00, ...: `timeout 0` means no limit at all
esac
if [ -z "$limit_ok" ]; then
  warn "time-limit '$TIME_LIMIT' is not a whole number of seconds above 0; no numbers"
  exit 0
fi
if [ ! -f "$script" ]; then
  warn "fork-ci-pressure.py is not in this release; no numbers"
  exit 0
fi
export JOB_STATUS
timeout -k 5 "$TIME_LIMIT" python3 -I "$script" "$PHASE" || warn "$PHASE stopped (exit $?), no numbers; the job goes on"
exit 0
