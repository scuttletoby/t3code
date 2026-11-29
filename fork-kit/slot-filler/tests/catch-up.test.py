"""catch-up-rebase: a PR made stale by a fork-follow catch-up is replayed onto main and pushed; one that really
conflicts gets one rebase writer item; main's .github/.gitattributes (merge=union on fork-ci-tests.txt) is
honoured by the replay; and the state question (runs again, stops half-way, meets old, empty or broken state).
Real git repositories in a temp folder; GitHub is a fake `gh` (a PR list file and a comment log). No network.

  python3 -I -B fork-kit/slot-filler/tests/catch-up.test.py
"""
import datetime, importlib.machinery, importlib.util, json, os, shutil, subprocess, sys, tempfile, unittest

THIS = os.path.abspath(__file__)
KIT = os.path.dirname(os.path.dirname(THIS))
BIN = os.environ.get('CATCH_UP_BIN') or os.path.join(KIT, 'bin', 'catch-up-rebase')
# The line .github/.gitattributes carries (its own check: .github/scripts/fork-gitattributes.test.py).
UNION_ATTRS = 'fork-ci-tests.txt merge=union\n'
UTC = datetime.timezone.utc
TAG = 'fork-follow/pre-v9-old'

FAKE_GH = r'''
import json, os, sys
d = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
if args[:2] == ["pr", "list"]:
    print(open(os.path.join(d, "prs.json")).read())
elif args[:2] == ["pr", "comment"]:
    fail = os.path.join(d, "comment-fails")
    if os.path.exists(fail):
        os.remove(fail)
        sys.stderr.write("HTTP 502\n")
        sys.exit(1)
    with open(os.path.join(d, "comments.jsonl"), "a") as f:
        f.write(json.dumps({"pr": args[2], "body": args[args.index("--body") + 1]}) + "\n")
else:
    sys.stderr.write("fake gh: unknown call\n")
    sys.exit(2)
'''


def load():
    loader = importlib.machinery.SourceFileLoader('catch_up_rebase', BIN)
    spec = importlib.util.spec_from_loader('catch_up_rebase', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


cu = load()


class Crash(Exception):
    """The tool is killed at this point."""


def lines(*xs):
    return ''.join(x + '\n' for x in xs)


U0 = [f'u{i}' for i in range(1, 11)]
APP = [f'a{i}' for i in range(1, 11)]
TESTS = ['t1', 't2', 't3']


class Repo:
    """origin.git (bare, what GitHub holds) and a work repo that builds the history.

    Upstream U0; old main = U0 + the fork's series F1 (u5 changed, the test list, the attributes). PRs branch from
    old main. The catch-up: upstream U1 changes u4, u6 and u7 around the fork's u5, and new main is the series
    rebased onto U1 (plus tM, a test another PR added meanwhile, next to the stale PR's tA). Old main keeps a
    `fork-follow/pre-*` tag, as fork-follow leaves it."""

    def __init__(self, tmp, attrs=True):
        self.tmp = tmp
        self.origin = os.path.join(tmp, 'origin.git')
        self.work = os.path.join(tmp, 'work')
        self.attrs = attrs
        subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', self.origin], check=True)
        subprocess.run(['git', 'init', '-q', '-b', 'main', self.work], check=True)
        self.g('remote', 'add', 'origin', self.origin)

    def g(self, *args, env=None):
        r = subprocess.run(['git', '-C', self.work] + list(args), capture_output=True, text=True,
                           env={**os.environ, **(env or {})})
        if r.returncode != 0:
            raise AssertionError(f'git {args}: {r.stderr}')
        return r.stdout.strip()

    def og(self, *args):
        return subprocess.run(['git', '--git-dir', self.origin] + list(args), capture_output=True, text=True,
                              check=True).stdout.strip()

    def commit(self, files, msg, parent=None, env=None):
        """A commit with exactly these files (path -> text) on `parent`'s tree changes; returns its id."""
        if parent:
            self.g('checkout', '-q', '--detach', parent)
        for path, text in files.items():
            full = os.path.join(self.work, path)
            if text is None:
                self.g('rm', '-q', path)
                continue
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, 'w') as f:
                f.write(text)
            self.g('add', path)
        self.g('commit', '-q', '-m', msg, env=env)
        return self.g('rev-parse', 'HEAD')

    def build(self):
        self.u0 = self.commit({'u.txt': lines(*U0), 'app.txt': lines(*APP)}, 'upstream U0')
        series = {'u.txt': lines(*U0[:4], 'u5 fork', *U0[5:]), '.github/fork-ci-tests.txt': lines(*TESTS)}
        if self.attrs:
            series['.github/.gitattributes'] = UNION_ATTRS
        self.old_main = self.commit(series, 'fork series F1')
        self.pr_heads = {}
        # 1: stale, its own changes apply cleanly (app.txt, and tA next to main's tM: union)
        self.pr_heads[1] = self.commit({'app.txt': lines('a1', 'a2 by A', *APP[2:]),
                                        '.github/fork-ci-tests.txt': lines('t1', 't2', 'tA', 't3')}, 'A',
                                       parent=self.old_main)
        # 2: stale and really conflicts: u7, which upstream changed too
        self.pr_heads[2] = self.commit({'u.txt': lines(*U0[:4], 'u5 fork', 'u6', 'u7 by B', *U0[7:])}, 'B',
                                       parent=self.old_main)
        for n, h in self.pr_heads.items():
            self.push_pr(n, h)
        self.g('push', '-q', 'origin', f'{self.old_main}:refs/heads/main')

    def push_pr(self, n, head, branch=None):
        self.g('push', '-q', '-f', 'origin', f'{head}:refs/heads/{branch or f"pr{n}"}',
               f'{head}:refs/pull/{n}/head')

    def catch_up(self, tag=TAG, tag_date=None):
        up = lines('u1', 'u2', 'u3', 'u4 up', 'u5', 'u6 up', 'u7 up', *U0[7:])
        u1 = self.commit({'u.txt': up}, 'upstream U1', parent=self.u0)
        series = {'u.txt': lines('u1', 'u2', 'u3', 'u4 up', 'u5 fork', 'u6 up', 'u7 up', *U0[7:]),
                  '.github/fork-ci-tests.txt': lines('t1', 't2', 'tM', 't3')}
        if self.attrs:
            series['.github/.gitattributes'] = UNION_ATTRS
        self.new_main = self.commit(series, 'fork series F1 (rebased)', parent=u1)
        env = {'GIT_COMMITTER_DATE': tag_date} if tag_date else None
        self.g('tag', '-a', '-m', 'old series', tag, self.old_main, env=env)
        self.g('push', '-q', '-f', 'origin', f'{self.new_main}:refs/heads/main', f'refs/tags/{tag}')

    def branch(self, name):
        return self.og('rev-parse', f'refs/heads/{name}')

    def show(self, rev, path):
        return self.og('show', f'{rev}:{path}')


class Base(unittest.TestCase):
    attrs = True

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='catch-up-test-')
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for k, v in {'GIT_AUTHOR_NAME': 'test', 'GIT_AUTHOR_EMAIL': 'test@example.invalid',
                     'GIT_COMMITTER_NAME': 'test', 'GIT_COMMITTER_EMAIL': 'test@example.invalid',
                     'GIT_CONFIG_NOSYSTEM': '1', 'HOME': self.tmp}.items():
            old = os.environ.get(k)
            os.environ[k] = v
            self.addCleanup(lambda k=k, old=old: os.environ.pop(k) if old is None else os.environ.__setitem__(k, old))
        self.gh_dir = os.path.join(self.tmp, 'gh')
        os.makedirs(self.gh_dir)
        os.environ['FAKE_GH_DIR'] = self.gh_dir
        fake = os.path.join(self.tmp, 'fake_gh.py')
        with open(fake, 'w') as f:
            f.write(FAKE_GH)
        self.repo = Repo(self.tmp, attrs=self.attrs)
        self.repo.build()
        self.state = os.path.join(self.tmp, 'state')
        self.queue = os.path.join(self.tmp, 'queue')
        os.makedirs(self.state)
        os.makedirs(os.path.join(self.queue, 'started'))
        self.cfg_path = os.path.join(self.tmp, 'config.json')
        with open(self.cfg_path, 'w') as f:
            json.dump({'stateDir': self.state, 'queueDir': self.queue, 'repo': 'o/r',
                       'log': os.path.join(self.tmp, 'filler.log'), 'gh': [sys.executable, '-I', fake],
                       'catchUp': {'origin': self.repo.origin, 'writer': {'priority': 7, 'machines': ['main']}}},
                      f)
        self.mergeable = {1: 'CONFLICTING', 2: 'CONFLICTING'}
        self.extra = []

    def list_prs(self, heads=None):
        if heads is None:   # GitHub moves refs/pull/<n>/head with the branch
            heads = {n: self.repo.branch(f'pr{n}') for n in self.mergeable}
            for n, h in heads.items():
                self.repo.og('update-ref', f'refs/pull/{n}/head', h)
        rows = [{'number': n, 'headRefName': f'pr{n}', 'headRefOid': heads[n], 'mergeable': m, 'isDraft': False,
                 'labels': [], 'isCrossRepository': False, 'url': f'https://example.invalid/pull/{n}'}
                for n, m in self.mergeable.items()] + self.extra
        with open(os.path.join(self.gh_dir, 'prs.json'), 'w') as f:
            json.dump(rows, f)

    def run_tool(self, now=None, only_pr=None, tool_cls=None, heads=None):
        self.list_prs(heads)
        cfg, c = cu.load_config(self.cfg_path)
        out = []
        tool = (tool_cls or cu.Tool)(cfg, c, now=now, out=out)
        tool.run(only_pr=only_pr)
        return out

    def jsonl(self, name):
        p = os.path.join(self.gh_dir, name)
        if not os.path.exists(p):
            return []
        with open(p) as f:
            return [json.loads(x) for x in f]

    def calls(self):
        return self.jsonl('calls.jsonl')

    def comments(self):
        return self.jsonl('comments.jsonl')

    def items(self):
        return sorted(f for f in os.listdir(self.queue) if f.endswith('.json'))

    def read_state(self):
        with open(os.path.join(self.state, 'catch-up.json')) as f:
            return json.load(f)


class CatchUp(Base):
    def test_plain_merge_shows_the_old_series_as_conflicts(self):
        """Why the tool exists: GitHub's merge base for a stale PR is the old upstream point."""
        self.repo.catch_up()
        r = subprocess.run(['git', '--git-dir', self.repo.origin, 'merge-tree', '--write-tree', '--name-only',
                            'refs/heads/main', 'refs/heads/pr1'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn('u.txt', r.stdout)

    def test_stale_pr_is_replayed_onto_main_and_pushed(self):
        self.repo.catch_up()
        out = self.run_tool()
        new = self.repo.branch('pr1')
        self.assertNotEqual(new, self.repo.pr_heads[1], out)
        parents = self.repo.og('rev-list', '--parents', '-n', '1', new).split()[1:]
        self.assertEqual(parents, [self.repo.pr_heads[1], self.repo.new_main])
        self.assertEqual(self.repo.show(new, 'u.txt'), self.repo.show(self.repo.new_main, 'u.txt'))
        self.assertEqual(self.repo.show(new, 'app.txt').splitlines()[1], 'a2 by A')
        self.assertEqual(self.repo.show(new, '.github/fork-ci-tests.txt').splitlines(), ['t1', 't2', 'tM', 'tA', 't3'])
        self.assertEqual([c['pr'] for c in self.comments()], ['1'])
        self.assertTrue(self.comments()[0]['body'].startswith('## Rebase'))
        st = self.read_state()
        self.assertEqual(st['prs']['1']['result'], 'pushed')
        self.assertEqual(st['tags'][TAG]['state'], 'done')

    def test_real_conflict_queues_one_writer_with_the_files(self):
        self.repo.catch_up()
        self.run_tool()
        self.assertEqual(self.repo.branch('pr2'), self.repo.pr_heads[2])
        item_id = f'rebase-2-{self.repo.pr_heads[2][:7]}'
        self.assertEqual(self.items(), [f'{item_id}.json'])
        with open(os.path.join(self.queue, f'{item_id}.json')) as f:
            item = json.load(f)
        self.assertEqual((item['id'], item['kind'], item['priority'], item['machines']),
                         (item_id, 'writer', 7, ['main']))
        with open(item['brief']) as f:
            brief = f.read()
        self.assertIn('- u.txt\n', brief)
        self.assertIn(f'--merge-base={self.repo.old_main}', brief)
        self.assertNotIn('fork-ci-tests', brief)

    def test_runs_again_does_nothing_and_asks_github_nothing(self):
        self.repo.catch_up()
        self.run_tool()
        before = (self.repo.branch('pr1'), self.items(), len(self.comments()), len(self.calls()))
        out = self.run_tool()
        self.assertEqual((self.repo.branch('pr1'), self.items(), len(self.comments()), len(self.calls())), before)
        self.assertEqual(out, [])

    def test_stops_after_push_before_state_then_records_and_comments(self):
        self.repo.catch_up()

        class Killed(cu.Tool):
            def record(self, st, n, rec, msg):
                if rec['result'] == 'pushed':
                    raise Crash()
                return super().record(st, n, rec, msg)
        with self.assertRaises(Crash):
            self.run_tool(tool_cls=Killed)
        pushed = self.repo.branch('pr1')
        self.assertNotEqual(pushed, self.repo.pr_heads[1])
        self.assertEqual(self.comments(), [])
        # GitHub has not recomputed yet: still CONFLICTING, on the new head.
        out = self.run_tool()
        self.assertEqual(self.repo.branch('pr1'), pushed, out)
        self.assertEqual([c['pr'] for c in self.comments()], ['1'])
        self.assertEqual(self.read_state()['prs']['1']['head'], pushed)
        self.run_tool()
        self.assertEqual(len(self.comments()), 1)

    def test_stops_after_queue_item_before_state(self):
        self.repo.catch_up()

        class Killed(cu.Tool):
            def record(self, st, n, rec, msg):
                if rec['result'] == 'queued':
                    raise Crash()
                return super().record(st, n, rec, msg)
        with self.assertRaises(Crash):
            self.run_tool(tool_cls=Killed)
        item = os.path.join(self.queue, self.items()[0])
        with open(item) as f:
            first = f.read()
        self.run_tool()
        self.assertEqual(len(self.items()), 1)
        with open(item) as f:
            self.assertEqual(f.read(), first)
        self.assertEqual(self.read_state()['prs']['2']['result'], 'queued')

    def test_started_item_is_not_queued_again(self):
        self.repo.catch_up()
        item_id = f'rebase-2-{self.repo.pr_heads[2][:7]}'
        with open(os.path.join(self.queue, 'started', f'{item_id}.json'), 'w') as f:
            json.dump({'id': item_id}, f)
        self.run_tool()
        self.assertEqual(self.items(), [])
        self.assertEqual(self.read_state()['prs']['2']['item'], item_id)

    def test_comment_failure_is_retried_once(self):
        self.repo.catch_up()
        open(os.path.join(self.gh_dir, 'comment-fails'), 'w').close()
        self.run_tool()
        self.assertEqual(self.comments(), [])
        self.assertIs(self.read_state()['prs']['1']['commented'], False)
        self.run_tool()
        self.run_tool()
        self.assertEqual([c['pr'] for c in self.comments()], ['1'])

    def test_head_moved_before_push_is_not_recorded(self):
        self.repo.catch_up()
        moved = self.repo.commit({'app.txt': lines('a1', 'a2 by A', 'a3 later', *APP[3:])}, 'A later',
                                 parent=self.repo.pr_heads[1])
        self.repo.g('push', '-q', 'origin', f'{moved}:refs/heads/pr1')   # the branch moved; refs/pull not yet
        out = self.run_tool(heads={1: self.repo.pr_heads[1], 2: self.repo.pr_heads[2]})
        self.assertEqual(self.repo.branch('pr1'), moved)
        self.assertNotIn('1', self.read_state()['prs'])
        self.assertTrue(any('push refused' in line for line in out), out)
        self.repo.push_pr(1, moved)
        # The catch-up is done (nothing was UNKNOWN), so --pr takes the moved head.
        self.run_tool(only_pr=1)
        new = self.repo.branch('pr1')
        self.assertEqual(self.repo.og('rev-list', '--parents', '-n', '1', new).split()[1:],
                         [moved, self.repo.new_main])

    def test_unknown_keeps_the_catch_up_pending_until_pending_hours(self):
        self.repo.catch_up()
        self.mergeable[1] = 'UNKNOWN'
        self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.mergeable[1] = 'CONFLICTING'
        self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_unknown_for_good_ends_after_pending_hours(self):
        self.repo.catch_up()
        self.mergeable[1] = 'UNKNOWN'
        self.run_tool()
        out = self.run_tool(now=datetime.datetime.now(UTC) + datetime.timedelta(hours=7))
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')
        self.assertTrue(any('still unknown' in line for line in out), out)

    def test_left_alone_drafts_labels_other_repos_mergeable(self):
        self.repo.catch_up()
        self.mergeable = {1: 'MERGEABLE'}
        h = self.repo.pr_heads[2]
        base = {'headRefOid': h, 'mergeable': 'CONFLICTING', 'labels': [], 'isCrossRepository': False,
                'isDraft': False, 'url': ''}
        self.extra = [{**base, 'number': 2, 'headRefName': 'pr2', 'isDraft': True},
                      {**base, 'number': 3, 'headRefName': 'pr2', 'labels': [{'name': 'do-not-touch'}]},
                      {**base, 'number': 4, 'headRefName': 'pr2', 'isCrossRepository': True}]
        self.run_tool()
        self.assertEqual((self.repo.branch('pr1'), self.repo.branch('pr2')), (self.repo.pr_heads[1], h))
        self.assertEqual(self.items(), [])
        self.assertEqual(self.read_state()['prs'], {})

    def test_first_run_notes_an_old_catch_up_and_acts_on_a_new_one(self):
        self.repo.catch_up(tag_date='2026-01-01T00:00:00Z')
        out = self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'old', out)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.repo.g('tag', '-a', '-m', 'next', 'fork-follow/pre-v10-old', self.repo.new_main)
        self.repo.g('push', '-q', 'origin', 'refs/tags/fork-follow/pre-v10-old')
        self.run_tool()
        self.assertEqual(self.read_state()['tags']['fork-follow/pre-v10-old']['state'], 'done')
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_tag_deleted_on_origin_leaves_the_state(self):
        self.repo.catch_up()
        self.run_tool()
        self.repo.og('tag', '-d', TAG)
        self.run_tool()
        self.assertNotIn(TAG, self.read_state()['tags'])

    def test_broken_state_is_refused_and_kept(self):
        self.repo.catch_up()
        path = os.path.join(self.state, 'catch-up.json')
        with open(path, 'w') as f:
            f.write('[]')
        with self.assertRaises(cu.Refused):
            self.run_tool()
        with open(path) as f:
            self.assertEqual(f.read(), '[]')
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertEqual(self.calls(), [])
        self.assertEqual(cu.main(['--config', self.cfg_path]), 1)

    def test_unreadable_clone_is_moved_aside(self):
        self.repo.catch_up()
        clone = os.path.join(self.state, 'catch-up.git')
        os.makedirs(clone)
        with open(os.path.join(clone, 'junk'), 'w') as f:
            f.write('x')
        self.run_tool()
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertTrue(any(x.startswith('catch-up.git.broken-') for x in os.listdir(self.state)))

    def test_pr_mode_resolves_an_ordinary_list_conflict(self):
        """No catch-up: a PR on new main and main both add a test at the same spot. GitHub calls it CONFLICTING;
        merge=union makes it clean."""
        self.repo.catch_up()
        self.run_tool()
        mine = self.repo.commit({'.github/fork-ci-tests.txt': lines('t1', 't2', 'tM', 'tP', 't3')}, 'P',
                                parent=self.repo.new_main)
        main2 = self.repo.commit({'.github/fork-ci-tests.txt': lines('t1', 't2', 'tM', 'tQ', 't3')}, 'Q',
                                 parent=self.repo.new_main)
        self.repo.g('push', '-q', 'origin', f'{main2}:refs/heads/main')
        self.repo.push_pr(5, mine, 'pr5')
        self.mergeable = {5: 'CONFLICTING'}
        self.run_tool()
        self.assertEqual(self.repo.branch('pr5'), mine)    # no pending catch-up: not looked at
        self.run_tool(only_pr=5)
        new = self.repo.branch('pr5')
        self.assertEqual(self.repo.show(new, '.github/fork-ci-tests.txt').splitlines(),
                         ['t1', 't2', 'tM', 'tQ', 'tP', 't3'])

    def test_no_catch_up_block_is_off(self):
        with open(self.cfg_path) as f:
            cfg = json.load(f)
        del cfg['catchUp']
        with open(self.cfg_path, 'w') as f:
            json.dump(cfg, f)
        self.assertEqual(cu.main(['--config', self.cfg_path]), 0)
        self.assertFalse(os.path.exists(os.path.join(self.state, 'catch-up.json')))


class WithoutAttributes(Base):
    attrs = False

    def test_without_union_the_list_conflict_needs_a_writer(self):
        self.repo.catch_up()
        self.run_tool()
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertEqual(self.read_state()['prs']['1']['files'], ['.github/fork-ci-tests.txt'])


if __name__ == '__main__':
    unittest.main()
