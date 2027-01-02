"""fork-align (lib/gardener/align.py) and the gardener check `align`, on a fake GitHub, fake kit folders and a
temporary state folder. No network, no root, no systemd. The state question: each part runs again, stops half-way,
and meets old or empty state.

  python3 -I -B fork-kit/gardener/tests/align.test.py
"""
import base64, contextlib, datetime, fcntl, hashlib, io, json, os, shutil, subprocess, sys, tarfile, tempfile, unittest
from unittest import mock

sys.dont_write_bytecode = True
KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(KIT, 'lib'))
from gardener import align, contract  # noqa: E402

SRC = 'example-owner/fork'
APP = 'example-owner/app'
OTHER = 'example-owner/other'
SHA = {n: f'{n:040x}' for n in range(1, 10)}
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)   # the check `align` reads the clock


def day(n):
    return (NOW.date() + datetime.timedelta(days=n)).isoformat()


def index(tag, sha='', **fork_ci):
    return {'version': 1, 'repository': APP, 'forkCi': {'repo': SRC, 'tag': tag, 'sha': sha, **fork_ci}}


class FakeEnv:
    """The fork has releases ci/v1..ci/v<latest>; each repository a head, an index and skill folders."""

    def __init__(self, latest=8):
        self.gh, self.git = 'gh', 'git'
        self.latest, self.tip = latest, SHA[latest]
        self.repos = {}                 # repo -> {'head', 'index', 'skills': {dir/name: tree sha}}
        self.calls = []
        self.pin = {}                   # repo -> CompletedProcess for project.py pin
        self.pr_state = {}              # url -> state
        self.old_tool = False           # project.py without --service/--json
        self.boot = {}                  # (kit, sha) -> installer exit code
        self.selfcheck = {}             # self-check command -> the kit sha it fails at
        self.libexec = None             # folder of kit folders: a successful install switches current
        self.on_branch = {}             # sha -> compare status against ci-release (else diverged)
        self.no_download = set()        # shas whose archive download fails
        self.branch = {'protected': True, 'commit': {'sha': self.tip}}
        self.api_limit = 1
        self.reset = None               # when the anonymous limit is used up: the end of it GitHub gives
        self.timer = None               # systemctl's answer on the kits timer (kits_timer); None: no systemd
        self.token = ''                 # the App token of this machine; 'refused': GitHub does not take it

    def app_token(self, repo):
        assert repo == SRC
        return self.token

    def ls_remote(self, repo, *refs):
        self.calls.append(('ls-remote', repo))
        if repo == SRC:
            out = {f'refs/tags/ci/v{n}': f'{n:040x}'.replace('0', 'f', 1) for n in range(1, self.latest + 1)}
            out.update({f'refs/tags/ci/v{n}^{{}}': SHA[n] for n in range(1, self.latest + 1)})
            out['refs/heads/ci-release'] = self.tip
            out['HEAD'] = (self.repos.get(SRC) or {}).get('head', SHA[self.latest])
            return out
        if repo not in self.repos:
            raise align.Unreadable(f'git ls-remote {repo}: not found')
        return {'HEAD': self.repos[repo]['head']}

    def api(self, path):
        self.calls.append(('api', path))
        if path.endswith('/releases/latest'):
            return {'tag_name': 'v1.0.0'}
        repo = '/'.join(path.split('/')[1:3])
        if '/compare/' in path:
            return {'status': self.on_branch.get(path.split('/compare/')[1].split('...')[0], 'diverged')}
        if '/contents/fork-kit/adopt?' in path:      # the release's adopt folder
            return [{'name': n, 'type': 'file'} for n in ('adopt.py', 'project.py', 'README.md')] + \
                [{'name': 'tests', 'type': 'dir'}]
        r = self.repos[repo]
        if '/contents/.t3code/project.json' in path:
            if r['index'] is None:
                return None
            return {'content': base64.b64encode(json.dumps(r['index']).encode()).decode()}
        sha = path.split('/git/trees/')[1].split('?')[0]
        dirs = sorted({k.rsplit('/', 1)[0] for k in r['skills']})
        if sha == r['head']:          # the root: each first folder part
            return {'tree': [{'path': d.split('/')[0], 'type': 'tree', 'sha': 'T:' + d.split('/')[0]} for d in dirs]}
        folder = sha[2:]
        subs = {d.split('/', 1)[1].split('/')[0] for d in dirs if d.startswith(folder + '/')}
        if subs and '?recursive' not in path:
            return {'tree': [{'path': s, 'type': 'tree', 'sha': f'T:{folder}/{s}'} for s in sorted(subs)]}
        tree = []
        for k, t in sorted(r['skills'].items()):
            if k.rsplit('/', 1)[0] == folder:
                name = k.rsplit('/', 1)[1]
                tree += [{'path': name, 'type': 'tree', 'sha': t}, {'path': f'{name}/SKILL.md', 'type': 'blob'}]
        return {'tree': tree}

    def raw(self, repo, sha, rel):
        self.calls.append(('raw', rel, sha))
        return b'#!/bin/sh\n'

    def archive(self, repo, sha, path, mirror):
        self.calls.append(('archive', sha))
        if sha in self.no_download:
            raise align.Unreadable(f'git fetch {repo} {sha[:12]}: HTTP 429')
        with tarfile.open(path, 'w:gz') as t:
            for kit in ('gardener', 'heavy', 'cleaner', 'clock', 'gh-apps'):
                program = 'fork-cleaner' if kit == 'cleaner' else kit
                info = tarfile.TarInfo(f'fork-{sha}/fork-kit/{kit}/sbin/{program}-install')
                data = sha.encode()
                info.size = len(data)
                t.addfile(info, io.BytesIO(data))

    def keep(self, mirror, shas):
        self.calls.append(('keep', mirror, sorted(shas)))

    def run(self, args, cwd=None, timeout=600, env=None, text=''):
        self.calls.append(('run', tuple(args)))
        ok = lambda out='', code=0, err='': subprocess.CompletedProcess(args, code, out, err)  # noqa: E731
        if 'clone' in args:
            os.makedirs(args[-1])
            return ok()
        if 'pin' in args:
            if self.old_tool and '--service' in args:
                return ok(code=2, err='project.py: error: unrecognized arguments: --service --json')
            return self.pin[APP]
        if args[0] == 'systemctl':
            assert args[-2:] == ['fork-align-kits.timer', 'fork-align-kits.service'] and env['TZ'] == 'UTC'
            return ok(code=127, err='no systemctl') if self.timer is None else ok(self.timer)
        if args[:3] == ['gh', 'pr', 'view']:
            return ok(self.pr_state.get(args[3], 'OPEN') + '\n')
        if args[0] == '/usr/bin/curl':
            assert args[-1] == f'https://api.github.com/repos/{SRC}/branches/ci-release'
            assert not self.token or self.token not in ' '.join(args)
            if text:
                assert text == f'header = "Authorization: Bearer {self.token}"\n' and args[-3:-1] == ['-K', '-']
                return ok(json.dumps(self.branch)) if self.token != 'refused' else ok(code=22, err='HTTP 401')
            self.api_limit -= 1
            if self.api_limit < 0:
                with open(args[args.index('-D') + 1], 'w') as f:
                    f.write('HTTP/2 403\r\n' + (f'X-RateLimit-Remaining: 0\r\nx-ratelimit-reset: {self.reset}\r\n'
                                              if self.reset else 'x-ratelimit-remaining: 9\r\n') + '\r\n')
                return ok(code=22, err='HTTP 403')
            return ok(json.dumps(self.branch))
        if 'rollback' in args:
            assert args[3].endswith('/gh-apps-install')
            self.switch('gh-apps', args[-1])
            return ok()
        if 'install' in args:
            sha = args[args.index('--sha') + 1]
            source = args[args.index('--source') + 1]
            program = os.path.basename(args[3]).removesuffix('-install')
            kit = 'fork-clock' if program == 'clock' else program
            assert args[3] == os.path.join(source, 'sbin', program + '-install')
            with open(args[3]) as f:
                assert f.read() == sha
            code = self.boot.get((kit, sha), 1)
            if code == 0:
                self.switch(kit, sha)
            return ok(code=code)
        bad = self.selfcheck.get(args[0])
        kit = args[0].removesuffix('-install')
        return ok(code=1 if bad and os.readlink(os.path.join(self.libexec, kit, 'current')).endswith(bad) else 0)

    def switch(self, kit, sha):
        folder = os.path.join(self.libexec, kit, 'versions', sha)
        os.makedirs(os.path.join(folder, 'sbin'), exist_ok=True)
        program = 'clock' if kit == 'fork-clock' else kit
        rel = f'sbin/{program}-install'
        with open(os.path.join(folder, rel), 'w') as f:
            f.write(sha)
        with open(os.path.join(folder, 'MANIFEST.sha256'), 'w') as f:
            print(hashlib.sha256(sha.encode()).hexdigest(), rel, sep='  ', file=f)
        link = os.path.join(self.libexec, kit, 'current')
        if os.path.islink(link):
            os.unlink(link)
        os.symlink(f'versions/{sha}', link)


class Base(unittest.TestCase):

    def setUp(self):
        # the real path: on macOS $TMPDIR is below /var, a link, and machine_file refuses a file reached through a link
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='align-test-'))
        self.env = FakeEnv()
        self.cfg = align.parse({'source': SRC, 'stateDir': os.path.join(self.tmp, 'state'),
                                'repos': [{'repo': APP}], 'libexec': os.path.join(self.tmp, 'libexec'),
                                'kitsState': os.path.join(self.tmp, 'kits', 'kits.json'),
                                't3Home': os.path.join(self.tmp, 't3')}, 'test')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def app(self, tag='ci/v5', head=SHA[1], skills=None, **fork_ci):
        self.env.repos[APP] = {'head': head, 'index': index(tag, **fork_ci) if tag else None,
                               'skills': skills or {}}

    def opens(self, url=f'https://github.com/{APP}/pull/7'):
        status = {'status': 'opened', 'from': 'ci/v5', 'to': 'ci/v8', 'pr': url, 'hold': None}
        self.env.pin[APP] = subprocess.CompletedProcess([], 0, f'ci/v5 -> ci/v8\n{url}\n{json.dumps(status)}\n', '')

    def pin_runs(self):
        return [c for c in self.env.calls if c[0] == 'run' and 'pin' in c[1]]

    def tick(self, now=NOW):
        return align.run(self.cfg, self.env, open_prs=True, now=now)

    def findings(self, result_path=None, stale=None):
        ctx = {'version': contract.VERSION, 'project': {'name': 'x', 'repo': APP, 'root': self.tmp}, 'check': 'align',
               'options': {'state': result_path or os.path.join(self.tmp, 'state', 'latest.json'),
                           **({'staleMinutes': stale} if stale else {})},
               'fix': False, 'today': '2026-12-18', 'gh': 'gh'}
        r = subprocess.run([sys.executable, '-I', '-B', os.path.join(KIT, 'checks', 'align')], input=json.dumps(ctx),
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return [contract.parse_finding(ln) for ln in r.stdout.splitlines() if ln.strip()]


class Pins(Base):

    def test_a_repository_behind_gets_one_pin_pull_request_per_release(self):
        self.app()
        self.opens()
        r = self.tick()
        self.assertEqual(r['repos'][0]['status'], 'behind')
        self.assertEqual(r['repos'][0]['behind'], 3)
        self.assertEqual(r['repos'][0]['pr']['url'], f'https://github.com/{APP}/pull/7')
        run = self.pin_runs()
        self.assertEqual(len(run), 1)
        # the release's whole adopt folder is fetched (project.py imports adopt.py), not its tests folder
        self.assertEqual(sorted(c[1] for c in self.env.calls if c[0] == 'raw'),
                         ['fork-kit/adopt/README.md', 'fork-kit/adopt/adopt.py', 'fork-kit/adopt/project.py'])
        self.assertIn('--service', run[0][1])              # past a project's own scheduled: false
        # runs again: the pull request is looked at, never opened twice, and nothing but the heads is read again
        self.env.calls.clear()
        r = self.tick(NOW + datetime.timedelta(minutes=15))
        self.assertEqual(self.pin_runs(), [])
        self.assertFalse([c for c in self.env.calls if c[0] == 'api' and APP in c[1]])
        self.assertEqual(r['repos'][0]['pr']['state'], 'OPEN')
        # a newer release: a new pull request
        self.env.latest = self.env.latest + 1
        self.env.tip = SHA[self.env.latest]
        self.tick(NOW + datetime.timedelta(minutes=30))
        self.assertEqual(len(self.pin_runs()), 1)

    def test_a_tag_off_the_release_branch_runs_nothing(self):
        # a pushed ci/v8 that is not on ci-release: its adopt code is never fetched or run, a note and a finding
        self.app()
        self.opens()
        self.env.tip = SHA[7]
        r = self.tick()
        self.assertEqual(self.pin_runs(), [])
        self.assertFalse([c for c in self.env.calls if c[0] == 'raw'])
        self.assertIn('not on the ci-release branch', r['note'])
        self.assertIn('align.release-off-branch', [f['id'] for f in self.findings()])
        # the same commit behind the tip (ci-release moved on) is a real release: the pull request opens
        self.env.on_branch[SHA[8]] = 'ahead'
        r = self.tick(NOW + datetime.timedelta(minutes=15))
        self.assertEqual(len(self.pin_runs()), 1)
        self.assertNotIn('note', r)

    def test_current_source_and_not_adopted_are_left_alone(self):
        self.app(tag='ci/v8')
        self.env.repos[SRC] = {'head': SHA[8], 'index': None, 'skills': {}}
        self.env.repos[OTHER] = {'head': SHA[2], 'index': None, 'skills': {}}
        self.cfg['repos'] += [{'repo': SRC, 'bump': True}, {'repo': OTHER, 'bump': True}]
        r = self.tick()
        self.assertEqual([x['status'] for x in r['repos']], ['current', 'source', 'not-adopted'])
        self.assertEqual(self.pin_runs(), [])
        self.assertEqual(self.findings(), [])

    def test_holds_with_and_without_an_end(self):
        self.app(hold={'until': day(10), 'why': 'waiting for a fix'})
        self.opens()
        r = self.tick()
        self.assertEqual(r['repos'][0]['status'], 'held')
        self.assertEqual(self.pin_runs(), [])
        self.app(head=SHA[2], hold={'why': 'forever'})            # no end date: drift, and it is bumped
        r = self.tick()
        self.assertEqual(r['repos'][0]['status'], 'behind')
        self.assertEqual(r['repos'][0]['hold']['state'], 'no-end')
        self.assertIn('align.hold-no-end', [f['id'] for f in self.findings() if f['severity'] == 'error'])
        self.app(head=SHA[3], hold={'until': day(-2), 'why': 'old'})
        r = self.tick()
        self.assertEqual(r['repos'][0]['hold']['state'], 'expired')
        self.assertIn('align.hold-expired', [f['id'] for f in self.findings()])

    def test_a_machine_file_hold_counts_too(self):
        self.cfg = align.parse(dict(source=SRC, stateDir=self.cfg['stateDir'], repos=[{'repo': APP}],
                                    holds=[{'what': APP, 'until': day(3), 'why': 'release week'}]), 'test')
        self.app()
        self.assertEqual(self.tick()['repos'][0]['status'], 'held')

    def test_a_pull_request_closed_without_merging_is_reported_never_reopened(self):
        self.app()
        self.opens()
        self.tick()
        self.env.pr_state[f'https://github.com/{APP}/pull/7'] = 'CLOSED'
        self.tick(NOW + datetime.timedelta(minutes=15))
        self.assertEqual(len(self.pin_runs()), 1)
        self.assertIn('align.bump-closed', [f['id'] for f in self.findings()])

    def test_a_failed_bump_waits_before_it_is_tried_again(self):
        self.app()
        self.env.pin[APP] = subprocess.CompletedProcess([], 1, '', 'adopt: origin does not match')
        r = self.tick()
        self.assertIn('origin does not match', r['repos'][0]['pr']['error'])
        self.tick(NOW + datetime.timedelta(minutes=15))
        self.assertEqual(len(self.pin_runs()), 1)                 # within retryMinutes: not again
        self.opens()
        r = self.tick(NOW + datetime.timedelta(minutes=61))
        self.assertEqual(len(self.pin_runs()), 2)
        self.assertEqual(r['repos'][0]['pr']['state'], 'OPEN')
        self.assertFalse(os.listdir(os.path.join(self.tmp, 'state')) and
                         [n for n in os.listdir(os.path.join(self.tmp, 'state')) if n.startswith('bump-')])

    def test_a_release_without_the_new_options_is_run_the_old_way(self):
        self.app()
        self.env.old_tool = True
        url = f'https://github.com/{APP}/pull/9'
        self.env.pin[APP] = subprocess.CompletedProcess([], 0, f'ci/v5 -> ci/v8\n{url}\n', '')
        self.assertEqual(self.tick()['repos'][0]['pr']['url'], url)

    def test_skills_of_one_name_with_different_content_are_found(self):
        self.app(tag='ci/v8', skills={'.claude/skills/review': 'aaa', 'Skills/release': 'bbb'})
        self.env.repos[OTHER] = {'head': SHA[2], 'index': index('ci/v8'),
                                 'skills': {'skills/review': 'ccc', 'skills/release': 'bbb'}}
        self.cfg['repos'].append({'repo': OTHER, 'bump': True})
        r = self.tick()
        self.assertEqual(r['repos'][0]['skills'], {'.claude/skills/review': 'aaa', 'Skills/release': 'bbb'})
        self.assertEqual([s['name'] for s in r['skillCopies']], ['review'])
        self.assertEqual([f['id'] for f in self.findings()], ['align.skill-copies'])


class State(Base):

    def test_old_empty_or_broken_state_is_read_again(self):
        self.app()
        self.opens()
        state = os.path.join(self.tmp, 'state')
        os.makedirs(state)
        for text in ('', '{broken', json.dumps({'version': 99, 'bumps': {APP: {'to': 'ci/v8', 'url': 'x'}}})):
            with self.subTest(text=text[:10]):
                with open(os.path.join(state, 'cache.json'), 'w') as f:
                    f.write(text)
                r = self.tick()
                self.assertEqual(r['repos'][0]['status'], 'behind')
                self.assertEqual(r['repos'][0]['pr']['url'], f'https://github.com/{APP}/pull/7')

    def test_a_stop_while_writing_keeps_the_last_whole_file(self):
        self.app(tag='ci/v8')
        self.tick()
        path = os.path.join(self.tmp, 'state', 'latest.json')
        with open(path) as f:
            before = f.read()
        with mock.patch.object(align.json, 'dump', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.tick(NOW + datetime.timedelta(minutes=15))
        with open(path) as f:
            self.assertEqual(f.read(), before)
        self.assertEqual([n for n in os.listdir(os.path.dirname(path)) if n.startswith('.')], [])
        self.assertEqual(self.tick()['repos'][0]['status'], 'current')

    def test_one_run_at_a_time(self):
        self.app(tag='ci/v8')
        with align.Lock(os.path.join(self.tmp, 'state', 'lock'), 'tick', SHA[8]):
            with self.assertRaises(align.Busy):
                self.tick()
        self.assertEqual(self.tick()['repos'][0]['status'], 'current')

    def test_an_unreadable_repository_is_a_finding_not_a_stop(self):
        self.cfg['repos'].append({'repo': OTHER, 'bump': True})
        self.app(tag='ci/v8')
        r = self.tick()
        self.assertEqual([x['status'] for x in r['repos']], ['current', 'unreadable'])
        self.assertEqual([f['id'] for f in self.findings()], ['align.unreadable'])

    def test_no_result_and_an_old_result_are_findings(self):
        self.assertEqual([f['id'] for f in self.findings()], ['align.no-result'])
        self.app(tag='ci/v8')
        align.run(self.cfg, self.env, now=NOW - datetime.timedelta(hours=3))
        self.assertIn('align.stale', [f['id'] for f in self.findings()])


class Kits(Base):

    def setUp(self):
        super().setUp()
        self.cfg = align.parse({'source': SRC, 'stateDir': self.cfg['stateDir'], 'libexec': self.cfg['libexec'],
                                'kitsState': self.cfg['kitsState'], 't3Home': self.cfg['t3Home'],
                                'kits': [{'dir': 'gardener', 'args': ['--kit', 'gardener'],
                                          'selfCheck': ['gardener-install', 'self-check']},
                                         {'dir': 'heavy', 'bootstrap': 'fork-kit/heavy/bootstrap.sh',
                                          'selfCheck': ['heavy-install', 'self-check']}]}, 'test')
        self.addCleanup(os.umask, os.umask(0o022))
        self.env.libexec = self.cfg['libexec']
        # root's kits run from systemd, so Linux only; MacKits covers the refusal on macOS
        for patch in (mock.patch.object(align, 'OWNER_UID', os.geteuid()),
                      mock.patch.object(align, 'PLATFORM', 'linux')):
            patch.start()
            self.addCleanup(patch.stop)
        for kit in ('gardener', 'heavy', 'other'):
            self.env.switch(kit, SHA[5])

    def current(self, kit):
        return os.readlink(os.path.join(self.cfg['libexec'], kit, 'current')).split('/')[-1]

    def boots(self):
        return [c for c in self.env.calls if c[0] == 'run' and 'install' in c[1]]

    def archive(self, sha):
        return os.path.join(os.path.dirname(self.cfg['kitsState']), 'releases', f'{sha}.tar.gz')

    def downloads(self):
        return [c for c in self.env.calls if c[0] in ('archive', 'raw')]

    def test_kits_requires_root_before_loading_the_machine_file(self):
        with mock.patch.object(align.os, 'geteuid', return_value=123), mock.patch.object(align, 'load') as load:
            for args in (['kits'], ['kits', '--apply']):
                with contextlib.redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(align.main(args), 1)
                self.assertIn('fork-align-kits.timer', err.getvalue())
                self.assertIn('Agents must not run installers with sudo', err.getvalue())
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(align.main(['kits', '--help']), 0)
            self.assertIn('fork-align-kits.timer', out.getvalue())
            load.assert_not_called()

    def test_one_run_downloads_each_release_once_for_every_kit(self):
        """The fake GitHub refuses a second request. Neither of the two rollbacks needs a download."""
        for kit in ('cleaner', 'clock'):
            self.env.switch('fork-' + kit, SHA[5])
            self.cfg['kits'].insert(0, {'dir': 'fork-' + kit, 'bootstrap': 'fork-kit/common/bootstrap.sh',
                                        'args': ['--kit', kit, '--timer'], 'selfCheck': []})
        self.env.boot = {(k, s): 0 for k in ('gardener', 'heavy', 'fork-cleaner', 'fork-clock') for s in (SHA[8], SHA[5])}
        self.env.boot[('fork-cleaner', SHA[8])] = self.env.boot[('fork-clock', SHA[8])] = 1
        self.env.no_download = {SHA[5]}
        releases = os.path.dirname(self.archive(SHA[8]))
        os.makedirs(releases)
        open(self.archive(SHA[8]), 'wb').close()                 # an empty copy a stopped run left: not used
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual({k: v['result'] for k, v in s['kits'].items()}, {
            'gardener': 'installed', 'heavy': 'installed', 'fork-cleaner': 'rolled-back', 'fork-clock': 'rolled-back'})
        self.assertEqual(self.downloads(), [('archive', SHA[8])])
        self.assertEqual(self.env.api_limit, 0)
        self.assertFalse(os.path.exists(releases))
        self.assertEqual([c[2] for c in self.env.calls if c[0] == 'keep'], [[SHA[8]]])

    def test_403_or_unprotected_or_changed_tip_leaves_every_kit_and_the_last_record_alone(self):
        self.env.api_limit = 0
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
        old = {'version': 1, 'kits': {'other': {'result': 'installed'}}}
        align.write_json(self.cfg['kitsState'], old)
        for protected, sha, error in ((True, SHA[8], '403'), (False, SHA[8], 'protected'),
                                      (False, SHA[7], 'protected'), (True, SHA[9], 'tip')):
            self.env.branch = {'protected': protected, 'commit': {'sha': sha}}
            with self.assertRaisesRegex(align.Unreadable, f'{error}.*no kit changed'):
                align.apply_kits(self.cfg, self.env, NOW)
            self.assertEqual(align.read_state(self.cfg['kitsState']), old)
            self.assertEqual(self.current('heavy'), SHA[5])
            self.assertEqual(self.downloads(), [])
            self.env.api_limit = 1

        # Git advertises ci/v8 as the branch tip, but the protected branch API still reports ci/v7.
        self.env.branch = {'protected': True, 'commit': {'sha': SHA[7]}}
        out = io.StringIO()
        with mock.patch.object(align, 'load', return_value=self.cfg), \
                mock.patch.object(align, 'Env', return_value=self.env), \
                mock.patch.object(align.os, 'geteuid', return_value=0), contextlib.redirect_stdout(out):
            self.assertEqual(align.main(['kits', '--apply']), 0)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertIn('ci/v8', out.getvalue())
        self.assertIn('ci/v7', out.getvalue())
        self.assertEqual(align.read_state(self.cfg['kitsState']), old)
        self.assertEqual(self.downloads(), [])
        self.assertEqual(self.boots(), [])
        for kit in ('heavy', 'gardener'):
            self.assertEqual(self.current(kit), SHA[5])

        self.env.api_limit = 1
        self.env.branch['commit']['sha'] = SHA[8]
        align.apply_kits(self.cfg, self.env, NOW + datetime.timedelta(hours=1))
        for kit in ('heavy', 'gardener'):
            self.assertEqual(self.current(kit), SHA[8])

    def test_the_app_token_pays_for_the_branch_read_and_a_refused_one_does_not_stop_it(self):
        for token, left in (('t' * 40, 1), ('refused', 0)):   # what is left of the one anonymous call
            with self.subTest(token=token), contextlib.redirect_stderr(io.StringIO()):
                self.env.token, self.env.api_limit = token, 1
                self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
                for kit in ('gardener', 'heavy'):
                    self.env.switch(kit, SHA[5])
                align.apply_kits(self.cfg, self.env, NOW)
                self.assertEqual((self.current('heavy'), self.env.api_limit), (SHA[8], left))
        self.env.switch('heavy', SHA[5])                      # a login is no way past the check
        self.env.token, self.env.branch['protected'] = 't' * 40, False
        with self.assertRaisesRegex(align.Unreadable, 'protected.*no kit changed'):
            align.apply_kits(self.cfg, self.env, NOW)

    def test_the_app_token_comes_from_the_one_app_of_the_repository(self):
        apps, env, asked = os.path.join(self.tmp, 'apps'), align.Env(self.cfg), []
        os.makedirs(apps)
        for name, text in (('a', '{"repo": "x/y"}'), ('b', 'broken'), ('c', json.dumps({'repo': SRC.upper()}))):
            with open(os.path.join(apps, name + '.json'), 'w') as f:
                f.write(text)
        for out, code, want in (('ghs_1_eyJ-a.b.c' + 'x' * 20, 0, True), ('two words', 0, False), ('', 1, False)):
            env.run = lambda args, **kw: asked.append(args) or subprocess.CompletedProcess(args, code, out + '\n', 'no')
            with mock.patch.object(align, 'GH_APPS', apps), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(env.app_token(SRC), out if want else '')
            self.assertEqual(asked.pop()[-2:], ['--app', 'c'])
        self.assertEqual(env.app_token('no/app'), '')

    def test_a_used_up_limit_is_waited_for_once_and_the_round_starts_again(self):
        t, slept = [1_000_000.0], []

        def sleep(seconds):
            slept.append(seconds)
            t[0] += seconds
            with self.kits_lock(SHA[7]):                      # nothing is locked while it waits
                pass
            self.env.api_limit = again
            self.env.latest, self.env.tip = 9, SHA[9]         # a newer release came out meanwhile
            self.env.branch['commit']['sha'] = SHA[9]
        self.env.boot = {('gardener', SHA[9]): 0, ('heavy', SHA[9]): 0}
        err = io.StringIO()
        with mock.patch.object(align, '_clock', lambda: t[0]), mock.patch.object(align, '_sleep', sleep), \
                contextlib.redirect_stderr(err):
            self.env.api_limit, self.env.reset = 0, 1_000_000 + 7200      # no GitHub limit lasts that long
            with self.assertRaisesRegex(align.Unreadable, 'longer than.*no kit changed'):
                align.apply_kits(self.cfg, self.env, NOW)
            self.assertEqual(slept, [])
            again, self.env.api_limit, self.env.reset = 0, 0, 1_000_000 + 1800   # used up again at once
            with self.assertRaisesRegex(align.Unreadable, 'used up.*again right after.*no kit changed'):
                align.apply_kits(self.cfg, self.env, NOW)
            self.assertEqual((slept, self.boots(), self.current('heavy')), ([1805], [], SHA[5]))
            again, self.env.api_limit, self.env.reset = 1, 0, int(t[0]) + 60
            s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual({k: v['result'] for k, v in s['kits'].items()}, {'gardener': 'installed', 'heavy': 'installed'})
        self.assertEqual((slept[1:], self.current('heavy')), ([65], SHA[9]))
        self.assertIn('is used up until 1970-01-12 14:16:40Z: no kit changed yet', err.getvalue())

    def test_app_token_refusal_precedes_other_kits_and_does_not_block_the_next_round(self):
        self.env.switch('gh-apps', SHA[5])
        self.cfg['kits'].append({'dir': 'gh-apps', 'bootstrap': 'fork-kit/gh-apps/bootstrap.sh',
                                 'args': ['--agent-user', 'agent'], 'selfCheck': ['gh-apps-install', 'self-check']})
        self.env.boot = {('gh-apps', SHA[8]): 75, ('heavy', SHA[8]): 0, ('gardener', SHA[8]): 0}
        with self.assertRaisesRegex(align.Unreadable, 'token.*no kit changed'):
            align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(len(self.boots()), 1)
        self.env.boot['gh-apps', SHA[8]] = 0
        self.env.api_limit = 1
        self.env.selfcheck = {'gh-apps-install': SHA[8]}
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(s['kits']['gh-apps']['result'], 'rolled-back')
        self.assertEqual(self.current('gh-apps'), SHA[5])

    def test_a_stop_after_switch_keeps_the_old_target_until_the_check_passes(self):
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0, ('gardener', SHA[5]): 0}
        run = self.env.run

        def stop(args, **kw):
            if args[0] == 'gardener-install':
                raise InterruptedError
            return run(args, **kw)

        with mock.patch.object(self.env, 'run', stop), self.assertRaises(InterruptedError):
            align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(self.current('gardener'), SHA[8])
        self.env.api_limit = 1
        self.env.calls.clear()
        self.env.selfcheck = {'gardener-install': SHA[8]}
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(s['kits']['heavy']['from'], SHA[5])
        self.assertEqual(s['kits']['gardener']['result'], 'rolled-back')
        self.assertEqual(self.current('gardener'), SHA[5])
        self.assertFalse(any('heavy-install' in c[1][3] for c in self.boots()))

    def test_changed_rollback_copy_is_never_run_as_root(self):
        self.cfg['kits'] = self.cfg['kits'][:1]
        with open(os.path.join(self.env.libexec, 'gardener', 'current', 'sbin', 'gardener-install'), 'a') as f:
            f.write('changed')
        self.env.boot = {('gardener', SHA[8]): 0, ('gardener', SHA[5]): 0}
        self.env.selfcheck = {'gardener-install': SHA[8]}
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertIn('modified', s['kits']['gardener']['error'])
        self.assertEqual(len(self.boots()), 1)

    def test_a_failed_download_stops_the_run_and_the_next_run_tries_again(self):
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
        self.env.api_limit = 3
        self.env.no_download = {SHA[8]}
        with self.assertRaisesRegex(align.Unreadable, '429'):
            align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(self.boots(), [])
        self.assertFalse(align.read_state(self.cfg['kitsState']).get('kits'))   # no kit marked failed
        self.assertFalse(os.path.exists(os.path.dirname(self.archive(SHA[8]))))
        self.env.no_download = set()
        cut = lambda repo, sha, path, mirror: open(path, 'wb').write(b'\x1f\x8b')   # noqa: E731
        with mock.patch.object(self.env, 'archive', cut):
            with self.assertRaisesRegex(align.Unreadable, 'archive of release .* is broken'):   # cut short
                align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(self.boots(), [])
        s = align.apply_kits(self.cfg, self.env, NOW + datetime.timedelta(hours=1))
        self.assertEqual({k: v['result'] for k, v in s['kits'].items()}, {'gardener': 'installed',
                                                                            'heavy': 'installed'})

    def test_behind_kits_are_installed_gardener_last_then_left_alone(self):
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual({k: v['result'] for k, v in s['kits'].items()}, {'gardener': 'installed',
                                                                            'heavy': 'installed'})
        self.assertEqual([c[1][c[1].index('--sha') + 1] for c in self.boots()], [SHA[8], SHA[8]])
        self.assertTrue(self.boots()[0][1][3].endswith('/heavy-install'))  # gardener last
        self.assertEqual(self.current('gardener'), SHA[8])
        self.env.calls.clear()
        align.apply_kits(self.cfg, self.env, NOW)                   # runs again: nothing to do
        self.assertEqual(self.boots(), [])
        r = align.run(self.cfg, self.env, now=NOW)
        self.assertEqual({k['kit']: k['status'] for k in r['kits']}, {'gardener': 'current', 'heavy': 'current',
                                                                       'other': 'behind'})
        self.assertEqual([f['id'] for f in self.findings()], ['align.kit-behind'])   # 'other' has no upgrade

    def test_a_failed_self_check_rolls_back_and_is_not_tried_again_until_a_newer_release(self):
        self.cfg['kits'] = self.cfg['kits'][:1]
        self.env.boot = {('gardener', SHA[8]): 0, ('gardener', SHA[5]): 0}
        self.env.selfcheck = {'gardener-install': SHA[8]}      # broken at the new release only
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(s['kits']['gardener']['result'], 'rolled-back')
        self.assertEqual(self.current('gardener'), SHA[5])
        self.env.calls.clear()
        align.apply_kits(self.cfg, self.env, NOW + datetime.timedelta(hours=1))
        self.assertEqual(self.boots(), [])
        align.run(self.cfg, self.env, now=NOW)
        self.assertIn('align.kit-upgrade-failed', [f['id'] for f in self.findings()])
        self.env.latest, self.env.tip = 9, SHA[9]
        self.env.selfcheck = {}
        self.env.api_limit = 1
        self.env.branch['commit']['sha'] = SHA[9]
        self.env.boot[('gardener', SHA[9])] = 0
        s = align.apply_kits(self.cfg, self.env, NOW + datetime.timedelta(hours=2))
        self.assertEqual(s['kits']['gardener']['result'], 'installed')

    def test_the_release_goes_before_a_kits_own_options(self):
        self.cfg['kits'][1]['args'] = ['--replace-t3-capacity']
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
        align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(self.boots()[0][1][-3:], ('--sha', SHA[8], '--replace-t3-capacity'))

    def kits_timer(self, last=None, due=None, state='active', service='inactive'):
        """The kits timer as `systemctl show` tells it; last and due in minutes from NOW."""
        at = lambda n: '' if n is None else (  # noqa: E731
            NOW + datetime.timedelta(minutes=n)).strftime('%a %Y-%m-%d %H:%M:%S UTC')
        self.env.timer = (f'NextElapseUSecRealtime={at(due)}\nLastTriggerUSec={at(last)}\nId=fork-align-kits.timer\n'
                          f'ActiveState={state}\n\nId=fork-align-kits.service\nActiveState={service}\n')

    def behind(self, minutes=0):
        """The managed kits the check reports after a tick that many minutes from NOW."""
        align.run(self.cfg, self.env, now=NOW + datetime.timedelta(minutes=minutes))
        return [f['where'] for f in self.findings() if f['id'] == 'align.kit-behind' and f['where'] != 'other']

    def release(self, n):
        self.env.latest, self.env.tip, self.env.branch['commit']['sha'] = n, SHA[n], SHA[n]
        self.env.api_limit = 1
        self.env.boot.update({('gardener', SHA[n]): 0, ('heavy', SHA[n]): 0})

    def test_a_kit_behind_is_no_finding_before_the_kits_timer_had_its_turn(self):
        self.kits_timer(last=-50, due=10)
        self.assertEqual(self.behind(), [])                          # the first run: no history, no kit record
        self.assertIn('waits for the kits timer', align.report(align.run(self.cfg, self.env, now=NOW)))
        self.release(8)
        align.apply_kits(self.cfg, self.env, NOW)
        self.release(9)                                              # tagged while that run was still installing
        self.kits_timer(last=-5, due=-5, service='activating')
        self.assertEqual(self.behind(), [])
        self.kits_timer(last=-5, due=55)                             # the run ended without it: the next one's turn
        self.assertEqual(self.behind(), [])
        self.env.timer = None                                        # systemd does not answer: the time it gave holds
        self.assertEqual(self.behind(), [])
        self.assertEqual([f['where'] for f in self.findings() if f['id'] == 'align.kit-behind'], ['other'])
        # a result from before this rule has no wait: reported, as it was, until the next tick writes a new one
        path = os.path.join(self.tmp, 'state', 'latest.json')
        old = align.read_state(path)
        for k in old['kits']:
            k.pop('waitUntil', None)
        align.write_json(path, old)
        self.assertEqual(len([f for f in self.findings() if f['id'] == 'align.kit-behind']), 3)

    def test_a_kit_still_behind_after_the_kits_timer_ran_is_a_finding(self):
        self.kits_timer(last=-65, due=-10)
        self.assertEqual(self.behind(-20), [])
        self.kits_timer(last=-10, due=-10, service='activating')     # it runs now
        self.assertEqual(self.behind(-9), [])
        self.kits_timer(last=-10, due=50)                            # it ended, and left no record: it failed
        self.assertEqual(self.behind(-5), ['gardener', 'heavy'])
        self.release(8)
        align.apply_kits(self.cfg, self.env, NOW)
        self.assertEqual(self.behind(), [])
        self.env.switch('heavy', SHA[5])                             # the run saw the release, the kit is not on it
        self.assertEqual(self.behind(), ['heavy'])

    def test_a_dead_kits_timer_never_hides_a_kit_behind(self):
        cache = os.path.join(self.tmp, 'state', 'cache.json')
        self.assertEqual(self.behind(), ['gardener', 'heavy'])       # no systemd on this machine
        for state in ('inactive', 'failed'):                         # not installed or off, and failed
            self.kits_timer(last=-5, due=55, state=state)
            self.assertEqual(self.behind(), ['gardener', 'heavy'], state)
        os.unlink(cache)
        self.kits_timer(last=-100, due=-40)                          # on, but its turn passes and it never runs
        align.run(self.cfg, self.env, now=NOW - datetime.timedelta(minutes=50))
        self.release(9)                                              # a newer release does not start the wait again
        self.kits_timer(last=-100, due=20)
        self.assertEqual(self.behind(-5), ['gardener', 'heavy'])
        os.unlink(cache)                                             # and no tick either: the wait in the last
        self.kits_timer(last=-100, due=-40)                          # result ends by itself
        self.assertEqual(self.behind(-50), ['gardener', 'heavy'])

    def test_an_unmanaged_kit_behind_says_it_needs_setup_first(self):
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
        align.apply_kits(self.cfg, self.env, NOW)
        align.run(self.cfg, self.env, now=NOW)
        fix = [f for f in self.findings() if f['id'] == 'align.kit-behind'][0]['fix']
        self.assertIn('"kits"', fix)
        self.assertTrue(fix.startswith('set it up first'), fix)

    def kits_lock(self, target):
        return align.Lock(os.path.join(os.path.dirname(self.cfg['kitsState']), 'kits.lock'), 'kits --apply', target)

    def test_a_run_in_progress_for_the_same_release_is_skipped_not_failed(self):
        out = io.StringIO()
        with self.kits_lock(SHA[8]), mock.patch.object(align, 'load', return_value=self.cfg), \
                mock.patch.object(align, 'Env', return_value=self.env), \
                mock.patch.object(align.os, 'geteuid', return_value=0), contextlib.redirect_stdout(out):
            self.assertEqual(align.main(['kits', '--apply']), 0)
        self.assertIn('skipped, run in progress', out.getvalue())
        self.assertEqual(self.boots(), [])

    def test_a_run_in_progress_for_another_release_is_waited_for(self):
        self.env.boot = {('gardener', SHA[8]): 0, ('heavy', SHA[8]): 0}
        holder = self.kits_lock(SHA[7]).__enter__()
        err = io.StringIO()
        with mock.patch.object(align, '_sleep', lambda s: holder.__exit__(None, None, None)), \
                contextlib.redirect_stderr(err):
            s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertIn(f'waiting for pid {os.getpid()} (fork-align kits --apply {SHA[7][:12]}', err.getvalue())
        self.assertEqual(s['kits']['heavy']['result'], 'installed')

    def test_a_holder_past_its_bound_or_not_a_fork_align_run_is_an_error(self):
        t = [1_000_000.0]
        with mock.patch.object(align, '_clock', lambda: t[0]), \
                mock.patch.object(align, '_sleep', lambda s: t.__setitem__(0, t[0] + s)), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.kits_lock(SHA[7]):
                with self.assertRaisesRegex(align.Unreadable, 'stuck'):
                    align.apply_kits(self.cfg, self.env, NOW)
            fd = os.open(os.path.join(os.path.dirname(self.cfg['kitsState']), 'kits.lock'), os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                with self.assertRaisesRegex(align.Unreadable, 'not a fork-align run'):
                    align.apply_kits(self.cfg, self.env, NOW)
            finally:
                os.close(fd)
        self.assertEqual(self.boots(), [])

    def test_a_release_that_is_not_the_release_branch_tip_installs_nothing(self):
        self.env.tip = SHA[7]
        s = align.apply_kits(self.cfg, self.env, NOW)
        self.assertIn('not the ci-release tip', s['note'])
        self.assertEqual(self.downloads(), [])
        self.assertEqual(self.boots(), [])

    def test_a_dry_run_writes_nothing(self):
        s = align.apply_kits(self.cfg, self.env, NOW, dry_run=True)
        self.assertEqual(s['kits']['heavy']['result'], 'behind')
        self.assertFalse(os.path.exists(self.cfg['kitsState']))
        self.assertEqual(self.boots(), [])


class UserKits(Base):
    """userKits: the release's real checkout-cleanup installer, run by a tick as this user in a temporary home."""

    def setUp(self):
        super().setUp()
        self.cfg['repos'] = []
        self.addCleanup(os.umask, os.umask(0o022))
        home = mock.patch.dict(os.environ, {'HOME': os.path.join(self.tmp, 'home')})
        home.start()
        self.addCleanup(home.stop)
        self.settings = os.path.join(self.tmp, 'home', 'settings.json')
        self.list_kit('checkout-cleanup', '--config', '~/settings.json')
        self.good_settings()
        self.copy = os.path.join(self.tmp, 'home', '.local', 'share', 'fork-kit', 'checkout-cleanup')
        self.env.api = lambda path: self.env.calls.append(('api', path)) or (
            self.env.branch if path == f'repos/{SRC}/branches/ci-release' else {'tag_name': 'v1.0.0'})
        self.env.archive = self.archive
        fake, self.installs, self.stop = self.env.run, [], False
        self.text = {}                  # release -> what its files say when that is not its own sha
        self.common = {}                # release -> what its common/user_kit.py ends with

        def run(args, **kw):
            if not args[3:4] or not args[3].endswith('-user-install'):
                return fake(args, **kw)
            self.installs.append(args[3].split('/fork-kit/')[0][-40:])        # <tmp>/fork-<sha>/fork-kit/...
            if self.stop:
                raise KeyboardInterrupt
            return subprocess.run(args, cwd=kw['cwd'], capture_output=True, text=True)
        self.env.run = run

    def list_kit(self, name, *args):
        self.cfg['userKits'] = align.parse({'source': SRC, 'userKits': [{'dir': name, 'args': list(args)}]},
                                           'test')['userKits']

    def good_settings(self):
        roots = os.path.join(self.tmp, 'checkouts')
        os.makedirs(os.path.dirname(self.settings), exist_ok=True)
        os.makedirs(roots, exist_ok=True)
        align.write_json(self.settings, {'version': 1, 'checkout-cleanup': {
            'roots': [{'path': roots, 'depth': 1}], 't3Databases': []}})

    def archive(self, repo, sha, path, mirror):
        """Each release's checkout-cleanup names that release, or self.text's, in its last line; its tests and README
        always differ."""
        self.env.calls.append(('archive', sha))
        with tarfile.open(path, 'w:gz') as t:
            for part in ('checkout-cleanup/bin', 'common'):
                t.add(os.path.join(os.path.dirname(KIT), part), f'fork-{sha}/fork-kit/{part}',
                      filter=lambda m: None if 'tests' in m.name or '__pycache__' in m.name else m)
            with open(os.path.join(os.path.dirname(KIT), 'checkout-cleanup', 'bin', 'checkout-cleanup'), 'rb') as f:
                data = f.read() + f'# {self.text.get(sha, sha)}\n'.encode()
            with open(os.path.join(os.path.dirname(KIT), 'common', 'user_kit.py'), 'rb') as f:
                shared = f.read() + self.common.get(sha, '').encode()
            for name, content in (('checkout-cleanup/bin/checkout-cleanup', data), ('common/user_kit.py', shared),
                                  ('checkout-cleanup/README.md', sha.encode()),
                                  ('checkout-cleanup/tests/a.test.py', sha.encode())):
                info = tarfile.TarInfo(f'fork-{sha}/fork-kit/{name}')
                info.size = len(content)
                t.addfile(info, io.BytesIO(content))

    def release(self, n):
        self.env.latest, self.env.tip = n, SHA[n]
        self.env.branch = {'protected': True, 'commit': {'sha': SHA[n]}}

    def installed(self):
        with open(os.path.join(self.copy, 'bin', 'checkout-cleanup')) as f:
            return f.read().splitlines()[-1].removeprefix('# ')

    def kit(self, result):
        self.assertEqual(result['errors'], [])
        return result['userKits'][0]

    def test_a_new_release_reaches_a_listed_kit_in_one_tick_and_runs_once(self):
        self.release(7)
        self.assertEqual(self.kit(self.tick())['status'], 'current')      # not there yet: installed
        self.release(8)
        self.assertEqual((self.kit(self.tick())['status'], self.installed()), ('current', SHA[8]))
        calls = len(self.env.calls)
        self.assertEqual(self.kit(self.tick())['sha'], SHA[8])
        self.assertEqual(self.installs, [SHA[7], SHA[8]])
        self.assertNotIn('archive', [c[0] for c in self.env.calls[calls:]])
        self.assertNotIn(f'repos/{SRC}/branches/ci-release', [c[1] for c in self.env.calls[calls:]])
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.copy))), ['checkout-cleanup'])
        # old or empty state, and a copy that is gone: installed once more
        os.unlink(os.path.join(self.tmp, 'state', 'cache.json'))
        self.tick()
        shutil.rmtree(self.copy)
        self.tick()
        self.tick()
        self.assertEqual((self.installs[2:], self.installed()), ([SHA[8], SHA[8]], SHA[8]))

    def test_a_release_that_changes_nothing_in_the_kit_installs_nothing(self):
        self.release(6)
        self.tick()
        self.text = {SHA[n]: SHA[6] for n in (7, 8, 9)}
        self.release(7)
        kit = self.kit(self.tick())
        self.assertEqual((kit['status'], kit['sha'], self.installs), ('current', SHA[7], [SHA[6]]))
        self.common = {SHA[n]: '# changed\n' for n in (8, 9)}        # a shared file the installer uses
        self.release(8)
        self.tick()
        self.assertEqual(self.installs, [SHA[6], SHA[8]])
        with open(os.path.join(self.copy, 'bin', 'checkout-cleanup'), 'a') as f:
            f.write('# by hand\n')                                   # not the copy that install left
        self.release(9)
        self.tick()
        self.assertEqual((self.installs, self.installed()), ([SHA[6], SHA[8], SHA[9]], SHA[6]))

    def test_refused_settings_keep_the_old_copy_and_are_reported_once(self):
        self.release(7)
        self.tick()
        self.release(8)
        with open(self.settings, 'w') as f:
            f.write('{"version": 1}')
        codes = []
        for _ in range(2):
            with mock.patch.object(align, 'load', return_value=self.cfg), \
                    mock.patch.object(align, 'Env', return_value=self.env), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                codes.append(align.main(['tick']))
            self.assertIn('was not installed: checkout-cleanup-user-install: the new copy refused', out.getvalue())
        self.assertEqual((codes, self.installs, self.installed()), ([2, 0], [SHA[7], SHA[8]], SHA[7]))
        self.assertEqual([f['id'] for f in self.findings()], ['align.user-kit-failed'])
        self.release(9)
        self.text = {SHA[9]: SHA[8]}         # the same files as the release that failed: tried again all the same
        self.good_settings()
        self.assertEqual((self.kit(self.tick())['status'], self.installed()), ('current', SHA[8]))
        self.assertEqual(self.findings(), [])

    def test_an_install_stopped_half_way_is_done_again(self):
        self.release(7)
        self.tick()
        self.release(8)
        self.stop = True
        with self.assertRaises(KeyboardInterrupt):
            self.tick()
        self.assertEqual(self.installed(), SHA[7])
        self.stop = False
        self.assertEqual((self.kit(self.tick())['status'], self.installed()), ('current', SHA[8]))

    def two_kits(self, *dirs):
        """Stand-in installers of `dirs`; in every release nightly-audit needs slot-filler. self.broken: releases
        whose slot-filler does not install."""
        self.cfg['userKits'] = align.parse({'source': SRC, 'userKits': [{'dir': d} for d in dirs]}, 'test')['userKits']
        self.broken = set()
        with open(os.path.join(os.path.dirname(KIT), 'nightly-audit', 'user-kit.json'), 'rb') as f:
            needs = f.read()

        def archive(repo, sha, path, mirror):
            self.env.calls.append(('archive', sha))
            files = {'common/a.py': b'', 'nightly-audit/user-kit.json': needs}
            for name in ('nightly-audit', 'slot-filler'):
                fails = name == 'slot-filler' and sha in self.broken
                files[f'{name}/bin/{name}-user-install'] = (
                    f'import os, sys\nif {fails}: sys.exit("no room")\n'
                    f'd = os.path.expanduser("~/.local/share/fork-kit/{name}")\nos.makedirs(d, exist_ok=True)\n'
                    f'open(os.path.join(d, "tool"), "w").write("{self.text.get((name, sha), sha)}")\n').encode()
            with tarfile.open(path, 'w:gz') as t:
                for name, data in files.items():
                    info = tarfile.TarInfo(f'fork-{sha}/fork-kit/{name}')
                    info.size = len(data)
                    t.addfile(info, io.BytesIO(data))
        self.env.archive = archive

        def run(args, **kw):
            self.installs.append(os.path.basename(args[3]).removesuffix('-user-install'))
            return subprocess.run(args, cwd=kw['cwd'], capture_output=True, text=True)
        self.env.run = run

    def states(self):
        """({kit: (status, the release it runs)}, why nightly-audit is not installed) after a tick."""
        result = self.tick()
        self.assertEqual(result['errors'], [])
        return {k['kit']: (k['status'], k['sha']) for k in result['userKits']}, \
            next(k.get('error', '') for k in result['userKits'] if k['kit'] == 'nightly-audit')

    def test_a_kit_is_installed_after_the_one_it_needs_and_waits_while_that_one_is_not_there(self):
        self.two_kits('nightly-audit', 'slot-filler')
        self.release(6)
        self.states()
        self.assertEqual(self.installs, ['slot-filler', 'nightly-audit'])
        self.release(7)
        self.broken = {SHA[7]}
        for _ in range(2):                                          # told why, tried once, no download per tick
            states, why = self.states()
            self.assertEqual(states, {'slot-filler': ('failed', SHA[6]), 'nightly-audit': ('waiting', SHA[6])})
            self.assertEqual(why, 'it needs slot-filler on this release first, and slot-filler is failed')
        self.assertEqual(self.installs[2:], ['slot-filler'])
        self.assertEqual([c[1] for c in self.env.calls if c[0] == 'archive'], [SHA[6], SHA[7]])
        self.assertEqual(sorted(f['id'] for f in self.findings()), ['align.user-kit-failed', 'align.user-kit-waits'])
        self.release(8)
        self.assertEqual(self.states(), ({k: ('current', SHA[8]) for k in ('slot-filler', 'nightly-audit')}, ''))
        self.assertEqual(self.installs[3:], ['slot-filler', 'nightly-audit'])
        self.release(9)                                             # only slot-filler changed, and it does not install
        self.broken, self.text = {SHA[9]}, {('nightly-audit', SHA[9]): SHA[8]}
        self.assertEqual(self.states()[0], {'slot-filler': ('failed', SHA[8]), 'nightly-audit': ('current', SHA[9])})

    def test_a_waiting_kit_goes_on_when_the_reason_is_gone(self):
        self.two_kits('nightly-audit')
        self.release(7)
        self.assertEqual(self.states(), ({'nightly-audit': ('waiting', '')}, 'it needs slot-filler on this release '
                                         'first, and slot-filler is not in userKits'))
        self.assertEqual(self.installs, [])
        self.two_kits('nightly-audit', 'slot-filler')
        self.cfg['holds'] = [{'what': 'kit:slot-filler', 'until': day(3), 'why': 'x'}]
        self.assertIn('slot-filler is held', self.states()[1])
        self.cfg['holds'] = []
        self.assertEqual(self.states()[0], {k: ('current', SHA[7]) for k in ('slot-filler', 'nightly-audit')})
        self.assertEqual(self.installs, ['slot-filler', 'nightly-audit'])

    def test_only_the_protected_tip_runs_never_as_root_or_on_hold(self):
        self.env.branch = {'protected': False, 'commit': {'sha': SHA[8]}}
        self.assertIn('not the protected ci-release tip', self.tick()['errors'][0])
        self.env.branch = {'protected': True, 'commit': {'sha': SHA[7]}}     # the API is a release behind git
        self.assertEqual(self.kit(self.tick())['status'], 'behind')
        self.env.branch['commit']['sha'], self.env.tip = SHA[8], SHA[7]      # the tag is there before the branch
        self.assertEqual(self.kit(self.tick())['status'], 'behind')
        self.env.tip = SHA[8]
        with mock.patch.object(align.os, 'geteuid', return_value=0):
            self.assertIn('root installs no kit of a user', self.tick()['errors'][0])
        self.cfg['holds'] = [{'what': 'kit:checkout-cleanup', 'until': day(3), 'why': 'x'}]
        self.assertEqual(self.kit(self.tick())['status'], 'held')
        self.cfg['holds'] = []
        self.assertEqual(self.kit(align.run(self.cfg, self.env, now=NOW))['status'], 'behind')   # check only reads
        self.assertEqual(self.installs, [])
        self.list_kit('no-such-kit')
        self.assertIn('ci/v8 has no fork-kit/no-such-kit/', self.kit(self.tick())['error'])


class MacKits(Base):
    """userKits on a Mac: the release's real heavy-user-install, run by a tick, in a temporary home that already has a
    heavy installed by hand."""

    def setUp(self):
        super().setUp()
        self.cfg.update(repos=[], userKits=align.parse({'source': SRC, 'userKits': [{'dir': 'heavy'}]},
                                                       'test')['userKits'])
        home = os.path.join(self.tmp, 'home')
        for patch in (mock.patch.dict(os.environ, {'HOME': home}), mock.patch.object(align, 'PLATFORM', 'darwin')):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(os.umask, os.umask(0o022))
        self.base = os.path.join(home, '.local', 'libexec', 'heavy')
        self.env.api = lambda path: self.env.branch if path.endswith('/branches/ci-release') else {'tag_name': 'v1.0.0'}
        self.env.archive = self.archive
        self.rule, self.installs = {}, []       # rule: release -> what ends its capacity rule's folder
        fake = self.env.run

        def run(args, **kw):
            return self.as_mac(args[3:], kw['cwd']) if args[3:4] and args[3].endswith('-user-install') else fake(args, **kw)
        self.env.run = run

    def as_mac(self, argv, cwd):
        self.installs.append(os.path.basename(argv[0]))
        mac = ('import runpy, sys; sys.platform = "darwin"; sys.argv = sys.argv[1:]; '
               'runpy.run_path(sys.argv[0], run_name="__main__")')
        return subprocess.run([sys.executable, '-I', '-B', '-c', mac, *argv], cwd=cwd, capture_output=True, text=True)

    def archive(self, repo, sha, path, mirror):
        repository = os.path.dirname(os.path.dirname(KIT))
        with tarfile.open(path, 'w:gz') as t:
            for part in ('fork-kit/heavy', 'fork-kit/common', 'packages/shared/src/capacity'):
                t.add(os.path.join(repository, part), f'fork-{sha}/{part}',
                      filter=lambda m: None if '/tests' in m.name or '__pycache__' in m.name else m)
            data = self.rule.get(sha, '').encode()
            info = tarfile.TarInfo(f'fork-{sha}/packages/shared/src/capacity/note.json')
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))

    def release(self, n):
        self.env.latest, self.env.tip = n, SHA[n]
        self.env.branch = {'protected': True, 'commit': {'sha': SHA[n]}}
        result = self.tick()
        self.assertEqual(result['errors'], [])
        return result['userKits'][0]

    def in_use(self):
        return os.path.basename(os.readlink(os.path.join(self.base, 'current')))

    def test_a_heavy_installed_by_hand_follows_releases_and_a_hold_stops_it(self):
        repository = os.path.dirname(os.path.dirname(KIT))
        by_hand = self.as_mac([os.path.join(repository, 'fork-kit/heavy/bin/heavy-user-install'), '--sha', SHA[1]], '/')
        self.assertEqual((by_hand.returncode, self.in_use()), (0, SHA[1]), by_hand.stderr)
        self.cfg['holds'] = [{'what': 'kit:heavy', 'until': day(3), 'why': 'the T3 server here is too old for it'}]
        self.assertEqual((self.release(5)['status'], self.in_use(), len(self.installs)), ('held', SHA[1], 1))
        self.cfg['holds'][0]['until'] = day(-1)                     # the hold ended
        self.assertEqual((self.release(5)['status'], self.in_use()), ('current', SHA[5]))
        self.assertEqual(sorted(os.listdir(os.path.join(self.base, 'versions'))), [SHA[1], SHA[5]])    # the way back
        self.assertEqual((self.release(6)['sha'], self.in_use(), len(self.installs)), (SHA[6], SHA[5], 2))   # no change
        self.rule = {SHA[7]: 'x'}                                   # only the capacity rule, outside the kit's folder
        self.assertEqual((self.release(7)['status'], self.in_use()), ('current', SHA[7]))
        os.unlink(os.path.join(self.base, 'current'))               # the copy in use is gone
        self.assertEqual((self.release(7)['status'], self.in_use()), ('current', SHA[7]))

    def test_settings_that_leave_a_mac_behind_are_refused(self):
        both = [{'dir': 'heavy'}, {'dir': 'gardener'}]
        for more, words in (({'userKits': both[:1]}, 'must list "gardener"'),
                            ({'userKits': both, 'kits': [{'dir': 'heavy'}]}, 'on macOS list each kit in "userKits"'),
                            ({'userKits': both, 'gh': '/no/such/gh'}, '/no/such/gh is not found on PATH'),
                            ({'userKits': both, 'gh': sys.executable, 'git': sys.executable}, '')):
            with self.subTest(words=words):
                problem = align.settings_problem(align.parse({'source': SRC, **more}, 'test'))
                self.assertIn(words, problem)
                self.assertEqual(bool(problem), bool(words))
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(align.main(['kits', '--apply']), 1)
        self.assertIn('list it in "userKits"', err.getvalue())


class Mirror(unittest.TestCase):
    """The real Env.archive and Env.keep: git fetches a release into a mirror from a local stand-in for GitHub."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='align-mirror-')
        src = os.path.join(self.tmp, 'github', SRC)
        self.git = lambda *a, cwd=src: subprocess.run(['git', *a], cwd=cwd, check=True, capture_output=True,
                                                      text=True).stdout.strip()
        os.makedirs(src)
        self.git('init', '--quiet', '--initial-branch=ci-release')
        self.sha = []
        for n in (1, 2):
            os.makedirs(os.path.join(src, 'fork-kit', 'common'), exist_ok=True)
            with open(os.path.join(src, 'fork-kit', 'common', 'bootstrap.sh'), 'w') as f:
                f.write(f'#!/bin/sh\n# release {n}\n')
            self.git('add', '-A')
            self.git('-c', 'user.name=t', '-c', 'user.email=t@example.com', 'commit', '--quiet', '-m', f'r{n}')
            self.sha.append(self.git('rev-parse', 'HEAD'))
        self.git('config', 'uploadpack.allowAnySHA1InWant', 'true')   # as GitHub answers a want of any commit
        patch = mock.patch.object(align, 'GITHUB', 'file://' + os.path.join(self.tmp, 'github') + '/')
        patch.start()
        self.addCleanup(patch.stop)
        self.env = align.Env({'gh': 'gh', 'git': 'git'})
        self.ran = []
        run = self.env.run
        self.env.run = lambda args, **kw: self.ran.append(args[3] if args[1] == '--git-dir' else args[1]) or \
            run(args, **kw)
        self.mirror = os.path.join(self.tmp, 'mirror.git')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def archive(self, sha):
        path = os.path.join(self.tmp, f'{sha}.tar.gz')
        self.env.archive(SRC, sha, path, self.mirror)
        with tarfile.open(path) as t:
            return t.extractfile(f'fork-{sha}/fork-kit/common/bootstrap.sh').read().decode()

    def test_each_release_is_fetched_once_and_only_its_ref_is_kept(self):
        self.assertEqual(self.archive(self.sha[0]), '#!/bin/sh\n# release 1\n')
        self.assertEqual(os.stat(self.mirror).st_mode & 0o777, 0o700)
        self.ran.clear()
        self.archive(self.sha[0])                                   # runs again: nothing fetched
        self.assertNotIn('fetch', self.ran)
        self.assertEqual(self.archive(self.sha[1]), '#!/bin/sh\n# release 2\n')
        self.assertIn('fetch', self.ran)
        self.env.keep(self.mirror, {self.sha[1]})
        refs = self.git('--git-dir', self.mirror, 'for-each-ref', '--format=%(refname)', cwd=self.tmp)
        self.assertEqual(refs, f'refs/releases/{self.sha[1]}')
        self.assertEqual(self.git('--git-dir', self.mirror, 'config', 'gc.autoDetach', cwd=self.tmp), 'false')

    def test_an_empty_half_made_or_damaged_mirror_is_made_again(self):
        os.makedirs(self.mirror)                                    # empty
        os.makedirs(self.mirror + '.new/objects')                   # an init that stopped half-way
        self.assertIn('release 1', self.archive(self.sha[0]))
        self.assertFalse(os.path.exists(self.mirror + '.new'))
        blob = self.git('rev-parse', f'{self.sha[0]}:fork-kit/common/bootstrap.sh')
        os.unlink(os.path.join(self.mirror, 'objects', blob[:2], blob[2:]))   # damaged: the commit is there, a file not
        with self.assertRaisesRegex(align.Unreadable, 'git'):
            self.archive(self.sha[0])
        self.assertFalse(os.path.exists(self.mirror))               # the next run starts again
        self.assertIn('release 1', self.archive(self.sha[0]))

    def test_a_failed_fetch_is_an_error_and_keeps_a_sound_mirror(self):
        self.archive(self.sha[0])
        with self.assertRaisesRegex(align.Unreadable, f'git fetch {SRC} {"f" * 12}'):
            self.archive('f' * 40)                                  # not on the server
        self.assertEqual(self.git('--git-dir', self.mirror, 'for-each-ref', '--format=%(refname)', cwd=self.tmp),
                         f'refs/releases/{self.sha[0]}')


class Config(unittest.TestCase):

    def test_what_it_refuses(self):
        for bad, text in (({'source': SRC, 'x': 1}, "unknown key 'x'"),
                          ({'source': SRC, 'holds': [{'what': APP, 'why': 'x'}]}, '"until" is missing'),
                          ({'source': SRC, 'kits': [{'dir': 'heavy', 'args': ['--sha']}]}, 'set by fork-align'),
                          ({'source': SRC, 'repos': [{'repo': APP}, {'repo': APP}]}, 'given twice'),
                          ({'source': SRC, 'userKits': [{'dir': 'gh-cache'}] * 2}, 'given twice'),
                          ({'source': SRC, 'userKits': [{'dir': 'gh-cache', 'args': ['--uninstall']}]}, 'not uninstall'),
                          ({'source': 'nope'}, 'OWNER/NAME')):
            with self.subTest(text=text):
                with self.assertRaises(align.MachineFileError) as e:
                    align.parse(bad, 'test')
                self.assertIn(text, str(e.exception))

    def test_windows_is_refused_in_plain_words(self):
        as_windows = ('import os, runpy, sys; os.name = "nt"; sys.argv = sys.argv[1:]; '
                      'runpy.run_path(sys.argv[0], run_name="__main__")')
        r = subprocess.run([sys.executable, '-I', '-B', '-c', as_windows, os.path.join(KIT, 'bin', 'fork-align'), 'tick'],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (1, ''))
        self.assertRegex(r.stderr, r'\Afork-align: it does not run on Windows yet\. Nothing was changed\. .*\n\Z')


if __name__ == '__main__':
    unittest.main(verbosity=2)
