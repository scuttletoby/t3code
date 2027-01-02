"""issues-named-guard: a pull request body gets the "Issues named" check (fork-ci/actions/issue-state) when it is
written. Each test makes a clone whose origin/main holds this checkout's check code, and a fake gh on PATH that
answers the check's one GraphQL query (or fails, as without a network). The same guard keeps the pictures with a
question about a look (#3435): the Visual tests, with the same fake gh. No network, no real GitHub.
Run: python3 fork-kit/agent-guards/tests/issues-named.test.py
"""
import json, os, shutil, subprocess, sys, tempfile, unittest
from unittest import mock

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

    def test_a_copy_without_the_visual_module_blocks_nothing_and_keeps_this_check(self):
        """State: an install cut short, or changed by hand (#3435)."""
        kit = os.path.join(self.tmp, 'kit')
        for d in ('bin', 'lib'):
            shutil.copytree(os.path.join(fx.KIT, d), os.path.join(kit, d), ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(os.path.join(ROOT, 'fork-kit', 'common'), os.path.join(kit, 'common'),
                        ignore=shutil.ignore_patterns('__pycache__', 'tests'))
        os.remove(os.path.join(kit, 'lib', 'agent_guards', 'visualq.py'))
        machine = fx.own_machine(self.tmp, {'issuesNamed': {
            'repos': [{'repo': 'o/r', 'config': '.github/issues.json'}], 'visualRepos': ['o/r']}})

        def run(event):
            with mock.patch.object(fx, 'LIB', os.path.join(kit, 'lib')):
                return fx.run_hook(HOOK, dict(event, cwd=self.clone), machine, env=self.env,
                                   hook=os.path.join(kit, 'bin', HOOK))
        bash = {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash'}
        self.assertIn('it has no step S9', run({**bash, 'tool_input': {
            'command': f"gh pr create --title t --body '{BAD}'"}}).stderr)
        for event in ({**bash, 'tool_input': {'command': 'ls'}}, {'hook_event_name': 'Stop', 'last_assistant_message': LINK}):
            with self.subTest(event):
                r = run(event)
                self.assertEqual((r.returncode, r.stdout), (1, ''))   # 1: Claude Code shows it and goes on
                self.assertIn('visualq', r.stderr)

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


ASKED = ['question:visual', 'status:needs-owner-decision']
LINK = 'Is this good? [#5](https://github.com/o/r/issues/5)'
SHOT = '![the dark look](https://example.invalid/dark.png)'


class Visual(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='visual-question-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        with open(os.path.join(self.tmp, 'gh'), 'w') as f:
            f.write(FAKE_GH)
        os.chmod(os.path.join(self.tmp, 'gh'), 0o755)
        self.calls, self.answer = os.path.join(self.tmp, 'calls'), os.path.join(self.tmp, 'answer.json')
        self.transcript = os.path.join(self.tmp, 'session.jsonl')
        self.env = dict(os.environ, HOME=self.tmp, PATH=f'{self.tmp}:{os.environ["PATH"]}', GH_CALLS=self.calls,
                        GH_ANSWER=self.answer)
        self.env.pop('GH_REPO', None)
        self.machine = fx.own_machine(self.tmp, {'issuesNamed': {'visualRepos': ['o/r']}})
        self.turn()
        self.issue(ASKED)

    def issue(self, labels, state='OPEN', body=''):
        """What GitHub says of o/r#5 from now on, with nothing kept of an earlier answer."""
        shutil.rmtree(os.path.join(self.tmp, '.cache'), True)
        with open(self.answer, 'w') as f:
            json.dump({'data': {'r0': {'i5': {'__typename': 'Issue', 'state': state, 'body': body,
                                             'labels': {'nodes': [{'name': n} for n in labels]}}}}}, f)

    def turn(self, *tools, failed=False):
        """A transcript: an older turn that showed a picture, then a message and this turn's tool calls."""
        def call(i, name, tool_input, error=False):
            return [{'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': i, 'name': name,
                                                                   'input': tool_input}]}},
                    {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': i, 'content': 'x',
                                                              'is_error': error}]}}]
        entries = call('old', 'mcp__t3-code__html_render', {}) + [{'type': 'user', 'message': {'content': 'go on'}}]
        for n, (name, tool_input) in enumerate(tools):
            entries += call(f't{n}', name, tool_input, failed)
        with open(self.transcript, 'w') as f:
            f.write(''.join(json.dumps(e) + '\n' for e in entries) + '{"cut')

    def run_hook(self, event, **env):
        open(self.calls, 'w').close()
        r = fx.run_hook(HOOK, dict(event, cwd=self.tmp), self.machine, env=dict(self.env, **env))
        with open(self.calls) as f:
            return r, len(f.read().splitlines())

    def stop(self, reply, active=False, **env):
        """(the answer, GitHub calls) of the end of a turn with this reply; the answer: a dict, {} when it just ends."""
        r, reads = self.run_hook({'hook_event_name': 'Stop', 'stop_hook_active': active, 'last_assistant_message': reply,
                                  'transcript_path': self.transcript}, **env)
        self.assertEqual((r.returncode, r.stderr), (0, ''))
        return json.loads(r.stdout or '{}'), reads

    def test_a_reply_that_links_a_visual_question_without_a_picture_goes_back_once(self):
        out, reads = self.stop(LINK)
        self.assertEqual((out['decision'], reads), ('block', 1))
        for said in ('o/r#5', 'question:visual', 'Dark pictures first (#3373)'):
            self.assertIn(said, out['reason'])
        self.assertEqual(self.stop(LINK, active=True), ({}, 0))
        for hidden in (f'{LINK}\n```\n{SHOT}\n```', f'{LINK} `{SHOT}`', f'{LINK} [the pictures](https://example.invalid)'):
            with self.subTest(hidden):
                self.assertEqual(self.stop(hidden)[0]['decision'], 'block')

    def test_a_reply_with_its_picture_passes(self):
        for reply in (f'{LINK}\n{SHOT}', f'{LINK}\n![a [new] look](/tmp/shot.png)'):
            with self.subTest(reply):
                self.assertEqual(self.stop(reply), ({}, 0))
        for name, tool_input in (('mcp__t3-code__html_render', {}), ('mcp__t3-code__send_to_user', {'message': SHOT})):
            with self.subTest(name):
                self.turn((name, tool_input))
                self.assertEqual(self.stop(LINK)[0], {})
        self.turn(('mcp__t3-code__html_render', {}), failed=True)   # nothing was shown
        self.assertEqual(self.stop(LINK)[0]['decision'], 'block')

    def test_a_question_without_the_label_is_untouched_and_read_once_for_a_while(self):
        for labels, state in ((ASKED[1:], 'OPEN'), (ASKED[:1], 'OPEN'), (ASKED, 'CLOSED')):
            with self.subTest(labels, state=state):
                self.issue(labels, state)
                self.assertEqual(self.stop(LINK), ({}, 1))
                self.assertEqual(self.stop(LINK), ({}, 0))
        for reply in ('Done.', 'See #5', 'https://github.com/other/repo/issues/5', 'https://github.com/o/r/pull/5'):
            with self.subTest(reply):
                self.assertEqual(self.stop(reply), ({}, 0))

    def test_without_an_answer_from_github_the_turn_ends_and_says_so(self):
        for text in ('', '{"data": null}', '{"data": {"r0": {"i5": null}}}', '{"data": {"r0": {"i5": {"__typename": "Issue"}}}}'):
            with self.subTest(text):
                with open(self.answer, 'w') as f:
                    f.write(text)
                out, _ = self.stop(LINK)
                self.assertEqual(list(out), ['systemMessage'])
                self.assertIn('not checked', out['systemMessage'])
        self.assertIn('not checked', self.stop(LINK, GH_DOWN='1')[0]['systemMessage'])
        self.issue(ASKED)
        self.assertEqual(self.stop(LINK)[0]['decision'], 'block')   # no "not known" was kept
        cache = os.path.join(self.tmp, '.cache/agent-guards/visual')
        with open(os.path.join(cache, os.listdir(cache)[0]), 'w') as f:
            f.write('{"version": 1, "iss')   # cut half-way
        self.assertEqual(self.stop(LINK)[0]['decision'], 'block')

    def test_the_label_needs_a_picture_in_the_issue(self):
        def bash(command, **env):
            return self.run_hook({'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_input': {'command': command}},
                                 **env)
        create = 'gh issue create -R o/r --title t --label question:visual,type:bug'
        edit = 'gh issue edit 5 -R o/r --add-label question:visual'
        for command in (f"{create} --body 'The pictures are in the chat.'", create,
                        f"{create} --body '![on my disk](/tmp/a.png)'", f"{edit} --body 'none'", edit):
            with self.subTest(command):
                r, _ = bash(command)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn('has no picture', r.stderr)
                self.assertIn('Dark pictures first (#3373)', r.stderr)
        for command in (f"{create} --body '{SHOT}'", f"{create} --body '<img width=\"9\" src=\"https://x.invalid/a\" />'",
                        "gh issue create -R o/r --title t --label type:bug --body x", 'gh issue edit 5 -R o/r --add-label x',
                        f"{create.replace('o/r', 'other/repo')} --body x", 'gh issue list -R o/r --label question:visual'):
            with self.subTest(command):
                r, reads = bash(command)
                self.assertEqual((r.returncode, r.stdout, r.stderr, reads), (0, '', '', 0))
        for command, env in ((f'{create} --body "$BODY"', {}), (edit, {'GH_DOWN': '1'}), (edit.replace('5', '$N'), {})):
            with self.subTest(command):
                r, _ = bash(command, **env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn('not checked', json.loads(r.stdout)['systemMessage'])
        self.issue([], body=SHOT)
        self.assertEqual(self.stop(LINK), ({}, 1))
        self.assertEqual(bash(edit)[0].returncode, 0)
        self.assertEqual(self.stop(LINK)[1], 1)   # asked again: the kept answer is older than the label

    def test_the_create_issue_tool_needs_it_too(self):
        for body, code in (({}, 2), ({'body': 'see the chat'}, 2), ({'body': SHOT}, 0)):
            with self.subTest(body):
                r, reads = self.run_hook({'hook_event_name': 'PreToolUse', 'tool_name': 'mcp__t3-code__create_issue',
                                          'tool_input': {'title': 't', 'labels': ['question:visual'], **body}})
                self.assertEqual((r.returncode, reads), (code, 0), r.stderr)


if __name__ == '__main__':
    unittest.main()
