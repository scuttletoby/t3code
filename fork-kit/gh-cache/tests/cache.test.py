"""gh-cache: the wrapper against a fake gh that counts its calls and serves 200/304 with ETags (tests/fake_gh.py).
No network, no real gh.

  python3 -I -B fork-kit/gh-cache/tests/cache.test.py
"""
import json, os, shutil, subprocess, sys, tempfile, time, unittest

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WRAPPER = os.path.join(KIT, 'bin', 'gh-cache')
FAKE = os.path.join(KIT, 'tests', 'fake_gh.py')
PR_VIEW = ['pr', 'view', '5', '-R', 'o/r', '--json', 'title']


class Cache(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='gh-cache-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fake_dir = self.mkdir('fake')
        bin_dir = self.mkdir('bin')
        self.real = os.path.join(bin_dir, 'real-gh')
        with open(self.real, 'w') as f:
            f.write(f'#!/bin/sh\nexec {sys.executable} -I -B {FAKE} "$@"\n')
        os.chmod(self.real, 0o755)
        self.gh = os.path.join(bin_dir, 'gh')
        os.symlink(WRAPPER, self.gh)
        # without a usable config the wrapper takes the next gh on PATH: the fake, never a real one
        os.symlink(self.real, os.path.join(self.mkdir('fake-bin'), 'gh'))
        self.config(ttl_seconds=20)
        self.env = {'PATH': os.pathsep.join([bin_dir, os.path.join(self.tmp, 'fake-bin'), '/usr/bin', '/bin']), 'HOME': self.tmp,
                    'FAKE_GH_DIR': self.fake_dir, 'XDG_CACHE_HOME': self.mkdir('cache'),
                    'GH_CACHE_CONFIG': os.path.join(self.tmp, 'config.json'), 'GH_CONFIG_DIR': self.mkdir('ghconf')}
        self.put('rest', '{"name":"one","items":[1,"two"]}')
        self.put('gql', '{"data":{"title":"first"}}\n')

    def mkdir(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path, exist_ok=True)
        return path

    def config(self, **values):
        with open(os.path.join(self.tmp, 'config.json'), 'w') as f:
            json.dump(dict({'real_gh': self.real}, **values), f)

    def put(self, name, text):
        with open(os.path.join(self.fake_dir, name), 'w') as f:
            f.write(text)

    def run_gh(self, argv, stdin=b'', **env):
        return subprocess.run([self.gh] + argv, input=stdin, capture_output=True, env=dict(self.env, **env), cwd=self.tmp)

    def direct(self, argv):
        """What the real (fake) gh prints for argv, without the wrapper."""
        return subprocess.run([self.real] + argv, capture_output=True, env=self.env).stdout

    def calls(self):
        try:
            with open(os.path.join(self.fake_dir, 'calls.jsonl')) as f:
                return [json.loads(line) for line in f]
        except FileNotFoundError:
            return []

    def results(self):
        with open(os.path.join(self.env['XDG_CACHE_HOME'], 'gh-cache', 'stats.jsonl')) as f:
            return [json.loads(line)['r'] for line in f]

    def test_rest_get_asks_with_the_etag_and_a_304_serves_the_stored_output(self):
        argv = ['api', 'repos/o/r/labels']
        first, second = self.run_gh(argv), self.run_gh(argv)
        self.assertEqual((first.returncode, second.returncode), (0, 0), second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual(second.stderr, b'')
        sent = self.calls()[1]['argv']
        self.assertIn('--include', sent)
        self.assertTrue(sent[sent.index('-H') + 1].startswith('If-None-Match: W/"'))
        self.put('rest', '{"name":"changed","items":[]}')
        self.assertEqual(self.run_gh(argv).stdout, b'{"name":"changed","items":[]}')
        self.assertEqual(self.results(), ['miss', '304', 'miss'])

    def test_jq_output_is_what_the_real_gh_prints(self):
        for argv in (['api', 'repos/o/r/x'], ['api', 'repos/o/r/x', '--jq', '.name'],
                     ['api', 'repos/o/r/x', '-q', '.items[]']):
            with self.subTest(argv):
                want = self.direct(argv)
                self.assertTrue(want)
                self.assertEqual(self.run_gh(argv).stdout, want)       # stored from a 200
                self.assertEqual(self.run_gh(argv).stdout, want)       # served on a 304
        self.assertEqual(self.results(), ['miss', '304'] * 3)

    def test_graphql_reads_are_served_for_the_ttl(self):
        self.config(ttl_seconds=2)
        query = ['api', 'graphql', '-f', 'query=query { viewer { login } }']
        for argv in (PR_VIEW, query):
            self.assertEqual(self.run_gh(argv).stdout, b'{"data":{"title":"first"}}\n')
        self.put('gql', '{"data":{"title":"second"}}\n')
        self.assertEqual(self.run_gh(PR_VIEW).stdout, b'{"data":{"title":"first"}}\n')
        self.assertEqual(len(self.calls()), 2)
        time.sleep(2.1)
        self.assertEqual(self.run_gh(PR_VIEW).stdout, b'{"data":{"title":"second"}}\n')
        self.assertEqual(len(self.calls()), 3)

    def test_failing_or_pending_checks_are_answers_and_are_served_for_the_ttl(self):
        argv = ['pr', 'checks', '5', '-R', 'o/r']
        for exit_code in (8, 1):
            self.put('checks_exit', str(exit_code))
            self.run_gh(['pr', 'edit', '5', '-R', 'o/r', '--add-label', 'x'])      # a write: the next read is fresh
            first, second = self.run_gh(argv), self.run_gh(argv)
            self.assertEqual([(r.returncode, r.stdout, r.stderr) for r in (first, second)],
                             [(exit_code, b'{"data":{"title":"first"}}\n', b'')] * 2)
        self.assertEqual([c['argv'][:2] for c in self.calls()], [['pr', 'edit'], ['pr', 'checks']] * 2)

    def test_concurrent_identical_calls_send_one_request(self):
        self.put('sleep', '0.8')
        argv = ['api', 'graphql', '--input', '-']
        body = b'{"query":"query { viewer { login } }"}'
        procs = [subprocess.Popen([self.gh] + argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=self.env, cwd=self.tmp) for _ in range(5)]
        outs = [p.communicate(body)[0] for p in procs]
        self.assertEqual([p.returncode for p in procs], [0] * 5)
        self.assertEqual(set(outs), {b'{"data":{"title":"first"}}\n'})
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.calls()[0]['stdin'], body.decode())

    def test_writes_pass_through_and_drop_their_repositorys_entries(self):
        other = ['pr', 'view', '5', '-R', 'x/y', '--json', 'title']
        self.run_gh(PR_VIEW), self.run_gh(other)
        merged = self.run_gh(['pr', 'merge', '5', '-R', 'O/R', '--squash'])
        self.assertEqual((merged.returncode, merged.stdout), (0, b'merged\n'))
        self.put('gql', '{"data":{"title":"after merge"}}\n')
        self.assertEqual(self.run_gh(PR_VIEW).stdout, b'{"data":{"title":"after merge"}}\n')
        self.assertEqual(self.run_gh(other).stdout, b'{"data":{"title":"first"}}\n')      # another repository
        mutation = b'{"query":"mutation { addStar(input:{starrableId:\\"x\\"}) { clientMutationId } }"}'
        done = self.run_gh(['api', 'graphql', '--input', '-'], stdin=mutation)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(self.calls()[-1]['stdin'], mutation.decode())
        self.put('gql', '{"data":{"title":"after mutation"}}\n')
        self.assertEqual(self.run_gh(other).stdout, b'{"data":{"title":"after mutation"}}\n')
        self.assertEqual([c['argv'][:2] for c in self.calls()],
                         [['pr', 'view'], ['pr', 'view'], ['pr', 'merge'], ['pr', 'view'], ['api', 'graphql'],
                          ['pr', 'view']])

    def test_gh_cache_off_is_the_real_gh(self):
        for _ in range(2):
            self.assertEqual(self.run_gh(PR_VIEW, GH_CACHE='off').stdout, b'{"data":{"title":"first"}}\n')
        self.assertEqual(len(self.calls()), 2)
        self.assertFalse(os.path.exists(os.path.join(self.env['XDG_CACHE_HOME'], 'gh-cache')))

    def test_a_failed_call_is_never_stored_and_a_recent_answer_covers_an_outage(self):
        self.config(ttl_seconds=0.2, stale_on_error_seconds=0)
        self.put('fail', '502')
        for argv in (PR_VIEW, ['api', 'repos/o/r/x']):
            failed = self.run_gh(argv)
            self.assertEqual(failed.returncode, 1)
            self.assertIn(b'502', failed.stderr)
        self.put('fail', '')
        self.assertEqual(self.run_gh(PR_VIEW).stdout, b'{"data":{"title":"first"}}\n')
        self.assertEqual(self.run_gh(['api', 'repos/o/r/x']).returncode, 0)
        self.assertNotIn('-H', self.calls()[-1]['argv'])       # no ETag was stored from the failure
        time.sleep(0.3)
        self.put('fail', '502')
        self.assertEqual(self.run_gh(PR_VIEW).returncode, 1)  # stale_on_error 0: the failure shows
        self.config(ttl_seconds=0.2, stale_on_error_seconds=60)
        stale = self.run_gh(PR_VIEW)
        self.assertEqual((stale.returncode, stale.stdout), (0, b'{"data":{"title":"first"}}\n'))
        self.assertIn(b'served a stored answer', stale.stderr)

    def test_a_used_up_rate_limit_says_when_it_resets_and_stats_show_the_real_budget(self):
        self.config(stale_on_error_seconds=0)
        reset = int(time.time()) + 3600
        self.put('reset', str(reset))
        first = self.run_gh(['api', 'repos/o/r/x'])
        self.assertEqual(first.returncode, 0)
        self.put('rest', '{"name":"changed","items":[]}')
        self.put('fail', '403')
        failed = self.run_gh(['api', 'repos/o/r/x'])
        self.assertEqual(failed.returncode, 1)
        self.assertIn(time.strftime('used up until %H:%M:%SZ', time.gmtime(reset)).encode(), failed.stderr)
        done = subprocess.run([sys.executable, '-I', '-B', WRAPPER, 'stats', '--json', '--by-caller'], env=self.env,
                              capture_output=True, check=True)
        summary = json.loads(done.stdout)
        self.assertEqual([(q['resource'], q['remaining'], q['reset']) for q in summary['quota']], [('core', 0, reset)])
        self.assertEqual(sum(c.get('rest/fail', 0) for c in summary['callers_per_hour'].values()) > 0, True)
        # Even with nothing left a GET is asked (a 304 is free): a change is never hidden.
        self.put('fail', '')
        self.assertEqual(self.run_gh(['api', 'repos/o/r/x']).stdout, b'{"name":"changed","items":[]}')

    def test_bulk_yields_only_to_its_own_real_unexpired_response(self):
        self.put('reset', str(int(time.time()) + 600))
        self.put('left', '990')
        read = ['api', 'repos/o/r/actions/runs']
        self.assertEqual(self.run_gh(read).returncode, 0)
        self.put('left', '4990')
        self.assertEqual(self.run_gh(['api', 'rate_limit']).returncode, 0)
        bulk = ['run', 'view', '1', '--log-failed']
        held = self.run_gh(bulk)
        self.assertEqual(held.returncode, 75)
        self.assertIn(b'990 core requests left', held.stderr)
        self.assertEqual(self.run_gh(read + ['--paginate']).returncode, 75)
        self.assertEqual(self.run_gh(read, GH_CACHE_BULK='1').returncode, 75)
        self.assertEqual(self.run_gh(['run', 'view', '1']).returncode, 75)
        self.assertEqual(self.run_gh(['run', 'watch', '1']).returncode, 75)
        self.assertEqual(len(self.calls()), 2)
        self.assertEqual(self.run_gh(bulk, GH_TOKEN='app').returncode, 0)
        self.assertEqual(self.run_gh(bulk, GH_CACHE_PRIORITY='1').returncode, 0)
        self.assertEqual(self.run_gh(['pr', 'merge', '12'], GH_CACHE_BULK='1').returncode, 0)
        folder = os.path.join(self.env['XDG_CACHE_HOME'], 'gh-cache')
        path = os.path.join(folder, next(f for f in os.listdir(folder) if f.startswith('quota-')))
        with open(path) as f:
            q = json.load(f)
        for old in (dict(q, real=False), dict(q, reset=1), dict(q, login='other'), None):
            with open(path, 'w') as f:
                f.write(json.dumps(old) if old else '{')
            self.assertEqual(self.run_gh(bulk).returncode, 0)

    def test_the_bulk_reserve_shrinks_with_a_smaller_budget(self):
        self.put('reset', str(int(time.time()) + 600))
        for limit, left, code in ((5000, 1501, 0), (5000, 1500, 75), (1000, 999, 0), (1000, 301, 0), (1000, 300, 75),
                                  (60, 59, 0), (60, 18, 75)):
            token = {'GH_TOKEN': 'limit-%d-%d' % (limit, left)}
            self.put('limit', str(limit))
            self.put('left', str(left))
            self.assertEqual(self.run_gh(['api', 'repos/o/r/actions/runs'], **token).returncode, 0)
            self.assertEqual(self.run_gh(['run', 'view', '1'], **token).returncode, code, (limit, left))

    def test_a_clock_a_little_behind_githubs_keeps_the_low_budget(self):
        self.put('reset', str(int(time.time()) + 3630))         # a new hour by GitHub's clock
        for left in ('900', '950'):                             # the second answer is an older one that came late
            self.put('left', left)
            self.assertEqual(self.run_gh(['api', 'repos/o/r/actions/runs?n=' + left]).returncode, 0)
        held = self.run_gh(['run', 'view', '1'])
        self.assertEqual(held.returncode, 75)
        self.assertIn(b'900 core requests left', held.stderr)

    def callers_over_ssh(self, script):
        ssh = os.path.join(self.tmp, 'fake-bin', 'ssh')
        with open(ssh, 'w') as f:
            f.write('#!/bin/sh\n' + script)
        os.chmod(ssh, 0o755)
        cmd = [sys.executable, '-IB', WRAPPER, 'callers', '--no-journal', '--traces', os.path.join(self.tmp, 'none')]
        return subprocess.run(cmd + ['--ssh', 'peer'], capture_output=True, env=self.env, text=True)

    def test_an_idle_ssh_host_is_complete_and_one_that_cannot_be_read_is_not(self):
        idle = self.callers_over_ssh('exit 0\n')
        self.assertEqual(idle.returncode, 0, idle.stderr)
        self.assertIn('no recent records for peer', idle.stderr)
        self.assertNotIn('incomplete', idle.stderr)
        for script in ('echo "not a record"\n', 'exit 255\n'):
            broken = self.callers_over_ssh(script)
            self.assertEqual(broken.returncode, 1, script)
            self.assertIn('incomplete or offline: peer', broken.stderr)

    def test_records_of_a_host_whose_clock_differs_a_little_count(self):
        now = time.time()
        rows = [{'t': now + offset, 'k': 'rest', 'u': who, 'route': 'pulls', 'status': 200} for offset, who in (
            (30, 'ahead'), (-3630, 'behind'), (600, 'future'), (-4200, 'past'))]
        rows.append({'t': now + 30, 'k': 'rest-304-summary', 'entries': [{'u': 'summary', 'route': 'pulls', 'count': 2}]})
        peer = os.path.join(self.tmp, 'peer.jsonl')
        with open(peer, 'w') as f:
            f.write(''.join(json.dumps(r) + '\n' for r in rows))
        seen = self.callers_over_ssh("cat '%s'\n" % peer)
        self.assertEqual({line.split()[6] for line in seen.stdout.splitlines()[1:]}, {'ahead', 'behind', 'summary'})
        self.assertEqual(seen.returncode, 0, seen.stderr)

    def test_single_job_lists_yield_only_for_a_busy_caller_in_the_same_low_window(self):
        def jobs(i, **env):
            path = 'repos/o/r/actions/runs/%d/jobs?per_page=100' % i
            return self.run_gh(['api', path], **dict({'GH_CACHE_CALLER': 'sweep'}, **env))

        self.put('reset', str(int(time.time()) + 600))
        self.put('left', '1500')
        for i in range(4):
            self.assertEqual(jobs(i).returncode, 0)
        for _ in range(2):
            self.assertEqual(jobs(0).returncode, 0)  # free conditional reads
        self.assertEqual(jobs(40, GH_CACHE_CALLER='other').returncode, 0)
        self.assertEqual(jobs(41, GH_TOKEN='app').returncode, 0)
        self.assertEqual(jobs(4).returncode, 0)
        folder = os.path.join(self.env['XDG_CACHE_HOME'], 'gh-cache')
        stats = os.path.join(folder, 'stats.jsonl')
        os.replace(stats, stats + '.1')
        with open(stats, 'w') as f:
            f.write('{"route":"actions/jobs"}\n{"route":"actions/jobs"\n')
        held = jobs(5)
        self.assertEqual(held.returncode, 75)
        self.assertIn(b'five job lists', held.stderr)
        self.assertEqual(len(self.calls()), 9)
        self.assertEqual(jobs(5, GH_CACHE_PRIORITY='1').returncode, 0)
        self.assertEqual(self.run_gh(['api', 'repos/o/r/pulls/3'], GH_CACHE_CALLER='sweep').returncode, 0)
        with open(stats + '.1') as f:
            rows = [json.loads(line) for line in f]
        rows[0]['t'] -= 61
        rows[1]['reset'] -= 1
        with open(stats + '.1', 'w') as f:
            for row in rows:
                print(json.dumps(row), file=f)
        self.assertEqual(jobs(6).returncode, 0)

    def test_callers_joins_headers_and_unique_native_spans_without_command_arguments(self):
        api = ['api', 'repos/o/private/actions/runs/123/jobs?secret=hush']
        for argv in (api, api, api + ['--include']):
            result = self.run_gh(argv, GH_CACHE_CALLER='worker')
            self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, self.direct(api + ['--include']))
        write = ['api', 'repos/o/private/issues', '-X', 'POST', '--input', '-']
        posted = self.run_gh(write, stdin=b'{"text":"hush"}')
        self.assertEqual(posted.stdout, b'{"name":"one","items":[1,"two"]}')
        self.assertEqual(self.calls()[-1]['stdin'], '{"text":"hush"}')
        self.assertEqual(len(self.calls()), 5)
        logs = self.mkdir('.t3/userdata/logs')
        span = {
            'spanId': 'one',
            'endTimeUnixNano': str(time.time_ns()),
            'attributes': {
                'github.kind': 'rest',
                'github.operation': 'runs',
                'http.response.status_code': 200,
                'github.ratelimit.remaining': 123,
                'url.full': 'private',
            },
        }
        with open(os.path.join(logs, 'server.trace.ndjson'), 'w') as f:
            f.write((json.dumps(span) + '\n') * 2 + '{')
        path = os.path.join(self.env['XDG_CACHE_HOME'], 'gh-cache', 'stats.jsonl')
        with open(path, 'a') as f:
            f.write(json.dumps({'t': time.time(), 'k': 'read', 'r': 'pass', 'c': 'run view'}) + '\nnull\n{')
        cmd = [sys.executable, '-IB', WRAPPER, 'callers', '--no-journal']
        log = subprocess.check_output(cmd + ['--jsonl'], env=self.env)
        self.assertNotIn(b'private', log)
        self.assertNotIn(b'hush', log)
        rows = [json.loads(line) for line in log.splitlines()]
        self.assertEqual(len(rows), 6)
        self.assertEqual([r['status'] for r in rows if r['k'] == 'write'], [200])
        self.assertEqual(
            [(r['status'], r['route']) for r in rows if r.get('u') == 'worker'],
            [(200, 'actions/jobs'), (304, 'actions/jobs'), (200, 'actions/jobs')],
        )
        self.assertEqual([r['remaining'] for r in rows if r.get('u') == 't3-server'], [123])
        import gzip
        sealed = self.mkdir('.local/share/t3-log-archive/v2/trace')
        with gzip.open(os.path.join(sealed, '1.gz'), 'wt') as f:
            print(json.dumps(span), json.dumps(dict(span, spanId='two')), sep='\n', file=f)
        archived = subprocess.check_output(cmd + ['--jsonl', '--archive'], env=self.env)
        self.assertEqual(len([s for s in archived.splitlines() if json.loads(s).get('u') == 't3-server']), 2)
        self.assertIn(b'worker actions/jobs', subprocess.check_output(cmd, env=self.env))
        ssh = os.path.join(self.tmp, 'fake-bin', 'ssh')
        with open(ssh, 'w') as f:
            f.write('#!/bin/sh\nexit 255\n')
        os.chmod(ssh, 0o755)
        partial = subprocess.run(cmd + ['--ssh', 'offline'], capture_output=True, env=self.env)
        self.assertEqual(partial.returncode, 1)
        self.assertIn(b'offline', partial.stderr)
        self.assertIn(b'worker actions/jobs', partial.stdout)

    def test_callers_reads_rest_304_summaries_with_identical_charged_counts(self):
        now = time.time() - 5
        before_path = os.path.join(self.tmp, 'before.jsonl')
        after_path = os.path.join(self.tmp, 'after.jsonl')
        charged_rows = [
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/runs', 'status': 200, 'resource': 'core', 'reset': 1700003600},
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/runs', 'status': 200, 'resource': 'core', 'reset': 1700003600},
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/jobs', 'status': 502, 'resource': 'core', 'reset': 1700003600},
        ]
        per_call_304 = [
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/runs', 'status': 304, 'resource': 'core', 'reset': 1700003600},
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/runs', 'status': 304, 'resource': 'core', 'reset': 1700003600},
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/runs', 'status': 304, 'resource': 'core', 'reset': 1700003600},
            {'t': now, 'k': 'rest', 'u': 'fleet/disp.service', 'route': 'actions/jobs', 'status': 304, 'resource': 'core', 'reset': 1700003600},
        ]
        summary_304 = {
            't': now,
            'k': 'rest-304-summary',
            'u': 'fleet/disp.service',
            'status': 304,
            'since': now - 300,
            'total': 4,
            'callers': {'fleet/disp.service': 4},
            'entries': [
                {'u': 'fleet/disp.service', 'route': 'actions/runs', 'resource': 'core', 'reset': 1700003600, 'count': 3},
                {'u': 'fleet/disp.service', 'route': 'actions/jobs', 'resource': 'core', 'reset': 1700003600, 'count': 1},
            ],
        }
        with open(before_path, 'w') as f:
            for r in charged_rows + per_call_304:
                f.write(json.dumps(r) + '\n')
        with open(after_path, 'w') as f:
            for r in charged_rows + [summary_304]:
                f.write(json.dumps(r) + '\n')
        base = [sys.executable, '-IB', WRAPPER, 'callers', '--no-journal', '--traces', os.path.join(self.tmp, 'no-traces')]
        out_before = subprocess.check_output(base + ['--input', before_path], env=self.env, text=True)
        out_after = subprocess.check_output(base + ['--input', after_path], env=self.env, text=True)
        self.assertEqual(out_before, out_after)
        self.assertIn('   2     3     0       0      0 local fleet/disp.service actions/runs core ? 1700003600', out_after)
        self.assertIn('   0     1     1       0      0 local fleet/disp.service actions/jobs core ? 1700003600', out_after)
        # Also verify --jsonl preserves count > 1 for --ssh aggregation
        jsonl_out = subprocess.check_output(base + ['--input', after_path, '--jsonl'], env=self.env, text=True)
        parsed = [json.loads(line) for line in jsonl_out.splitlines()]
        runs_304 = [r for r in parsed if r.get('status') == 304 and r.get('route') == 'actions/runs']
        self.assertEqual(len(runs_304), 1)
        self.assertEqual(runs_304[0].get('count'), 3)

    def test_watchers_poll_no_faster_than_the_floor(self):
        cases = [(['run', 'watch', '5'], ['run', 'watch', '5', '--interval=60']),
                 (['run', 'watch', '5', '-i', '3', '--exit-status'], ['run', 'watch', '5', '--exit-status', '--interval=60']),
                 (['run', 'watch', '-i2', '5', '--interval=9'], ['run', 'watch', '5', '--interval=60']),
                 (['run', 'watch', '5', '--interval', '120'], ['run', 'watch', '5', '--interval', '120']),
                 (['pr', 'checks', '7', '--watch', '-i=5', '-R', 'o/r'], ['pr', 'checks', '7', '--watch', '-R', 'o/r',
                                                                           '--interval=60']),
                 (['pr', 'checks', '7', '--watch=1', '--', 'x'], ['pr', 'checks', '7', '--watch=1', '--interval=60',
                                                                  '--', 'x']),
                 (['pr', 'checks', '7', '-i', '3'], ['pr', 'checks', '7', '-i', '3'])]       # no --watch: one read
        for argv, sent in cases:
            self.run_gh(argv)
            self.assertEqual(self.calls()[-1]['argv'], sent, argv)
        self.config(watch_min_interval_seconds=5.5)     # never faster than gh's own 10 s; a part second rounds up
        for argv, sent in ((['pr', 'checks', '7', '--watch'], ['pr', 'checks', '7', '--watch']),
                           (['run', 'watch', '5'], ['run', 'watch', '5', '--interval=6'])):
            self.run_gh(argv)
            self.assertEqual(self.calls()[-1]['argv'], sent, argv)
        self.config(watch_min_interval_seconds=0)
        self.run_gh(['run', 'watch', '5'])
        self.assertEqual(self.calls()[-1]['argv'], ['run', 'watch', '5'])

    def test_a_cache_error_falls_back_to_the_real_gh(self):
        with open(os.path.join(self.tmp, 'not-a-folder'), 'w') as f:
            f.write('x')
        for env in ({'XDG_CACHE_HOME': os.path.join(self.tmp, 'not-a-folder')}, {}):
            if not env:
                with open(self.env['GH_CACHE_CONFIG'], 'w') as f:
                    f.write('{broken')
            done = self.run_gh(PR_VIEW, **env)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b'{"data":{"title":"first"}}\n', b''))
        self.assertEqual(len(self.calls()), 2)

    def board(self):
        """(real board reads, probe requests with their variables) the fake saw."""
        calls = self.calls()
        return ([c for c in calls if c['argv'][:1] == ['project']],
                [json.loads(c['stdin'])['variables'] for c in calls if c['stdin'] and 'ProjectV2' in c['stdin']])

    def test_board_reads_are_served_while_the_probe_sees_no_change(self):
        argv = ['project', 'item-list', '1', '--owner', 'o', '--limit', '500', '--format', 'json']
        self.put('project', '{"items":[1]}\n')
        self.put('probe_items', '150')
        first, second = self.run_gh(argv), self.run_gh(argv)
        self.assertEqual((first.returncode, first.stdout), (0, b'{"items":[1]}\n'))
        self.assertEqual((second.returncode, second.stdout, second.stderr), (0, first.stdout, b''))
        real, probes = self.board()
        self.assertEqual(len(real), 1)
        # two pages up to the limit, fields with the first only
        self.assertEqual([(p['first'], p['after'], p['fields']) for p in probes[:2]], [(100, None, True), (100, '99', False)])
        self.put('probe', 't2')                                     # an item or field changed
        self.put('project', '{"items":[2]}\n')
        self.assertEqual(self.run_gh(argv).stdout, b'{"items":[2]}\n')
        self.put('project', '{"items":[3]}\n')
        self.config(project_max_age_seconds=0)                      # renames the probe cannot see: bounded by age
        self.assertEqual(self.run_gh(argv).stdout, b'{"items":[3]}\n')
        self.config(project_max_age_seconds=600)
        self.put('probe_item', 'edited')                            # one item's field value changed
        self.assertEqual(self.run_gh(argv).stdout, b'{"items":[3]}\n')
        self.put('probe_items', '151')                              # an item was added
        self.run_gh(argv)
        self.put('probe_item', 'edited again')
        self.put('probe_after', 't3')                               # changed while the real call read it: not stored
        self.run_gh(argv)
        self.run_gh(argv)
        self.run_gh(argv)
        self.assertEqual(self.results(), ['miss', 'hit', 'miss', 'miss', 'miss', 'miss', 'miss', 'miss', 'hit'])
        fields = ['project', 'field-list', '1', '--owner', '@me']
        self.run_gh(fields)
        self.assertEqual({k: v for k, v in self.board()[1][-1].items() if k in ('items', 'login')}, {'items': False})

    def test_a_failed_probe_or_an_unknown_shape_is_the_real_gh(self):
        self.put('project', 'board\n')
        self.put('probe_fail', '1')
        for argv in (['project', 'item-list', '1', '--owner', 'o'], ['project', 'item-list', '1'],
                     ['project', 'item-list', '1', '--owner', 'o', '--template', '{{.}}']):
            done = self.run_gh(argv)
            self.assertEqual((done.returncode, done.stdout), (0, b'board\n'))
        self.assertEqual(len(self.board()[0]), 3)
        self.assertEqual(self.results(), ['skip', 'skip', 'skip'])


if __name__ == '__main__':
    unittest.main()
