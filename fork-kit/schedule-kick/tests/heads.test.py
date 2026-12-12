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
`blocked` or `quiet` mark: read as none; heads it holds as refused because of the block are sent again. Trust: a pull request from another fork is never dispatched.
RedCheck breaks each rule in a copy of lib/schedulekick/ and shows its test then fails.
"""
import datetime, io, json, os, shutil, sys, tempfile, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kick_fixture import FakeApi, at, github, heads, kick, red_check  # noqa: E402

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

    def alert(self, text):
        self.alerts.append(text)
        return self.alert_ok, '' if self.alert_ok else 'no channel'

    def tick(self, now, cfg=None):
        out, err = io.StringIO(), io.StringIO()
        code = kick.tick(cfg or self.cfg, self.state_dir, self.api, now=now, out=out, err=err, alert=self.alert)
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
        self.assertEqual(self.sent(), [('main', MAIN), ('feature-7', A)])  # the default branch first
        self.assertEqual(self.api.dispatches()[0][4], {'ref': MAIN, 'head': 'true'})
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
        self.api.fail['graphql'] = github.ApiError('rate limited', rate_limited=True, retry_after=600)
        self.tick(NOW)
        del self.api.fail['graphql']
        self.api.answer = answer()
        code, out = self.tick(NOW + datetime.timedelta(minutes=5))
        self.assertEqual(self.status()['result'], 'paused')
        self.assertEqual(len([c for c in self.api.calls if c[0] == 'graphql']), 1)

    def test_a_low_graphql_budget_pauses(self):
        self.api.answer = answer(remaining=50)
        self.tick(NOW)
        self.assertIn('pauseUntil', self.state())

    def test_a_rest_answer_after_the_graphql_call_does_not_hide_a_low_graphql_budget(self):
        self.api.answer = answer(main_runs=())
        self.tick(NOW)
        self.api.answer = answer(main_runs=(), remaining=50)
        self.api.after_dispatch = lambda: setattr(self.api, 'remaining', 4999)    # the dispatch's REST headers
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [('main', MAIN)])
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
        self.api.answer = answer(main_runs=(), prs=[pr(7, A)])
        self.tick(NOW)
        self.api.after_dispatch = lambda: setattr(self.api, 'remaining', 50)
        self.tick(NOW + datetime.timedelta(minutes=10))
        self.assertEqual(self.sent(), [('main', MAIN)])                     # #7 waits for the budget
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
        self.assertEqual((cfg.entries, cfg.heads[0].per_pass, cfg.heads[0].grace), ([], 3, datetime.timedelta(minutes=10)))
        self.assertEqual(cfg.keep_on[0].workflows, [WF])

    def test_bad_heads_and_keep_on_are_refused(self):
        for raw, words in (
                ({}, 'nothing to do'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'inputs': {}}]}, "unknown key 'inputs'"),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'maxPerPass': 0}]}, 'maxPerPass'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'graceMinutes': True}]}, 'graceMinutes'),
                ({'heads': [{'repo': REPO, 'workflow': WF, 'quietMinutes': 10}]}, 'quietMinutes'),   # not above grace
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
            'the grace': ('heads', 'if now - first < entry.grace or', 'if False or',
                          'Heads.test_a_head_without_a_run_is_sent_once_after_the_grace'),
            'trust: same repository only': ('heads', "if pr.get('isCrossRepository') is not False or",
                                            'if False and', 'Heads.test_a_pull_request_from_another_fork_is_never_sent'),
            'sent once': ('heads', '        elif mark is not None:\n', '        elif False:\n',
                          'Heads.test_a_head_is_sent_once_even_when_its_run_is_slow_to_show'),
            'recorded before the call': ('heads', '        save()\n', '',
                                         'Heads.test_the_head_is_recorded_as_sent_before_the_call'),
            'a run counts': ('heads', 'return True\n    total', 'return False\n    total',
                             'Heads.test_a_head_with_a_run_of_the_workflow_needs_nothing'),
            'max per pass': ('heads', 'entry.grace or tried >= entry.per_pass', 'entry.grace',
                             'Heads.test_at_most_max_per_pass_then_the_rest_on_later_passes'),
            'moved head skipped': ('heads', "commit.get('oid') != pr.get('headRefOid')", 'False',
                                   'Heads.test_a_head_that_moved_while_github_answered_waits_for_the_next_pass'),
            'unknown suites': ('heads', "type(total) is int and total <= len(suites['nodes'])", 'True',
                               'Heads.test_more_check_suites_than_read_and_none_a_run_sends_nothing'),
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
            'budgets apart': ('kick', "('GraphQL', 'graphql_remaining', 'graphql_reset')", "('GraphQL', 'remaining', 'reset')",
                              'Heads.test_a_rest_answer_after_the_graphql_call_does_not_hide_a_low_graphql_budget'),
            'entry wait kept across a read': ('heads', '    if not entry_error:\n', '    if True:\n',
                                              'Heads.test_dispatch_errors_back_off_doubling_across_successful_reads'),
            "one head's refusal skips only it": ('heads', 'if head_only(e):', 'if False:',
                                                 'Heads.test_one_heads_refusal_does_not_hold_up_the_others'),
            'REST budget stops the dispatches': ('kick', 'and api.remaining < MIN_REMAINING),', 'and False),',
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
            'graphql errors': ('github', '    if errors:\n        text', '    if False:\n        text',
                               'Heads.test_a_graphql_error_answer_is_an_error_not_an_empty_list'),
        })


if __name__ == '__main__':
    unittest.main(verbosity=2)
