"""labels.py `status`, `claim`, `release` and `stale` against a fake `gh api` that holds one repository's labels,
issues (sub-issues, "blocked by" links, comments, cross-references) and records every write. The state question for
each: a second run changes nothing, a run stopped half-way is finished by the next, a label a person set is left
alone, two runs that claim at once end with one claim.

  python3 -I -B fork-kit/labels/tests/status.test.py
"""
import copy, json, os, subprocess, sys, unittest, urllib.parse

sys.dont_write_bytecode = True   # the CI runner has no -B; keep the kit folder free of __pycache__

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(KIT))
sys.path.insert(0, KIT)
import labels  # noqa: E402

FORK_CONFIG = os.path.join(REPO, '.t3code', 'issues.json')
R = 'owner/repo'
NOW = 1_800_000_000.0   # 2027-01-15T08:00:00Z
HOUR = 3600
FULL = ('type:feature', 'area:ci')   # with a size: every group FORK_CONFIG requires, so no status:needs-labels


def stamp(seconds):
    import datetime
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def issue(number, *names, state='open', pull=False, sub=0, blockers=None, comments=(), prs=()):
    """blockers: None for no links, else [(number, state)]; comments: [(run or body, hours ago, association)]."""
    return {'number': number, 'state': state, 'pull': pull, 'labels': list(names), 'subIssues': sub,
            'blockers': [{'number': n, 'state': s, 'repo': R} for n, s in (blockers or [])],
            'links': blockers is not None, 'comments': [], 'prs': list(prs), 'seed': list(comments), 'labeled': []}


class FakeGh:
    """`have` the repository's label names. `fail`: (method, path part, stderr) fails that kind of write, or `stop
    after <n>` fails every write after the n-th. `after_write(fake, method, path)` runs after each write and
    `after_read(fake, path)` after each read (another run writing at the same moment). Each label put on is a
    timeline `labeled` event at NOW; seeded labels have none (as before GitHub kept them)."""

    def __init__(self, issues, have=None, fail=None, after_write=None, after_read=None):
        self.issues = {i['number']: copy.deepcopy(i) for i in issues}
        self.have = list(have if have is not None else [l['name'] for l in labels.load_config(FORK_CONFIG)['labels']])
        self.fail, self.after_write, self.after_read = fail, after_write, after_read
        self.writes, self.reads, self.next_id = [], [], 100
        for i in self.issues.values():
            for text, ago, association in i.pop('seed'):
                self.comment(i['number'], text if '<!--' in text else labels.claim_text(text), NOW - ago * HOUR,
                             association)

    def comment(self, number, body, at=NOW, association='OWNER', bot=False):
        self.next_id += 1
        self.issues[number]['comments'].append({'id': self.next_id, 'body': body, 'at': stamp(at),
                                                'association': association, 'bot': bot})
        return self.next_id

    def label_by_hand(self, number, name, at=NOW):
        self.issues[number]['labels'].append(name)
        self.issues[number]['labeled'].append({'label': name, 'at': stamp(at)})

    def __call__(self, *args, input=None):
        args = list(args)
        done = lambda out='', code=0, err='': subprocess.CompletedProcess(args, code, out, err)   # noqa: E731
        lines = lambda rows: done(''.join(json.dumps(r) + '\n' for r in rows))   # noqa: E731
        if '-X' in args:
            method, path = args[args.index('-X') + 1], args[args.index('-X') + 2]
            body = json.loads(input) if input else None
            if isinstance(self.fail, str) and len(self.writes) >= int(self.fail.split()[-1]):
                return done(code=1, err='gh: stopped (HTTP 502)')
            self.writes.append((method, path, body))
            if isinstance(self.fail, tuple) and self.fail[0] == method and self.fail[1] in path:
                return done(code=1, err=self.fail[2])
            r = self.write(method, path.split('/')[3:], body, done)
            if self.after_write:
                self.after_write(self, method, path)
            return r
        path = args[args.index('--paginate') + 1 if '--paginate' in args else 1].split('?')[0]
        self.reads.append(path)
        r = self.read(path, done, lines)
        if self.after_read:
            self.after_read(self, path)
        return r

    def read(self, path, done, lines):
        parts = path.split('/')[3:]
        if parts == ['labels']:
            return lines({'name': n, 'color': 'aaaaaa', 'description': ''} for n in self.have)
        if parts == ['issues']:
            return lines({'number': i['number'], 'pull': i['pull'], 'labels': i['labels'], 'subIssues': i['subIssues'],
                          'dependencies': {'blocked_by': sum(b['state'] == 'open' for b in i['blockers']),
                                           'total_blocked_by': len(i['blockers'])} if i['links'] else None}
                         for i in self.issues.values() if i['state'] == 'open')
        i = self.issues[int(parts[1])]
        if len(parts) == 2:
            return done(json.dumps({k: i[k] for k in ('number', 'state', 'pull', 'labels')}))
        if parts[2:] == ['dependencies', 'blocked_by']:
            return lines(i['blockers'])
        if parts[2:] == ['comments']:
            return lines(sorted(i['comments'], key=lambda c: c['id']))
        if parts[2:] == ['timeline']:
            return lines([{'pr': n, 'url': f'https://github.com/{R}/pull/{n}'} for n in i['prs']] + i['labeled'])
        raise AssertionError(f'unexpected read {path}')

    def write(self, method, parts, body, done):
        if parts[:2] == ['issues', 'comments'] and method == 'DELETE':
            for i in self.issues.values():
                kept = [c for c in i['comments'] if c['id'] != int(parts[2])]
                if len(kept) != len(i['comments']):
                    i['comments'] = kept
                    return done()
            return done(code=1, err='gh: Not Found (HTTP 404)')
        i = self.issues[int(parts[1])]
        if parts[2:] == ['comments'] and method == 'POST':
            self.comment(i['number'], body['body'])
        elif parts[2:] == ['labels'] and method == 'POST':
            new = [n for n in body['labels'] if n not in i['labels']]
            i['labels'] += new
            i['labeled'] += [{'label': n, 'at': stamp(NOW)} for n in new]   # GitHub: no event for one already on
        elif parts[2] == 'labels' and method == 'DELETE':
            name = urllib.parse.unquote(parts[3])
            if name not in i['labels']:
                return done(code=1, err='gh: Label does not exist (HTTP 404)')
            i['labels'].remove(name)
        else:
            raise AssertionError(f'unexpected write {method} {parts}')
        return done()

    def runs(self, number):
        return [labels.CLAIM_MARK.search(c['body']).group(1) for c in self.issues[number]['comments']
                if labels.CLAIM_MARK.search(c['body'])]


def run(gh, *argv):
    lines = []
    code = labels.cli(['--config', FORK_CONFIG, *argv], gh=gh, out=lines.append, now=NOW)
    return code, lines


def claim_during(when, run_id, codes):
    """An after_write hook: the first write that `when(method, path)` matches runs a whole claim by `run_id` (another
    run at that moment) and records its exit status in `codes`."""
    def hook(fake, method, path):
        if not codes and when(method, path):
            fake.after_write = None
            codes.append(run(fake, 'claim', '--repo', R, '--issue', '1', '--run', run_id)[0])
    return hook


class Status(unittest.TestCase):
    def test_sub_issues_make_it_big_in_place_of_another_size_and_a_second_run_changes_nothing(self):
        gh = FakeGh([issue(1, 'type:feature', 'size:small', 'area:ci', sub=3), issue(2, *FULL, 'size:medium')])
        code, lines = run(gh, 'status', '--repo', R)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn('#1: + size:big; - size:small', lines)
        self.assertIn('1 issue to change; dry run', lines[-1])
        self.assertEqual(run(gh, 'status', '--repo', R, '--apply')[0], 0)
        self.assertEqual(gh.issues[1]['labels'], ['type:feature', 'area:ci', 'size:big'])
        self.assertEqual(gh.issues[2]['labels'], [*FULL, 'size:medium'])
        gh.writes.clear()
        self.assertIn('0 issues to change; 0 changed', run(gh, 'status', '--repo', R, '--apply')[1][-1])
        self.assertEqual(gh.writes, [])

    def test_big_stays_when_the_sub_issues_go(self):
        gh = FakeGh([issue(1, *FULL, 'size:big', sub=0)])
        run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual((gh.writes, gh.issues[1]['labels']), ([], [*FULL, 'size:big']))

    def test_blocked_while_a_blocker_is_open_and_off_once_all_are_closed(self):
        ok = (*FULL, 'size:small')
        gh = FakeGh([issue(1, *ok, blockers=[(5, 'open'), (6, 'closed')]),
                     issue(2, *ok, 'status:blocked', blockers=[(7, 'closed')]),
                     issue(3, *ok, 'status:blocked', blockers=[(8, 'open')])])
        run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual(gh.issues[1]['labels'], [*ok, 'status:blocked'])
        self.assertEqual(gh.issues[2]['labels'], [*ok])
        self.assertEqual(gh.issues[3]['labels'], [*ok, 'status:blocked'])

    def test_a_blocked_label_with_no_links_is_a_persons_and_stays(self):
        gh = FakeGh([issue(1, *FULL, 'size:small', 'status:blocked')])
        run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual((gh.writes, gh.issues[1]['labels']), ([], [*FULL, 'size:small', 'status:blocked']))
        self.assertIn(f'repos/{R}/issues/1/dependencies/blocked_by', gh.reads)   # read: its links may all be gone

    def test_issues_with_no_links_and_no_label_cost_no_read(self):
        gh = FakeGh([issue(n) for n in range(1, 30)])
        run(gh, 'status', '--repo', R)
        self.assertEqual(gh.reads, [f'repos/{R}/issues', f'repos/{R}/labels'])

    def test_pull_requests_are_not_touched(self):
        gh = FakeGh([issue(1, pull=True, sub=2, blockers=[(5, 'open')])])
        run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual(gh.writes, [])

    def test_a_label_the_repository_lacks_is_refused_before_any_write(self):
        gh = FakeGh([issue(1, *FULL, sub=2), issue(2, *FULL, 'size:small', blockers=[(5, 'open')])], have=['size:big'])
        code, lines = run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual((code, gh.writes), (1, []))
        self.assertIn('refused: not in the repository yet (run sync --apply first): status:blocked', lines)

    def test_a_run_stopped_half_way_is_finished_by_the_next(self):
        gh = FakeGh([issue(1, *FULL, 'size:small', sub=2), issue(2, *FULL, 'size:small', blockers=[(5, 'open')])],
                    fail='stop after 1')
        code, lines = run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual(code, 1)
        self.assertTrue(lines[-1].startswith('error: could not change'))
        gh.fail = None
        self.assertEqual(run(gh, 'status', '--repo', R, '--apply')[0], 0)
        self.assertEqual((gh.issues[1]['labels'], gh.issues[2]['labels']),
                         ([*FULL, 'size:big'], [*FULL, 'size:small', 'status:blocked']))

    def test_a_label_taken_off_since_the_read_is_off_as_wanted(self):
        gh = FakeGh([issue(1, *FULL, 'size:small', 'status:blocked', blockers=[(5, 'closed')])],
                    fail=('DELETE', 'labels/status', 'gh: Label does not exist (HTTP 404)'))
        self.assertEqual(run(gh, 'status', '--repo', R, '--apply')[0], 0)

    def test_needs_labels_while_a_required_group_is_missing_and_off_once_all_are_there(self):
        """#1255 S7. Also an issue a person filed on github.com with no label at all; size:big from sub-issues fills
        the size group. State question: a second run changes nothing, and a fixed issue loses the label."""
        gh = FakeGh([issue(1, 'type:bug'), issue(2), issue(3, *FULL, 'size:small', 'status:needs-labels'),
                     issue(4, *FULL, sub=2), issue(5, *FULL, 'size:small')])
        self.assertEqual(run(gh, 'status', '--repo', R, '--apply')[0], 0)
        self.assertEqual([gh.issues[n]['labels'] for n in range(1, 6)],
                         [['type:bug', 'status:needs-labels'], ['status:needs-labels'], [*FULL, 'size:small'],
                          [*FULL, 'size:big'], [*FULL, 'size:small']])
        gh.writes.clear()
        self.assertIn('0 issues to change', run(gh, 'status', '--repo', R, '--apply')[1][-1])
        self.assertEqual(gh.writes, [])
        gh.issues[1]['labels'] += ['size:small', 'area:ui']
        run(gh, 'status', '--repo', R, '--apply')
        self.assertEqual(gh.issues[1]['labels'], ['type:bug', 'size:small', 'area:ui'])
        # A config that requires no group leaves the label to whatever else sets it (another project's lint).
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            config = os.path.join(tmp, 'issues.json')
            with open(config, 'w') as f:
                json.dump({'labels': {}}, f)
            gh = FakeGh([issue(1), issue(2, 'type:bug', 'status:needs-labels')])
            code = labels.cli(['--config', config, 'status', '--repo', R, '--apply'], gh=gh, out=lambda _: None)
            self.assertEqual((code, gh.writes), (0, []))


class Claim(unittest.TestCase):
    def test_a_claim_is_the_label_and_one_comment_and_claiming_again_changes_nothing(self):
        gh = FakeGh([issue(1, 'type:bug')])
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 0)
        self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), (['type:bug', 'status:in-progress'], ['thread-a']))
        gh.writes.clear()
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a'),
                         (0, [f'{R}#1: claimed for thread-a']))
        self.assertEqual(gh.writes, [])

    def test_another_runs_claim_is_refused_with_3_and_nothing_written(self):
        gh = FakeGh([issue(1, 'status:in-progress', comments=[('thread-a', 2, 'OWNER')])])
        code, lines = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')
        self.assertEqual((code, gh.writes), (3, []))
        self.assertIn('claimed by another run (thread-a', lines[0])

    def test_a_strangers_marker_claims_nothing(self):
        gh = FakeGh([issue(1, comments=[('thread-x', 0, 'NONE')])])
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')[0], 0)
        self.assertEqual(gh.runs(1), ['thread-x', 'thread-b'])   # theirs left: not ours to delete

    def test_a_bots_marker_counts(self):
        gh = FakeGh([issue(1, 'status:in-progress')])
        gh.comment(1, labels.claim_text('thread-a'), association='NONE', bot=True)
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')[0], 3)

    def test_comments_left_after_the_label_was_taken_off_by_hand_are_cleared(self):
        gh = FakeGh([issue(1, comments=[('thread-a', 30, 'OWNER')])])
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')[0], 0)
        self.assertEqual((gh.runs(1), gh.issues[1]['labels']), (['thread-b'], ['status:in-progress']))

    def test_a_persons_in_progress_label_is_refused_with_3_and_nothing_written(self):
        gh = FakeGh([issue(1, 'status:in-progress')])
        code, lines = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-x')
        self.assertEqual((code, gh.writes), (3, []))
        self.assertIn("a person's", lines[0])
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-x')[0], 0)
        self.assertEqual(gh.issues[1]['labels'], ['status:in-progress'])   # still the person's

    def test_a_young_claim_comment_with_no_label_is_a_run_between_its_writes_and_is_refused(self):
        gh = FakeGh([issue(1, comments=[('thread-a', 0.05, 'OWNER')])])   # 3 minutes old
        code, lines = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')
        self.assertEqual((code, gh.writes), (3, []))
        self.assertIn('being claimed by another run (thread-a', lines[0])

    def test_two_runs_at_once_end_with_the_older_claim(self):
        for name, when in (('after the comment', lambda m, p: m == 'POST' and p.endswith('/comments')),
                           ('after the label', lambda m, p: m == 'POST' and p.endswith('/labels'))):
            with self.subTest(name):
                codes = []
                gh = FakeGh([issue(1)])
                gh.after_write = claim_during(when, 'thread-b', codes)
                self.assertEqual((run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], codes),
                                 (0, [3]))
                self.assertEqual((gh.runs(1), gh.issues[1]['labels']), (['thread-a'], ['status:in-progress']))

    def test_both_comments_written_before_either_reads_again_the_older_wins(self):
        def b_writes_too(fake, method, path):
            if method == 'POST' and path.endswith('/comments') and fake.runs(1) == ['thread-b']:
                fake.comment(1, labels.claim_text('thread-a'))   # A's comment lands right after B's
        gh = FakeGh([issue(1)], after_write=b_writes_too)
        code, lines = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')
        self.assertEqual(code, 0)
        gh.after_write = None
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 3)

    def test_nothing_is_left_when_the_comment_cannot_be_written(self):
        gh = FakeGh([issue(1)], fail=('POST', '/comments', 'gh: Forbidden (HTTP 403)'))
        code, lines = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')
        self.assertEqual(code, 1)
        self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), ([], []))

    def test_the_comment_is_taken_back_when_the_label_cannot_be_put_on(self):
        gh = FakeGh([issue(1)], fail=('POST', '/labels', 'gh: Forbidden (HTTP 403)'))
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 1)
        self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), ([], []))

    def test_a_claim_stopped_between_its_writes_leaves_no_label_and_its_comment_goes_stale(self):
        gh = FakeGh([issue(1)], fail='stop after 1')   # the comment lands; the label and the roll-back do not
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 1)
        self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), ([], ['thread-a']))
        gh.fail = None
        self.assertEqual(run(gh, 'stale', '--repo', R, '--apply')[1][-1], f'{R}: 0 stale claims; 0 released')
        with self.subTest('the same run again finishes it'):
            again = copy.deepcopy(gh)
            self.assertEqual(run(again, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 0)
            self.assertEqual((again.issues[1]['labels'], again.runs(1)), (['status:in-progress'], ['thread-a']))
        with self.subTest('another run, once it is left over'):
            gh.issues[1]['comments'][0]['at'] = stamp(NOW - labels.PENDING)
            self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')[0], 0)
            self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), (['status:in-progress'], ['thread-b']))

    def test_extra_comments_of_the_same_run_are_trimmed_to_one(self):
        gh = FakeGh([issue(1)], after_write=lambda fake, method, path: (
            fake.comment(1, labels.claim_text('thread-a')) if path.endswith('/comments') and len(fake.runs(1)) == 1
            else None))
        self.assertEqual(run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 0)
        self.assertEqual(gh.runs(1), ['thread-a'])

    def test_refused_targets(self):
        gh = FakeGh([issue(1, state='closed'), issue(2, pull=True)])
        for number, text in ((1, 'not an open issue'), (2, 'not an open issue')):
            code, lines = run(gh, 'claim', '--repo', R, '--issue', str(number), '--run', 'thread-a')
            self.assertEqual(code, 1)
            self.assertIn(text, lines[-1])
        for argv, text in ((['--issue', '1', '--run', 'a b'], 'letters, digits'),
                           (['--issue', '1', '--run', 'x' * 201], 'at most 200'),
                           (['--issue', '0', '--run', 'thread-a'], 'not an issue number')):
            code, lines = run(gh, 'claim', '--repo', R, *argv)
            self.assertEqual(code, 1)
            self.assertIn(text, lines[-1])
        self.assertEqual(gh.writes, [])


class Release(unittest.TestCase):
    def test_release_takes_the_comment_and_the_label_and_again_is_no_error(self):
        gh = FakeGh([issue(1, 'type:bug', 'status:in-progress', comments=[('thread-a', 1, 'OWNER')])])
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a'),
                         (0, [f'{R}#1: released']))
        self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), (['type:bug'], []))
        gh.writes.clear()
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a'),
                         (0, [f'{R}#1: not claimed']))
        self.assertEqual(gh.writes, [])

    def test_another_runs_claim_is_left_but_this_runs_lost_comment_goes(self):
        gh = FakeGh([issue(1, 'status:in-progress', comments=[('thread-a', 2, 'OWNER'), ('thread-b', 1, 'OWNER')])])
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-b')[0], 3)
        self.assertEqual((gh.runs(1), gh.issues[1]['labels']), (['thread-a'], ['status:in-progress']))

    def test_a_label_with_no_comment_is_left_for_a_run_and_taken_by_hand(self):
        gh = FakeGh([issue(1, 'status:in-progress')])
        code, lines = run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a')
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn("a person's", lines[0])
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1')[1], [f'{R}#1: released'])
        self.assertEqual(gh.issues[1]['labels'], [])

    def test_a_release_stopped_half_way_is_finished_by_the_next(self):
        gh = FakeGh([issue(1, 'status:in-progress', comments=[('thread-a', 1, 'OWNER')])], fail='stop after 1')
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 1)
        self.assertEqual((gh.runs(1), gh.issues[1]['labels']), (['thread-a'], []))   # the label first: no claim now
        gh.fail = None
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a'),
                         (0, [f'{R}#1: claim comments taken off']))
        self.assertEqual(gh.runs(1), [])

    def test_a_claim_between_the_releases_two_writes_is_the_only_holder(self):
        for ago, b_code, holder in ((1, 0, 'thread-b'), (0.05, 3, None)):   # A's claim an hour old; 3 minutes old
            with self.subTest(ago=ago):
                codes = []
                gh = FakeGh([issue(1, 'status:in-progress', comments=[('thread-a', ago, 'OWNER')])])
                gh.after_write = claim_during(lambda m, p: m == 'DELETE' and '/labels/' in p, 'thread-b', codes)
                self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 0)
                self.assertEqual(codes, [b_code])
                c = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-c')[0]
                self.assertEqual(c, 3 if holder else 0)
                self.assertEqual(gh.runs(1), [holder or 'thread-c'])
                self.assertEqual(gh.issues[1]['labels'], ['status:in-progress'])

    def test_a_label_put_on_by_hand_over_a_half_released_claims_comment_is_a_persons(self):
        gh = FakeGh([issue(1, comments=[('thread-a', 30, 'OWNER')])])
        gh.issues[1]['comments'][0]['at'] = stamp(NOW - 30 * HOUR)
        gh.label_by_hand(1, 'status:in-progress', NOW - 30 * HOUR + 5)   # thread-a's claim, 30 h ago
        gh.fail = 'stop after 1'   # its release takes the label off, then stops: the comment is left
        self.assertEqual(run(gh, 'release', '--repo', R, '--issue', '1', '--run', 'thread-a')[0], 1)
        self.assertEqual((gh.runs(1), gh.issues[1]['labels']), (['thread-a'], []))
        gh.fail = None
        gh.label_by_hand(1, 'status:in-progress')   # a person, now
        gh.writes.clear()
        code, lines = run(gh, 'claim', '--repo', R, '--issue', '1', '--run', 'thread-b')
        self.assertEqual((code, gh.writes), (3, []))
        self.assertIn("a person's", lines[0])
        self.assertIn("#1: in progress, put on by hand after an old claim comment (a person's); left",
                      run(gh, 'stale', '--repo', R, '--apply')[1])
        self.assertEqual((gh.writes, gh.issues[1]['labels']), ([], ['status:in-progress']))


class Stale(unittest.TestCase):
    def fleet(self):
        return FakeGh([issue(1, 'status:in-progress', comments=[('old', 30, 'OWNER')]),
                       issue(2, 'status:in-progress', comments=[('young', 3, 'OWNER')]),
                       issue(3, 'status:in-progress', comments=[('old-with-pr', 30, 'OWNER')], prs=[44]),
                       issue(4, 'status:in-progress'),
                       issue(5, comments=[('released-by-hand', 30, 'OWNER')])])

    def test_only_an_old_claim_with_no_open_pull_request_goes_and_the_dry_run_writes_nothing(self):
        gh = self.fleet()
        code, lines = run(gh, 'stale', '--repo', R)
        self.assertEqual((code, gh.writes), (0, []))
        self.assertIn('#1: claim of old is 30 h old with no open pull request; release', lines)
        self.assertIn('#3: claim 30 h old, open pull request #44; kept', lines)
        self.assertIn("#4: in progress with no claim comment (a person's); left", lines)
        self.assertIn('1 stale claim; dry run', lines[-1])
        run(gh, 'stale', '--repo', R, '--apply')
        self.assertEqual([gh.issues[n]['labels'] for n in (1, 2, 3, 4)],
                         [[], ['status:in-progress'], ['status:in-progress'], ['status:in-progress']])
        self.assertEqual(gh.runs(1), [])
        gh.writes.clear()
        self.assertIn('0 stale claims', run(gh, 'stale', '--repo', R, '--apply')[1][-1])
        self.assertEqual(gh.writes, [])

    def test_a_claim_made_after_the_judgement_is_left(self):
        """Between stale's read and its release the old run releases and a run claims (another run, or the same run
        again with a new comment): that claim is new, not the one judged stale, and stays."""
        for again in ('new-run', 'old-run'):
            with self.subTest(again=again):
                codes = []

                def hook(fake, path):
                    if path.endswith('/1/timeline'):
                        fake.after_read = None
                        codes.append(run(fake, 'release', '--repo', R, '--issue', '1', '--run', 'old-run')[0])
                        codes.append(run(fake, 'claim', '--repo', R, '--issue', '1', '--run', again)[0])
                gh = FakeGh([issue(1, 'status:in-progress', comments=[('old-run', 30, 'OWNER')])], after_read=hook)
                code, lines = run(gh, 'stale', '--repo', R, '--apply')
                self.assertEqual((code, codes), (0, [0, 0]))
                self.assertEqual((gh.issues[1]['labels'], gh.runs(1)), (['status:in-progress'], [again]))
                self.assertIn('1 stale claim; 0 released, 1 changed since the read and left', lines[-1])

    def test_hours_is_the_limit(self):
        gh = self.fleet()
        self.assertIn('2 stale claims', run(gh, 'stale', '--repo', R, '--hours', '2')[1][-1])
        for bad in ('0', '-1', 'nan'):
            code, lines = run(gh, 'stale', '--repo', R, '--hours', bad)
            self.assertEqual(code, 1)
            self.assertIn('must be more than 0', lines[-1])

    def test_an_unreadable_claim_time_stops_with_a_message(self):
        gh = FakeGh([issue(1, 'status:in-progress', comments=[('a', 30, 'OWNER')])])
        gh.issues[1]['comments'][0]['at'] = 'yesterday'
        code, lines = run(gh, 'stale', '--repo', R)
        self.assertEqual(code, 1)
        self.assertIn('cannot be read', lines[-1])


if __name__ == '__main__':
    unittest.main()
