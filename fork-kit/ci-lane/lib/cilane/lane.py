"""One tick of the own CI lane (fork-kit/ci-lane/README.md): heads in, jobs out, one shadow check per head.

The journal (state.json) holds the open heads and their jobs, keyed by commit, `<part>:<shard>` and attempt. The
check runs on GitHub are the lasting record: a head the journal does not know is first looked up there, so a lost
journal is rebuilt (from our check and the launcher's units of it) and nothing runs twice. A check of ours that
GitHub has completed is never changed to another conclusion, so a journal older than GitHub's record cannot undo it.

What a check can never claim: `success` needs the full commit id, a trusted head (the fleet's trust rule), a job this
lane started itself (by the launcher, under a name of this head, part and run), and for every planned job a records
file of that commit, call, shard and run in which every owed test has a complete, passing record. The check is posted
`in_progress` before any job starts, so a crash leaves "not passed". A real test failure is posted `failure` at once,
and nothing turns it into a pass. A job that cannot finish (start refused three times, its unit gone, its lease out)
is lost: one retry, then Actions counts for that part (`neutral`, never `success`).
"""
import datetime, json, re, subprocess

from . import plan as plans
from .github import ApiError

SHA = re.compile(r'[0-9a-f]{40}')
NEW_PER_TICK = 3            # heads planned per tick: each is a few reads and a check post
START_TRIES = 3             # a start the launcher refuses this many times is lost
HISTORY = 500               # finished heads kept for the parity report
CANCEL_TRIES = 5
GENERATIONS = 3             # checks of ours per commit: a cancelled head that is a head again gets a new one
WITNESS_MINUTES = 2         # a head with no Actions run to show who pushed it is asked again after this
REFUSED = 500               # untrusted heads remembered (not asked again)
FINAL = ('passed', 'failed', 'fallback')
TRUST_PATH = '.github/fork-fleet.json'
# The required checks: the commit's merge queue config names them (required_checks, head_check). The lane never posts
# one of them; a commit without that file or key keeps these names (#1157).
QUEUE_PATH = '.github/fork-pr-queue.json'
DEFAULT_REQUIRED = frozenset({'fork-ci-result', 'head_check'})
EVENTS = ('push', 'pull_request')

QUERY = '''query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner
    defaultBranchRef { name target { ... on Commit { oid } } }
    pullRequests(states: OPEN, first: 100, orderBy: {field: UPDATED_AT, direction: DESC}) {
      totalCount
      nodes { number isCrossRepository headRefName headRefOid headRepository { nameWithOwner } author { login } }
    }
  }
}'''


def iso(when):
    return when.astimezone(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def parse_iso(text):
    try:
        return datetime.datetime.strptime(text, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


class LaunchError(Exception):
    pass


class TrustError(Exception):
    pass


class Launcher:
    """The fleet launcher's lane verbs (README, The launcher's side): argv is the config's `launch` (with sudo)."""

    def __init__(self, argv, run=subprocess.run, timeout=120):
        self.argv, self.run, self.timeout = list(argv), run, timeout

    def _call(self, verb, name, stdin=''):
        try:
            r = self.run([*self.argv, verb, name], input=stdin, capture_output=True, text=True,
                         timeout=self.timeout)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            raise LaunchError(f'{verb} {name}: {type(e).__name__}: {e}') from None
        if r.returncode != 0:
            raise LaunchError(f'{verb} {name}: exit {r.returncode}: {(r.stderr or "").strip()[-300:]}')
        return r.stdout or ''

    def start(self, name, sha, job, run):
        lines = [f'FORK_LANE_SHA={sha}', f'FORK_LANE_PART={job.part}', f'FORK_LANE_SHARD={job.shard}/{job.of}',
                 f'FORK_LANE_ATTEMPT={run}']
        self._call('lane-start', name, ''.join(f'{line}\n' for line in lines))

    def result(self, name):
        out = self._call('lane-result', name).strip()
        try:
            got = json.loads(out)
        except ValueError:
            raise LaunchError(f'lane-result {name}: not JSON') from None
        if not isinstance(got, dict) or got.get('state') not in ('running', 'done', 'error', 'gone'):
            raise LaunchError(f'lane-result {name}: no state')
        # The whole commit lane-start checked (the NAME holds only its first 12 hex): the caller matches it.
        if got['state'] != 'gone' and not isinstance(got.get('sha'), str):
            raise LaunchError(f'lane-result {name}: no commit')
        if got['state'] == 'done' and type(got.get('exit')) is not int:
            raise LaunchError(f'lane-result {name}: done without an exit code')
        return got

    def stop(self, name):
        self._call('stop', name)


def run_number(generation, attempt):
    """The launcher's attempt (FORK_LANE_ATTEMPT, the records' run_attempt): 1 and 2 for a commit's first check,
    3 and 4 for its second, 5 and 6 for its third, so no run of a new check meets a unit name of an old one."""
    return 2 * (generation - 1) + attempt


def unit_name(sha, job, run):
    """The launcher's NAME (lane-<sha:12>-<part>-<shard>-<run>): this head, part, shard and run."""
    return f'lane-{sha[:12]}-{job.part}-{job.shard}-{run}'


def _int(value):
    return type(value) is int      # never a bool: True == 1


def _strings(value):
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def record_problems(r):
    """fork-ci-tests.cjs's recordProblems for one result: what keeps it from being a pass (empty: a pass)."""
    out = []
    if not _int(r.get('status')) or r['status'] != 0:
        out.append(f'status {r.get("status")!r}')
    tests, skipped = r.get('tests'), r.get('skipped')
    names = r.get('skipped_tests') if r.get('skipped_tests') is not None else []
    allowed = r.get('allowed') if r.get('allowed') is not None else []
    if not _int(tests):
        out.append('no test count')
        return out
    if not _int(skipped) or tests - skipped <= 0:
        out.append(f'ran no test ({tests} found, {skipped!r} skipped)')
    if not _strings(names) or len(names) != skipped or len(set(names)) != len(names):
        out.append('a skip without a name of its own')
    elif not _strings(allowed) or set(names) != set(allowed):
        out.append('skipped other tests than it declares')
    failed = r.get('failed')
    if failed is not None and (not _int(failed) or failed != 0):
        out.append(f'{failed!r} failed')
    return out


def judge(result, sha, job, run):
    """(state, why) of a finished job from the launcher's answer. Only a complete record of this very run passes;
    a record of any other shape fails, and never stops the tick."""
    try:
        return _judge(result, sha, job, run)
    except Exception as e:  # noqa: BLE001: whatever the job wrote, it is never a pass and never wedges the lane
        return 'failed', f'records: cannot be read ({type(e).__name__})'


def _judge(result, sha, job, run):
    if result.get('sha') != sha:
        return 'failed', f'the unit ran {str(result.get("sha"))[:60]!r}, not {sha!r}'
    code = result.get('exit')
    if not _int(code) or code != 0:
        return 'failed', f'exit {code!r}'
    rec = result.get('records')
    if not isinstance(rec, dict):
        return 'failed', 'exit 0 without a records file'
    for key, value in (('v', 1), ('run_attempt', run)):
        if not _int(rec.get(key)) or rec[key] != value:
            return 'failed', f'records: {key} is {rec.get(key)!r}, not {value!r}'
    for key, value in (('sha', sha), ('job', f'lane-{job.part}')):
        if not isinstance(rec.get(key), str) or rec[key] != value:
            return 'failed', f'records: {key} is {str(rec.get(key))[:60]!r}, not {value!r}'
    call, want = rec.get('call'), {'parts': list(job.args), 'shard': f'{job.shard}/{job.of}'}
    if not isinstance(call, dict) or set(call) != set(want) or not _strings(call.get('parts')) \
            or call['parts'] != want['parts'] or call.get('shard') != want['shard']:
        return 'failed', f'records: not of the call {" ".join(job.args)} shard {want["shard"]}'
    owed, results = rec.get('owed'), rec.get('results')
    if not _strings(owed) or not owed or len(set(owed)) != len(owed):
        return 'failed', 'records: no owed tests'
    if not isinstance(results, list) or not all(isinstance(r, dict) and isinstance(r.get('key'), str)
                                                for r in results):
        return 'failed', 'records: a result without a key'
    keys = [r['key'] for r in results]
    if len(set(keys)) != len(keys):
        return 'failed', 'records: two results for one test'
    missing = [k for k in owed if k not in set(keys)]
    if missing:
        return 'failed', f'records: {len(missing)} owed test(s) with no result ({", ".join(missing[:3])})'
    extra = [k for k in keys if k not in set(owed)]
    if extra:
        return 'failed', f'records: {len(extra)} result(s) of tests not owed ({", ".join(extra[:3])})'
    bad = [(r['key'], p) for r in results for p in record_problems(r)[:1]]
    if bad:
        return 'failed', f'records: {len(bad)} failed ({", ".join(f"{k}: {p}" for k, p in bad[:3])})'
    return 'passed', f'{len(owed)} tests'


def lose(job, why, log, sha):
    """One retry, then Actions counts for this part."""
    if job['attempt'] == 1:
        job.update(attempt=2, state='queued', name=None, tries=0, why=f'lost ({why}); one retry')
        log(f'LOST {sha[:12]} {job["key"]}: {why}; retry (attempt 2)')
    else:
        job.update(state='fallback', why=f'lost twice ({why}): Actions counts for this part')
        log(f'ALERT {sha[:12]} {job["key"]}: lost twice ({why}); Actions counts for it')


def read_trust(text, repo):
    """The fleet's trust rule from .github/fork-fleet.json (at the default branch's tip): who may run on the fleet."""
    try:
        data = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        data = None
    if not isinstance(data, dict) or str(data.get('repository', '')).lower() != repo.lower():
        raise TrustError(f'{TRUST_PATH}: not the fleet config of {repo}')
    t = data.get('trusted')
    if not isinstance(t, dict) or not all(_strings(t.get(k)) and t.get(k) for k in
                                          ('actors', 'workflows', 'push_branches')):
        raise TrustError(f'{TRUST_PATH}: trusted needs actors, workflows and push_branches')
    sync = data.get('upstream_sync')
    prefix = sync.get('tag_prefix') if isinstance(sync, dict) else None
    if sync is not None and (not isinstance(prefix, str) or not prefix):
        raise TrustError(f'{TRUST_PATH}: upstream_sync without a tag_prefix')
    return {'actors': t['actors'], 'workflows': t['workflows'], 'pushBranches': t['push_branches'],
            'syncPrefix': prefix}


def snapshot(data, repo, actors):
    """{sha: {branch, what, main}} of the heads that may be trusted (the default branch's tip; heads of pull
    requests from branches of this repository opened by a trusted actor), and whether the list is whole (every
    open PR was read). Who pushed each head is checked once, before it is planned (Lane.witness)."""
    r = data.get('repository') if isinstance(data, dict) else None
    if not isinstance(r, dict) or str(r.get('nameWithOwner', '')).lower() != repo.lower():
        raise ApiError(f'GraphQL for {repo}: no such repository in the answer')
    heads = {}
    default = r.get('defaultBranchRef') or {}
    tip = (default.get('target') or {}).get('oid')
    if isinstance(tip, str) and SHA.fullmatch(tip):
        heads[tip] = {'branch': default.get('name'), 'what': 'main', 'main': True}
    prs = r.get('pullRequests') or {}
    nodes = prs.get('nodes') if isinstance(prs.get('nodes'), list) else []
    for n in nodes:
        if not isinstance(n, dict) or n.get('isCrossRepository') is not False:
            continue        # a pull request from another fork is never run here
        if str((n.get('headRepository') or {}).get('nameWithOwner', '')).lower() != repo.lower():
            continue
        if (n.get('author') or {}).get('login') not in actors:
            continue        # the fleet's rule: a pull request opened by a trusted actor
        sha = n.get('headRefOid')
        if isinstance(sha, str) and SHA.fullmatch(sha) and sha not in heads:
            heads[sha] = {'branch': n.get('headRefName'), 'what': f'PR #{n.get("number")}', 'main': False}
    whole = type(prs.get('totalCount')) is int and prs['totalCount'] <= len(nodes)
    return heads, whole


def default_tip(data):
    r = data.get('repository') if isinstance(data, dict) else None
    tip = (((r or {}).get('defaultBranchRef') or {}).get('target') or {}).get('oid')
    return tip if isinstance(tip, str) and SHA.fullmatch(tip) else None


def summary(head):
    rows = ['| Part | Attempt | Result | Time | Note |', '| --- | --- | --- | --- | --- |']
    for key, job in sorted(head['jobs'].items()):
        secs = f'{job["seconds"]:.0f} s' if isinstance(job.get('seconds'), (int, float)) else ''
        rows.append(f'| `{key}` | {job["attempt"]} | {job["state"]} | {secs} | {job.get("why") or ""} |')
    for name, why in head.get('left', []):
        rows.append(f'| `{name}` | | on Actions | | {why} |')
    return '\n'.join(rows)


def verdict(head):
    """(conclusion, title) of a head whose jobs are all final."""
    states = [j['state'] for j in head['jobs'].values()]
    if 'failed' in states:
        return 'failure', f'{states.count("failed")} of {len(states)} parts failed'
    if head.get('note'):
        return 'neutral', head['note']
    if not states:
        return 'neutral', 'no part of the plan runs on this lane'
    if 'fallback' in states:
        return 'neutral', f'{states.count("fallback")} part(s) lost twice: Actions counts for them'
    return 'success', f'all {len(states)} parts passed'


class Lane:
    def __init__(self, cfg, gh, launcher, state, now, log, save=None):
        self.cfg, self.gh, self.launcher, self.state, self.now, self.log = cfg, gh, launcher, state, now, log
        self.save = save or (lambda: None)      # writes the journal: after each change GitHub or a unit holds
        self.rate_limited = False
        for key, empty in (('heads', {}), ('history', []), ('waiting', {}), ('refused', {})):
            state.setdefault(key, empty)

    @property
    def heads(self):
        return self.state['heads']

    def api_error(self, e, what):
        self.log(f'ERROR {what}: {e}')
        if getattr(e, 'rate_limited', False):
            self.rate_limited = True        # nothing more asks GitHub this tick (the parity reads neither)
        return 1

    def tick(self):
        """One pass. Errors of one head or job are logged and left for the next tick; returns how many there were.
        A rate limit stops every later GitHub call of this tick."""
        errors = self.collect()
        errors += self.finish()             # a failure is posted at once, before anything else asks GitHub
        if self.rate_limited:
            return errors
        try:
            data = self.gh.graphql(QUERY, dict(zip(('owner', 'name'), self.cfg['repo'].split('/'))))
            trust = self.trust(default_tip(data))
            current, whole = snapshot(data, self.cfg['repo'], trust['actors'])
        except (ApiError, TrustError) as e:
            current, whole = None, False
            errors += self.api_error(e, 'heads')
        if current is not None:
            errors += self.supersede(current, whole)
            if not self.rate_limited:
                errors += self.adopt(current, whole, trust)
        errors += self.start()
        if not self.rate_limited:
            errors += self.finish()
        return errors

    def trust(self, tip):
        """The trust rule at the default branch's tip, read again only when the tip moves."""
        if tip is None:
            raise TrustError('no default branch tip in the answer')
        kept = self.state.get('trust')
        if isinstance(kept, dict) and kept.get('tip') == tip and isinstance(kept.get('rule'), dict):
            return kept['rule']
        rule = read_trust(self.gh.file_at(TRUST_PATH, tip), self.cfg['repo'])
        self.state['trust'] = {'tip': tip, 'rule': rule}
        return rule

    # -- running jobs ---------------------------------------------------------------------------------------------
    def collect(self):
        errors, changed = 0, False
        for sha, head in self.heads.items():
            for job in head['jobs'].values():
                if job['state'] != 'running':
                    continue
                spec = self.job_spec(head, job)
                try:
                    got = self.launcher.result(job['name'])
                except LaunchError as e:
                    errors += 1
                    self.log(f'ERROR {sha[:12]} {job["key"]}: {e}')
                    got = {'state': 'running', 'sha': sha}      # cannot tell: the lease decides
                lease = parse_iso(job.get('lease'))
                if got['state'] != 'gone' and got.get('sha') != sha:
                    # The same 12 hex, another commit's unit (issue #1188): never this job's answer.
                    lose(job, f'its unit is of another commit ({str(got.get("sha"))[:60]})', self.log, sha)
                elif got['state'] == 'error':
                    lose(job, 'its setup failed (no checkout, or a tool missing): no test ran', self.log, sha)
                elif got['state'] == 'done':
                    job['state'], job['why'] = judge(got, sha, spec, self.run_of(head, job))
                    started = parse_iso(job.get('started'))
                    job['seconds'] = (self.now - started).total_seconds() if started else None
                    self.log(f'{job["state"].upper()} {sha[:12]} {job["key"]} attempt {job["attempt"]}: {job["why"]}')
                elif got['state'] == 'gone':
                    lose(job, 'its unit is gone without a result', self.log, sha)
                elif lease is None or self.now >= lease:
                    try:
                        self.launcher.stop(job['name'])
                    except LaunchError as e:
                        errors += 1
                        self.log(f'ERROR {sha[:12]} {job["key"]}: stop after the lease: {e}')
                    lose(job, 'its lease ran out' if lease else 'no lease it can read', self.log, sha)
                else:
                    continue
                changed = True
        if changed:
            self.save()
        return errors

    def job_spec(self, head, job):
        part, shard = job['key'].rsplit(':', 1)
        return plans.Job(part, int(shard), job['of'], job['check'], job['step'], job['args'])

    def run_of(self, head, job):
        return run_number(head['generation'], job['attempt'])

    # -- GitHub's check: the lasting record -----------------------------------------------------------------------
    def complete(self, head, conclusion, title):
        """Completes the head's check, unless GitHub has it completed with another conclusion already: that one is
        kept (a journal older than GitHub's record, a restored or a lost one, never changes a posted verdict).
        Returns the conclusion the check has."""
        got = self.gh.check(head['check'], self.cfg['appId'])
        if got.get('status') == 'completed' and got.get('conclusion') != conclusion:
            self.log(f'KEPT {head["sha"][:12]} ({head["what"]}): GitHub has {got.get("conclusion")}; '
                     f'not changed to {conclusion}')
            return got.get('conclusion')
        self.gh.update_check(head['check'], {
            'status': 'completed', 'conclusion': conclusion, 'completed_at': iso(self.now),
            'output': {'title': title, 'summary': summary(head)}})
        return conclusion

    # -- heads --------------------------------------------------------------------------------------------------
    def supersede(self, current, whole):
        """A head that is no longer a trusted head (a new push, a closed PR) stops: its jobs are stopped and its
        check is cancelled. Heads outside an incomplete PR list are left alone (cannot tell). A head being cancelled
        is retried each tick until GitHub took the cancel, even if it is a head again by then (it is then planned
        anew: a new check)."""
        errors = 0
        branches = {h['branch']: sha for sha, h in current.items()}
        for sha, head in list(self.heads.items()):
            if head['state'] != 'cancelling':
                if sha in current:
                    continue
                moved = branches.get(head['branch']) not in (None, sha)
                if not (whole or moved or head['main']):
                    continue
                for job in head['jobs'].values():
                    if job['state'] == 'running':
                        try:
                            self.launcher.stop(job['name'])
                        except LaunchError as e:
                            errors += 1
                            self.log(f'ERROR {sha[:12]} {job["key"]}: stop: {e}')
                    if job['state'] not in FINAL:
                        job.update(state='cancelled', why='superseded')
                head['state'] = 'cancelling'
                self.save()
            if self.rate_limited:
                continue
            try:
                kept = self.complete(head, 'cancelled', 'superseded: no longer a head')
            except ApiError as e:
                errors += self.api_error(e, f'{sha[:12]}: cancel its check')
                head['cancelTries'] = head.get('cancelTries', 0) + 1
                if head['cancelTries'] >= CANCEL_TRIES:
                    del self.heads[sha]
                    self.log(f'ALERT {sha[:12]}: its check could not be cancelled {CANCEL_TRIES} times; let go '
                             '(still in progress on GitHub: a head again, it is rebuilt from it)')
                self.save()
                continue
            del self.heads[sha]
            self.save()
            self.log(f'CANCELLED {sha[:12]} ({head["what"]}): no longer a head'
                     f'{"" if kept == "cancelled" else f"; its check stays {kept}"}')
        return errors

    def adopt(self, current, whole, trust):
        errors, new = 0, 0
        if whole:       # the full list: what is no longer a head is no longer waited for or refused
            for key in ('waiting', 'refused'):
                self.state[key] = {s: v for s, v in self.state[key].items() if s in current}
        order = sorted(current.items(), key=lambda kv: not kv[1]['main'])     # the default branch first
        for sha, h in order:
            if sha in self.heads or self.finished(sha) or sha in self.state['refused']:
                continue
            asked = parse_iso((self.state['waiting'].get(sha) or {}).get('asked'))
            if asked and self.now - asked < datetime.timedelta(minutes=WITNESS_MINUTES):
                continue
            if new >= NEW_PER_TICK or self.rate_limited:
                break
            new += 1
            try:
                self.plan_head(sha, h, trust)
            except ApiError as e:
                errors += self.api_error(e, f'{sha[:12]} ({h["what"]})')
            except LaunchError as e:
                errors += 1
                self.log(f'ERROR {sha[:12]} ({h["what"]}): rebuild: {e}')
        return errors

    def finished(self, sha):
        return any(entry['sha'] == sha for entry in self.state['history'])

    def remember(self, entry):
        self.state['history'].append(entry)
        del self.state['history'][:-HISTORY]
        self.save()

    def refuse(self, sha, h, why):
        self.state['refused'][sha] = why
        self.state['waiting'].pop(sha, None)
        if len(self.state['refused']) > REFUSED:
            for old in list(self.state['refused'])[:-REFUSED]:
                del self.state['refused'][old]
        self.log(f'REFUSED {sha[:12]} ({h["what"]}): {why}; never run here')
        self.save()

    def witness(self, sha, h, trust):
        """The fleet's trust rule for who pushed the head: the Actions runs of its trusted workflow on this commit
        (push or pull_request) were all started and triggered by trusted actors, from this repository; a push only
        to a push branch, and never by the upstream sync (its tag). Returns None (trusted), 'wait' (no such run
        yet) or why not."""
        repo = self.cfg['repo'].lower()
        runs = [r for r in self.gh.actions_runs(sha) if r.get('head_sha') == sha and r.get('event') in EVENTS
                and r.get('path') in trust['workflows']]
        if not runs:
            return 'wait'
        for r in runs:
            for who in ('actor', 'triggering_actor'):
                login = (r.get(who) or {}).get('login')
                if login not in trust['actors']:
                    return f'run {r.get("id")}: {who} {login!r} is not a trusted actor'
            for side in ('head_repository', 'repository'):
                if str((r.get(side) or {}).get('full_name', '')).lower() != repo:
                    return f'run {r.get("id")}: its {side} is another repository'
            if r['event'] == 'push' and r.get('head_branch') not in trust['pushBranches']:
                return f'run {r.get("id")}: a push to {r.get("head_branch")!r}'
        if any(r['event'] == 'push' for r in runs) and trust['syncPrefix'] \
                and self.gh.ref_exists(f'tags/{trust["syncPrefix"]}{sha}'):
            return 'pushed by the upstream sync: upstream code runs on GitHub-hosted runners only'
        return None

    def required(self, sha):
        """None, or why the lane posts nothing on this commit: its check name is one of the commit's required checks
        (QUEUE_PATH's required_checks and head_check; DEFAULT_REQUIRED without that file or key), or that file cannot
        be read. A check of ours under a required name would be the newest run of it, and the merge command holds a
        head whose newest one is not by GitHub Actions."""
        text = self.gh.file_at(QUEUE_PATH, sha)
        names = DEFAULT_REQUIRED
        if text is not None:
            try:
                q = json.loads(text)
            except ValueError:
                q = None
            checks = q.get('required_checks', list(DEFAULT_REQUIRED)) if isinstance(q, dict) else None
            if not isinstance(checks, list) or not all(isinstance(c, str) for c in checks) \
                    or not isinstance(q.get('head_check', ''), str):
                return f'{QUEUE_PATH} at this commit cannot be read, so its required checks are unknown'
            names = {*checks, *([q['head_check']] if 'head_check' in q else [])}
        if self.cfg['checkName'] in names:
            return f'the lane\'s check name {self.cfg["checkName"]!r} is a required check of this commit ({QUEUE_PATH})'
        return None

    def plan_head(self, sha, h, trust):
        """Who pushed it, then GitHub (a check of ours means this head was taken before), then the plan, then the
        check in progress, and only then the head with its queued jobs."""
        why = self.witness(sha, h, trust)
        if why == 'wait':
            if sha not in self.state['waiting']:
                self.log(f'WAIT {sha[:12]} ({h["what"]}): no Actions run shows who pushed it yet')
            self.state['waiting'][sha] = {'asked': iso(self.now)}
            return
        if why is not None:
            return self.refuse(sha, h, why)
        why = self.required(sha)
        if why is not None:
            return self.refuse(sha, h, why)
        self.state['waiting'].pop(sha, None)
        ours = sorted(self.gh.our_checks(sha, self.cfg['checkName'], self.cfg['appId']),
                      key=lambda c: c.get('id') if type(c.get('id')) is int else 0)
        newest = ours[-1] if ours else None
        check, generation, rebuild = None, 1, False
        if newest is not None and newest.get('status') == 'completed':
            if newest.get('conclusion') != 'cancelled' or len(ours) >= GENERATIONS:
                why = (f'its check is complete on GitHub ({newest.get("conclusion")})'
                       if newest.get('conclusion') != 'cancelled' else f'cancelled {len(ours)} times')
                self.remember({'sha': sha, 'what': h['what'], 'finished': iso(self.now), 'conclusion': 'adopted',
                               'jobs': {}, 'actions': 'none'})
                self.log(f'KNOWN {sha[:12]} ({h["what"]}): {why}; nothing runs again')
                return
            generation = len(ours) + 1      # cancelled (superseded), and a head again: a new check, new runs
        elif newest is not None:
            check, generation, rebuild = newest['id'], len(ours), True     # in progress, no journal: rebuilt
        text = self.gh.file_at(plans.PATH, sha)
        note, jobs, left, workflow = None, [], [], None
        if text is None:
            note = f'no {plans.PATH} at this commit: Actions counts'
        else:
            try:
                p = plans.parse(text)
                jobs, left, workflow = p.jobs, p.left, p.workflow
                if self.cfg['checkName'] in p.checks:
                    note, jobs = f'the lane\'s check name {self.cfg["checkName"]!r} is an Actions check of the ' \
                                 'plan: nothing runs (Actions counts)', []
            except plans.PlanError as e:
                note = f'the plan cannot be read ({e}): Actions counts'
        head = {'sha': sha, 'branch': h['branch'], 'what': h['what'], 'main': h['main'], 'seen': iso(self.now),
                'state': 'open', 'note': note, 'left': left, 'check': check, 'workflow': workflow,
                'generation': generation,
                'jobs': {j.key: {'key': j.key, 'of': j.of, 'check': j.actions_check, 'step': j.step,
                                 'args': list(j.args), 'attempt': 1, 'state': 'queued', 'name': None, 'tries': 0,
                                 'why': None} for j in jobs}}
        if rebuild:
            for j in jobs:
                head['jobs'][j.key].update(self.rebuilt(sha, generation, j))
        body = {'status': 'in_progress', 'started_at': iso(self.now),
                'output': {'title': 'running on the own lane (shadow)', 'summary': summary(head)}}
        if check is not None:
            self.gh.update_check(check, body)
        else:
            head['check'] = self.gh.create_check({'name': self.cfg['checkName'], 'head_sha': sha,
                                                  'external_id': f'ci-lane:{sha}:{generation}', **body})
        self.heads[sha] = head
        self.save()
        self.log(f'PLANNED {sha[:12]} ({h["what"]}): {len(jobs)} job(s), check {generation}'
                 f'{" (rebuilt)" if rebuild else ""}{"; " + note if note else ""}')

    def rebuilt(self, sha, generation, spec):
        """A job of a head whose journal was lost, from the launcher's units of this check: its attempt 2 unit if
        there is one, else its attempt 1 unit, as it is (running: kept, its lease from now; done: judged, so a
        failure stays a failure; error: lost, so the retry, or Actions after attempt 2); with neither, the one retry. A
        unit the lane stopped (lease out, superseded) is `gone` by the launcher's contract, so it is never judged:
        lost, like one that never started. A unit of another commit (the same 12 hex) is none. A lookup that fails
        stops the rebuild (next tick)."""
        for attempt in (2, 1):
            name = unit_name(sha, spec, run_number(generation, attempt))
            got = self.launcher.result(name)
            if got['state'] == 'gone' or got.get('sha') != sha:
                continue
            if got['state'] == 'error':
                why = 'its setup failed (no checkout, or a tool missing): no test ran'
                if attempt == 1:
                    return {'attempt': 2, 'why': f'lost ({why}); one retry'}
                self.log(f'ALERT {sha[:12]} {spec.key}: lost twice ({why}); Actions counts for it (read again)')
                return {'attempt': 2, 'state': 'fallback', 'name': name,
                        'why': f'lost twice ({why}): Actions counts for this part'}
            if got['state'] == 'running':
                lease = self.now + datetime.timedelta(minutes=self.cfg['leaseMinutes'])
                return {'attempt': attempt, 'state': 'running', 'name': name, 'started': iso(self.now),
                        'lease': iso(lease), 'why': 'its unit, found again after the journal was lost'}
            if got['state'] == 'done':
                state, why = judge(got, sha, spec, run_number(generation, attempt))
                self.log(f'{state.upper()} {sha[:12]} {spec.key} attempt {attempt}: {why} (read again)')
                return {'attempt': attempt, 'state': state, 'name': name, 'seconds': None, 'why': why}
        self.log(f'LOST {sha[:12]} {spec.key}: no unit of this check left (never started, gone or stopped); '
                 'retry (attempt 2, read again)')
        return {'attempt': 2, 'why': 'retry: the journal had lost this head'}

    # -- starting and finishing ---------------------------------------------------------------------------------
    def start(self):
        errors = 0
        running = sum(j['state'] == 'running' for h in self.heads.values() for j in h['jobs'].values())
        order = sorted(self.heads.items(), key=lambda kv: (not kv[1]['main'], kv[1]['seen']))
        for sha, head in order:
            if head['state'] != 'open' or not head.get('check'):
                continue        # never a job before its check is in progress
            for key in sorted(head['jobs']):
                job = head['jobs'][key]
                if job['state'] != 'queued' or running >= self.cfg['maxJobs']:
                    continue
                spec = self.job_spec(head, job)
                run = self.run_of(head, job)
                name = unit_name(sha, spec, run)
                try:
                    self.launcher.start(name, sha, spec, run)
                    how = 'STARTED'
                except LaunchError as e:
                    if not self.there(name, sha):
                        errors += 1
                        job['tries'] += 1
                        self.log(f'ERROR {sha[:12]} {key}: {e}')
                        if job['tries'] >= START_TRIES:
                            lose(job, f'start refused {START_TRIES} times', self.log, sha)
                        self.save()
                        continue
                    how = 'ADOPTED'
                lease = self.now + datetime.timedelta(minutes=self.cfg['leaseMinutes'])
                job.update(state='running', name=name, started=iso(self.now), lease=iso(lease))
                self.save()
                running += 1
                self.log(f'{how} {sha[:12]} {key} attempt {job["attempt"]} as {name}')
        return errors

    def there(self, name, sha):
        """A refused start whose unit is there all the same: a start that went through before the tick that made it
        could write its journal (stopped half-way). The name is this commit, part, shard and run (of this check), and
        only this lane starts lane units, so it is this job: adopted (its lease from now), never started twice; unless
        it ran another commit with the same 12 hex (then not there: the refusal counts). A lookup that fails: not
        there either."""
        try:
            got = self.launcher.result(name)
            return got['state'] in ('running', 'done', 'error') and got.get('sha') == sha
        except LaunchError:
            return False

    def finish(self):
        """A head with a failed job gets `failure` at once (its other jobs still run, for the parity report); a head
        whose jobs are all final gets its verdict and moves to the history."""
        errors = 0
        for sha, head in list(self.heads.items()):
            if self.rate_limited:
                break
            if head['state'] != 'open' or not head.get('check'):
                continue
            states = [j['state'] for j in head['jobs'].values()]
            done = all(s in FINAL for s in states)
            if not done and ('failed' not in states or head.get('posted')):
                continue
            conclusion, title = verdict(head) if done else (
                'failure', f'{states.count("failed")} of {len(states)} parts failed (the others still run)')
            try:
                kept = self.complete(head, conclusion, title)
            except ApiError as e:
                errors += self.api_error(e, f'{sha[:12]}: post its verdict')
                continue
            if not done:
                head['posted'] = kept
                self.save()
                self.log(f'FAILED {sha[:12]} ({head["what"]}): {kept} posted: {title}')
                continue
            del self.heads[sha]
            self.remember({
                'sha': sha, 'what': head['what'], 'finished': iso(self.now), 'conclusion': kept,
                'workflow': head.get('workflow'),
                'jobs': {k: {'state': j['state'], 'seconds': j.get('seconds'), 'check': j['check'],
                             'step': j['step']} for k, j in head['jobs'].items()},
                # a verdict GitHub did not take (it kept another) is no parity sample: this journal was not its
                'actions': None if kept == conclusion else 'none', 'actionsTries': 0})
            self.log(f'DONE {sha[:12]} ({head["what"]}): {kept}: {title}')
        return errors
