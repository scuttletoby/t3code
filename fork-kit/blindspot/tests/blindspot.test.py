"""blindspot.py: the blind-spot explorer's findings and how they are filed (#869). The example holds; each rule refuses
the findings that break it and names the problem; a key an issue already carries (open or closed) is never filed
again; at most --max issues per run; a run with nothing new posts one note (once per day) instead of issues; a failed
write stops the run; the command line's exit codes; and README.md names exactly the format's keys.

  python3 -I -B fork-kit/blindspot/tests/blindspot.test.py
"""
import copy, io, json, os, stat, sys, tempfile, unittest
from contextlib import redirect_stderr, redirect_stdout

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, KIT)
import blindspot  # noqa: E402

with open(os.path.join(KIT, 'findings.example.json'), encoding='utf-8') as f:
    EXAMPLE = json.load(f)


def found(change=None):
    r = copy.deepcopy(EXAMPLE)
    if change:
        change(r)
    return r


def quiet(r):
    r['findings'] = []


def issue(number, key, state='OPEN'):
    return {'number': number, 'state': state, 'body': f'<!-- blindspot:{key} -->\nsomething'}


class Holds(unittest.TestCase):
    def test_the_example_holds(self):
        self.assertEqual(blindspot.check(found()), [])

    def test_a_quiet_run_holds(self):
        self.assertEqual(blindspot.check(found(quiet)), [])

    def test_a_finding_without_a_proposal_holds(self):
        self.assertNotIn('proposal', EXAMPLE['findings'][1])
        self.assertEqual(blindspot.check(found()), [])


class Refuses(unittest.TestCase):
    def assertRefused(self, change, words):
        problems = blindspot.check(found(change))
        self.assertTrue(any(words in p for p in problems), problems)

    def test_not_an_object(self):
        self.assertEqual(blindspot.check([]), ['the findings must be an object'])

    def test_wrong_version(self):
        self.assertRefused(lambda r: r.update(version=2), 'version must be 1')
        self.assertRefused(lambda r: r.update(version=True), 'version must be 1')

    def test_an_unknown_key(self):
        self.assertRefused(lambda r: r.update(extra=1), 'extra is not a key here')
        self.assertRefused(lambda r: r['findings'][0].update(severity='high'), 'severity is not a key here')

    def test_bad_repo_and_date(self):
        self.assertRefused(lambda r: r.update(repo='name'), 'repo must be')
        self.assertRefused(lambda r: r.update(date='29 Nov'), 'date must be')

    def test_a_run_that_says_nothing_about_what_it_read(self):
        self.assertRefused(lambda r: r.update(looked=[]), 'looked must list at least one place')
        self.assertRefused(lambda r: r['looked'][0].update(source='mail'), 'looked[0].source must be one of')

    def test_a_finding_without_evidence(self):
        self.assertRefused(lambda r: r['findings'][0].update(evidence=[]), 'findings[0].evidence must list')
        self.assertRefused(lambda r: r['findings'][0].pop('evidence'), 'findings[0]: evidence is missing')
        self.assertRefused(lambda r: r['findings'][0]['evidence'][0].update(where=' '), 'evidence[0].where must be')

    def test_too_much_evidence(self):
        def many(r):
            r['findings'][0]['evidence'] = [{'what': 'x', 'where': 'y'}] * (blindspot.EVIDENCE_MAX + 1)
        self.assertRefused(many, 'keep the strongest')

    def test_a_finding_without_a_size_or_a_known_kind(self):
        self.assertRefused(lambda r: r['findings'][0].pop('size'), 'findings[0]: size is missing')
        self.assertRefused(lambda r: r['findings'][0].update(size='huge'), 'findings[0].size must be one of')
        self.assertRefused(lambda r: r['findings'][0].update(kind='style'), 'findings[0].kind must be one of')
        self.assertRefused(lambda r: r['findings'][0].update(type='type:ops'), 'findings[0].type must be one of')

    def test_bad_and_twice_used_keys(self):
        self.assertRefused(lambda r: r['findings'][0].update(key='Has Spaces'), 'findings[0].key must be')
        self.assertRefused(lambda r: r['findings'][1].update(key='manual-label-sync'), 'is used twice')

    def test_long_text(self):
        self.assertRefused(lambda r: r['findings'][0].update(title='x' * 101), 'longer than 100')
        self.assertRefused(lambda r: r['findings'][0].update(what='x' * 601), 'longer than 600')


class Plan(unittest.TestCase):
    def test_new_findings_are_filed_with_their_labels_and_key(self):
        p = blindspot.plan(found(), [])
        self.assertEqual([i['key'] for i in p['file']], ['manual-label-sync', 'ci-rerun-checkout-fetch'])
        self.assertEqual(p['file'][0]['labels'], ['blindspot', 'size:small', 'type:ops'])
        self.assertEqual(p['file'][1]['labels'], ['blindspot', 'size:medium', 'type:tech-debt'])
        body = p['file'][0]['body']
        self.assertTrue(body.startswith('<!-- blindspot:manual-label-sync -->\n'))
        self.assertIn('(4 threads, 11-24 to 11-28)', body)
        self.assertIn('**Proposal:** Run the label sync', body)
        self.assertNotIn('**Proposal:**', p['file'][1]['body'])
        self.assertIsNone(p['note'])
        self.assertEqual(blindspot.filed_keys([{'number': 7, 'body': body}]), {'manual-label-sync': (7, '')})

    def test_a_key_already_filed_open_or_closed_is_not_filed_again(self):
        p = blindspot.plan(found(), [issue(40, 'manual-label-sync', 'CLOSED'), issue(41, 'other-key')])
        self.assertEqual([i['key'] for i in p['file']], ['ci-rerun-checkout-fetch'])
        self.assertEqual(p['known'], [('manual-label-sync', 40, 'closed')])
        p = blindspot.plan(found(), [issue(52, 'ci-rerun-checkout-fetch'), issue(50, 'ci-rerun-checkout-fetch')])
        self.assertEqual(p['known'], [('ci-rerun-checkout-fetch', 50, 'open')])

    def test_a_key_only_named_in_the_text_does_not_count(self):
        p = blindspot.plan(found(), [{'number': 3, 'state': 'OPEN', 'body': 'see blindspot:manual-label-sync'}])
        self.assertEqual(len(p['file']), 2)

    def test_the_budget_leaves_the_rest_for_the_next_run(self):
        p = blindspot.plan(found(), [], max_issues=1)
        self.assertEqual([i['key'] for i in p['file']], ['manual-label-sync'])
        self.assertEqual(p['over'], ['ci-rerun-checkout-fetch'])
        self.assertIsNone(p['note'])

    def test_a_quiet_run_gets_a_note_that_says_what_it_read(self):
        p = blindspot.plan(found(quiet), [])
        self.assertEqual(p['file'], [])
        self.assertTrue(p['note'].startswith('<!-- blindspot-note:2026-11-29 -->\nBlind-spot run of 2026-11-29: '
                                             'nothing new.'))
        self.assertIn('Looked at: transcripts: the last 7 days', p['note'])

    def test_a_run_that_only_found_known_things_is_quiet_too(self):
        p = blindspot.plan(found(), [issue(40, 'manual-label-sync'), issue(44, 'ci-rerun-checkout-fetch')])
        self.assertEqual(p['file'], [])
        self.assertIn('Found again, already filed: #40, #44.', p['note'])

    def test_another_label(self):
        self.assertEqual(blindspot.plan(found(), [], label='audit')['file'][0]['labels'][0], 'audit')


FAKE_GH = '''#!{python}
import json, sys
state_path = {state!r}
with open(state_path) as f:
    state = json.load(f)
args = sys.argv[1:]
data = sys.stdin.read() if '--body-file' in args else None
state['calls'].append({{'args': args, 'data': data}})
with open(state_path, 'w') as f:
    json.dump(state, f)
verb = ' '.join(args[:2])
if verb in state.get('fail', []):
    sys.stderr.write('HTTP 422: label not found\\n')
    sys.exit(1)
if verb == 'issue list':
    print(json.dumps(state['issues']))
elif verb == 'issue view':
    print(json.dumps({{'comments': state['comments']}}))
elif verb == 'issue create':
    n = state['next']
    state['next'] = n + 1
    with open(state_path, 'w') as f:
        json.dump(state, f)
    print('https://github.com/owner/name/issues/%d' % n)
'''


class File(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, 'state.json')
        self.gh = os.path.join(self.tmp.name, 'gh')
        with open(self.gh, 'w') as f:
            f.write(FAKE_GH.format(python=sys.executable, state=self.state))
        os.chmod(self.gh, stat.S_IRWXU)
        self.write_state()

    def tearDown(self):
        self.tmp.cleanup()

    def write_state(self, issues=(), comments=(), fail=()):
        with open(self.state, 'w') as f:
            json.dump({'issues': list(issues), 'comments': list(comments), 'fail': list(fail), 'next': 100,
                       'calls': []}, f)

    def calls(self, verb=None):
        with open(self.state) as f:
            calls = json.load(f)['calls']
        return [c for c in calls if verb is None or ' '.join(c['args'][:2]) == verb]

    def run_file(self, r, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = blindspot.run_file(r, cmd=self.gh, **kw)
        return code, out.getvalue(), err.getvalue()

    def test_it_reads_the_labels_issues_and_files_the_new_ones(self):
        self.write_state(issues=[issue(40, 'manual-label-sync', 'CLOSED')])
        code, out, _ = self.run_file(found())
        self.assertEqual(code, 0)
        listing = self.calls('issue list')[0]['args']
        self.assertEqual(listing[listing.index('--label') + 1], 'blindspot')
        self.assertEqual(listing[listing.index('--state') + 1], 'all')
        created = self.calls('issue create')
        self.assertEqual(len(created), 1)
        args = created[0]['args']
        self.assertEqual(args[args.index('-R') + 1], 'owner/name')
        self.assertEqual(args[args.index('--title') + 1], 'One in five CI runs is re-run after a checkout fetch error')
        self.assertEqual([args[i + 1] for i, a in enumerate(args) if a == '--label'],
                         ['blindspot', 'size:medium', 'type:tech-debt'])
        self.assertTrue(created[0]['data'].startswith('<!-- blindspot:ci-rerun-checkout-fetch -->'))
        self.assertIn('known manual-label-sync: #40 (closed)', out)
        self.assertIn('filed ci-rerun-checkout-fetch: https://github.com/owner/name/issues/100', out)
        self.assertEqual(self.calls('issue comment'), [])

    def test_a_failed_create_stops_the_run(self):
        self.write_state(fail=['issue create'])
        code, _, err = self.run_file(found())
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls('issue create')), 1)
        self.assertIn('filing manual-label-sync failed, the rest waits for the next run', err)
        self.assertIn('label not found', err)

    def test_an_unreadable_issue_list_files_nothing(self):
        self.write_state(fail=['issue list'])
        code, _, err = self.run_file(found())
        self.assertEqual(code, 1)
        self.assertEqual(self.calls('issue create'), [])
        self.assertIn('cannot read the blindspot issues of owner/name', err)

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_file(found(), dry_run=True, note_issue=9)
        self.assertEqual(code, 0)
        self.assertEqual([' '.join(c['args'][:2]) for c in self.calls()], ['issue list'])
        self.assertIn('would file manual-label-sync: Labels are synced by hand', out)

    def test_over_budget_is_said(self):
        code, out, _ = self.run_file(found(), max_issues=1)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls('issue create')), 1)
        self.assertIn('over budget ci-rerun-checkout-fetch: left for the next run (--max 1)', out)

    def test_a_quiet_run_posts_one_note_a_day(self):
        code, out, _ = self.run_file(found(quiet), note_issue=9)
        self.assertEqual(code, 0)
        comment = self.calls('issue comment')
        self.assertEqual(len(comment), 1)
        self.assertEqual(comment[0]['args'][2], '9')
        self.assertTrue(comment[0]['data'].startswith('<!-- blindspot-note:2026-11-29 -->'))
        self.assertIn('noted on #9: nothing new', out)
        self.write_state(comments=[{'body': comment[0]['data']}])
        code, out, _ = self.run_file(found(quiet), note_issue=9)
        self.assertEqual(code, 0)
        self.assertEqual(self.calls('issue comment'), [])
        self.assertIn('note for 2026-11-29 is already on #9', out)

    def test_a_quiet_run_without_a_note_issue_only_prints(self):
        code, out, _ = self.run_file(found(quiet))
        self.assertEqual(code, 0)
        self.assertEqual([' '.join(c['args'][:2]) for c in self.calls()], ['issue list'])
        self.assertIn('Blind-spot run of 2026-11-29: nothing new.', out)

    def test_a_failed_note_is_exit_1(self):
        self.write_state(fail=['issue comment'])
        code, _, err = self.run_file(found(quiet), note_issue=9)
        self.assertEqual(code, 1)
        self.assertIn('the note on #9 failed', err)


class CommandLine(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = blindspot.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def write(self, name, value):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'w', encoding='utf-8') as f:
            f.write(value if isinstance(value, str) else json.dumps(value))
        return path

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_check(self):
        self.assertEqual(self.run_main('check', os.path.join(KIT, 'findings.example.json'))[:2], (0, ''))
        code, _, err = self.run_main('check', self.write('bad.json', found(lambda r: r.update(version=2))))
        self.assertEqual(code, 1)
        self.assertIn('bad.json: version must be 1', err)

    def test_unreadable_findings_are_exit_2(self):
        self.assertEqual(self.run_main('check', self.write('x.json', '{not json'))[0], 2)
        self.assertEqual(self.run_main('check', os.path.join(self.tmp.name, 'missing.json'))[0], 2)

    def test_plan_prints_the_plan(self):
        existing = self.write('issues.json', [issue(40, 'manual-label-sync')])
        code, out, _ = self.run_main('plan', os.path.join(KIT, 'findings.example.json'), '--existing', existing)
        self.assertEqual(code, 0)
        p = json.loads(out)
        self.assertEqual([i['key'] for i in p['file']], ['ci-rerun-checkout-fetch'])
        self.assertEqual(p['known'], [['manual-label-sync', 40, 'open']])

    def test_plan_refuses_a_bad_existing_file_and_a_negative_budget(self):
        example = os.path.join(KIT, 'findings.example.json')
        self.assertEqual(self.run_main('plan', example, '--existing', self.write('i.json', {}))[0], 2)
        self.assertEqual(self.run_main('plan', example, '--existing', self.write('j.json', []), '--max', '-1')[0], 2)

    def test_file_does_not_write_refused_findings(self):
        code, _, _ = self.run_main('file', self.write('bad.json', found(lambda r: r.update(repo='x'))),
                                   '--gh', os.path.join(self.tmp.name, 'no-such-gh'))
        self.assertEqual(code, 1)


class Docs(unittest.TestCase):
    def test_readme_names_every_key_and_value(self):
        with open(os.path.join(KIT, 'README.md'), encoding='utf-8') as f:
            readme = f.read()
        names = [f'`{n}`' for n in (blindspot.TOP_KEYS + blindspot.LOOKED_KEYS + blindspot.EVIDENCE_KEYS
                                    + blindspot.KINDS + blindspot.SOURCES + blindspot.SIZES + blindspot.TYPES)]
        names += [f'`findings[].{n}`' for n in blindspot.FINDING_KEYS]
        self.assertEqual([n for n in names if n not in readme], [])


if __name__ == '__main__':
    unittest.main()
