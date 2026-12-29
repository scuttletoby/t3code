"""Tests of this fork's check record (#1858): the config .github/fork-check-record.json (which part reads which
files) and the shared writer in .github/workflows/fork-tests.yml (it writes every run's record and, in shadow,
plans with the earlier one). The general half, fork-ci/actions/check-record, has its own tests.

Every test is about one promise: a change to a file a part may read always reruns that part, and anything unclear
runs. Real commits in throwaway repositories, the job's own step scripts run with a stub gh; nothing reaches GitHub.
Run: python3 .github/scripts/fork-check-record.test.py (needs PyYAML, node, jq and git).
"""
import ast, calendar, hashlib, json, os, pathlib, re, shutil, subprocess, sys, tempfile, time, unittest, zipfile

import yaml

from fork_workflow_expr import gh_eval

sys.dont_write_bytecode = True
ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'fork-ci' / 'actions' / 'check-record'))
import check_record as C  # noqa: E402

CONFIG = '.github/fork-check-record.json'
WORKFLOW = '.github/workflows/fork-tests.yml'
CFG = json.loads((ROOT / CONFIG).read_text())
WF_TEXT = (ROOT / WORKFLOW).read_text()
WF = yaml.safe_load(WF_TEXT)
JOB = WF['jobs']['check_record']
REPO = 'scuttletoby/t3code'
# The parts no app job reads the fork-owned paths of (.github/fork-owned-paths.txt); every other part reads every path.
APP_PARTS = {'build', 'test', 'test_web', 'test_server', 'mobile_native'}
# Jobs that are no part: the outside refusal, the gates, the fleet's watcher, the result jobs and this job itself.
# timings: a split release run's timing refresh, which tests nothing. main_red and main_red_issue: after a red push
# run of main only, they name its culprit merge (#862 S6).
NOT_PARTS = {'outside_pr', 'changes', 'fleet_watch', 'fork_ci_result', 'fork_full_result', 'check_record', 'timings',
             'main_red', 'main_red_issue'}
GIT_ENV = {**os.environ, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
           'GIT_COMMITTER_EMAIL': 't@t', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}
CREATED = '2026-12-13T10:00:00Z'
NOW = calendar.timegm(time.strptime(CREATED, '%Y-%m-%dT%H:%M:%SZ')) + 3600
# Paths no tree has yet, one of each kind a pull request could add.
NEW_PATHS = ['apps/new/src/x.ts', 'packages/new/package.json', 'docs/new.md', 'README.new', '.new-tool-config',
             'fork-ci/actions/new/new.py', 'fork-ci/actions/new/package.json', 'fork-kit/new/tsconfig.json',
             'fork-kit/new/vite.config.ts', 'docs/fork/seams/knip.json', 'docs/fork/ci-tests/x/.nvmrc',
             'fork-ci/actions/pr-queue/review.vectors.json', 'docs/fork/new.md', 'scripts/new.ts', 'patches/x.patch',
             '.github/new.yml', 'fork-kit/x/README.md', 'docs/fork/ci-tests/new.txt', 'native/ios/x.swift']


def git(cwd, *a, check=True):
    r = subprocess.run(['git', *a], cwd=cwd, text=True, capture_output=True, env=GIT_ENV)
    if check and r.returncode != 0:
        raise RuntimeError(f'git {a}: {r.stderr}')
    return r.stdout.strip()


def step(name):
    return next(s for s in JOB['steps'] if s.get('name') == name)


def step_named(prefix):
    return next(s for s in JOB['steps'] if str(s.get('name', '')).startswith(prefix))


def parts_map():
    """PARTS of the coverage step's script: {part: (job, {gate: value of a run of all of it})}."""
    src = step('Parts, results and coverage')['run']
    m = re.search(r'^PARTS = (\{.*?^\})$', src, re.M | re.S)
    return ast.literal_eval(m[1])


PRODUCER = C.regexes('producer', CFG['producer'])
INPUTS = {part: C.regexes(part, d['inputs'] + CFG.get('shared', [])) for part, d in CFG['parts'].items()}


def reads(part, path):
    """Whether `path` is in `part`'s digest (its inputs, the shared inputs, the producer files), as C.digests picks."""
    if path in (CFG['workflow'], CONFIG) or any(r.search(path) for r in PRODUCER):
        return True
    return any(r.search(path) for r in INPUTS[part])


def fork_owned(paths):
    """{path: owned?} by .github/scripts/fork-owned-paths.cjs itself, the switch the fork-only skip uses."""
    script = ('const f = require(process.argv[1]); const fs = require("fs");'
              'const rules = f.parseList(fs.readFileSync(process.argv[2], "utf8"));'
              'const paths = JSON.parse(fs.readFileSync(0, "utf8"));'
              'process.stdout.write(JSON.stringify(paths.map((p) => f.owned(p, rules))));')
    r = subprocess.run(['node', '-e', script, str(ROOT / '.github/scripts/fork-owned-paths.cjs'),
                        str(ROOT / '.github/fork-owned-paths.txt')], input=json.dumps(paths), text=True,
                       capture_output=True, check=True)
    return dict(zip(paths, json.loads(r.stdout)))


class Config(unittest.TestCase):
    def test_the_config_reads_as_check_record_reads_it_and_names_this_workflow(self):
        d = tempfile.mkdtemp(prefix='fork-check-record-')
        self.addCleanup(shutil.rmtree, d, True)
        git(d, 'init', '-q', '-b', 'main')
        (pathlib.Path(d) / '.github').mkdir()
        shutil.copy(ROOT / CONFIG, pathlib.Path(d) / CONFIG)
        git(d, 'add', '-A')
        git(d, 'commit', '-q', '-m', 'c')
        cfg, _ = C.read_config(d, 'HEAD', CONFIG)
        self.assertEqual((cfg['repo'], cfg['workflow'], cfg['enabled']), (REPO, WORKFLOW, True))
        self.assertEqual(cfg['fresh_events'], ['schedule'])

    def test_every_part_is_a_job_of_the_workflow_and_every_job_is_a_part(self):
        parts = parts_map()
        self.assertEqual(set(parts), set(CFG['parts']))
        jobs = {job for job, _ in parts.values()}
        self.assertEqual(jobs, set(WF['jobs']) - NOT_PARTS)
        self.assertLessEqual(jobs | {'changes'}, set(JOB['needs']))

    def test_every_tracked_or_new_path_reruns_every_part_that_may_read_it(self):
        # A part may leave a path out only when it is an app part and the path is fork-owned: no app job reads those
        # (the fork-only skip already relies on it, and fork-owned-reads.test.py checks it).
        tracked = git(ROOT, 'ls-files', '-z').split('\0')
        paths = sorted({p for p in tracked if p} | set(NEW_PATHS))
        owned = fork_owned(paths)
        wrong = [(part, p) for p in paths for part in CFG['parts']
                 if not reads(part, p) and not (part in APP_PARTS and owned[p])]
        self.assertEqual(wrong, [], f'{len(wrong)} paths a part may read are left out of its inputs')
        # and the app parts do leave the fork's own folders out (else no fork-only change could reuse them)
        self.assertFalse(any(reads(part, 'fork-ci/actions/new/new.py') for part in APP_PARTS))

    def test_the_fork_owned_exceptions_and_never_list_rerun_the_app_parts(self):
        for p in ('fork-ci/actions/pr-queue/review.vectors.json', 'fork-ci/actions/pr-queue/testdata/lens-corpus.jsonl',
                  'fork-ci/actions/owner-questions/rule-cases.json', 'fork-kit/review/review-kit.vectors.json',
                  'fork-ci/actions/new/package.json',
                  'fork-kit/new/tsconfig.json', 'fork-kit/new/vite.config.ts', 'docs/fork/ci-tests/x/.nvmrc',
                  '.github/scripts/fork-fleet.py', '.github/fork-test-seconds.json'):
            self.assertFalse(fork_owned([p])[p], p)
            for part in APP_PARTS:
                self.assertTrue(reads(part, p), (part, p))

    def test_secrets_always_run_and_only_tooling_map_is_fast(self):
        self.assertEqual({p for p, d in CFG['parts'].items() if d.get('always')}, {'secrets'})
        self.assertEqual({p for p, d in CFG['parts'].items() if d.get('fast')}, {'tooling_map'})
        self.assertEqual(CFG['parts']['tooling_map']['command'],
                         'python3 -I .github/scripts/fork-tooling-select.py --check')
        self.assertIn(CFG['parts']['tooling_map']['command'], WF_TEXT)   # the step of Lint it stands for


class Replay(unittest.TestCase):
    """A green, full record of a pull request's merge commit M (head H), then a second push H2 that changes one file.
    The plan of H2's merge: a changed input runs its part, the rest is reused (as it will be once reuse is on)."""
    FILES = {CONFIG: (ROOT / CONFIG).read_text(), WORKFLOW: 'on: pull_request\n', '.github/scripts/s.py': '1\n',
             'apps/server/src/a.ts': 'a\n', 'README.md': 'r\n', 'fork-ci/actions/x/x.py': 'x\n',
             'fork-kit/k/k.py': 'k\n', 'docs/fork/ci-tests/t.txt': 't\n', 'docs/fork/about.md': 'about\n',
             'fork-ci/actions/pr-queue/review.vectors.json': '{}\n', 'package.json': '{}\n', 'pnpm-lock.yaml': 'l\n'}

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix='fork-check-record-')
        self.addCleanup(shutil.rmtree, self.d, True)
        self.repo = os.path.join(self.d, 'repo')
        git(self.d, 'init', '-q', '-b', 'main', self.repo)
        self.B0 = self.commit(self.FILES)
        self.H = self.commit({**self.FILES, 'apps/server/src/a.ts': 'a2\n'}, self.B0)
        self.M = self.merge(self.B0, self.H)
        self.out = os.path.join(self.d, 'out')
        os.mkdir(self.out)

    def commit(self, files, *parents):
        idx = os.path.join(self.d, 'index')
        if os.path.exists(idx):
            os.remove(idx)
        env = {**GIT_ENV, 'GIT_INDEX_FILE': idx}
        for name, text in files.items():
            blob = subprocess.run(['git', 'hash-object', '-w', '--stdin'], cwd=self.repo, input=text, text=True,
                                  capture_output=True, env=env, check=True).stdout.strip()
            subprocess.run(['git', 'update-index', '--add', '--cacheinfo', f'100644,{blob},{name}'], cwd=self.repo,
                           env=env, check=True, capture_output=True)
        tree = subprocess.run(['git', 'write-tree'], cwd=self.repo, env=env, capture_output=True, text=True,
                              check=True).stdout.strip()
        return git(self.repo, 'commit-tree', tree, *sum((['-p', p] for p in parents), []), '-m', 'c')

    def merge(self, base, head):
        files = dict(self.FILES)
        for name in git(self.repo, 'ls-tree', '-r', '--name-only', head).splitlines():
            files[name] = git(self.repo, 'cat-file', 'blob', f'{head}:{name}') + '\n'
        return self.commit(files, base, head)

    def run_json(self, head):
        path = os.path.join(self.out, f'run-{head[:7]}.json')
        with open(path, 'w') as f:
            json.dump({'id': 7, 'run_attempt': 1, 'event': 'pull_request', 'path': WORKFLOW, 'status': 'completed',
                       'head_sha': head, 'repository': {'full_name': REPO}, 'head_repository': {'full_name': REPO},
                       'created_at': CREATED}, f)
        return path

    def main(self, *argv):
        with open(os.devnull, 'w') as null:
            stdout, sys.stdout = sys.stdout, null
            try:
                return C.main(['--repo', self.repo, *argv])
            finally:
                sys.stdout = stdout

    def record(self, coverage=()):
        path = os.path.join(self.out, 'record.json')
        args = ['write', '--config', CONFIG, '--head', self.H, '--base', self.B0, '--tested', self.M,
                '--run-json', self.run_json(self.H), '--out', path]
        for part in CFG['parts']:
            args += ['--result', f'{part}=success']
        for c in coverage:
            args += ['--coverage', c]
        self.assertEqual(self.main(*args), 0)
        self.assertTrue(os.path.exists(path))
        return path

    def plan_after(self, change, coverage=()):
        """The parts that run on the merge of a second push that makes `change` (none: the same merge, a re-label)."""
        record = self.record(coverage)
        candidate = self.M
        if change:
            H2 = self.commit({**self.FILES, 'apps/server/src/a.ts': 'a2\n', **change}, self.H)
            candidate = self.merge(self.B0, H2)
        out = os.path.join(self.out, 'plan.json')
        with open(record, 'rb') as f:
            digest = hashlib.sha256(f.read()).hexdigest()
        self.assertEqual(self.main('plan', '--config', CONFIG, '--candidate', candidate, '--base', self.B0,
                                   '--event', 'pull_request', '--now', str(NOW), '--out', out, '--record', record,
                                   '--record-sha256', digest, '--run-json', self.run_json(self.H)), 0)
        with open(out) as f:
            plan = json.load(f)
        return set(plan['run']), plan['reasons']

    def test_a_relabel_of_the_same_merge_reuses_every_part_but_the_secret_scan(self):
        self.assertEqual(self.plan_after(None)[0], {'secrets'})

    def test_an_app_code_change_reruns_every_part(self):
        self.assertEqual(self.plan_after({'apps/server/src/a.ts': 'a3\n'})[0], set(CFG['parts']))

    def test_a_docs_change_outside_the_fork_folders_reruns_every_part(self):
        self.assertEqual(self.plan_after({'README.md': 'r2\n'})[0], set(CFG['parts']))
        self.assertEqual(self.plan_after({'docs/fork/about.md': 'about2\n'})[0], set(CFG['parts']))

    def test_a_fork_owned_change_reruns_every_part_but_the_app_parts(self):
        for change in ({'fork-ci/actions/x/x.py': 'x2\n'}, {'fork-kit/k/k.py': 'k2\n'},
                       {'docs/fork/ci-tests/t.txt': 't2\n'}, {'fork-ci/actions/x/new.py': 'n\n'}):
            run, reasons = self.plan_after(change)
            self.assertEqual(run, set(CFG['parts']) - APP_PARTS, (change, reasons))

    def test_a_fork_owned_exception_reruns_every_part(self):
        self.assertEqual(self.plan_after({'fork-ci/actions/pr-queue/review.vectors.json': '{"a": 1}\n'})[0],
                         set(CFG['parts']))

    def test_a_shared_input_reruns_every_part(self):
        for change in ({'package.json': '{"a": 1}\n'}, {'pnpm-lock.yaml': 'l2\n'}, {'patches/x.patch': 'p\n'}):
            self.assertEqual(self.plan_after(change)[0], set(CFG['parts']), change)

    def test_a_change_under_github_reruns_every_part(self):
        # a script the workflow runs (and the pull request may have changed its writer): nothing is trusted
        run, reasons = self.plan_after({'.github/scripts/s.py': '2\n'})
        self.assertEqual(run, set(CFG['parts']))
        self.assertEqual(reasons['lint'], 'its inputs changed')

    def test_a_part_the_run_narrowed_is_not_reused(self):
        run, reasons = self.plan_after(None, coverage=['test=selected', 'tooling_tests=selected'])
        self.assertEqual(run, {'secrets', 'test', 'tooling_tests'})
        self.assertIn('selected', reasons['test'])


def run_bash(script, env, cwd=None):
    return subprocess.run(['bash', '--noprofile', '--norc', '-eo', 'pipefail', '-c', script], env=env, cwd=cwd,
                          capture_output=True, text=True)


def read_outputs(path):
    """GITHUB_OUTPUT as GitHub reads it: name=value lines and name<<DELIM blocks."""
    out, lines = {}, pathlib.Path(path).read_text().splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if '<<' in line and ('=' not in line or line.index('<<') < line.index('=')):
            name, delim = line.split('<<', 1)
            end = lines.index(delim, i + 1)
            out[name] = '\n'.join(lines[i + 1:end])
            i = end + 1
        else:
            name, _, value = line.partition('=')
            out[name] = value
            i += 1
    return out


class Coverage(unittest.TestCase):
    """The `Parts, results and coverage` step: each part's result, and `selected` for every part the run narrowed."""
    FULL = {gate: value for _, full in parts_map().values() for gate, value in full.items()}

    def run_step(self, gates=None, results=None, changes='success'):
        outputs = {gate: 'x' for gate in WF['jobs']['changes']['outputs']}
        outputs.update(self.FULL)
        outputs.update(gates or {})
        needs = {'changes': {'result': changes, 'outputs': {k: v for k, v in outputs.items() if v is not None}}}
        for job in set(WF['jobs']) - NOT_PARTS:
            needs[job] = {'result': 'success', 'outputs': {}}
        needs.update({j: {'result': r, 'outputs': {}} for j, r in (results or {}).items() if r is not None})
        for j, r in (results or {}).items():
            if r is None:
                needs.pop(j)
        with tempfile.NamedTemporaryFile('w+', prefix='fork-check-record-out-') as out:
            r = run_bash(step('Parts, results and coverage')['run'],
                         {'PATH': os.environ['PATH'], 'RESULTS': json.dumps(needs), 'GITHUB_OUTPUT': out.name})
            self.assertEqual(r.returncode, 0, r.stderr)
            got = read_outputs(out.name)
        results = dict(line.split('=') for line in got['results'].splitlines())
        selected = {line.split('=')[0] for line in got['coverage'].splitlines() if line}
        return results, selected, r.stdout

    def test_a_run_of_everything_records_every_part_full_and_knows_every_changes_output(self):
        results, selected, out = self.run_step()
        self.assertEqual(selected, set())
        self.assertNotIn('not known here', out)
        self.assertEqual(results, {p: 'success' for p in CFG['parts']})

    def test_each_narrowing_gate_makes_exactly_its_parts_selected(self):
        parts = parts_map()
        for gate, full in self.FULL.items():
            with self.subTest(gate=gate):
                other = '--changed=HEAD^1' if full == '' else 'false' if full != 'false' else 'true'
                _, selected, _ = self.run_step({gate: other})
                self.assertEqual(selected, {p for p, (_, f) in parts.items() if gate in f})
                self.assertTrue(selected)

    def test_every_gate_a_parts_job_reads_is_one_its_full_run_names(self):
        # A `changes` output a job reads (its if:, a step's if:, an env) can narrow what it tests: the part must name
        # it, or a narrowed run would be recorded as full. Outputs that only route, name or skip the whole job do not.
        not_narrowing = {'sha', 'pr_number', 'runners', 'fleet_mode', 'fleet_attempt', 'fleet_watch', 'probe_seconds',
                         'warmed_by', 'warmed_by_url', 'tested_main', 'tested_tree', 'tier', 'shards', 'timings', 'split'}
        for part, (job, full) in parts_map().items():
            spec = WF['jobs'][job]
            if part == 'tooling_map':   # one step of Lint, with no if: of its own
                spec = next(s for s in spec['steps'] if s.get('run') == CFG['parts'][part]['command'])
                self.assertNotIn('if', spec)
            read = set(re.findall(r'needs\.changes\.outputs\.([a-z_]+)', json.dumps(spec)))
            with self.subTest(part=part):
                self.assertLessEqual(read - not_narrowing, set(full))
        self.assertLessEqual(not_narrowing, set(WF['jobs']['changes']['outputs']))

    def test_neither_half_of_an_incomplete_split_is_reusable(self):
        pair = {'workflows', 'tooling_tests'}
        for job in pair:
            for status in (None, 'failure', 'cancelled', 'skipped'):
                with self.subTest(job=job, status=status):
                    _, selected, _ = self.run_step(results={job: status})
                    self.assertEqual(selected, pair)
        _, selected, _ = self.run_step({'split': None})
        self.assertEqual(selected, pair)

    def test_a_run_whose_app_gates_are_off_records_its_app_parts_selected(self):
        narrowed = {'typecheck': 'false', 'build': 'false', 'desktop_launch': 'false', 'test': 'false',
                    'test_web': 'false', 'test_server': 'false', 'mobile_native': 'false', 'tier': 'full',
                    'tooling': '["a.test.py"]'}
        _, selected, _ = self.run_step(narrowed)
        self.assertEqual(selected, set(CFG['parts']) - {'secrets', 'tooling_map'})

    def test_an_unknown_changes_output_or_a_failed_changes_job_makes_every_part_selected(self):
        _, selected, out = self.run_step({'new_gate': 'true'})
        self.assertEqual(selected, set(CFG['parts']))
        self.assertIn('new_gate is not known here', out)
        _, selected, _ = self.run_step(changes='failure')
        self.assertEqual(selected, set(CFG['parts']))

    def test_a_part_takes_its_jobs_result_and_a_missing_or_odd_one_is_skipped(self):
        results, _, _ = self.run_step(results={'lint': 'failure', 'test_web': None, 'build': 'neutral',
                                               'test': 'cancelled'})
        self.assertEqual((results['lint'], results['tooling_map'], results['test_web'], results['build'],
                          results['test']), ('failure', 'failure', 'skipped', 'skipped', 'cancelled'))


class Writer(unittest.TestCase):
    """The same pinned writer runs once before any checkout code, including on an internal failed run."""

    def test_the_writer_runs_in_exactly_one_place_and_never_on_outside_or_cancelled_runs(self):
        result = WF['jobs']['fork_ci_result']
        self.assertIn('check_record', result['needs'])
        self.assertEqual(result['steps'][2:2 + len(JOB['steps'])], JOB['steps'])
        self.assertEqual(result['steps'][1], {'name': 'Refuse a cancelled run', 'if': 'cancelled()', 'run': 'exit 1'})
        gate = result['steps'][2 + len(JOB['steps'])]
        self.assertEqual(gate['name'], 'Require every job to pass')
        self.assertEqual(gate['env']['RECORD_OUTCOME'], '${{ steps.record_complete.outcome }}')
        self.assertEqual(JOB['permissions'], {'actions': 'read', 'contents': 'read'})
        for event, light, outside, changes, cancelled, expected in [
            ('pull_request', 'true', False, 'success', False, 'fork_ci_result'),
            ('pull_request', 'true', False, 'failure', False, 'fork_ci_result'),
            ('pull_request', 'false', False, 'success', False, 'check_record'),
            ('push', 'true', False, 'success', False, 'check_record'),
            ('workflow_dispatch', 'true', False, 'success', False, 'check_record'),
            ('pull_request', 'true', True, 'success', False, None),
            ('pull_request', 'true', False, 'skipped', False, None),
            ('pull_request', 'true', False, 'success', True, None),
        ]:
            pr = {'head': {'repo': {'full_name': 'other/fork' if outside else REPO}}}
            ctx = {'github': {'repository_id': '1455037189', 'repository': REPO, 'event_name': event,
                              'event': {'pull_request': pr} if event == 'pull_request' else {}},
                   'needs': {'changes': {'result': changes, 'outputs': {'light': light}}},
                   'status': 'cancelled' if cancelled else 'success'}
            for job in ('check_record', 'fork_ci_result'):
                ctx['github']['job'] = job
                active = job == 'fork_ci_result' or gh_eval(JOB['if'][3:-2], ctx)
                if job == 'fork_ci_result' and not outside and changes != 'skipped' and not cancelled:
                    self.assertEqual(gh_eval(gate['env']['INLINE_RECORD'][3:-2], ctx), job == expected)
                for s in JOB['steps']:
                    if s['id'] != 'upload':
                        self.assertEqual(active and gh_eval(s['if'][3:-2], ctx), job == expected, (s['name'], ctx))

    def test_completion_requires_all_steps_and_only_skips_upload_without_a_digest(self):
        complete = step('Finish the check record')
        states = {s['id']: {'outcome': 'success'} for s in JOB['steps']}

        def passed():
            return gh_eval(complete['env']['COMPLETE'].strip()[3:-2], {'steps': states})

        states['write']['outputs'] = {'sha256': 'a' * 64}
        self.assertTrue(passed())
        for name in ('record_start', 'record_checkout', 'find', 'plan', 'tested', 'parts', 'write', 'upload',
                     'digest', 'compare'):
            states[name]['outcome'] = 'skipped'
            self.assertFalse(passed(), name)
            states[name]['outcome'] = 'success'
        states['write']['outputs']['sha256'] = ''
        states['upload']['outcome'] = 'skipped'
        self.assertTrue(passed())
        for deadline, ok in [(1, False), (int(time.time()) + 900, True)]:
            result = run_bash(complete['run'], {'COMPLETE': 'true', 'DEADLINE': str(deadline)})
            self.assertEqual(result.returncode == 0, ok)

    def test_it_checks_out_only_git_objects_and_the_config(self):
        checkout = step('Checkout record config')
        self.assertRegex(checkout['uses'], r'^scuttletoby/t3code/fork-ci/actions/checkout@[0-9a-f]{40}$')
        self.assertEqual((checkout['with']['fetch-depth'], checkout['with']['filter']), (0, 'blob:none'))
        self.assertEqual(checkout['with']['sparse-checkout'].split(), [f'/{CONFIG}'])
        self.assertNotIn('path', checkout['with'])

    def test_it_runs_no_script_action_or_install_of_the_checkout(self):
        for s in JOB['steps']:
            uses = s.get('uses', '')
            self.assertFalse(uses.startswith('./'), s['name'])
            if uses:
                self.assertRegex(uses, r'^[\w.-]+/[\w./-]+@[0-9a-f]{40}$', s['name'])
            code = '\n'.join(line for line in str(s.get('run', '')).splitlines() if not line.lstrip().startswith('#'))
            self.assertNotRegex(code, r'(^|[\s;|&(])(\./\S|\.github/|(node|npm|npx|pnpm|vp|make|source|bash|sh)\s|\.\s)',
                                s.get('name'))
            for m in re.finditer(r'python3[^\n]*', code):
                self.assertRegex(m[0], r"^python3 -I - <<'[A-Z]+'$", s['name'])

    def test_the_action_is_pinned_to_a_release_commit_never_the_checkout(self):
        pins = re.findall(r'uses: scuttletoby/t3code/fork-ci/actions/check-record@(\S+) # (\S+)', WF_TEXT)
        self.assertEqual(len(pins), 2)
        for sha, tag in pins:
            self.assertRegex(sha, r'^[0-9a-f]{40}$')
            self.assertRegex(tag, r'^ci/v[0-9]+$')
        self.assertEqual(len({p for p in pins}), 1)
        self.assertNotRegex(WF_TEXT, r'uses: \./fork-ci/actions/check-record')
        for name in ('Plan with the earlier record', "Write this run's record"):
            self.assertEqual(step(name)['with']['config'], CONFIG)

    def test_shadow_no_job_reads_the_plan(self):
        # nothing skips on a plan yet: a later change turns reuse on, after the misses below were looked at
        self.assertNotRegex(WF_TEXT, r'steps\.plan\.outputs\.(reuse|run)\b')
        self.assertNotRegex(WF_TEXT, r'needs\.check_record\.outputs')
        self.assertNotIn('outputs', JOB)

    def test_the_names_the_next_run_looks_for_are_the_ones_this_run_writes(self):
        find = step('Find the newest record of this head')['run']
        self.assertEqual(JOB['name'], 'Check record')
        self.assertIn('select(.name == "Check record" or .name == "fork-ci-result")', find)
        self.assertIn('"^Record sha256 (?<s>[0-9a-f]{64})$"', find)
        self.assertTrue(step_named('Record sha256 ')['name'].startswith("Record sha256 ${{ steps.write.outputs"))
        upload = step('Upload the record')
        self.assertEqual(upload['with']['name'], 'check-record-${{ github.run_attempt }}')
        self.assertIn('name="check-record-$attempt"', find)
        self.assertIn('record.json', upload['with']['path'])
        self.assertIn('unzip -p "$dir/record.zip" record.json', find)
        self.assertIn("steps.write.outputs.sha256 != ''", upload['if'])
        names = [s['name'] for s in JOB['steps']]
        self.assertLess(names.index('Upload the record'), names.index(step_named('Record sha256 ')['name']))


class StepScripts(unittest.TestCase):
    """The job's own scripts with a stub gh: the lookup of the earlier record, the tested commits, the shadow summary."""

    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp(prefix='fork-check-record-steps-'))
        self.addCleanup(shutil.rmtree, self.d, True)
        self.bin = self.d / 'bin'
        self.bin.mkdir()
        self.repo = self.d / 'repo'
        git(self.d, 'init', '-q', '-b', 'main', str(self.repo))
        (self.repo / 'f').write_text('1\n')
        git(self.repo, 'add', 'f')
        git(self.repo, 'commit', '-q', '-m', 'base')
        self.base = git(self.repo, 'rev-parse', 'HEAD')
        self.routes, self.calls = {}, self.d / 'calls'
        (self.bin / 'gh').write_text(f'''#!{sys.executable}
import json, subprocess, sys
args = sys.argv[1:]
with open({str(self.calls)!r}, 'a') as f:
    f.write(json.dumps(args) + '\\n')
routes = json.load(open({str(self.d / 'routes.json')!r}))
path = next(a for a in args[1:] if not a.startswith('-') and args[args.index(a) - 1] not in ('-X', '-f', '--jq'))
key = path.split('repos/me/t3code/', 1)[-1]
for a in args:
    if a.startswith('name='):
        key += '?' + a
if key not in routes:
    print('gh stub: HTTP 404 ' + key, file=sys.stderr)
    sys.exit(1)
body = routes[key]
if isinstance(body, dict) and 'zip' in body:
    sys.stdout.buffer.write(open(body['zip'], 'rb').read())
    sys.exit(0)
if body == 'FAIL':
    print('gh stub: HTTP 502', file=sys.stderr)
    sys.exit(1)
if '--jq' in args:
    r = subprocess.run(['jq', '-r', args[args.index('--jq') + 1]], input=json.dumps(body), text=True)
    sys.exit(r.returncode)
print(json.dumps(body))
''')
        (self.bin / 'gh').chmod(0o755)
        self.env = {'PATH': f'{self.bin}:{os.environ["PATH"]}', 'GITHUB_REPOSITORY': 'me/t3code',
                    'RUNNER_TEMP': str(self.d / 'tmp'), 'GITHUB_OUTPUT': str(self.d / 'out'),
                    'GITHUB_STEP_SUMMARY': str(self.d / 'summary'), 'HOME': str(self.d), **{
                        k: v for k, v in GIT_ENV.items() if k.startswith('GIT_')}}
        (self.d / 'tmp').mkdir()
        for name in ('out', 'summary', 'calls'):
            (self.d / name).write_text('')

    def set_routes(self, routes):
        (self.d / 'routes.json').write_text(json.dumps(routes))

    def zip_of(self, record):
        path = self.d / f'z{len(list(self.d.glob("z*")))}.zip'
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr('record.json', json.dumps(record))
        return {'zip': str(path)}

    def earlier_run(self, id, attempt, record=None, job='Check record'):
        rec = record if record is not None else {'tested': self.base, 'head': self.base}
        sha = hashlib.sha256(json.dumps(rec).encode()).hexdigest()
        steps = [{'name': name, 'conclusion': 'success'} for name in
                 ('Upload the record', f'Record sha256 {sha}', 'Compare the plan with this run')]
        if job == 'fork-ci-result':
            steps.append({'name': 'Finish the check record', 'conclusion': 'success'})
        jobs = {'total_count': 1, 'jobs': [{'name': job, 'run_id': id, 'run_attempt': attempt,
                                           'head_sha': self.base, 'conclusion': 'success', 'steps': steps}]}
        art = {'id': 900 + id, 'name': f'check-record-{attempt}', 'expired': False,
               'workflow_run': {'id': id, 'head_sha': self.base}}
        return {f'actions/runs/{id}/attempts/{attempt}/jobs': jobs,
                f'actions/runs/{id}/artifacts?name=check-record-{attempt}': {'total_count': 1, 'artifacts': [art]},
                f'actions/runs/{id}/attempts/{attempt}': {'id': id, 'run_attempt': attempt, 'head_sha': self.base,
                                                      'conclusion': 'success'},
                f'actions/artifacts/{900 + id}/zip': self.zip_of(rec)}

    def find(self, runs, **routes):
        self.set_routes({'actions/workflows/fork-tests.yml/runs': runs, **routes})
        env = {**self.env, 'GH_TOKEN': 't', 'HEAD_SHA': self.base, 'RUN_ID': '100', 'DEFAULT_BRANCH': 'main'}
        r = run_bash(step('Find the newest record of this head')['run'], env, cwd=self.repo)
        return r, read_outputs(self.d / 'out')

    def runs(self, *ids):
        return {'workflow_runs': [{'id': i, 'run_attempt': a} for i, a in ids]}

    def test_the_newest_earlier_run_with_a_published_record_is_found_and_this_run_is_skipped(self):
        for name in ('Check record', 'fork-ci-result'):
            (self.d / 'out').write_text('')
            r, out = self.find(self.runs((100, 1), (12, 2), (11, 1)), **self.earlier_run(12, 2, job=name),
                               **self.earlier_run(11, 1))
            self.assertEqual(r.returncode, 0, r.stderr)
            raw = pathlib.Path(out['record']).read_bytes()
            self.assertEqual(out['sha256'], hashlib.sha256(raw).hexdigest())
            self.assertEqual(json.loads(raw)['tested'], self.base)
            self.assertEqual(json.loads(pathlib.Path(out['run_json']).read_text())['id'], 12)
            self.assertNotIn('actions/runs/100/', (self.d / 'calls').read_text())

    def test_uncertain_evidence_never_falls_back_to_an_older_attempt_or_run(self):
        for fault in ('duplicate digest', 'two writers', 'truncated', 'missing', 'duplicate artifact', 'old job',
                      'old run', 'wrong head', 'cancelled', 'incomplete', 'wrong digest', 'lookup failed'):
            routes = self.earlier_run(12, 2, job='fork-ci-result')
            jobs, artifacts, run, _ = routes.values()
            job = jobs['jobs'][0]
            if fault == 'duplicate digest':
                job['steps'].append(job['steps'][1])
            elif fault == 'two writers':
                jobs.update(total_count=2, jobs=[job, dict(job, name='Check record')])
            elif fault == 'truncated':
                jobs['total_count'] += 1
            elif fault == 'missing':
                artifacts.update(total_count=0, artifacts=[])
            elif fault == 'duplicate artifact':
                artifacts.update(total_count=2, artifacts=artifacts['artifacts'] * 2)
            elif fault == 'old job':
                job['run_attempt'] = 1
            elif fault == 'old run':
                run['run_attempt'] = 1
            elif fault == 'wrong head':
                run['head_sha'] = '0' * 40
            elif fault == 'cancelled':
                job['conclusion'] = 'cancelled'
            elif fault == 'incomplete':
                job['steps'].pop()
            elif fault == 'wrong digest':
                job['steps'][1]['name'] = 'Record sha256 ' + '0' * 64
            else:
                routes['actions/runs/12/attempts/2/jobs'] = 'FAIL'
            with self.subTest(fault):
                (self.d / 'out').write_text('')
                r, out = self.find(self.runs((12, 2), (11, 1)), **routes, **self.earlier_run(11, 1))
                self.assertEqual((r.returncode, out), (0, {}), r.stderr)

    def test_a_failed_lookup_or_no_record_leaves_the_outputs_empty_and_never_fails(self):
        for runs in ('FAIL', self.runs(), self.runs((12, 1))):
            r, out = self.find(runs)
            self.assertEqual((r.returncode, out), (0, {}), (runs, r.stderr))

    def test_record_text_that_is_no_commit_id_is_never_fetched(self):
        (self.bin / 'git').write_text(f'#!/bin/sh\necho "$*" >> {self.d / "git-calls"}\nexec {shutil.which("git")} "$@"\n')
        (self.bin / 'git').chmod(0o755)
        odd = {'tested': '--upload-pack=touch /tmp/x', 'head': 'f' * 40}
        r, out = self.find(self.runs((12, 1)), **self.earlier_run(12, 1, record=odd))
        self.assertEqual(r.returncode, 0, r.stderr)
        fetches = [line for line in (self.d / 'git-calls').read_text().splitlines() if line.startswith('fetch')]
        # The default branch first (the plan's base, #2191), then the one commit id.
        self.assertEqual(fetches, ['fetch -q --no-tags --filter=blob:none origin +refs/heads/main:refs/remotes/origin/main',
                                   f'fetch -q --no-tags --filter=blob:none origin {"f" * 40}'])
        # origin lacks it: no record, every part runs (git_retry tries again only after a connection error)
        self.assertEqual(out, {})
        self.assertIn('every part runs', r.stdout)

    def commits_of(self, head_sha, head_ref):
        git(self.repo, 'update-ref', '--no-deref', 'HEAD', head_ref)
        self.set_routes({'actions/runs/5/attempts/1': {'id': 5}})
        (self.d / 'out').write_text('')
        env = {**self.env, 'GH_TOKEN': 't', 'HEAD_SHA': head_sha, 'RUN_ID': '5', 'RUN_ATTEMPT': '1'}
        r = run_bash(step('What this run tested')['run'], env, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        return read_outputs(self.d / 'out')

    def test_a_merge_commit_records_its_head_and_base_and_any_other_run_its_own_commit(self):
        head = git(self.repo, 'commit-tree', f'{self.base}^{{tree}}', '-p', self.base, '-m', 'head')
        merge = git(self.repo, 'commit-tree', f'{self.base}^{{tree}}', '-p', self.base, '-p', head, '-m', 'merge')
        self.assertEqual(self.commits_of(head, merge), {'tested': merge, 'head': head, 'base': self.base})
        # a push, or a train whose run commit is not the merge's head: the tested commit is its own head and base
        self.assertEqual(self.commits_of(merge, merge), {'tested': merge, 'head': merge, 'base': merge})
        self.assertEqual(self.commits_of(self.base, merge), {'tested': merge, 'head': merge, 'base': merge})
        self.assertEqual(json.loads((self.d / 'tmp' / 'check-record-run.json').read_text()), {'id': 5})

    def test_a_github_blip_on_the_run_json_is_a_warning_and_no_record(self):
        # the run JSON fetch fails: an empty run JSON (write refuses it: no record), the step passes with a warning
        self.set_routes({'actions/runs/5/attempts/1': 'FAIL'})
        env = {**self.env, 'GH_TOKEN': 't', 'HEAD_SHA': self.base, 'RUN_ID': '5', 'RUN_ATTEMPT': '1'}
        r = run_bash(step('What this run tested')['run'], env, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('::warning title=check-record::', r.stdout)
        self.assertEqual(json.loads((self.d / 'tmp' / 'check-record-run.json').read_text()), {})
        self.assertEqual(read_outputs(self.d / 'out')['tested'], self.base)

    def shadow(self, plan, results):
        if plan is not None:
            (self.d / 'plan.json').write_text(json.dumps(plan))
        env = {**self.env, 'PLAN': str(self.d / 'plan.json'), 'REASON': 'reuse 2 of 10 parts', 'RESULTS': results}
        r = run_bash(step('Compare the plan with this run')['run'], env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, (self.d / 'summary').read_text()

    def test_a_reused_part_that_failed_here_is_a_miss_and_the_job_still_passes(self):
        out, summary = self.shadow({'reuse': {'lint': {}, 'build': {}}}, 'lint=failure\nbuild=success\ntest=failure')
        self.assertIn('::error title=check-record miss::lint failed in this run', out)
        self.assertNotIn('miss::build', out)
        self.assertNotIn('miss::test', out)
        self.assertIn('| lint | reuse | failure |', summary)
        self.assertIn('| test | run | failure |', summary)

    def test_no_plan_file_is_no_reuse_and_no_miss(self):
        out, summary = self.shadow(None, 'lint=failure')
        self.assertNotIn('miss::', out)
        self.assertIn('| lint | run | failure |', summary)


if __name__ == '__main__':
    unittest.main()
