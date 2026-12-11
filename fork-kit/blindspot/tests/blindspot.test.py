"""blindspot.py: the blind-spot explorer's findings and how they are filed (#869). The example holds; each rule refuses
the findings that break it and names the problem; a key an issue already carries (open or closed) is never filed
again, and only a body's first-line marker is a key; every labelled issue is read (page by page); no home path,
address, email, secret, @-mention, other-repository reference or deny-file word reaches an issue (nor its key), also
written with look-alike letters, entities or zero-width characters, checked again just before posting; a held lock
stops a second run; at most --max issues per run; a run with nothing new posts one note (once per day) instead of
issues; a failed write stops the run; the command line's exit codes; and README.md names exactly the format's keys.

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


class Private(unittest.TestCase):
    """The issues are public: no home path, address, email or secret in any text field, nor a deny-file word."""
    LEAKS = {
        'a home path': ['/home/alice/.ssh/config', 'see /Users/bob/src', r'C:\Users\carol\x', 'C:/Users/dan'],
        'an IPv4 address': ['on 192.168.1.20', '10.0.0.7:22'],
        'an IPv6 address': ['fe80::1ff:fe23:4567:890a', 'host 2001:db8::7'],
        'an email address': ['mail alice@example.com'],
        'a GitHub token': ['ghp_' + 'a1B2' * 9, 'github_pat_' + 'x1' * 20, 'ghs_1234567_' + 'eyJhEadhEad.eyJb0-Dy.s1G'],
        'an API key': ['sk-ant-' + 'abc123' * 5],
        'an AWS key': ['AKIA' + 'ABCDEFGH12345678'],
        'a long hex secret': ['0123456789abcdef' * 2, 'f' * 64],
        'a long base64 secret': ['token aGVsbG8gV29ybGQhIFRoaXMgaXMgYSBzZWNyZXQ9PQ=='],
    }
    FIELDS = (lambda r, v: r['findings'][0].update(title=v), lambda r, v: r['findings'][0].update(what=v),
              lambda r, v: r['findings'][0].update(proposal=v),
              lambda r, v: r['findings'][0]['evidence'][0].update(what=v),
              lambda r, v: r['findings'][0]['evidence'][0].update(where=v), lambda r, v: r['looked'][0].update(what=v))

    def test_every_field_refuses_every_kind_of_leak(self):
        for what, texts in self.LEAKS.items():
            for text in texts:
                self.assertEqual(blindspot.private(text), [what], text)
                for put in self.FIELDS:
                    problems = blindspot.check(found(lambda r: put(r, text)))
                    self.assertTrue(any(what in p and 'the issue is public' in p for p in problems), (text, problems))
                    self.assertFalse(any(text in p for p in problems), 'the refusal must not repeat the secret')

    def test_the_lens_reproduction_is_refused(self):
        where = '/home/alice/.ssh/config on 192.168.1.20, alice@example.com, ghp_' + 'abc' * 10 + '789'
        problems = blindspot.check(found(lambda r: r['findings'][0]['evidence'][0].update(where=where)))
        self.assertEqual(len(problems), 4, problems)

    def test_ordinary_text_is_not_a_leak(self):
        for text in ('commit 2a7b189e9bd2d36264515fc31090e5d96b84ad75', 'issue #12, run 19876543210',
                     'fork-kit/blindspot/tests/blindspot.test.py', 'at 11:24:30 on 2026-11-29', 'std::vector',
                     'node 22.11.0', 'packages/contracts/src/orchestration', '`@types/node`', 'the home folder'):
            self.assertEqual(blindspot.private(text), [], text)

    def test_deny_words_are_refused_in_any_case_and_inside_longer_words(self):
        deny = [(2, 'buildbox'), (3, 'Acme Corp')]
        self.assertEqual(blindspot.private('ran on BuildBox twice', deny), ['a word of the deny file (line 2)'])
        self.assertEqual(blindspot.private('for acme corp', deny), ['a word of the deny file (line 3)'])
        self.assertEqual(blindspot.private('buildboxes and mybuildbox2', deny), ['a word of the deny file (line 2)'])
        self.assertEqual(blindspot.private('build box and acme', deny), [])
        problems = blindspot.check(found(lambda r: r['findings'][1].update(title='slow on buildbox')), deny)
        self.assertEqual(problems, ['findings[1].title has a word of the deny file (line 2): the issue is public, so '
                                    'leave it out (say "the build machine", "a home folder")'])

H40 = '2a7b189e9bd2d36264515fc31090e5d96b84ad75'


class PrivateDisguised(unittest.TestCase):
    """Leaks in disguise: home paths behind any folder and either slash, look-alike text, the key, more secret
    shapes, mentions and links to other repositories."""
    LEAKS = {
        'a home path': ['/var/home/alice/x', '/mnt/home/alice', '/mnt/c/Users/bob/src', r'C:\Users\carol',
                        r'\\wsl.localhost\Ubuntu\home\dan\x', r'\\wsl$\Ubuntu\home\erin', 'logs in /root',
                        '/var/root/x', 'see ../home/alice', 'in (/home/alice)', 'path=/home/alice',
                        'file:///home/alice/x', r'D:\data\Users\frank', '/HOME/ALICE',
                        'https://github.com/o/r/blob/main/home/x'],
        'a long base64 secret': [
                                 # Made-up values (the first is the AWS documentation's example), not real ones.
                                 'wJalrXUtnFEMI/K7MDENG/' 'bPxRfiCYEXAMPLEKEY', 'aB3+dE5/gH7+jK9/mN1+pQ3/sT5+vW7xYz'],  # gitleaks:allow
        'an IPv4 address': ['ip-10-0-0-5', 'host 1-2-3-4', 'vm10.0.0.5', '10.0.0.5v2', '010.000.000.005'],
        'a long hex secret': [f'token={H40}', f'key:{H40}', f'x-{H40}-y'],
        'an @-mention': ['thanks @alice', 'cc @org/team', '(@carol)', 'npm @types/node', '@bob-2.'],
        'a reference to another repository': ['see other/repo#12', 'https://github.com/other/repo/issues/3',
                                              'github.com/Other/Repo/pull/4', 'like upstream-owner/t3code#5'],
    }
    LOOKALIKES = {
        'a home path': ['/ho\u200bme/alice', '&#47;home&#47;alice', '%2Fhome%2Falice',
                        '\uff0f\uff48\uff4f\uff4d\uff45\uff0falice', '/h\u043eme/alice'],
        'an email address': ['alice\uff20example.com', 'alice@ex\u0430mple.com', 'alice&#64;example.com',
                             'ali\u200dce@example\u00ad.com'],
        'an @-mention': ['\uff20alice', '&#64;alice'],
    }
    DENY_LOOKALIKES = ['build\u200bbox', 'bu\u0456ldbox', '\uff42\uff55\uff49\uff4c\uff44\uff42\uff4f\uff58',
                       '&#98;uildbox', 'BUILD\u2060BOX', 'buildb\u043ex', 'buil\u0501box']

    def test_each_leak_is_refused_alone_and_in_every_field(self):
        for what, texts in list(self.LEAKS.items()) + list(self.LOOKALIKES.items()):
            for text in texts:
                self.assertEqual(blindspot.private(text, repo='owner/name'), [what], text)
                for put in Private.FIELDS:
                    problems = blindspot.check(found(lambda r: put(r, text)))
                    self.assertTrue(any(what in p and 'the issue is public' in p for p in problems), (text, problems))

    def test_deny_words_are_found_through_look_alikes(self):
        deny = [(1, 'buildbox')]
        for text in self.DENY_LOOKALIKES:
            self.assertEqual(blindspot.private(f'ran on {text}', deny), ['a word of the deny file (line 1)'], text)
        self.assertEqual(blindspot.private('ran on buildbox', [(1, 'bu\u0456ld\u200bbox')]),
                         ['a word of the deny file (line 1)'], 'a look-alike in the deny file matches too')

    def test_what_stays_allowed(self):
        for text in (f'commit {H40}', f'({H40})', f'https://github.com/owner/name/commit/{H40}', 'issue #12',
                     'owner/name#12', 'https://github.com/owner/name/issues/3', 'OWNER/Name#4', '`other/repo#12`',
                     'mail is `@alice`', 'a @ b', 'apps/web/src/components/ChatView2Panel',
                     'apps/desktop/src/v2/ElectronMain', 'apps/web/src/home/page', 'src/Users/list',
                     'on 2026-11-29, version 22.11.0', 'run of 2026-11-29-10-30', 'Windows 10.0.22631.4460',
                     'r\u00e9sum\u00e9 caf\u00e9'):
            self.assertEqual(blindspot.private(text, repo='owner/name'), [], text)

    def test_a_same_repository_reference_needs_the_repository(self):
        self.assertEqual(blindspot.private('owner/name#12'), ['a reference to another repository'])
        self.assertEqual(blindspot.check(found(lambda r: r['findings'][0].update(what='as owner/name#12 says'))), [])

    def test_check_checks_the_key_too(self):
        problems = blindspot.check(found(lambda r: r['findings'][0].update(key='devbox7-disk')), [(1, 'devbox7')])
        self.assertEqual(problems, ['findings[0].key has a word of the deny file (line 1): the issue is public, so '
                                    'leave it out (say "the build machine", "a home folder")'])
        problems = blindspot.check(found(lambda r: r['findings'][0].update(key='disk-on-10-0-0-5')))
        self.assertTrue(any(p.startswith('findings[0].key has an IPv4 address') for p in problems), problems)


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

    def test_a_marker_quoted_in_the_text_is_not_a_key(self):
        quoting = found(lambda r: r['findings'][0].update(what='see <!-- blindspot:other-key --> here'))
        body = blindspot.plan(quoting, [])['file'][0]['body']
        self.assertEqual(blindspot.filed_keys([{'number': 7, 'body': body}]), {'manual-label-sync': (7, '')})
        r = found(lambda r: r['findings'][1].update(key='other-key'))
        p = blindspot.plan(r, [{'number': 7, 'state': 'OPEN', 'body': body}])
        self.assertEqual([i['key'] for i in p['file']], ['other-key'])
        by_hand = {'number': 8, 'state': 'OPEN', 'body': 'A person quoting:\n<!-- blindspot:other-key -->'}
        self.assertEqual(blindspot.filed_keys([by_hand]), {})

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
verb = 'api' if args[0] == 'api' else ' '.join(args[:2])
if verb in state.get('fail', []):
    sys.stderr.write('HTTP 422: label not found\\n')
    sys.exit(1)
if verb == 'issue list':   # as gh does: at most --limit issues
    print(json.dumps(state['issues'][:int(args[args.index('--limit') + 1])]))
elif verb == 'api':        # as gh api does: one page of 100 unless --paginate; --jq prints one object a line
    issues = state['issues'] if '--paginate' in args else state['issues'][:100]
    print('\\n'.join(json.dumps(i) for i in issues))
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
        return [c for c in calls if verb is None or self.verb(c) == verb]

    @staticmethod
    def verb(call):
        return 'api' if call['args'][0] == 'api' else ' '.join(call['args'][:2])

    def run_file(self, r, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = blindspot.run_file(r, cmd=self.gh, **kw)
        return code, out.getvalue(), err.getvalue()

    def test_it_reads_the_labels_issues_and_files_the_new_ones(self):
        self.write_state(issues=[issue(40, 'manual-label-sync', 'CLOSED')])
        code, out, _ = self.run_file(found())
        self.assertEqual(code, 0)
        listing = self.calls('api')[0]['args']
        self.assertIn('labels=blindspot&state=all', listing[1])
        self.assertIn('--paginate', listing)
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

    def test_every_labelled_issue_is_read_not_only_the_first_1000(self):
        self.write_state(issues=[issue(n, f'old-key-{n}', 'CLOSED') for n in range(1, 1200)]
                         + [issue(1500, 'manual-label-sync', 'CLOSED')])
        code, out, _ = self.run_file(found())
        self.assertEqual(code, 0)
        self.assertIn('known manual-label-sync: #1500 (closed)', out)
        self.assertEqual([c['data'].split('\n')[0] for c in self.calls('issue create')],
                         ['<!-- blindspot:ci-rerun-checkout-fetch -->'])

    def test_file_checks_the_text_again_and_posts_nothing_that_leaks(self):
        leaky = found(lambda r: r['findings'][1]['evidence'][0].update(where='logs in /home/alice/ci'))
        code, _, err = self.run_file(leaky)
        self.assertEqual(code, 1)
        self.assertEqual(self.calls('issue create'), [])
        self.assertIn('the issue for ci-rerun-checkout-fetch has a home path; nothing was posted', err)
        self.assertNotIn('alice', err)
        code, _, err = self.run_file(found(lambda r: r['findings'][0].update(title='on buildbox')),
                                     deny=[(1, 'buildbox')])
        self.assertEqual(code, 1)
        self.assertEqual(self.calls('issue create'), [])
        code, _, err = self.run_file(found(lambda r: (quiet(r), r['looked'][0].update(what='mail a@b.example'))),
                                     note_issue=9)
        self.assertEqual(code, 1)
        self.assertEqual(self.calls('issue comment'), [])
        self.assertIn('the quiet-run note has an email address; nothing was posted', err)

    def test_the_last_look_refuses_mentions_and_other_repositories_but_not_this_one(self):
        code, _, err = self.run_file(found(lambda r: r['findings'][0].update(what='as @alice said')))
        self.assertEqual((code, self.calls('issue create')), (1, []))
        self.assertIn('the issue for manual-label-sync has an @-mention; nothing was posted', err)
        code, _, err = self.run_file(found(lambda r: r['findings'][0].update(what='as other/repo#3 says')))
        self.assertEqual((code, self.calls('issue create')), (1, []))
        self.assertIn('has a reference to another repository; nothing was posted', err)
        code, _, err = self.run_file(found(lambda r: r['findings'][0].update(what='as owner/name#3 says')))
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.calls('issue create')), 2)

    def test_a_note_marker_quoted_in_a_comment_does_not_count(self):
        self.write_state(comments=[{'body': 'last time: <!-- blindspot-note:2026-11-29 --> was posted'}])
        code, _, _ = self.run_file(found(quiet), note_issue=9)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls('issue comment')), 1)

    def test_a_second_run_while_one_holds_the_lock_reads_and_writes_nothing(self):
        import fcntl
        lock = os.path.join(self.tmp.name, 'state', 'file.lock')
        os.makedirs(os.path.dirname(lock))
        with open(lock, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, _, err = self.run_file(found(), lock=lock)
            self.assertEqual(code, 1)
            self.assertEqual(self.calls(), [])
            self.assertIn('another blindspot run holds', err)
        code, _, _ = self.run_file(found(), lock=lock)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.calls('issue create')), 2)

    def test_a_failed_create_stops_the_run(self):
        self.write_state(fail=['issue create'])
        code, _, err = self.run_file(found())
        self.assertEqual(code, 1)
        self.assertEqual(len(self.calls('issue create')), 1)
        self.assertIn('filing manual-label-sync failed, the rest waits for the next run', err)
        self.assertIn('label not found', err)

    def test_an_unreadable_issue_list_files_nothing(self):
        self.write_state(fail=['api'])
        code, _, err = self.run_file(found())
        self.assertEqual(code, 1)
        self.assertEqual(self.calls('issue create'), [])
        self.assertIn('cannot read the blindspot issues of owner/name', err)

    def test_dry_run_writes_nothing(self):
        code, out, _ = self.run_file(found(), dry_run=True, note_issue=9)
        self.assertEqual(code, 0)
        self.assertEqual([self.verb(c) for c in self.calls()], ['api'])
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
        self.assertEqual([self.verb(c) for c in self.calls()], ['api'])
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
        self.env = {k: os.environ.pop(k) for k in (blindspot.DENY_ENV, blindspot.LOCK_ENV) if k in os.environ}

    def tearDown(self):
        os.environ.pop(blindspot.DENY_ENV, None)
        os.environ.pop(blindspot.LOCK_ENV, None)
        os.environ.update(self.env)
        self.tmp.cleanup()

    def test_check_refuses_personal_text_and_deny_file_words(self):
        leaky = self.write('leaky.json', found(lambda r: r['findings'][0].update(what='ran as alice@example.com')))
        code, _, err = self.run_main('check', leaky)
        self.assertEqual(code, 1)
        self.assertIn('findings[0].what has an email address', err)
        words = self.write('deny.txt', '# project words\n\nbuildbox\n')
        named = self.write('named.json', found(lambda r: r['looked'][0].update(what='threads on buildbox')))
        self.assertEqual(self.run_main('check', named)[0], 0)
        code, _, err = self.run_main('check', named, '--deny', words)
        self.assertEqual(code, 1)
        self.assertIn('looked[0].what has a word of the deny file (line 3)', err)
        os.environ[blindspot.DENY_ENV] = words
        self.assertEqual(self.run_main('check', named)[0], 1)

    def test_a_deny_file_must_be_readable_and_outside_the_repository(self):
        example = os.path.join(KIT, 'findings.example.json')
        code, _, err = self.run_main('check', example, '--deny', os.path.join(self.tmp.name, 'missing.txt'))
        self.assertEqual(code, 2)
        self.assertIn('cannot read', err)
        if blindspot._repo_root(KIT):
            code, _, err = self.run_main('check', example, '--deny', os.path.join(KIT, 'deny.txt'))
            self.assertEqual(code, 2)
            self.assertIn('is inside the repository', err)

    def test_file_takes_the_lock_from_the_environment(self):
        import fcntl
        lock = os.path.join(self.tmp.name, 'file.lock')
        os.environ[blindspot.LOCK_ENV] = lock
        marker = os.path.join(self.tmp.name, 'gh-ran')
        fake = self.write('gh', f'#!{sys.executable}\nopen({marker!r}, "w").close()\nprint("[]")\n')
        os.chmod(fake, stat.S_IRWXU)
        with open(lock, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            code, _, err = self.run_main('file', os.path.join(KIT, 'findings.example.json'), '--gh', fake)
        self.assertEqual(code, 1)
        self.assertIn('another blindspot run holds', err)
        self.assertFalse(os.path.exists(marker))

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
