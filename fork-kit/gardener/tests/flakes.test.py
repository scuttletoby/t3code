"""The flakes check, run the way the runner runs it (the contract context on stdin), against a fake `gh` that serves
passed runs per day, a run's jobs and a job's annotations from a data file and logs every call. No network.

  python3 -I -B fork-kit/gardener/tests/flakes.test.py
"""
import json, os, subprocess, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener_fixture as gf  # noqa: E402
from gardener_fixture import contract  # noqa: E402

REPO = 'example-owner/app'
WEB = 'apps/web/src/a.browser.test.tsx'
KIT = 'fork-kit/k/tests/k.test.py'


def run(rid, attempt, name='Fork tests'):
    return {'id': rid, 'run_attempt': attempt, 'name': name}


def job(jid, attempt, name, conclusion='success', step=None):
    steps = [{'name': 'Set up job', 'conclusion': 'success'}] + \
        ([{'name': step, 'conclusion': 'failure'}] if step else [])
    return {'id': jid, 'run_attempt': attempt, 'name': name, 'conclusion': conclusion, 'steps': steps}


def note(path, message, title='', level='failure'):
    return {'path': path, 'annotation_level': level, 'title': title, 'message': message}


DONE = note('.github', 'Process completed with exit code 1.')


def data():
    """Run 11: Test Web 1 failed (a Vitest test), Fork kit tests 1 failed (the runner names four tests, two shown) and
    fork-ci-result failed with them; all passed on attempt 2. Run 12: the same Vitest test again, in attempts 1 and 2
    (the second with the browser project's title), and Test 2 failed in its setup step (no test named). Run 13 passed
    at once: its jobs are never read. Run 14 (another day) re-ran a job that had passed: nothing failed."""
    return {
        'remaining': 4000,
        'runs': {'2026-11-23': [run(11, 2), run(13, 1)], '2026-11-22': [run(12, 3)], '2026-11-21': [run(14, 2)]},
        'jobs': {
            '11': [job(111, 1, 'Test Web 1', 'failure', 'Test'), job(112, 1, 'Fork kit tests 1', 'failure', 'Test'),
                   job(113, 1, 'fork-ci-result', 'failure', 'Check'), job(114, 2, 'Test Web 1'),
                   job(115, 2, 'Fork kit tests 1'), job(116, 2, 'fork-ci-result'), job(117, 1, 'Lint')],
            '12': [job(121, 1, 'Test Web 1', 'failure', 'Test'), job(122, 1, 'Test 2', 'failure', 'Install packages'),
                   job(125, 2, 'Test Web 1', 'failure', 'Test'), job(123, 3, 'Test Web 1'), job(124, 2, 'Test 2')],
            '14': [job(141, 1, 'Lint'), job(142, 2, 'Lint')],
        },
        'notes': {
            '111': [DONE, note(WEB, 'AssertionError: expected 1 to be 2\n\n- Expected', 'src/a.browser.test.tsx > '
                               'Composer > bolds a word'),
                    note('.github', 'a warning', level='warning')],
            '112': [DONE, note(KIT, f'{KIT} failed (exit 1): T.test_a, T.test_b and 2 more')],
            '121': [note(WEB, 'AssertionError: expected 1 to be 3',
                         'src/a.browser.test.tsx > Composer > bolds a word')],
            '125': [note(WEB, 'AssertionError: expected 1 to be 4',
                         '[browser (chromium)] src/a.browser.test.tsx > Composer > bolds a word')],
            '122': [DONE],
        },
    }


class Flakes(gf.Temp):

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.tmp, 'gh-calls.jsonl')
        self.data_path = os.path.join(self.tmp, 'gh-data.json')
        self.serve(data())
        self.gh = self.script('gh', f"""
            import json, sys
            from urllib.parse import parse_qs, urlsplit
            a = sys.argv[1:]
            with open({self.log!r}, 'a') as log:
                log.write(json.dumps(a) + '\\n')
            d = json.load(open({self.data_path!r}))
            assert a[0] == 'api' and len(a) == 2, a
            if d.get('fail') and d['fail'] in a[1]:
                sys.stderr.write('HTTP 502: Bad Gateway\\n')
                sys.exit(1)
            if a[1] == 'rate_limit':
                print(json.dumps({{'resources': {{'core': {{'remaining': d['remaining']}}}}}}))
                sys.exit(0)
            u = urlsplit(a[1])
            q = {{k: v[0] for k, v in parse_qs(u.query).items()}}
            page, size = int(q['page']), int(q['per_page'])
            parts = u.path.split('/')
            assert parts[:3] == ['repos', 'example-owner', 'app'], parts
            if parts[-1] == 'runs' and parts[3] == 'actions':
                assert q['status'] == 'success' and q['exclude_pull_requests'] == 'true', q
                items = d['runs'].get(q['created'], [])
                total = d.get('total', {{}}).get(q['created'], len(items))
                print(json.dumps({{'total_count': total, 'workflow_runs': items[(page - 1) * size:page * size]}}))
            elif parts[3:5] == ['actions', 'runs'] and parts[6:] == ['jobs']:
                assert q['filter'] == 'all', q
                items = d['jobs'][parts[5]]
                print(json.dumps({{'total_count': len(items), 'jobs': items[(page - 1) * size:page * size]}}))
            elif parts[3] == 'check-runs' and parts[5:] == ['annotations']:
                print(json.dumps(d['notes'].get(parts[4], [])[(page - 1) * size:page * size]))
            else:
                raise SystemExit('unknown call ' + a[1])
        """)

    def serve(self, d):
        with open(self.data_path, 'w') as f:
            json.dump(d, f)

    def write(self, rel, body):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(body if isinstance(body, str) else json.dumps(body))

    def check(self, options=None, code=0, repo=REPO):
        ctx = {'version': contract.VERSION, 'project': {'name': 'example', 'repo': repo, 'root': self.root},
               'check': 'flakes', 'options': options or {}, 'fix': False, 'today': '2026-11-23', 'gh': self.gh}
        r = subprocess.run([sys.executable, '-I', '-B', os.path.join(gf.CHECKS, 'flakes')], input=json.dumps(ctx),
                           capture_output=True, text=True, cwd=self.root, timeout=120)
        self.assertEqual(r.returncode, code, r.stderr)
        self.stderr = r.stderr
        return [contract.parse_finding(ln) for ln in r.stdout.splitlines() if ln.strip()] if code == 0 else r.stdout

    def calls(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            out = [json.loads(ln)[1] for ln in f]
        os.unlink(self.log)
        return out

    def test_a_test_that_failed_then_passed_on_a_re_run_is_reported_by_name_unless_a_list_holds_it(self):
        self.write('.github/fork-known-flakes.json', {'version': 1, 'flakes': [{'test': 'other.test.ts', 'issue': 8}]})
        self.write('.github/fork-quarantine/README.md', 'not an entry')
        self.write('.github/fork-quarantine/9-a.json', {'test': KIT, 'name': 'T.test_a', 'issue': 9, 'since':
                                                        '2026-11-22T00:00:00Z', 'until': '2099-01-01T00:00:00Z'})
        # ended: it holds nothing
        self.write('.github/fork-quarantine/7-b.json', {'test': KIT, 'name': 'T.test_b', 'issue': 7, 'since':
                                                        '2026-11-01T00:00:00Z', 'until': '2026-11-02T00:00:00Z'})
        found = self.check({'ignoreJobs': ['fork-ci-result']})
        got = [(f['id'], f['severity'], f['where'], f['text']) for f in found]
        self.assertEqual(got, [
            ('flakes.summary', 'info', '', '2 runs in the last 2 days passed only on a re-run of the same commit: '
             '5 failed jobs passed on the re-run; 3 tests failed in them (3 by name), 1 job with no test named'),
            ('flakes.test', 'warn', WEB, 'Composer > bolds a word failed, then passed on a re-run of the same commit, '
             'in 2 runs (11 (attempt 1), 12 (attempts 1, 2); Test Web 1): AssertionError: expected 1 to be 2; no list '
             'holds it'),
            ('flakes.test', 'info', KIT, 'T.test_a failed, then passed on a re-run of the same commit, in 1 run '
             f'(11 (attempt 1); Fork kit tests 1): {KIT} failed (exit 1): T.test_a, T.test_b and 2 more; '
             'quarantined until 2099-01-01T00:00:00Z (#9)'),
            ('flakes.test', 'warn', KIT, 'T.test_b failed, then passed on a re-run of the same commit, in 1 run '
             f'(11 (attempt 1); Fork kit tests 1): {KIT} failed (exit 1): T.test_a, T.test_b and 2 more; no list '
             'holds it'),
            ('flakes.job', 'info', '', 'job "Test 2" of Fork tests failed at step "Install packages" with no test '
             'named, then passed on a re-run, in 1 run (12 (attempt 1))'),
        ])
        self.assertEqual(found[1]['fix'], 'open an issue to fix it and list the test in '
                         '.github/fork-known-flakes.json; the failed attempt: gh run view 11 -R example-owner/app '
                         '--attempt 1 --log-failed')
        calls = self.calls()
        self.assertEqual(calls[:4], [
            'rate_limit',
            *[f'repos/example-owner/app/actions/runs?status=success&created={d}&exclude_pull_requests=true'
              '&per_page=100&page=1' for d in ('2026-11-21', '2026-11-22', '2026-11-23')]])
        # Jobs of the re-run runs only; annotations of the jobs that failed and then passed only (not the ignored one).
        self.assertEqual(sorted(c.split('/')[5] for c in calls if '/jobs?' in c), ['11', '12', '14'])
        self.assertEqual(sorted(c.split('/')[4] for c in calls if '/annotations' in c),
                         ['111', '112', '121', '122', '125'])
        # A file-level list holds every test of its file; a broken list is a warning and holds nothing.
        self.write('.github/fork-known-flakes.json', {'version': 1, 'flakes': [{'test': WEB, 'issue': 8}]})
        web = [f for f in self.check() if f['where'] == WEB]
        self.assertEqual([(f['severity'], f['text'][-28:]) for f in web], [('info', 'listed as a known flake (#8)')])
        self.write('.github/fork-known-flakes.json', '{"flakes": ')
        found = self.check()
        self.assertEqual(found[0]['id'], 'flakes.list-unreadable')
        self.assertEqual([f['severity'] for f in found if f['where'] == WEB], ['warn'])

    def test_a_job_that_fails_with_no_test_named_in_two_runs_is_a_warning(self):
        d = data()
        d['notes']['121'] = [DONE]
        d['jobs']['12'][0]['steps'][-1]['name'] = 'Test'
        self.serve(d)
        jobs = [f for f in self.check({'ignoreJobs': ['fork-ci-result']}) if f['id'] == 'flakes.job']
        self.assertEqual([(f['severity'], f['text']) for f in jobs], [
            ('info', 'job "Test 2" of Fork tests failed at step "Install packages" with no test named, then passed on '
             'a re-run, in 1 run (12 (attempt 1))'),
            ('info', 'job "Test Web 1" of Fork tests failed at step "Test" with no test named, then passed on a '
             're-run, in 1 run (12 (attempt 1))')])
        d['notes']['111'] = [DONE]
        self.serve(d)
        jobs = [f for f in self.check({'ignoreJobs': ['fork-ci-result']}) if f['id'] == 'flakes.job']
        self.assertEqual([(f['severity'], f['text'][:16]) for f in jobs],
                         [('warn', 'job "Test Web 1"'), ('info', 'job "Test 2" of ')])

    def test_named_workflows_are_listed_each_and_a_day_over_the_listing_cap_is_partial(self):
        d = data()
        d['total'] = {'2026-11-23': 1500}
        self.serve(d)
        found = self.check({'workflows': ['fork-tests.yml', 'ci.yml'], 'days': 1, 'ignoreJobs': ['fork-ci-result']})
        self.assertTrue(found[0]['text'].startswith('2 runs in the last 1 day (fork-tests.yml, ci.yml) passed'),
                        found[0])
        self.assertEqual(found[-1]['id'], 'flakes.partial')
        self.assertEqual(found[-1]['text'], 'GitHub lists at most 1000 runs for one day, and 2026-11-23 had more: the '
                                            'report covers only what was read')
        listed = [c.split('?')[0] for c in self.calls() if c.endswith('&page=1') and 'status=success' in c]
        self.assertEqual(listed, [f'repos/example-owner/app/actions/workflows/{w}/runs'
                                  for _ in range(2) for w in ('fork-tests.yml', 'ci.yml')])

    def test_the_call_budget_and_a_low_rate_limit_cut_the_report_short(self):
        found = self.check({'maxCalls': 4})     # the three listings and the first run's jobs
        self.assertEqual([f['id'] for f in found], ['flakes.summary', 'flakes.partial'])
        self.assertEqual(found[-1]['text'], 'maxCalls (4) ran out: the report covers only what was read')
        self.calls()
        d = data()
        d['remaining'] = 10
        self.serve(d)
        found = self.check()
        self.assertEqual([(f['id'], f['text']) for f in found], [
            ('flakes.summary', 'no run in the last 2 days passed only on a re-run'),
            ('flakes.partial', '10 GitHub calls left this hour (under minRemaining 1000): the report covers only what '
             'was read')])
        self.assertEqual(self.calls(), ['rate_limit'])

    def test_bad_options_a_github_error_and_no_repository(self):
        for options in ({'nope': 1}, {'days': 0}, {'workflows': 'x.yml'}, {'knownFlakes': '/etc/x.json'},
                        {'quarantine': '../x'}, {'maxCalls': 0}):
            self.assertEqual(self.check(options, code=1), '', options)
            self.assertIn('flakes: ', self.stderr, options)
        d = data()
        d['fail'] = '/jobs'
        self.serve(d)
        self.assertEqual(self.check(code=1), '')
        self.assertEqual([(f['id'], f['severity']) for f in self.check(repo='')], [('flakes.no-repo', 'info')])


if __name__ == '__main__':
    unittest.main()
