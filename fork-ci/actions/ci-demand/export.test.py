"""export.py: the released, verified and accepted rows of the scorecard (#2740). The export cases run the command
over a git repository made in a temporary folder, a fake `gh` on PATH for the release list, and synthetic install,
smoke and launch records: no network.
Run: python3 fork-ci/actions/ci-demand/export.test.py
"""
import contextlib, io, json, os, re, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import export as M   # noqa: E402
import scorecard   # noqa: E402

NOW = 1796083200.0   # 2026-12-01T00:00:00Z
RELEASES = 'repos/acme/widgets/releases?per_page=100&page=1'
NEWEST = 'repos/acme/widgets/issues?state=all&sort=created&direction=desc&per_page=1'

FAKE_GH = r'''
import json, os, sys
with open(os.environ['FAKE_GH_LOG'], 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\n')
routes = json.load(open(os.environ['FAKE_GH_ROUTES']))
a = routes.get(sys.argv[-1]) or {"status": 404, "body": {"message": "Not Found"}}
h = {"X-Ratelimit-Limit": "5000", "X-Ratelimit-Remaining": "4000", "X-Ratelimit-Reset": "1796086800"}
sys.stdout.write(f"HTTP/2.0 {a['status']} X\r\n" + ''.join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n"
                 + json.dumps(a['body']))
sys.exit(0 if a['status'] == 200 else 1)
'''


def t(day, hour=0, minute=0):
    return f'2026-11-{day:02d}T{hour:02d}:{minute:02d}:00Z'


def release(tag, at, draft=False):
    return {'tag_name': tag, 'published_at': at, 'draft': draft}


def verify(at, version, step='verify', phase='done'):
    return {'v': 1, 'prev': '', 'run': 'x', 'at': at, 'event': 'step', 'step': step, 'phase': phase,
            'data': {'version': version, 'result': 'verified'}}


def launch(at, issue, kind='writer', repo='acme/widgets'):
    """A slot-filler started record; repo=None: one without `repo` (its item named none)."""
    return {'id': f'item-{issue}-{at}', 'kind': kind, 'issue': issue, 'startedAt': at, 'taskId': 'task',
            **({'repo': repo} if repo else {})}


class Export(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='export-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.repo, self.archive, self.cache = (os.path.join(self.d, n) for n in ('repo', 'archive', 'cache'))
        bin_ = os.path.join(self.d, 'bin')
        os.makedirs(bin_)
        with open(os.path.join(bin_, 'gh'), 'w') as f:
            f.write(f'#!{sys.executable}\n{FAKE_GH}')
        os.chmod(os.path.join(bin_, 'gh'), 0o755)
        self.log, self.routes = os.path.join(self.d, 'gh.log'), os.path.join(self.d, 'routes.json')
        env = {'PATH': bin_ + os.pathsep + os.environ['PATH'], 'FAKE_GH_LOG': self.log, 'FAKE_GH_ROUTES': self.routes,
               'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 'a',
               'GIT_AUTHOR_EMAIL': 'a@example.invalid', 'GIT_COMMITTER_NAME': 'a',
               'GIT_COMMITTER_EMAIL': 'a@example.invalid'}
        old = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(lambda: [os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])
        for mod in (M.ci_demand, scorecard):
            p = mock.patch.object(mod, 'now', lambda: NOW)
            p.start()
            self.addCleanup(p.stop)
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.repo], check=True)
        self.config = {'ciDemand': {'repo': 'acme/widgets', 'scorecard': {'project': 'widgets'},
                                    'export': {'releaseTags': r'^v([0-9.]+)$', 'notFrom': r'^up-'}}}
        self.serve(newest=60)

    # --- the world ---

    def git(self, *args):
        return subprocess.run(['git', '-C', self.repo, *args], check=True, capture_output=True, text=True).stdout

    def commit(self, subject, at, body=''):
        env = {**os.environ, 'GIT_AUTHOR_DATE': at, 'GIT_COMMITTER_DATE': at}
        subprocess.run(['git', '-C', self.repo, 'commit', '-q', '--allow-empty', '-m', subject,
                        *(['-m', body] if body else [])], check=True, env=env)
        return self.git('rev-parse', 'HEAD').strip()

    def history(self):
        """upstream (up-1) <- v1.0 (the edge) <- v1.1 <- v1.2, each a squash merge of fork pull requests."""
        self.commit('upstream: a thing (#40000)', t(1))
        self.commit('upstream: old number (#3)', t(1, 1))
        self.git('tag', 'up-1')
        self.commit('feat: first (#1)', t(2))
        self.git('tag', 'v1.0')
        self.commit('fix: two (#5) (#6)', t(3), body='Part of #7')
        self.commit('fork: follow upstream (#58180)', t(3, 1))
        self.commit('Merge pull request #8 from someone/branch', t(3, 2))
        self.commit('docs: no pull request', t(3, 3))
        self.git('tag', 'v1.1')
        self.commit('feat: three (#9)', t(4), body='Fixes #7')
        self.git('tag', 'v1.2')
        self.serve(releases=[release('v1.0', t(2, 5)), release('v1.1', t(3, 5)), release('v1.2', t(4, 5)),
                             release('v1.3', t(5, 5), draft=True), release('other-1', t(4, 6))])

    def serve(self, releases=None, newest=None, status=200):
        routes = {}
        if os.path.exists(self.routes):
            with open(self.routes) as f:
                routes = json.load(f)
        if releases is not None:
            routes[RELEASES] = {'status': status, 'body': releases}
        if newest is not None:
            routes[NEWEST] = {'status': 200, 'body': [{'number': newest}]}
        with open(self.routes, 'w') as f:
            json.dump(routes, f)

    def jsonl(self, name, rows):
        path = os.path.join(self.d, name)
        with open(path, 'w') as f:
            f.write(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows))
        return path

    def launches(self, *records):
        folder = os.path.join(self.d, 'started')
        os.makedirs(folder, exist_ok=True)
        for n, r in enumerate(records):
            with open(os.path.join(folder, f'{n}.json'), 'w') as f:
                f.write(r if isinstance(r, str) else json.dumps(r))
        return folder

    def run_main(self, *args):
        cfg = os.path.join(self.d, 'project.json')
        with open(cfg, 'w') as f:
            json.dump(self.config, f)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = M.main(['--config', cfg, '--archive', self.archive, '--git', self.repo, '--cache', self.cache,
                           '--json', *args])
        self.err = err.getvalue()
        return code, json.loads(out.getvalue()) if out.getvalue() else None

    def rows(self, name):
        folder = {'released': 'releases', 'verified': 'releases', 'accepted': 'events'}[name]
        path = os.path.join(self.archive, folder, 'widgets', f'{name}.jsonl')
        if not os.path.exists(path):
            return None
        with open(path) as f:
            return [json.loads(line) for line in f]

    def calls(self):
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    # --- the history scan ---

    def fake_log(self, script):
        """Replace only git log with a child writing the same byte stream, including failures Git rarely produces."""
        start = subprocess.Popen

        def run(args, **kwargs):
            if args[:4] == ['git', '-C', self.repo, 'log']:
                self.child = start([sys.executable, '-c', 'import os, sys\n' + script], **kwargs)
                return self.child
            return start(args, **kwargs)

        patch = mock.patch.object(subprocess, 'Popen', run)
        patch.start()
        self.addCleanup(patch.stop)

    def test_excluding_all_history_leaves_no_changes(self):
        self.commit('first (#1)', t(1))
        self.git('tag', 'up-1')
        self.assertEqual(M.History(self.repo, [], re.compile('^up-'), 60).commits, {})

    def test_a_rewritten_tag_changes_the_next_exports_ranges(self):
        self.history()
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.git('tag', '-f', 'v1.1', 'v1.2')
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.assertEqual([(r['release'], r['changes']) for r in self.rows('released')], [('1.1', [6, 8, 9])])

    def test_invalid_utf8_is_replaced_without_merging_different_raw_messages(self):
        self.fake_log(r"""
for sha, bad in [(b'a', b'\xff'), (b'b', b'\xfe'), (b'c', b'\xff')]:
    os.write(1, sha + b'\x1f2026-11-02T00:00:00Z\x1ffix (#6)\nFixes' + bad + b' #5\nCloses #7\x1e\n')
""")
        with mock.patch.object(M, 'change_of', wraps=M.change_of) as parse:
            history = M.History(self.repo, [], None, 60)
        self.assertEqual(parse.call_count, 2)
        self.assertEqual(history.commits, {s: (6, {7}, M.when(t(2))) for s in 'abc'})

    def test_cr_and_crlf_separate_the_subject_and_issue_lines(self):
        self.fake_log(r"os.write(1, b'\r\na\x1f2026-11-02T00:00:00Z\x1ffix (#6)\rFixes #7\r\nCloses #8\r\n\x1e')")
        self.assertEqual(M.History(self.repo, [], None, 60).commits, {'a': (6, {7, 8}, M.when(t(2)))})

    def test_a_record_separator_and_its_newline_can_straddle_reads(self):
        with mock.patch.object(M, 'LOG_CHUNK', 4):
            self.assertEqual(list(M.records(io.BytesIO(b'abc\x1e\nlong record\x1e\ntail'))),
                             [b'abc', b'\nlong record', b'\ntail'])

    def test_a_message_larger_than_the_cache_is_parsed_without_evicting_smaller_ones(self):
        for day in (1, 2, 3, 4):
            self.commit('small (#5)' if day % 2 else 'long (#6)', t(day), '' if day % 2 else 'Fixes #7')
        with mock.patch.object(M, 'MESSAGE_BYTES', 10), mock.patch.object(M, 'change_of', wraps=M.change_of) as parse:
            history = M.History(self.repo, [], None, 60)
        self.assertEqual(parse.call_count, 3)
        self.assertEqual(history.merged(), {5: (M.when(t(1)), {5}), 6: (M.when(t(2)), {6, 7})})

    def test_either_cache_limit_evicts_the_least_recently_used_message(self):
        # Git reads newest first. Hitting 1 a second time makes 2 the one to evict for 3.
        for day, pr in enumerate(reversed([1, 2, 1, 3, 1, 2]), 1):
            self.commit(f'fix (#{pr})', t(day))
        for limit, value in [('MESSAGE_COUNT', 2), ('MESSAGE_BYTES', 16)]:
            with self.subTest(limit=limit), mock.patch.object(M, limit, value):
                with mock.patch.object(M, 'change_of', wraps=M.change_of) as parse:
                    history = M.History(self.repo, [], None, 60)
                self.assertEqual(len(history.commits), 6)
                self.assertEqual([c.args[0] for c in parse.call_args_list], [f'fix (#{n})' for n in (1, 2, 3, 2)])

    def test_git_failing_after_a_commit_keeps_the_previous_export_and_reports_stderr(self):
        self.history()
        self.assertEqual(self.run_main()[0], 0, self.err)
        before = self.rows('released')
        self.fake_log(r"""
os.write(1, b'a\x1f2026-11-02T00:00:00Z\x1ffix (#6)\x1e\n')
os.write(2, b'  fatal: bad\r\n' + b'x' * 100000)
sys.exit(1)
""")
        self.assertEqual(self.run_main(), (2, None))
        self.assertEqual(self.err, 'export: git log in --git: fatal: bad\\n' + 'x' * 289 + '\n')
        self.assertEqual(self.rows('released'), before)

    def test_interrupting_the_scan_kills_and_reaps_git(self):
        self.fake_log(r"""
os.write(1, b'a\x1f2026-11-02T00:00:00Z\x1ffix (#6)\x1e\n')
import signal
signal.alarm(10)
signal.pause()
""")
        with mock.patch.object(M, 'LOG_CHUNK', 1), mock.patch.object(M, 'change_of', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                M.History(self.repo, [], None, 60)
        self.assertLess(self.child.returncode, 0)
        with self.assertRaises(ChildProcessError):
            os.waitpid(self.child.pid, os.WNOHANG)

    # --- released (S1) ---

    def test_a_release_has_the_pull_requests_of_its_git_range(self):
        self.history()
        code, doc = self.run_main()
        self.assertEqual((code, doc['problems']), (0, []), self.err)
        self.assertEqual(self.rows('released'), [
            {'project': 'widgets', 'event': 'released', 'at': t(3, 5), 'release': '1.1', 'changes': [6, 8]},
            {'project': 'widgets', 'event': 'released', 'at': t(4, 5), 'release': '1.2', 'changes': [9]}],
            'v1.0 is the edge; upstream (#40000, #3), a number above the newest (#58180) and a draft are no changes')
        self.assertEqual([c[:4] for c in self.calls()], [['api', '-X', 'GET', '--include']] * 2)

    def test_pruned_releases_keep_their_changes_even_when_the_range_edge_moves(self):
        self.history()
        self.assertEqual(self.run_main()[0], 0, self.err)
        before = self.rows('released')
        path = os.path.join(self.archive, 'releases', 'widgets', 'released.jsonl')
        with open(path, 'a') as f:
            f.write(json.dumps(before[0]) + '\n{"event":"released","at":"2026-01-01T00:00:00Z"}\n{"partial":')
        self.git('tag', '-d', 'v1.1')
        code, doc = self.run_main()
        self.assertEqual(code, 3)   # still published, so the missing tag is a fault
        self.assertIn('tag v1.1 is not in --git', doc['problems'][0])
        self.assertEqual(self.rows('released'), before)
        self.serve(releases=[release('v1.0', t(2, 5)), release('v1.2', t(4, 5))])
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.assertEqual(self.rows('released'), before)   # 1.2 must not take 1.1's changes
        # First 1.2 has no preceding tag, then no releases remain.
        for releases in ([release('v1.2', t(4, 5))], []):
            self.serve(releases=releases)
            code, doc = self.run_main()
            self.assertEqual((code, doc['files']['released']['changed']), (0, False), self.err)
            self.assertEqual(self.rows('released'), before)

    def test_a_rebase_counts_a_pull_request_in_its_first_release_only(self):
        self.history()
        self.git('checkout', '-q', '-b', 'rewritten', 'up-1')   # main rewritten on a new upstream: new copies
        self.commit('upstream: new (#40001)', t(5))
        self.git('tag', 'up-2')
        for subject in ('feat: first (#1)', 'fix: two (#5) (#6)', 'feat: three (#9)', 'feat: four (#10)'):
            self.commit(subject, t(5, 1))
        self.git('tag', 'v1.4')
        self.serve(releases=[release('v1.0', t(2, 5)), release('v1.1', t(3, 5)), release('v1.2', t(4, 5)),
                             release('v1.4', t(5, 5))])
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.assertEqual([(r['release'], r['changes']) for r in self.rows('released')],
                         [('1.1', [6, 8]), ('1.2', [9]), ('1.4', [10])])

    def test_a_tag_missing_from_the_checkout_is_a_problem_and_its_changes_wait(self):
        self.history()
        self.git('tag', '-d', 'v1.1')
        code, doc = self.run_main()
        self.assertEqual(code, 3)
        self.assertEqual(doc['problems'], ['tag v1.1 is not in --git (fetch the tags): its changes count in the next '
                                           'release'])
        self.assertEqual([(r['release'], r['changes']) for r in self.rows('released')], [('1.2', [6, 8, 9])])

    # --- verified (S2) ---

    def test_verified_from_installs_and_smoke_tests_and_a_skipped_release_counts_at_its_switch(self):
        self.history()
        installs = self.jsonl('journal.jsonl', [verify(t(2, 6), '1.0'), verify(t(3, 6), '1.1', phase='started'),
                                                verify(t(4, 7), '1.2')])
        with open(installs, 'a') as f:
            f.write('{"v": 1, "torn')   # a run killed while writing its line, as golive leaves it
        smoke = self.jsonl('smoke.jsonl', [{'release': '1.2', 'at': t(4, 6), 'status': 'failed'},
                                           {'release': '1.2', 'at': t(4, 8), 'status': 'passed'}])
        code, doc = self.run_main('--installs', installs, '--smoke', smoke)
        self.assertEqual((code, doc['problems']), (0, []), self.err)
        # 1.0 -> 1.2 skipped 1.1 (its verify only started): both count at the switch to 1.2. 1.0 has no released row.
        self.assertEqual(self.rows('verified'), [
            {'project': 'widgets', 'event': 'verified', 'at': t(4, 7), 'release': '1.1'},
            {'project': 'widgets', 'event': 'verified', 'at': t(4, 7), 'release': '1.2'}])

    def test_a_source_s_first_record_verifies_only_its_own_release(self):
        self.history()
        installs = self.jsonl('journal.jsonl', [verify(t(4, 7), '1.2')])   # what ran before it is not known
        settled = self.jsonl('other-host.jsonl', [{'v': 1, 'prev': '', 'run': 'y', 'at': t(3, 9), 'event': 'settle',
                                                   'verified': '1.1'}])
        self.assertEqual(self.run_main('--installs', installs)[0], 0, self.err)
        self.assertEqual([r['release'] for r in self.rows('verified')], ['1.2'])
        self.assertEqual(self.run_main('--installs', installs, '--installs', settled)[0], 0, self.err)
        self.assertEqual([(r['release'], r['at']) for r in self.rows('verified')], [('1.1', t(3, 9)), ('1.2', t(4, 7))])

    def test_a_skipped_release_that_is_pruned_is_still_verified_by_the_next_switch(self):
        self.history()
        journal = self.jsonl('journal.jsonl', [verify(t(3, 6), '1.1')])
        self.assertEqual(self.run_main('--installs', journal)[0], 0, self.err)
        self.commit('feat: four (#10)', t(5))
        self.git('tag', 'v1.3')
        self.serve(releases=[release('v1.0', t(2, 5)), release('v1.1', t(3, 5)), release('v1.3', t(5, 5))])
        journal = self.jsonl('journal.jsonl', [verify(t(3, 6), '1.1'), verify(t(5, 6), '1.3')])
        self.assertEqual(self.run_main('--installs', journal)[0], 0, self.err)
        self.assertEqual([(r['release'], r['at']) for r in self.rows('verified')],
                         [('1.1', t(3, 6)), ('1.2', t(5, 6)), ('1.3', t(5, 6))])

    def test_a_pruned_module_release_is_verified_with_and_without_its_tag_in_the_checkout(self):
        self.modules()
        passed = [{'release': 'mod-a/v1.0+i1', 'at': t(2, 3), 'status': 'passed'}]
        self.assertEqual(self.run_main('--smoke', self.jsonl('smoke.jsonl', passed))[0], 0, self.err)
        with open(self.routes) as f:
            rels = json.load(f)[RELEASES]['body']
        self.serve(releases=[r for r in rels if r['tag_name'] not in ('mod-a/v1.1+i1', 'mod-a/v1.2+i1')])
        self.git('tag', '-d', 'mod-a/v1.1+i1')
        passed.append({'release': 'mod-a/v1.3+i2', 'at': t(4, 7), 'status': 'passed'})
        self.assertEqual(self.run_main('--smoke', self.jsonl('smoke.jsonl', passed))[0], 0, self.err)
        # Never mod-a/v1.3+i1: its commit also has mod-b's tag, which did not pass.
        self.assertEqual([(r['release'], r['at']) for r in self.rows('verified')], [
            (f'mod-a/{v}', t(4, 7)) for v in ('v1.1+i1', 'v1.2+i1', 'v1.3+i2')])

    def test_a_release_published_while_the_list_is_read_repeats_one_and_stops_nothing(self):
        self.history()
        others = [release(f'other-{n}', t(4, 6)) for n in range(98)]
        pages = ([release('v1.2', t(4, 5)), *others, release('v1.1', t(3, 5))],
                 [release('v1.1', t(3, 5)), release('v1.0', t(2, 5))])
        self.serve(releases=pages[0])
        with open(self.routes) as f:
            routes = json.load(f)
        routes[RELEASES.replace('&page=1', '&page=2')] = {'status': 200, 'body': pages[1]}
        with open(self.routes, 'w') as f:
            json.dump(routes, f)
        code, doc = self.run_main()
        self.assertEqual((code, doc and doc['releases']), (0, 3), self.err)
        self.config['ciDemand']['export']['releaseTags'] = '^(?:v|other-)([0-9.]+)$'
        self.serve(releases=[release('v1.1', t(3, 5)), release('other-1.1', t(3, 6))])
        self.assertEqual(self.run_main()[0], 2)
        self.assertIn('release id 1.1 of two tags', self.err)

    def modules(self):
        """Two modules released from one repository, a module's tags at times on one commit: a/1.0 and b/1.0 (the
        edge), a/1.1 (#2), b/1.1 (#3), a/1.2 (#4), a/1.3+i1 and b/1.3 on one commit (#5), a/1.3+i2 (#6, a rebuild of
        1.3)."""
        tag = lambda name, at: (self.git('tag', name), release(name, at))[1]
        self.commit('feat: base (#1)', t(2))
        rels = [tag('mod-a/v1.0+i1', t(2, 1)), tag('mod-b/v1.0+i1', t(2, 2))]
        self.commit('feat: a two (#2)', t(3))
        rels.append(tag('mod-a/v1.1+i1', t(3, 1)))
        self.commit('feat: b two (#3)', t(3, 2))
        rels.append(tag('mod-b/v1.1+i1', t(3, 3)))
        self.commit('feat: a three (#4)', t(3, 4))
        rels.append(tag('mod-a/v1.2+i1', t(3, 5)))
        self.commit('feat: both (#5)', t(4))
        rels += [tag('mod-a/v1.3+i1', t(4, 1)), tag('mod-b/v1.3+i1', t(4, 2))]
        self.commit('fix: rebuild (#6)', t(4, 3))
        rels.append(tag('mod-a/v1.3+i2', t(4, 4)))
        self.serve(releases=rels)
        self.config['ciDemand']['export'] = {'releaseTags': r'^mod-[a-z]+/v[0-9.]+\+i[0-9]+$', 'module': '^[^/]+'}

    def test_modules_verify_apart_and_one_commit_s_tags_are_one_deploy(self):
        self.modules()
        passed = lambda rel, at: {'release': rel, 'at': at, 'status': 'passed'}
        smoke = self.jsonl('smoke.jsonl', [passed('mod-a/v1.0+i1', t(2, 3)), passed('mod-a/v1.2+i1', t(3, 6)),
                                           passed('mod-b/v1.3+i1', t(4, 5))])
        verified = lambda: [(r['release'], r['at']) for r in self.rows('verified')]
        self.assertEqual(self.run_main('--smoke', smoke)[0], 0, self.err)
        self.assertEqual([(r['release'], r['changes']) for r in self.rows('released')], [
            ('mod-a/v1.1+i1', [2]), ('mod-b/v1.1+i1', [3]), ('mod-a/v1.2+i1', [4]), ('mod-a/v1.3+i1', [5]),
            ('mod-a/v1.3+i2', [6])])
        # a's pass of 1.2 verifies the a/1.1 it skipped, never b/1.1 published between; #5's commit has a's and b's
        # tags, and only b passed there: no row yet.
        self.assertEqual(verified(), [('mod-a/v1.1+i1', t(3, 6)), ('mod-a/v1.2+i1', t(3, 6))])
        # a's rebuild of 1.3 passes (twice: a line repeated changes nothing): a skipped 1.3+i1, so #5's commit has
        # passed for a and b, at the later of the two.
        with open(smoke, 'a') as f:
            f.write(json.dumps(passed('mod-a/v1.3+i2', t(4, 7))) + '\n' + json.dumps(passed('mod-a/v1.3+i2', t(4, 7)))
                    + '\n')
        self.assertEqual(self.run_main('--smoke', smoke)[0], 0, self.err)
        self.assertEqual(verified(), [('mod-a/v1.1+i1', t(3, 6)), ('mod-a/v1.2+i1', t(3, 6)),
                                      ('mod-a/v1.3+i1', t(4, 7)), ('mod-a/v1.3+i2', t(4, 7))])
        # Without `module` (a single-line project): one list in publish order, as before this setting.
        os.remove(os.path.join(self.archive, 'releases', 'widgets', 'verified.jsonl'))
        del self.config['ciDemand']['export']['module']
        self.assertEqual(self.run_main('--smoke', smoke)[0], 0, self.err)
        self.assertEqual(verified(), [('mod-a/v1.1+i1', t(3, 6)), ('mod-a/v1.2+i1', t(3, 6)),
                                      ('mod-b/v1.1+i1', t(3, 6)), ('mod-a/v1.3+i1', t(4, 5)),
                                      ('mod-a/v1.3+i2', t(4, 7))])

    def test_verified_rows_stay_when_the_install_record_is_trimmed(self):
        self.history()
        installs = self.jsonl('journal.jsonl', [verify(t(3, 6), '1.1'), verify(t(4, 7), '1.2')])
        self.assertEqual(self.run_main('--installs', installs)[0], 0, self.err)
        before = self.rows('verified')
        self.jsonl('journal.jsonl', [])   # moved aside by settle, or a new machine
        code, doc = self.run_main('--installs', installs)
        self.assertEqual((code, self.rows('verified'), doc['files']['verified']['changed']), (0, before, False))
        self.jsonl('journal.jsonl', [verify(t(5, 1), '1.2')])   # a later install of it: the first one counts
        self.assertEqual((self.run_main('--installs', installs)[0], self.rows('verified')), (0, before))

    def test_bad_records_are_problems_not_rows(self):
        self.history()
        installs = self.jsonl('journal.jsonl', ['not json', verify(t(4, 7), '1.2')])
        smoke = self.jsonl('smoke.jsonl', [{'release': 1.2, 'at': t(4, 8), 'status': 'passed'}])
        folder = self.launches('{"broken')
        code, doc = self.run_main('--installs', installs, '--smoke', smoke, '--launches', folder)
        self.assertEqual(code, 3)
        self.assertEqual(len(doc['problems']), 3, doc['problems'])
        self.assertEqual([r['release'] for r in self.rows('verified')], ['1.2'])

    # --- accepted (S4) ---

    def test_accepted_at_the_launch_of_the_writer_for_the_change_or_its_issue(self):
        self.history()
        folder = self.launches(launch(t(2, 20), 5), launch(t(2, 21), 7), launch(t(2, 22), 7, kind='lens'),
                               launch(t(3, 1), 7), launch(t(9), 8))
        self.assertEqual(self.run_main('--launches', folder)[0], 0, self.err)
        # #6 names #5 and #7 and takes the earliest launch; #9 (Fixes #7) the next launch of #7 not taken; a lens is
        # no writer; #8's launch came after its merge: no row is made up for it.
        self.assertEqual(self.rows('accepted'), [
            {'project': 'widgets', 'event': 'accepted', 'at': t(2, 20), 'change': 6},
            {'project': 'widgets', 'event': 'accepted', 'at': t(2, 21), 'change': 9}])

    def test_a_launch_counts_only_for_its_own_repository(self):
        self.history()
        # One folder serves two repositories: gadgets' issue 5 launched first, and a record without `repo` is of the
        # filler's config `repo`, known only when the folder names it.
        folder = self.launches(launch(t(2, 18), 5, repo='acme/gadgets'), launch(t(2, 19), 5, repo=None),
                               launch(t(2, 20), 5, repo='Acme/Widgets'))
        code, doc = self.run_main('--launches', folder)
        self.assertEqual((code, doc['launches']), (0, {'counted': 1, 'otherRepository': 1, 'noRepository': 1}))
        self.assertEqual(self.rows('accepted'), [
            {'project': 'widgets', 'event': 'accepted', 'at': t(2, 20), 'change': 6}])
        os.remove(os.path.join(self.archive, 'events', 'widgets', 'accepted.jsonl'))
        code, doc = self.run_main('--launches', folder, 'acme/gadgets')
        self.assertEqual((code, doc['launches']), (0, {'counted': 1, 'otherRepository': 2, 'noRepository': 0}))
        self.assertEqual([r['at'] for r in self.rows('accepted')], [t(2, 20)])
        code, doc = self.run_main('--launches', folder, 'acme/widgets')
        self.assertEqual((code, doc['launches']), (0, {'counted': 2, 'otherRepository': 1, 'noRepository': 0}))
        self.assertEqual([r['at'] for r in self.rows('accepted')], [t(2, 19)])
        before = len(self.calls())
        self.assertEqual(self.run_main('--launches', folder, 'not a repo')[0], 2)
        self.assertEqual(len(self.calls()), before, 'a bad argument stops before any GitHub read')

    def test_no_launch_records_no_accepted_rows(self):
        self.history()
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.assertEqual(self.rows('accepted'), [])

    # --- runs again, stops half-way, old or empty state ---

    def test_runs_again_with_the_same_bytes(self):
        self.history()
        installs = self.jsonl('journal.jsonl', [verify(t(3, 6), '1.1'), verify(t(4, 7), '1.2')])
        folder = self.launches(launch(t(2, 20), 5))
        self.assertEqual(self.run_main('--installs', installs, '--launches', folder)[0], 0, self.err)
        files = {n: self.rows(n) for n in ('released', 'verified', 'accepted')}
        code, doc = self.run_main('--installs', installs, '--launches', folder)
        self.assertEqual((code, {n: self.rows(n) for n in files}), (0, files))
        self.assertEqual({n: f['changed'] for n, f in doc['files'].items()},
                         {'released': False, 'verified': False, 'accepted': False})

    def test_a_stop_before_writing_keeps_the_files_and_a_run_again_finishes(self):
        self.history()
        self.assertEqual(self.run_main()[0], 0, self.err)
        before = self.rows('released')
        self.commit('feat: five (#11)', t(5))
        self.git('tag', 'v1.5')
        self.serve(releases=[release('v1.0', t(2, 5)), release('v1.1', t(3, 5)), release('v1.2', t(4, 5)),
                             release('v1.5', t(5, 5))])
        code, doc = self.run_main('--max-requests', '1')   # the release list, then no newest number
        self.assertEqual((code, doc), (3, None))
        self.assertIn('stopped before writing: --max-requests 1 reached', self.err)
        self.assertEqual(self.rows('released'), before)
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.assertEqual(self.rows('released')[-1]['changes'], [11])

    def test_an_empty_world_writes_empty_files(self):
        self.commit('init', t(1))
        self.serve(releases=[])
        code, doc = self.run_main()
        self.assertEqual((code, doc['releases']), (0, 0), self.err)
        self.assertEqual([self.rows(n) for n in ('released', 'verified', 'accepted')], [[], [], []])

    def test_an_old_file_s_rows_of_other_events_are_dropped(self):
        self.history()
        os.makedirs(os.path.join(self.archive, 'releases', 'widgets'))
        with open(os.path.join(self.archive, 'releases', 'widgets', 'verified.jsonl'), 'w') as f:
            f.write('{"event": "released", "at": "2026-11-01T00:00:00Z"}\nnot json\n')
        self.assertEqual(self.run_main()[0], 0, self.err)
        self.assertEqual(self.rows('verified'), [])

    def test_bad_config_or_api_errors_stop_with_exit_2(self):
        self.history()
        for export in ({}, {'releaseTags': '('}, {'releaseTags': '^(v)(x)$'}, {'releaseTags': 'v', 'other': 1},
                       {'releaseTags': 'v', 'notFrom': ''}, {'releaseTags': '^(v)', 'module': '^[^/]+'},
                       {'releaseTags': 'v', 'module': '('}):
            self.config['ciDemand']['export'] = export
            self.assertEqual(self.run_main()[0], 2, export)
        self.config['ciDemand']['export'] = {'releaseTags': r'^v([0-9.]+)$'}
        self.serve(status=404, releases={'message': 'Not Found'})
        self.assertEqual(self.run_main()[0], 2)
        self.assertEqual(self.rows('released'), None)

    # --- done when (#2740): delivered changes with stage numbers ---

    def test_the_scorecard_delivers_changes_with_merged_released_and_verified_stages(self):
        self.history()
        installs = self.jsonl('journal.jsonl', [verify(t(3, 6), '1.1'), verify(t(4, 7), '1.2')])
        folder = self.launches(launch(t(2, 20), 5), launch(t(3, 4), 7))
        self.assertEqual(self.run_main('--installs', installs, '--launches', folder)[0], 0, self.err)
        events = os.path.join(self.archive, 'events', 'timelines.jsonl')
        with open(events, 'w') as f:
            for change, merged in ((6, t(3)), (8, t(3, 2)), (9, t(4))):
                f.write(json.dumps({'project': 'widgets', 'event': 'merged', 'at': merged, 'change': change}) + '\n')
        cfg, state = os.path.join(self.d, 'project.json'), os.path.join(self.d, 'state')

        def card(stages):
            self.config['ciDemand']['scorecard']['stages'] = stages
            with open(cfg, 'w') as f:
                json.dump(self.config, f)
            shutil.rmtree(state, True)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                scorecard.main(['--config', cfg, '--archive', self.archive, '--cache', self.cache, '--state', state,
                                '--day', '2026-11-04', '--json'])
            doc = json.loads(out.getvalue())
            return doc, {s: n['n'] for s, n in doc['last_days']['stages_s'].items()}
        doc, n = card(['merged', 'released', 'verified'])   # S3: only what this project records
        self.assertEqual((doc['last_days']['delivered'], doc['states'], n),
                         (3, {'delivered': 3}, {'merged': 3, 'released': 3, 'verified': 3}))
        self.assertEqual(doc['last_days']['elapsed_s']['n'], 2, '#8 had no writer launch: no accepted, no elapsed')
        self.assertNotIn('stage_never_recorded', {g['kind'] for g in doc['gaps']})
        doc, n = card(['accepted', 'merged', 'released', 'verified'])   # a change without accepted has no stage
        self.assertEqual(n, {'merged': 2, 'released': 2, 'verified': 2})
        doc, n = card(['started', 'merged', 'released', 'verified'])   # a milestone nothing records: all stages empty
        self.assertEqual(n, {'started': 0, 'merged': 0, 'released': 0, 'verified': 0})
        self.assertIn('stage_never_recorded', {g['kind'] for g in doc['gaps']})

if __name__ == '__main__':
    unittest.main()
