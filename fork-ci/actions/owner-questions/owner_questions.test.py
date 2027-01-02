"""owner_questions.py: the rule's shared cases, the config file, and list and label mode against a fake `gh api`
that serves issues and comments and records every write.
Run: python3 fork-ci/actions/owner-questions/owner_questions.test.py
"""
import copy, datetime, json, os, subprocess, sys, tempfile, unittest
from unittest import mock

sys.dont_write_bytecode = True   # the tests import owner_questions.py: leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import owner_questions as oq   # noqa: E402

with open(os.path.join(HERE, 'rule-cases.json'), encoding='utf-8') as f:
    CASES = json.load(f)
with open(os.path.join(HERE, 'template-cases.json'), encoding='utf-8') as f:
    TEMPLATE_CASES = json.load(f)['cases']
DOC = os.path.join(HERE, '..', '..', '..', 'docs', 'fork', 'owner-questions.md')
RULES = {'default': oq.DEFAULT_RULE, 'renamed': CASES['renamedRule']}
LABEL = oq.DEFAULT_RULE['label']


DECIDED_AT = '2026-11-20T10:00:00Z'


def comment(body, association='OWNER', at=DECIDED_AT):
    return {'body': body, 'authorAssociation': association, 'createdAt': at}


def issue(number, title, labels=(), comments=(), pull=False, labelled_at=(), body=None):
    """A plain string comment is the owner's. Label events are (time, by a bot)."""
    return {'number': number, 'title': title, 'labels': list(labels), 'pull': pull, 'body': body,
            'comments': [c if isinstance(c, dict) else comment(c) for c in comments],
            'events': [{'label': LABEL, 'bot': e[1], 'createdAt': e[0]} for e in labelled_at]}


class FakeGh:
    """GitHub pages, comment read-back and the writes in order."""

    def __init__(self, repos, fail=None):
        self.repos, self.fail, self.writes = copy.deepcopy(repos), fail, []

    def __call__(self, *args, input=None):
        done = lambda out='', code=0, err='': subprocess.CompletedProcess(args, code, out, err)   # noqa: E731
        path = args[3] if '-X' in args else args[2] if '--paginate' in args else args[1]
        if self.fail == path:
            return done(code=1, err='HTTP 502')
        parts = path.split('?')[0].split('/')
        repo = '/'.join(parts[1:3])
        issues = self.repos[repo]

        def detail(i):
            return {'number': i['number'], 'title': i['title'], 'html_url': f'https://github.com/{repo}/issues/{i["number"]}',
                    'comments': len(i['comments']), 'labels': [{'name': name} for name in i['labels']],
                    'body': i['body'], 'state': i.get('state', 'open'), **({'pull_request': {}} if i['pull'] else {})}

        if parts[3:] == ['issues']:
            state = 'open' if 'state=open' in path else 'closed'
            return done(json.dumps([[detail(i) for i in issues if i.get('state', 'open') == state]]))
        found = next(i for i in issues if i['number'] == int(parts[4]))
        if '-X' in args:
            method = args[2]
            self.writes.append((method, path, json.loads(input) if input else None))
            if self.fail == method + ' 404':
                return done(code=1, err='gh: Not Found (HTTP 404)')
            if self.fail == method:
                return done(code=1, err='refused')
            if parts[5] == 'comments':
                found['comments'].append(comment(json.loads(input)['body'], 'NONE'))
                if self.fail == 're-asked':
                    found['events'].append({'label': LABEL, 'bot': False, 'createdAt': '2026-12-01T00:00:00Z'})
            elif method == 'DELETE':
                found['labels'].remove(LABEL)
            return done()
        if len(parts) == 5:
            if self.fail == 'reopened':
                found['state'] = 'open'
            return done(json.dumps(detail(found)))
        if parts[5] == 'comments':
            rows = [{'id': n, 'body': c['body'], 'author_association': c['authorAssociation'],
                     'created_at': c['createdAt']} for n, c in enumerate(found['comments'], 1)]
            if self.fail == 'short':
                rows = rows[:-1]
        else:
            events = found['events'] or [{'label': LABEL, 'bot': True, 'createdAt': '2026-10-01T00:00:00Z'}]
            rows = [{'id': n, 'event': 'labeled', 'label': {'name': e['label']}, 'created_at': e['createdAt'],
                     'actor': {'type': 'Bot' if e['bot'] else 'User'}} for n, e in enumerate(events, 1)]
            if found.get('missing_actor'):
                rows[0]['actor'] = None
            if self.fail == 'no events':
                rows = []
        return done(json.dumps([rows]))


def run(repos, mode='list', config=None, fail=None, gh=None, template=None):
    gh, lines = gh or FakeGh(repos, fail), []
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, 'issues.json')
        if config is not None:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(config if isinstance(config, str) else json.dumps(config))
        env = {'GITHUB_OUTPUT': os.path.join(tmp, 'out'), 'GITHUB_STEP_SUMMARY': os.path.join(tmp, 'summary')}
        argv = ['--config', path, '--repo', 'acme/web', '--mode', mode] + (['--template', template] if template else [])
        code = oq.cli(argv, env=env, gh=gh, out=lines.append)
        def read(p):
            if not os.path.exists(p):
                return ''
            with open(p, encoding='utf-8') as f:
                return f.read()
        outputs = dict(line.split('=', 1) for line in read(env['GITHUB_OUTPUT']).splitlines())
        return code, gh.writes, outputs, read(env['GITHUB_STEP_SUMMARY']), lines


class SharedRuleCases(unittest.TestCase):
    """Does this copy of the rule answer every case the TypeScript rule answers, with the same defaults?"""

    def test_defaults_are_the_shared_ones(self):
        self.assertEqual(oq.DEFAULT_RULE, CASES['defaultRule'])

    def test_question_cases(self):
        for case in CASES['questions']:
            with self.subTest(case['title']):
                self.assertIs(oq.is_owner_question(case['title'], case['labels'], RULES[case['rule']]), case['expect'])

    def test_decision_cases(self):
        for case in CASES['decisions']:
            with self.subTest(case['body']):
                self.assertIs(oq.is_owner_decision(case['body'], RULES[case['rule']]), case['expect'])

    def test_decision_comment_cases(self):
        """Fix round 1 of #1121: only the owner, a member or a collaborator decides."""
        self.assertTrue(CASES['decisionComments'])
        for case in CASES['decisionComments']:
            given = {k: case[k] for k in ('body', 'authorAssociation') if k in case}
            with self.subTest(given):
                self.assertIs(oq.is_owner_decision_comment(given, RULES[case['rule']]), case['expect'])

    def test_answer_cases(self):
        """#1121 follow-up: the re-ask rule is in the shared cases, so T3's page and this action agree on it."""
        self.assertTrue(CASES['answers'])
        for case in CASES['answers']:
            with self.subTest(case['//']):
                self.assertIs(oq.is_answered(case['labelled'], case['comments'], case['labelEvents'],
                                             RULES[case['rule']]), case['expect'])


class Config(unittest.TestCase):
    """Which repositories and rule does a project's config give, and is a broken one refused?"""

    def load(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'issues.json')
            if text is not None:
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(text)
            return oq.load_config(path, 'acme/web')

    def test_no_file_reads_this_repository_with_the_defaults(self):
        self.assertEqual(self.load(None), (['acme/web'], oq.DEFAULT_RULE))

    def test_named_repositories_and_a_renamed_rule(self):
        repos, rule = self.load(json.dumps({'repositories': ['me/web', 'me/docs', 'me/web'],
                                            'ownerQuestions': {'label': 'needs-decision'}}))
        self.assertEqual(repos, ['me/web', 'me/docs'])
        self.assertEqual(rule, {**oq.DEFAULT_RULE, 'label': 'needs-decision'})

    def test_a_broken_file_is_refused(self):
        for text in ('{ nope', '[]', '{"repositories": "me/web"}', '{"repositories": ["me web"]}',
                     '{"ownerQuestions": {"labels": "x"}}', '{"ownerQuestions": {"label": ""}}',
                     '{"ownerQuestions": {"topicQuestionTitles": "yes"}}'):
            with self.subTest(text), self.assertRaises(oq.ConfigError):
                self.load(text)

    def test_an_empty_repository_list_is_refused_with_a_clear_message(self):
        """Fix round 1 of #1121: `"repositories": []` read nothing and went green with a count of 0."""
        with self.assertRaisesRegex(oq.ConfigError, 'repositories is empty'):
            self.load('{"repositories": []}')
        code, writes, outputs, _, lines = run(REPO, mode='label', config={'repositories': []})
        self.assertEqual((code, writes, outputs), (1, [], {}))
        self.assertIn('repositories is empty', lines[0])


REPO = {'acme/web': [
    issue(1, 'Owner question: which runner?'),                                       # waiting, by title
    issue(2, 'Bug', labels=[LABEL]),                                                  # waiting, by label
    issue(3, 'Issues page Q1: how far?', labels=[LABEL], comments=['A note', 'Owner decision: B']),  # answered
    issue(4, 'Owner question: done by hand', comments=['**Owner decision:** yes']),   # answered, no label
    issue(5, 'Owner question: waits despite a status note', comments=['Owner decision needed soon']),
    issue(6, 'Plain bug', comments=['Owner decision: unrelated']),                    # not a question
    issue(7, 'Owner question: a pull request', pull=True),                           # pull requests are left out
]}


class ListMode(unittest.TestCase):
    """Which questions does list mode report, and does it write nothing?"""

    def test_lists_the_waiting_questions_and_writes_nothing(self):
        code, writes, outputs, summary, lines = run(REPO)
        self.assertEqual(code, 0)
        self.assertEqual(writes, [])
        self.assertEqual(outputs['count'], '3')
        self.assertEqual([q['number'] for q in json.loads(outputs['questions'])], [1, 2, 5])
        self.assertIn('Owner questions waiting: 3', summary)
        self.assertNotIn('Label', summary)

    def test_reads_every_named_repository(self):
        repos = {**REPO, 'me/docs': [issue(9, 'Docs Q2: one page or two?')]}
        code, _, outputs, _, _ = run(repos, config={'repositories': ['acme/web', 'me/docs']})
        self.assertEqual(code, 0)
        self.assertEqual([(q['repo'], q['number']) for q in json.loads(outputs['questions'])],
                         [('acme/web', 1), ('acme/web', 2), ('acme/web', 5), ('me/docs', 9)])

    def test_a_title_cannot_start_a_workflow_command_or_break_the_table(self):
        code, _, _, summary, lines = run({'acme/web': [issue(1, 'Owner question: x\n::error::y | z')]})
        self.assertEqual(code, 0)
        self.assertFalse(any(line.startswith('::') for line in lines))
        self.assertIn('x ::error::y \\| z', summary)


def removal(number):
    path = f'repos/acme/web/issues/{number}'
    return [('POST', path + '/comments', mock.ANY), ('DELETE', path + '/labels/status%3Aneeds-owner-decision', None)]


class LabelMode(unittest.TestCase):
    """Does label mode put the label on exactly the waiting questions and take it off the answered ones?"""

    def test_labels_waiting_and_unlabels_answered(self):
        code, writes, outputs, summary, _ = run(REPO, mode='label')
        self.assertEqual(code, 0)
        self.assertEqual(writes, [
            ('POST', 'repos/acme/web/issues/1/labels', {'labels': [LABEL]}),
            ('POST', 'repos/acme/web/issues/3/comments', mock.ANY),
            ('DELETE', 'repos/acme/web/issues/3/labels/status%3Aneeds-owner-decision', None),
            ('POST', 'repos/acme/web/issues/5/labels', {'labels': [LABEL]}),
        ])
        self.assertEqual(outputs['changed'], '3')
        self.assertIn('labelled acme/web#1, unlabelled acme/web#3, labelled acme/web#5', summary)

    def test_a_second_run_changes_nothing(self):
        settled = {'acme/web': [issue(1, 'Owner question: x', labels=[LABEL]),
                                issue(3, 'Topic Q1: y', comments=['Owner decision: z'])]}
        _, writes, outputs, _, _ = run(settled, mode='label')
        self.assertEqual(writes, [])
        self.assertEqual(outputs['changed'], '0')

    def test_a_renamed_rule_labels_with_its_own_label(self):
        repos = {'acme/web': [issue(1, 'Decision needed: x'), issue(2, 'Owner question: not under this rule')]}
        _, writes, _, _, _ = run(repos, mode='label', config={
            'ownerQuestions': {'label': 'needs-decision', 'titlePrefixes': ['Decision needed']}})
        self.assertEqual(writes, [('POST', 'repos/acme/web/issues/1/labels', {'labels': ['needs-decision']})])


class WhoDecides(unittest.TestCase):
    """Fix round 1 of #1121: does only a decider's decision, newer than the question's last asking, answer it?"""

    STRANGER = comment('Owner decision: closed, not needed', association='NONE')

    def test_a_strangers_decision_leaves_a_label_only_question_labelled(self):
        repos = {'acme/web': [issue(7, 'Pick the default region', labels=[LABEL], comments=[self.STRANGER])]}
        code, writes, outputs, _, _ = run(repos, mode='label')
        self.assertEqual((code, writes), (0, []))
        self.assertEqual([q['number'] for q in json.loads(outputs['questions'])], [7])

    def test_a_strangers_decision_does_not_answer_a_title_question(self):
        repos = {'acme/web': [issue(1, 'Owner question: x', comments=[self.STRANGER])]}
        _, writes, outputs, _, _ = run(repos, mode='label')
        self.assertEqual(writes, [('POST', 'repos/acme/web/issues/1/labels', {'labels': [LABEL]})])
        self.assertEqual(outputs['count'], '1')

    def test_a_member_or_collaborator_decides(self):
        for who in ('MEMBER', 'COLLABORATOR'):
            repos = {'acme/web': [issue(2, 'Bug', labels=[LABEL], comments=[self.STRANGER,
                                                                             comment('Owner decision: B', who)])]}
            with self.subTest(who):
                _, writes, outputs, _, _ = run(repos, mode='label')
                self.assertEqual(writes, removal(2))
                self.assertEqual(outputs['count'], '0')

    def test_a_question_asked_again_after_an_old_decision_keeps_its_label(self):
        repos = {'acme/web': [issue(7, 'Deploy plan', labels=[LABEL], comments=['Owner decision: use A'],
                                    labelled_at=[('2026-11-01T00:00:00Z', False), ('2026-11-25T00:00:00Z', False)])]}
        for _ in range(2):   # every hourly run, not only the first
            _, writes, outputs, _, _ = run(repos, mode='label')
            self.assertEqual(writes, [])
            self.assertEqual(outputs['count'], '1')

    def test_a_decision_after_the_label_answers(self):
        repos = {'acme/web': [issue(7, 'Deploy plan', labels=[LABEL], comments=['Owner decision: use A'],
                                    labelled_at=[('2026-11-01T00:00:00Z', False)])]}
        _, writes, _, _, _ = run(repos, mode='label')
        self.assertEqual(writes, removal(7))

    def test_a_label_this_action_put_on_after_the_decision_does_not_ask_again(self):
        # the owner decided while a run labelled the title question: the next run takes the label off
        repos = {'acme/web': [issue(1, 'Owner question: x', labels=[LABEL], comments=['Owner decision: no'],
                                    labelled_at=[('2026-11-20T10:00:05Z', True)])]}
        _, writes, _, _, _ = run(repos, mode='label')
        self.assertEqual(writes, removal(1))


class DatedDecisions(unittest.TestCase):
    """#1121 follow-up: this repository's #80 and #900 answer in the dated form; label mode must not keep them waiting."""

    def test_a_dated_decision_answers_a_labelled_question(self):
        repos = {'acme/web': [
            issue(80, 'Owner question: may agents merge?', labels=[LABEL],
                  comments=['Owner decision 2026-11-14: **yes**. Go.'], labelled_at=[('2026-11-10T00:00:00Z', False)]),
            issue(900, 'Issues page Q2: one list?', comments=['Owner decision 2026-11-27 (in chat, #1073): keep both.']),
        ]}
        code, writes, outputs, _, _ = run(repos, mode='label')
        self.assertEqual(code, 0)
        self.assertEqual(writes, removal(80))
        self.assertEqual(outputs['count'], '0')


class WaitingList(unittest.TestCase):
    def test_interrupted_after_comment_finishes_once_then_stays_off(self):
        for record in ('Owner decision (in chat): yes', 'Owner decision: parked until #42 ships',
                       'Waiting list: no open question.', 'Waiting list: no open question. Orchestrator decision: one lane.'):
            with self.subTest(record):
                question = issue(3, 'Owner question: build it?', [LABEL], [record])
                gh = FakeGh({'acme/web': [question]}, fail='DELETE')
                self.assertEqual(run(None, mode='label', gh=gh)[0], 1)
                gh.fail = None
                for _ in range(2):
                    self.assertEqual(run(None, mode='label', gh=gh)[0], 0)
                self.assertEqual([w[0] for w in gh.writes], ['POST', 'DELETE', 'DELETE'])
                note = gh.writes[0][2]['body']
                self.assertIn('To undo', note)
                self.assertIn(LABEL, note)
                self.assertFalse(note.startswith('Owner decision'))
                if 'parked' in record:
                    self.assertIn('return event', note)

    def test_closed_issues_lose_only_the_label_unless_reopened_during_verification(self):
        repos = {'acme/web': [dict(issue(7, 'Plan', [LABEL]), state='closed')]}
        self.assertEqual(run(repos, mode='label')[:2], (0, removal(7)[1:]))
        self.assertEqual(run(repos, mode='label', fail='reopened')[:2], (1, []))

    def test_bad_history_between_two_good_issues_stays_private_and_does_not_stop_cleanup(self):
        issues = [issue(n, 'Private title', [LABEL], ['Owner decision: private answer']) for n in (1, 2, 3)]
        issues[1]['missing_actor'] = True
        code, writes, outputs, report, lines = run({'acme/web': issues}, mode='label')
        self.assertEqual((code, writes, outputs), (1, removal(1) + removal(3), {}))
        for text in (report, '\n'.join(lines)):
            self.assertIn('skipped: acme/web#2', text)
            self.assertIn('missing label actor', text)
            self.assertNotIn('private', text.lower())

    def test_reask_including_same_login_and_unreadable_history_leave_the_label(self):
        repos = {'acme/web': [issue(7, 'Plan', [LABEL], ['Owner decision: first part only'],
                                    labelled_at=[('2026-11-25T00:00:00Z', False)])]}
        self.assertEqual(run(repos, mode='label')[2]['count'], '1')
        for fail in ('short', 'no events', 're-asked', 'POST', 'repos/acme/web/issues/7/events?per_page=100'):
            with self.subTest(fail):
                gh = FakeGh({'acme/web': [issue(7, 'Plan', [LABEL], ['Owner decision: yes'])]}, fail=fail)
                self.assertEqual(run(None, mode='label', gh=gh)[0], 1)
                self.assertFalse(any(w[0] == 'DELETE' for w in gh.writes))

    def test_cut_off_after_a_full_page_does_not_hide_a_reask(self):
        gh = mock.Mock(side_effect=[subprocess.CompletedProcess([], 0, json.dumps([[{}] * 100])),
                                    subprocess.CompletedProcess([], 0, '[{"event":"labeled"}]')])
        with self.assertRaisesRegex(RuntimeError, 'incomplete pages'):
            oq._pages(gh, 'repos/acme/web/issues/7/events?per_page=100')

    def test_flags_ambiguous_evidence_without_acting_on_it(self):
        gh = FakeGh({'acme/web': [
            issue(1, 'Roadmap', [LABEL], body='Approved in chat.\n- [ ] See #8'),
            issue(2, 'Reversible technical choice', [LABEL], ['Owner decision: later']),
            issue(3, 'Design', [LABEL], [comment('Waiting list: no open question.', 'NONE')]),
        ]})
        code, _, outputs, summary, _ = run(None, mode='label', gh=gh)
        self.assertEqual((code, outputs['count'], gh.writes), (0, '3', []))
        for flag in ('missing clear question', 'missing recommendation', 'orchestrator to decide',
                     'questions tracked separately', 'check again for a decision'):
            self.assertIn(flag, summary)


class GitHubTimes(unittest.TestCase):
    """GitHub writes times as `2026-11-20T10:00:00Z`. Python before 3.11 cannot read the `Z` with fromisoformat: is a
    hand-labelled question still answered by a newer decision there, rather than waiting for ever?"""

    class Py310(datetime.datetime):
        @classmethod
        def fromisoformat(cls, text):
            if text.endswith('Z'):
                raise ValueError(f'Invalid isoformat string: {text!r}')
            return super().fromisoformat(text)

    def test_a_z_time_reads_as_utc(self):
        with mock.patch.object(oq.datetime, 'datetime', self.Py310):
            self.assertEqual(oq._time('2026-11-20T10:00:00Z', None), 1795168800.0)
        self.assertEqual(oq._time('2026-11-20T10:00:00', None), 1795168800.0)   # no zone: UTC, as GitHub's
        self.assertIsNone(oq._time('20 November', None))

    def test_a_decision_after_a_persons_label_answers_where_z_is_unreadable(self):
        repos = {'acme/web': [issue(7, 'Deploy plan', labels=[LABEL], comments=['Owner decision: use A'],
                                    labelled_at=[('2026-11-01T00:00:00Z', False)])]}
        with mock.patch.object(oq.datetime, 'datetime', self.Py310):
            code, writes, outputs, _, _ = run(repos, mode='label')
        self.assertEqual(code, 0)
        self.assertEqual(writes, removal(7))
        self.assertEqual(outputs['count'], '0')


class Failures(unittest.TestCase):
    """Does a failed read, write or config stop the step red, with no outputs claiming a count?"""

    def test_a_failed_listing_fails_the_step(self):
        code, writes, outputs, _, lines = run(REPO, fail='repos/acme/web/issues?state=open&per_page=100')
        self.assertEqual(code, 1)
        self.assertEqual((writes, outputs), ([], {}))
        self.assertTrue(lines[0].startswith('::error::owner-questions: gh api'))

    def test_a_failed_comment_read_fails_rather_than_guessing(self):
        code, _, outputs, _, _ = run(REPO, fail='repos/acme/web/issues/3/comments?per_page=100')
        self.assertEqual((code, outputs), (1, {}))

    def test_a_refused_label_write_fails_the_step(self):
        code, writes, outputs, _, lines = run(REPO, mode='label', fail='POST')
        self.assertEqual(code, 1)
        # Both title labels and the reason comment were attempted, no delete followed the refusal.
        self.assertEqual([w[0] for w in writes], ['POST', 'POST', 'POST'])
        self.assertEqual(outputs, {})
        self.assertIn('could not change the label on acme/web#1', lines[0])

    def test_a_label_already_gone_before_the_delete_is_not_an_error(self):
        """Fix round 1 of #1121: someone took the label off between the read and the DELETE (a 404)."""
        code, writes, outputs, _, lines = run(REPO, mode='label', fail='DELETE 404')
        self.assertEqual(code, 0, lines)
        self.assertEqual(len(writes), 4)
        self.assertEqual(outputs['changed'], '2')
        self.assertNotIn('unlabelled: acme/web#3', lines)

    def test_another_failed_delete_still_fails_the_step(self):
        code, _, outputs, _, lines = run(REPO, mode='label', fail='DELETE')
        self.assertEqual((code, outputs), (1, {}))
        self.assertIn('could not change the label on acme/web#3', lines[0])

    def test_a_broken_config_fails_before_any_read(self):
        code, writes, outputs, _, lines = run(REPO, config='{ nope')
        self.assertEqual((code, writes, outputs), (1, [], {}))
        self.assertIn('could not be read', lines[0])

FULL = '\n'.join(TEMPLATE_CASES[0]['body'])   # a body that follows the template


class TemplateCases(unittest.TestCase):
    """Which template parts does each shared case lack (template-cases.json)?"""

    def test_template_cases(self):
        self.assertGreater(len(TEMPLATE_CASES), 10)
        for case in TEMPLATE_CASES:
            body = case['body'] if isinstance(case['body'], str) else '\n'.join(case['body'])
            with self.subTest(case['name']):
                self.assertEqual(oq.template_gaps(body), case['missing'])

    def test_quick_yes_shared_cases(self):
        for case in CASES['quickYes']:
            with self.subTest(case['//']):
                self.assertEqual(oq.quick_yes(case['body']), case['expect'])

    def test_no_text_lacks_every_part(self):
        self.assertEqual(oq.template_gaps(None), ['recommendation', 'options', 'if no answer', 'not checked'])

    def test_the_parts_are_named_in_one_order(self):
        names = {name for case in TEMPLATE_CASES for name in case['missing']}
        self.assertEqual(names, set(oq.TEMPLATE_PARTS))


class TemplateReport(unittest.TestCase):
    """Does the step say which parts each waiting question lacks, without failing or writing anything?"""

    REPOS = {'acme/web': [
        issue(1, 'Owner question: full', body=FULL),
        issue(2, 'Owner question: bare', body='Which one?'),
        issue(3, 'Owner question: answered', body='Which one?', comments=['Owner decision: a']),
        issue(4, 'Owner question: no text'),
    ]}

    def test_reports_the_missing_parts_of_each_waiting_question(self):
        code, writes, outputs, summary, lines = run(self.REPOS)
        self.assertEqual((code, writes, outputs['count']), (0, [], '3'))
        self.assertEqual(json.loads(outputs['incomplete']), [
            {'repo': 'acme/web', 'number': 2, 'missing': ['recommendation', 'options', 'if no answer', 'not checked']},
            {'repo': 'acme/web', 'number': 4, 'missing': ['recommendation', 'options', 'if no answer', 'not checked']},
        ])
        self.assertIn('| Issue | Title | Template |', summary)
        self.assertIn('| [acme/web#1](https://github.com/acme/web/issues/1) | Owner question: full | ok |', summary)
        self.assertIn('| Owner question: bare | lacks: recommendation, options, if no answer, not checked |', summary)
        self.assertIn('template: acme/web#2 lacks recommendation, options, if no answer, not checked', lines)
        self.assertFalse(any('#1 lacks' in line or '#3' in line for line in lines if line.startswith('template:')))

    def test_label_mode_reports_too_and_labels_as_before(self):
        code, writes, outputs, _, _ = run(self.REPOS, mode='label')
        self.assertEqual(code, 0)
        self.assertEqual([w[1] for w in writes], [f'repos/acme/web/issues/{n}/labels' for n in (1, 2, 4)])
        self.assertEqual([q['number'] for q in json.loads(outputs['incomplete'])], [2, 4])

    def test_off_reports_nothing(self):
        code, writes, outputs, summary, lines = run(self.REPOS, template='off')
        self.assertEqual((code, writes, outputs['count'], outputs['incomplete']), (0, [], '3', '[]'))
        self.assertIn('| Issue | Title |\n', summary)
        self.assertNotIn('Template', summary)
        self.assertFalse(any(line.startswith('template:') for line in lines))

    def test_a_body_cannot_reach_the_log_or_the_summary(self):
        body = '::error::x\n| y |\nRecommendation: ::warning::z'
        code, _, outputs, summary, lines = run({'acme/web': [issue(1, 'Owner question: q', body=body)]})
        self.assertEqual(code, 0)
        self.assertFalse(any('::' in line for line in lines))
        self.assertNotIn('::', summary)
        self.assertNotIn('::', outputs['incomplete'])

    def test_the_question_list_output_keeps_its_fields(self):
        _, _, outputs, _, _ = run(self.REPOS)
        self.assertEqual(set(json.loads(outputs['questions'])[0]), {'repo', 'number', 'title', 'url', 'labelled'})


class TemplateDoc(unittest.TestCase):
    def test_the_documented_example_passes_the_check(self):
        """docs/fork/owner-questions.md: the filled example follows its own template."""
        with open(DOC, encoding='utf-8') as f:
            text = f.read()
        example = text.split('<!-- example -->', 1)[1].split('```markdown\n', 1)[1].split('```', 1)[0]
        self.assertEqual(oq.template_gaps(example), [])

    def test_the_documented_parts_are_the_checked_ones(self):
        with open(DOC, encoding='utf-8') as f:
            text = f.read()
        for name in oq.TEMPLATE_PARTS:
            with self.subTest(name):
                self.assertIn(f'`{name}`', text)


class Readme(unittest.TestCase):
    def test_the_example_workflow_runs_on_the_default_branch_only(self):
        """Fix round 1 of #1121: a workflow_dispatch on a branch read that branch's config (any label), so the job runs
        only when the ref is the default branch. #1121 follow-up: a trigger whose payload may have no repository (a
        schedule) would be skipped by that condition every time; #1255 runs it on issue events instead of a timer, so
        every trigger of the example carries the repository (and an issue event runs on the default branch)."""
        import yaml
        with open(os.path.join(HERE, 'README.md'), encoding='utf-8') as f:
            text = f.read()
        example = yaml.safe_load(text.split('```yaml\n', 1)[1].split('```', 1)[0])
        triggers = set(example[True])   # YAML 1.1 reads the key `on` as true
        self.assertIn('workflow_dispatch', triggers)
        self.assertLessEqual(triggers, {'issues', 'issue_comment', 'workflow_dispatch'})   # no schedule
        self.assertEqual(example['jobs']['label']['if'],
                         "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)")


if __name__ == '__main__':
    unittest.main()
