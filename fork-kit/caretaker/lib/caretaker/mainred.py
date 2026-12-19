"""A red default branch: the top line of the repository's report and one T3 message to the thread that fixes it.

Per configured workflow, the newest finished runs on the default branch are read with the ETag of the last answer
(an unchanged list is a 304, no rate limit). The newest finished run red (failure, timed out, could not start) is a
red streak: the red runs back to the last green one. A streak is told once, and again every `remindMinutes` while
it stays red, through T3's notify with a request id made from the streak: T3 sends one message per request id
within its wake window, so a run that stops after the message and before the state is saved sends it again as the
same message. A green run ends the streak and its report line; nothing is sent for that."""
import hashlib, re

from . import rules, snapshot
from .gh import GhError

WORKFLOW = re.compile(r'^[A-Za-z0-9_.-]+\.ya?ml$')
RED = ('failure', 'timed_out', 'startup_failure')
GREEN = ('success',)
PAGE = 20           # runs read per workflow; a longer streak keeps the id the state holds
SENT_KEEP = 20


def verdict(runs):
    """('green' | 'red' | None, red runs newest first, complete) from runs newest first. Unfinished, cancelled and
    skipped runs and runs of pull requests say nothing; complete: a green run older than the streak was seen."""
    reds = []
    for r in runs:
        if str(r.get('event') or '').startswith('pull_request'):
            continue
        if r.get('status') != 'completed':
            if not reds and int(r.get('attempt') or 1) > 1:
                return None, [], False          # the newest run is being run again: unknown, not green
            continue
        if r.get('conclusion') in GREEN:
            return ('red' if reds else 'green'), reds, True
        if r.get('conclusion') in RED:
            reds.append(r)
    return ('red' if reds else None), reds, False


def request_id(name, workflow, streak, n):
    rid = re.sub(r'[^A-Za-z0-9._:-]', '-', f'caretaker:main-red:{name}:{workflow}:{streak}:{n}')
    return rid if len(rid) <= 128 else 'caretaker:main-red:' + hashlib.sha256(rid.encode()).hexdigest()[:40] + f':{n}'


def _entry(e):
    """A streak as the state file holds it, or None (old or hand-edited state). Only plain facts are kept; the
    report line is made from them each run, so no saved shape can break the report."""
    if not isinstance(e, dict) or not isinstance(e.get('id'), int) or not isinstance(e.get('at'), (int, float)):
        return None
    e['sent'] = [x for x in e.get('sent') or [] if isinstance(x, str)][-SENT_KEEP:]
    j = e.get('jobs')
    if not isinstance(j, dict) or not isinstance(j.get('lines'), list) or not all(
            isinstance(x, str) for x in j['lines']):
        e['jobs'] = {}
    f = e.get('facts')
    if not isinstance(f, dict) or not all(isinstance(f.get(k), str) for k in ('count', 'since', 'head', 'newest')):
        e['facts'] = None
    e.pop('finding', None)
    return e


def _finding(branch, wf, e, label):
    """The report line of a streak, from its kept facts (None when it has none yet)."""
    f = e.get('facts')
    if not f:
        return None
    lines = e['jobs'].get('lines') if e['jobs'].get('run') == f['newest'] else None
    failed = '; '.join(lines[:6]) if lines else 'see the run'
    nxt = 'fix it before anything else' + (f': one PR labelled {label}, which merges first' if label else '')
    x = rules.finding('main.red', f'{branch} {wf}', f'{f["count"]} run(s) red in a row since {f["since"] or "?"} '
                      f'({f["head"][:8]}), newest run {f["newest"]}; failed: {failed}', nxt)
    x['top'] = True
    return x, failed, nxt


def failed_lines(jobs):
    """'job: failed step, ...' for each failed job (the summary job that only repeats the others left out)."""
    out = []
    for j in jobs:
        if j['conclusion'] not in RED:
            continue
        steps = [s for s, c in j['steps'] if c in RED]
        if steps == ['Require every job to pass']:
            continue
        out.append(f'{j["name"]}: {", ".join(steps) or "failed"}')
    return out


def check(gh, r, branch, rs, now, write, notify, errors):
    """Findings for the red workflows of one repository; tells `mainRed.threadId` through `notify(thread, request id,
    text)` (None: T3 not configured) when `write`. Keeps its state in rs['mainRed']."""
    mr, repo = r['mainRed'], r['repo']
    st = rs['mainRed'] if isinstance(rs.get('mainRed'), dict) else {}
    rs['mainRed'] = st
    etags = st.get('etag') if isinstance(st.get('etag'), dict) else {}
    streaks = st.get('streaks') if isinstance(st.get('streaks'), dict) else {}
    st['etag'], st['streaks'] = etags, streaks
    findings = []
    for wf in mr['workflows']:
        try:
            runs = snapshot.branch_runs(gh, repo, wf, branch, etags, PAGE)
        except GhError as e:
            errors.append(f'main runs of {wf} ({e})')
            runs = None
        state, reds, complete = verdict(runs) if runs is not None else (None, [], False)
        if state != 'red':
            if state == 'green':
                streaks.pop(wf, None)
                continue
            e_ = _entry(streaks.get(wf))            # unknown now: the red line stays until a run says green
            if e_ is None:
                streaks.pop(wf, None)
            elif _finding(branch, wf, e_, mr.get('fixLabel')):
                findings.append(_finding(branch, wf, e_, mr.get('fixLabel'))[0])
            continue
        old = _entry(streaks.get(wf))
        sid = reds[-1]['id'] if complete or not old else old['id']
        if not old or old['id'] != sid:
            old = {'id': sid, 'at': now, 'sent': [], 'jobs': {}}
        streaks[wf] = old
        newest = reds[0]
        nk = f'{newest["id"]}:{newest.get("attempt") or 1}'     # a run's newest attempt: its own failed steps
        if old['jobs'].get('key') != nk:
            try:
                old['jobs'] = {'key': nk, 'run': str(newest['id']),
                               'lines': failed_lines(snapshot.run_jobs(gh, repo, newest['id']))}
            except GhError as e:
                errors.append(f'jobs of main run {newest["id"]} ({e})')
        since = reds[-1].get('created') or ''
        count = f'{len(reds)}{"" if complete else "+"}'
        old['facts'] = {'count': count, 'since': since, 'head': str(reds[-1].get('head') or ''),
                        'newest': str(newest['id'])}
        f, failed, nxt = _finding(branch, wf, old, mr.get('fixLabel'))
        findings.append(f)
        thread = mr.get('threadId')
        if not write or not thread:
            continue
        remind = mr['remindMinutes']
        n = int((now - old['at']) // (remind * 60)) if remind else 0
        rid = request_id(r['name'], wf, sid, n)
        if rid in old['sent']:
            if old.get('refused') == rid:           # stays in the report while this message is the one due
                errors.append(f'main red: T3 refused the message ({old.get("refusedCode")})')
            continue
        if notify is None:
            errors.append('main red: no T3 client (no "server" in the config, or it could not be made); '
                          'nobody was told')
            continue
        text = (f'caretaker: {branch} of {repo} is red. Workflow {wf}: {count} run(s) red in a row since '
                f'{since or "?"}; newest https://github.com/{repo}/actions/runs/{newest["id"]}. Failed: {failed}. '
                f'Next: {nxt}.'
                + (f' Still red after {round((now - old["at"]) / 60)} min.' if n else ''))
        try:
            got = notify(thread, rid, text[:1500])
        except Exception as e:      # noqa: T3 down or the client could not be made: asked again next run, same id
            errors.append(f'main red: T3 not told ({type(e).__name__}: {str(e)[:120]})')
            continue
        # a refusal (thread gone, bad id) is in the report; this request id is not tried again either way
        old['sent'] = (old['sent'] + [rid])[-SENT_KEEP:]
        if not isinstance(got, dict) or got.get('state') != 'sent':
            old['refused'], old['refusedCode'] = rid, str(got.get('code') if isinstance(got, dict) else got)[:80]
            errors.append(f'main red: T3 refused the message ({old["refusedCode"]})')
    for wf in [w for w in streaks if w not in mr['workflows']]:
        streaks.pop(wf)
    for wf in [w for w in etags if w not in mr['workflows']]:
        etags.pop(wf)
    return findings
