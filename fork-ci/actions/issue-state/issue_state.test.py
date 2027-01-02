"""issue-state: the two texts (issue_text.py), what the check says, what a merge plans (pure functions), and the merge
run against a fake GitHub that keeps issues and comments, so reruns and half runs act on real left-over state.
Run: python3 fork-ci/actions/issue-state/issue_state.test.py
"""
import datetime, json, os, re, sys, tempfile, unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import issue_state as st   # noqa: E402
import issue_text as it   # noqa: E402

REPO = 'o/r'
LABEL = st.OWNER_LABEL
NOW = datetime.datetime(2026, 12, 10, tzinfo=datetime.timezone.utc)
BODY = '''<!-- issue-state -->
**State**
- [x] S1 The parser (#90)
- [ ] S2 The check
  with its own workflow
- [ ] S3 The job
<!-- /issue-state -->

Background, with an example:
```
<!-- issue-state -->
- [ ] S1 example
<!-- /issue-state -->
```
'''


def issue(number=5, body=BODY, state='OPEN', reason=None, labels=(), reopened=None, edits=(),
          created='2026-11-01T10:00:00Z'):
    """`edits`: [(time, the body from then on)], newest first, as GitHub keeps them."""
    return {'number': number, 'title': f'Issue {number}', 'body': body, 'state': state, 'stateReason': reason,
            'labels': list(labels), 'reopenedAt': reopened, 'lastEditedAt': edits[0][0] if edits else None,
            'edits': list(edits), 'createdAt': created}


def pull(number, body, merged='2026-12-09T10:00:00Z', **more):
    return {'number': number, 'title': f'Title {number}', 'body': body, 'mergedAt': merged, 'updatedAt': merged,
            'lastEditedAt': None, 'baseRefName': 'main', 'headRefName': 'x', 'isCrossRepository': False,
            'authorAssociation': 'NONE', 'author': {'__typename': 'User', 'login': 'a'}, **more}


def planned(one, *pulls):
    return st.plan(one, [(p, it.claims(p['body'], REPO)[0][one['number']]) for p in pulls], LABEL)


def said(body, n=5):
    c = it.claims(body, REPO)[0].get(n)
    return c and (c.fixes, c.done, c.new, c.nothing, bool(c.unclear))


class PullRequestText(unittest.TestCase):
    def test_each_form_is_read(self):
        for body, want in {
            'Fixes #5': (True, [], [], False, False),
            'Closes #5.': (True, [], [], False, False),
            'Part of #5': (False, [], [], False, False),
            'Part of #5: done S1, S3': (False, [1, 3], [], False, False),
            '1. **Part of #5:** done S1, S2 and S3.': (False, [1, 2, 3], [], False, False),
            '**Fixes #5**': (True, [], [], False, False),
            'Part of #5: nothing finished.': (False, [], [], True, False),
            'Part of #5: done S1; new: use `a.py`; keep it': (False, [1], ['use `a.py`; keep it'], False, False),
            'Part of #5: done S1\nnew: one\n- new: two\n\n## Changes\n- New: a file': (False, [1], ['one', 'two'], False, False),
            'Part of #5: done S1; New: a\n**new**: b\n- **NEW:** c': (False, [1], ['a', 'b', 'c'], False, False),
            'Part of #5: the reader\n\nPart of #5: done S2': (False, [2], [], False, False),
            'Fixes #5\n\nAnd #13 is another bug.': (True, [], [], False, False),
            'Part of #5: done S2\n\n    Part of #5: done S3': (False, [2], [], False, False),
        }.items():
            self.assertEqual(said(body), want, body)

    def test_a_line_that_is_not_one_form_to_its_end_is_unclear(self):
        for body in ('Part of #5: done S1-S3', 'Part of #5: done S1, not S2', 'Part of #5, #6: done S1', 'Part of #5: done `S1`',
                     'Part of #5: done S1, S2 is next', 'Part of #5: done S1,\nS2',
                     'Part of #5: nothing finished but S2', 'Part of #6: done S1; Part of #5: done S2',
                     '- [x] Part of #5: done S1', 'Fixes #4, #5 is still open', 'Fixes #4 and #5', 'Fixes #5 on Linux',
                     'Fixes #5\nand #13 is another bug', 'Part of #5: done S1\n    Part of #5: done S2',
                     'Fixes #5\nPart of #5: done S1', 'Part of #5: done S1\nPart of #5: nothing finished'):
            with self.subTest(body):
                self.assertTrue(said(body)[4])

    def test_words_after_a_form_are_a_comment(self):
        for body, want in {
            'Fixes #5 (already on main: a1b2c3)': (True, [], [], False, False),
            'Part of #5: done S2, S3 (the gates); open: S4, S5': (False, [2, 3], [], False, False),
            'Part of #5: done S2. S3 stays open': (False, [2], [], False, False),
            'Part of #5: nothing finished (the guard needs it)': (False, [], [], True, False),
            'Part of #5 (row 2). Left: S1': (False, [], [], False, False),
            '- **Part of #5:** done S1 — see the plan': (False, [1], [], False, False),
        }.items():
            self.assertEqual(said(body), want, body)
        self.assertEqual(it.claims('Part of #5: done S2. S3 stays open', REPO)[0][5].text, 'S3 stays open')
        for body in ('Part of #5: done S2 in code', 'Part of #5: done S2 (new: x)', 'Fixes #5 (and fixes #6)',
                     'Part of #5: done S1 (see `a new: b`)', 'Part of #5: done S1. Part of #6: done S2'):
            with self.subTest(body):
                self.assertTrue(said(body)[4])

    def test_a_new_line_is_never_dropped(self):
        for body in ('Part of #5: done S1 new: x', 'Part of #5: the reader. New: x', 'Part of #5: done S1\nnew:',
                     'Part of #5: done S1\nnew: <one line>', 'Part of #5: done S1\n\nnew: x', 'new: x\nPart of #5: done S1',
                     'Part of #5: done S1\n- [ ] new: x', 'Part of #5: done S1 (see `a new: b`)', 'Fixes #5\nnew: x',
                     'Part of #5: done S1\n- `new:` x', 'Part of #5: done S1\n\n**`new`:** x', 'Part of #5: done S1\n`new: x`'):
            with self.subTest(body):
                self.assertTrue(said(body)[4])

    def test_examples_prose_and_other_repositories_are_no_claims(self):
        for body in ('Write `Part of #5: done S1`.', '```\nFixes #5\n```', '<!-- Fixes #5 -->', 'Fixes x/y#5', 'See #5',
                     'Not "Fixes": the script closes #5 later', 'Does not fix #5 yet', 'Reverts #99, which fixed #5',
                     '> Fixes #5', '    Fixes #5', 'Text\n\n    Part of #5: done S1', '| Fixes #5 | closes |', 'It was part of #5.', 'Fixes #' + '5' * 5000):
            with self.subTest(body[:60]):
                self.assertEqual(it.claims(body, REPO)[:2], ({}, None))

    def test_no_issue_needs_a_reason(self):
        self.assertEqual(it.claims('**No issue:** a typo', REPO)[:2], ({}, 'a typo'))
        self.assertEqual(it.claims('No issue: <reason>', REPO)[:2], ({}, None))


class StateBlock(unittest.TestCase):
    def test_only_the_blocks_own_lines_change(self):
        for eol in ('\n', '\r\n'):
            body = BODY.replace('\n', eol)
            block = it.read_block(body)
            block.tick(2, 101)
            self.assertEqual(block.add('The docs', 101), 4)
            block.mark(101)
            want = BODY.replace('- [ ] S2 The check', '- [x] S2 The check (#101)').replace(
                'S3 The job\n', 'S3 The job\n- [ ] S4 The docs (from #101)\n<!-- applied: #101 -->\n', 1)
            self.assertEqual(block.body(), want.replace('\n', eol))
            again = it.read_block(block.body())
            self.assertEqual((again.left(), again.applied, again.has_from(101)), ([3, 4], [101], True))

    def test_no_block_and_a_broken_block_are_told_apart(self):
        example = BODY.split('\n\n')[0]
        self.assertIsNone(it.read_block('Text\n```\n' + example + '\n```\n'))
        self.assertIsNone(it.read_block('Text\n\n    ' + example.replace('\n', '\n    ')))
        for bad in ('<!-- issue-state -->\n- [ ] S1 a', BODY + BODY, BODY.replace('S3', 'S2'), BODY.replace('S3 ', ''),
                    '<!-- issue-state -->\n<!-- /issue-state -->',
                    BODY.replace('**State**', '<!-- applied: 101 -->')):
            with self.assertRaises(it.Broken, msg=bad):
                it.read_block(bad)


class Check(unittest.TestCase):
    def problems(self, body, *issues):
        return st.judge(100, body, REPO, {i['number']: i for i in issues}, LABEL)[0]

    def test_what_passes(self):
        for body, one in (('Fixes #5', issue()), ('Part of #5: done S2\nnew: x', issue()), ('No issue: a typo', issue()),
                          ('Part of #5: nothing finished', issue()), ('Part of #5', issue(body='No block')),
                          ('Fixes #5\n\nThis fixes #5 for good.', issue()), ('No issue: as #9 fixed #5', issue(state='CLOSED'))):
            self.assertEqual(self.problems(body, one), [], body)

    def test_each_problem_is_named(self):
        waits = issue(labels=[LABEL])
        for body, one, want in (
                ('Text', issue(), 'does not say'), ('Fixes #6', issue(), '#6 is no issue'),
                ('Part of #5', issue(), 'open steps: S2 The check; S3 The job'),
                ('Part of #5: done S9', issue(), 'no step S9'), ('Part of #5: done S1', issue(), 'S1 is ticked already'),
                ('Part of #5: done S2, S3 is next', issue(), '"Part of #5: done S2, S3 is next" cannot be read'),
                ('Part of #5: done S2\n\nnew: x', issue(), 'directly below'),
                ('No issue: a typo\n\nDoes not fix #5 yet', issue(), 'GitHub itself may close #5'),
                ('Part of #5: done S2\n> Fixes #5', issue(), 'GitHub itself may close #5'),
                ('Part of #5: done S2', issue(body=BODY + BODY), 'cannot be read'),
                ('Fixes #5: done S2', issue(), 'on a line of its own'), ('Fixes #5\nnew: x', issue(), 'would be lost'),
                ('Fixes #5', waits, LABEL),
                ('Part of #5: nothing finished; new: x', issue(state='CLOSED', reason='NOT_PLANNED'), 'it is closed')):
            found = self.problems(body, one)
            self.assertEqual(len(found), 1, (body, found))
            self.assertIn(want, found[0])

    def test_it_says_what_merging_will_do(self):
        ticked = BODY.replace('[ ]', '[x]')
        for body, one, want in (
                ('Fixes #5', issue(), 'ticks S2, S3; closes it'), ('Fixes #5', issue(body=ticked), 'closes it'),
                ('Part of #5: done S2\nnew: x', issue(), 'ticks S2; adds the step "x"'),
                ('Part of #5: nothing finished; new: x', issue(body=ticked, state='CLOSED', reason='COMPLETED'),
                 'adds the step "x"; opens it again'),
                ('Part of #5: nothing finished', issue(), 'nothing'), ('Fixes #5', issue(body='No block'), 'closes it'),
                ('Part of #5', issue(body='No block'), 'a comment says what was done')):
            self.assertEqual(st.judge(100, body, REPO, {5: one}, LABEL), ([], [f'#5: {want}']), body)

    def test_done_steps_of_an_issue_without_a_block_are_words(self):
        plain = issue(body='No block')
        self.assertEqual(st.judge(100, 'Part of #5: done S1', REPO, {5: plain}, LABEL),
                         ([], ['#5: a comment says what was done']))
        self.assertEqual(planned(plain, pull(101, 'Part of #5: done S1 (the parser)')).notes,
                         {101: '#101 is merged: done S1, (the parser).'})

    def test_open_issues_that_name_a_changed_file(self):
        issues = [issue(1, 'see `a/b.py:3`'), issue(2, 'a/b.pyc, x/a/b.py, a/b.py.txt'), issue(3, 'a/b.py'),
                  issue(4, 'https://github.com/o/r/blob/main/a/b.py and ./c.md.')]
        self.assertEqual([(n, f) for n, _, f in st.related(['a/b.py', 'c.md'], issues, [3])],
                         [(4, ['a/b.py', 'c.md']), (1, ['a/b.py'])])


class MergePlan(unittest.TestCase):
    def test_ticks_adds_and_closes_when_no_step_is_left(self):
        p = planned(issue(), pull(101, 'Part of #5: done S2'))
        self.assertIn('- [x] S2 The check (#101)', p.body)
        self.assertEqual((p.state, p.notes), (None, {}))
        p = planned(issue(), pull(101, 'Part of #5: done S2'), pull(102, 'Part of #5: done S3'))
        self.assertEqual(p.state, 'closed')
        p = planned(issue(), pull(101, 'Part of #5: done S2, S3\nnew: The docs'))
        self.assertIn('- [ ] S4 The docs (from #101)', p.body)
        self.assertIsNone(p.state)

    def test_a_second_run_plans_nothing_and_a_tick_taken_off_by_hand_stays_off(self):
        one = pull(101, 'Part of #5: done S2\nnew: The docs')
        body = planned(issue(), one).body
        self.assertIsNone(planned(issue(body=body), one).body)
        self.assertIsNone(planned(issue(body=body.replace('[x] S2', '[ ] S2').replace('The docs', 'Docs')), one).body)

    def test_a_lost_write_is_done_again_without_a_second_new_step(self):
        one = pull(101, 'Part of #5: done S2\nnew: The docs')
        body = planned(issue(), one).body.replace('<!-- applied: #101 -->\n', '')
        self.assertEqual(planned(issue(body=body), one).body.count('(from #101)'), 1)

    def test_fixes_ticks_the_rest_also_when_github_closed_it(self):
        p = planned(issue(state='CLOSED', reason='COMPLETED'), pull(101, 'Fixes #5'))
        self.assertEqual((it.read_block(p.body).left(), p.state), ([], None))

    def test_never_closes_what_waits_for_the_owner_or_was_reopened(self):
        done = pull(101, 'Part of #5: done S2, S3')
        self.assertIsNone(planned(issue(labels=[LABEL]), done).state)
        self.assertIsNone(planned(issue(reopened='2026-12-09T11:00:00Z'), done).state)
        self.assertEqual(planned(issue(reopened='2026-12-01T11:00:00Z'), done).state, 'closed')

    def test_only_fixes_or_the_tick_of_the_last_open_step_closes(self):
        ticked = BODY.replace('[ ]', '[x]')
        for body in ('Part of #5: done S9', 'Part of #5: done S2'):
            self.assertIsNone(planned(issue(body=ticked), pull(101, body)).state, body)
        self.assertEqual(planned(issue(body=ticked), pull(101, 'Fixes #5')).state, 'closed')
        p = planned(issue(), pull(101, 'Part of #5: done S2, S3, S9'))
        self.assertEqual((it.read_block(p.body).left(), p.state), ([], None))
        self.assertIn('no step S9', p.notes[101])

    def test_fixes_leaves_a_reopened_issue_alone(self):
        for body in (BODY, 'No block'):
            p = planned(issue(body=body, reopened='2026-12-09T11:00:00Z'), pull(101, 'Fixes #5'))
            self.assertEqual((p.body, p.state, list(p.notes)), (None, None, [101] if body == BODY else []))

    def test_a_step_the_issue_got_after_the_merge_is_not_ticked(self):
        late, early = '2026-12-09T11:00:00Z', '2026-12-01T10:00:00Z'
        more = BODY.replace('S3 The job\n', 'S3 The job\n- [ ] S4 Windows\n')
        for before, now, body, left in (
                ('No block', BODY, 'Fixes #5', [2, 3]), ('No block', BODY, 'Part of #5: done S2', [2, 3]),
                (BODY, more, 'Fixes #5', [4]), (BODY, BODY.replace('The job', 'Other work'), 'Fixes #5', [3]),
                (BODY, BODY.replace('its own workflow', 'two workflows'), 'Fixes #5', [2]),
                (BODY + BODY, BODY, 'Fixes #5', []), (BODY, BODY.replace('Background', 'Edited'), 'Fixes #5', [])):
            with self.subTest((before, now, body)):
                p = planned(issue(body=now, edits=[(late, now), (early, before)]), pull(101, body))
                self.assertEqual((it.read_block(p.body).left(), p.state), (left, None if left else 'closed'))
                self.assertEqual(list(p.notes), [101] if left else [])
        p = planned(issue(edits=[(late, BODY)]), pull(101, 'Fixes #5'))   # the older text is gone: cannot tell
        self.assertEqual((it.read_block(p.body).left(), p.state, list(p.notes)), ([2, 3], None, [101]))

    def test_a_pull_request_merged_before_the_issue_was_created_changes_nothing(self):
        ticked = BODY.replace('[ ]', '[x]')
        for body, state, line in ((BODY, 'OPEN', 'Fixes #5'), ('No block', 'OPEN', 'Fixes #5'), (BODY, 'OPEN', 'Part of #5: done S2'),
                                  (ticked, 'CLOSED', 'Part of #5: nothing finished\nnew: x'), (BODY, 'OPEN', 'Fixes #4, #5')):
            with self.subTest((body, line)):
                p = planned(issue(body=body, state=state, created='2026-12-09T11:00:00Z'), pull(101, line))
                self.assertEqual((p.body, p.state, p.notes), (None, None, {}))

    def test_without_a_block(self):
        plain = issue(body='No block')
        p = planned(plain, pull(101, 'Part of #5: the reader'), pull(102, 'Part of #5\nnew: The docs'))
        self.assertEqual(p.notes, {101: '#101 is merged: the reader.', 102: '#102 is merged: Title 102. Still to do: The docs.'})
        self.assertEqual((p.body, p.state), (None, None))
        self.assertEqual(planned(plain, pull(101, 'Fixes #5')).state, 'closed')
        self.assertEqual(planned(plain, pull(101, 'Part of #5: nothing finished')).notes, {})

    def test_what_cannot_be_worked_in_is_reported_not_guessed(self):
        p = planned(issue(body=BODY + BODY), pull(101, 'Part of #5: done S2'))
        self.assertEqual((p.body, p.state, list(p.notes)), (None, None, [101]))
        p = planned(issue(), pull(101, 'Part of #5: done S2, S9'))
        self.assertIn('no step S9', p.notes[101])
        self.assertIn('[x] S2', p.body)
        p = planned(issue(), pull(101, 'Part of #5'))
        self.assertEqual((p.body, list(p.notes)), (None, [101]))
        for body in (BODY, BODY + BODY, 'No block'):
            for line in ('Part of #5: done S2, S3 is next', 'Fixes #4, #5 is still open'):
                p = planned(issue(body=body), pull(101, line))
                self.assertEqual((p.body, p.state), (None, None), line)
                self.assertIn(f'"{line}" cannot be read', p.notes[101])

    def test_a_revert_opens_the_work_again(self):
        fix, revert = pull(101, 'Fixes #5'), pull(102, 'Part of #5: nothing finished\nnew: S2 again, #101 was reverted')
        closed = issue(body=planned(issue(), fix).body, state='CLOSED', reason='COMPLETED')
        p = planned(closed, fix, revert)
        self.assertEqual((it.read_block(p.body).left(), p.state), ([4], 'open'))
        self.assertIsNone(planned({**closed, 'stateReason': 'NOT_PLANNED'}, fix, revert).state)

    def test_which_pull_requests_are_due(self):
        config = {**st.CONFIG_KEYS, 'exemptBranches': ['sync/*'], 'exemptBots': ['dependabot[bot]']}
        outside = {'lastEditedAt': '2026-12-09T12:00:00Z'}
        prs = [pull(1, ''), pull(2, '', merged='2026-12-08T10:00:00Z'), pull(3, '', merged='2026-12-01T10:00:00Z'),
               pull(4, '', baseRefName='other'), pull(5, '', headRefName='sync/v2'),
               pull(6, '', author={'__typename': 'Bot', 'login': 'dependabot'}), pull(7, '', **outside),
               pull(8, '', **{**outside, 'authorAssociation': 'MEMBER'})]
        found, skipped = st.due(prs, config, '2026-12-03T00:00:00Z', 'main')
        self.assertEqual(([p['number'] for p in found], [n for n, _ in skipped]), ([2, 1, 8], [7]))


class FakeGitHub:
    """Serves the queries issue_state.py sends from `issues` and `pulls`, and applies its writes. `before_write` runs
    once, between the first plan and the read right before the write; `fail_on` makes that
    issue's writes fail, or only those of one method: (issue, method)."""

    def __init__(self, issues, pulls):
        self.issues, self.pulls = {i['number']: i for i in issues}, pulls
        self.comments, self.writes, self.reads, self.fail_on, self.before_write = {}, [], 0, None, None

    def __call__(self, *args, stdin=None):
        ok, bad = (lambda out='': st.subprocess.CompletedProcess(args, 0, out, '')), \
            (lambda out='': st.subprocess.CompletedProcess(args, 1, out, 'gh: refused'))
        if args[1] == 'graphql':
            repo, errors = self.query(args[-1])
            text = json.dumps({'data': {'repository': {'nameWithOwner': REPO, **repo}}, 'errors': errors})
            return bad(text) if errors else ok(text)
        method, n, data = args[2], int(re.search(r'issues/(\d+)', args[3]).group(1)), json.loads(stdin)
        if self.fail_on in (n, (n, method)):
            return bad()
        self.writes.append((method, n))
        if method == 'POST':
            self.comments.setdefault(n, []).append(data['body'])
        else:
            assert method == 'PATCH' and set(data) <= {'body', 'state', 'state_reason'}, args
            i, at = self.issues[n], NOW.strftime('%Y-%m-%dT%H:%M:%SZ')
            if 'body' in data:
                i.update(lastEditedAt=at, edits=[(at, data['body']), *(i['edits'] or [(i['createdAt'], i['body'])])])
            self.issues[n].update({k: v.upper() if k == 'state' else v for k, v in data.items() if k != 'state_reason'})
        return ok()

    def query(self, text):
        if 'defaultBranchRef' in text:
            return {'defaultBranchRef': {'name': 'main'}}, []
        if 'pullRequests(' in text:
            return {'pullRequests': {'pageInfo': {'hasNextPage': False}, 'nodes': self.pulls}}, []
        if 'userContentEdits' in text:
            i = self.issues[int(re.search(r'issue\(number: (\d+)', text).group(1))]
            if i['edits'] is None:   # gone since the read before
                return {'issue': None}, [{'type': 'NOT_FOUND'}]
            return {'issue': {'userContentEdits': {'pageInfo': {'hasNextPage': False}, 'nodes': [
                {'editedAt': at, 'diff': body} for at, body in i['edits']]}}}, []
        out, errors = {}, []
        numbers = [int(n) for n in re.findall(r'i(\d+): issue', text)]
        if 'ISSUE_COMMENT' in text:
            return {f'i{n}': {'timelineItems': {'pageInfo': {'hasNextPage': False}, 'nodes': [
                {'body': b, 'authorAssociation': 'NONE', 'author': {'__typename': 'Bot'}}
                for b in self.comments.get(n, [])]}} for n in numbers}, []
        self.reads += 1
        if self.reads == 2 and self.before_write:
            self.before_write()
        for n in numbers:
            i = self.issues.get(n)
            out[f'i{n}'] = i and {
                '__typename': i.get('type', 'Issue'),
                **{k: i[k] for k in ('number', 'title', 'body', 'state', 'stateReason', 'lastEditedAt', 'createdAt')},
                'repository': {'nameWithOwner': i.get('moved', REPO)}, 'labels': {'nodes': [{'name': x} for x in i['labels']]},
                'timelineItems': {'nodes': [{'createdAt': i['reopenedAt']}] if i['reopenedAt'] else []}}
            errors += [] if i else [{'type': 'NOT_FOUND'}]
        return out, errors


class MergeRun(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = os.path.join(self.tmp.name, 'issues.json')
        self.write({'mode': 'require', 'mergedSince': '2026-12-01'})

    def write(self, state):
        with open(self.config, 'w') as f:
            json.dump({'labels': {}, 'state': state} if state is not None else {'labels': {}}, f)

    def run_merge(self, gh, *args):
        lines = []
        code = st.cli(['merge', '--repo', REPO, '--config', self.config, *args], env={}, gh=gh, out=lines.append, now=NOW)
        return code, '\n'.join(lines)

    def test_a_run_that_stopped_after_the_first_issue_is_finished_by_the_next_and_a_third_writes_nothing(self):
        gh = FakeGitHub([issue(5), issue(6), issue(7, body='No block')],
                        [pull(101, 'Part of #5: done S2\nPart of #6: done S2\nPart of #7')])
        gh.fail_on = 6
        self.assertEqual(self.run_merge(gh)[0], 1)
        self.assertEqual(gh.writes, [('PATCH', 5), ('POST', 7)])
        gh.fail_on = None
        self.assertEqual(self.run_merge(gh)[0], 0)
        self.assertEqual(gh.writes, [('PATCH', 5), ('POST', 7), ('PATCH', 6)])
        self.assertEqual((self.run_merge(gh)[0], len(gh.writes)), (0, 3))
        self.assertEqual([c.split('\n')[1] for c in gh.comments[7]], ['#101 is merged: Title 101.'])

    def test_a_run_that_stopped_after_the_comment_is_finished_by_the_next(self):
        gh = FakeGitHub([issue(5)], [pull(101, 'Part of #5: done S2, S9')])
        gh.fail_on = (5, 'PATCH')
        self.assertEqual((self.run_merge(gh)[0], gh.writes), (1, [('POST', 5)]))
        gh.fail_on = None
        self.assertEqual((self.run_merge(gh)[0], gh.writes), (0, [('POST', 5), ('PATCH', 5)]))

    def test_a_repaired_block_gets_the_comment_about_its_step_too(self):
        gh = FakeGitHub([issue(5, body=BODY + BODY)], [pull(101, 'Part of #5: done S2, S9')])
        self.run_merge(gh)
        gh.issues[5].update(body=BODY, lastEditedAt='2026-12-09T12:00:00Z',
                            edits=[('2026-12-09T12:00:00Z', BODY), ('2026-12-01T10:00:00Z', BODY + BODY)])
        for _ in range(2):
            self.assertEqual(self.run_merge(gh)[0], 0)
        self.assertEqual(gh.writes, [('POST', 5), ('POST', 5), ('PATCH', 5)])
        self.assertIn('no step S9', gh.comments[5][1])
        self.assertIn('[x] S2', gh.issues[5]['body'])

    def test_an_edit_made_while_it_ran_is_kept(self):
        gh = FakeGitHub([issue(5)], [pull(101, 'Part of #5: done S2')])
        gh.before_write = lambda: gh.issues[5].update(body=gh.issues[5]['body'].replace('Background', 'Edited'))
        self.assertEqual(self.run_merge(gh)[0], 0)
        self.assertIn('Edited', gh.issues[5]['body'])
        self.assertIn('[x] S2 The check (#101)', gh.issues[5]['body'])

    def test_a_step_added_by_an_earlier_pull_request_stays_open_in_one_run_and_in_two(self):
        first = pull(101, 'Part of #5: done S2\nnew: The docs')
        for line in ('Fixes #5', 'Part of #5: done S3, S4'):
            second, results = pull(102, line, merged='2026-12-09T10:01:00Z'), []
            for runs in ([[first, second]], [[first], [first, second]]):
                gh = FakeGitHub([issue(5)], [])
                for gh.pulls in runs:
                    self.assertEqual(self.run_merge(gh)[0], 0)
                results.append((gh.issues[5]['body'], gh.issues[5]['state'], gh.comments))
            with self.subTest(line):
                self.assertEqual(results[0], results[1])
                body, state, comments = results[0]
                self.assertEqual((it.read_block(body).left(), state, len(comments[5])), ([4], 'OPEN', 1))
                self.assertIn('S4 came or changed after the merge', comments[5][0])
        closed = planned(issue(state='CLOSED', reason='COMPLETED'), first, pull(102, 'Fixes #5'))   # by GitHub, for #102
        self.assertEqual((it.read_block(closed.body).left(), closed.state, list(closed.notes)), ([4], 'open', [102]))

    def test_an_issue_that_vanishes_before_the_write_is_skipped(self):
        edits = [('2026-12-09T12:00:00Z', BODY), ('2026-12-01T10:00:00Z', BODY)]
        gh = FakeGitHub([issue(5, edits=edits), issue(6, edits=edits)], [pull(101, 'Part of #5: done S2\nPart of #6: done S2')])
        gh.before_write = lambda: gh.issues[5].update(edits=None)
        code, out = self.run_merge(gh)
        self.assertEqual((code, gh.writes), (0, [('PATCH', 6)]))
        self.assertIn('::notice::issue-state: #5: gone since it was read', out)

    def test_a_moved_or_missing_issue_is_left_alone(self):
        gh = FakeGitHub([{**issue(5), 'moved': 'o/other'}, {**issue(6), 'type': 'PullRequest'}],
                        [pull(101, 'Part of #5: done S2\nPart of #6: done S2\nFixes #404')])
        code, out = self.run_merge(gh)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn('#5: no issue of this repository', out)
        self.assertIn('#6: no issue of this repository', out)

    def test_off_without_a_state_section_and_a_dry_run_writes_nothing(self):
        gh = FakeGitHub([issue(5)], [pull(101, 'Part of #5: done S2, S9')])
        self.assertIn('would write body', self.run_merge(gh, '--dry-run')[1])
        self.write(None)
        self.assertIn('off', self.run_merge(gh)[1])
        self.assertEqual(gh.writes, [])
        self.write({'mode': 'require'})   # no mergedSince: the first run would comment on a week of old merges
        self.assertEqual(self.run_merge(gh)[0], 1)


class CheckRun(unittest.TestCase):
    def test_require_fails_only_from_its_first_pull_request_and_never_for_the_related_issues(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, 'issues.json')
            with open(config, 'w') as f:
                json.dump({'state': {'mode': 'require', 'requireFrom': 100, 'mergedSince': '2026-12-01'}}, f)

            def run(number, broken=None, **more):
                pr = {**pull(number, 'Text'), 'state': 'OPEN', 'changedFiles': 0, **more}

                def gh(*args, stdin=None):
                    if broken and broken in args[-1]:
                        return st.subprocess.CompletedProcess(args, 1, '', 'HTTP 502')
                    none = {'pageInfo': {'hasNextPage': False}, 'nodes': []}
                    found = {'pullRequest': {**pr, 'files': none}, 'issues': none}
                    return st.subprocess.CompletedProcess(args, 0, json.dumps({'data': {'repository': found}}), '')
                lines = []
                return st.cli(['check', '--repo', REPO, '--pr', str(number), '--config', config], env={}, gh=gh,
                              out=lines.append), '\n'.join(lines)
            self.assertIn('::warning::issue-state: the body does not say', run(99)[1])
            self.assertEqual((run(99)[0], run(100)[0]), (0, 1))
            self.assertEqual(run(100, author={'__typename': 'Bot', 'login': 'renovate'})[0], 0)
            for part in ('files(', 'issues(states'):
                code, out = run(100, part, body='No issue: a typo')
                self.assertEqual(code, 0, out)
                self.assertIn('issue-state: #100 ok', out)
                self.assertIn('HTTP 502', out)
            self.assertEqual(run(100, 'changedFiles', body='No issue: a typo')[0], 1)

    def test_a_body_not_on_github_yet_is_judged_the_same_with_one_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, body_file = os.path.join(tmp, 'issues.json'), os.path.join(tmp, 'body.md')
            with open(config, 'w') as f:
                json.dump({'state': {'mode': 'require', 'requireFrom': 100, 'mergedSince': '2026-12-01',
                                     'exemptBranches': ['bot/*']}}, f)
            fake = FakeGitHub([issue(5)], [])
            queries = []

            def gh(*args, stdin=None):
                queries.append(args[-1])
                if 'pullRequest(' in args[-1]:
                    pr = {**pull(150, ''), 'state': 'CLOSED' if '150' in args[-1] else 'OPEN'}
                    issues = fake.query(args[-1])[0]
                    return st.subprocess.CompletedProcess(args, 0, json.dumps(
                        {'data': {'repository': {'nameWithOwner': REPO, 'pullRequest': pr, **issues}}}), '')
                return fake(*args, stdin=stdin)

            def run(body, *more):
                queries.clear()
                with open(body_file, 'w') as f:
                    f.write(body)
                lines = []
                code = st.cli(['check', '--repo', REPO, '--config', config, '--body-file', body_file, *more], env={},
                              gh=gh, out=lines.append)
                return code, '\n'.join(lines), len(queries)
            code, out, reads = run('## Issues\nPart of #5: done S9')
            self.assertEqual((code, reads), (1, 1), out)
            self.assertIn('::error::issue-state: #5: it has no step S9. Its open steps: S2 The check', out)
            self.assertIn('Part of #N: done S1, S3', out)
            self.assertEqual(run('## Issues\nPart of #5: done S2 (the check)')[::2], (0, 1))
            self.assertEqual(run('No issue: a typo')[::2], (0, 0))
            self.assertEqual(run('Text')[0], 1)
            self.assertEqual(run('Text', '--head', 'bot/x')[0], 0)
            self.assertEqual(run('Part of #5: done S9', '--pr', '150')[::2], (0, 1))   # closed: not checked
            self.assertEqual(run('Part of #5: done S9', '--pr', '99')[::2], (0, 1))    # before requireFrom: warns
            self.assertEqual(run('Part of #5: done S9', '--pr', '151')[::2], (1, 1))


class Machines(unittest.TestCase):
    KINDS = ['Windows PC', 'Windows Server without a window', 'Mac', 'Linux']
    GOOD = ('## Machines\n- Windows PC: works: the unit tests passed on windows-2025\n'
            '- **Windows Server without a window:** refuses: "Sign in on the desktop first."\n'
            '- Mac: works, the same unit tests passed\n  on macos-15\n- Linux: works (run by hand on Ubuntu 24.04)\n')

    def config(self, **more):
        return {**st.mc.KEYS, 'kinds': self.KINDS, **more}

    def test_each_kind_says_how_it_was_proven_or_what_the_person_sees(self):
        self.assertEqual(st.mc.lacking(self.GOOD, self.config()), [])
        self.assertEqual(st.mc.lacking('No issue: x', self.config()), ['the body has no `## Machines` section'])
        self.assertEqual(len(st.mc.lacking('## Machines\n' + '\n'.join(f'- {k}:' for k in self.KINDS), self.config())), 4)
        mac = '- Mac: works, the same unit tests passed\n  on macos-15\n'
        for line in ('', '- Mac:', '- Mac: not tried', '- Mac: later', '- Mac: works', '- Mac: works: not tried on this one',
                     '- Mac: works, but not tested yet on it', '- Mac: works: later in a follow-up', '- Mac: works: should be the same',
                     '- Mac: works: <how it was proven>', '- Mac: refuses', '- Mac: refuses: it says no to them',
                     '- Mac: refuses: "<the sentence the person sees>"', '- Mac: refuses: "not tried yet"', mac + mac,
                     '<!-- - Mac: works: the unit tests passed -->', '- macOS: works: the unit tests passed'):
            with self.subTest(line):
                lacks = st.mc.lacking(self.GOOD.replace(mac, line + '\n'), self.config())
                self.assertEqual([x.split(':')[0] for x in lacks], ['Mac'])

    def test_the_changed_files_decide_whether_it_is_needed(self):
        free = ['README.md', 'docs/user/a.png', '.github/workflows/ci.yml', 'apps/web/src/a.test.ts', 'tests/helper.py',
                'evals/case.json']
        config = self.config(free=['evals/*'])
        self.assertEqual(st.mc.usable([*free, 'apps/web/src/a.ts'], config), ['apps/web/src/a.ts'])
        self.assertEqual(st.judge_machines('docs only, CI-only', free, 0, config), [])
        self.assertIn('apps/web/src/a.ts', st.judge_machines('docs only, CI-only', [*free, 'apps/web/src/a.ts'], 0, config)[0])
        self.assertEqual(len(st.judge_machines('', free, 7, config)), 1)   # files nobody read are not known to be free

    def test_the_check_fails_from_its_first_pull_request_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            config, body_file, files = (os.path.join(tmp, n) for n in ('issues.json', 'body.md', 'files'))
            state = {'mode': 'require', 'requireFrom': 1, 'mergedSince': '2026-12-01', 'exemptBranches': ['import/*']}

            def run(number, body, paths, *more, head='x', machines={'kinds': self.KINDS, 'from': 100}, broken=False):
                with open(config, 'w') as f:
                    json.dump({'state': state, 'machines': machines}, f)
                with open(body_file, 'w') as f:
                    f.write(body)
                with open(files, 'w') as f:
                    f.write(''.join(f'{p}\0' for p in paths))

                def gh(*args, stdin=None):
                    if broken and 'files(' in args[-1]:
                        return st.subprocess.CompletedProcess(args, 1, '', 'HTTP 502')
                    none = {'pageInfo': {'hasNextPage': False}, 'nodes': []}
                    pr = {**pull(number, body), 'headRefName': head, 'state': 'OPEN', 'changedFiles': len(paths),
                          'files': {**none, 'nodes': [{'path': p} for p in paths]}}
                    return st.subprocess.CompletedProcess(args, 0, json.dumps(
                        {'data': {'repository': {'pullRequest': pr, 'issues': none}}}), '')
                lines = []
                code = st.cli(['check', '--repo', REPO, '--config', config, *(['--pr', str(number)] if number else []),
                               *(x.replace('BODY', body_file).replace('FILES', files) for x in more)], env={}, gh=gh,
                              out=lines.append)
                return code, '\n'.join(lines)
            app, text = ['apps/web/src/a.ts'], 'No issue: a typo\n'
            code, out = run(100, text, app)
            self.assertEqual(code, 1)
            self.assertIn('::error::issue-state: Machines: the body has no `## Machines` section', out)
            self.assertIn('- Windows Server without a window: works: <how it was proven>', out)
            self.assertNotIn('the body needs an Issues part', out)
            self.assertEqual(run(100, text + self.GOOD, app)[0], 0)
            self.assertEqual(run(100, text, ['README.md'])[0], 0)
            self.assertEqual(run(99, text, app)[0], 0)   # opened before the check
            self.assertEqual(run(100, text, app, head='import/1')[0], 0)   # an upstream import
            self.assertEqual(run(100, text, app, machines=None)[0], 0)
            self.assertEqual(run(100, text + self.GOOD, app, broken=True)[0], 1)   # could not read: never a pass
            for wrong in ({}, {'kinds': []}, {'kinds': ['Mac'], 'typo': 1}, {'kinds': ['Mac'], 'from': '9'}):
                self.assertEqual(run(99, text, app, machines=wrong)[0], 1, wrong)
            local = ('--body-file', 'BODY')
            self.assertEqual(run(None, text, app, *local, '--files-from', 'FILES')[0], 1)
            self.assertEqual(run(None, text, ['README.md'], *local, '--files-from', 'FILES')[0], 0)
            self.assertEqual(run(100, text, app, *local)[0], 1)
            self.assertEqual(run(99, text, app, *local)[0], 0)
            code, out = run(None, text, app, *local)   # its files are not known here: said, and left to CI
            self.assertEqual(code, 0)
            self.assertIn('the Machines section was not checked', out)


if __name__ == '__main__':
    unittest.main()
