"""issues-named-guard: a pull request body gets the "Issues named" check (fork-ci/actions/issue-state) when it is
written. Each test makes a clone whose origin/main holds this checkout's check code, and a fake gh on PATH that
answers the check's one GraphQL query (or fails, as without a network). No network, no real GitHub.
Run: python3 fork-kit/agent-guards/tests/issues-named.test.py
"""
import json, os, shutil, subprocess, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import guards_fixture as fx  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(fx.KIT))
HOOK = 'issues-named-guard'
ISSUE = {'__typename': 'Issue', 'number': 5, 'title': 'Issue 5', 'state': 'OPEN', 'stateReason': None,
         'createdAt': '2026-11-01T10:00:00Z', 'lastEditedAt': None, 'repository': {'nameWithOwner': 'o/r'},
         'labels': {'nodes': []}, 'timelineItems': {'nodes': []},
         'body': '<!-- issue-state -->\n**State**\n- [x] S1 The parser (#90)\n- [ ] S2 The check\n<!-- /issue-state -->\n'}
PULL = {'number': 7, 'title': 't', 'body': '', 'author': {'__typename': 'User', 'login': 'a'}, 'headRefName': 'work',
        'state': 'OPEN'}
FAKE_GH = '''#!/bin/sh
echo "$*" >> "$GH_CALLS"
[ -n "$GH_DOWN" ] && { echo 'error connecting to api.github.com' >&2; exit 1; }
case "$*" in *'object(oid:'*) cat "$GH_BLOBS"; exit;; esac
cat "$GH_ANSWER"
'''
BAD = '## Issues\nPart of #5: done S9'
GOOD = '## Issues\nPart of #5: done S2 (the check)'


def git(where, *args):
    subprocess.run(['git', '-C', where, *args], check=True, capture_output=True)


class Guard(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='issues-named-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clone = os.path.join(self.tmp, 'clone')
        for d in ('fork-ci/actions/issue-state', 'fork-ci/actions/root-cause'):
            shutil.copytree(os.path.join(ROOT, d), os.path.join(self.clone, d),
                            ignore=shutil.ignore_patterns('__pycache__'))
        os.makedirs(os.path.join(self.clone, '.github'))
        with open(os.path.join(self.clone, '.github', 'issues.json'), 'w') as f:
            json.dump({'state': {'mode': 'require', 'requireFrom': 1, 'mergedSince': '2026-12-01'}}, f)
        git(self.tmp, 'init', '-q', '-b', 'work', self.clone)
        git(self.clone, 'add', '-A')
        git(self.clone, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'main')
        git(self.clone, 'remote', 'add', 'origin', 'https://github.com/o/r.git')
        git(self.clone, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        bin_dir = os.path.join(self.tmp, 'fakebin')
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, 'gh'), 'w') as f:
            f.write(FAKE_GH)
        os.chmod(os.path.join(bin_dir, 'gh'), 0o755)
        self.answer, self.calls = os.path.join(self.tmp, 'answer.json'), os.path.join(self.tmp, 'calls')
        with open(self.answer, 'w') as f:
            json.dump({'data': {'repository': {'nameWithOwner': 'o/r', 'i5': ISSUE, 'pullRequest': PULL}}}, f)
        self.env = dict(os.environ, HOME=self.tmp, PATH=f'{bin_dir}:{os.environ["PATH"]}', GH_CALLS=self.calls,
                        GH_ANSWER=self.answer)
        self.env.pop('GH_REPO', None)
        self.machine = fx.own_machine(self.tmp, {'issuesNamed': {'repos': [{'repo': 'o/r', 'config': '.github/issues.json'}]}})

    def run_bash(self, command, **env):
        open(self.calls, 'w').close()
        r = fx.run_hook(HOOK, {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'cwd': self.clone,
                               'tool_input': {'command': command}}, self.machine, env=dict(self.env, **env))
        with open(self.calls) as f:
            return r, len(f.read().splitlines())

    def test_a_body_that_fails_the_check_is_refused_with_its_words_and_one_read(self):
        r, reads = self.run_bash(f"gh pr create --title t --body \"$(cat <<'EOF'\n{BAD}\nEOF\n)\"")
        self.assertEqual((r.returncode, reads), (2, 1), r.stderr)
        self.assertIn('#5: it has no step S9. Its open steps: S2 The check', r.stderr)
        self.assertIn('Part of #N: done S1, S3', r.stderr)
        r, reads = self.run_bash(f"gh pr create --title t --body '{GOOD}'")
        self.assertEqual((r.returncode, r.stdout, reads), (0, '', 1), r.stderr)

    def test_the_check_comes_from_origin_main_not_the_worktree(self):
        with open(os.path.join(self.clone, 'fork-ci/actions/issue-state/issue_state.py'), 'w') as f:
            f.write('raise SystemExit(0)\n')   # a branch that broke the check: CI runs main's
        body = os.path.join(self.clone, 'body.md')
        r, _ = self.run_bash(f"printf '%s' '{BAD}' > {body} && gh pr edit 7 --body-file {body}")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn('origin/main', r.stderr)

    def test_what_cannot_be_checked_here_runs_with_one_line(self):
        for command, env, said in (
                (f'gh pr create --title t --body "$BODY"', {}, 'not known whole'),
                (f"gh pr create --title t --body '{BAD}'", {'GH_DOWN': '1'}, 'could not run')):
            with self.subTest(command):
                r, _ = self.run_bash(command, **env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(said, json.loads(r.stdout)['systemMessage'])
                self.assertIn('CI still checks it', json.loads(r.stdout)['hookSpecificOutput']['additionalContext'])
        shutil.rmtree(os.path.join(self.clone, '.git'))
        r, reads = self.run_bash(f"gh pr create -R o/r --title t --body '{BAD}'")
        self.assertEqual((r.returncode, reads), (0, 0), r.stderr)
        self.assertIn('no clone of o/r here', json.loads(r.stdout)['systemMessage'])

    def test_a_blob_less_clone_reads_the_checks_files_without_a_fetch(self):
        """#2556 S3: a blob-less clone lacks the check's files at origin/main once main moves on. `git archive` fetched
        them into the clone first, past its time limit on a slow link (here an upload-pack that takes 11 s), and the
        body went through unchecked. The exact blobs are read from GitHub instead: no fetch, the body is checked."""
        server, partial = os.path.join(self.tmp, 'server.git'), os.path.join(self.tmp, 'partial')
        git(self.tmp, 'clone', '-q', '--bare', self.clone, server)
        git(server, 'update-ref', 'refs/heads/main', 'refs/heads/work')
        git(server, 'config', 'uploadpack.allowFilter', 'true')
        git(server, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
        trips, slow = os.path.join(self.tmp, 'round-trips'), os.path.join(self.tmp, 'slow-upload-pack')
        with open(slow, 'w') as f:
            f.write(f'#!/bin/sh\necho x >> {trips}\nsleep 11\nexec git upload-pack "$@"\n')
        os.chmod(slow, 0o755)
        git(self.tmp, 'clone', '-q', '--no-checkout', '--filter=blob:none', f'file://{server}', partial)
        for key, value in (('remote.origin.uploadpack', slow), ('remote.origin.url', 'https://github.com/o/r.git'),
                           (f'url.file://{server}.insteadOf', 'https://github.com/o/r.git')):
            git(partial, 'config', key, value)
        listed = subprocess.run(['git', '-C', server, 'ls-tree', '-r', '--name-only', 'main', '--',
                                 'fork-ci/actions/issue-state', 'fork-ci/actions/root-cause', '.github/issues.json'],
                                check=True, capture_output=True, text=True).stdout.split()
        blobs = {}
        for i, path in enumerate(sorted(listed)):
            with open(os.path.join(self.clone, path), encoding='utf-8') as f:
                blobs[f'f{i}'] = {'text': f.read(), 'isTruncated': False}
        with open(os.path.join(self.tmp, 'blobs.json'), 'w') as f:
            json.dump({'data': {'repository': blobs}}, f)
        self.env['GH_BLOBS'] = os.path.join(self.tmp, 'blobs.json')
        self.clone = partial
        open(trips, 'w').close()
        r, reads = self.run_bash(f"gh pr create --title t --body '{BAD}'")
        self.assertEqual((r.returncode, reads), (2, 2), r.stderr + r.stdout)
        self.assertIn('it has no step S9', r.stderr)
        with open(trips) as f:
            self.assertEqual(f.read(), '')   # nothing fetched into the clone
        r, _ = self.run_bash(f"gh pr create --title t --body '{GOOD}'", GH_BLOBS=self.answer)   # no blobs answer
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('could not be read from GitHub', json.loads(r.stdout)['systemMessage'])

    def test_a_new_pull_request_people_can_use_needs_its_machines_before_it_is_opened(self):
        config = os.path.join(self.clone, '.github', 'issues.json')
        with open(config) as f:
            c = json.load(f)
        with open(config, 'w') as f:
            json.dump({**c, 'machines': {'kinds': ['Mac', 'Linux']}}, f)

        def commit(path):
            with open(os.path.join(self.clone, path), 'w') as f:
                f.write('x')
            git(self.clone, 'add', '-A')
            git(self.clone, '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', path)
        commit('before.ts')
        git(self.clone, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
        commit('readme.md')
        create = "gh pr create --title t --body '%s'"
        self.assertEqual(self.run_bash(create % GOOD)[0].returncode, 0)   # documentation only
        commit('app.ts')
        r, reads = self.run_bash(create % GOOD)
        self.assertEqual((r.returncode, reads), (2, 1), r.stderr)
        self.assertIn('no `## Machines` section (needed because this changes app.ts)', r.stderr)
        said = GOOD + '\n## Machines\n- Mac: refuses: "Not on a Mac."\n- Linux: works: the unit tests passed here\n'
        self.assertEqual(self.run_bash(create % said)[0].returncode, 0)
        git(self.clone, 'update-ref', 'refs/remotes/origin/parent', 'HEAD')
        commit('more.md')   # stacked on a branch that changed the app: only its own files count
        self.assertEqual(self.run_bash(create % GOOD + ' --base parent')[0].returncode, 0)
        self.assertEqual(self.run_bash(f"gh pr edit work --body '{GOOD}'")[0].returncode, 0)   # may be an older one: CI

    def test_another_repository_or_a_body_left_alone_is_not_checked(self):
        for command in (f"gh pr create -R other/repo --title t --body '{BAD}'", 'gh pr edit 7 --add-label x',
                        'gh pr view 7', f"gh pr create --web --body '{BAD}'"):
            with self.subTest(command):
                r, reads = self.run_bash(command)
                self.assertEqual((r.returncode, r.stdout, r.stderr, reads), (0, '', '', 0))

    def test_t3s_pull_request_tools_are_checked_too(self):
        for name, extra in (('mcp__t3-code__pull_request_create', {'title': 't'}),
                            ('mcp__t3-code__pull_request_update', {'number': 7})):
            with self.subTest(name):
                r = fx.run_hook(HOOK, {'hook_event_name': 'PreToolUse', 'tool_name': name, 'cwd': self.clone,
                                       'tool_input': {'body': BAD, **extra}}, self.machine, env=self.env)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn('it has no step S9', r.stderr)
        self.assertEqual(fx.wiring.PR_BODY_MATCHER, fx.load_hook(HOOK).PR_TOOL.pattern)


if __name__ == '__main__':
    unittest.main()
