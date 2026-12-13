"""Tests of check_record.py (run: python3 fork-ci/actions/check-record/check_record.test.py).

Real commits in throwaway repositories: a base, a pull request head and GitHub's merge commit of the two (parents: the
base, then the head). Each replay writes a record the way the producer run would and plans a later run with it: a
re-label, a cancelled run, a moved base, a dispatch whose head_sha is not what it tested, a partly green run, and the
state questions (written twice, stopped half-way, an old or empty record). Nothing here starts gh or the network.
"""
import calendar, contextlib, hashlib, io, json, os, shutil, subprocess, sys, tempfile, time, unittest, unittest.mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_record as C  # noqa: E402

GIT_ENV = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
           'GIT_COMMITTER_EMAIL': 't@t', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
CONFIG = '.github/check-record.json'
WORKFLOW = '.github/workflows/ci.yml'
REPO = 'owner/repo'
CREATED = '2026-12-13T10:00:00Z'
NOW = calendar.timegm(time.strptime(CREATED, '%Y-%m-%dT%H:%M:%SZ')) + 3600
PARTS = {
    'lint': {'inputs': ['^src/']},
    'build': {'inputs': ['^src/', '^build/']},
    'unit': {'inputs': ['^tests/'], 'after': ['build'], 'tools': ['node']},
    'docs': {'inputs': ['^docs/'], 'fast': True, 'command': 'python3 docs/check.py'},
    'secrets': {'inputs': ['.'], 'always': True, 'why': 'every commit of the change, not only its tree'},
}
CFG = {'version': 1, 'repo': REPO, 'workflow': WORKFLOW, 'max_age_hours': 24, 'fresh_events': ['schedule'],
       'shared': ['^package\\.json$'], 'producer': ['^\\.github/'], 'parts': PARTS}
BASE_FILES = {CONFIG: json.dumps(CFG), WORKFLOW: 'on: pull_request\n', '.github/scripts/run.py': 'print(1)\n',
              'src/a.js': 'a\n', 'tests/a.test.js': 't\n', 'docs/x.md': 'd\n', 'build/x.cfg': 'b\n',
              'package.json': '{}\n'}
ALL_GREEN = ['lint=success', 'build=success', 'unit=success', 'docs=success', 'secrets=success']


def git(cwd, *a):
    r = subprocess.run(['git', *a], cwd=cwd, text=True, capture_output=True, env=GIT_ENV)
    if r.returncode != 0:
        raise RuntimeError(f'git {a}: {r.stderr}')
    return r.stdout.strip()


class Base(unittest.TestCase):
    """B0 (base) <- H (the PR head, src change); B0 <- B1 (main moved: a docs change); M = merge of H into B0."""
    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='check-record-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.repo = os.path.join(self.d, 'repo')
        git(self.d, 'init', '-q', '-b', 'main', self.repo)
        self.B0 = self.commit(BASE_FILES)
        self.H = self.commit({**BASE_FILES, 'src/a.js': 'a2\n'}, self.B0)
        self.M = self.merge(self.B0, self.H)
        self.out = os.path.join(self.d, 'out')
        os.mkdir(self.out)
        self.stdout = io.StringIO()

    def commit(self, files, *parents):
        idx = os.path.join(self.d, 'index')
        env = {**GIT_ENV, 'GIT_INDEX_FILE': idx}
        if os.path.exists(idx):
            os.remove(idx)
        for name, text in files.items():
            blob = subprocess.run(['git', 'hash-object', '-w', '--stdin'], cwd=self.repo, input=text, text=True,
                                  capture_output=True, env=env, check=True).stdout.strip()
            subprocess.run(['git', 'update-index', '--add', '--cacheinfo', f'100644,{blob},{name}'], cwd=self.repo,
                           env=env, check=True, capture_output=True)
        tree = subprocess.run(['git', 'write-tree'], cwd=self.repo, env=env, capture_output=True, text=True,
                              check=True).stdout.strip()
        return git(self.repo, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', 'c')

    def files(self, sha):
        names = git(self.repo, 'ls-tree', '-r', '--name-only', sha).splitlines()
        return {n: subprocess.run(['git', 'cat-file', 'blob', f'{sha}:{n}'], cwd=self.repo, capture_output=True,
                                  text=True, env=GIT_ENV, check=True).stdout for n in names}

    def merge(self, base, head, **change):
        """GitHub's merge commit: the head's files over the base's (the fixtures never conflict)."""
        files = {**self.files(base), **{k: v for k, v in self.files(head).items()
                                        if v != self.files(self.B0).get(k)}, **change}
        return self.commit(files, base, head)

    def run_json(self, name='run.json', **kw):
        run = {'id': 7, 'run_attempt': 1, 'event': 'pull_request', 'path': WORKFLOW, 'status': 'completed',
               'head_sha': self.H, 'repository': {'full_name': REPO}, 'head_repository': {'full_name': REPO},
               'created_at': CREATED}
        run.update(kw)
        path = os.path.join(self.out, name)
        with open(path, 'w') as f:
            json.dump(run, f)
        return path

    def main(self, *argv):
        with contextlib.redirect_stdout(self.stdout):
            return C.main(['--repo', self.repo, *argv])

    def write(self, results=ALL_GREEN, head=None, base=None, tested=None, run=None, name='record.json', extra=()):
        path = os.path.join(self.out, name)
        args = ['write', '--config', CONFIG, '--head', head or self.H, '--base', base or self.B0,
                '--tested', tested or self.M, '--run-json', run or self.run_json(), '--out', path,
                '--tool', 'node=22.1.0', *extra]
        for r in results:
            args += ['--result', r]
        self.assertEqual(self.main(*args), 0)
        return path

    def plan(self, record, candidate=None, base=None, event='pull_request', run=None, sha=None, tools=('node=22.1.0',),
             extra=()):
        path = os.path.join(self.out, 'plan.json')
        if os.path.exists(path):
            os.remove(path)
        args = ['plan', '--config', CONFIG, '--candidate', candidate or self.M, '--base', base or self.B0,
                '--event', event, '--now', str(NOW), '--out', path, *extra]
        if record:
            with open(record, 'rb') as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            args += ['--record', record, '--record-sha256', digest if sha is None else sha,
                     '--run-json', run or self.run_json()]
        for t in tools:
            args += ['--tool', t]
        self.assertEqual(self.main(*args), 0)
        with open(path) as f:
            return json.load(f)

    def assertRuns(self, plan, expected):
        self.assertEqual(sorted(plan['run']), sorted(expected), plan['reasons'])


class Write(Base):
    def test_a_merge_commit_is_recorded_with_its_head_base_tree_and_parts(self):
        with open(self.write()) as f:
            rec = json.load(f)
        self.assertEqual((rec['head'], rec['base'], rec['tested']), (self.H, self.B0, self.M))
        self.assertEqual(rec['tree'], git(self.repo, 'rev-parse', f'{self.M}^{{tree}}'))
        self.assertEqual((rec['run_id'], rec['run_attempt'], rec['event']), (7, 1, 'pull_request'))
        self.assertEqual(sorted(rec['parts']), sorted(PARTS))
        self.assertEqual(rec['tools'], {'node': '22.1.0'})

    def test_writing_again_gives_the_same_bytes(self):
        with open(self.write(name='a.json'), 'rb') as a, open(self.write(name='b.json'), 'rb') as b:
            self.assertEqual(a.read(), b.read())

    def test_a_tested_commit_that_is_no_merge_of_head_into_base_writes_nothing(self):
        other = self.commit({**BASE_FILES, 'src/a.js': 'x\n'}, self.B0, self.B0)
        path = os.path.join(self.out, 'record.json')
        self.write(tested=other)
        self.assertFalse(os.path.exists(path))
        self.assertIn('no record written', self.stdout.getvalue())

    def test_a_write_stopped_half_way_keeps_the_old_record_and_leaves_no_temp_file(self):
        path = self.write()
        with open(path, 'rb') as f:
            old = f.read()
        with unittest.mock.patch.object(C.os, 'replace', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.write(results=['lint=failure'])
        with open(path, 'rb') as f:
            self.assertEqual(f.read(), old)
        self.assertEqual([n for n in os.listdir(self.out) if n.endswith('.tmp')], [])


class Plan(Base):
    def test_a_relabel_run_on_the_same_merge_reuses_every_part_but_the_always_ones(self):
        p = self.plan(self.write())
        self.assertRuns(p, ['secrets'])
        self.assertEqual(p['reuse']['lint']['reused_from'], {'run_id': 7, 'run_attempt': 1})

    def test_a_moved_base_reruns_only_the_parts_its_change_reaches(self):
        rec = self.write()
        B1 = self.commit({**BASE_FILES, 'docs/x.md': 'd2\n'}, self.B0)
        self.assertRuns(self.plan(rec, candidate=self.merge(B1, self.H), base=B1), ['docs', 'secrets'])

    def test_a_part_whose_dependency_runs_runs_too(self):
        rec = self.write()
        H2 = self.commit({**BASE_FILES, 'src/a.js': 'a2\n', 'build/x.cfg': 'b2\n'}, self.H)
        self.assertRuns(self.plan(rec, candidate=self.merge(self.B0, H2)), ['build', 'unit', 'secrets'])

    def test_a_partly_green_run_reruns_only_what_failed(self):
        rec = self.write(results=['lint=success', 'build=success', 'unit=failure', 'docs=success'])
        self.assertRuns(self.plan(rec), ['unit', 'secrets'])

    def test_a_cancelled_run_reruns_its_cancelled_and_missing_parts(self):
        rec = self.write(results=['lint=success', 'build=cancelled'], run=self.run_json(conclusion='cancelled'))
        self.assertRuns(self.plan(rec), ['build', 'unit', 'docs', 'secrets'])

    def test_a_run_still_in_progress_reuses_nothing(self):
        p = self.plan(self.write(), run=self.run_json(status='in_progress'))
        self.assertRuns(p, list(PARTS))
        self.assertIn('not completed', p['reasons']['lint'])

    def test_a_dispatch_is_trusted_by_the_workflow_of_its_head_sha_not_by_what_it_tested(self):
        # The run was dispatched on X, a commit whose workflow differs, and tested the merge M: its record is the
        # workflow of X's, so nothing is reused, although M's workflow is the base's.
        X = self.commit({**BASE_FILES, WORKFLOW: 'on: workflow_dispatch\n'}, self.B0)
        run = self.run_json(event='workflow_dispatch', head_sha=X)
        p = self.plan(self.write(run=run), run=run)
        self.assertRuns(p, list(PARTS))
        self.assertIn('differ from the base', p['reasons']['lint'])
        # Dispatched on the base itself: its head_sha is not the head it tested, and that is no reason to refuse.
        run = self.run_json(event='workflow_dispatch', head_sha=self.B0)
        self.assertRuns(self.plan(self.write(run=run), run=run), ['secrets'])

    def test_a_pull_request_record_that_names_another_head_than_its_run_reuses_nothing(self):
        run = self.run_json(head_sha=self.B0)
        p = self.plan(self.write(run=run), run=run)
        self.assertRuns(p, list(PARTS))

    def test_a_pull_request_that_changes_the_record_writer_reuses_nothing_on_its_base(self):
        H = self.commit({**BASE_FILES, '.github/scripts/run.py': 'print(2)\n'}, self.B0)
        M = self.merge(self.B0, H)
        run = self.run_json(head_sha=H)
        p = self.plan(self.write(head=H, tested=M, run=run), candidate=M, run=run)
        self.assertRuns(p, list(PARTS))

    def test_a_pull_request_from_another_repository_reuses_nothing(self):
        run = self.run_json(head_repository={'full_name': 'someone/repo'})
        self.assertRuns(self.plan(self.write(run=run), run=run), list(PARTS))

    def test_the_rules_come_from_the_base_not_from_the_candidate(self):
        rec = self.write()
        loose = json.dumps({**CFG, 'parts': {**PARTS, 'secrets': {'inputs': ['.']}}})
        H2 = self.commit({**BASE_FILES, 'src/a.js': 'a2\n', CONFIG: loose}, self.H)
        p = self.plan(rec, candidate=self.merge(self.B0, H2))
        self.assertIn('secrets', p['run'])

    def test_a_changed_tool_reruns_the_parts_that_use_it(self):
        self.assertRuns(self.plan(self.write(), tools=('node=24.0.0',)), ['unit', 'secrets'])

    def test_a_selected_part_is_no_full_result(self):
        self.assertRuns(self.plan(self.write(extra=['--coverage', 'lint=selected'])), ['lint', 'secrets'])

    def test_artifacts_are_reused_only_when_their_sha256_matches(self):
        art = os.path.join(self.d, 'art')
        os.makedirs(os.path.join(art, 'dist'))
        with open(os.path.join(art, 'dist', 'app.tgz'), 'wb') as f:
            f.write(b'bytes')
        rec = self.write(extra=['--artifact', 'build=dist/app.tgz', '--artifact-root', art])
        self.assertRuns(self.plan(rec, extra=['--artifacts', art]), ['secrets'])
        self.assertRuns(self.plan(rec), ['build', 'unit', 'secrets'])
        with open(os.path.join(art, 'dist', 'app.tgz'), 'wb') as f:
            f.write(b'other')
        p = self.plan(rec, extra=['--artifacts', art])
        self.assertRuns(p, ['build', 'unit', 'secrets'])
        self.assertIn('differs', p['reasons']['build'])

    def test_a_daily_cold_run_reuses_nothing(self):
        self.assertRuns(self.plan(self.write(), event='schedule'), list(PARTS))

    def test_a_record_that_is_not_the_published_one_reuses_nothing(self):
        rec = self.write()
        self.assertRuns(self.plan(rec, sha='0' * 64), list(PARTS))
        self.assertRuns(self.plan(rec, sha=''), list(PARTS))

    def test_no_record_an_empty_one_or_a_half_downloaded_one_reuses_nothing(self):
        self.assertRuns(self.plan(None), list(PARTS))
        rec = self.write()
        with open(rec, 'rb') as f:
            data = f.read()
        for broken in (b'', data[:len(data) // 2]):
            with open(rec, 'wb') as f:
                f.write(broken)
            self.assertRuns(self.plan(rec), list(PARTS))

    def test_an_old_record_or_an_old_run_reuses_nothing(self):
        rec = self.write()
        with open(rec) as f:
            old = json.load(f)
        old['version'] = 0
        with open(rec, 'w') as f:
            json.dump(old, f)
        self.assertIn('old record', self.plan(rec)['reasons']['lint'])
        p = self.plan(self.write(name='r2.json'), run=self.run_json(created_at='2026-12-11T10:00:00Z'))
        self.assertRuns(p, list(PARTS))

    def test_a_changed_config_reuses_nothing(self):
        rec = self.write()
        B1 = self.commit({**BASE_FILES, CONFIG: json.dumps({**CFG, 'max_age_hours': 12})}, self.B0)
        self.assertRuns(self.plan(rec, candidate=self.merge(B1, self.H), base=B1), list(PARTS))

    def test_the_step_outputs_name_the_parts_to_skip(self):
        gh_out = os.path.join(self.d, 'gh-out')
        with unittest.mock.patch.dict(os.environ, {'GITHUB_OUTPUT': gh_out}):
            self.plan(self.write())
        with open(gh_out) as f:
            lines = dict(line.rstrip('\n').split('=', 1) for line in f)
        self.assertEqual(json.loads(lines['reuse']), ['build', 'docs', 'lint', 'unit'])
        self.assertEqual(json.loads(lines['run']), ['secrets'])


class Action(Base):
    def run_step(self, **env):
        import yaml
        with open(os.path.join(HERE, 'action.yml')) as f:
            step = next(s for s in yaml.safe_load(f)['runs']['steps'] if s.get('id') == 'record')
        gh_out = os.path.join(self.d, 'gh-out')
        values = {k: '' for k in step['env']}
        values.update(CONFIG=CONFIG, TESTED='HEAD', ARTIFACT_ROOT='.', **env)
        r = subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', step['run']], cwd=self.repo,
                           capture_output=True, text=True,
                           env={**GIT_ENV, **values, 'GITHUB_ACTION_PATH': HERE, 'GITHUB_OUTPUT': gh_out})
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        with open(gh_out) as f:
            return dict(line.rstrip('\n').split('=', 1) for line in f)

    def test_the_action_passes_each_line_of_a_list_input_as_its_own_flag(self):
        git(self.repo, 'checkout', '-q', '--detach', self.M)
        rec = os.path.join(self.out, 'action.json')
        out = self.run_step(COMMAND='write', BASE=self.B0, HEAD_SHA=self.H, RUN_JSON=self.run_json(), OUT=rec,
                            RESULTS='lint=success  # the lint job\n\nbuild=success\n', TOOLS='node=22.1.0\n')
        with open(rec, 'rb') as f:
            self.assertEqual(out['sha256'], hashlib.sha256(f.read()).hexdigest())
        just_now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 60))   # the step reads the clock
        out = self.run_step(COMMAND='plan', BASE=self.B0, RECORD=rec, RECORD_SHA256=out['sha256'],
                            RUN_JSON=self.run_json(created_at=just_now), EVENT='pull_request', TOOLS='node=22.1.0')
        self.assertEqual(json.loads(out['reuse']), ['build', 'lint'])


class Carry(Base):
    def test_reused_parts_carry_from_the_pull_request_to_the_push_on_main(self):
        p = self.plan(self.write())
        plan = os.path.join(self.out, 'pr-plan.json')
        shutil.copy(os.path.join(self.out, 'plan.json'), plan)
        # The train run (dispatch, tested the merge) runs only `secrets` and carries the rest.
        run = self.run_json('train-run.json', id=8, event='workflow_dispatch', head_sha=self.B0)
        train = self.write(results=['secrets=success'], run=run, name='train.json', extra=['--plan', plan])
        with open(train) as f:
            rec = json.load(f)
        self.assertEqual(rec['parts']['lint']['reused_from'], {'run_id': 7, 'run_attempt': 1})
        self.assertEqual(sorted(p['reuse']), ['build', 'docs', 'lint', 'unit'])
        # main lands the merge: its push run plans with the train's record and reuses every carried part.
        q = self.plan(train, candidate=self.M, base=self.M, event='push', run=run)
        self.assertRuns(q, ['secrets'])
        self.assertEqual(q['reuse']['lint']['reused_from'], {'run_id': 7, 'run_attempt': 1})


class Compare(Base):
    def compare(self, selected, full):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = C.main(['compare', '--selected', selected, '--full', full])
        return code, out.getvalue()

    def test_a_failure_the_selection_counted_as_passed_is_a_miss(self):
        sel = self.write(results=['lint=success', 'unit=success'], name='sel.json')
        full = self.write(results=['lint=success', 'unit=failure', 'docs=failure'], name='full.json')
        code, out = self.compare(sel, full)
        self.assertEqual((code, json.loads(out)['missed']), (1, ['docs', 'unit']))
        self.assertEqual(self.compare(full, full)[0], 0)

    def test_records_of_different_trees_are_not_compared(self):
        sel = self.write(name='sel.json')
        H2 = self.commit({**BASE_FILES, 'src/a.js': 'a3\n'}, self.B0)
        full = self.write(head=H2, tested=self.merge(self.B0, H2), run=self.run_json(head_sha=H2), name='full.json')
        self.assertEqual(self.compare(sel, full)[0], 2)


class Affected(Base):
    def test_pre_push_lists_the_fast_parts_the_change_reaches_with_their_command(self):
        H2 = self.commit({**BASE_FILES, 'src/a.js': 'a2\n', 'docs/x.md': 'd2\n'}, self.H)
        self.assertEqual(self.main('affected', '--config', CONFIG, '--base', self.B0, '--head', H2, '--fast'), 0)
        self.assertEqual(self.stdout.getvalue().splitlines(), ['docs\tpython3 docs/check.py'])


if __name__ == '__main__':
    unittest.main()
