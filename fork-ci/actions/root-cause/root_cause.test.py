"""root_cause.py and its action: a bug-fix pull request names its cause (file:line) and its regression test. Every
case runs the script's cli against a fake `gh` that serves a pull request, its linked issues and its changed files.
Run: python3 fork-ci/actions/root-cause/root_cause.test.py
"""
import json, os, re, subprocess, sys, tempfile, unittest
from urllib.parse import unquote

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


TREE = {'apps/server/src/cache.ts': 50, 'apps/server/src/cache.test.ts': 30, 'apps/x.ts': 60, 'a.py': 5, 'a.ts': 10}
WORKFLOW = 'o/r/.github/workflows/root-cause.yml@refs/heads/main'


class FakeGh:
    """Serves repos/o/r/pulls/7 (head h1, base b0), its files, the issues given, the head tree (`tree`: path -> line
    count; `hidden` files are readable but missing from a truncated tree), the base files (`base`), the open pull
    requests (`open_pulls`) and their workflow runs (`runs`: head sha -> run; `refused`: run id -> the error its re-run
    gets); records every call."""

    def __init__(self, body, issues=None, files=('apps/server/src/cache.ts', 'apps/server/src/cache.test.ts'),
                 pr_labels=(), fail=(), tree=None, base=None, hidden=None, open_pulls=(), runs=None,
                 refused=None, commits=('h1', 'b0', None)):
        self.body, self.issues, self.files, self.pr_labels, self.fail = body, issues or {}, files, pr_labels, fail
        self.head, self.base_sha, self.merge_base = commits
        self.tree, self.base = dict(TREE if tree is None else tree), dict(TREE if base is None else base)
        self.hidden, self.open_pulls, self.runs, self.refused = hidden or {}, open_pulls, runs or {}, refused or {}
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        path = next(a for a in args[1:] if a.startswith('repos/'))
        if any(f in path for f in self.fail):
            return Result(1, stderr='gh: Server Error (HTTP 502)')
        if path == f'repos/{REPO}/pulls/7':
            return Result(stdout=json.dumps({'body': self.body, 'labels': [{'name': n} for n in self.pr_labels],
                                             'head': {'sha': self.head}, 'base': {'sha': self.base_sha}}))
        if path == f'repos/{REPO}/compare/{self.base_sha}...{self.head}?per_page=1' and self.merge_base:
            return Result(stdout=json.dumps({'merge_base_commit': {'sha': self.merge_base}}))
        if path.startswith(f'repos/{REPO}/pulls/7/files'):
            assert '--paginate' in args
            files = [f if isinstance(f, dict) else {'filename': f, 'status': 'modified'} for f in self.files]
            return Result(stdout=''.join(json.dumps({'previous_filename': None, **f}) + '\n' for f in files))
        if path == f'repos/{REPO}/git/trees/h1?recursive=1':
            return Result(stdout=json.dumps({'tree': [{'path': p, 'type': 'blob'} for p in self.tree]
                                             + [{'path': 'apps', 'type': 'tree'}], 'truncated': bool(self.hidden)}))
        m = re.fullmatch(rf'repos/{REPO}/contents/(.+)\?ref=(h1|b0)', path)
        if m:
            assert args[1:3] == ('-H', 'Accept: application/vnd.github.raw'), args
            files = {**self.tree, **self.hidden} if m.group(2) == 'h1' else self.base
            n = files.get(unquote(m.group(1)))
            return Result(stdout='x\n' * (n - 1) + 'last') if n else Result(1, stderr='gh: Not Found (HTTP 404)')
        if path == f'repos/{REPO}/pulls?state=open&per_page=100':
            assert '--paginate' in args
            return Result(stdout=''.join(json.dumps(p) + '\n' for p in self.open_pulls))
        m = re.fullmatch(rf'repos/{REPO}/actions/workflows/root-cause\.yml/runs\?event=pull_request&head_sha=(\w+)'
                         r'&per_page=1', path)
        if m:
            return Result(stdout=json.dumps({'workflow_runs': [self.runs[m.group(1)]] if m.group(1) in self.runs
                                             else []}))
        m = re.fullmatch(rf'repos/{REPO}/actions/runs/([0-9]+)/rerun', path)
        if m and int(m.group(1)) in self.refused:
            return Result(1, stderr=self.refused[int(m.group(1))])
        if m and '-X' in args and any(r['id'] == int(m.group(1)) for r in self.runs.values()):
            return Result(stdout='')
        m = re.fullmatch(rf'repos/{REPO}/issues/([0-9]+)', path)
        if m and int(m.group(1)) in self.issues:
            return Result(stdout=json.dumps(self.issues[int(m.group(1))]))
        return Result(1, stderr='gh: Not Found (HTTP 404)')

    def reads(self, part):
        return [c for c in self.calls if any(part in a for a in c)]


def bug(title='Cache serves another branch', *labels):
    return {'title': title, 'labels': [{'name': n} for n in (labels or ('type:bug',))]}


def read(path):
    if not os.path.exists(path):
        return ''
    with open(path, encoding='utf-8') as f:
        return f.read()


def run(gh, *extra, target=('--pr', '7'), env=None):
    with tempfile.TemporaryDirectory() as d:
        env = {'GITHUB_OUTPUT': os.path.join(d, 'out'), 'GITHUB_STEP_SUMMARY': os.path.join(d, 'sum'), **(env or {})}
        lines = []
        code = rc.cli(['--repo', REPO, *target, *extra], env=env, gh=gh, out=lines.append)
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
                code, out, lines, summary = self.check(body)
                self.assertEqual((code, out['status'], out['missing']), (0, 'ok', '[]'))
                self.assertIn('every part', summary)
                self.assertIn('::notice::root-cause: #7 is a bug fix (#5 type:bug) and its body has every part', lines)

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


class WhereTheCauseIs(unittest.TestCase):
    """A Cause place counts only when its path is a changed file or a file at the head, and its line is in it."""

    def check(self, cause, test='`apps/server/src/cache.test.ts`', **kw):
        kw.setdefault('files', ('apps/server/src/cache.ts', 'apps/server/src/cache.test.ts'))
        gh = FakeGh(f'Fixes #5\n\n**Cause:** {cause}\n\n**Regression test:** {test}', {5: bug()}, **kw)
        code, out, _, _ = run(gh, '--mode', 'require')
        return gh, out['status'], json.loads(out.get('missing') or '[]')

    def test_a_place_that_is_no_line_of_a_file_here_is_no_location(self):
        for cause in ('the retry hit example.com:443 too often.', 'broke in v1.2:3 somehow.', 'see `nowhere/fake.ts:1`.',
                      'at `apps/server/src/cache.ts:51` (past its end)', 'at `cache.ts:0`',
                      'https://github.com/other/r/blob/main/apps/x.ts#L1', 'https://github.com/o/r/blob/main/apps/no.ts#L1',
                      'https://github.com/o/r/blob/main/apps/x.ts (no line)', 'at `server/cache.ts:4` (not a path end)'):
            with self.subTest(cause=cause):
                self.assertEqual(self.check(cause)[1:], ('lacking', ['cause location']))

    def test_a_real_line_of_a_changed_file_or_a_file_at_the_head_is_a_location(self):
        gone = ({'filename': 'old.ts', 'status': 'removed'},
                {'filename': 'new.ts', 'status': 'renamed', 'previous_filename': 'was.ts'}, 'apps/server/src/cache.test.ts')
        for cause, kw in (
                ('at `cache.ts:42`, a shorter path', {}), ('at `src/cache.ts:50`, its last line', {}),
                ('at a.py:5, a file the pull request does not change', {}), ('at `./a.ts:10`', {}),
                ('see https://github.com/o/r/blob/fork/x/apps/x.ts#L60 (a ref with a slash)', {}),
                ('the old line `cache.ts:70`', {'base': {**TREE, 'apps/server/src/cache.ts': 80}}),
                ('in the deleted `old.ts:3`', {'files': gone, 'base': {'old.ts': 5, 'was.ts': 2}}),
                ('in `was.ts:2`, before its rename', {'files': gone, 'base': {'old.ts': 5, 'was.ts': 2}}),
                ('nowhere.ts:1, then `apps/x.ts:3`', {})):
            with self.subTest(cause=cause):
                self.assertEqual(self.check(cause, **kw)[1:], ('ok', []))

    def test_the_tree_is_read_only_when_no_changed_file_fits(self):
        gh = self.check('at `cache.ts:42`')[0]
        self.assertEqual(gh.reads('git/trees'), [])
        self.assertEqual(len(gh.reads('contents/')), 1)
        gh = self.check('at `a.py:5`')[0]
        self.assertEqual(len(gh.reads('git/trees')), 1)

    def test_a_truncated_tree_reads_the_path_as_written(self):
        self.assertEqual(self.check('at `deep/file.go:3`', hidden={'deep/file.go': 9})[1:], ('ok', []))
        self.assertEqual(self.check('at `file.go:3`', hidden={'deep/file.go': 9})[1:], ('lacking', ['cause location']))

    def test_a_failed_read_of_a_file_or_the_tree_is_could_not_read(self):
        for part, cause in (('contents/', 'at `cache.ts:42`'), ('git/trees', 'at `a.py:5`')):
            with self.subTest(part=part):
                self.assertEqual(self.check(cause, fail=(part,))[1], 'could-not-read')

    def test_reads_are_capped(self):
        cause = ', '.join(f'`f{i}.ts:1`' for i in range(30))
        gh, status, lacks = self.check(cause, tree={f'f{i}.ts': 0 for i in range(30)})
        self.assertEqual((status, lacks), ('lacking', ['cause location']))
        self.assertEqual(len(gh.reads('contents/')), rc.MAX_READS)


class WhichTestCounts(unittest.TestCase):
    def check(self, test, files=('apps/server/src/cache.ts', 'apps/server/src/cache.test.ts')):
        body = f'Fixes #5\n\n**Cause:** at `cache.ts:42`.\n\n**Regression test:** {test}'
        _, out, _, _ = run(FakeGh(body, {5: bug()}, files=files), '--mode', 'require')
        return out['status'], json.loads(out['missing'])

    def test_a_test_file_the_pull_request_deletes_does_not_count(self):
        files = ('apps/server/src/cache.ts', {'filename': 'apps/server/src/cache.test.ts', 'status': 'removed'})
        self.assertEqual(self.check('`apps/server/src/cache.test.ts`', files), ('lacking', ['test not changed']))
        files = ('apps/server/src/cache.ts', {'filename': 'apps/server/src/cache.test.ts', 'status': 'added'})
        self.assertEqual(self.check('`apps/server/src/cache.test.ts`', files), ('ok', []))

    def test_a_github_link_to_the_changed_test_file_counts(self):
        for test in ('https://github.com/o/r/blob/main/apps/server/src/cache.test.ts',
                     '[the test](https://github.com/o/r/blob/abc123/apps/server/src/cache.test.ts#L5)',
                     'https://github.com/o/r/blob/fork/x/apps/server/src/cache.test.ts'):
            with self.subTest(test=test):
                self.assertEqual(self.check(test), ('ok', []))
        self.assertEqual(self.check('https://github.com/o/r/blob/main/apps/web/other.test.ts'),
                         ('lacking', ['test not changed']))
        self.assertEqual(self.check('https://github.com/other/r/blob/main/apps/server/src/cache.test.ts'),
                         ('lacking', ['test file']))


class ALinkedIssuesLabelChange(unittest.TestCase):
    """--issue N: an issue's label changed; re-run the newest finished check of each open pull request linking it."""

    PULLS = ({'number': 7, 'body': 'Fixes #5', 'sha': 'h7'}, {'number': 8, 'body': 'See #5', 'sha': 'h8'},
             {'number': 9, 'body': 'Part of #4, #5', 'sha': 'h9'}, {'number': 10, 'body': 'Fixes #5', 'sha': 'h10'},
             {'number': 11, 'body': 'Fixes #5', 'sha': 'h11'}, {'number': 12, 'body': '<!-- Fixes #5 -->', 'sha': 'h12'})
    RUNS = {'h7': {'id': 70, 'status': 'completed'}, 'h8': {'id': 80, 'status': 'completed'},
            'h9': {'id': 90, 'status': 'completed'}, 'h10': {'id': 100, 'status': 'in_progress'},
            'h12': {'id': 120, 'status': 'completed'}}

    def test_each_open_pull_request_that_links_the_issue_is_re_run(self):
        gh = FakeGh('', open_pulls=self.PULLS, runs=self.RUNS)
        code, out, lines, _ = run(gh, '--mode', 'require', target=('--issue', '5'), env={'GITHUB_WORKFLOW_REF': WORKFLOW})
        self.assertEqual((code, out['status'], out['rerun'], out['failed']), (0, 'rerun', '[7, 9]', '[]'))
        self.assertEqual([c[-1] for c in gh.reads('/rerun')], ['repos/o/r/actions/runs/70/rerun',
                                                              'repos/o/r/actions/runs/90/rerun'])
        self.assertIn('root-cause: issue #5 changed; re-ran #7, #9', lines)
        self.assertEqual(gh.reads('pulls/7'), [], 'no pull request is checked here')

    def test_no_workflow_file_or_a_failed_re_run_is_could_not_read(self):
        for env, fail in (({}, ()), ({'GITHUB_WORKFLOW_REF': 'o/r@main'}, ()),
                          ({'GITHUB_WORKFLOW_REF': WORKFLOW}, ('/rerun',))):
            for mode, code in (('require', 1), ('report', 0)):
                with self.subTest(env=env, fail=fail, mode=mode):
                    gh = FakeGh('', open_pulls=self.PULLS[:1], runs=self.RUNS, fail=fail)
                    got, out, lines, _ = run(gh, '--mode', mode, target=('--issue', '5'), env=env)
                    self.assertEqual((got, out['status'], out['rerun']), (code, 'could-not-read', '[]'))
                    self.assertTrue(any(line.startswith('::') and 'could not re-run' in line for line in lines))

    OLD = 'gh: Unable to retry this workflow run because it was created over a month ago (HTTP 403)'

    def issue(self, gh, mode='require'):
        return run(gh, '--mode', mode, target=('--issue', '5'), env={'GITHUB_WORKFLOW_REF': WORKFLOW})

    def test_a_failed_re_run_does_not_stop_the_next_pull_request(self):
        for why, old in ((self.OLD, True), ('gh: Server Error (HTTP 502)', False), ('gh: Not Found (HTTP 404)', False)):
            with self.subTest(why=why):
                gh = FakeGh('', open_pulls=self.PULLS, runs=self.RUNS, refused={70: why})
                code, out, lines, _ = self.issue(gh)
                self.assertEqual((code, out['status'], out['rerun'], out['failed']), (0, 'rerun', '[9]', '[7]'))
                self.assertEqual([c[-1] for c in gh.reads('/rerun')], ['repos/o/r/actions/runs/70/rerun',
                                                                      'repos/o/r/actions/runs/90/rerun'])
                self.assertIn('root-cause: issue #5 changed; re-ran #9; failed #7', lines)
                warning = [line for line in lines if line.startswith('::warning::') and '#7' in line]
                self.assertEqual(len(warning), 1, lines)
                self.assertEqual('older than 30 days' in warning[0], old)

    def test_nothing_re_run_fails_only_for_a_reason_other_than_a_too_old_run(self):
        for refused, code, status in (({70: self.OLD, 90: self.OLD}, 0, 'rerun'),
                                      ({70: self.OLD, 90: 'gh: Server Error (HTTP 502)'}, 1, 'could-not-read')):
            with self.subTest(refused=refused):
                gh = FakeGh('', open_pulls=self.PULLS, runs=self.RUNS, refused=refused)
                got, out, lines, _ = self.issue(gh)
                self.assertEqual((got, out['status'], out['rerun'], out['failed']), (code, status, '[]', '[7, 9]'))
                self.assertEqual(any(line.startswith('::error::') for line in lines), code == 1, lines)

    def test_a_run_waiting_for_approval_is_not_re_run(self):
        runs = {**self.RUNS, 'h7': {'id': 70, 'status': 'completed', 'conclusion': 'action_required'},
                'h9': {'id': 90, 'status': 'action_required'}}
        gh = FakeGh('', open_pulls=self.PULLS, runs=runs)
        code, out, _, _ = self.issue(gh)
        self.assertEqual((code, out['status'], out['rerun'], out['failed']), (0, 'rerun', '[]', '[]'))
        self.assertEqual(gh.reads('/rerun'), [])

    def test_the_cap_names_how_many_pull_requests_were_left_out(self):
        pulls = [{'number': n, 'body': 'Fixes #5', 'sha': f'h{n}'} for n in range(100, 100 + rc.MAX_RERUNS + 3)]
        runs = {p['sha']: {'id': p['number'] * 10, 'status': 'completed'} for p in pulls}
        gh = FakeGh('', open_pulls=pulls, runs=runs, refused={1000: 'gh: Server Error (HTTP 502)'})
        code, out, lines, _ = self.issue(gh, 'report')
        self.assertEqual(len(gh.reads('/rerun')), rc.MAX_RERUNS, 'a failed re-run counts toward the cap')
        self.assertEqual((code, len(json.loads(out['rerun'])), out['failed']), (0, rc.MAX_RERUNS - 1, '[100]'))
        self.assertIn(f'::warning::root-cause: 3 more open pull requests link issue #5 and were not re-run'
                      f' (at most {rc.MAX_RERUNS} are)', lines)
        gh = FakeGh('', open_pulls=pulls[:rc.MAX_RERUNS], runs=runs)
        _, _, lines, _ = self.issue(gh, 'report')
        self.assertFalse(any('more open pull requests' in line for line in lines))

    def test_a_pull_request_or_an_issue_but_not_both(self):
        for target in (('--pr', '7', '--issue', '5'), (), ('--issue', 'x'), ('--pr', '', '--issue', '')):
            with self.subTest(target=target):
                gh = FakeGh('Fixes #5', {5: bug()})
                self.assertEqual(run(gh, '--mode', 'require', target=target)[0], 1)
                self.assertEqual(gh.calls, [])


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
        with open(os.path.join(HERE, 'action.yml'), encoding='utf-8') as f:
            action = yaml.safe_load(f)
        step = action['runs']['steps'][0]
        for name in ('mode', 'labels', 'title', 'pr', 'issue', 'repo', 'prove', 'command', 'path'):
            env = next(k for k, v in step['env'].items() if v == f'${{{{ inputs.{name} }}}}')
            self.assertIn(f'"${env}"', step['run'], name)
        self.assertEqual(step['env']['GH_TOKEN'], '${{ inputs.token }}')
        self.assertEqual(action['inputs']['title']['default'], rc.DEFAULT_TITLE)
        self.assertEqual(action['inputs']['labels']['default'], rc.DEFAULT_LABELS)
        self.assertIn("github.event_name == 'issues'", action['inputs']['issue']['default'])
        self.assertEqual(set(action['outputs']),
                         {'status', 'missing', 'issues', 'tests', 'proof', 'load-error', 'rerun', 'failed'})
        self.assertEqual(action['inputs']['prove']['default'], 'false')
        self.assertIn('args+=(--refused)', step['run'], 'a refused checkout reaches the script as --refused')


GIT_ENV = {**os.environ, 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_AUTHOR_NAME': 't',
           'GIT_AUTHOR_EMAIL': 't@example.invalid', 'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid'}


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, env=GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()


class ProveTheTestFailsOnBase(unittest.TestCase):
    """--prove against a real repository: a bare origin holding main (one commit past the merge base) and the pull
    request's head, and a depth-1 checkout of the head, as a CI checkout is."""

    def pull_request(self, base, head, body):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        work, self.checkout = os.path.join(d.name, 'work'), os.path.join(d.name, 'checkout')
        os.makedirs(work)
        git(work, 'init', '-q', '-b', 'main')

        def commit(files):
            for name in os.listdir(work):
                if name != '.git':
                    os.remove(os.path.join(work, name))
            for name, text in files.items():
                with open(os.path.join(work, name), 'w', encoding='utf-8') as f:
                    f.write(text)
            git(work, 'add', '-A')
            git(work, 'commit', '-q', '--allow-empty', '-m', 'x')
            return git(work, 'rev-parse', 'HEAD')

        merge_base = commit(base)
        main = commit({**base, 'later.txt': 'main moved on\n'})
        git(work, 'checkout', '-q', '-b', 'fix', merge_base)
        head_sha = commit(head)
        git(d.name, 'clone', '-q', '--bare', work, 'origin.git')
        os.makedirs(self.checkout)
        git(self.checkout, 'init', '-q')
        git(self.checkout, 'remote', 'add', 'origin', 'file://' + os.path.join(d.name, 'origin.git'))
        git(self.checkout, 'fetch', '-q', '--depth=1', 'origin', head_sha)
        git(self.checkout, 'checkout', '-q', '--detach', 'FETCH_HEAD')
        files = [{'filename': n, 'status': 'added' if n not in base else 'modified'} for n in head
                 if base.get(n) != head[n]]
        files += [{'filename': n, 'status': 'removed'} for n in base if n not in head]
        return FakeGh(body, {5: bug()}, files=files, commits=(head_sha, main, merge_base))

    def prove(self, gh, command='python3 {files}', env=None):
        return run(gh, '--prove', 'true', '--command', command, '--path', self.checkout, env=env)

    BODY = 'Fixes #5\n\n**Regression test:** `test_lib.py`, red on the old code.\n'
    TEST = 'import sys, lib\nsys.exit(0 if lib.VALUE == 2 else 1)\n'

    def test_a_test_that_needs_the_fix_fails_on_base_and_the_checkout_is_left_at_the_head(self):
        gh = self.pull_request({'lib.py': 'VALUE = 1\n'}, {'lib.py': 'VALUE = 2\n', 'test_lib.py': self.TEST}, self.BODY)
        code, out, lines, summary = self.prove(gh)
        self.assertEqual((code, out['tests'], out['proof'], out['load-error']),
                         (0, '["test_lib.py"]', 'fails-on-base', 'false'))
        self.assertIn('it proves the fix', summary)
        self.assertTrue(any(line.startswith('::notice::root-cause: #7 regression test fails on the merge base')
                            for line in lines), 'a review lens reads the result off the annotations')
        self.assertEqual(git(self.checkout, 'status', '--porcelain'), '')
        self.assertEqual(read(os.path.join(self.checkout, 'lib.py')), 'VALUE = 2\n')

    def test_a_fix_that_changes_nothing_the_test_reads_passes_on_base(self):
        test = 'import sys, lib\nsys.exit(0 if lib.VALUE == 1 else 1)\n'
        gh = self.pull_request({'lib.py': 'VALUE = 1\n', 'other.py': 'X = 1\n'},
                               {'lib.py': 'VALUE = 1\n', 'other.py': 'X = 2\n', 'test_lib.py': test}, self.BODY)
        code, out, lines, summary = self.prove(gh)
        self.assertEqual((code, out['proof']), (0, 'passes-on-base'))
        self.assertTrue(any(line.startswith('::warning::root-cause: #7 regression test passes') for line in lines))
        self.assertIn('does not prove the fix', summary)

    def test_a_test_that_cannot_load_on_base_fails_and_is_marked_load_error(self):
        test = 'import sys, newlib\nsys.exit(0 if newlib.VALUE == 2 else 1)\n'
        gh = self.pull_request({'lib.py': 'VALUE = 1\n'}, {'lib.py': 'VALUE = 1\n', 'newlib.py': 'VALUE = 2\n',
                                                            'test_lib.py': test}, self.BODY)
        _, out, lines, summary = self.prove(gh)
        self.assertEqual((out['proof'], out['load-error']), ('fails-on-base', 'true'))
        self.assertIn('load error', summary)
        self.assertIn('ModuleNotFoundError', summary, 'the output tail is in the summary')

    def test_a_renamed_source_comes_back_under_its_base_name(self):
        test = ('import sys\ntry:\n    import new as m\nexcept ImportError:\n    import old as m\n'
                'sys.exit(0 if m.VALUE == 2 else 1)\n')
        gh = self.pull_request({'old.py': 'VALUE = 1\n'}, {'new.py': 'VALUE = 2\n', 'test_lib.py': test}, self.BODY)
        _, out, _, _ = self.prove(gh)
        self.assertEqual((out['proof'], out['load-error']), ('fails-on-base', 'false'))
        self.assertFalse(os.path.exists(os.path.join(self.checkout, 'old.py')))

    def test_a_test_that_fails_on_the_head_too_could_not_run(self):
        gh = self.pull_request({'lib.py': 'VALUE = 1\n'}, {'lib.py': 'VALUE = 3\n', 'test_lib.py': self.TEST}, self.BODY)
        code, out, lines, _ = self.prove(gh)
        self.assertEqual((code, out['proof']), (0, 'could-not-run'))
        self.assertTrue(any('fail on the head too' in line for line in lines))

    def test_the_tests_run_without_the_token_or_the_runners_files(self):
        gh = self.pull_request({'lib.py': 'VALUE = 1\n'}, {'lib.py': 'VALUE = 2\n', 'test_lib.py': self.TEST}, self.BODY)
        command = 'test -z "$GH_TOKEN$GITHUB_OUTPUT$GITHUB_STEP_SUMMARY$GITHUB_ENV" && python3 {files}'
        _, out, _, _ = self.prove(gh, command, env={'GH_TOKEN': 'secret', 'GITHUB_ENV': '/x', 'PATH': os.environ['PATH']})
        self.assertEqual(out['proof'], 'fails-on-base')

    def test_a_checkout_git_clean_refused_runs_no_git_and_could_not_run(self):
        gh = self.pull_request({'lib.py': 'VALUE = 1\n'}, {'lib.py': 'VALUE = 2\n', 'test_lib.py': self.TEST}, self.BODY)
        os.remove(os.path.join(self.checkout, '.git', 'HEAD'))   # any git call in the checkout fails
        code, out, lines, summary = run(gh, '--prove', 'true', '--command', 'touch ran; python3 {files}',
                                        '--path', self.checkout, '--refused')
        self.assertEqual((code, out['status'], out['proof']), (0, 'lacking', 'could-not-run'))
        self.assertTrue(any('git-clean refused' in line for line in lines if line.startswith('::warning::')))
        self.assertIn('git-clean refused', summary)
        self.assertFalse(os.path.exists(os.path.join(self.checkout, 'ran')))

    def test_nothing_to_prove_is_skipped_and_runs_nothing(self):
        cases = {'no regression test': ({'lib.py': 'VALUE = 2\n'}, 'Fixes #5\n'),
                 'only test files changed': ({'lib.py': 'VALUE = 1\n', 'test_lib.py': 'import sys\n'}, self.BODY)}
        for name, (head, body) in cases.items():
            with self.subTest(name):
                gh = self.pull_request({'lib.py': 'VALUE = 1\n'}, head, body)
                code, out, lines, _ = self.prove(gh, 'touch ran; python3 {files}')
                self.assertEqual((code, out['proof']), (0, 'skipped'))
                self.assertFalse(os.path.exists(os.path.join(self.checkout, 'ran')))
        _, out, _, _ = run(FakeGh('Fixes #5', {5: bug()}))
        self.assertNotIn('proof', out, 'no proof without --prove')

    def test_prove_needs_a_command_with_files(self):
        gh = FakeGh('Fixes #5', {5: bug()})
        self.assertEqual(run(gh, '--mode', 'require', '--prove', 'true', '--command', 'python3 x.py')[0], 1)
        self.assertEqual(gh.calls, [])
        _, out, _, _ = run(FakeGh('Fixes #5', {5: bug()}), '--prove', 'true', '--command', 'python3 {files}')
        self.assertEqual((out['status'], out['proof']), ('lacking', 'skipped'))


if __name__ == '__main__':
    unittest.main()
