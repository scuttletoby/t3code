"""Tests of the ready-made commands (fork-kit/agent-guards/COMMANDS.md, lib/agent_guards/kitcmds.py): fork-ci-why,
fork-clone and fork-precheck run as programs with stand-ins for gh, vp, pnpm and t3-capacity on PATH (each logs its
call) and real git repositories in a temporary folder; and the kit's table, which facts reads so agents find them.
No network, no root.

  python3 -I -B fork-kit/agent-guards/tests/kitcmds.test.py
"""
import contextlib, io, json, os, shutil, socket, subprocess, sys, tempfile, unittest, unittest.mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402
from agent_guards import facts, kitcmds  # noqa: E402

KIT = fx.KIT
SYSTEM_PATH = '/usr/bin:/bin'   # git, python3 and sh; never /usr/local/bin (a real t3-capacity or vp there)
GIT_ENV = {'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
           'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}
# A stand-in that logs its name, folder and words as one JSON line to $FAKE_LOG, then does what the test set up.
LOGGER = ('import json, os, sys\n'
          'open(os.environ["FAKE_LOG"], "a").write(json.dumps([os.path.basename(sys.argv[0]), os.getcwd()]'
          ' + sys.argv[1:]) + "\\n")\n')
# a `heavy` that runs jobs: it says so when asked (`heavy reservation --json`, #3444), and runs what it is given
RUNS_JOBS = ('import subprocess\n'
             'if sys.argv[1] == "reservation": sys.exit(print(json.dumps({"inHeavy": False})))\n'
             'sys.exit(subprocess.run(sys.argv[sys.argv.index("--") + 1:]).returncode)')


def write(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w') as f:
        f.write(text)
    os.chmod(path, mode)
    return path


def git(*args, cwd):
    r = subprocess.run(['git', *args], cwd=cwd, text=True, capture_output=True,
                       env=dict(os.environ, **GIT_ENV, GIT_CONFIG_GLOBAL=os.devnull))
    if r.returncode != 0:
        raise AssertionError(f'git {" ".join(args)}: {r.stderr}')
    return r.stdout.strip()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='kitcmds-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bin = os.path.join(self.tmp, 'fakebin')
        self.log = os.path.join(self.tmp, 'calls.log')
        os.makedirs(self.bin)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'FORK_', 'FAKE_'))}
        self.env.update(GIT_ENV, PATH=f'{self.bin}:{SYSTEM_PATH}', HOME=self.tmp, FAKE_LOG=self.log,
                        GIT_CONFIG_GLOBAL=os.path.join(self.tmp, 'gitconfig'))

    def only_these_tools(self):
        """PATH: the stand-ins and links to git, env, sh and python3 only, so no real vp, pnpm or corepack the
        machine has is found (CI's and the workspace host's differ)."""
        sysbin = os.path.join(self.tmp, 'sysbin')
        os.makedirs(sysbin, exist_ok=True)
        for t in ('git', 'env', 'sh', 'python3'):
            os.symlink(shutil.which(t, path=SYSTEM_PATH), os.path.join(sysbin, t))
        self.env['PATH'] = f'{self.bin}:{sysbin}'

    def fake(self, name, body=''):
        write(os.path.join(self.bin, name), f'#!{sys.executable}\n{LOGGER}{body}\n', 0o755)

    def run_cmd(self, name, *args, cwd=None, env=None, machine=fx.NO_MACHINE):
        """bin/<name> with the machine file `machine` (by default none: the kit's defaults, not this machine's)."""
        return subprocess.run([sys.executable, '-I', '-B', '-c', fx.RUNNER, fx.LIB, machine, str(os.geteuid()),
                               os.path.join(KIT, 'bin', name), *args],
                              cwd=cwd or self.tmp, env=dict(self.env, **(env or {})), text=True, capture_output=True,
                              timeout=120)

    def calls(self, name=None):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            out = [json.loads(line) for line in f]
        return [c for c in out if name is None or c[0] == name]


# fork-ci-why ----------------------------------------------------------------------------------------------------

LOG = '\n'.join([
    '2026-11-27T10:00:00.1234567Z ##[group]Run vp test',
    '2026-11-27T10:00:01.0000000Z \x1b[32m✓\x1b[39m passes one',
    '2026-11-27T10:00:01.5000000Z ✔ a bad call gets one error line (2ms)',
    '2026-11-27T10:00:02.0000000Z \x1b[31m×\x1b[39m src/a.test.ts > adds',
    '2026-11-27T10:00:02.5000000Z AssertionError: expected 2 to be 3',
    '2026-11-27T10:00:02.6000000Z AssertionError: expected 2 to be 3',
    '2026-11-27T10:00:03.0000000Z Found 0 errors in 12 files',
    '2026-11-27T10:00:04.0000000Z ##[error]Process completed with exit code 1.',
    '2026-11-27T10:00:05.0000000Z ##[endgroup]',
])


def run(name, conclusion, job=None, status='COMPLETED', workflow='CI'):
    return {'__typename': 'CheckRun', 'name': name, 'status': status, 'conclusion': conclusion,
            'workflowName': workflow, 'detailsUrl': f'https://github.com/o/r/actions/runs/11/job/{job}' if job else ''}


CHECKS = [
    run('Unit tests', 'FAILURE', 22),
    run('Lint', 'SUCCESS', 23),
    {'__typename': 'StatusContext', 'context': 'gate', 'state': 'FAILURE', 'targetUrl': 'https://example.invalid/g'},
    run('Build', '', status='IN_PROGRESS'),
    run('Optional', 'FAILURE', 24),
]
REQUIRED = ['Unit tests', 'Lint', 'gate', 'Build', 'Docs']   # Docs: required, not reported yet


class CiWhy(Base):
    def gh(self, checks=CHECKS, required=REQUIRED, logs=None, view_fails=False):
        """A gh that answers `pr view` with `checks`, the base branch's rules with `required` (branch protection: 404,
        as for a user who may not read it), and `api .../jobs/<id>/logs` with logs[id]."""
        data = {'view': {'url': 'https://github.com/o/r/pull/42', 'baseRefName': 'main', 'statusCheckRollup': checks},
                'rules': [{'type': 'pull_request'}] + ([{'type': 'required_status_checks', 'parameters': {
                    'required_status_checks': [{'context': n} for n in required]}}] if required else []),
                'logs': logs if logs is not None else {'22': LOG}}
        write(os.path.join(self.tmp, 'gh.json'), json.dumps(data))
        self.fake('gh', f'''
d, a = json.load(open({os.path.join(self.tmp, 'gh.json')!r})), sys.argv[1:]
if a[:2] == ['pr', 'view']:
    if {view_fails!r}:
        sys.stderr.write('gh: not logged in\\n'); sys.exit(4)
    print(json.dumps(d['view'])); sys.exit(0)
if a[0] == 'api' and '/rules/branches/' in a[1]:
    print(json.dumps(d['rules'])); sys.exit(0)
if a[0] == 'api' and a[1].endswith('/logs') and a[1].split('/')[-2] in d['logs']:
    sys.stdout.write(d['logs'][a[1].split('/')[-2]]); sys.exit(0)
sys.stderr.write('HTTP 404: Not Found\\n'); sys.exit(1)''')

    def test_a_failing_required_job_prints_its_link_and_only_its_error_lines(self):
        self.gh()
        r = self.run_cmd('fork-ci-why', '42', '-R', 'o/r')
        self.assertEqual(r.returncode, 1, r.stderr)
        out = r.stdout
        self.assertIn('FAILED Unit tests (CI): https://github.com/o/r/actions/runs/11/job/22', out)
        self.assertIn('  × src/a.test.ts > adds', out)
        self.assertEqual(out.count('AssertionError: expected 2 to be 3'), 1, 'a repeated line once')
        self.assertIn('  Process completed with exit code 1.', out)
        for noise in ('passes one', 'a bad call', '0 errors', '##[', '\x1b', '2026-11-27T'):
            self.assertNotIn(noise, out)
        self.assertNotIn('Lint', out)
        self.assertNotIn('Optional', out, 'not required')
        self.assertIn('FAILED gate: https://example.invalid/g\n  not an Actions job', out)
        self.assertIn('not reported yet (required): Docs', out)
        self.assertIn('2 failing required check(s) of 5, 2 pending', out)
        calls = [c[2:] for c in self.calls('gh')]
        self.assertIn(['pr', 'view', '42', '--json', 'url,baseRefName,statusCheckRollup', '-R', 'o/r'], calls)
        self.assertIn(['api', 'repos/o/r/rules/branches/main'], calls)
        self.assertIn(['api', 'repos/o/r/actions/jobs/22/logs'], calls)

    def test_without_r_it_reads_the_fork_s_pr_and_says_which_one_first(self):
        self.gh()
        r = self.run_cmd('fork-ci-why', '42')
        self.assertEqual(r.stdout.splitlines()[0], 'fork-ci-why: PR https://github.com/o/r/pull/42')
        self.assertEqual(self.calls('gh')[0][2:], ['pr', 'view', '42', '--json', 'url,baseRefName,statusCheckRollup',
                                                   '-R', 'scuttletoby/t3code'])

    def test_all_shows_failing_checks_that_are_not_required(self):
        self.gh(logs={'22': LOG, '24': 'Error: optional broke\n'})
        r = self.run_cmd('fork-ci-why', '42', '--all')
        self.assertIn('FAILED Optional (CI)', r.stdout)
        self.assertIn('  Error: optional broke', r.stdout)
        self.assertNotIn('rules/branches', json.dumps(self.calls('gh')), '--all reads no rules')

    def test_lines_caps_each_job_and_says_how_many_more(self):
        self.gh()
        r = self.run_cmd('fork-ci-why', '42', '--lines', '1')
        self.assertIn('  +2 more error lines', r.stdout)

    def test_no_failing_check_is_exit_0(self):
        self.gh(checks=[CHECKS[1], CHECKS[3]], required=['Lint', 'Build'])
        r = self.run_cmd('fork-ci-why', '42')
        self.assertEqual((r.returncode, r.stdout.strip().splitlines()[-1]),
                         (0, 'fork-ci-why: no failing required check (2 required checks, 1 pending)'))

    def test_no_readable_required_checks_falls_back_to_every_check_with_a_note(self):
        self.gh(required=[])
        r = self.run_cmd('fork-ci-why', '42')
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn('note: no required check can be read', r.stdout)
        self.assertIn('FAILED Optional', r.stdout)

    def test_a_log_with_no_error_line_shows_its_last_lines_and_an_unreadable_log_says_so(self):
        self.gh(logs={'22': '2026-11-27T10:00:00Z step one\n2026-11-27T10:00:01Z step two\n'})
        r = self.run_cmd('fork-ci-why', '42')
        self.assertIn("no error line found; the log's last lines:\n  step one\n  step two", r.stdout)
        self.gh(logs={})
        r = self.run_cmd('fork-ci-why', '42')
        self.assertIn('the job log cannot be read: HTTP 404', r.stdout)

    def test_gh_failing_or_a_wrong_call_is_exit_2(self):
        self.gh(view_fails=True)
        r = self.run_cmd('fork-ci-why', '42')
        self.assertEqual(r.returncode, 2)
        self.assertIn('cannot read the checks of 42 in scuttletoby/t3code: gh: not logged in', r.stderr)
        self.assertEqual(self.run_cmd('fork-ci-why').returncode, 2)
        self.assertEqual(self.run_cmd('fork-ci-why', '42', '--lines', 'x').returncode, 2)
        self.assertEqual(self.run_cmd('fork-ci-why', '--help').returncode, 0)


# fork-clone -----------------------------------------------------------------------------------------------------

INSTALL = '''
if os.environ.get('FAKE_INSTALL_FAIL') or ('--offline' in sys.argv and os.environ.get('FAKE_OFFLINE_FAIL')):
    sys.exit(1)
os.makedirs('node_modules', exist_ok=True)
open('node_modules/.modules.yaml', 'w').close()'''


class Clone(Base):
    def setUp(self):
        super().setUp()
        self.origin = os.path.join(self.tmp, 'origin')
        os.makedirs(self.origin)
        git('init', '-q', '-b', 'main', cwd=self.origin)
        git('config', 'uploadpack.allowFilter', 'true', cwd=self.origin)
        write(os.path.join(self.origin, 'pnpm-lock.yaml'), 'lockfileVersion: 9\n')
        write(os.path.join(self.origin, 'README.md'), 'x\n')
        write(os.path.join(self.origin, '.gitignore'), 'node_modules\n')   # as the fork's own
        git('add', '-A', cwd=self.origin)
        git('commit', '-q', '-m', 'base', cwd=self.origin)
        git('branch', 'feature', cwd=self.origin)
        self.url = f'file://{self.origin}'
        self.work = os.path.join(self.tmp, 'work')
        # vp install: logged; makes node_modules/.modules.yaml as a real install would. FAKE_INSTALL_FAIL fails it,
        # FAKE_OFFLINE_FAIL fails only an offline one.
        self.fake('vp', INSTALL)

    def clone(self, *args, env=None):
        return self.run_cmd('fork-clone', *args, '--repo', self.url, '--into', self.work, env=env)

    def installs(self):
        return [c for c in self.calls('vp') if c[2] == 'install']

    def test_a_new_clone_is_blob_less_installed_once_and_leaves_nothing_half_made(self):
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        dest = os.path.join(self.work, 'a')
        self.assertEqual(git('config', 'remote.origin.partialclonefilter', cwd=dest), 'blob:none')
        self.assertEqual(git('rev-parse', '--abbrev-ref', 'HEAD', cwd=dest), 'main')
        self.assertEqual(self.installs(), [['vp', dest, 'install', '--frozen-lockfile']])
        self.assertFalse(os.path.exists(os.path.join(dest, '.git', 'fork-clone-pending')))
        self.assertFalse(os.path.exists(os.path.join(self.work, '.a.partial')))
        self.assertIn('dependencies: installed', r.stdout)

    def test_a_second_clone_with_the_same_lockfile_installs_offline_from_the_store(self):
        self.clone('a')
        r = self.clone('b')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.installs()[-1][2:], ['install', '--frozen-lockfile', '--offline'])
        self.assertIn('dependencies: offline from the store a uses', r.stdout)
        self.assertFalse(os.path.islink(os.path.join(self.work, 'b', 'node_modules')))

    def test_an_offline_install_that_fails_installs_online(self):
        self.clone('a')
        r = self.clone('b', env={'FAKE_OFFLINE_FAIL': '1'})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[3:] for c in self.installs()[-2:]], [['--frozen-lockfile', '--offline'],
                                                                  ['--frozen-lockfile']])

    def test_run_again_reuses_the_clone_and_installs_nothing(self):
        self.clone('a')
        git('commit', '-q', '--allow-empty', '-m', 'newer', cwd=self.origin)
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('reusing', r.stdout)
        self.assertIn('dependencies: kept (already installed)', r.stdout)
        self.assertEqual(len(self.installs()), 1)
        self.assertEqual(git('log', '-1', '--format=%s', 'origin/main', cwd=os.path.join(self.work, 'a')), 'newer')
        self.assertEqual(git('log', '-1', '--format=%s', 'main', cwd=os.path.join(self.work, 'a')), 'newer',
                         'the checked-out branch is fast-forwarded')
        self.assertIn('newer', r.stdout)

    def test_run_again_leaves_a_branch_with_its_own_commits_and_says_so(self):
        self.clone('a')
        dest = os.path.join(self.work, 'a')
        git('commit', '-q', '--allow-empty', '-m', 'mine', cwd=dest)
        git('commit', '-q', '--allow-empty', '-m', 'newer', cwd=self.origin)
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(git('log', '-1', '--format=%s', 'main', cwd=dest), 'mine')
        self.assertIn('note: main is left as it was, not at origin/main', r.stdout)

    def test_run_again_on_a_branch_with_another_lockfile_installs_again(self):
        git('checkout', '-q', 'feature', cwd=self.origin)
        write(os.path.join(self.origin, 'pnpm-lock.yaml'), 'lockfileVersion: 9\nother: 1\n')
        git('commit', '-q', '-am', 'other lock', cwd=self.origin)
        git('checkout', '-q', 'main', cwd=self.origin)
        self.clone('a', 'main')
        r = self.clone('a', 'feature')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('pnpm-lock.yaml is not the one installed: installing again', r.stdout)
        self.assertIn('dependencies: installed', r.stdout)
        self.assertEqual(len(self.installs()), 2)
        r = self.clone('a', 'feature')
        self.assertIn('dependencies: kept (already installed)', r.stdout)
        self.assertEqual(len(self.installs()), 2)

    def test_a_branch_the_remote_has_is_checked_out_and_a_new_one_is_made_from_the_default_branch(self):
        self.clone('a', 'feature')
        self.assertEqual(git('rev-parse', '--abbrev-ref', 'HEAD', cwd=os.path.join(self.work, 'a')), 'feature')
        r = self.clone('b', 'mine')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('new branch mine from origin/main', r.stdout)
        dest = os.path.join(self.work, 'b')
        self.assertEqual(git('rev-parse', 'mine', cwd=dest), git('rev-parse', 'origin/main', cwd=dest))

    def test_git_ends_a_transfer_that_is_stuck_by_itself(self):
        # #1891: clone and fetch have no time limit of ours, so a server that takes the call and sends nothing must
        # still end it (git's own low-speed limit)
        with socket.create_server(('127.0.0.1', 0)) as server, unittest.mock.patch.object(kitcmds, 'STALL_SECONDS', 1):
            url = f'http://127.0.0.1:{server.getsockname()[1]}/x.git'
            code, _, err = kitcmds._run([kitcmds.GIT, '-c', 'http.proxy=', 'ls-remote', url], timeout=60)
        self.assertNotIn(code, (0, 124, 127), err)
        self.assertIn('too slow', err)

    def test_a_clone_stopped_half_way_is_made_again(self):
        write(os.path.join(self.work, '.a.partial', 'junk'), 'half a clone\n')
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('removing', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.work, '.a.partial')))
        self.assertTrue(os.path.isdir(os.path.join(self.work, 'a', '.git')))

    def test_an_install_stopped_half_way_is_done_again_on_the_next_run(self):
        r = self.clone('a', env={'FAKE_INSTALL_FAIL': '1'})
        self.assertEqual(r.returncode, 1)
        self.assertTrue(os.path.exists(os.path.join(self.work, 'a', '.git', 'fork-clone-pending')))
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('its last install did not finish', r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.work, 'a', '.git', 'fork-clone-pending')))
        self.assertEqual(len(self.installs()), 2)

    def test_a_folder_that_is_something_else_is_left_alone_and_an_empty_one_is_used(self):
        other = write(os.path.join(self.work, 'notes', 'keep.txt'), 'mine\n')
        r = self.clone('notes')
        self.assertEqual(r.returncode, 2)
        self.assertIn('is not a git clone: left alone', r.stderr)
        with open(other) as f:
            self.assertEqual(f.read(), 'mine\n')
        elsewhere = os.path.join(self.work, 'elsewhere')
        os.makedirs(elsewhere)
        git('init', '-q', cwd=elsewhere)
        git('remote', 'add', 'origin', 'https://example.invalid/other/repo.git', cwd=elsewhere)
        r = self.clone('elsewhere')
        self.assertEqual(r.returncode, 2)
        self.assertIn('not file://', r.stderr)
        os.makedirs(os.path.join(self.work, 'empty'))
        self.assertEqual(self.clone('empty').returncode, 0)

    def test_a_linked_node_modules_is_never_installed_into(self):
        self.clone('a')
        dest = os.path.join(self.work, 'b')
        git('clone', '-q', self.url, dest, cwd=self.tmp)
        os.symlink(os.path.join(self.work, 'a', 'node_modules'), os.path.join(dest, 'node_modules'))
        open(os.path.join(dest, '.git', 'fork-clone-pending'), 'w').close()
        r = self.clone('b')
        self.assertEqual(r.returncode, 1)
        self.assertIn('is a link to', r.stderr)
        self.assertEqual(len(self.installs()), 1)

    def test_no_lockfile_no_install_and_no_repository_is_a_wrong_call(self):
        git('rm', '-q', 'pnpm-lock.yaml', cwd=self.origin)
        git('commit', '-q', '-m', 'no lock', cwd=self.origin)
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('dependencies: skipped (no pnpm-lock.yaml)', r.stdout)
        self.assertEqual(self.installs(), [])
        r = self.run_cmd('fork-clone', 'b', '--into', self.work)
        self.assertEqual(r.returncode, 2)
        self.assertIn('no repository', r.stderr)
        self.assertEqual(self.run_cmd('fork-clone', '../x', '--into', self.work).returncode, 2)

    def test_without_vp_it_installs_with_pnpm_else_with_corepack_s_pnpm(self):
        """Which tool installs when vp is not on PATH (the workspace host has only corepack, which Node.js brings)?"""
        self.only_these_tools()
        os.unlink(os.path.join(self.bin, 'vp'))
        self.fake('pnpm', INSTALL)
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls('pnpm'), [['pnpm', os.path.join(self.work, 'a'), 'install', '--frozen-lockfile']])
        os.unlink(os.path.join(self.bin, 'pnpm'))
        self.fake('corepack', 'assert os.environ.get("COREPACK_ENABLE_DOWNLOAD_PROMPT") == "0", "a prompt waits"\n'
                              + INSTALL)
        r = self.clone('b')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[2:] for c in self.calls('corepack')], [['pnpm', 'install', '--frozen-lockfile',
                                                                    '--offline']])
        self.assertIn('dependencies: offline from the store a uses', r.stdout)

    def test_no_installer_on_path_says_what_is_missing_and_the_next_run_installs(self):
        """With none of vp, pnpm or corepack: a clear message (no traceback), and the clone is not counted as
        installed, so the run after the tool is there installs it."""
        self.only_these_tools()
        os.unlink(os.path.join(self.bin, 'vp'))
        r = self.clone('a')
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn('none of vp, pnpm or corepack is on PATH', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        dest = os.path.join(self.work, 'a')
        self.assertTrue(os.path.exists(os.path.join(dest, '.git', 'fork-clone-pending')))
        self.fake('corepack', INSTALL)
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[2:] for c in self.calls('corepack')], [['pnpm', 'install', '--frozen-lockfile']])
        self.assertIn('dependencies: installed', r.stdout)

    def test_a_clone_installed_by_hand_is_installed_again_by_the_tool_there(self):
        """A clone someone installed by hand (`corepack pnpm install`, no record of it): fork-clone installs it
        again (into the same node_modules, never a link) and records it, so the run after keeps it."""
        self.only_these_tools()
        os.unlink(os.path.join(self.bin, 'vp'))
        self.fake('corepack', INSTALL)
        dest = os.path.join(self.work, 'a')
        git('clone', '-q', self.url, dest, cwd=self.tmp)
        os.makedirs(os.path.join(dest, 'node_modules'))
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.calls('corepack')), 1)
        r = self.clone('a')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('dependencies: kept (already installed)', r.stdout)
        self.assertEqual(len(self.calls('corepack')), 1)

    def test_two_runs_for_one_name_do_not_overlap(self):
        os.makedirs(self.work)
        holder = subprocess.Popen([sys.executable, '-c', 'import fcntl, sys, time; f = open(sys.argv[1], "a"); '
                                   'fcntl.flock(f, fcntl.LOCK_EX); print("held", flush=True); time.sleep(60)',
                                   os.path.join(self.work, '.a.lock')], stdout=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (holder.kill(), holder.wait(), holder.stdout.close()))
        self.assertEqual(holder.stdout.readline().strip(), 'held')
        r = self.clone('a')
        self.assertEqual(r.returncode, 2)
        self.assertIn('another fork-clone of a is running', r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.work, 'a')))


# fork-precheck --------------------------------------------------------------------------------------------------

# The fork checks fork-precheck runs: the real scripts and workflow, so the test breaks when CI's steps change shape.
REPO_TOP = os.path.dirname(os.path.dirname(KIT))
FORK_CHECK_FILES = ('.github/workflows/fork-checks.yml', '.github/scripts/fork-schema-check.cjs',
                    '.github/scripts/fork-upstream-files-check.cjs', '.github/scripts/fork-seam-check.cjs',
                    '.github/scripts/fork-test-names-check.cjs',   # the upstream-files check requires it
                    '.github/scripts/fork-follow-config.cjs',      # the seam check requires it
                    '.github/scripts/fork-matrix-budget-check.cjs',
                    '.github/scripts/fork-ci-cache-keys.cjs')      # the matrix budget check requires it
with open(os.path.join(REPO_TOP, FORK_CHECK_FILES[0])) as _f:   # the upstream-files check's list, as CI has it
    UPSTREAM_FILES = next(ln.split(':', 1)[1].strip() for ln in _f if ln.strip().startswith('UPSTREAM_FILES:'))
ORCHESTRATOR = UPSTREAM_FILES.split()[0]   # one file it guards
# A stand-in check script (node): logs its name and words to $FAKE_LOG, then passes.
NODE_LOGGER = ('const fs = require("node:fs"), path = require("node:path");\n'
               'fs.appendFileSync(process.env.FAKE_LOG, JSON.stringify([path.basename(process.argv[1]), '
               'process.cwd(), ...process.argv.slice(2)]) + "\\n");\n')


class Precheck(Base):
    def setUp(self):
        super().setUp()
        node = shutil.which('node')
        self.assertTrue(node, 'the fork checks need node on PATH')
        real = subprocess.run([node, '-p', 'process.execPath'], capture_output=True, text=True).stdout.strip()
        os.symlink(real or node, os.path.join(self.bin, 'node'))
        bare = os.path.join(self.tmp, 'bare.git')
        git('init', '-q', '--bare', '-b', 'main', bare, cwd=self.tmp)
        self.repo = os.path.join(self.tmp, 'repo')
        git('clone', '-q', bare, self.repo, cwd=self.tmp)
        for f, text in {'src/a.ts': 'a\n', 'src/a.test.ts': 't\n', 'src/b.ts': 'b\n', 'tools/x.py': 'x\n',
                        'tools/x.test.py': 'print("x ok")\n', 'gone.ts': 'g\n', 'README.md': 'r\n',
                        'package.json': json.dumps({'devDependencies': {'vite-plus': '1'}}),   # a vp project
                        **{f: 'up\n' for f in UPSTREAM_FILES.split()},
                        '.github/fork-seams.json': json.dumps({'files': {}, 'forkFiles': ['src/', 'tools/', 'gone.ts']})
                        }.items():
            write(os.path.join(self.repo, f), text)
        for f in FORK_CHECK_FILES:
            shutil.copy(os.path.join(REPO_TOP, f), os.path.join(os.makedirs(os.path.join(self.repo, os.path.dirname(f)),
                                                                             exist_ok=True) or self.repo, f))
        git('add', '-A', cwd=self.repo)
        git('commit', '-q', '-m', 'base', cwd=self.repo)
        git('push', '-q', 'origin', 'main', cwd=self.repo)
        git('remote', 'set-head', 'origin', 'main', cwd=self.repo)
        git('checkout', '-q', '-b', 'change', cwd=self.repo)
        write(os.path.join(self.repo, 'src/a.ts'), 'a2\n')           # committed on the branch
        git('rm', '-q', 'gone.ts', cwd=self.repo)                    # deleted: never passed
        git('commit', '-q', '-am', 'change', cwd=self.repo)
        write(os.path.join(self.repo, 'tools/x.test.py'), 'print("x ok 2")\n')   # unstaged
        write(os.path.join(self.repo, 'new notes.md'), 'n\n')                    # new, with a space
        # vp: logged; FAKE_LINT_FAIL fails lint. t3-capacity (made per test): FAKE_CAPACITY exit code.
        self.fake('vp', 'sys.exit(1 if sys.argv[1] == "lint" and os.environ.get("FAKE_LINT_FAIL") else 0)')

    def capacity(self):
        self.fake('t3-capacity', 'code = int(os.environ.get("FAKE_CAPACITY", "0"))\n'
                                 'print("available=9000MB"); print("OK" if code == 0 else "NOT OK: busy"); '
                                 'sys.exit(code)')

    def precheck(self, *args, env=None, machine=fx.NO_MACHINE):
        return self.run_cmd('fork-precheck', *args, cwd=os.path.join(self.repo, 'src'), env=env, machine=machine)

    def words(self, name):
        """Each call's words, without the flags that write vitest's report to the run folder (#2387: the test of
        the run folder checks them)."""
        return [[w for w in c[2:] if not (w in ('--reporter=default', '--reporter=json')
                                          or w.startswith('--outputFile.json='))] for c in self.calls(name)]

    def test_fmt_and_lint_get_the_changed_files_and_the_touched_tests_run_after_the_capacity_check(self):
        self.capacity()
        r = self.precheck()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        changed = ['src/a.ts', 'tools/x.test.py', 'new notes.md']
        self.assertEqual(self.words('vp'), [['fmt', '--no-error-on-unmatched-pattern', *changed],
                                            ['lint', '--no-error-on-unmatched-pattern', *changed],
                                            ['test', 'run', 'src/a.test.ts']])
        self.assertTrue(all(c[1] == self.repo for c in self.calls('vp')), 'run from the checkout\'s top')
        self.assertIn('x ok 2', r.stdout, 'the touched Python test ran')
        self.assertIn('capacity check: OK', r.stdout)
        self.assertIn('OK: fmt, lint, fork checks and 2 test file(s)', r.stdout)
        self.assertIn('note: uncommitted changes are not in the fork checks', r.stdout)
        self.assertNotIn('FAILED', r.stdout + r.stderr)
        self.assertNotIn('No database schema changes', r.stdout + r.stderr, 'a passing check prints nothing')

    def test_catalog_inputs_include_removals_and_push_rechecks_after_an_interruption(self):
        source = 'apps/mobile-nitro/src/screen.tsx'
        catalog = 'apps/web/src/i18n/translations/en.json'
        git('add', '-A', cwd=self.repo)
        self.commit(
            {
                'scripts/i18n-check.ts': 'console.log("checked catalogs");\n'
                'if (process.env.FAKE_STOP) process.kill(process.pid, "SIGTERM");\n',
                source: 'old',
                catalog: '{}',
            }
        )
        # The generator excludes tests and does not read server code or docs.
        self.commit(
            {
                'apps/web/src/screen.test.tsx': 'test',
                'apps/server/src/api.ts': 'server',
                'fork-kit/demo/README.md': 'docs',
            }
        )
        r = self.precheck('--base', 'HEAD~', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn('checked catalogs', r.stdout)
        git('rm', '-q', source, cwd=self.repo)
        git('commit', '-qm', 'remove screen', cwd=self.repo)
        for env, expected in (({'FAKE_STOP': '1'}, 1), ({}, 0)):
            r = self.precheck('--push', '--base', 'HEAD~', '--no-fork-checks', env=env)
            self.assertEqual(r.returncode, expected, r.stdout + r.stderr)
            self.assertEqual(r.stdout.count('checked catalogs'), 1)
            if expected:
                self.assertIn('vp run i18n:generate', r.stdout + r.stderr)
                self.assertIn('rerun only what failed', r.stdout)
        self.assertEqual(len(self.calls('vp')), 3, 'a deletion alone must never format or lint the entire tree')
        write(os.path.join(self.repo, catalog), '{"new":1}')
        r = self.precheck('--base', 'HEAD', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count('checked catalogs'), 1)

    def test_settings_schema_adds_both_contract_checks_once(self):
        report, docs = 'apps/server/src/golive/forkReport.test.ts', 'packages/shared/src/forkDocs.test.ts'
        git('add', '-A', cwd=self.repo)
        self.commit({report: 'report', docs: 'docs'})
        for name in ('forkSettings', 'settings', 'forkDefaults'):
            schema = f'packages/contracts/src/{name}.ts'
            self.commit({schema: 'schema', **({report: 'changed'} if name == 'settings' else {})})
            r = self.precheck('--base', 'HEAD~', '--no-fork-checks')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertCountEqual(self.words('vp')[-1], ['test', 'run', report, docs])

    def test_kit_change_runs_only_its_whole_suite_and_rename_rechecks_both_kits(self):
        self.capacity()
        git('add', '-A', cwd=self.repo)
        cmd = 'fork-kit/one/bin/tool'
        gone = 'fork-kit/one/tests/old.test.py'
        self.commit(
            {
                cmd: 'tool',
                gone: 'raise AssertionError()',
                'fork-kit/one/tests/a.test.py': 'print("one a")',
                'fork-kit/one/tests/b.test.sh': 'echo "one b"',
                'fork-kit/one/tests/skipped.test.rb': 'raise',
                'fork-kit/two/tests/c.test.py': 'print("two c")',
                'fork-kit/other/tests/d.test.py': 'raise AssertionError()',
            }
        )
        git('rm', '-q', gone, cwd=self.repo)
        r = self.precheck('--base', 'HEAD', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('one a', r.stdout)
        self.assertIn('one b', r.stdout)
        self.assertNotIn('two c', r.stdout)
        self.assertIn('skipped.test.rb: no runner', r.stdout)
        git('commit', '-qm', 'remove test', cwd=self.repo)
        git('mv', cmd, 'fork-kit/two/tool', cwd=self.repo)
        write(os.path.join(self.repo, 'fork-kit/two/tests/new.test.py'), 'print("two new")')
        for _ in range(2):
            r = self.precheck('--base', 'HEAD', '--no-fork-checks')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            for message in ('one a', 'one b', 'two c', 'two new'):
                self.assertEqual(r.stdout.count(message), 1, r.stdout)
        git('add', '-A', cwd=self.repo)
        git('commit', '-qm', 'move tool', cwd=self.repo)
        write(os.path.join(self.repo, 'fork-kit/empty/lib/code.py'), 'code')
        write(os.path.join(self.repo, 'fork-kit/other/README.md'), 'docs')
        r = self.precheck('--base', 'HEAD', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('no test file', r.stdout)
        self.assertEqual(len(self.calls('t3-capacity')), 3)

    def test_a_failure_keeps_the_run_folder_and_prints_what_reruns_only_the_failed(self):
        """#2387: fix in place and rerun only what failed. The run folder is kept with rerun.sh (vitest's report
        narrows its run to the failed files; a failed fork check reruns the base's script copied there); a run
        where nothing failed leaves no folder."""
        self.capacity()
        self.commit({'src/b.test.ts': 't\n'})
        write(os.path.join(self.repo, 'src/b.ts'), 'b2\n')
        self.fake('vp', 'if sys.argv[1:3] == ["test", "run"] and os.environ.get("FAKE_TEST_FAIL"):\n'
                        '    out = [a.split("=", 1)[1] for a in sys.argv if a.startswith("--outputFile.json=")][0]\n'
                        '    json.dump({"testResults": [{"name": os.path.join(os.getcwd(), f), "status": s} for f, s in '
                        '(("src/a.test.ts", "failed"), ("src/b.test.ts", "passed"))]}, open(out, "w"))\n'
                        '    sys.exit(1)')
        write(os.path.join(self.repo, '.github/fork-seams.json'), json.dumps({'files': {}, 'forkFiles': []}))
        git('commit', '-q', '-am', 'a seam the check refuses', cwd=self.repo)
        runs = os.path.join(self.tmp, '.local/state/fork-precheck/runs')
        r = self.precheck(env={'FAKE_TEST_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.calls('vp')[-1][2:8], ['test', 'run', 'src/a.test.ts', 'src/b.test.ts',   # both ran
                                                     '--reporter=default', '--reporter=json'])
        kept = os.listdir(runs)
        self.assertEqual(len(kept), 1)
        folder = os.path.join(runs, kept[0])
        self.assertIn(f'kept the run folder {folder}', r.stdout)
        with open(os.path.join(folder, 'rerun.sh')) as f:
            lines = f.read().splitlines()[4:]
        self.assertEqual(len(lines), 2, lines)
        seam, test = lines
        self.assertIn(os.path.join(folder, 'fork-checks', '.github/scripts/fork-seam-check.cjs'), seam)
        self.assertTrue(test.endswith('vp test run src/a.test.ts'), test)    # only the failed file
        for line in lines:
            self.assertIn(f'  {line}', r.stdout)
        self.assertTrue(any(n.endswith('-seam-check.log') for n in os.listdir(folder)))
        code = subprocess.run(['sh', '-c', seam], cwd=self.repo, env=self.env, capture_output=True).returncode
        self.assertNotEqual(code, 0, 'the kept command reruns the failed check')
        git('reset', '-q', '--hard', 'HEAD~1', cwd=self.repo)
        r = self.precheck()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.listdir(runs), kept, 'a run where nothing failed leaves no folder')
        self.assertNotIn('kept the run folder', r.stdout)

    def test_capacity_not_ok_runs_fmt_and_lint_and_no_test(self):
        self.capacity()
        r = self.precheck(env={'FAKE_CAPACITY': '1'})
        self.assertEqual(r.returncode, 3)
        self.assertIn('capacity check: NOT OK: busy: the 2 test file(s) did not run', r.stdout)
        self.assertEqual([w[0] for w in self.words('vp')], ['fmt', 'lint'])
        self.assertNotIn('x ok', r.stdout)

    def test_a_capacity_check_that_cannot_take_the_call_is_exit_2_never_the_retry_code(self):
        # the shell t3-capacity takes only [MB]: --kind is "not a number", exit 2
        self.fake('t3-capacity', 'print("NOT OK: \'--kind\' is not a number of MB", file=sys.stderr); sys.exit(2)')
        r = self.precheck('--kind', 'agent-writer')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('capacity check failed (exit 2)', r.stderr)
        self.assertIn('does not take --kind', r.stderr)
        self.assertNotIn('again later', r.stdout + r.stderr)
        self.assertNotIn('x ok', r.stdout)

    def test_capacity_not_ok_after_a_lint_failure_is_exit_1(self):
        self.capacity()
        r = self.precheck(env={'FAKE_CAPACITY': '1', 'FAKE_LINT_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('FAILED: lint (exit 1)', r.stdout)
        self.assertIn('the 2 test file(s) did not run', r.stdout)

    def test_a_source_file_s_test_in_a_tests_folder_above_it_runs(self):
        self.commit({'tools/lib/pkg/y.py': 'y\n', 'tools/tests/y.test.py': 'print("y ok")\n'})
        write(os.path.join(self.repo, 'tools/lib/pkg/y.py'), 'y2\n')
        r = self.precheck('--base', 'HEAD', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('y ok', r.stdout)

    def test_a_source_file_s_test_in_the_tests_folder_beside_it_runs(self):
        self.commit({'tools/common/w.py': 'w\n', 'tools/common/tests/w.test.py': 'print("w ok")\n'})
        write(os.path.join(self.repo, 'tools/common/w.py'), 'w2\n')
        r = self.precheck('--base', 'HEAD', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('w ok', r.stdout)

    def test_a_capacity_check_that_cannot_answer_after_a_lint_failure_is_exit_1(self):
        self.fake('t3-capacity', 'print("NOT OK: \'--kind\' is not a number of MB", file=sys.stderr); sys.exit(2)')
        r = self.precheck('--kind', 'agent-writer', env={'FAKE_LINT_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('capacity check failed (exit 2)', r.stderr)
        self.assertIn('FAILED: lint (exit 1)', r.stdout)

    def test_the_default_base_is_fetched_first_and_its_commit_named(self):
        old = git('rev-parse', 'origin/main', cwd=self.repo)
        self.on_main(lambda: self.commit({'tools/z.py': 'z\n'}, 'later on main'))
        new = git('rev-parse', 'origin/main', cwd=self.repo)
        git('update-ref', 'refs/remotes/origin/main', old, cwd=self.repo)      # as last fetched long ago
        r = self.precheck('--no-tests', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git('rev-parse', 'origin/main', cwd=self.repo), new)
        self.assertIn(f'base origin/main: {new[:7]}', r.stdout)
        git('remote', 'set-url', 'origin', os.path.join(self.tmp, 'gone.git'), cwd=self.repo)
        r = self.precheck('--no-tests', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('note: cannot fetch origin/main', r.stdout)
        self.assertRegex(r.stdout, rf'base origin/main: {new[:7]}.* ago')

    def test_no_capacity_check_on_the_machine_runs_the_tests_with_a_note(self):
        r = self.precheck()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('note: no t3-capacity on this machine', r.stdout)
        self.assertIn(['test', 'run', 'src/a.test.ts'], self.words('vp'))

    def test_where_test_runs_are_heavy_jobs_the_touched_tests_run_through_heavy(self):
        """#1538: the machine file's ruleGuard.testJobs is on, so each test runs as `heavy --kind test --mb N --`;
        where heavy runs no jobs (none on PATH, or a Mac's, which only answers facts: #3444) they run without it."""
        machine = fx.machine_file(self.tmp, {'ruleGuard': {'testJobs': True, 'testMb': 1024}})
        self.only_these_tools()
        for facts_only in (False, True):
            if facts_only:
                self.fake('heavy', 'sys.exit(1)')
            r = self.precheck('--no-fork-checks', machine=machine)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('ruleGuard.testJobs cannot be on here', r.stdout)
            self.assertIn('x ok 2', r.stdout)
        os.unlink(self.log)
        self.fake('heavy', RUNS_JOBS)
        r = self.precheck('--no-fork-checks', machine=machine)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        jobs = [j for j in self.words('heavy') if j[:1] != ['reservation']]
        self.assertEqual([j[:5] for j in jobs], [['--kind', 'test', '--mb', '1024', '--']] * 2)
        self.assertEqual(sorted(j[5:][-1] for j in jobs), ['src/a.test.ts', 'tools/x.test.py'])
        self.assertIn(['test', 'run', 'src/a.test.ts'], self.words('vp'))
        self.assertIn('x ok 2', r.stdout)

    def test_where_type_checks_are_heavy_jobs_the_lint_runs_through_heavy(self):
        """ruleGuard.typecheckJobs: vp lint type checks (typeAware; 12-18 a plain-heavy tsgo grew to 12 GB), so it runs
        as a lint of named files (config.LINT_FILES, #2840); where no heavy runs jobs, as it is (#3444)."""
        machine = fx.machine_file(self.tmp, {'ruleGuard': {'typecheckJobs': True}})
        self.only_these_tools()
        r = self.precheck('--no-fork-checks', '--no-tests', machine=machine)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('ruleGuard.typecheckJobs cannot be on here', r.stdout)
        self.assertTrue([w for w in self.words('vp') if w[:1] == ['lint']])
        self.fake('heavy', RUNS_JOBS)
        r = self.precheck('--no-fork-checks', '--no-tests', machine=machine)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([j[:5] for j in self.words('heavy') if j[:1] != ['reservation']], [['--kind', 'typecheck.files', '--mb', '1536', '--']])
        self.assertTrue([w for w in self.words('vp') if w[:1] == ['lint']])

    def test_a_lint_failure_still_runs_the_tests_and_fails_at_the_end(self):
        r = self.precheck(env={'FAKE_LINT_FAIL': '1'})
        self.assertEqual(r.returncode, 1)
        self.assertIn('FAILED: lint (exit 1)', r.stdout)
        self.assertIn('x ok 2', r.stdout)

    def test_no_tests_and_another_base(self):
        r = self.precheck('--no-tests', '--base', 'HEAD')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([w[-1] for w in self.words('vp')], ['new notes.md', 'new notes.md'],
                         'against HEAD: only the uncommitted files')

    def commit(self, files, msg='more'):
        for f, text in files.items():
            write(os.path.join(self.repo, f), text)
        git('add', '-A', '--', *files, cwd=self.repo)
        git('commit', '-q', '-m', msg, cwd=self.repo)

    def on_main(self, change):
        """Commits change(files) on main (pushed: origin/main moves past the merge-base) and comes back."""
        git('checkout', '-q', 'main', cwd=self.repo)
        change()
        git('push', '-q', 'origin', 'main', cwd=self.repo)
        git('checkout', '-q', 'change', cwd=self.repo)
        git('fetch', '-q', 'origin', cwd=self.repo)

    def test_each_fork_check_a_change_breaks_fails_with_its_message(self):
        cases = {
            'schema': ({'apps/server/src/persistence/Migrations/099_Fork.ts': 'm\n'},
                       'Fork changes must not change the database schema'),
            'upstream-files': ({ORCHESTRATOR: 'o2\n'},
                               f'- {ORCHESTRATOR}: this branch changes it'),
            'seam': ({'README.md': 'r2\n'}, 'README.md: upstream file with 1 fork line but no entry'),
        }
        for name, (files, message) in cases.items():
            with self.subTest(name):
                git('reset', '-q', '--hard', 'change', cwd=self.repo)
                git('checkout', '-q', '-B', f'break-{name}', 'change', cwd=self.repo)
                self.commit(files)
                r = self.precheck('--no-tests')
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f'fork-precheck: {name} check FAILED (exit 1):', r.stderr)
                self.assertIn(message, r.stderr)
                self.assertIn(f'FAILED: {name} check (exit 1)', r.stdout)
                for other in set(cases) - {name}:
                    if not (name == 'upstream-files' and other == 'seam'):   # that file is an upstream file too
                        self.assertNotIn(f'{other} check FAILED', r.stderr)
                git('checkout', '-q', 'change', cwd=self.repo)

    def test_the_fork_checks_get_ci_s_words_and_the_default_branch_s_scripts(self):
        def stand_ins():
            for f in FORK_CHECK_FILES[1:]:
                write(os.path.join(self.repo, f), NODE_LOGGER)
            git('commit', '-q', '-am', 'stand-in checks', cwd=self.repo)
        mb = git('rev-parse', 'HEAD~1', cwd=self.repo)
        self.on_main(stand_ins)
        r = self.precheck('--no-tests')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head, main = git('rev-parse', 'HEAD', cwd=self.repo), git('rev-parse', 'origin/main', cwd=self.repo)
        self.assertEqual([c[2:] for c in self.calls() if c[0].endswith('.cjs')], [
            ['--config-ref', main, mb, head], ['--config-ref', main, mb, head, UPSTREAM_FILES],
            ['--config-ref', main, '--approvals-ref', main, mb, head],
            [mb, head]])
        self.assertEqual([c[0] for c in self.calls() if c[0].endswith('.cjs')],
                         ['fork-schema-check.cjs', 'fork-upstream-files-check.cjs', 'fork-seam-check.cjs',
                          'fork-matrix-budget-check.cjs'])
        self.assertTrue(all(c[1] == self.repo for c in self.calls() if c[0].endswith('.cjs')))

    def test_a_slow_fork_check_is_never_silent_and_never_cut_off(self):
        # #1892: no time limit (#1891), so a check that hangs must say so: named at its start, still running every
        # `every` seconds, a warning once past `stuck`; it still ends with its own exit code and output
        out, err = io.StringIO(), io.StringIO()
        cmd = [sys.executable, '-c', 'import sys, time; time.sleep(1.2); print("done"); sys.exit(3)']
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code, stdout, _ = kitcmds._run_check('fork-precheck', 'seam', cmd, self.repo, every=0.3, stuck=0.5)
        self.assertEqual((code, stdout), (3, 'done\n'))
        self.assertIn('fork-precheck: running the seam check', out.getvalue())
        self.assertIn('the seam check is still running', out.getvalue())
        self.assertEqual(err.getvalue().count('it may be stuck'), 1, err.getvalue())

    def test_a_missing_check_script_or_workflow_fails_never_passes(self):
        self.on_main(lambda: git('rm', '-q', '.github/scripts/fork-seam-check.cjs', cwd=self.repo) or
                     git('commit', '-q', '-m', 'no seam check', cwd=self.repo))
        r = self.precheck('--no-tests')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('.github/scripts/fork-seam-check.cjs is not in origin/main: the seam check cannot run', r.stderr)
        self.assertIn('FAILED: fork checks (not runnable)', r.stdout)
        self.assertNotIn('OK:', r.stdout)
        self.on_main(lambda: git('rm', '-q', FORK_CHECK_FILES[0], cwd=self.repo) or
                     git('commit', '-q', '-m', 'no workflow', cwd=self.repo))
        r = self.precheck('--no-tests')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('.github/workflows/fork-checks.yml is not in origin/main', r.stderr)
        r = self.precheck('--no-tests', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('OK: fmt, lint', r.stdout)
        self.assertNotIn('fork checks', r.stdout)
        # a base with no fork check at all (a project that only uses the fork's CI): a note, never a failure
        self.on_main(lambda: git('rm', '-q', '-r', '.github/scripts', cwd=self.repo) or
                     git('commit', '-q', '-m', 'no fork checks', cwd=self.repo))
        r = self.precheck('--no-tests')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('no fork checks in this project (.github/workflows/fork-checks.yml is not in origin/main): '
                      'skipped', r.stdout)
        self.assertIn('OK: fmt, lint\n', r.stdout)

    # --push: the step before every push (docs/fork/agent-rules.md) -------------------------------------------

    def test_push_checks_only_the_pushed_commits_and_never_writes_or_tests(self):
        self.capacity()
        self.fake('vp', 'sys.exit(1 if os.environ.get("FAKE_FMT_FAIL") and "--check" in sys.argv else 0)')
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.words('vp'), [['fmt', '--check', '--no-error-on-unmatched-pattern', 'src/a.ts'],
                                            ['lint', '--no-error-on-unmatched-pattern', 'src/a.ts']],
                         'only the committed change (unstaged and new files are not pushed); fmt only checks')
        self.assertEqual(self.calls('t3-capacity'), [], 'no test, so no capacity check')
        self.assertNotIn('x ok', r.stdout)
        self.assertIn('OK: fmt check, lint, fork checks', r.stdout)
        self.assertIn('note: uncommitted changes to other files are not in the push', r.stdout)
        r = self.precheck('--push', env={'FAKE_FMT_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('FAILED: fmt check (exit 1)', r.stdout)

    def test_push_fetches_the_base_first_so_a_stale_main_is_not_the_base(self):
        def stand_ins():
            for f in FORK_CHECK_FILES[1:]:
                write(os.path.join(self.repo, f), NODE_LOGGER)
            git('commit', '-q', '-am', 'stand-in checks', cwd=self.repo)
            git('push', '-q', 'origin', 'main', cwd=self.repo)
        git('checkout', '-q', 'main', cwd=self.repo)
        stand_ins()
        git('checkout', '-q', 'change', cwd=self.repo)
        main = git('rev-parse', 'main', cwd=self.repo)
        git('update-ref', 'refs/remotes/origin/main', 'main~1', cwd=self.repo)   # last fetched before main moved
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git('rev-parse', 'origin/main', cwd=self.repo), main)
        self.assertIn(['--config-ref', main], [c[2:4] for c in self.calls('fork-seam-check.cjs')],
                      'the seam check reads the remote main\'s config, as CI does')

    def test_the_lists_are_the_ones_ci_applies_to_this_branch_s_pull_request(self):
        """#2203: the owner's pull request (or an owner's App bot's) skips fork-checks.yml's checks, and Fork tests full
        judges it once merged by its tip's lists, so a new seam entry with its line passes; anyone else's, or a pull
        request whose author or pusher cannot be told, or one in another repository (no night run there either), is
        judged by the base's lists. The rule is the workflow's job if: and light-lane step, as REF has them."""
        up = os.path.join(self.tmp, 'up.git')
        git('init', '-q', '--bare', '-b', 'main', up, cwd=self.tmp)
        git('push', '-q', up, 'main', cwd=self.repo)
        follow = {'version': 1, 'upstream': 'up/stream', 'seriesBranch': 'main', 'channel': 'nightly'}
        with open(os.path.join(REPO_TOP, kitcmds.WORKFLOW_EXPR)) as f:
            expr = f.read()
        light = {}
        for f in (kitcmds.LIGHT_LANE_SCRIPT, '.github/fork-light-lane.json'):   # REF's light lane, as the fork's
            with open(os.path.join(REPO_TOP, f)) as fh:
                light[f] = fh.read()
        bot_id = json.loads(light['.github/fork-light-lane.json'])['bot_ids'][0]
        self.on_main(lambda: self.commit({'.github/fork-follow.json': json.dumps(follow), kitcmds.WORKFLOW_EXPR: expr,
                                          **light}))
        for real, url in ((git('remote', 'get-url', 'origin', cwd=self.repo), 'https://github.com/o/r.git'),
                          (up, 'https://github.com/up/stream.git')):
            git('config', '-f', self.env['GIT_CONFIG_GLOBAL'], f'url.{real}.insteadOf', url, cwd=self.tmp)
        git('remote', 'set-url', 'origin', 'https://github.com/o/r.git', cwd=self.repo)
        git('checkout', '-q', '-f', '-B', 'seam', 'origin/main', cwd=self.repo)
        self.commit({'README.md': 'r\nfork line\n', '.github/fork-seams.json': json.dumps(
            {'files': {'README.md': {'why': 'test', 'added': ['fork line']}}, 'forkFiles': ['src/', 'tools/']})})
        ids = {'o': 1, 'o-fix-agents[bot]': bot_id, 'someone': 5}
        self.fake('gh', 'p = sys.argv[2]\n'
                        'if os.environ.get("FAKE_GH_FAIL"): sys.exit(1)\n'
                        f'ids = {ids!r}\n'
                        'print(os.environ.get("FAKE_PULLS", "[]") if p.startswith("repos/o/r/pulls?") else json.dumps('
                        '{"login": os.environ["FAKE_LOGIN"], "id": ids[os.environ["FAKE_LOGIN"]]} if p == "user" else '
                        '{"id": int(os.environ.get("FAKE_ID", 1455037189)), "full_name": "o/r", '
                        '"owner": {"login": "o", "id": 1}}))')
        repo = {'id': 1455037189, 'full_name': 'o/r', 'owner': {'login': 'o', 'id': 1}}
        bot_pr = json.dumps([{'number': 7, 'user': {'login': 'o-fix-agents[bot]', 'id': bot_id},
                              'author_association': 'NONE', 'base': {'repo': repo}, 'head': {'repo': {'full_name': 'o/r'}}}])
        for env, skips in (({'FAKE_LOGIN': 'o'}, True),
                           ({'FAKE_PULLS': bot_pr, 'FAKE_LOGIN': 'o-fix-agents[bot]'}, True),
                           ({'FAKE_PULLS': bot_pr, 'FAKE_LOGIN': 'someone'}, False),   # someone else pushes to it
                           ({'FAKE_LOGIN': 'someone'}, False), ({'FAKE_GH_FAIL': '1'}, False),
                           ({'FAKE_LOGIN': 'o', 'FAKE_ID': '1'}, False)):   # another repository: no night run
            with self.subTest(**env):
                r = self.precheck('--push', env=env)
                self.assertEqual(r.returncode, 0 if skips else 1, r.stdout + r.stderr)
                self.assertEqual('the lists at HEAD' in r.stdout, skips, r.stdout)
                self.assertEqual('upstream file with 1 fork line but no entry' in r.stderr, not skips, r.stderr)

    def test_every_node_check_step_of_the_workflow_runs_with_no_second_list(self):
        def extra_step():
            wf = os.path.join(self.repo, FORK_CHECK_FILES[0])
            with open(wf) as f:
                text = f.read()
            step = ('\n      - name: One more check\n'
                    '        env:\n          HEAD_SHA: ${{ github.event.pull_request.head.sha }}\n'
                    '        run: node .github/scripts/fork-extra-check.cjs "$HEAD_SHA"\n')
            self.assertIn('\n\n  outside_pr:', text)
            write(wf, text.replace('\n\n  outside_pr:', step + '\n  outside_pr:', 1))
            write(os.path.join(self.repo, '.github/scripts/fork-extra-check.cjs'),
                  'console.error("extra says no to " + process.argv[2]); process.exit(1);\n')
            git('add', '-A', cwd=self.repo)
            git('commit', '-q', '-m', 'one more check', cwd=self.repo)
        self.on_main(extra_step)
        r = self.precheck('--no-tests')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('fork-precheck: extra check FAILED (exit 1):', r.stderr)
        self.assertIn('extra says no to ' + git('rev-parse', 'HEAD', cwd=self.repo), r.stderr)
        self.assertIn('FAILED: extra check (exit 1)', r.stdout)

    def test_push_fails_when_a_checked_file_differs_from_the_commit(self):
        # an unformatted commit with the formatted file on disk (plain fork-precheck's vp fmt, or --no-verify):
        # fmt and lint read the disk, so they would pass while the push sends the unformatted commit
        self.fake('vp', 'sys.exit(0)')
        write(os.path.join(self.repo, 'src/a.ts'), 'a2 formatted\n')
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('1 checked file(s) differ from the commit (src/a.ts)', r.stderr)
        self.assertIn('FAILED: uncommitted changes to 1 checked file(s)', r.stdout)
        self.assertNotIn('note: uncommitted changes to other files', r.stdout)
        git('add', 'src/a.ts', cwd=self.repo)     # staged is not committed either
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        git('commit', '-q', '-m', 'formatted', cwd=self.repo)
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_without_vp_on_path_the_checkout_s_own_vp_runs_else_it_says_how_to_get_it(self):
        """Where does vp come from when it is not on PATH (the workspace host)? The checkout's node_modules/.bin/vp, which its
        install puts there; with none, fmt and lint fail with what to run, not a bare `vp: not found`."""
        self.only_these_tools()
        os.unlink(os.path.join(self.bin, 'vp'))
        self.fake('corepack')
        r = self.precheck('--no-tests', '--no-fork-checks')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('vp is not on PATH and not installed in', r.stderr)
        self.assertIn('run `corepack pnpm install` there', r.stderr)
        self.assertIn('FAILED: fmt and lint (no vp)', r.stdout)
        write(os.path.join(self.repo, 'node_modules', '.bin', 'vp'), f'#!{sys.executable}\n{LOGGER}', 0o755)
        r = self.precheck('--no-tests', '--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([w[0] for w in self.words('vp')], ['fmt', 'lint'])
        self.assertTrue(all(c[1] == self.repo for c in self.calls('vp')))

    def test_fmt_and_lint_run_with_the_vp_of_the_check_script_ci_runs(self):
        """#2175: CI runs package.json's `check` script (`effect-tsgo vp check` in the fork: only that Oxlint knows the
        lint config's plugin). fmt and lint run with the words before its `vp check`, the first one from the
        checkout's node_modules/.bin; tests keep vp. Not installed, or a launcher it cannot run: fails, never plain vp."""
        self.capacity()
        pkg = os.path.join(self.repo, 'package.json')
        write(pkg, json.dumps({'devDependencies': {'vite-plus': '1'},
                               'scripts': {'check': 'vp run typecheck && effect-tsgo vp check'}}))
        r = self.precheck('--no-fork-checks')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("effect-tsgo (package.json's check script runs `effect-tsgo vp check`) is not installed", r.stderr)
        self.assertIn("FAILED: fmt and lint (package.json's check script)", r.stdout)
        write(os.path.join(self.repo, 'node_modules', '.bin', 'effect-tsgo'), f'#!{sys.executable}\n{LOGGER}'
              'sys.exit(1 if sys.argv[2] == "lint" and os.environ.get("FAKE_LINT_FAIL") else 0)', 0o755)
        r = self.precheck('--no-fork-checks')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([w[:2] for w in self.words('effect-tsgo')], [['vp', 'fmt'], ['vp', 'lint']])
        self.assertTrue(all(c[1] == self.repo for c in self.calls('effect-tsgo')), 'run from the checkout\'s top')
        self.assertEqual({tuple(w[:2]) for w in self.words('vp')}, {('test', 'run')},
                         'tests keep vp; fmt and lint never plain vp')
        r = self.precheck('--push', '--no-fork-checks', env={'FAKE_LINT_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('FAILED: lint (exit 1)', r.stdout)
        write(pkg, json.dumps({'devDependencies': {'vite-plus': '1'}, 'scripts': {'check': 'X=1 vp check'}}))
        r = self.precheck('--no-tests', '--no-fork-checks')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('runs only plain words before `vp check`', r.stderr)
        for script, launcher in (('a#b && effect-tsgo vp check # c', ['effect-tsgo']), ('x\neffect-tsgo vp check', ['effect-tsgo']),
                                 ('x # effect-tsgo vp check', []), ('vp check', [])):
            write(pkg, json.dumps({'scripts': {'check': script}}))
            self.assertEqual(kitcmds.check_launcher(self.repo), (launcher, None), script)
        write(pkg, json.dumps({'scripts': 'check'}))
        self.assertEqual(kitcmds.check_launcher(self.repo), ([], None), 'odd scripts: plain vp, never a traceback')

    def test_a_project_that_is_not_a_vp_project_runs_its_own_commands_else_notes_there_are_none(self):
        """An npm project (no vite-plus, no vp anywhere): no index, an old index without precheck, or an empty list
        runs no vp and fails nothing; its precheck commands run from the top, once, and their failure fails. Run
        again: the same. A malformed key fails, the other steps still run."""
        self.only_these_tools()
        os.unlink(os.path.join(self.bin, 'vp'))
        self.capacity()
        write(os.path.join(self.repo, 'package.json'), json.dumps({'scripts': {'test': 'x'}}))
        index = os.path.join(self.repo, '.t3code', 'project.json')
        old = {'version': 1, 'repository': 'o/p', 'forkCi': {'repo': 'o/f', 'tag': 'ci/v1', 'sha': 'a' * 40}}
        for name, text in (('no index', None), ('old index', json.dumps(old)),
                           ('empty', json.dumps({**old, 'precheck': {'lint': [], 'test': []}}))):
            with self.subTest(name):
                if text:
                    write(index, text)
                r = self.precheck('--no-fork-checks')
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn('note: no lint command configured', r.stdout)
                self.assertIn('note: no test command configured', r.stdout)
                self.assertIn('x ok 2', r.stdout, 'a touched Python test still runs')
                self.assertNotIn('FAILED', r.stdout + r.stderr)
                if name != 'empty':
                    self.assertIn('1 touched test file(s) not run (src/a.test.ts)', r.stdout)
        self.fake('npm', 'sys.exit(1 if sys.argv[1:] == ["test"] and os.environ.get("FAKE_TEST_FAIL") else 0)')
        write(index, json.dumps({**old, 'precheck': {'lint': [['npm', 'run', 'lint'], ['npm', 'exec', 'tsc']],
                                                      'test': [['npm', 'test']]}}))
        for _ in range(2):
            r = self.precheck('--no-fork-checks')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('OK: lint (2 project command(s)) and 2 test command(s)', r.stdout)
        self.assertEqual(self.words('npm')[-3:], [['run', 'lint'], ['exec', 'tsc'], ['test']])
        self.assertTrue(all(c[1] == self.repo for c in self.calls('npm')), 'run from the checkout\'s top')
        self.assertEqual(self.calls('vp'), [])
        r = self.precheck('--no-fork-checks', env={'FAKE_TEST_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('npm test (exit 1)', r.stdout)
        for bad in ({'lint': 'npm run lint'}, {'lint': [[]]}, {'fmt': [['x']]}, []):
            with self.subTest(bad):
                write(index, json.dumps({**old, 'precheck': bad}))
                r = self.precheck('--no-fork-checks', '--no-tests')
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn('FAILED: project config (.t3code/project.json)', r.stdout)
                self.assertIn('note: no lint command configured', r.stdout)

    def test_push_fails_when_the_base_cannot_be_fetched(self):
        self.fake('vp', 'sys.exit(0)')
        git('remote', 'set-url', 'origin', os.path.join(self.tmp, 'gone.git'), cwd=self.repo)
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('cannot fetch origin/main', r.stderr)
        self.assertIn('FAILED: base fetch (origin/main)', r.stdout)
        self.assertNotIn('OK:', r.stdout)
        r = self.precheck('--no-tests')      # the plain mode keeps it a note
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('note: cannot fetch origin/main', r.stdout)

    def test_a_check_step_in_another_yaml_form_fails_closed_never_skipped(self):
        forms = {
            'block': '        run: |\n          node .github/scripts/fork-extra-check.cjs "$HEAD_SHA"\n',
            'quoted': "        run: 'node .github/scripts/fork-extra-check.cjs'\n",
            'two commands': '        run: node .github/scripts/fork-extra-check.cjs && echo done\n',
        }
        wf = git('show', f'origin/main:{FORK_CHECK_FILES[0]}', cwd=self.repo)   # each form alone on this one
        for form, run in forms.items():
            with self.subTest(form):
                self.assertIn('\n\n  outside_pr:', wf)
                text = wf.replace('\n\n  outside_pr:', '\n      - name: One more check\n' + run + '\n  outside_pr:', 1)

                def extra_step(text=text):
                    write(os.path.join(self.repo, FORK_CHECK_FILES[0]), text + '\n')
                    git('commit', '-q', '-am', 'one more check', cwd=self.repo)
                self.on_main(extra_step)
                r = self.precheck('--push')
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn('fork-extra-check.cjs is not in a one-line `run: node', r.stderr)
                self.assertIn('FAILED: fork checks (not runnable)', r.stdout)
        cmds, problem = kitcmds.fork_check_commands(
            REPO_TOP, 'HEAD', {'DEFAULT_SHA': 'd', 'BASE_SHA': 'b', 'HEAD_SHA': 'h'}, self.tmp)
        self.assertIsNone(problem, 'this repository\'s own workflow still reads')
        self.assertEqual([n for n, _ in cmds], ['schema', 'upstream-files', 'seam', 'matrix-budget'])

    def test_a_dash_run_step_is_read(self):
        def extra_step():
            wf = os.path.join(self.repo, FORK_CHECK_FILES[0])
            with open(wf) as f:
                text = f.read()
            write(wf, text.replace('\n\n  outside_pr:',
                                   '\n      - run: node .github/scripts/fork-extra-check.cjs\n\n  outside_pr:', 1))
            write(os.path.join(self.repo, '.github/scripts/fork-extra-check.cjs'),
                  'console.error("extra says no"); process.exit(1);\n')
            git('add', '-A', cwd=self.repo)
            git('commit', '-q', '-m', 'one more check', cwd=self.repo)
        self.on_main(extra_step)
        r = self.precheck('--no-tests')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('FAILED: extra check (exit 1)', r.stdout)

    # --push and the check record's fast parts (#1858) ------------------------------------------------------------

    RECORD = {'version': 1, 'repo': 'o/r', 'workflow': '.github/workflows/fork-checks.yml', 'parts': {
        'srcfast': {'inputs': ['^src/'], 'fast': True, 'command': 'fake-fast src'},
        'toolsfast': {'inputs': ['^tools/'], 'fast': True, 'command': 'fake-fast tools'},
        'slow': {'inputs': ['^src/'], 'command': 'fake-fast slow'}}}

    def with_record(self, config=None, scripts=True, branch=True):
        """main gets a check record config (and the action's scripts); with branch, a new branch off it changes src/."""
        def add():
            write(os.path.join(self.repo, kitcmds.CHECK_RECORD_CONFIG), json.dumps(config or self.RECORD))
            for f in kitcmds.CHECK_RECORD_SCRIPTS if scripts else ():
                write(os.path.join(self.repo, f), open(os.path.join(REPO_TOP, f)).read())
            git('add', '-A', '.github', *(('fork-ci',) if scripts else ()), cwd=self.repo)
            git('commit', '-q', '-m', 'check record', cwd=self.repo)
        self.on_main(add)
        if branch:
            git('checkout', '-q', '-B', 'record-change', 'origin/main', cwd=self.repo)
            self.commit({'src/b.ts': 'b2\n'})
        self.fake('fake-fast', 'sys.exit(int(os.environ.get("FAKE_FAST", "0")))')
        self.fake('vp', 'sys.exit(0)')

    def test_push_runs_the_fast_parts_of_the_check_record_its_commits_reach(self):
        self.with_record()
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.words('fake-fast'), [['src']], 'only the fast part the src/ change reaches')
        self.assertTrue(all(c[1] == self.repo for c in self.calls('fake-fast')), 'run from the checkout\'s top')
        self.assertIn('OK: fmt check, lint, fork checks, check record fast parts', r.stdout)
        r = self.precheck('--push', env={'FAKE_FAST': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('FAILED: check record part srcfast (exit 1)', r.stdout)
        self.assertNotIn('check record', self.precheck('--no-tests').stdout, 'only before a push')

    def test_push_runs_every_fast_part_when_affected_cannot_answer(self):
        # the branch still starts at the old main, which has no config: affected cannot read it, so nothing is skipped
        self.with_record(branch=False)
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('note: check record: no answer from affected', r.stdout)
        self.assertEqual(sorted(self.words('fake-fast')), [['src'], ['tools']])

    def test_push_fails_when_the_base_has_the_config_but_not_the_action(self):
        self.with_record(scripts=False)
        r = self.precheck('--push')
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('check_record.py is not in origin/main', r.stderr)
        self.assertIn('FAILED: check record (not runnable)', r.stdout)
        self.assertEqual(self.words('fake-fast'), [])

    def test_this_repository_s_check_record_names_its_fast_parts_with_a_command(self):
        with open(os.path.join(REPO_TOP, kitcmds.CHECK_RECORD_CONFIG)) as f:
            parts = json.load(f)['parts']
        self.assertTrue([n for n, p in parts.items() if p.get('fast') and p.get('command')])
        for f in kitcmds.CHECK_RECORD_SCRIPTS:
            self.assertTrue(os.path.isfile(os.path.join(REPO_TOP, f)), f)

    def test_the_agent_rules_name_the_push_check(self):
        with open(os.path.join(REPO_TOP, 'docs/fork/agent-rules.md')) as f:
            rules = f.read()
        self.assertTrue('fork-kit/agent-guards/bin/fork-precheck --push' in rules, 'the push step is not named')

    def test_no_change_runs_nothing_and_outside_a_checkout_is_exit_2(self):
        git('reset', '-q', '--hard', 'origin/main', cwd=self.repo)
        git('clean', '-q', '-fd', cwd=self.repo)
        r = self.precheck()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('no changed files against origin/main', r.stdout)
        self.assertEqual(self.calls(), [])
        outside = os.path.join(self.tmp, 'plain')
        os.makedirs(outside)
        r = self.run_cmd('fork-precheck', cwd=outside, env={'GIT_CEILING_DIRECTORIES': self.tmp})
        self.assertEqual(r.returncode, 2)
        self.assertIn('not in a git checkout', r.stderr)


# The kit's table: each command lists itself where facts finds it -----------------------------------------------

# fork-quickfix --------------------------------------------------------------------------------------------------

# vp: `fmt PATHS` turns "ugly" into "pretty" in each file it is given (then FAKE_FMT_FAIL: it fails; FAKE_FMT_KILL: it
# kills fork-quickfix, as a machine stopping would; FAKE_FMT_DELETE=BARE: the PR's branch is deleted there meanwhile);
# `install` as INSTALL, and it fails on a pnpm-lock.yaml that says "bad" (as --frozen-lockfile would).
QUICKFIX_VP = INSTALL.replace("\nos.makedirs", "\nif sys.argv[1] == 'fmt':\n"
                              "    for f in [a for a in sys.argv[2:] if not a.startswith('-')]:\n"
                              "        t = open(f).read(); open(f, 'w').write(t.replace('ugly', 'pretty'))\n"
                              "    if os.environ.get('FAKE_FMT_KILL'): os.kill(os.getppid(), 9)\n"
                              "    if os.environ.get('FAKE_FMT_DELETE'):\n"
                              "        import subprocess\n"
                              "        subprocess.run(['git', '--git-dir', os.environ['FAKE_FMT_DELETE'], 'update-ref',"
                              " '-d', 'refs/heads/feat'], check=True)\n"
                              "    sys.exit(1 if os.environ.get('FAKE_FMT_FAIL') else 0)\n"
                              "if 'bad' in open('pnpm-lock.yaml').read(): sys.exit(1)\nos.makedirs", 1)


class Quickfix(Base):
    def setUp(self):
        super().setUp()
        self.bare = os.path.join(self.tmp, 'origin.git')
        git('init', '-q', '--bare', '-b', 'main', self.bare, cwd=self.tmp)
        git('config', 'uploadpack.allowFilter', 'true', cwd=self.bare)
        self.dev = os.path.join(self.tmp, 'dev')    # another person's checkout, pushing to the PR
        git('clone', '-q', self.bare, self.dev, cwd=self.tmp)
        for f, text in {'pnpm-lock.yaml': 'lockfileVersion: 9\n', '.gitignore': 'node_modules\n',
                        'src/a.ts': 'a\n', 'src/b.ts': 'ugly b, not in the PR\n'}.items():
            write(os.path.join(self.dev, f), text)
        git('add', '-A', cwd=self.dev)
        git('commit', '-q', '-m', 'base', cwd=self.dev)
        git('push', '-q', 'origin', 'main', cwd=self.dev)
        git('checkout', '-q', '-b', 'feat', cwd=self.dev)
        write(os.path.join(self.dev, 'src/a.ts'), 'ugly a\n')
        write(os.path.join(self.dev, 'src/c.ts'), 'ugly c\n')
        git('add', '-A', cwd=self.dev)
        git('commit', '-q', '-m', 'the change', cwd=self.dev)
        git('push', '-q', 'origin', 'feat', cwd=self.dev)
        self.work = os.path.join(self.tmp, 'work')
        self.dest = os.path.join(self.work, 'quickfix-o-r-7')
        self.fake('vp', QUICKFIX_VP)
        self.gh()

    def head(self, branch='feat'):
        return git('rev-parse', f'refs/heads/{branch}', cwd=self.bare)

    def gh(self, state='OPEN', cross=False, oid=None, head='feat', base='main'):
        view = {'url': 'https://github.com/o/r/pull/7', 'number': 7, 'state': state, 'headRefName': head,
                'headRefOid': oid or self.head(head), 'baseRefName': base, 'isCrossRepository': cross}
        write(os.path.join(self.tmp, 'view.json'), json.dumps(view))
        self.fake('gh', f'''
if sys.argv[1:3] == ['pr', 'view']:
    print(open({os.path.join(self.tmp, 'view.json')!r}).read()); sys.exit(0)
sys.stderr.write('HTTP 404: Not Found\\n'); sys.exit(1)''')

    def quickfix(self, *args, env=None):
        return self.run_cmd('fork-quickfix', '7', 'fmt', '-R', 'o/r', '--repo', f'file://{self.bare}',
                            '--into', self.work, *args, env=env)

    def pushed(self, path):
        return git('show', f'refs/heads/feat:{path}', cwd=self.bare)

    def fmt_calls(self):
        return [c[2:] for c in self.calls('vp') if c[2] == 'fmt']

    def test_formats_only_the_pr_s_changed_files_then_commits_and_pushes_them(self):
        os.symlink('../../outside.ts', os.path.join(self.dev, 'src/link.ts'))   # never formatted: it points outside
        git('add', '-A', cwd=self.dev)
        git('commit', '-q', '-m', 'a link', cwd=self.dev)
        git('push', '-q', 'origin', 'feat', cwd=self.dev)
        outside = write(os.path.join(self.work, 'outside.ts'), 'ugly, outside the clone\n')
        self.gh()
        before = self.head()
        r = self.quickfix('--trailer', 'Co-Authored-By: A Bot <bot@example.invalid>')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.fmt_calls(), [['fmt', '--no-error-on-unmatched-pattern', 'src/a.ts', 'src/c.ts']])
        self.assertEqual((self.pushed('src/a.ts'), self.pushed('src/c.ts')), ('pretty a', 'pretty c'))
        self.assertEqual(self.pushed('src/b.ts'), 'ugly b, not in the PR', 'a file the PR does not change')
        self.assertEqual(git('rev-parse', 'feat^', cwd=self.bare), before, 'a plain fast-forward on the PR head')
        msg = git('log', '-1', '--format=%B', 'feat', cwd=self.bare)
        self.assertTrue(msg.startswith(kitcmds.QUICKFIX_SUBJECT), msg)
        self.assertTrue(msg.endswith('Co-Authored-By: A Bot <bot@example.invalid>'), msg)
        self.assertIn(f'pushed {self.head()[:9]} to feat (2 file(s) formatted): https://github.com/o/r/pull/7',
                      r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.dest, '.git', kitcmds.QUICKFIX_PENDING)))
        with open(outside) as f:
            self.assertEqual(f.read(), 'ugly, outside the clone\n')

    def test_run_again_finds_nothing_to_format_and_pushes_nothing(self):
        self.assertEqual(self.quickfix().returncode, 0)
        head = self.head()
        self.gh()
        r = self.quickfix()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('nothing to format', r.stdout)
        self.assertEqual(self.head(), head)
        self.assertEqual(len([c for c in self.calls('vp') if c[2] == 'install']), 1, 'the clone is reused')

    def test_a_run_killed_during_fmt_is_done_again_but_never_over_another_file_s_edit(self):
        r = self.quickfix(env={'FAKE_FMT_KILL': '1'})
        self.assertEqual(r.returncode, -9, r.stdout + r.stderr)
        self.assertEqual(self.pushed('src/a.ts'), 'ugly a', 'nothing pushed')
        write(os.path.join(self.dest, 'src/b.ts'), 'someone\'s work\n')   # not a file fmt got
        r = self.quickfix()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('did not make', r.stderr)
        with open(os.path.join(self.dest, 'src/b.ts')) as f:
            self.assertEqual(f.read(), 'someone\'s work\n')
        git('checkout', '-q', '--', 'src/b.ts', cwd=self.dest)
        r = self.quickfix()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('a run killed while fmt ran', r.stdout)
        self.assertEqual(self.pushed('src/a.ts'), 'pretty a')

    def test_a_failed_fmt_undoes_its_changes_so_the_next_run_keeps_edits_made_after_it(self):
        r = self.quickfix(env={'FAKE_FMT_FAIL': '1'})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(git('status', '--porcelain', '--untracked-files=no', cwd=self.dest), '')
        write(os.path.join(self.dest, 'src/a.ts'), 'a fixed by hand\n')   # the syntax error fmt choked on
        r = self.quickfix()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        with open(os.path.join(self.dest, 'src/a.ts')) as f:
            self.assertEqual(f.read(), 'a fixed by hand\n')
        self.assertEqual(self.pushed('src/a.ts'), 'ugly a')

    def test_an_install_that_failed_on_the_old_head_does_not_block_a_force_pushed_fix(self):
        write(os.path.join(self.dev, 'pnpm-lock.yaml'), 'bad\n')
        git('commit', '-q', '-am', 'a broken lockfile', cwd=self.dev)
        git('push', '-q', 'origin', 'feat', cwd=self.dev)
        self.gh()
        self.assertNotEqual(self.quickfix().returncode, 0)
        git('reset', '-q', '--hard', 'HEAD^', cwd=self.dev)      # the author drops it and force-pushes
        write(os.path.join(self.dev, 'src/a.ts'), 'ugly a again\n')
        git('commit', '-q', '-am', 'redone', cwd=self.dev)
        git('push', '-q', '-f', 'origin', 'feat', cwd=self.dev)
        self.gh()
        r = self.quickfix()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.pushed('src/a.ts'), 'pretty a again')

    def test_a_branch_deleted_while_fmt_ran_is_not_pushed_again(self):
        r = self.quickfix(env={'FAKE_FMT_DELETE': self.bare})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('push refused', r.stderr)
        self.assertEqual(git('branch', '--list', 'feat', cwd=self.bare), '')

    def test_an_unpushed_commit_of_its_own_is_dropped_and_a_moved_head_is_formatted_again(self):
        r = self.quickfix('--no-push')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('not pushed (--no-push)', r.stdout)
        self.assertEqual(self.pushed('src/a.ts'), 'ugly a')
        write(os.path.join(self.dev, 'src/d.ts'), 'ugly d\n')     # the PR's author pushes again meanwhile
        git('add', '-A', cwd=self.dev)
        git('commit', '-q', '-m', 'more', cwd=self.dev)
        git('push', '-q', 'origin', 'feat', cwd=self.dev)
        moved = self.head()
        self.gh()
        r = self.quickfix()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git('rev-parse', 'feat^', cwd=self.bare), moved)
        self.assertEqual([self.pushed(f) for f in ('src/a.ts', 'src/c.ts', 'src/d.ts')],
                         ['pretty a', 'pretty c', 'pretty d'])

    def test_a_rebased_or_force_pushed_pr_is_formatted_again_on_its_new_head(self):
        self.assertEqual(self.quickfix().returncode, 0)
        git('reset', '-q', '--hard', 'origin/main', cwd=self.dev)     # the author rebases and force-pushes
        write(os.path.join(self.dev, 'src/a.ts'), 'ugly rebased a\n')
        git('commit', '-q', '-am', 'rebased change', cwd=self.dev)
        git('push', '-q', '-f', 'origin', 'feat', cwd=self.dev)
        rebased = self.head()
        self.gh()
        r = self.quickfix()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git('rev-parse', 'feat^', cwd=self.bare), rebased, 'a fast-forward on the new head')
        self.assertEqual(self.pushed('src/a.ts'), 'pretty rebased a')

    def test_a_head_that_moved_since_gh_read_it_is_not_pushed_over(self):
        old = self.head()
        write(os.path.join(self.dev, 'src/d.ts'), 'd\n')
        git('add', '-A', cwd=self.dev)
        git('commit', '-q', '-m', 'more', cwd=self.dev)
        git('push', '-q', 'origin', 'feat', cwd=self.dev)
        newer = self.head()
        self.gh(oid=old)
        r = self.quickfix()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('moved', r.stderr)
        self.assertEqual(self.head(), newer)
        self.assertEqual(self.fmt_calls(), [])

    def test_changes_and_commits_it_did_not_make_are_left_alone(self):
        self.assertEqual(self.quickfix('--no-push').returncode, 0)
        git('reset', '-q', '--hard', 'HEAD^', cwd=self.dest)
        write(os.path.join(self.dest, 'src/a.ts'), 'someone\'s work\n')
        r = self.quickfix()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('uncommitted changes', r.stderr)
        with open(os.path.join(self.dest, 'src/a.ts')) as f:
            self.assertEqual(f.read(), 'someone\'s work\n')
        git('commit', '-q', '-am', 'mine', cwd=self.dest)
        r = self.quickfix()
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('commits of its own', r.stderr)
        self.assertEqual(git('log', '-1', '--format=%s', cwd=self.dest), 'mine')
        self.assertEqual(self.pushed('src/a.ts'), 'ugly a')

    def test_a_closed_or_outside_pr_and_a_wrong_call_are_refused_before_any_clone(self):
        git('push', '-q', 'origin', 'main:release', cwd=self.dev)
        for kw, why in (({'state': 'MERGED'}, 'MERGED'), ({'cross': True}, 'another repository'),
                        ({'head': 'main', 'base': 'release'}, 'default branch')):
            self.gh(**kw)
            r = self.quickfix()
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn(why, r.stderr)
        self.assertFalse(os.path.exists(self.dest))
        self.gh()
        r = self.run_cmd('fork-quickfix', '7', 'fmt', '-R', 'o/r', '--repo', 'https://github.com/x/y',
                         '--into', self.work)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn('is not o/r', r.stderr)
        self.assertFalse(os.path.exists(self.dest))
        r = self.run_cmd('fork-quickfix', '7', 'lint')
        self.assertEqual(r.returncode, 2)
        self.assertIn('usage: fork-quickfix', r.stderr)


class KitTable(Base):
    def setUp(self):
        super().setUp()
        self.machine = fx.machine_file(self.tmp, {})   # nothing configured: only the kit's own table
        self.env.pop(fx.KIT_TABLE_VAR, None)

    def facts(self, *args, env=None):
        return fx.run_hook('facts', '', self.machine, env=dict(self.env, **(env or {})), cwd=self.tmp, args=args,
                           hook=os.path.join(fx.BIN, 'facts'))

    def test_every_fork_command_has_a_bin_and_a_row_named_after_it(self):
        with open(os.path.join(KIT, 'sbin', 'agent-guards-install')) as f:
            installer = f.read()
        commands = ('fork-ci-why', 'fork-clone', 'fork-precheck', 'fork-quickfix')
        place = facts.read_place(os.path.join(KIT, 'COMMANDS.md'), 'kit')
        self.assertEqual(place.notes, [])
        self.assertEqual([r.thing.split(':')[0] for r in place.rows()], list(commands))
        for c in commands:
            self.assertTrue(os.access(os.path.join(KIT, 'bin', c), os.X_OK), c)
            self.assertIn(f"'{c}'", installer.split('COMMANDS = ', 1)[1].split('\n', 1)[0])
            r = self.run_cmd(c, '--help')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(r.stdout.startswith(f'usage: {c}'), r.stdout)

    def test_with_nothing_configured_facts_lists_and_finds_the_commands(self):
        r = self.facts('--index')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(os.path.join(KIT, 'COMMANDS.md') + ' (4 rows):', r.stdout)
        self.assertIn('  - fork-ci-why: why are a PR', r.stdout)
        r = self.facts('clone')
        self.assertIn('| fork-clone: a new clone with its install |', r.stdout)
        self.assertNotIn('note:', r.stdout)
        r = self.facts('--dirs')
        self.assertIn('(kit)', r.stdout)

    def test_the_session_start_context_names_them(self):
        r = fx.run_hook('facts-hook', {'hook_event_name': 'SessionStart', 'session_id': 's', 'cwd': self.tmp},
                        self.machine, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = json.loads(r.stdout)['hookSpecificOutput']['additionalContext']
        for c in ('fork-ci-why', 'fork-clone', 'fork-precheck', 'fork-quickfix'):
            self.assertIn(f'  - {c}:', text)

    def test_check_skips_it_and_facts_dirs_or_an_older_kit_without_it_leave_it_out(self):
        r = self.facts('--check')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, 'facts check: OK (0 table file(s), 0 rows)'))
        own = write(os.path.join(self.tmp, 'own', 'STATE.md'), '| Thing | Updated |\n|-|-|\n| mine | 2026-11-20 |\n')
        r = self.facts('--index', env={'FACTS_DIRS': own})
        self.assertNotIn('fork-clone', r.stdout)
        r = self.facts('--index', env={fx.KIT_TABLE_VAR: fx.NO_KIT_TABLE})
        self.assertNotIn('fork-clone', r.stdout)
        self.assertNotIn('note:', r.stdout)


if __name__ == '__main__':
    unittest.main()
