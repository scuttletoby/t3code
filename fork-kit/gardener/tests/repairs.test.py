"""The repair record and the brief: one record per broken thing whoever reports it, a report of only what is new,
regressed or overdue, a hold of retries on the second identical failure of one base, the wake when it ends, and the
brief's size and honesty. GitHub and T3 are fakes. No root, no network.

  python3 -I -B fork-kit/gardener/tests/repairs.test.py
"""
import datetime, json, os, sys, unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gardener_fixture as gf  # noqa: E402
from gardener_fixture import cli, report  # noqa: E402
from gardener import repairs  # noqa: E402

BASE, NEWER, FIX = 'b' * 40, 'c' * 40, 'f' * 40
TEST = 'src/app.test.ts'
KEY = f'test:{TEST}::app > starts'


def head(pr, n=1):
    return f'{pr * 100 + n:040x}'


class Hub(gf.FakeGitHub):
    """Pull requests, their failed checks and annotations, as `gh api` gives them."""

    def __init__(self):
        super().__init__()
        self.prs, self.checks, self.notes, self.reads, self.down = {}, {}, {}, [], False
        self.holds_fix = set()      # the bases that hold the commit FIX

    def red(self, pr, n=1, base=BASE, line='expected 200, got 500', name='app > starts', checks=None):
        """Pull request pr is red at head(pr, n) on base: one failed check whose annotation names the test."""
        self.prs[pr] = {'state': 'open', 'merged': False, 'head': {'sha': head(pr, n)}, 'base': {'sha': base}}
        run = pr * 1000 + n
        self.checks[head(pr, n)] = [{'id': run, 'name': 'tests', 'conclusion': 'failure'},
                                    {'id': run + 500, 'name': 'result', 'conclusion': 'failure'}] + (checks or [])
        self.notes[run] = [{'annotation_level': 'failure', 'path': '.github', 'message': 'Process completed'},
                           {'annotation_level': 'failure', 'path': TEST, 'title': f'{TEST} > {name}', 'message': line}]

    def merge(self, pr):
        self.prs[pr].update(state='closed', merged=True, merge_commit_sha=FIX)

    def call(self, method, path, fields=None):
        self.reads.append(path)
        if self.down:
            raise report.GitHubError('HTTP 502')
        parts = path.split('?')[0].split('/')[3:]
        if parts[0] == 'pulls':
            return dict(self.prs[int(parts[1])])
        if parts[0] == 'commits':
            return {'check_runs': self.checks[parts[1]]}
        if parts[0] == 'check-runs':
            return self.notes.get(int(parts[1]), [])
        if parts[0] == 'compare':
            return {'status': 'ahead' if parts[1].split('...')[1] in self.holds_fix else 'diverged'}
        raise AssertionError(path)


class Case(gf.Temp):
    def setUp(self):
        super().setUp()
        self.gh = Hub()
        self.sent, self.t3_down = [], False
        outer = self

        class T3:
            def __init__(self, *args):
                pass

            def notify(self, thread, request_id, text):
                if outer.t3_down:
                    raise cli.t3_api.ApiError('down', transient=True)
                outer.sent.append((thread, request_id, text))
                return {'state': 'sent'}
        p = mock.patch.object(cli.t3_api, 'Client', T3)
        p.start()
        self.addCleanup(p.stop)
        self.machine_file()

    def machine_file(self, **project):
        check = self.script('demo', f'''
            import sys
            sys.stdin.read()
            sys.stdout.write(open({os.path.join(self.tmp, 'found')!r}).read())
        ''')
        self.find()
        self.write_machine(self.project([{'path': check, 'publicText': True}], **project),
                           t3={'tokenFile': 'file:' + os.path.join(self.tmp, 'token')})

    def find(self, *findings):
        """What the project's check finds from now on."""
        with open(os.path.join(self.tmp, 'found'), 'w') as f:
            f.writelines(json.dumps(dict({'severity': 'warn', 'where': 'docs/a.md'}, **x), ensure_ascii=False) + '\n' for x in findings)

    def at(self, days=0, hours=0):
        t = datetime.datetime.fromisoformat(gf.NOW) + datetime.timedelta(days=days, hours=hours)
        return mock.patch.dict(os.environ, {'GARDENER_TEST_NOW': t.isoformat()})

    def day(self, n, *argv):
        with self.at(days=n):
            code, out = self.run_cli('run', *argv)
        self.assertEqual(code, 0, out)
        return self.gh.issues[1]['body']

    def ask(self, pr, n=1, days=0, hours=0, *more):
        with self.at(days=days, hours=hours):
            code, out = self.run_cli('repair', 'ask', '--project', 'example', '--pr', str(pr), '--head', head(pr, n),
                                     '--follower', 'result', *more)
        got = json.loads(out.splitlines()[0])                 # what the wakes say comes after it
        self.assertEqual(code, 3 if got['verdict'] == 'held' else 0)
        return got

    def records(self):
        return repairs.Store(os.path.join(self.state_dir, 'example')).read()

    def brief(self, days=0, hours=0):
        with self.at(days=days, hours=hours):
            code, out = self.run_cli('brief', '--project', 'example')
        self.assertEqual(code, 0)
        return out


class Report(Case):
    A = {'id': 'demo.stale', 'text': 'row 3 is 31 days old'}

    def test_a_known_finding_is_counted_not_listed_even_when_its_words_change(self):
        self.find(self.A)
        self.assertIn('row 3 is 31 days old (new)', self.day(0))
        self.find(dict(self.A, text='the third row was not edited for 32 days', where='docs/a.md:9'))
        body = self.day(1)
        self.assertNotIn('demo.stale', body)
        self.assertIn('1 other finding(s) are unchanged', body)
        (key, r), = self.records().items()
        self.assertEqual((key, r['firstSeen'], r['lastSeen']), ('demo:demo.stale:docs/a.md', '2026-11-23', '2026-11-24'))

    def test_a_second_run_of_the_day_lists_the_same(self):
        self.find(self.A)
        first = self.day(0)
        self.assertEqual(self.day(0, '--force'), first)

    def test_another_finding_in_the_same_place_is_new(self):
        self.find(self.A)
        self.day(0)
        self.find(self.A, dict(self.A, text='row four has no date'))
        body = self.day(1)
        self.assertIn('row four has no date (new)', body)
        self.assertNotIn('row 3 is', body)

    def test_a_finding_without_a_place_is_known_by_its_words(self):
        self.find({'id': 'demo.unit', 'where': '', 'text': 'unit a failed 3 times'})
        self.day(0)
        self.find({'id': 'demo.unit', 'where': '', 'text': 'unit b failed 3 times'})
        self.day(1)
        self.assertEqual({k: r['state'] for k, r in self.records().items()},
                         {'demo:demo.unit:unit a failed # times': 'fixed', 'demo:demo.unit:unit b failed # times': 'open'})

    def test_a_fixed_finding_that_comes_back_is_a_regression_with_its_old_issue(self):
        self.find(self.A)
        self.day(0)
        self.run_cli('repair', 'set', '--project', 'example', 'demo:demo.stale:docs/a.md', '--issue', '12')
        self.find()
        self.day(1)
        self.assertEqual(self.records()['demo:demo.stale:docs/a.md']['state'], 'fixed')
        self.find(self.A)
        self.assertIn('(regressed, since 2026-11-25, #12)', self.day(2))

    def test_an_open_finding_is_listed_again_when_overdue(self):
        self.find(self.A)
        self.day(0)
        self.assertNotIn('demo.stale', self.day(13))
        self.assertIn('(overdue, since 2026-11-23)', self.day(14))
        self.assertNotIn('demo.stale', self.day(15))

    def test_what_never_reached_the_issue_is_still_new_the_next_day(self):
        self.find(self.A)
        self.gh.fail = 'create'
        self.run_cli('run')
        self.gh.fail = None
        self.assertIn('row 3 is 31 days old (new)', self.day(1))

    def test_a_report_without_the_unsent_finding_does_not_mark_it_reported(self):
        self.find(self.A)
        self.gh.fail = 'create'
        self.run_cli('run')
        self.gh.fail = None
        with open(os.path.join(self.tmp, 'found'), 'w') as f:
            f.write('junk\n')
        self.assertNotIn('demo.stale', self.day(1))           # the check failed: this report goes out without it
        self.find(self.A)
        self.assertIn('row 3 is 31 days old (new)', self.day(2))
        self.assertNotIn('demo.stale', self.day(3))

    def test_a_finding_that_gets_more_severe_is_listed_again_once(self):
        for day, (was, now) in enumerate((('info', 'warn'), ('info', 'error'), ('warn', 'error'))):
            with self.subTest(f'{was} to {now}'):
                self.find(dict(self.A, severity=was, where=f'docs/{day}.md'))
                self.day(day * 3)
                self.find(dict(self.A, severity=now, where=f'docs/{day}.md'))
                self.assertIn('row 3 is 31 days old (regressed', self.day(day * 3 + 1))
                self.assertNotIn('demo.stale', self.day(day * 3 + 2))

    def test_a_check_that_fails_or_reads_an_old_tree_fixes_nothing(self):
        self.find(self.A)
        self.day(0)
        with open(os.path.join(self.tmp, 'found'), 'w') as f:
            f.write('junk\n')
        self.day(1)
        self.find()
        with mock.patch.object(cli, 'pull', lambda p: cli._not_pulled('a lock')):
            self.machine_file(pull=True)
            self.day(2)
        self.assertEqual(self.records()['demo:demo.stale:docs/a.md']['state'], 'open')

    def test_a_broken_record_starts_empty_is_kept_aside_and_a_newer_one_is_refused(self):
        self.find(self.A)
        self.day(0)
        path = os.path.join(self.state_dir, 'example', 'repairs.json')
        with open(path, 'w') as f:
            f.write('{"version": 1, "rec')
        self.assertIn('the repair record could not be read', self.day(1))
        with open(path + '.broken') as f:
            first = f.read()
        with open(path, 'w') as f:
            f.write('{"version": 1, "rec2')
        self.day(2)
        with open(path + '.broken') as f:
            self.assertEqual(f.read(), first)                 # an older copy is never replaced
        self.assertTrue(os.path.exists(path + '.broken.1'))
        with open(path, 'w') as f:
            f.write('{"version": 2}')
        with self.at(days=3):
            self.assertEqual(self.run_cli('run')[0], 1)
        with open(path) as f:
            self.assertEqual(f.read(), '{"version": 2}')

    def test_a_dry_run_reads_a_refused_record_as_empty_and_writes_nothing(self):
        self.find(self.A)
        self.day(0)
        folder = os.path.join(self.state_dir, 'example')
        with open(os.path.join(folder, 'repairs.json'), 'w') as f:
            f.write('{"version": 2}')

        def files():
            return {n: os.stat(os.path.join(folder, n)).st_mtime_ns for n in os.listdir(folder)}
        before = files()
        with self.at(days=1):
            code, out = self.run_cli('run', '--dry-run')
        self.assertEqual(code, 0, out)
        self.assertIn('dry run: the report issue would get:', out)
        self.assertIn('newer gardener (version 2)', out)
        self.assertIn('nothing written', out)
        self.assertEqual(files(), before)
        with open(os.path.join(folder, 'repairs.json')) as f:
            self.assertEqual(f.read(), '{"version": 2}')

    def test_a_record_the_system_cannot_read_is_refused_and_kept(self):
        self.find(self.A)
        self.day(0)
        path = os.path.join(self.state_dir, 'example', 'repairs.json')
        with open(path, 'rb') as f:
            kept = f.read()
        real = open

        def no_permission(file, *args, **kwargs):           # mode 000 is no test as root: the same error, by hand
            if file == path and 'w' not in (args[0] if args else kwargs.get('mode', 'r')):
                raise PermissionError(13, 'Permission denied', file)
            return real(file, *args, **kwargs)
        with mock.patch('builtins.open', no_permission), self.at(days=1):
            self.assertEqual(self.run_cli('run')[0], 1)
            self.gh.red(12)
            got = self.ask(12, 1, 1)
            self.assertIn('Not certain', self.brief(1))
        self.assertEqual((got['verdict'], got['why'][:13]), ('go', 'not certain, '))
        with open(path, 'rb') as f:
            self.assertEqual(f.read(), kept)
        self.assertFalse(os.path.exists(path + '.broken'))


class Hold(Case):
    def two_red(self, **second):
        self.gh.red(12)
        self.gh.red(13, **second)
        self.assertEqual(self.ask(12)['verdict'], 'go')
        return self.ask(13, 1, 0, 0, '--thread', 'thread-13')

    def test_the_second_identical_failure_on_one_base_holds_for_the_first(self):
        got = self.two_red(line='expected 200, got 502')      # only a number differs
        self.assertEqual((got['verdict'], got['holds'][0]['owner']), ('held', 12))
        self.gh.red(12, 2)
        again = self.ask(12, 2)                               # the one that fixes it may go on
        self.assertEqual(again['verdict'], 'go')
        self.assertIn('Fix the cause', again['advice'][0])

    def test_anything_less_than_identical_holds_nothing(self):
        for name, second in {
                'another base': {'base': NEWER}, 'other words': {'line': 'timed out'}, 'another test': {'name': 'x'},
                'the runner does not say what failed': {'line': f'{TEST} failed (exit 1): app > starts'},
                'a failure of its own': {'checks': [{'id': 77, 'name': 'lint', 'conclusion': 'failure'}]}}.items():
            with self.subTest(name):
                self.setUp()
                self.assertEqual(self.two_red(**second)['verdict'], 'go')

    def test_the_same_run_asked_twice_is_one_failure(self):
        self.gh.red(12)
        self.assertEqual([self.ask(12)['advice'], self.ask(12)['advice']], [[], []])

    def test_a_closed_first_pull_request_leaves_the_fix_to_the_next(self):
        self.gh.red(12)
        self.ask(12)
        self.gh.prs[12]['state'] = 'closed'
        self.gh.red(13)
        self.assertEqual(self.ask(13)['verdict'], 'go')
        self.gh.red(14)
        self.assertEqual(self.ask(14)['holds'][0]['owner'], 13)

    def test_the_merge_of_the_fix_wakes_what_waited_once(self):
        self.two_red()
        self.gh.merge(12)
        self.t3_down = True
        with self.at(hours=1):
            self.run_cli('run', '--timer')
            self.assertEqual(self.sent, [])                   # T3 was down: kept, and sent at the next look
            self.t3_down = False
            self.run_cli('run', '--timer')
            self.run_cli('run', '--timer')
        (thread, _, text), = self.sent
        self.assertEqual(thread, 'thread-13')
        self.assertIn('merged (#12). Bring the base branch into #13', text)
        self.assertEqual(self.records()[KEY]['state'], 'fixed')

    def test_after_the_fix_an_old_base_is_told_to_update_and_a_new_one_is_a_regression(self):
        self.two_red()
        self.gh.merge(12)
        got = self.ask(13, 1, 0, 1)
        self.assertEqual(got['verdict'], 'go')
        self.assertIn('fixed by #12: bring the base branch in', got['advice'][0])
        self.assertEqual(self.records()[KEY]['state'], 'fixed')
        self.gh.holds_fix.add(NEWER)
        self.gh.red(14, base=NEWER)
        self.ask(14, 1, 0, 1)
        self.assertEqual(self.records()[KEY]['due']['why'], 'regressed')

    def test_an_old_failure_still_listed_after_the_fix_is_no_regression(self):
        self.two_red()
        self.gh.merge(12)
        flake = {'id': 'demo.flake', 'where': TEST, 'text': 'it failed', 'key': KEY}
        with self.at(hours=1):
            self.run_cli('run', '--timer')
        self.find(flake)
        self.assertNotIn('demo.flake', self.day(1))
        self.assertIn('(regressed', self.day(5))

    def test_a_hold_ends_after_its_time_and_the_next_one_fixes_it(self):
        self.two_red()
        self.gh.down = True                                   # also when GitHub says nothing
        with self.at(hours=7):
            self.run_cli('run', '--timer')
        self.assertIn('did not fix', self.sent[0][2])
        self.gh.down = False
        self.assertEqual(self.ask(13, 1, 0, 7)['verdict'], 'go')
        self.assertEqual(self.ask(12, 1, 0, 7)['holds'][0]['owner'], 13)

    def test_not_knowing_is_go(self):
        self.two_red()
        self.gh.down = True
        got = self.ask(14)
        self.assertEqual(got['verdict'], 'go')
        self.assertIn('not certain', got['why'])

    def test_a_held_answer_asked_again_soon_reads_nothing(self):
        self.two_red()
        self.gh.reads.clear()
        self.assertEqual((self.ask(13)['verdict'], self.gh.reads), ('held', []))

    def test_a_wrong_hold_is_released_by_hand(self):
        self.two_red()
        self.assertEqual(self.run_cli('repair', 'release', '--project', 'example', KEY)[0], 0)
        self.assertIn('ended by hand', self.sent[0][2])
        self.gh.red(14)                                       # nor is one held that did not wait yet
        self.assertEqual([self.ask(pr)['verdict'] for pr in (13, 14, 12)], ['go'] * 3)

    def test_every_pull_request_on_a_base_nobody_fixes_gets_its_go(self):
        prs = range(11, 20)
        for pr in prs:
            self.gh.red(pr)
        first = {pr: self.ask(pr)['verdict'] for pr in prs}
        self.assertEqual([pr for pr in prs if first[pr] == 'go'], [11])
        self.assertEqual({pr: self.ask(pr, 1, 0, 7)['verdict'] for pr in prs if pr != 11}, dict.fromkeys(prs[1:], 'go'))
        for pr in prs[1:]:
            self.gh.red(pr, 2, base=NEWER)                    # a newer base that is still broken holds none of them
        self.assertEqual({self.ask(pr, 2, 0, 8)['verdict'] for pr in prs[1:]}, {'go'})
        self.gh.red(20)                                       # one that did not wait yet still waits, once
        self.assertEqual([self.ask(20, 1, 0, h)['verdict'] for h in (8, 20)], ['held', 'go'])

    def test_wakes_to_a_hanging_t3_end_in_time_and_leave_the_answer(self):
        self.two_red()
        for pr in (14, 15, 16):
            self.gh.red(pr)
            self.ask(pr, 1, 0, 0, '--thread', f'thread-{pr}')
        self.t3_down = True
        self.run_cli('repair', 'release', '--project', 'example', KEY)
        self.gh.red(17, name='other'), self.gh.red(18, name='other')
        self.ask(17)
        clock = [0.0]

        def hang(client, *args):
            clock[0] += client.timeout
            raise cli.t3_api.ApiError('timed out', transient=True)
        with mock.patch.object(cli.t3_api.Client, 'notify', hang), \
                mock.patch.object(cli, 'time', mock.Mock(monotonic=lambda: clock[0])):
            self.assertEqual(self.ask(18)['verdict'], 'held')
        self.assertGreater(clock[0], 0)
        self.assertLessEqual(clock[0], cli.ASK_SECONDS)       # the slot filler stops the command after 60 s
        self.t3_down = False
        self.run_cli('run', '--timer')
        self.assertEqual({s[0] for s in self.sent}, {f'thread-{pr}' for pr in (13, 14, 15, 16)})


class Brief(Case):
    def test_it_names_the_hold_the_next_event_the_open_findings_and_the_details(self):
        self.find(Report.A)
        self.day(0)
        self.gh.red(12), self.gh.red(13)
        self.ask(12), self.ask(13)
        text = self.brief()
        for part in ('app > starts (src/app.test.ts): #12 fixes it', 'Start no other try on: #13',
                     '#12 merges the fix', 'demo.stale at docs/a.md: since 2026-11-23, last 2026-11-23, no owner',
                     'report.md', 'example-owner/app#1'):
            self.assertIn(part, text)
        self.assertNotIn('Not certain', text)
        self.gh.red(14, name='its own')
        self.ask(14)
        self.assertNotIn('its own', self.brief())

    def test_it_stays_under_15_kb_and_keeps_rules_and_details(self):
        notes = os.path.join(self.tmp, 'state.md')
        with open(notes, 'w') as f:
            f.write('what the last session decided é\n' * 2000)
        os.utime(notes, (1795404600, 1795404600))             # NOW
        self.machine_file(brief={'rules': ['https://example.invalid/rules'], 'files': [
            {'path': notes, 'title': 'State', 'include': 12000}]})
        self.find(*({'id': 'demo.x', 'where': f'docs/{i}.md', 'text': 'é' * 200} for i in range(150)))
        self.day(0)
        with open(os.path.join(self.tmp, 'found'), 'a') as f:
            f.write(json.dumps({'id': 'demo.x', 'severity': 'warn', 'where': 'docs/newest.md', 'text': 'é'}) + '\n')
        self.day(1)
        text = self.brief()
        self.assertLessEqual(len(text.encode()), 15000)
        self.assertIn('docs/newest.md', text)                 # the cap drops the oldest
        for part in ('more: `gardener repair list', '- Rules: https://example.invalid/rules', 'report.md',
                     'what the last session decided'):
            self.assertIn(part, text)

    def test_a_file_cut_inside_a_character_says_so(self):
        notes = os.path.join(self.tmp, 'state.md')
        # the one byte read past include is the first half of an é: after whole lines, and in one long line
        for body in ('ab\n' * 100 + 'é', 'é' * 400):
            with open(notes, 'w') as f:
                f.write(body)
            self.machine_file(brief={'rules': [], 'files': [{'path': notes, 'title': 'State', 'include': 300}]})
            shown = self.brief().split('## State\n\n')[1]
            self.assertIn('[cut here: read the rest in', shown)
            self.assertNotIn('\ufffd', shown)
            self.assertTrue(shown.startswith(body[:2]))

    def test_a_record_or_failure_with_a_wrong_field_is_left_out_not_an_error(self):
        self.gh.red(12), self.gh.red(13)
        self.ask(12), self.ask(13)
        path = os.path.join(self.state_dir, 'example', 'repairs.json')
        with open(path) as f:
            data = json.load(f)
        data['records']['other'] = dict(data['records'][KEY], count='2')
        data['records']['late'] = dict(data['records'][KEY], reported=5)       # the brief reads it as a day
        del data['records'][KEY]['seen'][0]['pr']           # a hand edit
        with open(path, 'w') as f:
            json.dump(data, f)
        self.assertIn('2 repair record(s) and 1 failure(s) could not be read', self.brief())
        self.gh.red(14)
        self.assertNotIn('not certain', self.ask(14)['why'])
        self.assertIn(14, [s['pr'] for s in self.records()[KEY]['seen']])

    def test_a_hold_that_cannot_be_read_is_left_out_with_a_warning(self):
        self.gh.red(12), self.gh.red(13)
        self.ask(12), self.ask(13)
        path = os.path.join(self.state_dir, 'example', 'repairs.json')
        with open(path) as f:
            data = json.load(f)
        good = data['records'][KEY]['holds'][0]
        for bad in (dict(good, waiting={'14': 5}), dict(good, waiting={'x': {}}), dict(good, state='what'),
                    dict(good, state=[]), 7):
            with self.subTest(bad=bad):
                data['records'][KEY]['holds'] = [bad, good]
                with open(path, 'w') as f:
                    json.dump(data, f)
                text = self.brief()
                self.assertIn('1 hold(s) could not be read and were left out', text.split('## Holds')[0])
                self.assertIn('#12 fixes it', text)
        self.assertEqual(self.ask(13)['verdict'], 'held')     # the next change writes the record without it
        self.day(0)
        self.assertNotIn('could not be read', self.brief())
        self.assertTrue(os.path.exists(path + '.broken'))

    def test_old_or_missing_sources_send_the_reader_to_the_full_rules(self):
        index = os.path.join(self.tmp, 'index.md')
        with open(index, 'w') as f:
            f.write('old')
        os.utime(index, (1, 1))
        self.machine_file(brief={'rules': ['/nowhere/rules.md'], 'files': [
            {'path': index, 'title': 'Index'}, {'path': '/nowhere/x', 'title': 'Gone'}]})
        text = self.brief()
        top = text.split('## Holds')[0]
        for part in ('has not run here yet', 'Index is', 'Gone could not be read', 'a rules file is missing',
                     'Read the full rules'):
            self.assertIn(part, top)
        self.assertFalse(os.path.exists(self.state_dir), 'a brief writes nothing')
        self.day(0)
        self.assertIn('the last gardener run is 48 h old', self.brief(days=2))


MUTATIONS = {
    'the text is not part of the key': (
        'repairs', "{k or place or", "{k or f['text'] or place or",
        'Report.test_a_known_finding_is_counted_not_listed_even_when_its_words_change'),
    'another one in the same place is news': (
        'repairs', '                fresh = set(texts) - old', '                fresh = set()',
        'Report.test_another_finding_in_the_same_place_is_new'),
    'news that never reached the issue stays news': (
        'repairs', "if due and (not due.get('sent') or ", 'if due and (',
        'Report.test_what_never_reached_the_issue_is_still_new_the_next_day'),
    'more severe is news': (
        'repairs', 'if was and RANK.index', "if was == 'warn' and RANK.index",
        'Report.test_a_finding_that_gets_more_severe_is_listed_again_once'),
    'who waited is not held again': (
        'repairs', "            freed = pr in (r.get('freed') or [])", '            freed = False',
        'Hold.test_every_pull_request_on_a_base_nobody_fixes_gets_its_go'),
    'a released base holds nobody': (
        'repairs', "if not before or red['base'] in (r.get('unheld') or []):", 'if not before:',
        'Hold.test_a_wrong_hold_is_released_by_hand'),
    'wakes end in time': (
        'cli', ', lambda: end - time.monotonic() >= 1)', ')',
        'Hold.test_wakes_to_a_hanging_t3_end_in_time_and_leave_the_answer'),
    'only a complete check fixes': (
        'repairs', "        elif r['check'] in complete:", '        else:',
        'Report.test_a_check_that_fails_or_reads_an_old_tree_fixes_nothing'),
    'an old tree fixes nothing': (
        'cli', "        if any(f['id'] == NOT_PULLED for f in findings):", '        if False:',
        'Report.test_a_check_that_fails_or_reads_an_old_tree_fixes_nothing'),
    'only the same base': (
        'repairs', "if s.get('base') == base and s.get('sig')", "if s.get('sig')",
        'Hold.test_anything_less_than_identical_holds_nothing'),
    'only the same words': (
        'repairs', " and s.get('sig') == f['sig']]", ']', 'Hold.test_anything_less_than_identical_holds_nothing'),
    'a failure of its own is worked on': (
        'repairs', "not red['other'] and ", '', 'Hold.test_anything_less_than_identical_holds_nothing'),
    'one run is one failure': (
        'repairs', "        before = [s for s in same if s.get('run') != f['run']]", '        before = same',
        'Hold.test_the_same_run_asked_twice_is_one_failure'),
    'a closed pull request fixes nothing': (
        'repairs', "others.get(s['pr']) == 'open'", 'True',
        'Hold.test_a_closed_first_pull_request_leaves_the_fix_to_the_next'),
    'a hold ends in time': (
        'repairs', "                elif now >= when(h['until']):", '                elif False:',
        'Hold.test_a_hold_ends_after_its_time_and_the_next_one_fixes_it'),
    'a record the system cannot read is refused': (
        'repairs', '        except OSError as e:\n            raise Unreadable',
        '        except ZeroDivisionError as e:\n            raise Unreadable',
        'Report.test_a_record_the_system_cannot_read_is_refused_and_kept'),
    'an older copy is never replaced': (
        'repairs', 'shutil.copy2(self.path, _aside(self.path))', "shutil.copy2(self.path, self.path + '.broken')",
        'Report.test_a_broken_record_starts_empty_is_kept_aside_and_a_newer_one_is_refused'),
    'a failure without its pull request is left out': (
        'repairs', "return isinstance(s, dict) and type(s.get('pr')) is int", 'return isinstance(s, dict)',
        'Brief.test_a_record_or_failure_with_a_wrong_field_is_left_out_not_an_error'),
    'a record with a wrong day reported is left out': (
        'repairs', "('detail', 'reopened', 'owner', 'reported')", "('detail', 'reopened', 'owner')",
        'Brief.test_a_record_or_failure_with_a_wrong_field_is_left_out_not_an_error'),
    'a dry run reads a refused record as empty': (
        'cli', "store = repairs.Empty(f'{e}; this dry run reads it as empty')", 'store = repairs.Store(os.devnull)',
        'Report.test_a_dry_run_reads_a_refused_record_as_empty_and_writes_nothing'),
    'the brief is cut': (
        'brief', '        if size(row) > left:', '        if False:',
        'Brief.test_it_stays_under_15_kb_and_keeps_rules_and_details'),
}


class RedCheck(unittest.TestCase):
    def test_each_guard_has_a_test_that_fails_without_it(self):
        gf.red_check(self, os.path.abspath(__file__), MUTATIONS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
