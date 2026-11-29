"""root_cause.py and its action: a bug-fix pull request names its cause (file:line) and its regression test. Every
case runs the script's cli against a fake `gh` that serves a pull request, its linked issues and its changed files.
Run: python3 fork-ci/actions/root-cause/root_cause.test.py
"""
import json, os, re, sys, tempfile, unittest

import yaml

sys.dont_write_bytecode = True   # the tests import root_cause.py: leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import root_cause as rc   # noqa: E402

REPO = 'o/r'
GOOD = '''Fixes #5

## Cause

The cache key left out the branch, at `apps/server/src/cache.ts:42`.

## Regression test

`apps/server/src/cache.test.ts`, red on the old code.
'''


class Result:
    def __init__(self, code=0, stdout='', stderr=''):
        self.returncode, self.stdout, self.stderr = code, stdout, stderr


class FakeGh:
    """Serves repos/o/r/pulls/7, its files and the issues given; records every call."""

    def __init__(self, body, issues=None, files=('apps/server/src/cache.ts', 'apps/server/src/cache.test.ts'),
                 pr_labels=(), fail=()):
        self.body, self.issues, self.files, self.pr_labels, self.fail = body, issues or {}, files, pr_labels, fail
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        path = next(a for a in args[1:] if a.startswith('repos/'))
        if any(f in path for f in self.fail):
            return Result(1, stderr='gh: Server Error (HTTP 502)')
        if path == f'repos/{REPO}/pulls/7':
            return Result(stdout=json.dumps({'body': self.body, 'labels': [{'name': n} for n in self.pr_labels]}))
        if path.startswith(f'repos/{REPO}/pulls/7/files'):
            assert '--paginate' in args
            return Result(stdout=''.join(json.dumps(f) + '\n' for f in self.files))
        m = re.fullmatch(rf'repos/{REPO}/issues/([0-9]+)', path)
        if m and int(m.group(1)) in self.issues:
            return Result(stdout=json.dumps(self.issues[int(m.group(1))]))
        return Result(1, stderr='gh: Not Found (HTTP 404)')


def bug(title='Cache serves another branch', *labels):
    return {'title': title, 'labels': [{'name': n} for n in (labels or ('type:bug',))]}


def read(path):
    if not os.path.exists(path):
        return ''
    with open(path, encoding='utf-8') as f:
        return f.read()


def run(gh, *extra):
    with tempfile.TemporaryDirectory() as d:
        env = {'GITHUB_OUTPUT': os.path.join(d, 'out'), 'GITHUB_STEP_SUMMARY': os.path.join(d, 'sum')}
        lines = []
        code = rc.cli(['--repo', REPO, '--pr', '7', *extra], env=env, gh=gh, out=lines.append)
        outputs = dict(line.partition('=')[::2] for line in read(env['GITHUB_OUTPUT']).splitlines())
        summary = read(env['GITHUB_STEP_SUMMARY'])
    return code, outputs, lines, summary


class WhichPullRequestsAreBugFixes(unittest.TestCase):
    def test_a_pull_request_that_links_no_bug_issue_is_not_checked(self):
        gh = FakeGh('Part of #5\n\nAdds a setting.', {5: bug('Add a setting', 'type:feature')})
        code, out, _, summary = run(gh, '--mode', 'require')
        self.assertEqual((code, out['status'], out['missing'], out['issues']), (0, 'not-a-fix', '[]', '[]'))
        self.assertFalse(any('/files' in a for c in gh.calls for a in c), 'files are read only for a bug fix')
        self.assertIn('nothing to check', summary)

    def test_each_linking_form_of_this_repository_counts(self):
        for body in ('Fixes #5', 'closes: #5', 'Resolves o/r#5', 'Part of #5', 'Fixed https://github.com/o/r/issues/5',
                     'Part of #9, #5', 'Fixes #9 and #5', 'PART OF #5'):
            with self.subTest(body=body):
                gh = FakeGh(body, {5: bug(), 9: bug('Docs', 'type:docs')})
                code, out, _, _ = run(gh, '--mode', 'require')
                self.assertEqual((code, out['status'], out['issues']), (1, 'lacking', '[5]'))

    def test_links_that_do_not_count(self):
        for body in ('See #5', 'Fixes other/repo#5', 'Fixes https://github.com/other/repo/issues/5', 'prefixes #5',
                     '```\nFixes #5\n```', '<!-- Fixes #5 -->', 'Fixes #6'):
            with self.subTest(body=body):
                gh = FakeGh(body, {5: bug(), 6: dict(bug(), pull_request={'url': 'x'})})
                code, out, _, _ = run(gh, '--mode', 'require')
                self.assertEqual((code, out['status']), (0, 'not-a-fix'))

    def test_a_flaky_test_issue_and_the_pull_requests_own_label_make_a_bug_fix(self):
        for gh, extra, issues in (
                (FakeGh('Fixes #5', {5: bug('Flaky: ws reconnect test', 'type:test')}), (), '[5]'),
                (FakeGh('Fixes #5', {5: bug('A test flakes on Windows', 'type:test')}), (), '[5]'),
                (FakeGh('No link.', pr_labels=('Bug',)), (), '[7]'),
                (FakeGh('Fixes #5', {5: bug('x', 'Regression')}), ('--labels', 'regression, other'), '[5]')):
            with self.subTest(body=gh.body, labels=gh.pr_labels, extra=extra):
                code, out, _, _ = run(gh, '--mode', 'require', *extra)
                self.assertEqual((code, out['status'], out['issues']), (1, 'lacking', issues))
        code, out, _, _ = run(FakeGh('Fixes #5', {5: bug('x', 'type:bug')}), '--labels', 'regression')
        self.assertEqual(out['status'], 'not-a-fix', 'the labels input replaces the default list')

    def test_a_linked_number_that_is_no_issue_is_skipped_and_a_read_error_is_could_not_read(self):
        code, out, _, _ = run(FakeGh('Fixes #404'), '--mode', 'require')
        self.assertEqual((code, out['status']), (0, 'not-a-fix'))
        code, out, lines, _ = run(FakeGh('Fixes #5', {5: bug()}, fail=('issues/5',)), '--mode', 'require')
        self.assertEqual((code, out['status']), (1, 'could-not-read'))
        self.assertTrue(any(line.startswith('::error::root-cause: could not read #7') for line in lines))
        code, out, lines, _ = run(FakeGh('Fixes #5', {5: bug()}, fail=('issues/5',)))
        self.assertEqual((code, out['status']), (0, 'could-not-read'))
        self.assertTrue(any(line.startswith('::warning::') for line in lines))


class WhatABugFixBodyMustSay(unittest.TestCase):
    def check(self, body, files=('apps/server/src/cache.ts', 'apps/server/src/cache.test.ts')):
        return run(FakeGh(body, {5: bug()}, files=files), '--mode', 'require')

    def test_a_body_with_a_located_cause_and_a_changed_regression_test_passes(self):
        for body in (GOOD,
                     'Fixes #5\n\n**Cause:** `cache.ts` left out the branch: apps/server/src/cache.ts:42:7\n\n'
                     '**Regression test:** apps/server/src/cache.test.ts',
                     'Fixes #5\n\n**Root cause**: see https://github.com/o/r/blob/abc123/apps/x.ts#L42\n'
                     '### Regression tests:\n- `src/cache.test.ts` (shorter path)\n',
                     'Fixes #5\r\nCause: x at a.py:3\r\nRegression test: cache.test.ts\r\n'):
            with self.subTest(body=body):
                code, out, _, summary = self.check(body)
                self.assertEqual((code, out['status'], out['missing']), (0, 'ok', '[]'))
                self.assertIn('every part', summary)

    def test_each_missing_part_is_named(self):
        cases = {
            'Fixes #5\n\nA fix.': ['cause', 'regression test'],
            'Fixes #5\n\n## Cause\n\n## Regression test\n\n`apps/server/src/cache.test.ts`': ['cause'],
            'Fixes #5\n\n**Cause:** the key left out the branch.\n\n**Regression test:** '
            '`apps/server/src/cache.test.ts`': ['cause location'],
            'Fixes #5\n\n**Cause:** at `a.ts:4`.\n\n**Regression test:** the cache test.': ['test file'],
            'Fixes #5\n\n**Cause:** at `a.ts:4`.\n\n**Regression test:** `apps/web/src/other.test.ts`':
                ['test not changed'],
            'Fixes #5\n\n**Cause:** at `a.ts:4`.\n\n**Regression test:** `apps/server/src/cache.ts:12`':
                ['test file'],
        }
        for body, want in cases.items():
            with self.subTest(body=body):
                code, out, lines, summary = self.check(body)
                self.assertEqual((code, out['status'], json.loads(out['missing'])), (1, 'lacking', want))
                self.assertTrue(any(line.startswith('::error::root-cause: #7 is a bug fix and its body lacks: '
                                                    + ', '.join(want)) for line in lines))
                self.assertIn('**Cause:**', summary)

    def test_a_part_ends_at_the_next_heading_or_bold_label(self):
        body = ('Fixes #5\n\n## Cause\n\nThe key left out the branch.\n\n## Notes\n\nSee `a.ts:4`.\n\n'
                '**Regression test:** none yet.\n\n**Tests:** `apps/server/src/cache.test.ts`\n')
        _, out, _, _ = self.check(body)
        self.assertEqual(json.loads(out['missing']), ['cause location', 'test file'])
        body = 'Fixes #5\n\n**Cause:** the key, at `a.ts:4`.\nNote: still true.\n**Regression test:** cache.test.ts'
        self.assertEqual(self.check(body)[1]['status'], 'ok')

    def test_a_quoted_or_commented_template_does_not_count(self):
        for wrap in ('```markdown\n{}\n```', '~~~~\n{}\n~~~~', '<!--\n{}\n-->', '<!-- {}'):
            with self.subTest(wrap=wrap):
                body = 'Fixes #5\n\n' + wrap.format('**Cause:** at `a.ts:4`.\n**Regression test:** '
                                                    '`apps/server/src/cache.test.ts`')
                _, out, _, _ = self.check(body)
                self.assertEqual(json.loads(out['missing']), ['cause', 'regression test'])

    def test_test_file_names(self):
        yes = ('a/b.test.ts', 'b.spec.tsx', 'tests/x.py', 'pkg/test_x.py', 'x_test.go', 'src/FooTest.java',
               'FooTests.kt', 'x/__tests__/y.js', 'guard.test.py', 'browser.test.tsx')
        no = ('src/latest.ts', 'contest_x.py', 'testing.md', 'Attest.md', 'a/b.ts', 'protest/x.ts')
        for p in yes:
            self.assertTrue(rc.is_test_file(p), p)
        for p in no:
            self.assertFalse(rc.is_test_file(p), p)


class ModesAndOutputs(unittest.TestCase):
    def test_report_mode_warns_and_never_fails(self):
        code, out, lines, _ = run(FakeGh('Fixes #5', {5: bug()}))
        self.assertEqual((code, out['status']), (0, 'lacking'))
        self.assertTrue(any(line.startswith('::warning::root-cause: #7 is a bug fix') for line in lines))

    def test_off_reads_nothing(self):
        gh = FakeGh('Fixes #5', {5: bug()})
        self.assertEqual(run(gh, '--mode', 'off')[0], 0)
        self.assertEqual(gh.calls, [])

    def test_bad_arguments_fail_only_in_require_mode(self):
        for extra, code in ((('--mode', 'require', '--title', '('), 1), (('--title', '('), 0),
                            (('--mode=require', '--repo', 'not a repo'), 1), (('--mode', 'strict'), 0)):
            with self.subTest(extra=extra):
                gh = FakeGh('Fixes #5', {5: bug()})
                self.assertEqual(run(gh, *extra)[0], code)
                self.assertEqual(gh.calls, [])

    def test_no_body_text_reaches_the_log_or_the_summary(self):
        body = 'Fixes #5\n\n**Cause:** ::error::injected %0A text\n'
        _, _, lines, summary = run(FakeGh(body, {5: bug('x', 'type:bug')}))
        self.assertFalse(any('injected' in line for line in lines))
        self.assertNotIn('injected', summary)
        _, _, lines, _ = run(FakeGh('x', pr_labels=('bug',)), '--labels', 'bug')
        self.assertTrue(all(line.count('::') <= 2 for line in lines))

    def test_the_action_passes_every_input_to_the_script(self):
        action = yaml.safe_load(open(os.path.join(HERE, 'action.yml'), encoding='utf-8'))
        step = action['runs']['steps'][0]
        for name in ('mode', 'labels', 'title', 'pr', 'repo'):
            env = next(k for k, v in step['env'].items() if v == f'${{{{ inputs.{name} }}}}')
            self.assertIn(f'"${env}"', step['run'], name)
        self.assertEqual(step['env']['GH_TOKEN'], '${{ inputs.token }}')
        self.assertEqual(action['inputs']['title']['default'], rc.DEFAULT_TITLE)
        self.assertEqual(action['inputs']['labels']['default'], rc.DEFAULT_LABELS)


if __name__ == '__main__':
    unittest.main()
