"""scorecard.py: time and cost per delivered change, from exported rows and the pages ci_demand.py saved. Every case
runs the real command over synthetic files; `card()` replays it and checks that the second run changes nothing.
Run: python3 fork-ci/actions/ci-demand/scorecard.test.py
"""
import contextlib, datetime as dt, io, json, os, shutil, sys, tempfile, unittest
from unittest import mock

sys.dont_write_bytecode = True   # leave no __pycache__ in the action folder

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ci_demand   # noqa: E402
import scorecard as M   # noqa: E402

NOW = 1796083200.0   # 2026-12-01T00:00:00Z
KIND = {'area': 'web', 'risk': 'low', 'size': 's'}


def t(day, hour=0, minute=0):
    return f'2026-11-{day:02d}T{hour:02d}:{minute:02d}:00Z'


def ev(event, at, change=None, **more):
    return {'project': 'widgets', 'event': event, 'at': at, **({'change': change} if change else {}), **more}


def record(run, at, provider='codex', project='Widgets', **usage):
    return {'runId': run, 'threadId': f'th-{run}', 'projectId': 'p1', 'projectTitle': project,
            'providerInstanceId': provider, 'startedAt': at, 'endedAt': at,
            'usage': {'status': 'complete', 'inputTokens': 1000, 'cachedInputTokens': 600, 'cacheCreationTokens': 200,
                      'outputTokens': 100, 'otherInputTokens': 0, 'otherOutputTokens': 0, **usage}}


class Scorecard(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.archive, self.cache, self.state = (os.path.join(self.d, n) for n in ('archive', 'cache', 'state'))
        self.card_config = {'project': 'widgets', 'agentProjects': ['Widgets'], 'greenWorkflow': 'ci.yml',
                            'readyLabel': 'ready'}
        clock = mock.patch.object(M, 'now', lambda: NOW)
        clock.start()
        self.addCleanup(clock.stop)

    def rows(self, kind, rows, name='a.jsonl'):
        path = os.path.join(self.archive, kind, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(''.join(json.dumps(r) + '\n' for r in rows))
        return path

    def ci(self, *runs, day=10, unsaved=0):
        """Pages saved by ci_demand.py's own cache: (id, sha, start, [(attempt, minutes)], conclusion). An attempt with
        minutes None has no saved jobs page (ci_demand.py stopped before it)."""
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            api = ci_demand.Api(self.cache, 1, 1)
            base, listed = 'repos/acme/widgets/actions/runs', []
            for rid, sha, start, jobs, conclusion in runs:
                listed.append({'id': rid, 'head_sha': sha, 'path': '.github/workflows/ci.yml', 'status': 'completed',
                               'conclusion': conclusion, 'created_at': start, 'run_attempt': jobs[-1][0]})
                done = lambda m: (dt.datetime.fromisoformat(start[:-1]) + dt.timedelta(minutes=m)).isoformat() + 'Z'
                for attempt, minutes in jobs:   # a later attempt's page holds the earlier jobs too
                    if minutes is not None:
                        api.save(f'{base}/{rid}/jobs?filter=all&per_page=100&page=1#attempt={attempt}', {
                            'total_count': attempt, 'jobs': [
                                {'id': rid * 10 + a, 'run_attempt': a, 'head_sha': sha, 'status': 'completed',
                                 'labels': [], 'conclusion': conclusion, 'runner_name': 'r', 'created_at': start,
                                 'started_at': start, 'completed_at': done(m)} for a, m in jobs if a <= attempt]})
            api.save(f'{base}?created={t(day)}..2026-11-{day:02d}T23:59:59Z&per_page=100&page=1',
                     {'total_count': len(listed) + unsaved, 'workflow_runs': listed})

    def run_main(self, day, *more):
        cfg = os.path.join(self.d, 'project.json')
        with open(cfg, 'w') as f:
            json.dump({'ciDemand': {'repo': 'acme/widgets', 'scorecard': self.card_config}}, f)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = M.main(['--config', cfg, '--archive', self.archive, '--cache', self.cache, '--state', self.state,
                           *(('--day', f'2026-11-{day:02d}') if day else ()), *more])
        return code, out.getvalue(), err.getvalue()

    def card(self, day=10):
        """The snapshot of a day, made twice: the second run gives the same bytes."""
        doc = json.loads(self.run_main(day, '--json')[1])
        with open(doc['file'], 'rb') as f:
            first = f.read()
        again = json.loads(self.run_main(day, '--json')[1])
        with open(doc['file'], 'rb') as f:
            self.assertEqual((again['result'], f.read()), ('unchanged', first))
        self.assertEqual({**again, 'result': None}, {**doc, 'result': None})
        self.assertEqual(doc['also_made'], [], 'with --day only that day')
        self.changes = {c['change']: c for c in doc['changes']}
        return doc

    def kinds(self, doc):
        return {g['kind'] for g in doc['gaps']}

    def test_ci_time_is_counted_once_and_shared_by_the_changes_it_tested(self):
        self.rows('events', [ev('pushed', t(10, 1), 1, revision='a1'), ev('pushed', t(10, 1), 2, revision='a2'),
                             ev('batched', t(10, 3), changes=[1, 2], revision='train')])
        self.ci((11, 'a1', t(10, 1), [(1, 4)], 'cancelled'), (12, 'a1', t(10, 2), [(1, 10), (2, 6)], 'success'),
                (13, 'train', t(10, 3), [(1, 20)], 'success'), (14, 'nightly', t(10, 4), [(1, 30)], 'success'))
        doc = self.card()
        self.assertEqual([(c['runner_minutes'], c['ci_runs'], c['ci_attempts']) for c in self.changes.values()],
                         [(4 + 16 + 10, 2.5, 3.5), (10, 0.5, 0.5)])
        self.assertEqual(self.changes['1']['milestones']['green'], t(10, 3, 20), 'a cancelled run is never green')
        self.assertEqual(doc['ci'], {'runs': 4, 'runner_minutes': 70, 'unmatched_minutes': 30,
                                     'jobs_result_unknown': 0})
        self.assertEqual([r['run'] for r in doc['unmatched']['ci_runs']['today']], ['14'])

    def test_check_runs_read_in_a_batch_count_like_jobs(self):
        # #2625 S5: ci_demand.py --jobs batch saves a run's check runs: no runner name, no queue time.
        self.rows('events', [ev('pushed', t(10, 1), 1, revision='a1'), ev('merged', t(10, 5), 1, revision='a1')])
        self.ci((11, 'a1', t(10, 1), [(1, None)], 'success'))
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            ci_demand.Api(self.cache, 1, 1).save(ci_demand.batch_key('acme/widgets', 11), {'total_count': 3, 'jobs': [
                {'id': 1, 'run_attempt': 1, 'status': 'completed', 'conclusion': 'success',
                 'started_at': t(10, 1), 'completed_at': t(10, 1, 12)},
                {'id': 2, 'run_attempt': 1, 'status': 'completed', 'conclusion': 'skipped',
                 'started_at': t(10, 1), 'completed_at': t(10, 1, 30)},
                {'id': 3, 'run_attempt': 1, 'status': 'completed', 'conclusion': 'cancelled',
                 'started_at': t(10, 1), 'completed_at': t(10, 2)}]})
        # Job 3 was cancelled: GitHub gives it a start also when it only waited, so the minutes are not known yet.
        doc = self.card()
        self.assertEqual((self.changes['1']['runner_minutes'], self.changes['1']['ci_runs_without_jobs']), (None, 1))
        self.assertEqual((doc['ci']['runs'], doc['ci']['runner_minutes'], doc['final']), (1, None, False))
        self.assertIn('runs_without_jobs', self.kinds(doc))
        rest = {'run_attempt': 1, 'status': 'completed', 'labels': [], 'created_at': t(10, 1), 'started_at': t(10, 1)}
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            ci_demand.Api(self.cache, 1, 1).save(
                'repos/acme/widgets/actions/runs/11/jobs?filter=all&per_page=100&page=1#attempt=1',
                {'total_count': 3, 'jobs': [
                    {**rest, 'id': 1, 'conclusion': 'success', 'runner_name': 'r', 'completed_at': t(10, 1, 12)},
                    {**rest, 'id': 2, 'conclusion': 'skipped', 'runner_name': None, 'completed_at': t(10, 1, 30)},
                    {**rest, 'id': 3, 'conclusion': 'cancelled', 'runner_name': None, 'completed_at': t(10, 2)}]})
        doc = self.card()
        self.assertTrue(doc['final'])
        self.assertEqual((self.changes['1']['runner_minutes'], self.changes['1']['ci_runs_without_jobs']), (12, 0))
        self.assertEqual(self.changes['1']['milestones']['green'], t(10, 2))
        self.assertEqual(doc['ci']['runner_minutes'], 12)

    def test_a_job_github_never_finished_is_counted_and_is_no_gap(self):
        # #3305: and when a later page (a re-run's, or REST after a batch) has its end, the job counts once.
        self.rows('events', [ev('pushed', t(10, 1), 1, revision='a1')])
        self.ci((11, 'a1', t(10, 1), [(1, None)], 'success'))
        done = {'id': 1, 'run_attempt': 1, 'status': 'completed', 'conclusion': 'success',
                'started_at': t(10, 1), 'completed_at': t(10, 1, 12)}
        late = {**done, 'id': 2}
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            api = ci_demand.Api(self.cache, 1, 1)
            api.save(ci_demand.batch_key('acme/widgets', 11), {'total_count': 2, 'jobs': [
                done, {**late, 'status': ci_demand.RESULT_UNKNOWN, 'conclusion': None, 'completed_at': None}]})
        doc = self.card()
        self.assertNotIn('runs_without_jobs', self.kinds(doc))
        self.assertTrue(doc['final'])
        self.assertEqual((doc['ci']['jobs_result_unknown'], doc['ci']['runner_minutes']), (1, 12))
        self.assertIsNone(self.changes['1']['milestones']['green'], 'the end of the run is not known')
        self.assertIn('never finished (result unknown, no minutes counted): 1', self.run_main(10)[1])
        rest = {'runner_name': 'r', 'labels': [], 'created_at': t(10, 1)}
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            api.save('repos/acme/widgets/actions/runs/11/jobs?filter=all&per_page=100&page=1#attempt=1',
                     {'total_count': 2, 'jobs': [{**done, **rest}, {**late, **rest}]})
        doc = self.card()
        self.assertEqual((doc['ci']['jobs_result_unknown'], doc['ci']['runner_minutes']), (0, 24))
        self.assertEqual(self.changes['1']['milestones']['green'], t(10, 1, 12))

    def test_a_batched_release_delivers_its_first_list_once_it_is_verified(self):
        merged = [e for c in (1, 2, 3) for e in (ev('accepted', t(8), c), ev('merged', t(9), c, revision=f'm{c}'))]
        self.rows('events', merged)
        releases = [ev('released', t(9, 5), release='r1', changes=[1, 2]), ev('release_cancelled', t(9, 6), release='r1'),
                    ev('released', t(10, 1), release='r2', changes=[1, 2]),
                    ev('released', t(10, 2), release='r2', changes=[1, 2, 3])]
        self.rows('releases', releases)
        doc = self.card()
        self.assertEqual(doc['states'], {'merged_not_released': 1, 'released_not_verified': 2})
        self.assertIn('batch_changed', self.kinds(doc))
        self.rows('releases', [*releases, ev('verified', t(10, 4), release='r2')])
        doc = self.card()
        self.assertEqual(doc['states'], {'delivered': 2, 'merged_not_released': 1})
        self.assertEqual([self.changes['1']['milestones'][k] for k in ('released', 'verified')], [t(10, 1), t(10, 4)])
        self.assertEqual(self.changes['1']['elapsed_s'], 52 * 3600)

    def test_a_release_cancelled_after_two_released_rows_releases_nothing(self):
        self.rows('events', [ev('accepted', t(8), 1), ev('merged', t(9), 1, revision='m1')])
        self.rows('releases', [ev('released', t(10, 1), release='r1', changes=[1]), ev('released', t(10, 2), release='r1'),
                               ev('release_cancelled', t(10, 3), release='r1')])
        self.assertEqual(self.card()['states'], {'merged_not_released': 1})

    def test_agent_tokens_by_provider_and_a_silent_provider_is_a_gap(self):
        self.card_config['providers'] = ['codex', 'grok']
        self.rows('events', [ev('linked', t(10), 1, run='th-r1'), ev('linked', t(10), 1, run='r2'),
                             ev('linked', t(10), 1, run='s1')])
        say = lambda mid, out: {'type': 'assistant', 'sessionId': 's1', 'timestamp': t(10, 2), 'cwd': '/w/Widgets',
                                'message': {'id': mid, 'usage': {'input_tokens': 10, 'cache_read_input_tokens': 100,
                                                                 'cache_creation_input_tokens': 40, 'output_tokens': out}}}
        self.rows('agents', [record('r1', t(10, 1)), record('r1', t(10, 1)),
                             record('r2', t(10, 1), provider='cursor', status='unavailable', inputTokens=0),
                             record('r9', t(10, 1), project='Elsewhere')])
        self.rows('agents', [{'type': 'user'}, say('m1', 1), say('m1', 5), say('m2', 5)], '.mirror/s1.jsonl')
        doc = self.card()
        self.assertEqual(self.changes['1']['tokens'], {
            'codex': {'runs': 1, 'gaps': 0, 'raw': 1100, 'weighted': 200 + 250 + 60 + 500},
            'cursor': {'runs': 1, 'gaps': 1, 'raw': None, 'weighted': None},
            'claude-transcript': {'runs': 1, 'gaps': 0, 'raw': 310, 'weighted': 20 + 100 + 20 + 50}})
        self.assertEqual(doc['providers_last_days']['grok'], {'runs': 0, 'gaps': 0, 'raw': None, 'weighted': None})
        self.assertLessEqual({'provider_missing', 'agents_twice'}, self.kinds(doc))
        self.assertEqual(doc['other_projects_rows']['agents'], 1)

    def test_stages_add_up_out_of_order_and_stop_at_a_missing_one(self):
        stages = [ev('accepted', t(9)), ev('started', t(9, 1)), ev('pushed', t(9, 3)), ev('ready', t(9, 4)),
                  ev('green', t(9, 6)), ev('merged', t(9, 7)), ev('released', t(9, 7)), ev('verified', t(9, 9)),
                  ev('held', t(9, 7)), ev('unheld', t(9, 8))]
        self.rows('events', [{**e, 'change': c} for c in (1, 2) for e in stages if (c, e['event']) != (2, 'ready')])
        self.card(9)
        one, two = self.changes['1'], self.changes['2']
        self.assertEqual({k: v / 3600 for k, v in one['stages_s'].items()}, {
            'started': 1, 'first_push': 2, 'ready': 1, 'green': 2, 'merged': 1, 'released': 0, 'verified': 2})
        self.assertEqual((one['elapsed_s'], one['held_s']), (9 * 3600, 3600))
        self.assertEqual((two['missing'], sorted(two['stages_s'])), (['ready'], ['first_push', 'green', 'started']))

    def test_a_github_timeline_gives_the_same_rows(self):
        self.rows('events', [{'project': 'widgets', 'change': 7, 'timeline': [
            {'event': 'committed', 'sha': 'a', 'committer': {'date': t(9, 1)}},
            {'event': 'labeled', 'created_at': t(9, 2), 'label': {'name': 'ready'}},
            {'event': 'labeled', 'created_at': t(9, 1), 'label': {'name': 'other'}},
            *({'event': 'reviewed', 'submitted_at': t(9, h), 'commit_id': c} for h, c in ((2, 'a'), (3, 'a'), (4, 'b'))),
            {'event': 'merged', 'created_at': t(9, 5), 'commit_id': 'm'}, {'event': 'closed', 'created_at': t(9, 5)}]}])
        self.card(9)
        c = self.changes['7']
        self.assertEqual((c['state'], c['review_rounds'], c['wakes']), ('merged_not_released', 2, None))
        self.assertEqual([c['milestones'][k] for k in ('first_push', 'ready', 'merged')], [t(9, 1), t(9, 2), t(9, 5)])

    def test_rows_that_join_to_nothing_or_cannot_be_read_are_shown(self):
        path = self.rows('events', [ev('accepted', t(10), 1), ev('accepted', t(10), 1), ev('wake', t(10, 1), run='x'),
                                    ev('new_kind', t(10), 1), {**ev('accepted', t(10), 5), 'project': 'other'}])
        with open(path, 'a') as f:
            f.write('\n{"project": "widg')   # the export was cut
        self.rows('agents', [record('r5', t(10, 1))])
        doc = self.card()
        self.assertEqual({k: len(v['today']) for k, v in doc['unmatched'].items()}, {'events': 1, 'agent_runs': 1})
        self.assertEqual((doc['coverage']['events']['rows'], doc['coverage']['events']['bad_rows']), (2, 1))
        self.assertEqual((doc['ignored_events'], doc['other_projects_rows']['events']), ({'new_kind': 1}, 1))
        self.assertIn('bad_rows', self.kinds(doc))

    def test_no_files_at_all_give_nulls_and_gaps(self):
        code, out, _ = self.run_main(10, '--json')
        doc = json.loads(out)
        self.assertEqual((code, doc['ci']['runner_minutes'], doc['last_days']['elapsed_s']['p50']), (3, None, None))
        self.assertEqual({k: v['state'] for k, v in doc['coverage'].items()},
                         dict.fromkeys(('events', 'releases', 'agents', 'ci'), 'missing'))
        self.assertEqual(self.run_main(10)[0], 3, 'the text form prints too')

    def test_ci_runs_that_were_never_saved_are_a_gap(self):
        run = (11, 'a1', t(10, 1), [(1, 4)], 'success')
        self.ci(run)
        self.assertNotIn('runs_not_listed', self.kinds(self.card(10)))
        self.assertIn('runs_not_listed', self.kinds(self.card(11)), 'the next day was not measured')
        self.rows('events', [ev('pushed', t(10), 1, revision='a1')])
        self.ci(run, (12, 'a1', t(10, 2), [(1, None)], 'success'), unsaved=3)   # the jobs of 12 were not read
        self.assertLessEqual({'runs_not_listed', 'runs_without_jobs'}, self.kinds(self.card(10)))
        self.assertEqual((self.changes['1']['ci_runs'], self.changes['1']['runner_minutes']), (2, None))

    def test_missing_interior_page_reopens_a_legacy_snapshot_even_with_duplicate_rows(self):
        base = 'repos/acme/widgets/actions/runs?created=2026-11-10T00:00:00Z..2026-11-10T23:59:59Z&per_page=100&page='
        rows = [dict(id=i, created_at=t(10), conclusion='skipped', status='completed') for i in range(201)]
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            api = ci_demand.Api(self.cache, 1, 1)
            for page, data in [(1, rows[:100]), (3, rows[200:]), (2, rows[:100])]:
                api.save(base + str(page), dict(total_count=201, workflow_runs=data))
        doc = self.card()
        self.assertEqual(doc['ci']['intervals']['2026-11-10']['missing'], 100)
        del doc['final']
        with open(doc['file'], 'w') as f:
            json.dump(doc, f)
        self.assertIn(dt.date(2026, 11, 10), M.open_days(self.card_config, self.state, dt.date(2026, 11, 11)))
        api.save(base + '2', dict(total_count=201, workflow_runs=rows[100:200]))
        self.assertTrue(self.card()['final'])

    def test_a_run_with_only_part_of_its_jobs_saved_is_not_complete(self):
        self.rows('events', [ev('pushed', t(10), 1, revision='a1')])
        # Attempt 1 failed and was saved; the re-run is green, but ci_demand.py stopped before its jobs.
        self.ci((12, 'a1', t(10, 2), [(1, 60), (2, None)], 'success'))
        doc = self.card()
        self.assertIn('runs_without_jobs', self.kinds(doc))
        self.assertEqual([self.changes['1'][k] for k in ('runner_minutes', 'ci_attempts')], [None, 2])
        self.assertIsNone(self.changes['1']['milestones']['green'], 'the failed attempt is not green')
        self.ci((12, 'a1', t(10, 2), [(1, 60), (2, 60)], 'success'))
        doc = self.card()
        self.assertNotIn('runs_without_jobs', self.kinds(doc))
        self.assertEqual((self.changes['1']['runner_minutes'], self.changes['1']['milestones']['green']), (120, t(10, 3)))

    def jobs_page(self, rid, key_attempt, jobs):
        """A jobs page as ci_demand.py saves it under `#attempt=key_attempt`: [(attempt, minutes, conclusion)]."""
        start = t(10, 2)
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            ci_demand.Api(self.cache, 1, 1).save(
                f'repos/acme/widgets/actions/runs/{rid}/jobs?filter=all&per_page=100&page=1#attempt={key_attempt}', {
                    'total_count': len(jobs), 'jobs': [
                        {'id': rid * 10 + a, 'run_attempt': a, 'head_sha': 'a1', 'status': 'completed', 'labels': [],
                         'conclusion': c, 'runner_name': 'r', 'created_at': start, 'started_at': start,
                         'completed_at': t(10, 2 + m // 60, m % 60)} for a, m, c in jobs]})

    def test_a_re_run_between_the_list_page_and_the_jobs_page_is_not_complete(self):
        # ci_demand.py takes the attempt from the list page it saved (and reuses for hours), but GitHub answers a jobs
        # request with every attempt that exists then: a re-run in between puts a newer attempt on the page.
        self.rows('events', [ev('pushed', t(10), 1, revision='a1')])
        cases = {   # the list page's conclusion (attempt 1), the attempt the jobs page is saved under, its jobs
            'a failed re-run is not green': ('success', 1, [(1, 60, 'success'), (2, 120, 'failure')]),
            'a green re-run is not left out unseen': ('failure', 1, [(1, 60, 'failure'), (2, 120, 'success')]),
            'a re-run still going (its 2nd job not made yet)': ('success', 1, [(1, 60, 'success'), (2, 60, 'success')]),
            'no stop: the newer jobs page was saved, the list page not': ('success', 2,
                                                                           [(1, 60, 'success'), (2, 120, 'failure')])}
        for why, (conclusion, key, jobs) in cases.items():
            with self.subTest(why):
                shutil.rmtree(self.cache, ignore_errors=True)
                self.ci((12, 'a1', t(10, 2), [(1, 60)], conclusion))
                self.jobs_page(12, key, jobs)
                doc = self.card()
                self.assertIn('runs_without_jobs', self.kinds(doc))
                self.assertEqual((self.changes['1']['runner_minutes'], self.changes['1']['milestones']['green'],
                                  doc['ci']['runner_minutes']), (None, None, None))
        # ci_demand.py run again: the list page names attempt 2, and its jobs page is complete.
        self.ci((12, 'a1', t(10, 2), [(1, 60), (2, 60)], 'success'))
        doc = self.card()
        self.assertNotIn('runs_without_jobs', self.kinds(doc))
        self.assertEqual((self.changes['1']['runner_minutes'], self.changes['1']['milestones']['green']), (120, t(10, 3)))

    def test_a_run_re_run_after_its_day_has_no_result_on_it_and_says_so(self):
        self.rows('events', [ev('pushed', t(10), 1, revision='a1')])
        self.ci((12, 'a1', t(10, 2), [(1, 60)], 'success'))
        self.assertEqual(self.card()['changes'][0]['milestones']['green'], t(10, 3))
        self.ci((12, 'a1', t(10, 2), [(1, 60), (2, 3 * 24 * 60)], 'success'), day=10)   # re-run, over on day 13
        doc = self.card()
        self.assertIn('runs_rerun_later', self.kinds(doc))
        self.assertEqual((self.changes['1']['milestones']['green'], self.changes['1']['runner_minutes']), (None, 60))
        shutil.rmtree(self.cache)
        self.ci((13, 'a1', t(10, 22), [(1, 180)], 'success'))   # still going at the end of its day: not re-run
        self.assertNotIn('runs_rerun_later', self.kinds(self.card(10)))

    def test_a_busy_day_listed_in_halves_shows_a_half_that_was_not_saved(self):
        self.rows('events', [ev('accepted', t(10), 1)])
        runs = [{'id': 20 + h, 'head_sha': 'x', 'path': '.github/workflows/ci.yml', 'status': 'completed',
                 'conclusion': 'success', 'created_at': t(10, h), 'run_attempt': 1} for h in (1, 2, 3, 13, 14)]
        start = dt.datetime(2026, 11, 10, tzinfo=dt.timezone.utc)

        def listed(stop_after):
            asked = []

            def get(ep, kind):
                if len(asked) == stop_after:
                    raise ci_demand.Budget('request cap')
                asked.append(ep)
                a, b = (ci_demand.ts(x) for x in ep.split('created=')[1].split('&')[0].split('..'))
                got = [r for r in runs if a <= ci_demand.ts(r['created_at']) <= b]
                return {'total_count': len(got), 'workflow_runs': got}
            with mock.patch.object(ci_demand, 'now', lambda: NOW), mock.patch.object(ci_demand, 'SEARCH_CAP', 3), \
                    contextlib.suppress(ci_demand.Budget):
                api = ci_demand.Api(self.cache, 100, 1)
                api.get = get
                ci_demand.list_runs(api, 'acme/widgets', start, start + dt.timedelta(seconds=86399), {})
            return asked
        self.assertEqual(len(listed(2)), 2, 'the whole day (over the cap) and its first half, then the cap')
        with mock.patch.object(M, 'SEARCH_CAP', 3):
            doc = self.card()
            self.assertIn('2 CI runs are on list pages that were not saved', ' '.join(g['text'] for g in doc['gaps']))
            listed(None)
            self.assertNotIn('runs_not_listed', self.kinds(self.card()))

    def run_page(self, rid, sha, start, minutes, conclusion='success'):
        """A run saved by `ci_demand.py --run` (a workflow_run event): its own page and its jobs, no list page."""
        with mock.patch.object(ci_demand, 'now', lambda: NOW):
            api, base = ci_demand.Api(self.cache, 1, 1), f'repos/acme/widgets/actions/runs/{rid}'
            api.save(f'{base}#attempt=1', {'id': rid, 'head_sha': sha, 'path': '.github/workflows/ci.yml',
                                           'status': 'completed', 'conclusion': conclusion, 'created_at': start,
                                           'run_attempt': 1})
            done = (dt.datetime.fromisoformat(start[:-1]) + dt.timedelta(minutes=minutes)).isoformat() + 'Z'
            api.save(f'{base}/jobs?filter=all&per_page=100&page=1#attempt=1', {'total_count': 1, 'jobs': [
                {'id': rid * 10, 'run_attempt': 1, 'head_sha': sha, 'status': 'completed', 'labels': [],
                 'conclusion': conclusion, 'runner_name': 'r', 'created_at': start, 'started_at': start,
                 'completed_at': done}]})

    def event_run(self, clock):
        """A run for an event (no --day) at `clock`: {day: (result, final)} of what it made."""
        with mock.patch.object(M, 'now', lambda: clock):
            code, out, _ = self.run_main(None, '--json')
        doc = json.loads(out)
        return code, doc, {o['day']: (o['result'], o['final']) for o in [*doc['also_made'], doc]}

    def test_an_event_makes_today_so_far_with_the_runs_saved_one_by_one(self):
        self.rows('events', [ev('pushed', t(10, 1), 1, revision='a1')])
        self.ci((11, 'a1', t(9, 1), [(1, 4)], 'success'), day=9)   # yesterday is listed
        self.run_page(12, 'a1', t(10, 2), 6)   # today: only its workflow_run event saved it
        code, doc, made = self.event_run(NOW - 20 * 86400 - 12 * 3600)   # 2026-11-10T12:00Z, nothing saved yet
        self.assertEqual(made, {'2026-11-10': ('written', False)}, 'empty state: today only')
        self.assertEqual((doc['ci']['runs'], doc['ci']['runner_minutes']), (2, 10))
        self.assertEqual(self.changes_of(doc)['1']['milestones']['green'], t(10, 2, 6))
        self.assertNotIn('runs_not_listed', self.kinds(doc), 'today has no list yet: not a gap')

    def changes_of(self, doc):
        return {c['change']: c for c in doc['changes']}

    def test_an_event_finishes_each_open_day_and_a_final_day_is_left_alone(self):
        self.rows('events', [ev('pushed', t(10, 1), 1, revision='a1')])
        self.run_page(12, 'a1', t(10, 2), 6)
        day10, day11, day13 = (NOW - (31 - d) * 86400 + 12 * 3600 for d in (10, 11, 13))   # noon UTC
        self.event_run(day10)
        _, doc, made = self.event_run(day11)   # day 10 is over but its list is not saved: still open
        self.assertEqual(made, {'2026-11-10': ('written', False), '2026-11-11': ('written', False)})   # now a gap
        self.rows('events', [ev('pushed', t(10, 1), 1, revision='a1'), ev('merged', t(10, 23), 1)])   # a late row
        self.ci((12, 'a1', t(10, 2), [(1, 6)], 'success'), day=10)
        _, doc, made = self.event_run(day13)   # no event on day 12: made too
        self.assertEqual(made, {'2026-11-10': ('written', True), '2026-11-11': ('written', False),
                                '2026-11-12': ('written', False), '2026-11-13': ('written', False)})
        with open(doc['also_made'][0]['file']) as f:
            self.assertEqual(self.changes_of(json.load(f))['1']['state'], 'merged_not_released', 'the late row')
        _, _, made = self.event_run(day13)
        self.assertEqual(made, {d: ('unchanged', False) for d in ('2026-11-11', '2026-11-12', '2026-11-13')},
                         'days 11 and 12 have no list: open until it is saved; day 10 is final')
        with open(doc['also_made'][0]['file'], 'w') as f:
            f.write('{"v": 1')   # damaged: made again
        self.assertEqual(self.event_run(day13)[2]['2026-11-10'], ('written', True))

    def test_lost_rows_never_replace_a_fuller_snapshot(self):
        self.rows('events', [ev('accepted', t(10), 1), ev('accepted', t(10), 2)])
        path = self.card()['file']
        with open(path) as f:
            full = f.read()
        self.rows('events', [ev('accepted', t(10), 1)])
        code, out, _ = self.run_main(10, '--json')
        with open(path) as f:
            self.assertEqual((code, json.loads(out)['result'], f.read()), (3, 'kept', full))
        self.assertIn('coverage_lost', self.kinds(json.loads(out)))

    def test_rows_lost_since_an_earlier_day_or_missing_ci_pages_freeze_no_baseline(self):
        self.card_config.update(rollouts=[{'revision': 'wave-1', 'at': t(10)}])
        full = self.delivered(range(3, 10), 1)
        self.rows('events', full)
        self.card(9)
        self.rows('events', full[-2:])   # the archive shrank: day 10 is the first day it is read
        doc = self.card(10)
        self.assertLessEqual({'coverage_lost', 'baseline_not_frozen'}, self.kinds(doc))
        self.assertFalse(os.path.exists(os.path.join(self.state, 'widgets', 'baseline.json')))
        self.rows('events', full)
        self.ci((12, 'x', t(10, 2), [(1, None)], 'success'))   # a run whose jobs were not saved
        doc = self.card(10)
        self.assertEqual({g['kind'] for g in doc['gaps']} & {'coverage_lost', 'baseline_not_frozen', 'runs_without_jobs'},
                         {'baseline_not_frozen', 'runs_without_jobs'})
        self.assertFalse(os.path.exists(os.path.join(self.state, 'widgets', 'baseline.json')))
        self.ci((12, 'x', t(10, 2), [(1, 5)], 'success'))
        self.assertNotIn('baseline_not_frozen', self.kinds(self.card(10)))
        self.assertTrue(os.path.exists(os.path.join(self.state, 'widgets', 'baseline.json')))

    def test_a_fuller_snapshot_under_another_rollout_is_the_one_kept(self):
        self.rows('events', [ev('accepted', t(10), 1), ev('accepted', t(10), 2)])
        old = self.card()['file']
        self.card_config['rollouts'] = [{'revision': 'wave-1', 'at': t(5)}]
        self.rows('events', [ev('accepted', t(10), 1)])
        code, out, _ = self.run_main(10, '--json')
        self.assertEqual((code, json.loads(out)['result'], json.loads(out)['file']), (3, 'kept', old))

    def test_a_rollout_renamed_by_letter_case_keeps_its_snapshot(self):
        # On a file system that ignores case, Wave-1 and wave-1 are one folder: shown here with a link.
        self.card_config['rollouts'] = [{'revision': 'wave-1', 'at': t(5)}]
        self.rows('events', [ev('accepted', t(10), 1)])
        path = self.card()['file']
        try:
            os.symlink('wave-1', os.path.join(self.state, 'widgets', 'Wave-1'))
        except (OSError, NotImplementedError):
            self.skipTest('no symbolic links here')
        self.card()
        self.assertTrue(os.path.exists(path))

    def test_a_run_stopped_while_writing_is_made_good_by_the_next(self):
        self.rows('events', [ev('accepted', t(10), 1)])
        with mock.patch.object(M.os, 'replace', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_main(10)
        folder = os.path.join(self.state, 'widgets', 'pre-rollout')
        part, = os.listdir(folder)
        os.utime(os.path.join(folder, part), (NOW - 7200, NOW - 7200))
        self.card()
        self.assertEqual(os.listdir(folder), ['2026-11-10.json'])
        with open(os.path.join(folder, '2026-11-10.json'), 'w') as f:
            f.write('{"v": 0')   # damaged or of an older version: made again
        self.card()

    def delivered(self, days, hours, **labels):
        return [e for day in days for e in (ev('accepted', t(day), f'{day}-{hours}', **{**KIND, **labels}),
                                            ev('verified', t(day, hours), f'{day}-{hours}'))]

    def test_a_rollout_is_compared_with_matched_changes_and_a_frozen_baseline(self):
        self.card_config.update(rollouts=[{'revision': 'wave-1', 'at': t(10)}], recorded=list(M.QUALITY))
        before = self.delivered(range(1, 9), 10) + self.delivered([8], 20, size='xl')
        self.rows('events', before + self.delivered(range(10, 13), 1))
        early = self.card(12)['rollouts']['wave-1']['against_baseline']
        self.assertEqual((early['improvement_pct'], early['savings_shown'], early['why_not']),
                         (90, False, ['after: 3 of 7 active days']))
        after = self.delivered(range(10, 17), 1)
        self.rows('events', before + after)
        doc = self.card(16)
        got = doc['rollouts']['wave-1']
        self.assertEqual(os.path.basename(os.path.dirname(doc['file'])), 'wave-1')
        self.assertEqual((got['before']['days'], got['after']['days']), (7, 7))
        self.assertEqual(got['against_baseline'], {
            'matched_before': 7, 'matched_after': 7, 'unmatched_before': 1, 'unmatched_after': 0,
            'before_p50_s': 36000, 'after_p50_s': 3600, 'before_p90_s': 36000, 'after_p90_s': 3600,
            'improvement_pct': 90, 'savings_shown': True, 'why_not': []})
        # Late rows change what came before, not the baseline; a slow tail, a backlog or a miss stops the claim.
        self.rows('events', before + after + self.delivered([7], 2) + self.delivered([15], 23)
                  + [ev('accepted', t(16), 'open'), ev('missed_failure', t(16), 'open')])
        doc = self.card(16)
        got = doc['rollouts']['wave-1']
        self.assertIn('baseline_differs', self.kinds(doc))
        self.assertEqual((got['against_baseline']['matched_before'], got['against_before']['matched_before']), (7, 8))
        self.assertEqual(got['against_baseline']['why_not'], ['p90 rose', 'the backlog grew', 'missed_failure: rose'])

    def test_bad_arguments(self):
        for bad in ({'project': '../up'}, {'project': None}, {'typo': 1}, {'stages': ['nope']}, {'providers': 'codex'},
                    {'rollouts': [{'revision': 'x'}]}, {'rollouts': [{'revision': 'a/b', 'at': t(1)}]}):
            good = dict(self.card_config)
            self.card_config.update(bad)
            self.assertEqual(self.run_main(10)[0], 2, bad)
            self.card_config = good
        with mock.patch.object(M, 'now', lambda: NOW - 2 * 86400):
            self.assertEqual(self.run_main(30)[0], 2, 'a day that has not begun')
        self.card_config['rollouts'] = [{'revision': 'w', 'at': t(5)}]
        os.makedirs(os.path.join(self.state, 'widgets'), exist_ok=True)
        with open(os.path.join(self.state, 'widgets', 'baseline.json'), 'w') as f:
            f.write('{')
        code, _, err = self.run_main(10)
        self.assertEqual(code, 2)
        self.assertIn('move it away', err)
        for state in (self.cache, os.path.join(self.archive, 'state'), self.d, os.path.join(self.d, 'repo', 'card')):
            os.makedirs(os.path.join(self.d, 'repo', '.git'), exist_ok=True)
            self.state = state
            self.assertEqual(self.run_main(10)[0], 2, state)
        self.assertFalse(os.path.exists(os.path.join(self.d, 'repo', 'card')), 'refused before it is made')


if __name__ == '__main__':
    unittest.main()
