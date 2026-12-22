"""schedule-kick's heads part (lib/schedulekick/heads.py): every trusted head gets a run. A fake GitHub in the
process (one GraphQL answer a pass, dispatches recorded), a fixed clock and a temporary state folder. No root, no
systemd, no network.

  python3 -I -B fork-kit/schedule-kick/tests/heads.test.py

The state question, answered here: runs again (a head sent once is never sent again, also when its run is slow to
show; a lost state file with the run showing sends nothing), stops half-way (the head is recorded as sent before the
call; a stop after the call, before the state is written, sends nothing again), old, broken or empty state (no runs
at all, an empty repository, a broken heads part), a head force-pushed mid-pass (skipped this pass, the old head
dropped from the state), and API errors (wait and retry; a rate limit or a low budget pauses; a refusal of the
inputs is recorded and not sent again; GitHub's block of Actions on the repository pauses the entry, alerts once (a
failed send again an hour later), gives up no head and adds nothing to the doubling wait, and a block hit by any
dispatch of a pass holds; heads waiting with no new run on the repository alert once a stretch). Old state has no
`blocked` or `quiet` mark: read as none; heads it holds as refused because of the block are sent again. The run cap: an
empty run list gives full room, a failed count sends nothing, an old config gets the default caps, no head is held
without end, and with authByOwner the pass and its count go through the owner's login. Trust: a pull request from
another fork is never dispatched.
RedCheck breaks each rule in a copy of lib/schedulekick/ and shows its test then fails.
"""
import datetime, io, json, os, shutil, sys, tempfile, unittest, urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kick_fixture import FakeApi, at, github, heads, hosted_jobs, kick, red_check  # noqa: E402

THIS = os.path.abspath(__file__)
NOW = at('2026-11-28T03:00:00')
REPO = 'example-owner/app'
WF = 'fork-tests.yml'
PATH = f'/{REPO}/actions/workflows/{WF}'
MAIN, A, B, C, D = ('1' * 40), ('a' * 40), ('b' * 40), ('c' * 40), ('d' * 40)


def suites(*paths, total=None):
    nodes = [{'workflowRun': {'workflow': {'resourcePath': p}}} for p in paths]
    return {'totalCount': len(nodes) if total is None else total, 'nodes': nodes}


def commit(sha, *paths, total=None):
    return {'oid': sha, 'checkSuites': suites(*paths, total=total)}


def pr(number, sha, branch=None, runs=(), cross=False, head_repo=REPO, last=None):
    return {'number': number, 'isCrossRepository': cross, 'headRefName': branch or f'feature-{number}',
            'headRefOid': sha, 'headRepository': {'nameWithOwner': head_repo} if head_repo else None,
            'commits': {'nodes': [{'commit': commit(last or sha, *runs)}]}}


def answer(main_runs=(PATH,), prs=(), total=None, remaining=4000):
    return {'rateLimit': {'remaining': remaining, 'resetAt': '2026-11-28T03:30:00Z'},
            'repository': {'nameWithOwner': REPO,
                           'defaultBranchRef': {'name': 'main', 'target': commit(MAIN, *main_runs)},
                           'pullRequests': {'totalCount': len(prs) if total is None else total,
                                            'nodes': list(prs)}}}


class Heads(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='schedule-kick-heads-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.state_dir = os.path.join(self.tmp, 'state')
        self.api = FakeApi(NOW)
        self.cfg = kick.Config('cfg.json', ('tokenFile', '/x'), [], [kick.HeadsEntry(REPO, WF, 10, 3)])
        self.alerts = []
        self.alert_ok = True        # False: the alert channel fails (the message is recorded as tried)

    def alert(self, text, event=None):
        self.alerts.append(text)
        return self.alert_ok, '' if self.alert_ok else 'no channel'

    def tick(self, now, cfg=None, api=None):
        out, err = io.StringIO(), io.StringIO()
        code = kick.tick(cfg or self.cfg, self.state_dir, api or self.api, now=now, out=out, err=err,
                         alert=self.alert)
        return code, out.getvalue() + err.getvalue()

    def sent(self):
        return [(c[3], c[4]['ref']) for c in self.api.dispatches()]

    def status(self):
        with open(os.path.join(self.state_dir, 'status.json')) as f:
            return json.load(f)['entries'][f'heads {REPO} {WF}']

    def state(self):
        with open(os.path.join(self.state_dir, 'state.json')) as f:
            return json.load(f)

    # --- no run at all: wait the grace, then one dispatch each --------------------------------------------------------
    def test_a_head_without_a_run_is_sent_once_after_the_grace(self):
        self.api.answer = answer(main_runs=(), prs=[pr(7, A)])
        self.assertEqual(self.tick(NOW)[0], 0)
        self.assertEqual(self.sent(), [])                                   # first seen: GitHub's run may be coming
        self.tick(NOW + datetime.timedelta(minutes=5))
        self.assertEqual(self.sent(), [])                                   # inside the grace
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sent(), [('feature-7', A)])                   # never the default branch (#1858)
        self.assertEqual(self.api.dispatches()[0][4], {'ref': A, 'head': 'true'})
        self.assertEqual(self.status()['result'], 'dispatched')

    def test_a_head_with_a_run_of_the_workflow_needs_nothing(self):
        other = f'/{REPO}/actions/workflows/fork-checks.yml'
        self.api.answer = answer(prs=[pr(7, A, runs=(other, PATH.upper())), pr(8, B, runs=(other,))])
        for minutes in (0, 10):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [('feature-8', B)])                   # a run of another workflow does not count

    def test_an_empty_repository_and_no_pull_requests_is_fine(self):
        self.api.answer = {'rateLimit': None, 'repository': {'nameWithOwner': REPO, 'defaultBranchRef': None,
                                                             'pullRequests': {'totalCount': 0, 'nodes': []}}}
        code, out = self.tick(NOW)
        self.assertEqual(code, 0, out)
        self.assertEqual(self.status()['result'], 'ran')

    # --- trust -------------------------------------------------------------------------------------------------------
    def test_a_pull_request_from_another_fork_is_never_sent(self):
        self.api.answer = answer(prs=[pr(7, A, cross=True, head_repo='someone/app'),
                                      pr(8, B, cross=False, head_repo='someone/app'),
                                      pr(9, C, cross=True)])
        for minutes in (0, 10, 20):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [])

    def test_a_pull_request_whose_head_repository_is_gone_is_never_sent(self):
        self.api.answer = answer(prs=[pr(10, D, head_repo=None)])
        for minutes in (0, 10):
            self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=minutes))[0], 0)
        self.assertEqual(self.sent(), [])

    # --- runs again ----------------------------------------------------------------------------------------------------
    def test_a_head_is_sent_once_even_when_its_run_is_slow_to_show(self):
        self.api.answer = answer(prs=[pr(7, A)])
        for minutes in (0, 10, 15, 20, 25):
            self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=minutes))[0], 0)
        self.assertEqual(self.sent(), [('feature-7', A)])

    def test_a_lost_state_file_with_the_run_showing_sends_nothing(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.tick(NOW + datetime.timedelta(minutes=10))
        os.unlink(os.path.join(self.state_dir, 'state.json'))
        self.api.answer = answer(prs=[pr(7, A, runs=(PATH,))])
        for minutes in (15, 30):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [('feature-7', A)])

    def test_two_pull_requests_on_one_commit_get_one_dispatch(self):
        self.api.answer = answer(prs=[pr(7, A, 'one'), pr(8, A, 'two')])
        self.tick(NOW)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [('one', A)])

    def test_at_most_max_per_pass_then_the_rest_on_later_passes(self):
        self.api.answer = answer(prs=[pr(n, f'{n:040x}') for n in range(1, 6)])
        self.tick(NOW)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(len(self.sent()), 3)                               # maxPerPass 3: the updated-last first
        self.assertEqual([s[0] for s in self.sent()], ['feature-1', 'feature-2', 'feature-3'])
        self.tick(NOW + datetime.timedelta(minutes=15))
        self.assertEqual(len(self.sent()), 5)

    def capped(self, per_pass=3, per_10=5, per_hour=40, hold=30, workflows=(WF,)):
        # one hosted job a run in the fake (kick_fixture.get_json), and a dispatch taken as one job
        self.cfg = kick.Config('cfg.json', ('tokenFile', '/x'), [],
                               [kick.HeadsEntry(REPO, w, 10, per_pass, per_10, per_hour, hold, jobs_per_run=1)
                                for w in workflows])

    def busy(self, t, runs=5):
        """The repository started `runs` runs (a push each) in the minute before t."""
        for _ in range(runs):
            self.api.add_run(REPO, 'fork-checks.yml', github.iso(t - datetime.timedelta(minutes=1)), 'push')
        self.api.github_now = t

    def test_the_run_cap_holds_due_heads_while_the_repository_started_enough_runs(self):
        # caps 5 hosted jobs a 10 minutes and 40 an hour, counted over every workflow of the repository
        self.capped()
        self.api.answer = answer(prs=[pr(n, f'{n:040x}') for n in range(1, 6)])
        self.tick(NOW)
        t = NOW + datetime.timedelta(minutes=10)
        for minutes in (1, 2, 3, 4):
            self.api.add_run(REPO, 'fork-checks.yml', github.iso(t - datetime.timedelta(minutes=minutes)), 'push')
        self.api.github_now = t
        code, out = self.tick(t)
        self.assertEqual((code, [s[0] for s in self.sent()]), (0, ['feature-1']), out)    # 4 runs in 10 minutes
        self.assertIn('4 without a run held by the run cap (4 hosted jobs in the last 10 minutes, at most 5', out)
        t += datetime.timedelta(minutes=15)
        self.api.github_now = t
        self.tick(t)                                                        # 5 in the hour: maxPerPass is the limit
        self.assertEqual([s[0] for s in self.sent()], ['feature-1', 'feature-2', 'feature-3', 'feature-4'])
        for _ in range(32):
            self.api.add_run(REPO, 'fork-checks.yml', github.iso(t - datetime.timedelta(minutes=30)), 'push')
        t += datetime.timedelta(minutes=5)
        self.tick(t)                                                        # 40 in the hour: #5 is held
        self.assertEqual(len(self.sent()), 4)
        self.tick(t + datetime.timedelta(minutes=60))
        self.assertEqual(self.sent()[-1][0], 'feature-5')
        counts = [c for c in self.api.calls if c[0] == 'count']
        self.assertEqual(len([c for c in counts if c[2].endswith('&page=1')]), 4)   # one count a pass with a head due
        self.assertTrue(all('per_page=30&' in c[2] for c in counts))      # pages within github.MAX_REPLY

    def test_the_default_caps_let_a_normal_busy_hour_pass_and_stop_a_burst(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        t = NOW + datetime.timedelta(minutes=10)
        for minute in range(60):                                            # 300 hosted jobs an hour, 5 a minute
            for _ in range(5):
                self.api.add_run(REPO, 'fork-checks.yml', github.iso(t - datetime.timedelta(minutes=minute)), 'push')
        self.tick(t)
        self.assertEqual(self.sent(), [('feature-7', A)])
        self.api.answer = answer(prs=[pr(8, B)])
        self.tick(t)
        t += datetime.timedelta(minutes=10)
        self.busy(t, 80)                                                    # 80 hosted jobs in a minute
        code, out = self.tick(t)
        self.assertEqual((code, len(self.sent())), (0, 1), out)

    def test_a_head_held_too_long_is_sent_anyway_one_a_pass_and_the_wait_is_said(self):
        self.capped()
        self.api.answer = answer(prs=[pr(n, f'{n:040x}') for n in range(1, 4)])
        self.tick(NOW)
        for minutes in range(10, 40, 5):                                    # due at 10, the cap reached all the time
            self.busy(NOW + datetime.timedelta(minutes=minutes))
            code, out = self.tick(NOW + datetime.timedelta(minutes=minutes))
            self.assertEqual((code, self.sent()), (0, []), out)
            self.assertIn('3 without a run held by the run cap', out)
            self.assertIn(f'the oldest for {minutes - 10} minutes (after 30 one goes anyway)', out)
        for minutes, sent in ((40, 1), (45, 2), (50, 3)):
            self.busy(NOW + datetime.timedelta(minutes=minutes))
            code, out = self.tick(NOW + datetime.timedelta(minutes=minutes))
            self.assertEqual((code, len(self.sent())), (0, sent), out)
            self.assertIn('tried although the run cap is reached', out)
            self.assertIn('held 30 minutes or more', self.status()['message'])
        self.assertEqual([s[0] for s in self.sent()], ['feature-1', 'feature-2', 'feature-3'])

    def test_the_head_held_longest_goes_first_when_room_opens(self):
        self.capped()
        self.api.answer = answer(prs=[pr(1, A)])
        self.tick(NOW)
        self.api.answer = answer(prs=[pr(3, C), pr(2, B), pr(1, A)])        # two newer ones, updated later
        self.tick(NOW + datetime.timedelta(minutes=5))
        self.busy(NOW + datetime.timedelta(minutes=12), 4)                  # room for one in the passes below
        self.tick(NOW + datetime.timedelta(minutes=16))
        self.assertEqual(self.sent(), [('feature-1', A)])

    def test_the_pass_and_its_run_cap_go_through_the_owners_login_with_auth_by_owner(self):
        # with authByOwner kick.py's api is a ByOwner, which has only the calls it routes: every call of the pass
        # (the run count too) must be one of them, and reach the login of the repository's owner
        self.capped()
        self.cfg.auth_by_owner = {'example-owner': ('example-owner', 'ghAs', '/y')}
        default = FakeApi(NOW)
        logins = {('tokenFile', '/x'): default, ('ghAs', '/y'): self.api}
        api = kick.ByOwner(self.cfg, lambda kind, path: logins[(kind, path)])
        self.api.answer = answer(prs=[pr(n, f'{n:040x}') for n in range(1, 6)])
        self.tick(NOW, api=api)
        t = NOW + datetime.timedelta(minutes=10)
        self.busy(t, 4)
        code, out = self.tick(t, api=api)
        self.assertEqual((code, [s[0] for s in self.sent()]), (0, ['feature-1']), out)
        self.assertIn('4 without a run held by the run cap', out)
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'count']), 1)
        self.assertEqual(default.calls, [])

    def test_two_entries_of_one_repository_share_one_count_a_tick(self):
        # GitHub's list may lag: the second entry counts the first one's dispatches itself, with no call of its own
        self.capped(workflows=(WF, 'other.yml'))
        self.api.answer = answer(main_runs=(), prs=[pr(n, f'{n:040x}') for n in range(1, 6)])
        self.tick(NOW)
        self.api.github_now = NOW - datetime.timedelta(days=1)              # no dispatch of this tick shows
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual([c[2] for c in self.api.dispatches()], [WF] * 3 + ['other.yml'] * 2)
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'count']), 1)

    def test_token_api_counts_a_large_run_list_within_the_reply_limit(self):
        # GitHub's rows of real size (13 KB): a page of 100 is over MAX_REPLY, the count must not need one
        created = [github.iso(NOW - datetime.timedelta(seconds=20 * n)) for n in range(1000)]
        totals = [True]

        class Opener:
            def open(self, req, timeout):
                url = urllib.parse.urlsplit(req.full_url)
                asked = urllib.parse.parse_qs(url.query)
                size, page = int(asked['per_page'][0]), int(asked['page'][0])
                if url.path.endswith('/jobs'):
                    n = int(url.path.split('/')[-2])
                    got = {'total_count': 1, 'jobs': [{'status': 'completed', 'conclusion': 'success',
                                                       'pad': 'x' * 3000, 'runner_group_name': 'GitHub Actions',
                                                       'started_at': created[n]}]}
                else:
                    found = [n for n, c in enumerate(created) if c >= asked['created'][0].removeprefix('>=')]
                    rows = [{'id': n, 'created_at': created[n], 'status': 'completed', 'run_attempt': 1,
                             'pad': 'x' * 13000} for n in found[(page - 1) * size:page * size]]
                    got = {**({'total_count': len(found)} if totals[0] else {}), 'workflow_runs': rows}
                body = io.BytesIO(json.dumps(got).encode())
                body.headers = {}
                return body
        api = github.TokenApi('t')
        api.opener = Opener()
        self.assertEqual(heads.run_count(self.cfg.heads[0], api, NOW, {}, self.tmp), [31, 181])
        created.clear()
        self.assertEqual(heads.run_count(self.cfg.heads[0], api, NOW, {}), [0, 0])
        totals[0] = False
        with self.assertRaises(hosted_jobs.CountError):                     # no total: not read as no runs
            heads.run_count(self.cfg.heads[0], api, NOW, {})

    def test_a_failed_run_count_holds_like_the_cap_and_the_longest_held_head_still_goes(self):
        # #2438: a count that keeps failing waits as for any error, and never holds a head for good
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.fail['count'] = github.ApiError('GET runs: HTTP 502', status=502)
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual((code, self.sent(), self.status()['result']), (1, [], 'error'), out)
        self.assertIn('hosted job count: runs of example-owner/app: GET runs: HTTP 502', out)
        sent_at = None
        for minute in range(11, 90):
            code, out = self.tick(NOW + datetime.timedelta(minutes=minute))
            if self.sent() and sent_at is None:
                sent_at = minute
                self.assertIn('tried although the run cap is reached (its hosted jobs could not be counted)', out)
        self.assertEqual(self.sent(), [('feature-7', A)])
        self.assertTrue(40 <= sent_at <= 50, sent_at)                       # held 30 minutes, then the error's wait

    def test_a_fixed_run_count_sends_after_the_errors_wait(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.fail['count'] = github.ApiError('GET runs: HTTP 502', status=502)
        self.tick(NOW + datetime.timedelta(minutes=10))
        del self.api.fail['count']
        self.tick(NOW + datetime.timedelta(minutes=12))
        self.assertEqual(self.sent(), [])                                   # waits 5 minutes, as for any error
        self.tick(NOW + datetime.timedelta(minutes=16))
        self.assertEqual(self.sent(), [('feature-7', A)])

    def test_one_graphql_call_a_pass_whatever_the_number_of_heads(self):
        self.api.answer = answer(prs=[pr(n, f'{n:040x}') for n in range(1, 40)])
        self.tick(NOW)
        self.assertEqual([c[0] for c in self.api.calls], ['graphql'])
        self.assertEqual(self.api.calls[0][2], {'owner': 'example-owner', 'name': 'app'})

    # --- stops half-way --------------------------------------------------------------------------------------------
    def test_the_head_is_recorded_as_sent_before_the_call(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        seen = []
        self.api.after_dispatch = lambda: seen.append(json.load(open(os.path.join(self.state_dir, 'state.json'))))
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(len(seen), 1)
        self.assertIn(A, seen[0]['heads'][f'heads {REPO.lower()} {WF}']['sent'])

    def test_a_stop_after_the_call_before_the_state_is_written_sends_nothing_again(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)

        def stop():
            raise KeyboardInterrupt('stopped half-way')
        self.api.after_dispatch = stop
        with self.assertRaises(KeyboardInterrupt):
            self.tick(NOW + datetime.timedelta(minutes=10))
        self.api.after_dispatch = None
        for minutes in (15, 20):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [('feature-7', A)])

    def test_a_sent_head_whose_run_never_shows_is_reported_lost_once(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.tick(NOW + datetime.timedelta(minutes=10))
        code, out = self.tick(NOW + datetime.timedelta(minutes=40))
        self.assertEqual(code, 1)
        self.assertIn('ALERT: dispatched but no run after 30 minutes', out)
        code, out = self.tick(NOW + datetime.timedelta(minutes=45))
        self.assertEqual(code, 0, out)                                      # said once; not sent again
        self.assertEqual(self.sent(), [('feature-7', A)])
        self.assertEqual(len(self.alerts), 1)                               # and through the alert channel, once
        self.assertIn(f'#7 {A} (feature-7) was dispatched', self.alerts[0])

    # --- force push mid-pass, old heads --------------------------------------------------------------------------------
    def test_a_head_that_moved_while_github_answered_waits_for_the_next_pass(self):
        self.api.answer = answer(prs=[pr(7, A, last=B)])
        self.tick(NOW)
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [])
        self.assertIn('#7: its head moved while GitHub answered', out)

    def test_an_old_head_is_dropped_from_the_state(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.api.answer = answer(prs=[pr(7, B, runs=(PATH,))])              # force-pushed; its own run came
        self.tick(NOW + datetime.timedelta(minutes=15))
        bucket = self.state()['heads'][f'heads {REPO.lower()} {WF}']
        self.assertEqual(bucket['seen'], {})
        self.assertIn(A, bucket['sent'])                                    # kept a while: it may come back
        self.tick(NOW + datetime.timedelta(days=heads.MARK_DAYS, minutes=11))
        bucket = self.state()['heads'][f'heads {REPO.lower()} {WF}']
        self.assertEqual((bucket['seen'], bucket['sent']), ({}, {}))

    def test_a_head_missing_from_one_snapshot_keeps_its_lost_mark(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.tick(NOW + datetime.timedelta(minutes=45))                     # lost
        self.api.answer = answer(prs=[pr(7, A, last=B)])                    # one pass: moved while GitHub answered
        self.tick(NOW + datetime.timedelta(minutes=50))
        self.api.answer = answer(prs=[pr(7, A)])
        for minutes in (55, 70, 90):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [('feature-7', A)])

    def test_more_check_suites_than_read_and_none_a_run_sends_nothing(self):
        prs = [pr(7, A)]
        prs[0]['commits']['nodes'][0]['commit']['checkSuites'] = suites('/x/y/actions/workflows/z.yml', total=80)
        self.api.answer = answer(prs=prs)
        self.tick(NOW)
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [])
        self.assertIn('more check suites than read', out)

    def test_a_broken_heads_state_reads_as_empty(self):
        os.makedirs(self.state_dir, mode=0o700)
        with open(os.path.join(self.state_dir, 'state.json'), 'w') as f:
            json.dump({'version': 1, 'entries': {}, 'heads': ['broken']}, f)
        self.api.answer = answer(prs=[pr(7, A, runs=(PATH,))])
        code, out = self.tick(NOW)
        self.assertEqual(code, 0, out)
        self.assertIn('heads part is broken', out)

    # --- API errors and the budget ---------------------------------------------------------------------------------
    def test_an_api_error_waits_then_tries_again(self):
        self.api.fail['graphql'] = github.ApiError('POST /graphql: HTTP 502', status=502)
        code, out = self.tick(NOW)
        self.assertEqual(code, 1)
        self.tick(NOW + datetime.timedelta(minutes=2))
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'graphql']), 1)     # waits 5 minutes
        del self.api.fail['graphql']
        self.api.answer = answer(prs=[pr(7, A, runs=(PATH,))])
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=6))[0], 0)

    def test_a_graphql_error_answer_is_an_error_not_an_empty_list(self):
        with self.assertRaises(github.ApiError):
            github.graphql_data({'errors': [{'message': 'Something went wrong'}], 'data': None}, 'q')
        with self.assertRaises(github.ApiError) as e:
            github.graphql_data({'errors': [{'type': 'RATE_LIMITED', 'message': 'API rate limit exceeded'}]}, 'q')
        self.assertTrue(e.exception.rate_limited)
        self.api.answer = {'repository': None}
        self.assertEqual(self.tick(NOW)[0], 1)

    def test_a_rate_limit_pauses_the_tick(self):
        # a refusal is a pause, not an error: exit 0, `paused`, no wait of the entry's own; after the reset it calls
        self.api.fail['graphql'] = github.ApiError('rate limited', rate_limited=True, retry_after=600)
        self.assertEqual(self.tick(NOW)[0], 0)
        self.assertEqual(self.status()['result'], 'paused')
        self.assertNotIn('retryAfter', self.state()['heads'].get(f'heads {REPO} {WF}', {}))
        del self.api.fail['graphql']
        self.api.answer = answer()
        code, out = self.tick(NOW + datetime.timedelta(minutes=5))
        self.assertEqual(self.status()['result'], 'paused')
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'graphql']), 1)
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=11))[0], 0)
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'graphql']), 2)

    def test_a_refused_count_or_dispatch_keeps_the_marks(self):
        # #7 is due with no mark, #8 has a retry mark that is due: a refusal is a pause (exit 0), no mark changes,
        # and the head is sent on the first tick after the reset
        self.api.answer = answer(prs=[pr(7, A), pr(8, B)])
        self.tick(NOW)
        state = self.state()
        b = state['heads'][f'heads {REPO} {WF}']
        b['seen'][A] = github.iso(NOW - datetime.timedelta(minutes=5))         # due first: the oldest
        b['sent'][B] = {'at': github.iso(NOW), 'branch': 'feature-8', 'result': 'retry', 'tries': 1,
                        'retryAfter': github.iso(NOW + datetime.timedelta(minutes=8)), 'error': 'HTTP 422 x'}
        kick.write_json(os.path.join(self.state_dir, 'state.json'), state)
        marks = dict(b['sent'])
        refusal = github.ApiError('HTTP 403 rate limit', rate_limited=True, retry_after=60, status=403)

        def bucket():
            return self.state()['heads'][f'heads {REPO} {WF}']
        for minutes, fail, fail_ref in ((10, {'count': refusal}, {}), (12, {}, {'feature-7': refusal}),
                                        (14, {}, {'feature-8': refusal})):
            self.api.fail, self.api.fail_ref = fail, fail_ref
            code, out = self.tick(NOW + datetime.timedelta(minutes=minutes))
            self.assertEqual((code, self.status()['result']), (0, 'paused'), out)
            self.assertNotIn('failures', bucket())
            self.assertEqual({k: v for k, v in bucket()['sent'].items() if k in marks or minutes < 14}, marks)
        self.assertEqual(self.sent(), [('feature-7', A), ('feature-7', A), ('feature-8', B)])  # #7 after the reset
        self.api.fail_ref = {}
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=16))[0], 0)
        self.assertEqual(self.sent()[-1], ('feature-8', B))                    # #8 after the reset
        self.assertEqual(bucket()['sent'][B]['result'], 'dispatched')

    def test_a_low_graphql_budget_pauses(self):
        self.api.answer = answer(remaining=50)
        self.tick(NOW)
        self.assertIn('pauseUntil', self.state())

    def test_a_rest_answer_after_the_graphql_call_does_not_hide_a_low_graphql_budget(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.answer = answer(prs=[pr(7, A)], remaining=50)
        self.api.after_dispatch = lambda: setattr(self.api, 'remaining', 4999)    # the dispatch's REST headers
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [('feature-7', A)])
        self.assertIn('pauseUntil', self.state())
        self.assertIn('GraphQL API calls left', self.status()['message'])

    def test_a_refusal_of_the_inputs_is_recorded_and_not_sent_again(self):
        # a branch whose workflow file is older than the head input: HTTP 422 "Unexpected inputs provided"
        self.api.answer = answer(prs=[pr(7, A), pr(8, B)])
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError('HTTP 422 Unexpected inputs provided: ["head"]', status=422)
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 1)
        self.assertIn('refused (not sent again)', out)
        del self.api.fail['dispatch']
        self.tick(NOW + datetime.timedelta(minutes=15))
        self.assertEqual(len(self.api.dispatches()), 2)                     # #7 and #8, each tried once
        self.assertEqual(len(self.alerts), 2)                               # each refusal said once

    def test_a_422_for_a_switched_off_workflow_waits_and_tries_again(self):
        # #517: the workflow is off for a few seconds; keep-on turns it back on
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError(
            "POST ...: HTTP 422 Cannot trigger a 'workflow_dispatch' on a disabled workflow", status=422)
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=10))[0], 1)
        del self.api.fail['dispatch']
        for minutes in (16, 30):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [('feature-7', A), ('feature-7', A)])
        self.assertEqual(self.alerts, [])

    def test_a_github_block_pauses_the_entry_alerts_once_and_gives_up_no_head(self):
        # 12-12: GitHub refused every dispatch ("Actions has been disabled for this repository") for hours while the
        # setting read enabled. The entry waits (a try every 15 minutes), one alert; no head uses up its tries
        self.api.answer = answer(prs=[pr(7, A), pr(8, B)])
        self.tick(NOW)
        self.api.blocked = True
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 1)
        self.assertIn('GitHub blocks Actions', out)
        for minutes in range(15, 125, 5):           # 2 hours blocked: one dispatch (the probe) each 15 minutes
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(len(self.api.dispatches()), 8)                     # at 10, 25, 40, ... 115
        self.assertEqual(set(self.sent()), {('feature-7', A)})              # one head is the probe, #8 not tried
        self.assertEqual(len(self.alerts), 1)
        self.assertIn('Actions has been disabled', self.alerts[0])
        self.assertNotIn('quiet', self.state()['heads'][f'heads {REPO} {WF}'])  # the block's alert, not a second
        self.api.blocked = False
        code, out = self.tick(NOW + datetime.timedelta(minutes=130))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sent()[-2:], [('feature-7', A), ('feature-8', B)])   # both go on, none given up
        bucket = self.state()['heads'][f'heads {REPO} {WF}']
        self.assertNotIn('blocked', bucket)
        self.assertEqual({m['result'] for m in bucket['sent'].values()}, {'dispatched'})
        self.assertEqual(len(self.alerts), 1)

    def test_a_block_in_a_mixed_pass_holds_and_a_failed_alert_is_sent_again_an_hour_later(self):
        # #7 gets a 422 about its own commit, then #8 the block, in one pass: the block holds (no second alert at the
        # next recheck). The alert channel fails: tried again an hour later, not each recheck. The block adds nothing
        # to the doubling wait: a steady 15 minutes
        self.api.answer = answer(prs=[pr(7, A), pr(8, B)])
        self.tick(NOW)
        self.api.fail_ref['feature-7'] = github.ApiError('POST ...: HTTP 422 No ref found for: feature-7', status=422)
        self.api.fail_ref['feature-8'] = github.ApiError('POST ...: HTTP 422 Actions has been disabled for this repository.', status=422)
        self.alert_ok = False
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=10))[0], 1)
        bucket = lambda: self.state()['heads'][f'heads {REPO} {WF}']      # noqa: E731
        self.assertEqual(bucket()['blocked']['since'], '2026-11-28T03:10:00Z')
        del self.api.fail_ref['feature-7']
        for minutes in range(15, 70, 5):        # #7 goes through at 25 (a 204 in the same pass as the block)
            self.tick(NOW + datetime.timedelta(minutes=minutes))
            self.assertNotIn('failures', bucket())
            if minutes == 25:
                self.api.answer = answer(prs=[pr(7, A, runs=(PATH,)), pr(8, B)])   # its run shows
        self.assertEqual(bucket()['blocked']['since'], '2026-11-28T03:10:00Z')
        self.assertEqual(bucket()['retryAfter'], '2026-11-28T04:10:00Z')    # tried at 55: 15 minutes on
        self.assertEqual(len(self.alerts), 1)                               # one try, failed
        self.alert_ok = True
        for minutes in (70, 85):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(len(self.alerts), 2)                               # tried again at 70: sent
        self.assertTrue(bucket()['blocked']['told'])
        self.assertIn(('feature-7', A), self.sent())

    def test_old_state_heads_refused_because_of_the_block_are_sent_again(self):
        # before the block was entry-wide, its 422 counted against each head: #7 refused 3 times, #8 on its 2nd try
        self.api.answer = answer(prs=[pr(7, A), pr(8, B), pr(9, C)])
        self.tick(NOW)
        state = self.state()
        b = state['heads'][f'heads {REPO} {WF}']
        old = {'at': '2026-11-28T03:05:00Z', 'error': 'POST ...: HTTP 422 Actions has been disabled for this repository.'}
        b['sent'] = {A: dict(old, branch='feature-7', result='refused', tries=3),
                     B: dict(old, branch='feature-8', result='retry', tries=2, retryAfter='2026-11-28T03:15:00Z'),
                     C: dict(old, branch='feature-9', result='refused', error='HTTP 422 Unexpected inputs')}
        kick.write_json(os.path.join(self.state_dir, 'state.json'), state)
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 0, out)
        self.assertEqual(self.sent(), [('feature-7', A), ('feature-8', B)])  # #9's own refusal stays
        self.assertEqual(self.alerts, [])

    def test_heads_waiting_with_no_new_run_on_the_repository_alert_once(self):
        # any stall (here GitHub's 5xx on every dispatch): a head waits quietMinutes (30) and the repository's newest
        # run is as old: one alert for the stretch; a new run ends it
        self.api.answer = answer(prs=[pr(7, A)])
        self.api.add_run(REPO, 'other.yml', '2026-11-28T01:00:00Z')
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError('HTTP 502', status=502)
        for minutes in range(10, 30, 5):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertNotIn('latest', [c[0] for c in self.api.calls])          # read only once a head waited 30 min
        for minutes in range(30, 65, 5):
            code, out = self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(code, 1)
        self.assertIn('no run of any workflow was created on the repository since 2026-11-28T01:00:00Z', out)
        self.assertEqual(len(self.alerts), 1)
        self.api.add_run(REPO, 'other.yml', github.iso(NOW + datetime.timedelta(minutes=62)))
        self.tick(NOW + datetime.timedelta(minutes=65))
        self.assertNotIn('quiet', self.state()['heads'][f'heads {REPO} {WF}'])
        self.assertEqual(len(self.alerts), 1)

    def test_refusals_count_toward_max_per_pass(self):
        self.api.answer = answer(prs=[pr(n, f'{n:040x}') for n in range(1, 11)])
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError('HTTP 422 Unexpected inputs provided: ["head"]', status=422)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(len(self.api.dispatches()), 3)

    def test_a_dispatch_that_fails_otherwise_is_tried_again_after_the_wait(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError('HTTP 500', status=500)
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=10))[0], 1)
        del self.api.fail['dispatch']
        self.tick(NOW + datetime.timedelta(minutes=16))
        self.assertEqual(self.sent(), [('feature-7', A), ('feature-7', A)])   # the failed one, then the retry


    def test_dispatch_errors_back_off_doubling_across_successful_reads(self):
        # the GraphQL read works each pass, the dispatch fails: the wait still doubles (5, 10, 20, 40 min)
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError('HTTP 500', status=500)
        for minutes in range(10, 75, 5):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(len(self.api.dispatches()), 4)                     # at 10, 15, 25 and 45
        self.assertEqual(self.state()['heads'][f'heads {REPO} {WF}']['failures'], 4)

    def test_a_backoff_ends_after_a_pass_without_errors(self):
        self.api.answer = answer(prs=[pr(7, A)])
        self.tick(NOW)
        self.api.fail['dispatch'] = github.ApiError('HTTP 500', status=500)
        self.tick(NOW + datetime.timedelta(minutes=10))
        del self.api.fail['dispatch']
        self.assertEqual(self.tick(NOW + datetime.timedelta(minutes=15))[0], 0)
        self.assertNotIn('failures', self.state()['heads'][f'heads {REPO} {WF}'])

    def test_one_heads_refusal_does_not_hold_up_the_others(self):
        # a 422 about this one commit (here a workflow file on that branch GitHub cannot use): that head waits on its
        # own (5, then 10 minutes), is refused after HEAD_TRIES and alerted once; the heads after it go on
        self.api.answer = answer(prs=[pr(7, A), pr(8, B)])
        self.tick(NOW)
        self.api.fail_ref['feature-7'] = github.ApiError(
            "HTTP 422 Workflow does not have 'inputs' that can be read at that ref", status=422)
        code, out = self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(code, 1)
        self.assertEqual(self.sent(), [('feature-7', A), ('feature-8', B)])    # #8 in the same pass
        self.api.answer = answer(prs=[pr(7, A), pr(8, B, runs=(PATH,))])       # #8's run shows
        for minutes in range(15, 125, 5):
            self.tick(NOW + datetime.timedelta(minutes=minutes))
        self.assertEqual(self.sent(), [('feature-7', A), ('feature-8', B), ('feature-7', A), ('feature-7', A)])
        bucket = self.state()['heads'][f'heads {REPO} {WF}']
        self.assertEqual(bucket['sent'][A]['result'], 'refused')
        self.assertNotIn('failures', bucket)                                # the entry itself never waited
        self.assertEqual(len(self.alerts), 1)

    def test_one_heads_refusals_stay_within_max_per_pass(self):
        self.api.answer = answer(main_runs=(), prs=[pr(n, f'{n:040x}') for n in range(1, 11)])
        self.tick(NOW)
        for n in range(1, 11):
            self.api.fail_ref[f'feature-{n}'] = github.ApiError('HTTP 422 something about this ref', status=422)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(len(self.api.dispatches()), 3)

    def test_a_low_rest_budget_stops_the_dispatches_of_a_pass(self):
        self.api.answer = answer(prs=[pr(7, A), pr(8, B)])
        self.tick(NOW)
        self.api.after_dispatch = lambda: setattr(self.api, 'remaining', 50)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [('feature-7', A)])                   # #8 waits for the budget
        self.assertIn('pauseUntil', self.state())


    def test_token_api_keeps_the_graphql_budget_out_of_the_rest_one(self):
        # one REST answer (4999 left), then the GraphQL call's own headers (50 left): REST stays 4999
        def opener(remaining, reset, body):
            class R:
                headers = {'x-ratelimit-remaining': str(remaining), 'x-ratelimit-reset': str(reset)}

                def read(self, n):
                    return json.dumps(body).encode()

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            class Opener:
                def open(self, req, timeout):
                    return R()
            return Opener()
        api = github.TokenApi('t')
        api.opener = opener(4999, 1800000000, None)
        api.dispatch(REPO, WF, 'main', {})
        api.opener = opener(50, 1800000600, {'data': {'repository': None}})
        api.graphql(REPO, 'query', {})
        self.assertEqual((api.remaining, api.reset), (4999, 1800000000))
        self.assertEqual((api.graphql_remaining, api.graphql_reset), (50, 1800000600))


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='schedule-kick-heads-cfg-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.token = os.path.join(self.tmp, 'token')
        with open(self.token, 'w') as f:
            f.write('t0ken\n')
        os.chmod(self.token, 0o600)

    def load(self, **raw):
        path = os.path.join(self.tmp, 'config.json')
        with open(path, 'w') as f:
            json.dump({'version': 1, 'auth': {'tokenFile': self.token}, **raw}, f)
        return kick.load_config(path)

    def test_heads_and_keep_on_alone_are_a_config(self):
        cfg = self.load(heads=[{'repo': REPO, 'workflow': WF}], keepOn=[{'repo': REPO, 'workflows': [WF]}])
        h = cfg.heads[0]
        self.assertEqual((cfg.entries, h.per_pass, h.grace, h.jobs_per_10, h.jobs_per_hour, h.jobs_per_run,
                          h.max_hold), ([], 3, datetime.timedelta(minutes=10), 80, 320, 10, datetime.timedelta(minutes=30)))
        # the run counts of before #2438 still load (no longer read)
        h = self.load(heads=[{'repo': REPO, 'workflow': WF, 'maxRunsPer10Minutes': 20, 'maxRunsPerHour': 100}]).heads[0]
        self.assertEqual((h.jobs_per_10, h.jobs_per_hour), (80, 320))
        self.assertEqual(cfg.keep_on[0].workflows, [WF])

    def test_bad_heads_and_keep_on_are_refused(self):
        for raw, words in (
                ({}, 'nothing to do'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'inputs': {}}]}, "unknown key 'inputs'"),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'maxPerPass': 0}]}, 'maxPerPass'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'graceMinutes': True}]}, 'graceMinutes'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'quietMinutes': 10}]}, 'quietMinutes'),   # not above grace
                ({'heads': [{'repo': REPO, 'workflow': WF, 'maxHostedJobsPer10Minutes': 0}]},
                 'maxHostedJobsPer10Minutes'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'maxHostedJobsPerHour': 5001}]}, 'maxHostedJobsPerHour'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'hostedJobsPerRun': '9'}]}, 'hostedJobsPerRun'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'maxHoldMinutes': 0}]}, 'maxHoldMinutes'),
                ({'heads': [{'repo': REPO, 'workflow': WF}] * 2}, 'listed twice'),
                ({'heads': [{'repo': 'nope', 'workflow': WF}]}, 'OWNER/NAME'),
                ({'keepOn': [{'repo': REPO, 'workflows': []}]}, 'workflows must be a list'),
                ({'keepOn': [{'repo': REPO, 'workflows': [WF, WF]}]}, 'twice'),
                ({'keepOn': [{'repo': REPO, 'workflows': ['../x.yml']}]}, 'not a workflow file name'),
                ({'keepOn': [{'repo': REPO, 'workflows': [WF]}, {'repo': REPO.upper(), 'workflows': [WF]}]},
                 'listed twice')):
            with self.subTest(raw=raw):
                with self.assertRaises(kick.ConfigError) as e:
                    self.load(**raw)
                self.assertIn(words, str(e.exception))


class RedCheck(unittest.TestCase):
    def test_each_rule_has_a_test_that_fails_without_it(self):
        red_check(self, THIS, {
            'the grace': ('heads', 'if now - first < entry.grace:', 'if False:',
                          'Heads.test_a_head_without_a_run_is_sent_once_after_the_grace'),
            'trust: same repository only': ('heads', "if pr.get('isCrossRepository') is not False or",
                                            'if False and', 'Heads.test_a_pull_request_from_another_fork_is_never_sent'),
            'sent once': ('heads', '        elif mark is not None:\n', '        elif False:\n',
                          'Heads.test_a_head_is_sent_once_even_when_its_run_is_slow_to_show'),
            'recorded before the call': ('heads', '        save()\n', '',
                                         'Heads.test_the_head_is_recorded_as_sent_before_the_call'),
            'a run counts': ('heads', 'return True\n    total', 'return False\n    total',
                             'Heads.test_a_head_with_a_run_of_the_workflow_needs_nothing'),
            'max per pass': ('heads', 'if tried >= entry.per_pass or', 'if',
                             'Heads.test_at_most_max_per_pass_then_the_rest_on_later_passes'),
            'moved head skipped': ('heads', "commit.get('oid') != pr.get('headRefOid')", 'False',
                                   'Heads.test_a_head_that_moved_while_github_answered_waits_for_the_next_pass'),
            'unknown suites': ('heads', "type(total) is int and total <= len(suites['nodes'])", 'True',
                               'Heads.test_more_check_suites_than_read_and_none_a_run_sends_nothing'),
            'a refused run count is a pause': (
                'heads', "                    refused(e.__cause__, 'hosted job count')\n                    break\n",
                '                    pass\n', 'Heads.test_a_refused_count_or_dispatch_keeps_the_marks'),
            'a refused dispatch is a pause': (
                'heads', "                refused(e, f'{h.what} {h.sha[:12]}')\n                break\n",
                '                pass\n', 'Heads.test_a_refused_count_or_dispatch_keeps_the_marks'),
            'refused once': ('heads', 'if permanent(e):', 'if False:',
                             'Heads.test_a_refusal_of_the_inputs_is_recorded_and_not_sent_again'),
            'lost said': ("heads", "mark['result'] = 'lost'", "pass",
                          'Heads.test_a_sent_head_whose_run_never_shows_is_reported_lost_once'),
            'graphql budget read': ('heads', "api.graphql_remaining = limit['remaining']", 'pass',
                                    'Heads.test_a_low_graphql_budget_pauses'),
            'a disabled-workflow 422 retries': ('heads', "e.status == 422 and any(", "e.status == 422 or any(",
                                                'Heads.test_a_422_for_a_switched_off_workflow_waits_and_tries_again'),
            'refusals count': ('heads', '        tried += 1\n', '',
                               'Heads.test_refusals_count_toward_max_per_pass'),
            'marks kept a while': ('heads', "if k in current or (parse_time(v.get('at')) or keep_after) > keep_after}",
                                   'if k in current}',
                                   'Heads.test_a_head_missing_from_one_snapshot_keeps_its_lost_mark'),
            'the run cap': ('heads', 'if runs is False or runs[0] >= entry.jobs_per_10 or runs[1] >= entry.jobs_per_hour:',
                            'if False:',
                            'Heads.test_the_run_cap_holds_due_heads_while_the_repository_started_enough_runs'),
            'a hold ends': ('heads', 'if tried or now - since < entry.max_hold:', 'if True:',
                            'Heads.test_a_head_held_too_long_is_sent_anyway_one_a_pass_and_the_wait_is_said'),
            'one past the cap a pass': ('heads', 'if tried or now - since', 'if now - since',
                                        'Heads.test_a_head_held_too_long_is_sent_anyway_one_a_pass_and_the_wait_is_said'),
            'oldest first': ('heads', '    due.sort(key=lambda d: d[0])', '    pass',
                             'Heads.test_the_head_held_longest_goes_first_when_room_opens'),
            'one count a repository a tick': ('heads', '{} if counts is None else counts', '{}',
                                              'Heads.test_two_entries_of_one_repository_share_one_count_a_tick'),
            'a small page': ('heads', 'RUNS_PAGE = 30 ', 'RUNS_PAGE = 100 ',
                             'Heads.test_token_api_counts_a_large_run_list_within_the_reply_limit'),
            'a failed count holds, the longest hold still goes': (
                'heads', '                runs, found = False, None', '                break',
                'Heads.test_a_failed_run_count_holds_like_the_cap_and_the_longest_held_head_still_goes'),
            'budgets apart': ('kick', "('GraphQL', 'graphql_remaining', 'graphql_reset')", "('GraphQL', 'remaining', 'reset')",
                              'Heads.test_a_rest_answer_after_the_graphql_call_does_not_hide_a_low_graphql_budget'),
            'entry wait kept across a read': ('heads', '    if not entry_error:\n', '    if True:\n',
                                              'Heads.test_dispatch_errors_back_off_doubling_across_successful_reads'),
            "one head's refusal skips only it": ('heads', 'if head_only(e):', 'if False:',
                                                 'Heads.test_one_heads_refusal_does_not_hold_up_the_others'),
            'REST budget stops the dispatches': ('kick', 'and api.remaining < MIN_REMAINING, run_counts, folder),',
                                                 'and False, run_counts, folder),',
                                                 'Heads.test_a_low_rest_budget_stops_the_dispatches_of_a_pass'),
            'GraphQL headers kept apart': ('github', "dict(variables)}, GRAPHQL_BUDGET)", "dict(variables)})",
                                           'Heads.test_token_api_keeps_the_graphql_budget_out_of_the_rest_one'),
            'a GitHub block is entry-wide': ('heads', "              re.compile(r'\\bActions has been disabled",
                                             "              re.compile(r'\\bnever matches",
                                             'Heads.test_a_github_block_pauses_the_entry_alerts_once_and_gives_up_no_head'),
            'one block alert': ('heads', "if blocked(b) is None:\n                    b['blocked']",
                                "if True:\n                    b['blocked']",
                                'Heads.test_a_github_block_pauses_the_entry_alerts_once_and_gives_up_no_head'),
            'block recheck every 15 min': ('heads', 'retryAfter=iso(now + BLOCKED_RECHECK)',
                                           'retryAfter=iso(now + 4 * BLOCKED_RECHECK)',
                                           'Heads.test_a_github_block_pauses_the_entry_alerts_once_and_gives_up_no_head'),
            'old block refusals let go': ('heads', "and ACTIONS_BLOCKED.search(str(v.get('error', ''))))}", "and False)}",
                                          'Heads.test_old_state_heads_refused_because_of_the_block_are_sent_again'),
            'a block hit in the pass holds': ('heads', 'if was is not None and not hit and', 'if was is not None and',
                                              'Heads.test_a_block_in_a_mixed_pass_holds_and_a_failed_alert_is_sent_again_an_hour_later'),
            'failed block alert sent again': ('heads', "    if alert(f'{entry.repo}: GitHub refuses",
                                              "    if not alert(f'{entry.repo}: GitHub refuses",
                                              'Heads.test_a_block_in_a_mixed_pass_holds_and_a_failed_alert_is_sent_again_an_hour_later'),
            'block outside the doubling': ('heads', "b.pop('failures', None)\n                b.update(retryAfter",
                                           "fail(state, entry.key, now, str(e), backoff, most)\n                b.update(retryAfter",
                                           'Heads.test_a_block_in_a_mixed_pass_holds_and_a_failed_alert_is_sent_again_an_hour_later'),
            'quiet alert once a stretch': ('heads', "    if not isinstance(mark, dict) or mark.get('last') != last:",
                                           '    if True:',
                                           'Heads.test_heads_waiting_with_no_new_run_on_the_repository_alert_once'),
            'authByOwner routes the run count': (
                'kick', "    graphql, get_json = _routed('graphql'), _routed('get_json')",
                "    graphql = _routed('graphql')",
                'Heads.test_the_pass_and_its_run_cap_go_through_the_owners_login_with_auth_by_owner'),
            'graphql errors': ('github', '    if errors:\n        text', '    if False:\n        text',
                               'Heads.test_a_graphql_error_answer_is_an_error_not_an_empty_list'),
        })


if __name__ == '__main__':
    unittest.main(verbosity=2)
