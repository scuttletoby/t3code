"""caretaker: keeps issues, boards, branches, the agent queue and handoff files in step with the work, every few
minutes, with no model calls (fork-kit/caretaker/README.md).

  caretaker run [--config FILE] [--dry-run]     one cycle (the timer's command); --dry-run writes nothing
  caretaker status [--config FILE]              the last cycle's numbers
  caretaker prune [--config FILE] [--repo NAME] [--write [--max N]]
                                                branch and tag pruning now: a dry run that lists (and arms) the plan,
                                                or with --write the real deletes of what the last pass planned
                                                (at most --max N, default prune.maxPerPass; the rest wait)
  caretaker worktrees GLOB...                   the branches the checkouts here hold, as `git worktree list
                                                --porcelain` (for a "command" worktree source on another machine)
  caretaker pins GLOB... [--names GLOB...]      the pinned text here: each file a GLOB matches, each path a --names
                                                GLOB matches; fails if any glob matches nothing (for a
                                                "command" pin source on another machine)
  caretaker report [--ssh 'SSH COMMAND' GLOB... [--pins GLOB]... [--pin-names GLOB]... [--gather-as USER:GROUP]]
                                                send that list (and with --pins/--pin-names what `caretaker pins`
                                                prints for them) to the caretaker's machine (an agent machine's
                                                reporter; the ssh key there is pinned to `caretaker receive NAME`);
                                                no arguments: "ssh", "globs", "pins" and "pinNames" from
                                                ~/.config/caretaker/report.json; --gather-as (root only): read
                                                the list and pins as USER with GROUP alone, send them as root (the
                                                pc-agents kit's reporter: the key never in USER's processes)
  caretaker receive NAME [--config FILE]        store the list or pins arriving on stdin for "report" source NAME

Exit 0 done (or another run holds the lock), 1 a repository or board could not be read, 2 bad config."""
import argparse, json, os, re, shlex, subprocess, sys, time, urllib.parse
try:
    import fcntl
except ImportError:      # Windows: only `worktrees` and `report` run there (no lock, no config)
    fcntl = None

from . import apply as applymod, docs, mainred, onrelease, prune, report, rules, snapshot
from .gh import Gh, GhError
from .work import Work

DEFAULT_CONFIG = '~/.config/caretaker/config.json'
REPORT_CONFIG = '~/.config/caretaker/report.json'
STUCK = {'conflict': 'report', 'red': 'report', 'green': 'report', 'idle': 'report', 'graceMinutes': 30,
         'idleHours': 72, 'writerHours': 6, 'maxPerRun': 2,
         'infra': 'report', 'infraSteps': rules.INFRA_STEPS, 'flakyTests': [], 'maxReruns': 5,
         'summaryJobs': rules.SUMMARY_JOBS}
EVERY = {'run': 5, 'board': 10, 'docs': 15, 'full': 1440, 'heartbeat': 60, 'merged': 30, 'prune': 5}
MERGED_DAYS, FULL_DAYS = 3, 21


class ConfigError(Exception):
    pass


def expand(p):
    return os.path.expanduser(p) if isinstance(p, str) else p


def filler_config(command):
    """Follow the same --config, environment and default paths as slot-filler add."""
    path = os.environ.get('SLOT_FILLER_CONFIG')
    for i, arg in enumerate(command):
        if arg == '--config':
            if i + 1 == len(command):
                raise ConfigError('missing filler --config path')
            path = command[i + 1]
        elif arg.startswith('--config='):
            path = arg.partition('=')[2]
    if path == '':
        raise ConfigError('empty filler config path')
    return expand(os.path.expandvars(path or '~/.config/slot-filler/config.json'))


def load_config(path):
    try:
        with open(path) as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        raise ConfigError(f'{path}: {e}')
    if not isinstance(cfg, dict):
        raise ConfigError(f'{path}: not an object')
    if cfg.get('mode') not in ('shadow', 'write'):
        raise ConfigError('"mode" must be "shadow" or "write"')
    cfg['stateDir'] = expand(cfg.get('stateDir') or '~/.local/state/caretaker')
    cfg['every'] = dict(EVERY, **(cfg.get('every') or {}))
    cfg.setdefault('maxClosingScale', 1)
    cfg.setdefault('minRemaining', {'core': 1500, 'graphql': 1000})
    apps = cfg.setdefault('actionsGhAs', [])
    if not isinstance(apps, list) or not all(isinstance(x, str) and snapshot.NAME.fullmatch(x) for x in apps):
        raise ConfigError('"actionsGhAs" must be a list of OWNER/NAME')
    cfg.setdefault('aliases', {})
    cfg['runnerAlert'] = dict({'hours': 6, 'jobs': 3}, **(cfg.get('runnerAlert') or {}))
    names, repos = set(), []
    for r in cfg.get('repos') or []:
        if not isinstance(r, dict) or not snapshot.NAME.match(r.get('repo') or ''):
            raise ConfigError('each of "repos" needs "repo": OWNER/NAME')
        if not isinstance(r.get('name'), str) or not r['name'].replace('-', '').isalnum() or r['name'] in names:
            raise ConfigError(f'{r["repo"]}: "name" must be a unique short name (letters, digits, -)')
        names.add(r['name'])
        r['stuck'] = dict(STUCK, **(r.get('stuck') or {}))
        for k in ('conflict', 'red', 'green', 'idle'):
            if r['stuck'][k] not in ('report', 'queue'):
                raise ConfigError(f'{r["name"]}: stuck.{k} must be "report" or "queue"')
        if r['stuck']['infra'] not in ('report', 'rerun'):
            raise ConfigError(f'{r["name"]}: stuck.infra must be "report" or "rerun"')
        try:
            for p_ in [r['stuck']['infraSteps'], r['stuck']['summaryJobs']] + list(r['stuck']['flakyTests']):
                re.compile(p_)
        except (re.error, TypeError) as e:
            raise ConfigError(f'{r["name"]}: stuck.infraSteps / flakyTests: {e}')
        if any(r['stuck'][k] == 'queue' for k in ('conflict', 'red', 'green', 'idle')) and not (
                isinstance(r.get('writer'), dict) and r['writer'].get('parentThreadId')):
            raise ConfigError(f'{r["name"]}: a stuck kind set to "queue" needs writer.parentThreadId')
        r.setdefault('skipLabels', [])
        r.setdefault('ownerLabel', 'status:needs-owner-decision')
        r.setdefault('parkedLabels', ['parked'])
        if not isinstance(r['parkedLabels'], list) or not all(isinstance(x, str) and x for x in r['parkedLabels']):
            raise ConfigError(f'{r["name"]}: parkedLabels must be a list of label names')
        r.setdefault('protectedBranches', [])
        r.setdefault('deleteMergedBranches', False)
        r.setdefault('closeDelivered', False)
        r.setdefault('issueState', False)
        r.setdefault('linkLines', False)
        r.setdefault('cancelFinishedQueueItems', False)
        mr = r.get('mainRed')
        if mr is not None:
            wfs = mr.get('workflows') if isinstance(mr, dict) else None
            if not isinstance(wfs, list) or not wfs or not all(
                    isinstance(w, str) and mainred.WORKFLOW.match(w) for w in wfs):
                raise ConfigError(f'{r["name"]}: mainRed.workflows must list workflow file names (name.yml)')
            mr.setdefault('remindMinutes', 120)
            if not isinstance(mr['remindMinutes'], int) or mr['remindMinutes'] < 0:
                raise ConfigError(f'{r["name"]}: mainRed.remindMinutes must be 0 (never) or more minutes')
            for k in ('threadId', 'fixLabel'):
                if mr.get(k) is not None and (not isinstance(mr[k], str) or not mr[k]):
                    raise ConfigError(f'{r["name"]}: mainRed.{k} must be text')
        if r.get('onRelease') is not None:
            try:
                onrelease.check_config(r['name'], r['onRelease'])
            except ValueError as e:
                raise ConfigError(str(e))
        repos.append(r)
    if not repos:
        raise ConfigError('"repos" is empty')
    cfg['repos'] = repos
    by_name = {r['name'] for r in repos}
    allow = {r['repo'].lower() for r in repos}
    for b in cfg.get('boards') or []:
        if b.get('ownerType') not in ('user', 'organization') or not b.get('owner') or not isinstance(
                b.get('number'), int):
            raise ConfigError('each board needs ownerType (user|organization), owner and number')
        if b.get('reportTo') not in by_name:
            raise ConfigError(f'board {b.get("owner")}/{b.get("number")}: reportTo must name a repo entry')
        if not b.get('repos') or any(x.lower() not in allow for x in b['repos']):
            raise ConfigError(f'board {b["owner"]}/{b["number"]}: "repos" must list configured repositories only')
        s = b.setdefault('status', {})
        s.setdefault('field', 'Status')
        s.setdefault('done', 'Done')
        s.setdefault('inProgress', 'In Progress')
        s.setdefault('ready', 'Ready')
        s.setdefault('promoteFrom', ['', 'Ready'])
        s.setdefault('keepWhenClosed', [])
        b.setdefault('claimHours', 24)
        b.setdefault('releaseClaims', False)
        b['name'] = f'{b["owner"]}-{b["number"]}'
    cfg.setdefault('boards', [])
    for d in cfg.get('docs') or []:
        if not isinstance(d.get('path'), str) or d.get('reportTo') not in by_name:
            raise ConfigError('each docs entry needs "path" and "reportTo" (a repo entry name)')
        if d.get('fix', 'report') not in ('report', 'queue'):
            raise ConfigError(f'docs {d["path"]}: fix must be "report" or "queue"')
        d['path'] = expand(d['path'])
    cfg.setdefault('docs', [])
    f = cfg.get('filler') or {}
    if f:
        if not (
            isinstance(f.get('command'), list)
            and all(isinstance(c, str) for c in f['command'])
            and f.get('queueDir')
            and f.get('stateDir')
        ):
            raise ConfigError('"filler" needs command (a list), queueDir and stateDir')
        f['configSource'] = filler_config(f['command'])
        f['queueDir'], f['stateDir'] = expand(f['queueDir']), expand(f['stateDir'])
        for key in ('backlogDir', 'briefTemplates'):
            if key in f:
                if not isinstance(f[key], str) or not f[key].strip():
                    raise ConfigError(f'"filler.{key}" must be a non-empty path')
                f[key] = expand(os.path.expandvars(f[key]))
    cfg['filler'] = f
    try:
        prune.check_config(cfg, repos)
    except prune.PruneConfigError as e:
        raise ConfigError(str(e))
    return cfg


class T3:
    """The slot filler's question to T3 (GET /api/fork/delegate): each parent thread's children."""

    def __init__(self, server):
        import t3_api
        self.c = t3_api.Client(server.get('url'), expand(server.get('tokenFile')), server.get('timeoutSeconds', 60))

    def notify(self, thread, request_id, text):
        return self.c.notify(thread, request_id, text)

    def children(self, parent):
        status, data = self.c._call('GET', '/api/fork/delegate?parentThreadId=' + urllib.parse.quote(parent, safe=''))
        # A deleted or archived parent still lists its children. The client raises on transport,
        # authentication and server failures, which are not a refusal for a single parent.
        if status in (400, 404, 409) and isinstance(data, dict) and data.get('state') == 'refused':
            return data
        if status != 200:
            raise RuntimeError(f'HTTP {status} {data.get("code") if isinstance(data, dict) else ""}')
        return data


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save(path, data):
    tmp = path + '.part'
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.write('\n')
    os.replace(tmp, path)


def _due(st, key, minutes, now):
    return now - (st.get(key) or 0) >= minutes * 60 - 30


def _ci_read(gh, r, prs, rs, state, now, errs):
    """Red heads: ({PR number: (rerun, again)} for those whose finished runs failed before their tests ran
    (rules.plan_ci; only with stuck.infra 'rerun'), {PR number: [names of its failed runs]}: the failing checks a red
    writer is keyed by, {PR number: [names of its runs not finished]}: a red writer waits for them). A run attempt's jobs are read once (cached in the state by run and attempt); a job log only
    when the repository names known flaky tests. Infra failures are kept per runner for the runner alert."""
    st, repo, skip = r['stuck'], r['repo'], set(r['skipLabels'])
    cache, used, out, failing, running = rs.get('ci') or {}, set(), {}, {}, {}
    etags = rs.get('runsEtag') if isinstance(rs.get('runsEtag'), dict) else {}
    heads = set()
    seen_jobs = {e.get('job') for e in state['runnerEvents']}
    for pr in prs:
        if (pr['checks'] not in ('FAILURE', 'ERROR') or pr['fork'] or r['ownerLabel'] in pr['labels']
                or rules.parked(pr, r.get('parkedLabels') or ())
                or any(l in skip for l in pr['labels'])):
            continue
        try:
            heads.add(pr['head'])
            runs = snapshot.head_runs(gh, repo, pr['head'], etags)
            failing[pr['number']] = sorted({x['name'] for x in runs if x['status'] == 'completed'
                                            and x['conclusion'] in rules.FAILED})
            busy = sorted({x['name'] for x in runs if x['status'] != 'completed'})
            if busy:
                running[pr['number']] = busy
            if st['infra'] != 'rerun':
                continue
            causes = {}
            for run_ in runs:
                if run_['status'] != 'completed' or run_['conclusion'] not in rules.FAILED:
                    continue
                k = f'{run_["id"]}:{run_["attempt"]}'
                if k not in cache:
                    cs, jobs = [], snapshot.run_jobs(gh, repo, run_['id'])
                    for j in jobs:
                        c = rules.job_cause(j, st['infraSteps'])
                        if c == 'real' and st['flakyTests']:
                            c = rules.job_cause(j, st['infraSteps'], st['flakyTests'],
                                                snapshot.job_log(gh, repo, j['id']))
                        cs.append(c)
                        if c == 'infra' and j['id'] not in seen_jobs:
                            seen_jobs.add(j['id'])
                            state['runnerEvents'].append({'t': now, 'runner': j['runner'], 'repo': r['name'],
                                                          'pr': pr['number'], 'job': j['id']})
                    cache[k] = rules.drop_summaries(jobs, cs, st['summaryJobs'])
                used.add(k)
                causes[run_['id']] = cache[k]
            v = rules.plan_ci(runs, causes)
            if v and v[1] and not v[0]:
                # failed again: a paused runner service or billing stop needs the owner, not a writer (one log read
                # per run attempt)
                sk = f'{v[1][0]["id"]}:{v[1][0]["attempt"]}:stop'
                if sk not in cache:
                    j = next((j for j in snapshot.run_jobs(gh, repo, v[1][0]['id'])
                              if j['conclusion'] in rules.FAILED), None)
                    m = re.search(rules.NEEDS_OWNER, snapshot.job_log(gh, repo, j['id']) if j else '')
                    cache[sk] = re.sub(r'^\S+Z |##\[error\]|https?://\S+', '', m.group(0)).strip()[:160] if m else ''
                used.add(sk)
                if cache[sk]:
                    v = {'stop': cache[sk]}
            if v:
                out[pr['number']] = v
        except GhError as e:
            errs.append(f'CI runs of #{pr["number"]} ({e})')
    rs['ci'] = {k: v for k, v in cache.items() if k in used}
    rs['runsEtag'] = {k: v for k, v in etags.items() if k in heads}
    return out, failing, running


def _log_prune_errors(state, got):
    previous = state.get('pruneErrors')
    if not isinstance(previous, dict):
        previous = {}
    grouped, current = {}, {}
    for name, result in got.items():
        for error in result['errors']:
            reason = ' '.join(error.split())
            # A stale report stays the same while the previous pass's timestamp advances.
            reason = re.sub(r'came before the previous pass \([\dT:Z-]+\)', 'came before the previous pass', reason)
            grouped.setdefault(reason, set()).add(name)
    for reason, names in grouped.items():
        repos = ', '.join(sorted(names))
        if len(repos) > 160:
            repos = repos[:157] + '...'
        key = applymod.digest(reason)
        current[key] = f'{repos}: {reason.partition(":")[0]}'[:480]
        if key not in previous:
            print(f'caretaker: prune {repos}: {reason}'[:512], file=sys.stderr)
    # A changed reason for the same source replaces the old one without announcing a recovery.
    gone = {v for k, v in previous.items() if k not in current and isinstance(v, str)}
    for source in sorted(gone - set(current.values())):
        print(f'caretaker: prune cleared {source}', file=sys.stderr)
    state['pruneErrors'] = current


def cycle(cfg, gh, work, now, dry_run=False, run=None):
    """One cycle over every repository, board and file. Returns the run summary (also written to status.json)."""
    sd = cfg['stateDir']
    state = _load(os.path.join(sd, 'state.json'), {})
    state.setdefault('repos', {})
    state.setdefault('boards', {})
    state.setdefault('runnerEvents', [])
    write = cfg['mode'] == 'write' and not dry_run
    if not dry_run and state.get('mode') != cfg['mode']:
        # a new mode (shadow -> write) reads everything again at once: a shadow run's full scan, board and file
        # reads planned writes it could not do, and its timers must not hold them back for a day
        for rs_ in state['repos'].values():
            rs_.pop('lastFull', None)
        for bs_ in state['boards'].values():
            bs_.pop('last', None)
        state.get('docs', {}).pop('last', None)
        state['mode'] = cfg['mode']
    journal = applymod.Journal(os.path.join(sd, 'journal.jsonl'))
    kw = {'run': run} if run else {}
    ap = applymod.Applier(gh, journal, write, cfg['filler'], sd, now=lambda: now, **kw)
    summary = {'at': applymod.iso(now), 'mode': cfg['mode'] if not dry_run else 'dry-run', 'repos': {}, 'boards': {}, 'plan': []}
    findings = {r['name']: [] for r in cfg['repos']}
    errors = {r['name']: [] for r in cfg['repos']}
    open_by_repo = {}
    ctxs = {}

    def do(actions, ctx, name):
        out, results = summary['repos'][name], []
        for a in actions:
            res, words = ap.apply(a, ctx)
            out[res] = out.get(res, 0) + 1
            summary['plan'].append({'repo': name, 'type': a['type'], 'key': a['key'], 'result': res, 'words': words})
            if a['type'].startswith('queue.') and res == 'skip' and words.startswith('slot filler'):
                # the filler refused or failed: a person sees it (the caretaker asks again on a later run)
                ref = a.get('name') or (f'#{a["pr"]}' if a.get('pr') else a['key'])
                findings[name].append(rules.finding('queue.failed', ref, words.strip().splitlines()[-1][:200],
                                                    'check the slot filler', False))
            results.append(res)
        return results

    for r in cfg['repos']:
        name, repo = r['name'], r['repo']
        rs = state['repos'].setdefault(name, {})
        for k in ('seen', 'queued', 'docQueued', 'leave'):
            rs.setdefault(k, {})
        rs['leave'] = {k: v for k, v in rs['leave'].items() if now - v < 60 * 86400}
        summary['repos'][name] = {}
        ctx = {'cfg': r, 'repo': repo, 'queued': rs['queued'], 'docQueued': rs['docQueued'], 'owned': {},
               'leave': rs['leave'], 'work': work}
        ctxs[name] = ctx
        actions = []
        if r.get('onRelease'):
            findings[name] += onrelease.check(gh, r, rs, write, errors[name])
        try:
            default, prs, mark = snapshot.open_prs(gh, repo)
            open_by_repo[repo.lower()] = prs
        except GhError as e:
            errors[name].append(f'open PRs ({e})')
            continue
        if r.get('mainRed'):
            t3 = getattr(work, 't3', None)
            findings[name] += mainred.check(gh, r, default, rs, now, write, t3.notify if t3 else None, errors[name])
        ci, failing, running = (_ci_read(gh, r, prs, rs, state, now, errors[name])
                                if r['stuck']['infra'] == 'rerun' or r['stuck']['red'] == 'queue' else ({}, {}, {}))
        a, f, keys = rules.plan_prs(r, prs, work, rs['seen'], rs['queued'], now, ci, failing, running)
        rs['seen'] = {k: v for k, v in rs['seen'].items() if k in keys}
        rs['queued'] = {k: v for k, v in rs['queued'].items() if now - v['at'] < 14 * 86400}
        ctx['queued'] = rs['queued']
        reruns = [x for x in a if x['type'] == 'ci.rerun'][:r['stuck']['maxReruns']]
        a = [x for x in a if x['type'] != 'ci.rerun']
        writers = reruns + a[:r['stuck']['maxPerRun']]
        for extra in a[r['stuck']['maxPerRun']:]:
            f.append(rules.finding(f'pr.{extra["kind"]}', f'#{extra["pr"]}', f'{extra["words"]}; nobody works on '
                                   'it', 'a writer is queued on a later run', True))
        findings[name] += f
        actions += writers
        full = _due(rs, 'lastFull', cfg['every']['full'], now)
        days = FULL_DAYS if full else MERGED_DAYS
        # the merged scan (pages of merged PRs and the issues they close) only when a PR was merged or a merged PR
        # changed since the last scan, the last scan planned writes, or every.merged minutes passed
        if not full and mark is not None and rs.get('mergedMark') == mark and not _due(
                rs, 'mergedScanAt', cfg['every']['merged'], now):
            kept = rs.get('mergedFindings')
            findings[name] += [x for x in kept if isinstance(x, dict)] if isinstance(kept, list) else []
        else:
            rs.pop('mergedMark', None)
            try:
                merged, complete = snapshot.merged_prs(gh, repo, applymod.iso(now - days * 86400),
                                                       max_pages=30 if full else 8)
                nums = rules.issue_numbers(r, merged)
                stored = {int(k) for k in (rs.get('openDelivered') or {})}
                issues = snapshot.items(gh, repo, nums | stored) if nums | stored else {}
                a, f = rules.plan_merged(r, merged, issues, prs, default, now, rs['leave'])
                seen_refs = {x['ref'] for x in f}
                # delivered-but-open issues from older scans stay listed until closed or the next full scan
                keep = {} if full else {k: v for k, v in (rs.get('openDelivered') or {}).items()
                                        if f'#{k}' not in seen_refs and issues.get(int(k))
                                        and not issues[int(k)]['closed']}
                for x in f:
                    if x['kind'] == 'issue.delivered-open':
                        keep[x['ref'][1:]] = x
                rs['openDelivered'] = keep
                f += [v for k, v in keep.items() if f'#{k}' not in seen_refs]
                findings[name] += f
                actions += a
                if full and complete:
                    rs['lastFull'] = now
                if complete:
                    # planned writes are checked by a fresh scan on the next run; a scan that plans none is kept
                    rs['mergedFindings'], rs['mergedScanAt'] = f, now
                    if mark is not None and not a:
                        rs['mergedMark'] = mark
                if not complete:
                    errors[name].append('merged PRs: only part read (page cap)')
            except GhError as e:
                errors[name].append(f'merged PRs ({e})')
        if r['cancelFinishedQueueItems'] and cfg['filler'] and work.live is not None:
            entries = work.queued_for_closed(repo)
            if entries:
                try:
                    st = snapshot.items(gh, repo, {n for _p, _i, n in entries})
                    mt = {}
                    for p, _i, _n in entries:
                        try:
                            mt[p] = os.path.getmtime(p)
                        except OSError:
                            pass
                    actions += rules.plan_queue_cancel(entries, st, mt)
                except GhError as e:
                    errors[name].append(f'queue PRs ({e})')
        actions, f, held = rules.bulk_guard(actions, cfg['maxClosingScale'])
        findings[name] += f
        summary['plan'] += [{'repo': name, 'type': a['type'], 'key': a['key'], 'result': 'held',
                             'words': json.dumps({k: v for k, v in a.items() if k not in ('type', 'key')})[:300]}
                            for a in held]
        do(actions, ctx, name)

    # a runner that keeps losing its network: named in the report of the repository it failed most in
    state['runnerEvents'] = [e for e in state['runnerEvents'] if now - e.get('t', 0) < 86400]
    ra = cfg.get('runnerAlert') or {'hours': 6, 'jobs': 3}
    for runner, count, refs in rules.plan_runners(state['runnerEvents'], now, ra['hours'], ra['jobs']):
        homes = [x.split('#')[0] for x in refs]
        home = max((n for n in findings if n in homes), key=homes.count, default=None)
        if home:
            findings[home].append(rules.finding('ci.runner', f'runner {runner}', f'{count} jobs failed before their '
                                                f'tests ran in {ra["hours"]} h ({", ".join(refs[:8])})',
                                                'check its network, or take it out of the pool'))

    # ------------------------------------------------------------------------------------------------- boards
    for b in cfg['boards']:
        bs = state['boards'].setdefault(b['name'], {})
        bs.setdefault('owned', {})
        if not _due(bs, 'last', cfg['every']['board'], now):
            findings[b['reportTo']] += bs.get('findings') or []
            continue
        to = b['reportTo']
        try:
            meta = snapshot.board(gh, b)
        except (GhError, ValueError) as e:
            errors[to].append(f'board {b["number"]} ({e})')
            continue
        bctx = dict(ctxs[to], board={'id': meta['id'], 'field': meta['field'], 'cfg': b}, owned=bs['owned'])
        a, f = rules.plan_board(b, meta, b['repos'], open_by_repo, work, bs['owned'], now)
        bs['findings'] = f
        bs['last'] = now
        findings[to] += f
        summary['boards'][b['name']] = {'items': len(meta['items']), 'planned': len(a), 'findings': len(f)}
        do(a, bctx, to)

    # ------------------------------------------------------------------------------------------------- docs
    ds = state.setdefault('docs', {})
    if cfg['docs'] and _due(ds, 'last', cfg['every']['docs'], now):
        per, want = [], {}
        for d in cfg['docs']:
            home = next(x for x in cfg['repos'] if x['name'] == d['reportTo'])
            try:
                lines = docs.read_lines(d['path'])
            except OSError as e:
                errors[d['reportTo']].append(f'{os.path.basename(d["path"])} unreadable ({e.strerror})')
                continue
            c = docs.candidates(lines, home['repo'], cfg['aliases'])
            per.append((d, home, c))
            for _i, _t, rs_ in c:
                for repo, n in rs_:
                    want.setdefault(repo.lower(), set()).add(n)
        known, allow = {}, {x['repo'].lower(): x['repo'] for x in cfg['repos']}
        for repo_l, nums in want.items():
            if repo_l not in allow:
                continue            # only configured repositories are read; refs elsewhere keep their line
            try:
                got = snapshot.items(gh, allow[repo_l], nums)
            except GhError as e:
                errors[cfg['repos'][0]['name']].append(f'doc refs ({e})')
                continue
            for n, it in got.items():
                known[(repo_l, n)] = it
        ds['findings'] = {}
        for d, home, c in per:
            st = docs.stale(c, known)
            if not st:
                continue
            base = os.path.basename(d['path'])
            f = rules.finding('doc.stale', base, f'{len(st)} line(s) call closed or merged work still open (first: '
                              f'line {st[0]["line"]})', 'tidy the file')
            if d.get('fix') == 'queue':
                rs = state['repos'][home['name']]
                dig = applymod.digest(json.dumps([s['text'] for s in st]))
                prev = rs['docQueued'].get(base) or {}
                if prev.get('digest') == dig or now - (prev.get('at') or 0) < 86400:
                    f['handled'] = True
                    f['text'] += '; a tidy writer was queued'
                else:
                    res = do([{'type': 'queue.doc', 'key': f'doc:{base}:{dig[:12]}', 'path': d['path'], 'name': base,
                               'fileKey': applymod.file_key(d['path']), 'digest': dig, 'lines': st}],
                             ctxs[home['name']], home['name'])
                    f['handled'] = res[0] in ('done', 'would')
            ds['findings'].setdefault(d['reportTo'], []).append(f)
        ds['last'] = now
    for to, f in (ds.get('findings') or {}).items():
        if to in findings:
            findings[to] += f

    # ------------------------------------------------------------------------------------------------- prune
    if cfg.get('prune') and _due(state, 'pruneAt', cfg['every']['prune'], now):
        try:
            got = prune.run_pass(cfg, gh, work, now, write and cfg['prune']['mode'] == 'write', save=not dry_run)
        except Exception as e:      # pruning is one part; the rest of the pass and the report go on
            print(f'caretaker: prune stopped: {type(e).__name__}: {e}', file=sys.stderr)
            got = {r['name']: {'errors': ['stopped'], 'planned': [], 'deleted': [],
                               'skipped': []} for r in cfg['repos'] if r.get('prune')}
        else:
            _log_prune_errors(state, got)
        for n, v in got.items():     # the report may be public: a count only (the details name local folders)
            if v['errors']:
                errors[n].append(f'prune: {len(v["errors"])} problem(s), see prune-plan.json on the caretaker host')
            summary['repos'][n]['prune'] = {k: len(v[k]) for k in ('planned', 'deleted', 'skipped')}
        if not dry_run:
            state['pruneAt'] = now

    # ------------------------------------------------------------------------------------------------- reports
    done_24h = journal.since(now - 86400) + [
        dict(x, type='prune.' + ('tag' if x.get('ref', '').startswith('tags/') else 'branch'))
        for x in applymod.Journal(os.path.join(sd, 'prune.jsonl')).since(now - 86400) if x.get('result') == 'deleted']
    for r in cfg['repos']:
        name = r['name']
        rs = state['repos'][name]
        mine = [x for x in done_24h if x.get('repo') == r['repo']]
        text, dig = report.render(name, summary['mode'], findings[name], mine, errors[name], now,
                                  cfg['every']['run'])
        with open(os.path.join(sd, f'report-{name}.md'), 'w') as fh:
            fh.write(text)
        s = summary['repos'][name]
        s['findings'] = len([x for x in findings[name] if not x['handled']])
        s['inHand'] = len([x for x in findings[name] if x['handled']])
        s['errors'] = errors[name]
        issue = r.get('reportIssue')
        if write and issue and (rs.get('reportHash') != dig or _due(rs, 'reportAt', cfg['every']['heartbeat'], now)):
            try:
                rs['reportCommentId'] = report.publish(gh, r['repo'], issue, name, text, rs.get('reportCommentId'))
                rs['reportHash'], rs['reportAt'] = dig, now
                s['reported'] = True
            except GhError as e:
                s['errors'].append(f'report ({e})')
    summary['gh'] = dict(gh.calls)
    if not dry_run:
        _save(os.path.join(sd, 'state.json'), state)
    _save(os.path.join(sd, 'plan.json' if not write else 'last-run.json'), summary)
    return summary


CARETAKER_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__)))), 'bin',
                             'caretaker')


def gather_ids(who):
    """(uid, gid) of USER:GROUP for --gather-as; KeyError or ValueError when either is unknown."""
    import grp, pwd
    user, group = who.split(':')
    return pwd.getpwnam(user).pw_uid, grp.getgrnam(group).gr_gid


def gathered(ids, args):
    """What `caretaker ARGS` prints, run as ids (uid, gid) with no other group: root's reporter reads the agent's
    checkouts only through a process of that user (git there never runs as root), and keeps the key and the ssh
    client in its own (the user can neither signal nor read them). OSError when it fails or prints more than a
    report may hold; its error goes to this one's stderr."""
    p = subprocess.Popen([sys.executable, '-I', '-B', CARETAKER_BIN, *args], stdout=subprocess.PIPE, cwd='/',
                         user=ids[0], group=ids[1], extra_groups=[])
    with p:
        out = p.stdout.read(prune.MAX_REPORT + 1)
        if len(out) > prune.MAX_REPORT:
            p.kill()
            raise OSError(f'caretaker {args[0]} printed more than {prune.MAX_REPORT} bytes')
    if p.returncode:
        raise OSError(f'caretaker {args[0]} as uid {ids[0]} failed (exit {p.returncode})')
    return out.decode('utf-8', 'replace')


def main(argv=None):
    ap = argparse.ArgumentParser(prog='caretaker')
    ap.add_argument('command', choices=('run', 'status', 'prune', 'worktrees', 'pins', 'report', 'receive'))
    ap.add_argument('globs', nargs='*', help='worktrees, report: checkout folder globs on this machine; '
                                             'pins: pin file and folder globs; receive: the machine name')
    ap.add_argument('--ssh', help='report: the ssh command to the caretaker\'s machine (one string)')
    ap.add_argument('--repo')
    ap.add_argument('--write', action='store_true')
    ap.add_argument('--max', type=int)
    ap.add_argument('--config', default=DEFAULT_CONFIG)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--names', nargs='+', default=[], help='pins: globs whose matching paths are the pin')
    ap.add_argument('--pins', action='append', default=[], metavar='GLOB', help='report: pin file globs to send too')
    ap.add_argument('--pin-names', action='append', default=[], metavar='GLOB',
                    help='report: globs whose matching paths are pins, sent too')
    ap.add_argument('--gather-as', metavar='USER:GROUP',
                    help='report (root): read the list and pins as USER with GROUP alone, send them as root')
    a = ap.parse_intermixed_args(argv)
    if a.command in ('worktrees', 'pins'):     # for a "command" source on another machine: no config, no lock
        if not a.globs and not (a.command == 'pins' and a.names):
            print(f'caretaker {a.command}: give one or more globs', file=sys.stderr)
            return 2
        try:
            sys.stdout.write(prune.worktrees_text(a.globs) if a.command == 'worktrees' else
                             prune.local_pin_text(a.globs, a.names) + '\n')
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f'caretaker {a.command}: {e}', file=sys.stderr)
            return 1
        return 0
    if a.command == 'report':        # an agent machine's reporter: nothing is sent when the list cannot be read
        # any argument: all of them come from the command
        if not (a.globs or a.ssh or a.pins or a.pin_names or a.gather_as):
            try:
                with open(expand(REPORT_CONFIG)) as f:
                    rc = json.load(f)
                a.ssh, a.globs = rc['ssh'], rc['globs']
                a.pins, a.pin_names = rc.get('pins') or [], rc.get('pinNames') or []
                if not isinstance(a.pins, list) or not isinstance(a.pin_names, list):
                    raise TypeError('"pins" and "pinNames" must be lists of globs')
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
                print(f'caretaker report: {REPORT_CONFIG}: {e}', file=sys.stderr)
                return 2
        if not a.globs or not isinstance(a.ssh, str) or not a.ssh or not all(
                isinstance(g, str) for g in list(a.pins) + list(a.pin_names)):
            print('caretaker report: give --ssh and one or more checkout folder globs', file=sys.stderr)
            return 2
        cmd = [os.path.expanduser(w) for w in shlex.split(a.ssh)] + ['receive']

        def send(payload, what):
            # bytes: a text pipe on Windows would turn each newline into CRLF
            p = subprocess.run(cmd, input=payload, capture_output=True,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))  # Windows: no console flash
            if p.returncode != 0:
                why = (p.stderr or p.stdout).decode(errors='replace').strip()[-300:]
                print(f'caretaker report: {what}: {why} (exit {p.returncode})', file=sys.stderr)
            return p.returncode == 0
        if a.gather_as:
            try:
                as_who = gather_ids(a.gather_as)
            except (KeyError, ValueError) as e:
                print(f'caretaker report: --gather-as {a.gather_as}: {e}', file=sys.stderr)
                return 2
        ok = True
        try:
            text = gathered(as_who, ['worktrees', *a.globs]) if a.gather_as else prune.worktrees_text(a.globs)
        except (OSError, subprocess.TimeoutExpired) as e:
            print(f'caretaker report: {e}; no worktree list sent', file=sys.stderr)
            ok = False
        else:
            ok = send(prune.payload(prune.REPORT_HEAD, text), 'worktrees')
        if a.pins or a.pin_names:    # pins not read here: an empty pins report, so they are unknown there at once
            try:
                pins = (gathered(as_who, ['pins', *a.pins, *(['--names', *a.pin_names] if a.pin_names else [])])
                        if a.gather_as else prune.local_pin_text(a.pins, a.pin_names) + '\n')
                if len(prune.payload(prune.PINS_HEAD, pins)) > prune.MAX_REPORT:
                    raise OSError(f'more than {prune.MAX_REPORT} bytes of pins')
            except (OSError, ValueError) as e:
                print(f'caretaker report: pins: {e}; sent as unreadable', file=sys.stderr)
                pins, ok = '', False
            ok = send(prune.payload(prune.PINS_HEAD, pins), 'pins') and ok
        return 0 if ok else 1
    if a.command == 'receive':
        if len(a.globs) != 1:
            print('caretaker receive: give the machine name', file=sys.stderr)
            return 2
    elif a.globs:
        ap.error('globs only go with "worktrees", "pins", "report" or "receive"')
    if a.gather_as and a.command != 'report':
        ap.error('--gather-as only goes with "report"')
    if a.names:
        ap.error('--names only goes with "pins"')
    if a.pins or a.pin_names:
        ap.error('--pins and --pin-names only go with "report"')
    try:
        cfg = load_config(expand(a.config))
    except ConfigError as e:
        print(f'caretaker: config {e}', file=sys.stderr)
        return 2
    sd = cfg['stateDir']
    os.makedirs(sd, mode=0o700, exist_ok=True)
    if a.command == 'receive':       # another machine's pinned ssh command: no lock (one rename, read whole)
        try:
            n = prune.receive(os.path.join(sd, 'machines'), (cfg.get('prune') or {}).get('worktrees') or [],
                              a.globs[0], sys.stdin.buffer.read(prune.MAX_REPORT + 1), time.time(),
                              (cfg.get('prune') or {}).get('pins') or [])
        except (OSError, ValueError) as e:
            print(f'caretaker receive: {e}', file=sys.stderr)
            return 2
        print(f'caretaker receive: {a.globs[0]}: {n}')
        return 0
    if a.command == 'status':
        for f in ('last-run.json', 'plan.json'):
            p = os.path.join(sd, f)
            if os.path.exists(p):
                s = _load(p, {})
                print(f'{f}: {s.get("at")} mode {s.get("mode")}')
                for n, v in (s.get('repos') or {}).items():
                    print(f'  {n}: ' + json.dumps({k: v[k] for k in v if k != 'errors'}) +
                          (f' errors: {"; ".join(v["errors"])}' if v.get('errors') else ''))
        return 0
    fd = os.open(os.path.join(sd, 'run.lock'), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print('caretaker: another run holds the lock', file=sys.stderr)
            return 0
        gh = Gh(cfg.get('gh') or 'gh', actions_apps=cfg['actionsGhAs'], reserve=cfg['minRemaining'].get('core', 0))
        now = time.time()
        try:
            left = gh.remaining()
        except GhError as e:
            print(f'caretaker: GitHub not readable ({e}); nothing done', file=sys.stderr)
            return 1
        low = {k: v for k, v in left.items() if v <= cfg['minRemaining'].get(k, 0)}
        if low:
            print(f'caretaker: GitHub budget low ({low}); this run skipped', file=sys.stderr)
            _save(os.path.join(sd, 'skipped.json'), {'at': applymod.iso(now), 'left': left})
            return 0
        t3 = None
        if cfg.get('server'):
            try:
                t3 = T3(cfg['server'])
            except Exception as e:      # the client could not be made: nothing is known, Work fails closed
                print(f'caretaker: T3 client: {e}', file=sys.stderr)
        f = cfg['filler']
        parents = cfg.get('parents') or []
        work = Work(
            f.get('queueDir'),
            f.get('defaultRepo'),
            parents,
            t3,
            f.get('backlogDir'),
            f.get('briefTemplates'),
            f.get('stateDir'),
            f.get('configSource'),
        ).load()
        if a.command == 'prune':
            if not cfg.get('prune'):
                print('caretaker: no "prune" in the config', file=sys.stderr)
                return 2
            if a.repo and a.repo not in {r['name'] for r in cfg['repos'] if r.get('prune')}:
                print(f'caretaker: no repo entry {a.repo} with "prune"', file=sys.stderr)
                return 2
            if a.max is not None and a.max < 0:
                print('caretaker: --max must be 0 or more', file=sys.stderr)
                return 2
            got = prune.run_pass(cfg, gh, work, now, a.write, only=a.repo, max_n=a.max)
            print(prune.table(got))
            return 1 if any(v['errors'] for v in got.values()) else 0
        s = cycle(cfg, gh, work, now, dry_run=a.dry_run)
        line = ' '.join(f'{n}:{v.get("done", 0)}d/{v.get("would", 0)}w/{v.get("skip", 0)}s/'
                        f'{v.get("findings", 0)}f' for n, v in s['repos'].items())
        print(f'caretaker {s["mode"]}: {line}; gh {s["gh"]}; T3 {"ok" if work.live is not None else work.error}')
        # a part not read is in that repository's report; only "nothing could be read" is a failed run
        return 1 if all(any(e.startswith('open PRs') for e in v.get('errors') or []) for v in s['repos'].values()) \
            else 0
    finally:
        os.close(fd)
