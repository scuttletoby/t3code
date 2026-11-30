"""The parity report: the lane's result for each part against the Actions step that runs the same call.

For a finished head the tick reads the Fork tests run of that commit (the plan's workflow) and its jobs: two calls,
at most PER_TICK heads a tick, every RETRY_MINUTES until the run is complete (at most TRIES times). Each lane job is
compared with its step (`check` is the job's name, `step` the step's): passed = success, failed = failure. A job
lost twice, or a step skipped, cancelled or missing, is not compared. The report counts the heads whose every part
was compared, and shows the rest (heads compared in part or not at all, parts lost on the lane, parts Actions did
not run), every difference (one the config's `explained` names is explained), and the two runners' times.

Phase 3 waits for GATE_HEADS fully compared heads with no unexplained difference and the lane not slower than
Actions. The times are not alike: the lane's part runs from its start to the tick that reads it (checkout, sandbox
setup and up to a minute of polling), the Actions side is the test step alone. And on a pull request Actions tests
the merge commit with the base, the lane the head commit: a difference can come from the base.
"""
import datetime, statistics

from .github import ApiError
from .lane import iso, parse_iso

PER_TICK = 2
RETRY_MINUTES = 15
TRIES = 12
GATE_HEADS = 200
SAME = {('passed', 'success'), ('failed', 'failure')}


def _seconds(a, b):
    a, b = parse_iso(a), parse_iso(b)
    return (b - a).total_seconds() if a and b else None


def actions_side(gh, sha, workflow, jobs):
    """{job key: {conclusion, seconds}} from the newest run of the workflow on the commit (by run id, then attempt),
    or None while there is none or it is not complete yet (an older complete run never stands in for it)."""
    runs = [r for r in gh.actions_runs(sha) if r.get('path') == workflow and r.get('head_sha') == sha
            and type(r.get('id')) is int]
    if not runs:
        return None
    run = max(runs, key=lambda r: (r['id'], r.get('run_attempt') if type(r.get('run_attempt')) is int else 0))
    if run.get('status') != 'completed':
        return None
    by_name = {j.get('name'): j for j in gh.run_jobs(run['id'])}
    side = {}
    for key, job in jobs.items():
        got = by_name.get(job['check'])
        steps = [s for s in (got or {}).get('steps') or [] if isinstance(s, dict) and s.get('name') == job['step']]
        if len(steps) != 1:
            side[key] = {'conclusion': 'missing', 'seconds': None}
            continue
        step = steps[0]
        side[key] = {'conclusion': step.get('conclusion'),
                     'seconds': _seconds(step.get('started_at'), step.get('completed_at'))}
    return {'run': run['id'], 'jobs': side}


def fetch(state, gh, now, log):
    """Fills in the Actions side of up to PER_TICK finished heads. Returns the number of errors."""
    errors, done = 0, 0
    for entry in state.get('history', []):
        if done >= PER_TICK:
            break
        if entry.get('actions') is not None or not entry.get('jobs') or not entry.get('workflow'):
            continue
        last = parse_iso(entry.get('actionsAsked'))
        if last and now - last < datetime.timedelta(minutes=RETRY_MINUTES):
            continue
        done += 1
        entry['actionsAsked'] = iso(now)
        entry['actionsTries'] = entry.get('actionsTries', 0) + 1
        try:
            side = actions_side(gh, entry['sha'], entry['workflow'], entry['jobs'])
        except ApiError as e:
            errors += 1
            log(f'ERROR parity {entry["sha"][:12]}: {e}')
            if e.rate_limited:
                break
            continue
        if side is not None:
            entry['actions'] = side
        elif entry['actionsTries'] >= TRIES:
            entry['actions'] = 'none'
            log(f'PARITY {entry["sha"][:12]}: no complete Actions run after {TRIES} looks; not compared')
    return errors


def report(state, explained=None):
    """Only a head whose every lane part was compared counts toward the gate; the rest is shown, never dropped."""
    explained = explained or {}
    heads = {'full': 0, 'partial': 0, 'none': 0, 'waiting': 0}
    parts, same, differ, own_t, actions_t, lost, not_run = 0, 0, [], [], [], 0, 0
    for entry in state.get('history', []):
        jobs = entry.get('jobs') or {}
        if not jobs:
            continue        # adopted from GitHub, or no part on the lane: no sample
        side = entry.get('actions')
        if side is None:
            heads['waiting'] += 1
            continue
        compared = 0
        for key, job in sorted(jobs.items()):
            theirs = ((side.get('jobs') or {}) if isinstance(side, dict) else {}).get(key) or {}
            if job['state'] not in ('passed', 'failed'):
                lost += 1
                continue
            if theirs.get('conclusion') not in ('success', 'failure'):
                not_run += 1
                continue
            compared += 1
            if (job['state'], theirs['conclusion']) in SAME:
                same += 1
            else:
                differ.append({'sha': entry['sha'], 'what': entry['what'], 'part': key, 'own': job['state'],
                               'actions': theirs['conclusion'],
                               'explained': explained.get(f'{entry["sha"]}:{key}')})
            if isinstance(job.get('seconds'), (int, float)) and isinstance(theirs.get('seconds'), (int, float)):
                own_t.append(job['seconds'])
                actions_t.append(theirs['seconds'])
        parts += compared
        heads['full' if compared == len(jobs) else 'partial' if compared else 'none'] += 1
    unexplained = [d for d in differ if not d['explained']]
    own_median = statistics.median(own_t) if own_t else None
    actions_median = statistics.median(actions_t) if actions_t else None
    slower = own_median is None or own_median > actions_median
    return {'heads': heads['full'], 'partialHeads': heads['partial'], 'uncomparedHeads': heads['none'],
            'waitingHeads': heads['waiting'], 'parts': parts, 'same': same, 'lostParts': lost,
            'notOnActionsParts': not_run, 'differences': differ, 'unexplained': len(unexplained),
            'ownMedianSeconds': own_median, 'actionsMedianSeconds': actions_median,
            'gate': {'heads': GATE_HEADS, 'ready': heads['full'] >= GATE_HEADS and not unexplained and not slower}}


def text(r):
    lines = [f'fully compared heads: {r["heads"]} (parts: {r["parts"]}), the same: {r["same"]}, '
             f'different: {len(r["differences"])} ({r["unexplained"]} unexplained)',
             f'not counted: {r["partialHeads"]} head(s) compared in part, {r["uncomparedHeads"]} not compared, '
             f'{r["waitingHeads"]} waiting for Actions; parts lost on the lane: {r["lostParts"]}, '
             f'parts with no Actions result: {r["notOnActionsParts"]}']
    if r['ownMedianSeconds'] is not None:
        lines.append(f'median part time: own lane {r["ownMedianSeconds"]:.0f} s (with checkout, setup and polling), '
                     f'Actions {r["actionsMedianSeconds"]:.0f} s (the test step)')
    for d in r['differences']:
        lines.append(f'  {d["sha"][:12]} {d["what"]} {d["part"]}: own {d["own"]}, Actions {d["actions"]}'
                     f'{" (explained: " + d["explained"] + ")" if d["explained"] else ""}')
    lines.append('note: on a pull request Actions tests the merge commit with the base, the lane the head commit')
    lines.append(f'phase 3 gate ({r["gate"]["heads"]} fully compared heads, no unexplained difference, not slower): '
                 f'{"ready" if r["gate"]["ready"] else "not yet"}')
    return '\n'.join(lines)
