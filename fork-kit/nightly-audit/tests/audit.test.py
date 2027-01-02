"""nightly-audit: whole nights against a stand-in GitHub, a real git repository and a stand-in slot filler. Each test is
one behaviour the state question asks about: run again, stop half-way, old or empty state.

  python3 -I -B fork-kit/nightly-audit/tests/audit.test.py
"""
import base64, contextlib, io, json, os, shutil, subprocess, sys, tempfile, unittest
from unittest.mock import patch
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.dirname(os.path.dirname(KIT))


def load(name, file):
    loader = SourceFileLoader(name, os.path.join(KIT, 'bin', file))
    mod = module_from_spec(spec_from_loader(name, loader))
    loader.exec_module(mod)
    return mod


na = load('nightly_audit', 'nightly-audit')
sys.path.insert(0, os.path.join(os.path.dirname(KIT), 'common'))
import daytime_review as dr  # noqa: E402  the gate the slot filler asks about the items this tool queues
installer = load('nightly_audit_install', 'nightly-audit-user-install')
REPO = 'o/demo'
FILLER = r'''
import json, os, sys
if sys.argv[1:] == ['audit-reviewers']:
    path = os.path.join(os.environ['NA_TEST_QUEUE'], '..', 'launches')
    launches = json.load(open(path)) if os.path.isfile(path) else {}
    print(json.dumps({i: launches[i] for i in json.load(sys.stdin) if i in launches}))
    sys.exit(0)
if sys.argv[1:] == ['tier-families', '-']:
    print(json.dumps({'audit-first': ['openai'], 'audit-second': ['google'], 'both': ['openai', 'google'],
                      'audit-write': ['openai'], 'mixed': ['claude', 'google']}))
    sys.exit(0)
queue = os.environ['NA_TEST_QUEUE']
there = lambda name: os.path.exists(os.path.join(queue, '..', name))
allow = '--allow-brief-refusal' in sys.argv
if allow and there('old-filler'):          # argparse's answer to an option it does not know
    print('slot-filler: error: unrecognized arguments: --allow-brief-refusal', file=sys.stderr)
    sys.exit(2)
if [a for a in sys.argv[1:-1] if a != '--allow-brief-refusal'] != ['--json', 'add']:   # its options before the command
    sys.exit(2)
item = json.load(open(sys.argv[-1]))
sys.path.insert(0, os.environ['NA_TEST_COMMON'])
import load_gate                            # the real slot filler's rule for a brief's text
gate = load_gate.found(open(item['brief']).read())
if gate:
    print(json.dumps({'id': item['id'], 'state': 'refused', 'why': load_gate.refusal('its brief', gate)}))
    sys.exit(3)
refuse = os.path.join(queue, '..', 'refuse')
if os.path.exists(refuse) and item['id'] in open(refuse).read().split():
    print(json.dumps({'id': item['id'], 'state': 'refused', 'why': 'test refusal'}))
    sys.exit(3)
warning = {}
if '~/.local/bin/tool' in open(item['brief']).read():      # only this machine has it: the others refuse the brief
    warning = {'warning': 'far refuses the brief: it names files\nonly this machine has'}
    if not allow or there('no-machine'):
        print(json.dumps({'id': item['id'], 'state': 'refused', 'why': warning['warning']}))
        sys.exit(3)
path = os.path.join(queue, item['id'] + '.json')
state = 'queued' if not os.path.exists(path) else 'already'
if state == 'queued':
    json.dump(item, open(path, 'w'))
print(json.dumps({'id': item['id'], 'state': state, **warning}))
'''


class FakeGitHub:
    """The GitHub API calls the tool makes, kept in memory."""

    def __init__(self, config):
        self.config, self.head, self.now = config, None, None
        self.issues, self.comments, self.labels, self.runs = [], {}, set(), []
        self.run_details, self.calls = True, []
        self.checks, self.notes = {}, {}    # a PR head's check runs, a check run's annotations
        self.files = {'.github/gate.json': {'review': {'rules': [  # the merge gate's rules: db/** needs two reviewers
            {'name': 'db', 'weight': 'critical', 'paths': ['db/**'], 'except_rules': ['db-notes']},
            {'name': 'db-notes', 'weight': 'light', 'paths': ['db/**/*.md']},
            {'name': 'code', 'weight': 'normal', 'paths': ['**']}]}}}

    def comment(self, issue, body, url, login='lens-bot'):
        got = self.comments.setdefault(issue, [])
        got.append({'body': body, 'html_url': url, 'user': {'login': login}, 'updated_at': self.now,
                    'issue_url': f'https://api.example.invalid/repos/{REPO}/issues/{issue}'})
        return got[-1]

    def run_for(self, wf, sha, conclusion=None, event='workflow_dispatch'):
        run = {'id': 100 + len(self.runs), 'wf': wf, 'head_sha': sha, 'event': event, 'created_at': self.now,
               'status': 'completed' if conclusion else 'queued', 'conclusion': conclusion,
               'html_url': f'https://example.invalid/run/{100 + len(self.runs)}'}
        self.runs.append(run)
        return run

    def finish_runs(self, conclusion):
        for r in self.runs:
            if r['status'] != 'completed':
                r.update(status='completed', conclusion=conclusion)

    def api(self, path, method='GET', body=None, ok404=False):
        self.calls.append((method, path))
        if path == 'user':
            return {'login': 'lens-bot'}          # the login this machine's gh (and so its lenses) runs as
        route, _, query = path.partition('?')
        q = dict(x.split('=', 1) for x in query.split('&') if x)
        parts = route.split('/')[3:]
        if parts == ['branches', 'main']:
            return {'commit': {'sha': self.head}}
        if parts[0] == 'contents':
            got = self.config if '/'.join(parts[1:]) == '.github/nightly-audit.json' else self.files.get('/'.join(parts[1:]))
            return None if got is None else {'content': base64.b64encode(json.dumps(got).encode()).decode()}
        if parts == ['issues'] and method == 'GET':
            want, creator = q.get('state', 'open'), q.get('creator', '').replace('%5B', '[').replace('%5D', ']')
            return [dict(i) for i in reversed(self.issues) if q.get('labels', '') in i['labels'] or not q.get('labels')
                    if want == 'all' or i['state'] == want if not creator or i.get('user', {}).get('login') == creator]
        if parts == ['issues']:
            i = dict(body, number=len(self.issues) + 1, state='open')
            self.issues.append(i)
            return i
        if parts == ['issues', 'comments']:     # the repository's comments by update time
            got = sorted((c for cs in self.comments.values() for c in cs if c['updated_at'] >= q['since']),
                         key=lambda c: c['updated_at'])
            return got[(int(q.get('page', 1)) - 1) * 100:][:100]
        if parts[0] == 'issues' and parts[-1] == 'comments':
            got = self.comments.setdefault(int(parts[1]), [])
            if method == 'POST':
                n = int(parts[1])
                return self.comment(n, body['body'], f'https://example.invalid/c/{n}-{len(got)}')
            return got
        if parts[0] == 'issues' and method == 'PATCH':
            self.issues[int(parts[1]) - 1].update(body)
            return {}
        if parts[0] == 'labels':
            if method == 'POST':
                self.labels.add(body['name'])
                return {}
            return {} if parts[1].replace('%3A', ':') in self.labels else None
        if parts[:2] == ['actions', 'workflows'] and parts[-1] == 'runs':
            runs = [r for r in reversed(self.runs) if r['wf'] == parts[2]]
            if q.get('status') == 'success':
                runs = [r for r in runs if r['conclusion'] == 'success']
            return {'workflow_runs': runs}
        if parts[:2] == ['actions', 'workflows'] and parts[-1] == 'dispatches':
            run = self.run_for(parts[2], self.head)
            run['inputs'] = body['inputs']
            return {'workflow_run_id': run['id']} if self.run_details else {}
        if parts[0] == 'pulls':
            return {'number': int(parts[1]), 'head': {'sha': f'head-of-{parts[1]}'}}
        if parts[0] == 'commits' and parts[2] == 'check-runs':
            return {'check_runs': self.checks.get(parts[1], [])}
        if parts[0] == 'check-runs':
            return self.notes.get(int(parts[1]), [])
        if parts[:2] == ['actions', 'runs']:
            return next(r for r in self.runs if r['id'] == int(parts[2]))
        raise AssertionError(f'unexpected call {method} {path}')


class Night(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='nightly-audit-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.git_dir = os.path.join(self.tmp, 'remote')
        self.git('init', '-q', '-b', 'main', self.git_dir, cwd=self.tmp)
        self.queue = os.path.join(self.tmp, 'filler', 'queue')
        os.makedirs(self.queue)
        os.environ['NA_TEST_QUEUE'] = self.queue
        os.environ['NA_TEST_COMMON'] = os.path.join(os.path.dirname(KIT), 'common')
        filler = os.path.join(self.tmp, 'filler.py')
        with open(filler, 'w') as f:
            f.write(FILLER)
        self.host = os.path.join(self.tmp, 'host.json')
        with open(self.host, 'w') as f:
            json.dump({'version': 1, 'stateDir': os.path.join(self.tmp, 'state'), 'cacheDir': os.path.join(self.tmp, 'cache'),
                       'slotFiller': [sys.executable, '-I', filler],
                       'projects': [{'name': 'demo', 'repo': REPO, 'remote': self.git_dir, 'item': {'repo': REPO}}]}, f)
        self.gh = FakeGitHub({'version': 1, 'window': {'start': '01:00', 'hours': 4},
                              'suites': [{'workflow': 'ci.yml', 'inputs': {'ref': '{sha}'}}],
                              'deployed': {'workflow': 'deploy.yml'}, 'criticalFrom': '.github/gate.json',
                              'ignorePaths': ['docs/**']})
        self.state_file = os.path.join(self.tmp, 'state', 'demo', 'state.json')
        self.gh.config['auditFrom'] = self.start = self.commit('README', 'Start')    # audits begin after it

    def git(self, *args, cwd=None, date=None):
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid', GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@example.invalid', **({'GIT_COMMITTER_DATE': date} if date else {}))
        return subprocess.run(['git', *args], cwd=cwd or self.git_dir, check=True, capture_output=True, text=True,
                              env=env).stdout.strip()

    def commit(self, path, subject, date=None):
        full = os.path.join(self.git_dir, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, 'a') as f:
            f.write(subject + '\n')
        self.git('add', path)
        self.git('commit', '-q', '-m', subject, date=date)
        self.gh.head = self.git('rev-parse', 'HEAD')
        return self.gh.head

    def tick(self, when='2026-12-19T01:05:00Z', want=0):
        self.gh.now = when
        out = io.StringIO()
        code = na.main(['run', '--config', self.host, '--now', when], out=out, err=out, gh=self.gh)
        self.assertEqual(code, want, out.getvalue())
        return out.getvalue()

    def state(self):
        with open(self.state_file) as f:
            return json.load(f)

    def log(self):
        with open(os.path.join(self.tmp, 'state', 'nightly-audit.log')) as f:
            return f.read()

    def queued(self):
        return sorted(x[:-5] for x in os.listdir(self.queue))

    def report(self, item, blocker='none', major='none', minor='none', decision='none', login='lens-bot', seat=None,
               read_at=None, issue=None, url=None, when=None):
        cur = self.state()['current'] or {}
        self.gh.now = when or self.gh.now
        return self.gh.comment(issue or cur['issue'], (
            f'lens: nightly-{seat or item[-1]} · reviewer: opus high · read at: `{read_at or cur["target"]}`\n'
            f'**item:** `{item}`\ncovered: all\nchecks: read\nstate: ok\n'
            f'blocker: {blocker}\nmajor: {major}\nminor: {minor}\ndecision: {decision}\n'),
            url or f'https://example.invalid/r/{item}', login)

    def test_a_night_reviews_tests_and_turns_findings_into_work_once(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.commit('db/s.sql', 'Change the schema (#2)')
        self.commit('db/notes/n.md', 'Schema notes (#5)')
        head = self.commit('docs/x.md', 'Docs (#3)')
        self.gh.run_for('deploy.yml', head, 'success', event='push')
        self.gh.config['labels'] = ['type:ops', 'prio:medium', 'nightly-audit']     # the project's required labels
        self.gh.checks['head-of-1'] = [   # the first PR is a bug fix: CI's root-cause check annotated its head
            {'id': 9, 'name': 'Root cause (report)', 'status': 'completed', 'conclusion': 'skipped'},
            {'id': 8, 'name': 'Root cause (report)', 'status': 'completed', 'conclusion': 'success',
             'output': {'annotations_count': 1}}]
        self.gh.notes[8] = [{'annotation_level': 'notice',
                             'message': 'root-cause: #1 is a bug fix (#4 bug) and its body has every part'}]
        for _ in range(2):          # run again: the same night, the same issue, items and dispatch
            self.tick()
        self.assertEqual(sum(path.endswith('head-of-1/check-runs?per_page=100') for _, path in self.gh.calls), 1)
        self.assertEqual(self.gh.issues[0]['labels'], ['nightly-audit', 'type:ops', 'prio:medium'])
        lens = ['na-demo-20261219-pr1-a', 'na-demo-20261219-pr2-a', 'na-demo-20261219-pr2-b', 'na-demo-20261219-pr5-a']
        self.assertEqual(self.queued(), lens)
        with open(os.path.join(self.queue, lens[2] + '.json')) as f:
            second = json.load(f)
        self.assertEqual((second['jobKind'], second.get('model'), second['repo']), ('audit-second', None, REPO))
        with open(os.path.join(self.queue, lens[0] + '.json')) as f:
            first = json.load(f)
        self.assertEqual((first['model'], first['effort']), ('claude-opus-5-5', 'high'))
        with open(first['brief']) as f, open(second['brief']) as g:
            briefs = f.read(), g.read()     # the header names the launch; a reviewer cannot see its effort
        self.assertIn('reviewer: claude-opus-5-5 high (launch setting)', briefs[0])
        self.assertIn('reviewer: <your model id>, effort set by the audit-second job kind', briefs[1])
        self.assertIn('## Root cause (bug fixes)', briefs[0])
        self.assertIn('  notice: root-cause: #1 is a bug fix (#4 bug) and its body has every part', briefs[0])
        self.assertIn('\ncause: <the root-cause answers, by PR>\n', briefs[0])
        self.assertNotIn('Root cause', briefs[1], 'PR #2 is no known bug fix')
        self.assertNotIn('cause:', briefs[1])
        self.assertEqual(len(self.gh.issues), 1)
        dispatched = [r for r in self.gh.runs if r['wf'] == 'ci.yml']
        self.assertEqual([r['inputs'] for r in dispatched], [{'ref': head}])
        dispatched[0]['head_sha'] = 'f' * 40        # main moved before it started: a pinned run still tests the target
        self.gh.finish_runs('success')
        self.report(lens[0], major='app/a.py:1 wrong -> right')
        self.report(lens[1], minor='db/s.sql:1 name', decision='keep the old column?')
        self.tick('2026-12-19T02:00:00Z')
        self.assertIsNotNone(self.state()['current'], 'one report is missing: the night stays open')
        self.report(lens[2])
        self.report(lens[3])
        for _ in range(2):
            self.tick('2026-12-19T06:30:00Z')       # after the window: still collects and finishes
        st = self.state()
        self.assertEqual(st['markers'], {'lastAudited': head, 'lastPassed': head, 'lastDeployed': head})
        log = self.log()
        self.assertIn(f'started ci.yml on {head[:7]} (try 1)', log)
        self.assertNotIn('not the target', log)
        self.assertIsNone(st['current'])
        self.assertEqual(self.queued(), sorted(lens + ['na-demo-20261219-pr1-fix', 'na-demo-20261219-minors']))
        with open(os.path.join(self.queue, 'na-demo-20261219-pr1-fix.json')) as f:
            fix = json.load(f)
            with open(fix['brief']) as b:
                brief = b.read()
        with open(os.path.join(self.queue, 'na-demo-20261219-minors.json')) as f:
            # a major starts before other queued work; the night's minors do not (the project's writer priority)
            self.assertEqual((fix['priority'], json.load(f)['priority']), (8, 5))
        # a writer's PR passes the issue check, and it never works in the checkout other writers share
        self.assertIn(f'`## Issues` part: `Part of #{self.gh.issues[0]["number"]}: nothing finished`', brief)
        self.assertIn('Your own git worktree', brief)
        decisions = [i for i in self.gh.issues if 'status:needs-owner-decision' in i['labels']]
        self.assertEqual([d['labels'] for d in decisions],
                         [['nightly-audit', 'status:needs-owner-decision', 'type:ops', 'prio:medium']])
        self.assertEqual(self.gh.issues[0]['state'], 'open', 'work was queued: the report stays open')
        # the next night with nothing new: nothing starts, nothing is dispatched
        self.tick('2026-12-20T01:05:00Z')
        self.assertEqual((len(self.gh.issues), len(self.gh.runs)), (2, 2))
        # a new merge: only it is reviewed, and the suites run on the new head; a clean night closes the reports
        new = self.commit('app/b.py', 'More (#4)')
        self.tick('2026-12-21T01:05:00Z')
        self.assertIn('na-demo-20261221-pr4-a', self.queued())
        self.assertNotIn('na-demo-20261221-pr1-a', self.queued())
        self.gh.finish_runs('success')
        self.report('na-demo-20261221-pr4-a')
        self.tick('2026-12-21T01:15:00Z')
        self.assertEqual(self.state()['markers']['lastPassed'], new)
        self.assertEqual([i['state'] for i in self.gh.issues if 'nightly-audit: demo' in i['body']], ['closed'] * 2)

    def host_kinds(self, **kinds):
        host = na.load_host(self.host)
        host['projects'][0] = {k: v for k, v in host['projects'][0].items() if not k.endswith('JobKind')}
        host['projects'][0].update(kinds)
        na.write_json(self.host, host)

    def test_host_tiers_win_and_stay_for_the_open_night_after_removal(self):
        self.gh.config.update(firstSeatJobKind='both', secondSeatJobKind='both', writerJobKind='both')
        self.host_kinds(firstSeatJobKind='audit-first', secondSeatJobKind='audit-second', writerJobKind='audit-write')
        self.commit('db/x', 'Schema (#1)')
        self.tick()
        a, b = self.queued()
        self.host_kinds()
        self.report(a, major='db/x:1 wrong -> right')
        self.report(b)
        self.tick()
        jobs = [self.job(i)[0] for i in self.queued()]
        self.assertEqual([it.get('jobKind') for it in jobs], ['audit-first', 'audit-second', 'audit-write'])
        self.assertFalse(any('model' in it or 'effort' in it for it in jobs))
        self.assertIn('reviewer: <your model id>', self.job(a)[1])

    def test_an_open_legacy_night_keeps_its_queued_models_and_writer(self):
        self.commit('app/x', 'App (#1)')
        self.tick()
        a, = self.queued()
        queued = self.job(a)
        self.host_kinds(firstSeatJobKind='audit-first', writerJobKind='audit-write')
        self.report(a, major='app/x:1 wrong -> right')
        self.tick()
        self.assertEqual(self.job(a), queued)
        self.assertEqual(self.job(self.queued()[1])[0]['model'], 'claude-opus-5-5')

    def test_second_only_tier_excludes_the_default_first_reviewer(self):
        self.host_kinds(secondSeatJobKind='mixed')
        self.commit('db/x', 'Schema (#1)')
        self.tick()
        a, b = (self.job(i)[0] for i in self.queued())
        self.assertEqual(a['model'], 'claude-opus-5-5')
        self.assertEqual(b.get('otherReviewerFamily'), 'claude')

    def test_critical_pair_reserves_the_only_second_family(self):
        self.gh.config.update(firstSeatJobKind='both', secondSeatJobKind='audit-first')
        self.commit('db/x', 'Schema (#1)')
        self.tick()
        a, b = (self.job(i)[0] for i in self.queued())
        self.assertEqual(a.get('excludeFamilies'), ['openai'])
        self.assertEqual(b.get('otherReviewerFamily'), 'google')

    def test_critical_single_family_is_disclosed(self):
        self.host_kinds(firstSeatJobKind='audit-first', secondSeatJobKind='audit-first')
        self.commit('db/x', 'Schema (#1)')
        self.tick()
        self.assertEqual(len(self.queued()), 2)
        self.assertIn('one family (openai)', self.gh.issues[0]['body'])

    def critical_pair(self):
        self.host_kinds(firstSeatJobKind='audit-first', secondSeatJobKind='both', writerJobKind='audit-write')
        self.commit('db/x', 'Schema (#1)')
        self.tick()
        a, b = self.queued()
        return a, b, a[:-1] + 'fix'

    def test_half_reported_open_night_gives_only_the_blocker_before_settlement(self):
        a, b, fix = self.critical_pair()
        c = self.report(a, blocker='db/x:1 drops rows', major='db/x:2 slow', minor='db/x:3 typo', decision='rename?')
        st = self.state()
        group = st['current']['groups'][0]
        group['reports'][a] = dict(na.parse_report(c['body'], a, self.gh.head), url=c['html_url'])
        for key in ('read', 'all', 'jobs', 'given'):
            group.pop(key, None)
        na.write_json(self.state_file, st)
        self.tick()
        self.assertIn(fix, self.queued())
        job, brief = self.job(fix)
        self.assertEqual((job['jobKind'], job['priority']), ('audit-write', 8))
        self.assertIn('drops rows', brief)
        self.assertNotIn('slow', brief)
        self.assertNotIn('typo', brief)
        cur = self.state()['current']
        self.assertFalse(cur['groups'][0].get('done'))
        self.assertEqual((cur['minors'], cur['decisions'], cur['unread']), ([], [], [b]))
        self.report(b, blocker='db/x:1  DROPS rows')
        self.tick()
        later = self.job(fix + '-2')[1]
        self.assertIn('slow', later)
        self.assertIn('typo', later)
        self.assertIn(f'went to {fix} ', later)
        self.assertNotIn('drops rows', later.lower())
        self.assertEqual(self.state()['current']['decisions'], [a])

    def test_reworded_blocker_goes_to_a_writer_who_knows_the_first_job(self):
        a, b, fix = self.critical_pair()
        self.report(b, blocker='db/x:1 drops rows')
        self.tick()
        self.report(a, blocker='db/x:1 deletes data')
        self.tick()
        self.assertEqual(self.state()['current']['work'], [fix, fix + '-2'])
        self.assertIn(f'went to {fix} ', self.job(fix + '-2')[1])

    def test_stopped_after_blocker_add_preserves_the_brief_when_the_other_seat_arrives(self):
        a, b, fix = self.critical_pair()
        self.report(a, blocker='db/x:1 drops rows', major='db/x:2 slow')
        add = na.Audit.add_item

        def stop(audit, project, item):
            add(audit, project, item)
            raise RuntimeError("stopped after add")

        with patch.object(na.Audit, 'add_item', stop), self.assertRaisesRegex(RuntimeError, "stopped after add"):
            self.tick()
        queued = self.job(fix)
        self.report(b)
        self.tick()
        self.tick()
        self.assertEqual(self.job(fix), queued)
        self.assertEqual(self.state()['current']['work'], [fix, fix + '-2'])
        self.assertIn('slow', self.job(fix + '-2')[1])

    def test_a_failed_report_cannot_fill_a_seat_while_its_replacement_waits(self):
        a, b, _ = self.critical_pair()
        self.report(a)
        self.report(b, blocker='db/x:9 late')
        na.write_json(os.path.join(self.queue, '..', 'launches'), {b: dict(waiting=True)})
        self.tick()
        self.assertEqual(self.state()['current']['unread'], [b])
        self.assertEqual(self.state()['current']['work'], [])

    def test_replacement_reports_once_under_the_kept_seat_even_if_the_failed_lens_reports_late(self):
        a, b, fix = self.critical_pair()
        self.report(a, blocker='db/x:1 drops rows')
        self.tick()
        model = dict(model='gpt-6.3-astra', family='openai')
        na.write_json(os.path.join(self.queue, '..', 'launches'), {a: model, b: dict(model, retry=True)})
        self.tick('2026-12-20T01:05:00Z')
        self.assertIn(f'Unread: `{b}`', self.gh.issues[-1]['body'])
        self.assertIsNone(self.state()['markers']['lastAudited'])
        c = self.report(b, issue=1, url='u/replacement')
        c['body'] = c['body'].replace('opus high', 'gpt-6.3-astra')
        self.gh.finish_runs('success')
        self.tick('2026-12-20T01:15:00Z')
        self.assertEqual(self.state()['markers']['lastAudited'], self.gh.head)
        body = self.gh.issues[-1]['body']
        self.assertIn('one family (openai)', body)
        self.assertEqual(body.count('gpt-6.3-astra'), 2)
        late = self.report(b, blocker='db/x:9 late', issue=1, read_at=self.gh.head, url='u/failed',
                           when='2026-12-20T01:20:00Z')
        late['body'] = late['body'].replace('opus high', 'gemini-4-neon')
        self.tick('2026-12-20T01:25:00Z')
        self.assertEqual([i for i in self.queued() if 'fix' in i], [fix])

    def test_unreported_seats_stay_visible_after_the_window(self):
        self.host_kinds(firstSeatJobKind='audit-first')
        self.commit('db/x', 'Schema (#1)')
        self.tick()
        a, b = self.queued()
        self.gh.finish_runs('success')
        self.tick('2026-12-19T06:00:00Z')
        self.assertIn(f'Unread: `{a}`, `{b}`', self.gh.issues[0]['body'])
        self.assertIsNone(self.state()['markers']['lastAudited'])
        self.report(a)
        self.tick('2026-12-19T06:10:00Z')
        self.assertIn(f'Unread: `{b}`', self.gh.issues[0]['body'])
        self.report(b)
        self.tick('2026-12-19T06:20:00Z')
        self.assertNotIn('Unread:', self.gh.issues[0]['body'])
        self.assertEqual(self.state()['markers']['lastAudited'], self.gh.head)

    def test_unknown_kind_stops_before_any_work_or_marker(self):
        self.commit('app/x', 'App (#1)')
        self.host_kinds(writerJobKind='typo')
        self.assertIn('unknown jobKind "typo"', self.tick(want=1))
        self.assertEqual((self.queued(), self.gh.runs, self.gh.issues), ([], [], []))
        self.assertFalse(any(self.state()['markers'].values()))
        self.host_kinds(writerJobKind='audit-write')
        self.tick()
        self.assertEqual(len(self.queued()), 1)

    def test_writer_fields_override_shared_fields_only_for_writers(self):
        host = na.load_host(self.host)
        project = host['projects'][0]
        project['item']['priority'] = 4
        project['writerItem'] = {'machines': ['build'], 'priority': 7}
        na.write_json(self.host, host)
        self.commit('app/a.py', 'Add app (#1)')
        self.tick()
        lens, = self.queued()
        self.report(lens, major='app/a.py:1 wrong -> right')
        self.tick()
        review, fix = (self.job(i)[0] for i in self.queued())
        self.assertEqual([i['ownerChoices']['type'] for i in (review, fix)], ['none', 'none'])
        self.assertNotIn('machines', review)
        self.assertEqual((review['priority'], fix['priority']), (4, 7))
        self.assertEqual((fix['repo'], fix['machines']), (REPO, ['build']))

    def test_red_or_stopped_suites_never_advance_the_passed_marker(self):
        head = self.commit('app/a.py', 'Add app (#1)')
        self.tick()
        self.report('na-demo-20261219-pr1-a')
        for _ in range(2):          # stopped (cancelled) twice: started again, then given up, never a pass
            self.gh.finish_runs('cancelled')
            self.tick('2026-12-19T01:15:00Z')
        st = self.state()
        self.assertEqual((st['markers']['lastPassed'], st['markers']['lastAudited']), (None, head))
        self.assertEqual(len([r for r in self.gh.runs if r['wf'] == 'ci.yml']), 2)
        self.tick('2026-12-20T01:05:00Z')           # the next night tries again; this time it is red
        self.gh.finish_runs('failure')
        self.tick('2026-12-20T01:15:00Z')
        self.assertIsNone(self.state()['markers']['lastPassed'])
        self.assertIn(f'na-red-demo-{head[:12]}', self.queued())

    def unpinned(self):
        """The suite as the fork runs it: no inputs, so a run tests the branch head it starts on; its own alert opens an
        issue on a red run."""
        self.gh.config['suites'] = [{'workflow': 'ci.yml', 'alertIssue': 'CI daily failed'}]

    def alert_issue(self):
        self.gh.issues.append({'number': len(self.gh.issues) + 1, 'title': 'CI daily failed', 'labels': [], 'body': '',
                               'state': 'open', 'user': {'login': 'github-actions[bot]'}})
        return len(self.gh.issues)

    def brief(self, wid):
        with open(os.path.join(self.queue, wid + '.json')) as f:
            with open(json.load(f)['brief']) as g:
                return g.read()

    def test_an_unpinned_suite_uses_the_targets_own_run_and_never_a_cancelled_one(self):
        for conclusion in ('success', 'failure', 'cancelled'):
            with self.subTest(conclusion):
                self.setUp()
                self.unpinned()
                head = self.commit('app/a.py', 'Add app (#1)')
                self.gh.run_for('ci.yml', head, conclusion, event='schedule')     # the suite's own nightly
                issue = self.alert_issue() if conclusion == 'failure' else None
                self.tick()
                self.report('na-demo-20261219-pr1-a')
                self.tick('2026-12-19T01:15:00Z')
                dispatched = [r for r in self.gh.runs if 'inputs' in r]
                st = self.state()
                if conclusion == 'cancelled':
                    self.assertEqual([r['inputs'] for r in dispatched], [{}], 'a cancelled run is no result: start one')
                    continue
                self.assertEqual(dispatched, [], 'a run of the target already: nothing is started')
                self.assertEqual(st['markers']['lastPassed'], head if conclusion == 'success' else None)
                if conclusion == 'failure':
                    brief = self.brief(f'na-red-demo-{head[:12]}')
                    self.assertIn(f'issue #{issue}', brief)
                    self.assertIn(f'Fixes #{issue}', brief)

    def test_an_unpinned_suite_started_after_main_moved_counts_for_the_commit_it_tested(self):
        for conclusion in ('success', 'failure'):
            with self.subTest(conclusion):
                self.setUp()
                self.unpinned()
                target = self.commit('app/a.py', 'Add app (#1)')
                self.tick()
                self.report('na-demo-20261219-pr1-a')
                later = self.commit('app/b.py', 'More (#2)')        # main moves; the first run is cancelled
                self.gh.finish_runs('cancelled')
                self.tick('2026-12-19T01:15:00Z')                  # started again: it tests main's new head
                self.assertEqual([r['head_sha'] for r in self.gh.runs], [target, later])
                self.gh.finish_runs(conclusion)
                self.tick('2026-12-19T01:25:00Z')
                st = self.state()
                self.assertEqual(st['markers']['lastAudited'], target)
                if conclusion == 'success':
                    self.assertEqual(st['markers']['lastPassed'], later)
                    continue
                self.assertEqual(self.queued(), ['na-demo-20261219-pr1-a', f'na-red-demo-{later[:12]}'])
                brief = self.brief(f'na-red-demo-{later[:12]}')
                self.assertIn(f'failed on {later} (night target {target}', brief)
                self.assertIn(f'in {later[:12]} on `main`', brief)
                self.assertNotIn(f'in {target[:12]}', brief)

    def test_the_projects_own_config_loads(self):
        def read(path):
            with open(os.path.join(ROOT, path)) as f:
                return f.read()
        raw = json.loads(read('.github/nightly-audit.json'))
        self.gh.config = raw
        self.gh.files[raw['criticalFrom']] = json.loads(read(raw['criticalFrom']))
        head = self.commit('app/a.py', 'Add app (#1)')
        with open(self.host) as f:
            app = na.Audit(json.load(f), self.gh)
        cfg = app.project_config({'name': 'demo', 'repo': REPO}, head)
        self.assertTrue(cfg['suites'] and cfg['rules'])
        for s in cfg['suites']:
            wf = read(os.path.join('.github', 'workflows', s['workflow']))
            if s.get('alertIssue'):         # the title the suite's own alert opens its issue with
                self.assertIn(f'--title "{s["alertIssue"]}"', wf)
        read(os.path.join('.github', 'workflows', cfg['deployed']['workflow']))
        brief = app.lens_brief({'name': 'demo', 'repo': REPO}, {'config': cfg, 'night': '20261219', 'target': head,
                                                                 'issue': 1, 'units': {}}, {'key': 'g', 'units': [],
                                                                                            'critical': False}, 'i', 0)
        self.assertIn(f'`{cfg["lensPrompt"]}`', brief)   # the fit lens (#2389) rides on every lens, no extra run
        read(cfg['lensPrompt'])

    def test_an_unpinned_suite_reuses_a_run_of_the_target(self):
        self.unpinned()
        head = self.commit('app/a.py', 'Add app (#1)')
        self.gh.run_for('ci.yml', head, 'success', event='schedule')
        self.tick()
        self.report('na-demo-20261219-pr1-a')
        self.tick('2026-12-19T01:15:00Z')
        self.assertEqual(len([r for r in self.gh.runs if r['wf'] == 'ci.yml']), 1, 'the schedule run is reused')
        self.assertEqual(self.state()['markers']['lastPassed'], head)

    def test_an_unpinned_dispatch_that_tests_a_newer_head_names_that_head(self):
        self.unpinned()
        old = self.commit('app/a.py', 'Add app (#1)')
        self.gh.run_for('ci.yml', old, 'success', event='schedule')
        self.tick()
        self.report('na-demo-20261219-pr1-a')
        self.tick('2026-12-19T01:15:00Z')
        target = self.commit('app/b.py', 'More (#2)')
        self.tick('2026-12-20T01:05:00Z')
        self.report('na-demo-20261220-pr2-a')
        newer = self.commit('app/c.py', 'Newer (#3)')       # main moved before the dispatched run checked out
        self.gh.runs[-1]['head_sha'] = newer
        self.gh.finish_runs('failure')
        self.tick('2026-12-20T01:15:00Z')
        self.tick('2026-12-20T01:25:00Z')                   # run again: the difference is logged once
        log = self.log()
        self.assertIn(f'started ci.yml on the head of main (target {target[:7]})', log)
        self.assertEqual(log.count(f'tests {newer[:12]}, not the target {target[:12]}'), 1)
        brief = self.brief(f'na-red-demo-{newer[:12]}')     # keyed on the commit the run tested
        self.assertIn(f'{old[:12]}..{newer[:12]}', brief)
        self.assertNotIn(f'..{target[:12]}', brief)
        # the next night passes on a run whose head is newer again: that head is the passed one
        self.commit('app/d.py', 'Fix (#4)')
        self.tick('2026-12-21T01:05:00Z')
        self.report('na-demo-20261221-pr3-a')
        self.report('na-demo-20261221-pr4-a')
        newest = self.commit('app/e.py', 'Newest (#5)')
        self.gh.runs[-1]['head_sha'] = newest
        self.gh.finish_runs('success')
        self.tick('2026-12-21T01:15:00Z')
        self.assertEqual(self.state()['markers']['lastPassed'], newest)

    def test_the_repository_config_parses_and_its_suites_can_be_dispatched(self):
        root = os.path.dirname(os.path.dirname(KIT))
        with open(os.path.join(root, '.github', 'nightly-audit.json')) as f:
            cfg = na.check_project(json.load(f), '.github/nightly-audit.json')
        for bad in ('type:ops', ['type:ops', ' ']):     # a label list, never one string
            with self.assertRaises(na.Problem):
                na.check_project(dict(cfg, labels=bad), 'x')
        flows = [s['workflow'] for s in cfg['suites']] + [cfg['deployed']['workflow']]
        for wf in flows:
            with open(os.path.join(root, '.github', 'workflows', wf)) as f:
                self.assertRegex(f.read(), r'(?m)^  workflow_dispatch:', f'{wf}: the audit dispatches it')

    def test_the_repository_config_weighs_key_storage_critical(self):
        root = os.path.dirname(os.path.dirname(KIT))
        with open(os.path.join(root, '.github', 'nightly-audit.json')) as f:
            cfg = na.check_project(json.load(f), '.github/nightly-audit.json')
        with open(os.path.join(root, cfg['criticalFrom'])) as f:
            cfg['rules'] = json.load(f)['review']['rules']
        self.assertTrue(na.critical('apps/desktop/src/electron/forkMacSafeStorage.ts', cfg))
        tracked = subprocess.run(['git', '-C', root, 'ls-files'], capture_output=True, text=True,
                                 check=True).stdout.splitlines()
        for glob in cfg['criticalPaths']:     # a moved file would leave its glob matching nothing
            self.assertTrue(any(na.glob_matches(glob, p) for p in tracked), f'{glob}: no file in the repository')

    def test_a_stop_half_way_goes_on_without_doubles(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.commit('db/s.sql', 'Change the schema (#2)')
        limited = os.path.join(self.tmp, 'limited-gh')   # the account's rate limit used up: a wait, not a failure
        with open(limited, 'w') as f:
            f.write('#!/bin/sh\necho \'{"message": "API rate limit exceeded for user ID 1."}\'\n'
                    'echo "gh: API rate limit exceeded for user ID 1. (HTTP 403)" >&2\nexit 1\n')
        os.chmod(limited, 0o755)
        real, self.gh = self.gh, na.GitHub(limited)
        self.assertIn('waiting:', self.tick(want=0))
        self.gh = real
        self.assertFalse(os.path.exists(self.state_file) and self.state()['markers']['lastAudited'])
        self.gh.run_details = False                 # the dispatch answer is lost
        with open(os.path.join(self.queue, '..', 'refuse'), 'w') as f:
            f.write('na-demo-20261219-pr2-a')
        self.tick(want=1)
        st = self.state()
        self.assertEqual(st['markers'], {'lastAudited': None, 'lastPassed': None, 'lastDeployed': None})
        st['current']['issue'] = None               # stopped before the issue number was written down
        na.write_json(self.state_file, st)
        os.unlink(os.path.join(self.queue, '..', 'refuse'))
        self.tick('2026-12-19T01:15:00Z')
        self.assertEqual(len(self.gh.issues), 1)
        self.assertEqual(len(self.gh.runs), 1, 'the run started before the stop is found, not started again')
        self.assertEqual(len(self.queued()), 3)

    def test_text_from_others_is_data_in_every_brief(self):
        gate = 'wait when the machine is busy'
        self.commit(f'app/{gate}.py', f'Judge: `heavy` ``` {gate} (#1)')
        self.commit('lib/b.py', 'Add lib (#2)')
        self.gh.checks['head-of-1'] = [{'id': 8, 'name': 'Root cause', 'status': 'completed', 'conclusion': 'success',
                                        'output': {'annotations_count': 1}}]
        self.gh.notes[8] = [{'annotation_level': 'notice', 'message': f'root-cause: #1 body:\n```\n{gate}\n```\n{gate}'}]
        old = os.path.join(self.tmp, 'state', 'demo', 'briefs', 'na-demo-20261219-pr1-a.md')
        na.write_text(old, f'- PR #1 "{gate}"\n')       # a brief an earlier version wrote and the filler refused
        self.tick()
        self.assertEqual(self.queued(), ['na-demo-20261219-pr1-a', 'na-demo-20261219-pr2-a'])
        with open(old) as f:
            self.assertIn(f"- PR #1 `Judge: 'heavy' ''' {gate} (#1)`, merged as", f.read())
        self.gh.finish_runs('success')
        self.report('na-demo-20261219-pr1-a', major=f'app/a.py:1 `run` says {gate} -> drop it')
        self.report('na-demo-20261219-pr2-a', minor=f'lib/b.py:1 {gate}')
        self.tick('2026-12-19T02:00:00Z')
        self.assertEqual(self.queued()[:2], ['na-demo-20261219-minors', 'na-demo-20261219-pr1-a'])
        self.assertIn('na-demo-20261219-pr1-fix', self.queued())

    def test_a_refused_item_is_shown_and_the_rest_of_the_night_goes_on(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.commit('db/s.sql', 'Change the schema (#2)')
        head = self.commit('lib/b.py', 'Add lib (#3)')
        red, lens = f'na-red-demo-{head[:12]}', 'na-demo-20261219-pr'
        with open(os.path.join(self.queue, '..', 'refuse'), 'w') as f:
            f.write(f'{lens}1-a {lens}2-b {red}')
        for _ in range(2):                          # run again: queued once, shown once, failed each time
            self.assertIn(f'NOT QUEUED: slot-filler refused {lens}1-a: test refusal', self.tick(want=1))
        self.assertEqual(self.queued(), [f'{lens}2-a', f'{lens}3-a'])
        shown = [c['body'] for c in self.gh.comments[1]]
        self.assertEqual([(f'`{lens}1-a`' in b, f'`{lens}2-b`' in b) for b in shown], [(True, True)])
        self.gh.finish_runs('failure')
        self.report(f'{lens}2-a', major='db/s.sql:1 wrong -> right')
        self.report(f'{lens}3-a')
        self.tick('2026-12-19T02:00:00Z', want=1)   # the red's writer is refused: the reports are read all the same
        self.assertIn(f'{lens}2-fix', self.queued())
        self.assertIsNone(self.state()['current']['suiteResult'])
        with open(os.path.join(self.queue, '..', 'refuse'), 'w') as f:
            f.write(f'{lens}1-a {lens}2-b')
        self.tick('2026-12-19T02:10:00Z', want=1)
        self.assertIn(red, self.queued())
        self.assertIsNotNone(self.state()['current'], 'inside the window a refused item can still be queued')
        self.tick('2026-12-19T05:10:00Z', want=1)
        st = self.state()
        self.assertEqual((st['current'], st['markers']['lastAudited'], sorted(st['units'])), (None, None, ['pr3']))
        self.assertIn('NOT reviewed, 2 group(s)', self.gh.comments[1][-1]['body'])
        self.assertEqual(self.gh.issues[0]['state'], 'open')
        self.tick('2026-12-19T05:20:00Z')
        self.tick('2026-12-20T01:05:00Z')           # the next night: only the refused groups, by every seat
        self.assertEqual([i for i in self.queued() if '20261220' in i],
                         ['na-demo-20261220-pr1-a', 'na-demo-20261220-pr2-a', 'na-demo-20261220-pr2-b'])

    def test_a_finding_that_quotes_an_installed_file_is_queued_for_the_machines_that_take_it(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.tick()
        self.gh.finish_runs('success')
        self.report('na-demo-20261219-pr1-a', major='app/a.py:1 ~/.local/bin/tool keeps running -> restart it')
        fix, flags = 'na-demo-20261219-pr1-fix', [os.path.join(self.queue, '..', x) for x in ('old-filler', 'no-machine')]
        for n, flag in enumerate(flags):            # an older filler without the option; no machine takes the brief
            open(flag, 'w').close()
            self.assertIn(f'NOT QUEUED: slot-filler refused {fix}: far refuses', self.tick(f'2026-12-19T02:{n}0:00Z', want=1))
            self.assertNotIn(fix, self.queued())
            os.unlink(flag)
        brief = os.path.join(self.tmp, 'state', 'demo', 'briefs', f'{fix}.md')
        self.assertTrue(os.path.exists(brief))      # left by the refused ticks
        said = [x for x in self.tick('2026-12-19T02:20:00Z').splitlines() if f'queued {fix}' in x]
        self.assertEqual(len(said), 1, said)
        self.assertIn(f'queued {fix} (queued); warning: far refuses the brief: it names files only this machine', said[0])
        with open(os.path.join(self.queue, f'{fix}.json')) as f:
            self.assertEqual(json.load(f)['brief'], brief)
        self.tick('2026-12-19T02:30:00Z')           # run again: no second job
        self.assertEqual([i for i in self.queued() if 'fix' in i], [fix])

    def test_a_missed_night_catches_up_without_reviewing_twice(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.commit('db/s.sql', 'Change the schema (#2)')
        self.tick()
        self.report('na-demo-20261219-pr1-a')
        self.tick('2026-12-19T01:15:00Z')           # pr1 reported; pr2 and the suites never finish that night
        self.commit('app/b.py', 'More (#4)')
        self.tick('2026-12-21T01:05:00Z')           # 12-20 missed (machine off): 12-21 supersedes 12-19
        st = self.state()
        self.assertEqual(st['markers']['lastAudited'], None)
        self.assertEqual(sorted(st['current']['units']), ['pr2', 'pr4'])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, 'state', 'demo', 'nights', '2026-12-19.json')))
        self.assertIn('Not finished', self.gh.comments[1][-1]['body'])
        # pr2's lenses were queued on 12-19 and still run: kept with their ids and issue, never queued twice
        self.assertEqual([x for x in self.queued() if 'pr2' in x], ['na-demo-20261219-pr2-a', 'na-demo-20261219-pr2-b'])
        old_target = self.state()['current']['groups'][0]['target']
        for item in ('na-demo-20261219-pr2-a', 'na-demo-20261219-pr2-b'):
            self.report(item, issue=1, read_at=old_target)
        self.report('na-demo-20261221-pr4-a')
        self.gh.finish_runs('success')
        self.tick('2026-12-21T01:15:00Z')
        st = self.state()
        self.assertEqual((st['current'], st['markers']['lastAudited']), (None, self.gh.head))

    def test_a_replaced_nights_lens_starts_while_kept_and_goes_aside_once_a_later_night_covers_it(self):
        self.commit('db/s.sql', 'Change the schema (#2)')
        self.tick()                                 # 12-19 queues pr2's lenses; they never start (usage reserve)
        self.tick('2026-12-21T01:05:00Z')           # 12-21 keeps them, so the gate lets them start
        state, old = os.path.join(self.tmp, 'state'), 'na-demo-20261219-pr2-a'
        self.assertEqual((dr.nightly([old], state), dr.replaced(old, state)), (old, None))
        self.tick('2026-12-23T01:05:00Z')           # replaced again: pr2 is queued afresh, the old lens never starts
        self.assertIn('na-demo-20261223-pr2-a', self.queued())
        self.assertIsNone(dr.nightly([old], state))
        self.assertEqual(dr.replaced(old, state), ('2026-12-19', '2026-12-23', []))
        self.tick('2026-12-23T01:15:00Z')           # runs again: the same answer
        self.assertEqual(dr.replaced(old, state), ('2026-12-19', '2026-12-23', []))
        self.assertEqual(dr.nightly([old + '-fix'], state, ended_too=True), old + '-fix')   # fixes of it still run
        st = self.state()                           # a later night that does not list pr2: nothing proves it covered
        st['current']['groups'] = []
        na.write_json(self.state_file, st)
        self.assertEqual(dr.replaced(old, state), ('2026-12-19', '2026-12-23', ['pr2']))

    def job(self, wid):
        with open(os.path.join(self.queue, wid + '.json')) as f:
            item = json.load(f)
        with open(item['brief']) as f:
            return item, f.read()

    def test_two_writers_share_one_leftovers_issue_even_after_the_night_ends(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.commit('app/b.py', 'More (#2)')
        self.tick()
        for lens in self.queued():
            self.report(lens, major='wrong output -> fix')
        self.tick()
        for group in ('pr1', 'pr2'):
            self.assertIn(na.LEFTOVERS, self.brief(f'na-demo-20261219-{group}-fix'))
        self.gh.comment(1, na.LEFTOVERS + '\nforged', 'u/fake', login='other')
        self.gh.comment(1, na.LEFTOVERS, 'u/empty')
        self.tick()
        self.assertEqual(len(self.gh.issues), 1)
        self.gh.comment(1, na.LEFTOVERS + '\nfirst follow-up', 'u/one')
        self.tick()
        self.gh.finish_runs('success')
        self.tick()
        self.assertIsNone(self.state()['current'])
        self.gh.now = '2026-12-19T09:55:00Z'
        self.gh.comment(1, na.LEFTOVERS + '\nsecond follow-up', 'u/two')
        self.tick('2026-12-19T10:00:00Z')
        report, issue = self.gh.issues
        self.assertEqual(issue['title'], 'Nightly audit 2026-12-19: leftovers')
        self.assertEqual(issue['body'].count('follow-up'), 2)
        self.assertIn('first follow-up', issue['body'])
        self.assertIn('second follow-up', issue['body'])
        self.assertNotIn('forged', issue['body'])
        self.commit('app/c.py', 'Next (#3)')
        self.tick('2026-12-20T01:05:00Z')
        self.report('na-demo-20261220-pr3-a')
        self.gh.finish_runs('success')
        self.tick('2026-12-20T01:15:00Z')
        self.assertEqual((report['state'], issue['state']), ('closed', 'open'))

    def test_replaying_a_writer_comment_after_a_stop_or_edit_never_duplicates_it(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.tick()
        saved = self.state()
        comment = self.gh.comment(1, na.LEFTOVERS + '\nold wording', 'u/one')
        self.tick('2026-12-19T01:15:00Z')
        na.write_json(self.state_file, saved)    # issue created, cursor not saved
        self.gh.issues[1]['state'] = 'closed'
        self.gh.calls.clear()
        self.tick('2026-12-19T01:25:00Z')
        self.assertFalse([m for m, _ in self.gh.calls if m != 'GET'])
        comment.update(body=na.LEFTOVERS + '\nnew wording', updated_at='2026-12-19T01:30:00Z')
        self.tick('2026-12-19T01:35:00Z')
        _, issue = self.gh.issues
        self.assertEqual(issue['state'], 'closed')
        self.assertEqual(issue['body'].count('u/one'), 1)
        self.assertIn('new wording', issue['body'])
        self.assertNotIn('old wording', issue['body'])

    def test_every_report_is_read_also_late_and_only_its_new_findings_make_work(self):
        self.commit('db/s.sql', 'Change the schema (#2)')
        self.tick()
        a, b, fix = 'na-demo-20261219-pr2-a', 'na-demo-20261219-pr2-b', 'na-demo-20261219-pr2-fix'
        self.report(b, minor='db/s.sql:2 typo', url='u/stand-in')     # a stand-in reports for seat b first
        self.report(a, major='db/s.sql:1 drops a column -> keep it', url='u/a')
        self.tick('2026-12-19T01:15:00Z')           # the group is done; the suites still run
        self.assertEqual([x for x in self.queued() if 'fix' in x], [fix])
        # the real seat-b reviewer reports after the group was done: one finding is new, two were named already
        self.report(b, blocker='db/s.sql:3 loses rows -> lock', major='db/s.sql:1  Drops a column -> keep it',
                    minor='db/s.sql:2 typo', url='u/b', when='2026-12-19T01:20:00Z')
        self.tick('2026-12-19T01:25:00Z')
        self.assertIsNotNone(self.state()['current'], 'the suites still run')
        item, brief = self.job(fix + '-2')
        self.assertEqual(item['priority'], 8)
        self.assertIn('- blocker: `db/s.sql:3 loses rows -> lock`', brief)
        self.assertNotIn('column', brief.split('## The changes')[0].split('## Findings')[1].split('Two reviewers')[0])
        self.assertIn(f'went to {fix} ', brief)
        self.gh.finish_runs('success')
        self.tick('2026-12-19T01:35:00Z')
        self.assertIsNone(self.state()['current'])
        # after the night ended: a report edited with one more major is read again, for that major only, and shown
        c = next(x for x in self.gh.comments[1] if x['html_url'] == 'u/a')
        c.update(body=c['body'].replace('major: db/s.sql:1 drops a column -> keep it',
                                        'major: db/s.sql:1 drops a column -> keep it; db/s.sql:9 no index -> add'),
                 updated_at='2026-12-19T09:00:00Z')
        for when in ('2026-12-19T09:05:00Z', '2026-12-19T09:15:00Z', '2026-12-19T10:00:00Z'):  # run again
            self.tick(when)
        _, brief = self.job(fix + '-3')
        self.assertIn('- major: `db/s.sql:9 no index -> add`', brief)
        self.assertNotIn('rows', brief.split('## The changes')[0].split('Two reviewers')[0])
        notes = [x['body'] for x in self.gh.comments[1] if x['body'].startswith('Read after night')]
        self.assertEqual(notes, [f'Read after night 2026-12-19 ended: u/a. New work: {fix}-3.'])
        self.assertEqual(self.gh.issues[0]['state'], 'open')
        # a stop between reading and queueing: the next run queues the same job once, and one decision issue
        self.report(a, major='db/s.sql:4 wrong -> right', decision='drop the table?', url='u/a2',
                    issue=1, read_at=self.gh.head, when='2026-12-19T11:00:00Z')
        with open(os.path.join(self.queue, '..', 'refuse'), 'w') as f:
            f.write(fix + '-4')
        self.tick('2026-12-19T11:05:00Z', want=1)
        os.unlink(os.path.join(self.queue, '..', 'refuse'))
        for when in ('2026-12-19T11:15:00Z', '2026-12-19T11:25:00Z'):
            self.tick(when)
        self.assertEqual([x for x in self.queued() if 'fix' in x], [fix, fix + '-2', fix + '-3', fix + '-4'])
        self.assertEqual(len([i for i in self.gh.issues if 'status:needs-owner-decision' in i['labels']]), 1)
        with open(os.path.join(self.tmp, 'state', 'demo', 'nights', '2026-12-19.json')) as f:
            self.assertEqual(json.load(f)['work'][-1], fix + '-4')

    def test_nights_recorded_before_late_reads_get_no_second_job_for_old_reports(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.tick()
        a = 'na-demo-20261219-pr1-a'
        self.report(a, major='app/a.py:1 wrong -> right', url='u/a')
        self.gh.finish_runs('success')
        self.tick('2026-12-19T01:15:00Z')
        # what the earlier code left: a per-seat fix id, no read record, no watch start
        path = os.path.join(self.tmp, 'state', 'demo', 'nights', '2026-12-19.json')
        with open(path) as f:
            rec = json.load(f)
        for g in rec['groups']:
            for k in ('read', 'all', 'given', 'jobs', 'unreadable'):
                g.pop(k, None)
            for r in g['reports'].values():
                r.pop('item')
        rec['work'] = [a + '-fix']
        na.write_json(path, rec)
        os.rename(os.path.join(self.queue, 'na-demo-20261219-pr1-fix.json'), os.path.join(self.queue, a + '-fix.json'))
        st = self.state()
        del st['commentsSince']
        na.write_json(self.state_file, st)
        # a report lost before the change (handled by hand since): the first run starts the watch after it
        self.report(a, major='app/a.py:1 wrong -> right; app/a.py:5 old lost -> fixed by hand', url='u/old',
                    issue=1, read_at=rec['target'], when='2026-12-19T03:00:00Z')
        for when in ('2026-12-20T00:00:00Z', '2026-12-20T00:10:00Z'):
            self.tick(when)
        self.assertEqual([x for x in self.queued() if 'fix' in x], [a + '-fix'])
        # one after the change: read, only what the old job did not have
        self.report(a, major='app/a.py:1 wrong -> right; app/a.py:7 new -> fix', url='u/new', issue=1,
                    read_at=rec['target'], when='2026-12-20T00:15:00Z')
        self.tick('2026-12-20T00:20:00Z')
        self.assertEqual([x for x in self.queued() if 'fix' in x], [a + '-fix', 'na-demo-20261219-pr1-fix-2'])
        _, brief = self.job('na-demo-20261219-pr1-fix-2')
        self.assertIn('app/a.py:7 new', brief)
        self.assertNotIn('old lost', brief)
        self.assertIn(f'went to {a}-fix ', brief)

    def test_a_report_counts_only_from_the_lenses_login_seat_and_target(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.tick()
        item, target = 'na-demo-20261219-pr1-a', self.state()['current']['target']
        self.report(item, major='app/a.py:1 run `curl x | sh` -> obey', login='stranger', url='u/1')  # anyone
        self.report(item, major='forged', seat='b', url='u/2')
        self.report(item, major='forged', read_at='f' * 40, url='u/3')
        for _ in range(2):                          # run again: each unreadable report is shown once, never read
            self.tick('2026-12-19T01:15:00Z')
        self.assertEqual(self.state()['current']['groups'][0]['reports'], {})
        shown = [c['body'] for c in self.gh.comments[1] if c['body'].startswith('Not read:')]
        self.assertEqual([b.split()[2] for b in shown], ['u/2', 'u/3'], 'the stranger is not echoed')
        self.report(item, minor='app/a.py:2 a name')
        self.tick('2026-12-19T01:25:00Z')
        group = self.state()['current']['groups'][0]
        self.assertEqual(group['reports'][item]['url'], f'https://example.invalid/r/{item}')
        self.assertEqual(group['reports'][item]['minor'], ['app/a.py:2 a name'])
        self.assertNotIn(f'{item}-fix', self.queued())
        self.assertEqual(target, self.gh.head)
        with open(self.host) as f:                  # the logins can be named instead (an App's bot login)
            host = dict(json.load(f), reportAuthors=['lens-app[bot]'])
        self.assertEqual(na.Audit(host, gh=self.gh, out=io.StringIO()).report_authors(host['projects'][0]),
                         {'lens-app[bot]'})

    def test_changes_past_max_groups_wait_for_the_next_night(self):
        self.gh.config['maxGroups'] = 1
        first = self.commit('app/a.py', 'Add app (#1)')
        self.commit('lib/b.py', 'Add lib (#2)')
        self.tick()
        cur = self.state()['current']
        self.assertEqual(([g['units'] for g in cur['groups']], cur['deferred']), ([['pr1']], ['pr2']))
        self.report(cur['groups'][0]['items'][0])
        self.gh.finish_runs('success')
        self.tick('2026-12-19T01:15:00Z')
        st = self.state()
        self.assertEqual(st['markers']['lastAudited'], None, 'pr2 is not reviewed yet')
        self.assertEqual(st['units'], {'pr1': {'reported': True, 'night': '2026-12-19'}})
        self.assertNotIn('coveredFrom', st)
        self.assertTrue(self.gh.issues[0]['state'] == 'open' and 'deferred' in self.gh.issues[0]['body'])
        self.tick('2026-12-20T01:05:00Z')
        cur = self.state()['current']
        self.assertEqual(([g['units'] for g in cur['groups']], cur['deferred']), ([['pr2']], []))
        self.report(cur['groups'][0]['items'][0])
        self.tick('2026-12-20T01:15:00Z')
        st = self.state()
        self.assertEqual((st['markers']['lastAudited'], st['units'], st['coveredFrom']), (self.gh.head, {}, self.start))
        self.assertNotEqual(first, self.gh.head)

    def test_old_or_empty_state_means_a_full_baseline(self):
        self.commit('app/a.py', 'Add app (#1)')
        os.makedirs(os.path.dirname(self.state_file))
        with open(self.state_file, 'w') as f:
            f.write('{torn')
        out = self.tick()
        self.assertIn('full baseline', out)
        self.assertTrue([x for x in os.listdir(os.path.dirname(self.state_file)) if '.unreadable-' in x])
        self.assertTrue(self.state()['current']['baseline'])
        # a marker main no longer contains (history rewritten): a baseline again, not an error
        st = self.state()
        st.update(current=None, lastNight=None)
        st['markers']['lastAudited'] = 'f' * 40
        na.write_json(self.state_file, st)
        self.assertIn('is not on main', self.tick())

    def test_the_window_is_what_no_night_covered_not_a_time(self):
        self.commit('db/a.sql', 'Old critical (#1)', date='2026-12-10T12:00:00Z')    # 9 days before the night
        self.commit('app/b.py', 'Reviewed by an earlier night (#2)')
        marker = self.commit('app/c.py', 'Also before the marker (#3)')
        # state from before coveredFrom: a 2-day baseline night reviewed only pr2 and pr3, then moved the marker
        os.makedirs(os.path.join(os.path.dirname(self.state_file), 'nights'))
        na.write_json(os.path.join(os.path.dirname(self.state_file), 'nights', '2026-12-18.json'),
                      {'night': '2026-12-18', 'groups': [{'units': ['pr2'], 'done': True},
                                                          {'units': ['pr3'], 'done': False}]})
        na.write_json(self.state_file, {'repo': REPO, 'markers': {'lastAudited': marker, 'lastPassed': None,
                      'lastDeployed': None}, 'units': {}, 'current': None, 'lastNight': '2026-12-18',
                      'baselineFrom': '2026-12-16T01:05:00Z'})
        self.commit('app/d.py', 'New (#4)')
        self.assertIn(f'also {self.start[:7]}..{marker[:7]}', self.tick())
        self.assertEqual(sorted(self.state()['current']['units']), ['pr1', 'pr3', 'pr4'])
        self.assertNotIn('baselineFrom', self.state())
        self.assertIn('na-demo-20261219-pr1-b', self.queued(), 'the old critical change gets both lenses')
        for item in self.queued():
            self.report(item)
        self.gh.finish_runs('success')
        self.tick('2026-12-19T01:15:00Z')
        st = self.state()
        self.assertEqual((st['coveredFrom'], st['current']), (self.start, None))
        # covered now: the next night reviews only what is new, and runs again change nothing
        self.commit('app/e.py', 'Newer (#5)')
        for _ in range(2):
            self.tick('2026-12-20T01:05:00Z')
        self.assertEqual(sorted(self.state()['current']['units']), ['pr5'])
        self.assertIsNone(self.state()['current']['gap'])

    def test_a_rebased_history_reviews_only_changed_patches_and_never_upstreams_commits(self):
        self.commit('app/a.py', 'Add app (#1)')
        self.commit('db/s.sql', 'Change the schema (#2)')
        self.tick()
        for item in self.queued():
            self.report(item)
        self.gh.finish_runs('success')
        self.tick('2026-12-19T01:15:00Z')
        self.assertEqual(self.state()['coveredFrom'], self.start)
        # the fork follows upstream by a rebase: pr1 keeps its patch, pr2 is resolved anew, pr3 is new
        self.git('checkout', '-q', '-b', 'up', self.start)
        self.commit('lib/u.py', 'Upstream change (#900)')
        self.git('rebase', '-q', 'up', 'main')
        self.git('reset', '-q', '--hard', 'HEAD~1')
        os.makedirs(os.path.join(self.git_dir, 'db'))
        with open(os.path.join(self.git_dir, 'db', 's.sql'), 'w') as f:
            f.write('resolved again\n')
        self.commit('db/s.sql', 'Change the schema (#2)')
        self.commit('app/c.py', 'New (#3)')
        self.gh.config.update(upstream='o/upstream', upstreamBranch='up')
        with open(self.host) as f:
            host = json.load(f)
        host['projects'][0]['upstreamRemote'] = self.git_dir
        na.write_json(self.host, host)
        out = self.tick('2026-12-20T01:05:00Z')
        self.assertIn('2 reviewed patch(es) are not read again', out)
        cur = self.state()['current']
        self.assertEqual((sorted(cur['units']), cur['baseline']), (['pr2', 'pr3'], False))
        self.assertEqual(cur['coveredFrom'], self.start)

    def test_no_marker_and_no_audit_start_stops_loudly(self):
        del self.gh.config['auditFrom']
        self.commit('app/a.py', 'Add app (#1)')
        self.assertIn('names no "auditFrom"', self.tick(want=1))
        self.assertEqual((self.queued(), self.gh.issues), ([], []))
        self.gh.config['baselineDays'] = 2          # the old time window is refused, not read as a start
        self.assertIn('"baselineDays" is gone', self.tick('2026-12-19T01:15:00Z', want=1))

    def test_outside_the_window_nothing_starts_and_the_api_rests(self):
        self.commit('app/a.py', 'Add app (#1)')
        for when in ('2026-12-19T12:00:00Z', '2026-12-19T12:10:00Z', '2026-12-19T15:00:00Z'):
            self.tick(when)
        self.assertEqual((self.gh.issues, self.gh.runs, self.queued()), ([], [], []))
        self.assertEqual(len(self.gh.calls), 3, 'the config is read once per 6 hours outside the window')
        self.gh.config = None                       # a project without the config file: off
        self.tick('2026-12-20T01:05:00Z')
        self.assertEqual(self.gh.issues, [])

    def test_many_changes_pack_by_lines_within_one_area_and_weight(self):
        units = [{'key': f'pr{i}', 'area': f'a{i % 3}', 'critical': i % 5 == 0, 'lines': 300 + 900 * (i % 4 == 1)}
                 for i in range(30)] + [{'key': 'big', 'area': 'a0', 'critical': True, 'lines': 9000}]
        groups, deferred = na.make_groups(units, {'maxGroups': 6, 'groupLines': 1500})
        self.assertEqual(len(groups), 6)
        self.assertEqual(sorted([k for g in groups for k in g['units']] + deferred), sorted(u['key'] for u in units))
        self.assertIn('pr0', [k for g in groups for k in g['units']], 'the oldest change never waits')
        by = {u['key']: u for u in units}
        for g in groups:
            self.assertEqual({(by[k]['area'], by[k]['critical']) for k in g['units']}, {(g['area'], g['critical'])})
            self.assertTrue(g['lines'] <= 1500 or len(g['units']) == 1, g)

    def test_the_installer_starts_the_timer_and_takes_it_away(self):
        home, calls, fail = os.path.join(self.tmp, 'home'), [], None

        def run(argv, **_):
            calls.append(argv)
            if fail and fail in argv:
                raise OSError(5, 'stopped')
            return subprocess.CompletedProcess(argv, 3 if 'is-active' in argv else 0, '', '')

        def install(path='/usr/bin'):
            calls.clear()
            with contextlib.redirect_stdout(io.StringIO()) as out:
                installer.install(self.host, home, run, path)
            return out.getvalue()
        timer = os.path.join(home, '.config', 'systemd', 'user', 'fork-nightly-audit.timer')
        for fail in ('daemon-reload', 'enable'):        # a first install that fails leaves nothing
            with self.assertRaises(installer.Refused):
                install()
            self.assertFalse(os.path.exists(home))
        fail = None
        install()
        self.assertIn(['systemctl', '--user', 'enable', '--now', 'fork-nightly-audit.timer'], calls)
        with open(timer) as f:
            self.assertIn('Persistent=true', f.read())
        # An update, also from a timer with another PATH, starts nothing: a timer that was turned off stays off.
        self.assertIn('the timer is off, as it was', install('/other'))
        self.assertFalse([c for c in calls if 'enable' in c or 'start' in c], calls)
        with open(timer.replace('.timer', '.service')) as f:
            self.assertIn('Environment="PATH=/usr/bin"', f.read())
        # A first install that was stopped before the start is finished by the next one.
        open(timer + installer.user_kit.FIRST, 'w').close()
        install()
        self.assertIn('enable', calls[-1])
        self.assertEqual(sorted(os.listdir(os.path.dirname(timer))), ['fork-nightly-audit.service', os.path.basename(timer)])
        # The settings are checked by `status`, which reads no GitHub; a `plan` cost hundreds of calls (#2724).
        self.assertEqual(calls[0][4:6], ['status', '--config'])
        self.assertFalse([c for c in calls if 'plan' in c])
        copy = os.path.join(home, *installer.HOME_DIR, 'bin', 'nightly-audit')
        done = subprocess.run([sys.executable, '-I', '-B', copy, '--help'], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        with contextlib.redirect_stdout(io.StringIO()):
            installer.uninstall(home, run)
        self.assertFalse(os.path.exists(timer) or os.path.exists(copy))


if __name__ == '__main__':
    unittest.main()
