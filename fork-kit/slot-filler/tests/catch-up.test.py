"""catch-up-rebase: a PR made stale by a fork-follow catch-up is replayed onto main and pushed; one that really
conflicts gets one rebase writer item; main's .github/.gitattributes (merge=union on fork-ci-tests.txt) is
honoured by the replay; a PR another writer works on is left alone; a PR whose fork point no tag covers, or
whose own commits are old-series ones, is never pushed; and the state question (runs again, stops half-way,
meets old, empty or broken state).
Real git repositories in a temp folder; GitHub is a fake `gh` (a PR list file and a comment log). No network.

  python3 -I -B fork-kit/slot-filler/tests/catch-up.test.py
"""
import datetime, fcntl, importlib.machinery, importlib.util, json, os, shutil, subprocess, sys, tempfile
import contextlib, io, types, unittest
from unittest import mock

THIS = os.path.abspath(__file__)
KIT = os.path.dirname(os.path.dirname(THIS))
BIN = os.environ.get('CATCH_UP_BIN') or os.path.join(KIT, 'bin', 'catch-up-rebase')
# The line .github/.gitattributes carries (its own check: .github/scripts/fork-gitattributes.test.py).
UNION_ATTRS = 'fork-ci-tests.txt merge=union\n'
UTC = datetime.timezone.utc
# The run cap these tests use: one hosted job a fake run, a push taken as 5 (the defaults: README.md, Run cap)
CAP = {'maxHostedJobsPer10Minutes': 20, 'maxHostedJobsPerHour': 100, 'hostedJobsPerWriter': 5}
TAG = 'fork-follow/pre-v9-old'

FAKE_GH = r'''
import json, os, sys, urllib.parse
d = os.environ["FAKE_GH_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "calls.jsonl"), "a") as f:
    f.write(json.dumps(args) + "\n")
if args[:2] == ["pr", "list"]:
    print(open(os.path.join(d, "prs.json")).read())
elif args[:2] == ["pr", "view"]:
    p = os.path.join(d, "comments.jsonl")
    rows = [json.loads(x) for x in open(p)] if os.path.exists(p) else []
    print(json.dumps({"comments": [{"body": r["body"]} for r in rows if r["pr"] == args[2]]}))
elif args[:1] == ["api"] and "/actions/runs" in args[1]:
    # the run cap's count (common/hosted_jobs.py): runs.json holds created times, one hosted job each
    if os.path.exists(os.path.join(d, "runs-down")):
        sys.stderr.write("HTTP 502\n")
        sys.exit(1)
    import zlib
    p = os.path.join(d, "runs.json")
    ids = {zlib.crc32(f"{n} {t}".encode()): t for n, t in enumerate(json.load(open(p)) if os.path.exists(p) else [])}
    path, query = args[1].split("?", 1)
    q = urllib.parse.parse_qs(query)
    if path.endswith("/jobs"):
        print(json.dumps({"total_count": 1, "jobs": [{"status": "completed", "conclusion": "success",
                                                      "runner_group_name": "GitHub Actions",
                                                      "started_at": ids[int(path.split("/")[-2])]}]}))
    else:
        since, size, page = q["created"][0].removeprefix(">="), int(q["per_page"][0]), int(q["page"][0])
        rows = [{"id": n, "created_at": t, "status": "completed", "run_attempt": 1} for n, t in ids.items() if t >= since]
        print(json.dumps({"total_count": len(rows), "workflow_runs": rows[(page - 1) * size:page * size]}))
elif args[:2] == ["pr", "comment"]:
    fail = os.path.join(d, "comment-fails")   # holds how many posts fail (empty: one)
    if os.path.exists(fail):
        left = int(open(fail).read() or 1) - 1
        if left > 0:
            open(fail, "w").write(str(left))
        else:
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
cu.hosted_jobs.COUNT_TTL_S = 0     # every run counts again here (common/tests/hosted_jobs.test.py tests the cache)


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

    def catch_up_again(self, tag='fork-follow/pre-v10-old'):
        """A second catch-up: upstream U2 (on U1), main rewritten onto it, today's main tagged as an old series."""
        u2 = self.commit({'up2.txt': 'upstream 2\n'}, 'upstream U2', parent=self.og('rev-parse', f'{self.new_main}^'))
        paths = ['u.txt', '.github/fork-ci-tests.txt'] + (['.github/.gitattributes'] if self.attrs else [])
        self.main2 = self.commit({p: self.show(self.new_main, p) + '\n' for p in paths}, 'series rebased again',
                                 parent=u2)
        self.g('tag', '-a', '-m', 'old series 2', tag, self.new_main)
        self.g('push', '-q', '-f', 'origin', f'{self.main2}:refs/heads/main', f'refs/tags/{tag}')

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
                       'runCap': CAP,
                       'catchUp': {'origin': self.repo.origin,     # its writers report to their own thread
                                   'writer': {'priority': 7, 'machines': ['main'],
                                              'parentThreadId': 'thread-reviews'}}},
                      f)
        self.mergeable = {1: 'CONFLICTING', 2: 'CONFLICTING'}
        self.drafts = set()
        self.extra = []
        self.live = {}   # parentThreadId -> live taskIds (None: T3 cannot be asked)
        self.children = {}  # parentThreadId -> [child dicts] (optional: overrides live_children when set)
        self.notes = []  # (text, requestId) of each note to the writers' parent thread

    def list_prs(self, heads=None):
        if heads is None:   # GitHub moves refs/pull/<n>/head with the branch
            heads = {n: self.repo.branch(f'pr{n}') for n in self.mergeable}
            for n, h in heads.items():
                self.repo.og('update-ref', f'refs/pull/{n}/head', h)
        rows = [{'number': n, 'headRefName': f'pr{n}', 'headRefOid': heads[n], 'mergeable': m,
                 'isDraft': n in self.drafts, 'labels': [], 'isCrossRepository': False, 'url': f'https://example.invalid/pull/{n}'}
                for n, m in self.mergeable.items()] + self.extra
        with open(os.path.join(self.gh_dir, 'prs.json'), 'w') as f:
            json.dump(rows, f)

    def run_tool(self, now=None, only_pr=None, tool_cls=None, heads=None, dry=False):
        self.list_prs(heads)
        cfg, c = cu.load_config(self.cfg_path)
        out = []
        test = self

        class Live(tool_cls or cu.Tool):
            def live_children(self, parent):
                if parent in test.children:
                    rows = test.children[parent]
                    if rows is None:
                        return None
                    return {c.get('taskId') for c in rows
                            if c.get('live', c.get('status') not in ('completed', 'failed', 'cancelled', 'interrupted'))}
                return test.live.get(parent)

            def children_by_task(self, parent):
                if parent in test.children:
                    rows = test.children[parent]
                    return None if rows is None else {c['taskId']: c for c in rows if c.get('taskId')}
                live = test.live.get(parent)
                return None if live is None else {t: {'taskId': t, 'status': 'running', 'live': True} for t in live}

            def notify(self, text, request_id):
                test.notes.append((text, request_id))
                return True
        tool = Live(cfg, c, now=now, out=out, dry=dry)
        with mock.patch('builtins.print') if dry else contextlib.nullcontext():   # a dry run logs to stdout
            self.code = tool.run(only_pr=only_pr)
        return out

    def branch_refs(self):
        """The clone's refs/pr-branch/* (the stale pull ref fallback's branch reads)."""
        return subprocess.run(['git', '--git-dir', os.path.join(self.state, 'catch-up.git'), 'for-each-ref',
                               '--format=%(refname)', 'refs/pr-branch/'],
                              capture_output=True, text=True, check=True).stdout.split()

    def set_cu(self, **kw):
        """Changes the config's catchUp block."""
        with open(self.cfg_path) as f:
            cfg = json.load(f)
        cfg['catchUp'].update(kw)
        with open(self.cfg_path, 'w') as f:
            json.dump(cfg, f)

    def put(self, name, item, started=False):
        with open(os.path.join(self.queue, 'started' if started else '', f'{name}.json'), 'w') as f:
            json.dump(item, f)

    def item_id(self, n, head):
        """Our item id: one per PR head and main (`rebase-<n>-<head7>-<main7>`)."""
        return f'rebase-{n}-{head[:7]}-{self.repo.branch("main")[:7]}'

    def ours(self, n):
        return [i for i in self.items() if i.startswith(f'rebase-{n}-')]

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

    def held_lock(self, name, before_release):
        """Holds `<stateDir>/<name>` as another process would; a run that logs that it waits for it gets it once
        before_release() has looked at what the run did while it was held."""
        lock = open(os.path.join(self.state, name), 'w')
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        seen = cu.Tool.log

        def log(tool, msg):
            seen(tool, msg)
            if ' waits for ' in msg and not lock.closed:
                before_release()
                lock.close()
        hook = mock.patch.object(cu.Tool, 'log', log)
        hook.start()
        self.addCleanup(hook.stop)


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
        # ONE commit on main, not a merge: main was rewritten, so a merge would list the old series in the PR.
        parents = self.repo.og('rev-list', '--parents', '-n', '1', new).split()[1:]
        self.assertEqual(parents, [self.repo.new_main])
        self.assertEqual(self.repo.og('log', '-1', '--format=%s', new), 'A')
        self.assertEqual(self.repo.show(new, 'u.txt'), self.repo.show(self.repo.new_main, 'u.txt'))
        self.assertEqual(self.repo.show(new, 'app.txt').splitlines()[1], 'a2 by A')
        self.assertEqual(self.repo.show(new, '.github/fork-ci-tests.txt').splitlines(), ['t1', 't2', 'tM', 'tA', 't3'])
        self.assertEqual([c['pr'] for c in self.comments()], ['1'])
        self.assertTrue(self.comments()[0]['body'].startswith('## Rebase'))
        st = self.read_state()
        self.assertEqual(st['prs']['1']['result'], 'pushed')
        self.assertEqual(st['tags'][TAG]['state'], 'done')

    # --- the run cap (#1858): a catch-up pushes most open PRs at once, and each push starts CI runs ---
    def stale(self, *numbers):
        """A catch-up with PR 1 and these PRs, all stale and all clean to replay (PR 2 really conflicts: left out)."""
        self.repo.catch_up()
        for n in numbers:
            self.repo.push_pr(n, self.repo.commit({f'f{n}.txt': f'by {n}\n'}, f'P{n}', parent=self.repo.old_main))
        self.mergeable = {n: 'CONFLICTING' for n in (1, *numbers)}
        self.heads = {n: self.repo.branch(f'pr{n}') for n in self.mergeable}
        self.t0 = datetime.datetime.now(UTC).replace(microsecond=0)

    def pushed(self):
        return [n for n, head in self.heads.items() if self.repo.branch(f'pr{n}') != head]

    def runs(self, at, *minutes_ago):
        """What GitHub's runs list holds: one run created this many minutes before `at` each; None: it is down."""
        down = os.path.join(self.gh_dir, 'runs-down')
        if minutes_ago == (None,):
            open(down, 'w').close()
            return
        if os.path.exists(down):
            os.remove(down)
        with open(os.path.join(self.gh_dir, 'runs.json'), 'w') as f:
            json.dump([cu.iso(at - datetime.timedelta(minutes=m)) for m in minutes_ago], f)

    def set_cap(self, cap):
        with open(self.cfg_path) as f:
            cfg = json.load(f)
        with open(self.cfg_path, 'w') as f:
            json.dump({**cfg, 'runCap': {**CAP, **cap} if isinstance(cap, dict) else cap}, f)

    def after(self, minutes):
        return self.t0 + datetime.timedelta(minutes=minutes)

    def status(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cu.main(['--config', self.cfg_path, '--status']), 0)
        return out.getvalue()

    def test_the_run_cap_holds_pushes_while_the_repository_started_enough_runs(self):
        for runs, cap, pushed, why in (
                ([], None, [1, 3, 4, 5], '2 PR(s) held by the run cap (0 hosted jobs in the last 10 minutes, at most 20; 0 in '
                 'the last hour, at most 100; plus 4 push(es) of this run, 5 jobs each): #6 #7, the oldest for 0 '
                 'minutes (after 30 one goes anyway)'),
                ([1] * 14 + [30] * 60, None, [1, 3], '(14 hosted jobs in the last 10 minutes, at most 20; 74 in the last hour'),
                ([9] * 20, None, [], '(20 hosted jobs in the last 10 minutes, at most 20; 20 in the last hour'),
                ([30] * 100 + [61] * 9, None, [], '(0 hosted jobs in the last 10 minutes, at most 20; 100 in the last hour'),
                ([1] * 20, {'maxHostedJobsPer10Minutes': 50}, [1, 3, 4, 5, 6, 7], None)):
            with self.subTest(runs=len(runs), cap=cap):
                self.setUp()
                self.stale(3, 4, 5, 6, 7)
                self.runs(self.t0, *runs)
                if cap:
                    self.set_cap(cap)
                out = self.run_tool(now=self.t0)
                self.assertEqual(self.pushed(), pushed, out)
                self.assertEqual(len([c for c in self.calls() if c[0] == 'api' and c[1].endswith('&page=1')
                                      and '/jobs?' not in c[1]]), 1)   # one count a run
                st = self.read_state()
                self.assertEqual(sorted(st['held']), [str(n) for n in self.heads if n not in pushed])
                self.assertEqual(st['tags'][TAG]['state'], 'pending' if why else 'done')
                held = [line for line in out if 'held by the run cap' in line]
                self.assertEqual(len(held), 1 if why else 0, out)
                self.assertIn(why or 'held: none', self.status())
                if why:
                    self.assertIn(why, held[0])

    def test_a_pr_held_too_long_goes_anyway_one_a_run_the_oldest_first(self):
        for runs, why in (([1] * 20, ' hosted jobs in the last 10 minutes, at most 20'),
                          ([None], '(its hosted jobs could not be counted: runs of o/r: gh api repos/o/r/actions/runs?')):
            with self.subTest(runs=len(runs)):
                self.setUp()
                self.stale(3, 4)
                self.mergeable[1] = 'UNKNOWN'              # PR 1 is first held 5 minutes after the others
                for minutes, pushed in ((0, []), (5, []), (29, []), (30, [3]), (35, [3, 4]), (40, [1, 3, 4])):
                    self.runs(self.after(minutes), *runs)
                    out = self.run_tool(now=self.after(minutes))
                    self.assertEqual(self.pushed(), pushed, (minutes, out))
                    self.mergeable = {n: 'CONFLICTING' for n in self.heads if n not in pushed}
                    over = [line for line in out if 'goes although the run cap is reached' in line]
                    self.assertEqual(len(over), 1 if pushed else 0, out)
                    self.assertIn(why, '\n'.join(out))
                    if minutes == 29:
                        self.assertIn('the oldest for 29 minutes (after 30 one goes anyway)', self.status())
                        self.assertIn(why, self.status())
                st = self.read_state()
                self.assertEqual((st['tags'][TAG]['state'], st['held'], 'runCap' in st), ('done', {}, False))

    def test_the_pr_held_longest_goes_first_when_room_opens(self):
        self.stale(3)
        self.mergeable[1] = 'UNKNOWN'
        self.runs(self.t0, *[1] * 20)
        self.run_tool(now=self.t0)                         # only PR 3 is held
        self.mergeable[1] = 'CONFLICTING'
        self.runs(self.after(11), *[1] * 15)               # room for one push (the first 20 left the 10 minutes)
        self.run_tool(now=self.after(11))
        self.assertEqual(self.pushed(), [3])

    def test_a_push_past_the_cap_that_origin_refuses_leaves_the_turn_to_the_next_pr(self):
        self.stale(3)
        self.runs(self.t0, *[1] * 20)
        self.run_tool(now=self.t0)
        hook = os.path.join(self.repo.origin, 'hooks', 'update')
        os.makedirs(os.path.dirname(hook), exist_ok=True)
        with open(hook, 'w') as f:
            f.write('#!/bin/sh\n[ "$1" != refs/heads/pr1 ]\n')
        os.chmod(hook, 0o755)
        self.runs(self.after(30), *[1] * 20)
        out = self.run_tool(now=self.after(30))
        self.assertIn('#1: push refused', '\n'.join(out))
        self.assertEqual(self.pushed(), [3], out)

    def test_pr_mode_skips_the_run_cap(self):
        self.stale(3)
        self.runs(self.t0, None)
        self.run_tool(now=self.t0)                         # the timer holds both
        self.assertEqual(sorted(self.read_state()['held']), ['1', '3'])
        calls = len(self.calls())
        out = self.run_tool(now=self.after(1), only_pr=1)
        self.assertEqual((self.code, self.pushed()), (0, [1]), out)
        self.assertIn('#1: --pr: its push does not ask the run cap', '\n'.join(out))
        self.assertFalse([c for c in self.calls()[calls:] if c[0] == 'api'])
        self.assertEqual(sorted(self.read_state()['held']), ['3'])
        self.mergeable = {3: 'UNKNOWN'}                    # exit 3 says why, to the caller too
        self.list_prs()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cu.main(['--config', self.cfg_path, '--pr', '3']), cu.SKIPPED)
        self.assertIn('catch-up-rebase: #3: GitHub calls it UNKNOWN', err.getvalue())

    def test_a_held_pr_outlives_pending_hours_and_odd_hold_times_start_now(self):
        self.stale()
        self.runs(self.t0, None)
        self.run_tool(now=self.t0)
        path = os.path.join(self.state, 'catch-up.json')
        late = self.after(7 * 60)
        for held in ({'1': {'since': 'x'}}, {'1': 5}, [], {'1': {'since': cu.iso(late + datetime.timedelta(days=1))}}):
            with self.subTest(held=held):
                st = {**self.read_state(), 'held': held}
                with open(path, 'w') as f:
                    json.dump(st, f)
                self.run_tool(now=late)                    # past pendingHours (6): still pending, not dropped
                st = self.read_state()
                self.assertEqual((self.pushed(), st['tags'][TAG]['state']), ([], 'pending'))
                self.assertEqual(st['held'], {'1': {'since': cu.iso(late)}})
        self.mergeable = {1: 'UNKNOWN'}                    # not held in this run, but the cap delayed it
        self.run_tool(now=late)
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')
        self.run_tool(now=late + datetime.timedelta(hours=7))
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')   # an UNKNOWN PR ends as before
        self.run_tool(now=late + datetime.timedelta(hours=8))
        self.assertNotIn('held', self.read_state())

    def test_a_bad_run_cap_is_refused(self):
        for bad in (5, {'maxHostedJobsPerHour': 0}, {'maxHostedJobsPer10Minutes': 5001}, {'hostedJobsPerWriter': 501},
                    {'maxHostedJobsPerHour': '40'}, {'perHour': 40},
                    {'maxHoldMinutes': 0}, {'maxHoldMinutes': 1441}, {'maxHoldMinutes': True}):
            self.set_cap(bad)
            with self.subTest(bad=bad), self.assertRaises(cu.Refused):
                cu.load_config(self.cfg_path)

    def test_real_conflict_queues_one_writer_with_the_files(self):
        self.repo.catch_up()
        self.run_tool()
        self.assertEqual(self.repo.branch('pr2'), self.repo.pr_heads[2])
        item_id = self.item_id(2, self.repo.pr_heads[2])
        self.assertEqual(self.items(), [f'{item_id}.json'])
        with open(os.path.join(self.queue, f'{item_id}.json')) as f:
            item = json.load(f)
        self.assertEqual(item['ownerChoices']['type'], 'none')
        self.assertEqual((item['id'], item['kind'], item['priority'], item['machines'], item['parentThreadId'],
                          item['pr'], item['head']),
                         (item_id, 'writer', 7, ['main'], 'thread-reviews', 2, self.repo.pr_heads[2]))
        with open(item['brief']) as f:
            brief = f.read()
        with self.subTest('linear-old-series-pr2'):
            self.assertIn('- u.txt\n', brief)
            self.assertIn(f'--merge-base={self.repo.old_main}', brief)
            self.assertNotIn('fork-ci-tests', brief)
            # Always replay onto origin/main with a count check, lease, and range-diff; never a merge of main.
            self.assertIn('Do NOT merge main into the branch', brief)
            self.assertIn(f'cherry-pick {self.repo.old_main}..{self.repo.pr_heads[2]}', brief)
            self.assertIn('CHERRY_PICK_HEAD', brief)
            self.assertIn('git diff --cached --check', brief)
            self.assertIn('test "$(git rev-list --count origin/main..HEAD)" = 1', brief)
            self.assertIn(f'--force-with-lease=refs/heads/pr2:{self.repo.pr_heads[2]}', brief)
            self.assertIn('If the push is refused because pr2 moved, stop and report', brief)
            self.assertIn(f'git range-diff {self.repo.old_main}..{self.repo.pr_heads[2]} origin/main..HEAD', brief)
            self.assertNotIn('merge --no-ff', brief)
            self.assertNotIn('Merge main into', brief)
            self.assertNotIn('plain fast-forward', brief)
            self.assertIn('- B\n', brief)   # its own commit, for the message

        # Ordinary multi-commit linear conflict on current main (no old series carried): exact count + both subjects.
        p6a = self.repo.commit({'app.txt': lines('a1', 'a2 pr6', *APP[2:])}, 'P6 part 1', parent=self.repo.new_main)
        mine = self.repo.commit({'u.txt': lines('u1', 'u2', 'u3', 'u4 up', 'u5 pr6', 'u6 up', 'u7 up', *U0[7:])},
                                'P conflict', parent=p6a)
        main2 = self.repo.commit({'u.txt': lines('u1', 'u2', 'u3', 'u4 up', 'u5 main2', 'u6 up', 'u7 up', *U0[7:])},
                                 'M conflict', parent=self.repo.new_main)
        self.repo.g('push', '-q', 'origin', f'{main2}:refs/heads/main')
        self.repo.push_pr(6, mine, 'pr6')
        self.mergeable[6] = 'CONFLICTING'
        self.run_tool(only_pr=6)
        self.assertEqual(self.code, 0)
        item6_id = self.item_id(6, mine)
        with open(os.path.join(self.queue, f'{item6_id}.json')) as f:
            item6 = json.load(f)
        with open(item6['brief']) as f:
            brief6 = f.read()
        with self.subTest('linear-multi-commit-pr6'):
            self.assertIn('- u.txt\n', brief6)
            self.assertIn(f'--merge-base={self.repo.new_main}', brief6)
            self.assertIn('Do NOT merge main into the branch', brief6)
            self.assertIn(f'cherry-pick {self.repo.new_main}..{mine}', brief6)
            self.assertIn('must equal 2 for cherry-pick', brief6)
            self.assertIn('CHERRY_PICK_HEAD', brief6)
            self.assertIn('git diff --cached --check', brief6)
            self.assertIn('test "$(git rev-list --count origin/main..HEAD)" = 1', brief6)
            self.assertIn(f'--force-with-lease=refs/heads/pr6:{mine}', brief6)
            self.assertIn('If the push is refused because pr6 moved, stop and report', brief6)
            self.assertIn(f'git range-diff {self.repo.new_main}..{mine} origin/main..HEAD', brief6)
            self.assertNotIn('merge --no-ff', brief6)
            self.assertNotIn('Merge main into', brief6)
            self.assertNotIn('never rebase', brief6)
            self.assertNotIn('plain fast-forward', brief6)
            self.assertIn('- P6 part 1\n- P conflict\n', brief6)

        # Ordinary PR with a merge commit in base..head: one-commit merge-tree only (no cherry-pick, no raw range-diff).
        p7 = self.repo.commit({'app.txt': lines('a1', 'a2 pr7', *APP[2:])}, 'P7 own', parent=self.repo.new_main)
        resolved7 = self.repo.commit({'app.txt': lines('a1', 'a2 pr7', *APP[2:])}, 'tree7', parent=main2)
        m7 = self.repo.g('commit-tree', f'{resolved7}^{{tree}}', '-p', p7, '-p', main2, '-m', 'Merge main2 into pr7')
        main3 = self.repo.commit({'app.txt': lines('a1', 'a2 main3', *APP[2:])}, 'M3 conflict', parent=main2)
        self.repo.g('push', '-q', 'origin', f'{main3}:refs/heads/main')
        self.repo.push_pr(7, m7, 'pr7')
        self.mergeable[7] = 'CONFLICTING'
        self.run_tool(only_pr=7)
        self.assertEqual(self.code, 0)
        item7_id = self.item_id(7, m7)
        with open(os.path.join(self.queue, f'{item7_id}.json')) as f:
            item7 = json.load(f)
        with open(item7['brief']) as f:
            brief7 = f.read()
        with self.subTest('merge-history-pr7'):
            self.assertIn('- app.txt\n', brief7)
            self.assertIn(f'--merge-base={main2}', brief7)
            self.assertNotIn('cherry-pick', brief7)
            self.assertNotIn('git range-diff', brief7)
            self.assertNotIn(f'{main2}..{m7}', brief7)
            self.assertIn('test "$(git rev-list --count origin/main..HEAD)" = 1', brief7)
            self.assertIn(f'--force-with-lease=refs/heads/pr7:{m7}', brief7)
            self.assertIn(f'git diff --stat {main2} {m7}', brief7)
            self.assertIn('git diff --stat origin/main HEAD', brief7)
            self.assertIn('git diff --cached --check', brief7)
            self.assertIn('- P7 own\n', brief7)

        # Carried old-series PR that merged an older rewritten main: base..head spans old series + merge commit.
        p8 = self.repo.commit({'app.txt': lines('a1', 'a2 pr8', *APP[2:])}, 'P8 old-series own',
                              parent=self.repo.old_main)
        resolved8 = self.repo.commit({'app.txt': lines('a1', 'a2 pr8', *APP[2:])}, 'tree8', parent=self.repo.new_main)
        m8 = self.repo.g('commit-tree', f'{resolved8}^{{tree}}', '-p', p8, '-p', self.repo.new_main, '-m',
                         'Merge new_main into pr8')
        self.repo.push_pr(8, m8, 'pr8')
        self.mergeable[8] = 'CONFLICTING'
        self.run_tool(only_pr=8)
        self.assertEqual(self.code, 0)
        item8_id = self.item_id(8, m8)
        with open(os.path.join(self.queue, f'{item8_id}.json')) as f:
            item8 = json.load(f)
        with open(item8['brief']) as f:
            brief8 = f.read()
        with self.subTest('carried-merge-history-pr8'):
            self.assertIn('- app.txt\n', brief8)
            self.assertIn(f'--merge-base={self.repo.new_main}', brief8)
            self.assertNotIn('cherry-pick', brief8)
            self.assertNotIn('git range-diff', brief8)
            self.assertNotIn(f'{self.repo.new_main}..{m8}', brief8)
            self.assertIn('test "$(git rev-list --count origin/main..HEAD)" = 1', brief8)
            self.assertIn(f'--force-with-lease=refs/heads/pr8:{m8}', brief8)
            self.assertIn(f'git diff --stat {self.repo.new_main} {m8}', brief8)
            self.assertIn('git diff --stat origin/main HEAD', brief8)
            self.assertIn('- P8 old-series own\n', brief8)
            self.assertNotIn('fork series F1', brief8)

    def test_runs_again_does_nothing_and_asks_github_nothing(self):
        self.repo.catch_up()
        self.run_tool()
        before = (self.repo.branch('pr1'), self.items(), len(self.comments()), len(self.calls()))
        out = self.run_tool()
        # Our item for #2 still waits in the queue: the run reads the PR list (to drop it once #2 stops
        # conflicting) and does nothing else.
        self.assertEqual((self.repo.branch('pr1'), self.items(), len(self.comments())), before[:3])
        self.assertEqual([c[:2] for c in self.calls()[before[3]:]], [['pr', 'list']])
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
        item_id = self.item_id(2, self.repo.pr_heads[2])
        with open(os.path.join(self.queue, 'started', f'{item_id}.json'), 'w') as f:
            json.dump({'id': item_id}, f)
        self.run_tool()
        self.assertEqual(self.items(), [])
        self.assertEqual(self.read_state()['prs']['2']['item'], item_id)

    def test_an_item_held_outside_the_focus_is_not_queued_again(self):
        self.repo.catch_up()
        item_id = self.item_id(2, self.repo.pr_heads[2])
        os.makedirs(os.path.join(self.queue, 'held'))
        with open(os.path.join(self.queue, 'held', f'{item_id}.json'), 'w') as f:
            json.dump({'id': item_id}, f)
        self.run_tool()
        self.assertEqual(self.items(), [])

    def test_an_older_item_held_outside_the_focus_is_replaced(self):
        self.repo.catch_up()
        os.makedirs(os.path.join(self.queue, 'held'))
        old = os.path.join(self.queue, 'held', 'rebase-2-0000000-1111111.json')
        with open(old, 'w') as f:
            json.dump({'id': 'rebase-2-0000000-1111111', 'kind': 'writer'}, f)
        self.run_tool()
        self.assertFalse(os.path.exists(old))
        self.assertEqual(len(self.items()), 1)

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
        # Not done: the PR is still to try, so the next ordinary run takes the moved head.
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')
        self.repo.push_pr(1, moved)
        self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')
        new = self.repo.branch('pr1')
        self.assertEqual(self.repo.og('rev-list', '--parents', '-n', '1', new).split()[1:], [self.repo.new_main])

    def test_stale_pull_ref_falls_back_to_the_branch(self):
        """GitHub left refs/pull/1/head on an older commit (#1704): the branch decides. It is tried again only while
        the branch differs from the PR list's head too."""
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        head = r.commit({'app.txt': lines('a1', 'a2 by A', 'a3 later', *APP[3:])}, 'A later', parent=r.pr_heads[1])
        other = r.commit({'app.txt': lines('a1', 'a2 by A', 'a3 other', *APP[3:])}, 'A other', parent=r.pr_heads[1])
        r.g('push', '-q', '-f', 'origin', f'{other}:refs/heads/pr1')   # refs/pull/1/head stays on pr_heads[1]
        out = self.run_tool(heads={1: head})
        self.assertEqual(r.branch('pr1'), other)
        self.assertNotIn('1', self.read_state()['prs'])
        self.assertTrue(any('head moved' in line for line in out), out)
        r.g('push', '-q', '-f', 'origin', f'{head}:refs/heads/pr1')

        def offline(code):
            class Offline(cu.Tool):   # the branch fetch fails; ls-remote exits `code`, not 2 ("no such branch")
                def git(self, *args, **kw):
                    if args[:1] == ('fetch',) and 'refs/heads/pr1:refs/pr-branch/1' in ' '.join(args):
                        if kw.get('check', True):
                            raise RuntimeError('git fetch -q --prune: unable to access origin')
                        return subprocess.CompletedProcess(args, 128, '', 'fatal: unable to access origin')
                    if args[:1] == ('ls-remote',):
                        return subprocess.CompletedProcess(args, code, '', '')
                    return super().git(*args, **kw)
            return Offline
        for code in (0, 128):   # a network error is never read as "branch gone": an error record, tried again
            out = self.run_tool(heads={1: head}, tool_cls=offline(code))
            st = self.read_state()
            self.assertIn('unable to access', (st.get('errors') or {}).get('1', {}).get('error', ''), out)
            self.assertEqual((st['tags'][TAG]['state'], r.branch('pr1')), ('pending', head), out)
        out = self.run_tool(heads={1: head})
        self.assertEqual(r.og('rev-parse', 'refs/pull/1/head'), r.pr_heads[1])
        new = r.branch('pr1')
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', new).split()[1:], [r.new_main], out)
        self.assertEqual(r.show(new, 'app.txt').splitlines()[2], 'a3 later')
        rec = self.read_state()['prs']['1']
        self.assertEqual((rec['result'], rec['head']), ('pushed', head))
        self.assertEqual(self.read_state().get('errors') or {}, {})

    def test_stale_pull_ref_and_branch_gone_is_a_clean_skip(self):
        """The PR's branch is not on GitHub (refs/pull/1/head stale, so its branch is fetched): nothing to push to.
        Not an error record, and not done: tried again next run (a branch renamed since the PR list was read must not
        be missed for good). A deleted branch closes the PR, so the next PR list drops it and the catch-up is done
        then; a run again does nothing. The clone's refs/pr-branch/1 of an earlier run goes (a dry run keeps it)."""
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        head = r.commit({'app.txt': lines('a1', 'a2 by A', 'a3 later', *APP[3:])}, 'A later', parent=r.pr_heads[1])
        r.g('push', '-q', 'origin', ':refs/heads/pr1')   # refs/pull/1/head stays on pr_heads[1]

        class Earlier(cu.Tool):   # an earlier run's branch read left refs/pr-branch/1 in the clone
            def fetch(self, refspecs, **kw):
                if any(x.endswith(':refs/pr-branch/1') for x in refspecs):
                    self.git('update-ref', 'refs/pr-branch/1', r.pr_heads[1])
                return super().fetch(refspecs, **kw)
        out = self.run_tool(heads={1: head}, tool_cls=Earlier, dry=True)
        self.assertTrue(any('branch pr1 is gone' in line for line in out), out)
        self.assertEqual(self.branch_refs(), ['refs/pr-branch/1'], out)   # a dry run deletes no ref
        out = self.run_tool(heads={1: head}, tool_cls=Earlier)
        self.assertEqual(self.code, 0, out)
        self.assertTrue(any('branch pr1 is gone' in line for line in out), out)
        self.assertEqual(self.branch_refs(), [], out)
        st = self.read_state()
        self.assertEqual(st.get('errors') or {}, {}, out)
        self.assertNotIn('1', st['prs'])
        self.assertEqual(st['tags'][TAG]['state'], 'pending', out)
        self.assertEqual((self.items(), self.comments(), self.notes), ([], [], []))
        self.mergeable = {}   # GitHub closed the PR with its branch
        out = self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done', out)
        calls = len(self.calls())
        self.run_tool()
        self.assertEqual(len(self.calls()), calls)

    def test_branch_refs_of_closed_prs_are_pruned(self):
        """The clone's refs/pr-branch/<n> (the stale pull ref fallback) of a PR merged or closed goes on the next run
        that reads the PR list; an open PR's stays (a dry run only says how many would go). A run again, or one with
        none left, changes nothing."""
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        head = r.commit({'app.txt': lines('a1', 'a2 by A', 'a3 later', *APP[3:])}, 'A later', parent=r.pr_heads[1])
        r.g('push', '-q', '-f', 'origin', f'{head}:refs/heads/pr1')   # refs/pull/1/head stays on pr_heads[1]
        self.run_tool(heads={1: head})
        clone = os.path.join(self.state, 'catch-up.git')
        refs = self.branch_refs
        self.assertEqual(refs(), ['refs/pr-branch/1'])
        # From an older run: a PR closed since (7) and an open one (2).
        for n in (2, 7):
            subprocess.run(['git', '--git-dir', clone, 'update-ref', f'refs/pr-branch/{n}', r.new_main], check=True)
        self.mergeable = {2: 'CONFLICTING'}   # 1 merged, 7 closed
        r.catch_up_again()
        out = self.run_tool(dry=True)
        self.assertEqual(refs(), ['refs/pr-branch/1', 'refs/pr-branch/2', 'refs/pr-branch/7'], out)
        self.assertTrue(any('would prune 2 ' in line for line in out), out)
        out = self.run_tool()
        self.assertEqual(refs(), ['refs/pr-branch/2'], out)
        self.mergeable = {}
        r.catch_up_again(tag='fork-follow/pre-v11-old')
        self.run_tool()
        self.assertEqual(refs(), [])
        r.catch_up_again(tag='fork-follow/pre-v12-old')
        self.run_tool()
        self.assertEqual(refs(), [])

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
        self.assertTrue(any('still to try' in line for line in out), out)

    def test_left_alone_drafts_labels_other_repos_mergeable(self):
        self.repo.catch_up()
        self.mergeable = {1: 'MERGEABLE'}
        h = self.repo.pr_heads[2]
        base = {'headRefOid': h, 'mergeable': 'CONFLICTING', 'labels': [], 'isCrossRepository': False,
                'isDraft': False, 'url': ''}
        self.extra = [{**base, 'number': 2, 'headRefName': 'pr2', 'isDraft': True},
                      {**base, 'number': 3, 'headRefName': 'pr2', 'labels': [{'name': 'do-not-touch'}]},
                      {**base, 'number': 4, 'headRefName': 'pr2', 'isCrossRepository': True},
                      {k: v for k, v in {**base, 'number': 6, 'headRefName': 'pr2'}.items()
                       if k != 'isCrossRepository'},                  # field missing: not known to be ours
                      {**base, 'number': 7, 'headRefName': 'main'},   # head is the base branch
                      {**base, 'number': 8, 'headRefName': 'release'}]   # a long-lived branch (config)
        self.set_cu(protectedBranches=['main', 'release'])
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
        # A failing exit says why on stderr too (a unit's alert shows its output, not the filler's log).
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cu.main(['--config', self.cfg_path]), 1)
        self.assertIn('catch-up-rebase: refused: ', err.getvalue())
        err = io.StringIO()
        with mock.patch.object(cu.Tool, 'run', side_effect=RuntimeError('gh pr list: not a list')), \
                contextlib.redirect_stderr(err):
            self.assertEqual(cu.main(['--config', self.cfg_path]), 1)
        self.assertIn('catch-up-rebase: stopped: gh pr list: not a list', err.getvalue())

    def test_fetch_without_network_exits_0_and_writes_only_its_count(self):
        """A short DNS outage on the host: the fetch cannot resolve github.com. The next timer run works, so the
        unit does not fail (no alert): one log line, a state with only the blip count (a `--pr` run is not
        counted), nothing pushed or queued. A refusal (HTTP 403) that git words the same way ("unable to access")
        is still an error."""
        self.repo.catch_up()
        real = cu.run_limited

        def fetch_says(text):
            def run_limited(cmd, timeout, what=None, **kw):
                if 'fetch' in cmd:
                    return subprocess.CompletedProcess(cmd, 128, '', text)
                return real(cmd, timeout, what, **kw)
            return mock.patch.object(cu, 'run_limited', run_limited)
        blip = "fatal: unable to access 'https://github.com/o/r.git/': Could not resolve host: github.com\n"
        err = io.StringIO()
        with fetch_says(blip), contextlib.redirect_stderr(err):
            self.assertEqual(cu.main(['--config', self.cfg_path]), 0)
            self.assertEqual(cu.main(['--config', self.cfg_path, '--pr', '1']), cu.SKIPPED)
        self.assertEqual([x[:43] for x in err.getvalue().splitlines()],   # --pr only: a person reads it
                         ['catch-up-rebase: no network (git fetch -q -'])
        self.assertEqual(list(self.read_state()), ['network'])
        self.assertEqual(self.read_state()['network']['runs'], 1)
        self.assertEqual([x for x in os.listdir(self.queue) if x != 'started'], [])
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        with open(os.path.join(self.tmp, 'filler.log')) as f:
            log = f.read().splitlines()
        self.assertEqual(len(log), 2, log)
        self.assertTrue(all('no network' in x and 'next run tries again' in x for x in log), log)
        with fetch_says("fatal: unable to access 'https://github.com/o/r.git/': The requested URL returned "
                        "error: 403\n"), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cu.main(['--config', self.cfg_path]), 1)
        # A full disk also ends in "early EOF": an error, not a blip.
        with fetch_says('fatal: write error: No space left on device\nfatal: early EOF\n'), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(cu.main(['--config', self.cfg_path]), 1)
        # The network back: the run acts as if the blip never happened (a state of only the count is a first run).
        self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')
        self.assertNotIn('network', self.read_state())
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_network_that_never_clears_is_counted_then_reported(self):
        """A dead proxy: every run's fetch fails with a network error. Runs in a row are counted (an old state
        without the count starts at 1); from the networkRuns-th on, one note to the parent thread and exit 1 with
        the reason on stderr each run, and every run still tries. The first run with the network back drops the
        count."""
        self.set_cu(networkRuns=3)
        self.repo.catch_up()
        self.run_tool()   # an old state, without the count
        self.assertNotIn('network', self.read_state())
        real = cu.run_limited
        tries = []

        def run_limited(cmd, timeout, what=None, **kw):
            if 'fetch' in cmd:
                tries.append(cmd)
                return subprocess.CompletedProcess(cmd, 128, '', "fatal: unable to access 'https://github.com/o/r"
                                                   ".git/': Failed to connect to proxy port 3128: Connection refused")
            return real(cmd, timeout, what, **kw)
        notes = []
        codes, errs = [], []
        with mock.patch.object(cu, 'run_limited', run_limited), \
                mock.patch.object(cu.Tool, 'notify', lambda tool, text, rid: notes.append((text, rid)) or True):
            for _ in range(4):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    codes.append(cu.main(['--config', self.cfg_path]))
                errs.append(err.getvalue())
        self.assertEqual(codes, [0, 0, 1, 1])
        self.assertEqual(len(tries), 4)   # still tried every run
        self.assertEqual(errs[:2], ['', ''])
        self.assertTrue(all('no network for' in e and 'Connection refused' in e for e in errs[2:]), errs)
        self.assertEqual(len(notes), 1, notes)
        self.assertIn('3 runs in a row', notes[0][0])
        net = self.read_state()['network']
        self.assertEqual((net['runs'], net['reported']), (4, True))
        self.run_tool()
        self.assertNotIn('network', self.read_state())

    def test_one_prs_network_error_skips_it_and_the_others_still_run(self):
        """One PR's fetch always ends in "early EOF": that PR is skipped (the catch-up stays pending), the next PR
        is still handled. After networkRuns such runs in a row the PR gets its error entry, reported at once."""
        self.set_cu(networkRuns=2)
        self.repo.catch_up()
        real = cu.run_limited

        def run_limited(cmd, timeout, what=None, **kw):
            if 'fetch' in cmd and any('refs/pull/1/' in str(x) for x in cmd):
                return subprocess.CompletedProcess(cmd, 128, '', 'error: RPC failed; curl 18\nfatal: early EOF\n')
            return real(cmd, timeout, what, **kw)
        with mock.patch.object(cu, 'run_limited', run_limited):
            out = self.run_tool()
            st = self.read_state()
            self.assertEqual((len(self.ours(1)), len(self.ours(2))), (0, 1), out)   # PR 2 still handled
            self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
            self.assertEqual((st['tags'][TAG]['state'], st['network']['runs'], st.get('errors', {})),
                             ('pending', 1, {}))
            self.assertTrue(any('#1: no network' in x and 'skipped this run' in x for x in out), out)
            self.run_tool()
        st = self.read_state()
        self.assertEqual((st['network']['runs'], st['errors']['1']['reported']), (2, True))
        self.assertEqual(len(self.notes), 2, self.notes)   # the network note and PR 1's error note
        posted = [c['body'] for c in self.comments() if 'catch-up-rebase error' in c['body']]
        self.assertEqual(len(posted), 1)
        self.assertIn('catch-up-rebase: 2 runs since ', posted[0])
        self.assertIn('no answer from GitHub', posted[0])

    def test_a_push_cut_off_by_the_network_is_a_blip_and_is_tried_again(self):
        self.repo.catch_up()
        real = cu.run_limited

        def run_limited(cmd, timeout, what=None, **kw):
            if 'push' in cmd:
                return subprocess.CompletedProcess(cmd, 128, '', 'fatal: the remote end hung up: early EOF\n')
            return real(cmd, timeout, what, **kw)
        with mock.patch.object(cu, 'run_limited', run_limited):
            out = self.run_tool()
        self.assertTrue(any('#1: no network' in x for x in out), out)
        self.assertFalse(any('push refused' in x for x in out), out)
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')
        self.run_tool()
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')

    def test_a_blip_past_pending_hours_keeps_the_catch_up_pending_and_the_earlier_error(self):
        """PR 1 has a real error on record (an entry as main wrote it: no `runs`), then blips in merge-base past
        pendingHours: the catch-up stays pending and the error is kept. The networkRuns-th blip in a row reports
        that error, with no made-up count, and the PR is replayed once the network is back."""
        self.set_cu(networkRuns=2)
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        says = ['fatal: bad object']

        class Broken(cu.Tool):
            def git(self, *args, **kw):
                if args[:1] == ('merge-base',) and '--is-ancestor' not in args:
                    return subprocess.CompletedProcess(args, 128, '', says[0])
                return super().git(*args, **kw)
        t0 = datetime.datetime.now(UTC)
        self.run_tool(now=t0, tool_cls=Broken)
        st = self.read_state()
        self.assertEqual(st['errors']['1'].pop('runs'), 1)
        with open(os.path.join(self.state, 'catch-up.json'), 'w') as f:
            json.dump(st, f)
        before = st['errors']['1']
        says[0] = 'fatal: unable to access origin: Could not resolve host: github.com'
        out = self.run_tool(now=t0 + datetime.timedelta(hours=7), tool_cls=Broken)
        st = self.read_state()
        self.assertEqual((st['tags'][TAG]['state'], st['errors']['1'], st['network']['runs']),
                         ('pending', before, 1), out)
        self.assertEqual((self.comments(), self.notes), ([], []))
        self.run_tool(now=t0 + datetime.timedelta(hours=8), tool_cls=Broken)
        st = self.read_state()
        self.assertEqual((st['tags'][TAG]['state'], st['errors']['1']['error'], st['errors']['1']['reported']),
                         ('pending', before['error'], True))
        posted = [c['body'] for c in self.comments() if 'catch-up-rebase error' in c['body']]
        self.assertEqual(len(posted), 1)
        self.assertIn(f'catch-up-rebase: runs since {before["since"]} stopped with a git or GitHub error', posted[0])
        out = self.run_tool(now=t0 + datetime.timedelta(hours=9))
        st = self.read_state()
        self.assertEqual((st['tags'][TAG]['state'], st['errors']), ('done', {}), out)
        self.assertNotEqual(r.branch('pr1'), r.pr_heads[1], out)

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
        self.assertEqual(self.code, 0)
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

    def test_existing_orchestrator_rebase_item(self):
        self.repo.catch_up()
        self.put('w-rebase-2', {'id': 'w-rebase-2', 'kind': 'writer'})
        out = self.run_tool()
        self.assertEqual([i for i in self.items() if '2' in i], ['w-rebase-2.json'])
        self.assertNotIn('2', self.read_state()['prs'])
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')   # tried again next run
        self.assertTrue(any('#2: a writer works on it (queued w-rebase-2)' in line for line in out), out)

    def test_queued_items_that_work_on_the_pr_block_the_push(self):
        """A queued writer of PR 1 (its pr field, a fix or rebase id, a brief that pushes to its branch) holds the
        push back. An item that only mentions PR 1 (an install job's brief, 12-22: #2549), a lens, a writer of
        another PR, or a follow-up that starts only after PR 1 merges does not: counting it would leave a
        conflicting PR 1 with no rebase until it ran, or ever."""
        def brief(name, text):
            path = os.path.join(self.tmp, name)
            with open(path, 'w') as f:
                f.write(text)
            return path
        mentions = brief('mentions.md', 'TASK: install the fork with PR #1 and pull/1 included\n')
        pushes = brief('pushes.md', 'Fix the test, then git push --force-with-lease origin HEAD:pr1\n')
        for item, blocks in (({'kind': 'writer', 'brief': pushes}, True),
                             ({'id': 'fix-red-1-abcdef1', 'kind': 'writer'}, True),
                             ({'kind': 'other', 'title': 'Install #1 and #2', 'brief': mentions}, False),
                             ({'kind': 'writer', 'title': '#1 fix the test'}, False),
                             ({'kind': 'other', 'pr': 1}, True),
                             ({'id': 'w-fix-1-test', 'kind': 'writer'}, True),
                             ({'kind': 'writer', 'pr': 1, 'readyWhen': {'type': 'pr-merged', 'pr': 7}}, True),
                             ({'kind': 'writer', 'pr': 1, 'title': '#1 minors',
                               'readyWhen': {'type': 'pr-merged', 'pr': 1}}, False),
                             ({'kind': 'writer', 'pr': 1, 'title': '#1 minors',
                               'waitsFor': [{'type': 'pr-merged', 'pr': 9}, {'type': 'pr-merged', 'pr': 1}]}, False),
                             ({'kind': 'lens', 'title': '#1 lens'}, False),
                             ({'kind': 'writer', 'title': '#12 something'}, False)):
            with self.subTest(item=item):
                self.setUp()
                self.repo.catch_up()
                self.put('w-misc', {'id': 'w-misc', **item})
                out = self.run_tool()
                busy = any('#1: a writer works on it' in line for line in out)
                self.assertEqual((self.repo.branch('pr1') == self.repo.pr_heads[1], busy), (blocks, blocks), out)
                self.assertEqual('1' in self.read_state()['prs'], not blocks)

    def test_a_writer_of_another_repository_does_not_block(self):
        self.repo.catch_up()
        self.put('w-fix-1', {'id': 'w-fix-1', 'kind': 'writer', 'pr': 1, 'title': '#1 fix', 'repo': 'o/other'})
        self.run_tool()
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_a_conflict_its_writer_thread_answers_queues_no_writer_until_t3_hands_it_over(self):
        """Fork #880 S4: one answerer. T3 (pr-steps, autostep's request) says the PR's own writer thread answers it:
        no rebase writer; once T3 hands it to the slot filler (its writer never pushed), ours is queued."""
        with open(self.cfg_path) as f:
            cfg = json.load(f)
        cfg['autostep'] = {'enabled': True}
        with open(self.cfg_path, 'w') as f:
            json.dump(cfg, f)
        self.repo.catch_up()
        head = self.repo.pr_heads[2]
        sf = cu.Tool.slot_filler(types.SimpleNamespace())
        asked = []

        def answer(by):
            def pr_steps(body):
                asked.append(body)
                return {'state': 'ok', 'contract': sf.STEPS_CONTRACT, 'steps': [
                    {'number': 2, 'head': head, 'step': {'type': 'wait', 'why': 'w'},
                     'answer': {'by': by, 'why': f'its writer thread t-9 answers it ({by})'}}]}
            return mock.Mock(return_value=mock.Mock(pr_steps=pr_steps))
        with mock.patch.object(sf, 'Api', answer('writer')):
            out = self.run_tool()
        self.assertEqual(self.ours(2), [])
        self.assertTrue(any('no rebase writer queued: its writer thread t-9' in line for line in out), out)
        self.assertEqual(asked[0]['repository'], 'o/r')
        with mock.patch.object(sf, 'Api', answer('filler')):
            self.run_tool()
        self.assertEqual(self.ours(2), [f'{self.item_id(2, head)}.json'])

    def test_started_writer_blocks_while_live_only(self):
        self.repo.catch_up()
        self.put('w-fix-1', {'id': 'w-fix-1', 'kind': 'writer', 'taskId': 't1', 'parentThreadId': 'p'},
                 started=True)
        self.live = {'p': {'t1'}}
        out = self.run_tool()
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertTrue(any('started w-fix-1' in line for line in out), out)
        self.live = {'p': None}   # T3 cannot be asked: counted as running
        self.run_tool()
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.live = {'p': set()}   # finished
        self.run_tool()
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_a_blocked_queued_item_does_not_count_as_a_working_writer(self):
        # 1. Queued item next to a started record whose task completed (filler refuses it): not a working writer.
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1, 'taskId': 't1', 'parentThreadId': 'p'},
                 started=True)
        self.children = {'p': [{'taskId': 't1', 'status': 'completed', 'live': False}]}
        out = self.run_tool()
        self.assertFalse(any('#1: a writer works on it' in line for line in out), out)
        blocked_lines = [line for line in out if '#1: queued w-rebase-1 is blocked' in line]
        self.assertEqual(len(blocked_lines), 1, out)
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

        # 2. Queued item refused in filler's notes.json (no started record): not a working writer.
        self.setUp()
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        with open(os.path.join(self.state, 'notes.json'), 'w') as f:
            json.dump({'item/w-rebase-1.json': 'refused w-rebase-1.json: brief missing; kept'}, f)
        out = self.run_tool()
        self.assertFalse(any('#1: a writer works on it' in line for line in out), out)
        blocked_lines = [line for line in out if '#1: queued w-rebase-1 is blocked' in line]
        self.assertEqual(len(blocked_lines), 1, out)
        self.assertIn('brief missing', blocked_lines[0])
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

        # 3. Queued item next to a failed started record (filler will retry it): still counts as a queued writer.
        self.setUp()
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1, 'taskId': 't1', 'parentThreadId': 'p'},
                 started=True)
        self.children = {'p': [{'taskId': 't1', 'status': 'failed', 'live': False}]}
        out = self.run_tool()
        self.assertTrue(any('#1: a writer works on it (queued w-rebase-1)' in line for line in out), out)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_retryable_after_live_retry_refusal_and_blocked_state_edge_cases(self):
        # 1. Prior block named started/w-rebase-1.r2.json (was live); once .r2 fails, queued item is ready to retry
        # and MUST count as a working writer (not stay stuck as blocked).
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        qpath = os.path.join(self.queue, 'w-rebase-1.json')
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1, 'taskId': 't1', 'parentThreadId': 'p'},
                 started=True)
        self.put('w-rebase-1.r2', {'id': 'w-rebase-1.r2', 'retryOf': 'w-rebase-1', 'kind': 'writer', 'pr': 1,
                                   'taskId': 't2', 'parentThreadId': 'p'}, started=True)
        mtime_ns = os.stat(qpath).st_mtime_ns
        with open(os.path.join(self.state, 'blocked.json'), 'w') as f:
            json.dump({'w-rebase-1.json': {
                'mtimeNs': mtime_ns,
                'why': 'started/w-rebase-1.r2.json exists (already started; task t2 is still live); use a new id',
            }}, f)
        with open(os.path.join(self.state, 'notes.json'), 'w') as f:
            json.dump({'item/w-rebase-1.json': (
                'refused w-rebase-1.json: started/w-rebase-1.r2.json exists (already started; task t2 is still live); '
                'use a new id; kept'
            )}, f)
        self.children = {'p': [
            {'taskId': 't1', 'status': 'failed', 'live': False},
            {'taskId': 't2', 'status': 'failed', 'live': False},
        ]}
        out = self.run_tool()
        self.assertTrue(any('#1: a writer works on it (queued w-rebase-1)' in line for line in out), out)
        self.assertFalse(any('is blocked' in line for line in out), out)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

        # 2. T3 status-read error/timeout (children=None) on a started/ collision fails closed (counted as running).
        self.setUp()
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1, 'taskId': 't1', 'parentThreadId': 'p'},
                 started=True)
        self.children = {'p': None}
        out = self.run_tool()
        self.assertTrue(any('#1: a writer works on it (started w-rebase-1' in line for line in out), out)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

        # 3. Running started task on a started/ collision counts as running (not blocked).
        self.setUp()
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1, 'taskId': 't1', 'parentThreadId': 'p'},
                 started=True)
        self.children = {'p': [{'taskId': 't1', 'status': 'running', 'live': True}]}
        out = self.run_tool()
        self.assertTrue(any('#1: a writer works on it (started w-rebase-1)' in line for line in out), out)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

        # 4. state/blocked.json with matching mtimeNs blocks; editing the queue file (new mtimeNs) unblocks it.
        self.setUp()
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        qpath = os.path.join(self.queue, 'w-rebase-1.json')
        mtime_ns = os.stat(qpath).st_mtime_ns
        with open(os.path.join(self.state, 'blocked.json'), 'w') as f:
            json.dump({'w-rebase-1.json': {'mtimeNs': mtime_ns, 'why': 'brief missing'}}, f)
        out = self.run_tool()
        self.assertTrue(any('#1: queued w-rebase-1 is blocked' in line for line in out), out)
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        # Fresh catch-up with edited queue file (different mtimeNs) ignores stale blocked.json entry.
        self.setUp()
        self.repo.catch_up()
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        qpath = os.path.join(self.queue, 'w-rebase-1.json')
        mtime_ns = os.stat(qpath).st_mtime_ns
        with open(os.path.join(self.state, 'blocked.json'), 'w') as f:
            json.dump({'w-rebase-1.json': {'mtimeNs': mtime_ns - 10_000_000, 'why': 'brief missing'}}, f)
        out = self.run_tool()
        self.assertTrue(any('#1: a writer works on it (queued w-rebase-1)' in line for line in out), out)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

        # 5. notes.json fallback (no blocked.json) unblocks when queue file mtime is newer than notes.json.
        self.setUp()
        self.repo.catch_up()
        notes_path = os.path.join(self.state, 'notes.json')
        with open(notes_path, 'w') as f:
            json.dump({'item/w-rebase-1.json': 'refused w-rebase-1.json: brief missing; kept'}, f)
        self.put('w-rebase-1', {'id': 'w-rebase-1', 'kind': 'writer', 'pr': 1})
        qpath = os.path.join(self.queue, 'w-rebase-1.json')
        os.utime(notes_path, ns=(1_000_000_000, 1_000_000_000))
        os.utime(qpath, ns=(2_000_000_000, 2_000_000_000))
        out = self.run_tool()
        self.assertTrue(any('#1: a writer works on it (queued w-rebase-1)' in line for line in out), out)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_inflight_retry_marker_prevents_cancel(self):
        self.repo.catch_up()
        self.mergeable = {1: 'UNKNOWN', 2: 'CONFLICTING'}
        self.run_tool()
        first = self.ours(2)[0]
        iid = first[:-5]
        qpath = os.path.join(self.queue, first)
        os.makedirs(os.path.join(self.state, 'inflight'), exist_ok=True)
        with open(os.path.join(self.state, 'inflight', f'{iid}.r2.json'), 'w') as f:
            json.dump({'item': {'id': f'{iid}.r2', 'retryOf': iid, 'kind': 'writer'}, 'from': qpath}, f)
        moved = self.repo.commit({'app.txt': lines('a1 by B later', *APP[1:])}, 'B later',
                                 parent=self.repo.pr_heads[2])
        self.repo.push_pr(2, moved, branch='pr2')
        out = self.run_tool()
        self.assertEqual(self.ours(2), [first])
        cdir = os.path.join(self.tmp, 'cancelled')
        self.assertEqual(os.listdir(cdir) if os.path.isdir(cdir) else [], [])
        self.assertTrue(any(f'{iid} is being started; left alone' in line for line in out), out)

    def test_new_head_while_writer_queued(self):
        self.repo.catch_up()
        self.mergeable = {1: 'UNKNOWN', 2: 'CONFLICTING'}
        self.run_tool()
        first = self.ours(2)
        moved = self.repo.commit({'app.txt': lines('a1 by B later', *APP[1:])}, 'B later',
                                 parent=self.repo.pr_heads[2])
        self.repo.push_pr(2, moved, branch='pr2')
        self.run_tool()
        self.assertEqual(self.ours(2), [f'{self.item_id(2, moved)}.json'])
        self.assertEqual(os.listdir(os.path.join(self.tmp, 'cancelled')), first)
        self.assertEqual(self.read_state()['prs']['2']['head'], moved)

    def test_new_head_while_our_writer_runs_adds_nothing(self):
        self.repo.catch_up()
        self.run_tool()
        old = self.ours(2)[0][:-5]
        os.replace(os.path.join(self.queue, f'{old}.json'), os.path.join(self.queue, 'started', f'{old}.json'))
        with open(os.path.join(self.queue, 'started', f'{old}.json')) as f:
            item = json.load(f)
        self.put(old, {**item, 'taskId': 't9', 'parentThreadId': 'p'}, started=True)
        self.live = {'p': {'t9'}}
        moved = self.repo.commit({'app.txt': lines('a1 by B later', *APP[1:])}, 'B later',
                                 parent=self.repo.pr_heads[2])
        self.repo.push_pr(2, moved, branch='pr2')
        self.run_tool(only_pr=2)
        self.assertEqual(self.ours(2), [])
        self.assertEqual(self.code, cu.SKIPPED)

    def test_older_item_waits_while_the_filler_runs(self):
        self.repo.catch_up()
        self.mergeable = {1: 'UNKNOWN', 2: 'CONFLICTING'}
        self.run_tool()
        first = self.ours(2)
        moved = self.repo.commit({'app.txt': lines('a1 by B later', *APP[1:])}, 'B later',
                                 parent=self.repo.pr_heads[2])
        self.repo.push_pr(2, moved, branch='pr2')
        seen = []
        self.held_lock('filler.lock', lambda: seen.append(self.ours(2)))
        self.run_tool()
        self.assertEqual(seen, [first])                    # while the filler ran, our older item stayed
        self.assertEqual(self.ours(2), [f'{self.item_id(2, moved)}.json'])   # replaced in the same run

    def test_no_tag_replays_old_series(self):
        r = self.repo
        old = r.commit({'dropped.txt': 'old series only\n'}, 'old series extra', parent=r.old_main)
        pr = r.commit({'app.txt': lines('a1', 'a2 by A', *APP[2:])}, 'A', parent=old)
        r.push_pr(1, pr, branch='pr1')
        u1 = r.commit({'up.txt': 'new upstream\n'}, 'upstream U1', parent=r.u0)
        new_main = r.commit({'u.txt': r.show(r.old_main, 'u.txt'),
                             '.github/fork-ci-tests.txt': r.show(r.old_main, '.github/fork-ci-tests.txt'),
                             '.github/.gitattributes': UNION_ATTRS}, 'series rebased, extra dropped', parent=u1)
        r.g('push', '-q', '-f', 'origin', f'{new_main}:refs/heads/main')   # this catch-up left no pre tag
        self.mergeable = {1: 'CONFLICTING'}
        self.run_tool(only_pr=1)
        # Not pushed: the PR's own head has the old-series file as an ancestor, so the check is "no push".
        self.assertEqual(r.branch('pr1'), pr)
        self.assertEqual(self.ours(1), [f'{self.item_id(1, pr)}.json'])
        rec = self.read_state()['prs']['1']
        self.assertIn('no fork-follow/pre-* tag', rec['refused'])
        with open(os.path.join(self.queue, 'briefs', f'{self.item_id(1, pr)}.md')) as f:
            self.assertIn('did not push its replay', f.read())

    def test_own_commit_from_an_old_series_is_not_pushed(self):
        """A PR from an untagged older series that later merged the then-main (a tagged series that holds a
        copy of the older commit): the tag covers its merge base, but one of its own commits is an old-series
        one (same patch-id, different author date)."""
        r = self.repo
        s0 = r.commit({'f0.txt': 'older series\n'}, 'fork F0', parent=r.u0,
                      env={'GIT_AUTHOR_DATE': '2026-01-01T00:00:00Z'})
        a = r.commit({'app.txt': lines('a1', 'a2 by C', *APP[2:])}, 'C', parent=s0)
        s1 = r.commit({'f0.txt': 'older series\n'}, 'fork F0 (rebased, reworded)', parent=r.old_main)
        r.g('checkout', '-q', '--detach', a)
        r.g('merge', '-q', '--no-edit', s1)
        head = r.g('rev-parse', 'HEAD')
        r.push_pr(3, head, branch='pr3')
        r.catch_up(tag='fork-follow/pre-v9-s1')
        r.g('tag', '-a', '-m', 'old series', 'fork-follow/pre-v9-s1b', s1)
        r.g('push', '-q', 'origin', 'refs/tags/fork-follow/pre-v9-s1b')
        self.mergeable = {3: 'CONFLICTING'}
        self.run_tool()
        self.assertEqual(r.branch('pr3'), head)
        self.assertIn('same patch-id', self.read_state()['prs']['3']['refused'])
        cache = os.listdir(os.path.join(self.state, 'catch-up-series'))
        self.assertIn(f'{r.og("rev-parse", "fork-follow/pre-v9-s1b^{commit}")}.json', cache)

    def test_old_series_commit_found_by_author_date_and_subject(self):
        r = self.repo
        env = {'GIT_AUTHOR_DATE': '2026-01-01T00:00:00Z'}
        s0 = r.commit({'f0.txt': 'older series\n'}, 'fork F0', parent=r.u0, env=env)
        a = r.commit({'app.txt': lines('a1', 'a2 by C', *APP[2:])}, 'C', parent=s0)
        s1 = r.commit({'f0.txt': 'older series, resolved\n'}, 'fork F0', parent=r.old_main, env=env)
        r.g('checkout', '-q', '--detach', a)
        r.g('merge', '-q', '--no-edit', '-X', 'theirs', s1)
        head = r.g('rev-parse', 'HEAD')
        r.push_pr(3, head, branch='pr3')
        r.catch_up()
        r.g('tag', '-a', '-m', 'old series', 'fork-follow/pre-v9-s1b', s1)
        r.g('push', '-q', 'origin', 'refs/tags/fork-follow/pre-v9-s1b')
        self.mergeable = {3: 'CONFLICTING'}
        self.run_tool()
        self.assertEqual(r.branch('pr3'), head)
        self.assertIn('same author, date and subject', self.read_state()['prs']['3']['refused'])

    def test_a_pr_that_merged_main_after_an_earlier_catch_up_is_still_pushed(self):
        """Its old-series commits are on a tag, so they are not its own: no false refusal."""
        r = self.repo
        r.catch_up()
        self.run_tool()   # PR 1 pushed: a merge of main into it
        merged = r.branch('pr1')
        # The next catch-up: today's main becomes an old series with its own tag.
        up2 = r.commit({'up2.txt': 'u2\n'}, 'upstream U2', parent=r.og('rev-parse', 'main~1'))
        series = {k: r.show(r.new_main, k) for k in ('u.txt', '.github/.gitattributes')}
        series['.github/fork-ci-tests.txt'] = lines('t1', 't2', 'tM', 'tN', 't3')
        main3 = r.commit(series, 'fork series F1 (rebased again)', parent=up2)
        r.g('tag', '-a', '-m', 'old series', 'fork-follow/pre-v10-old', r.new_main)
        r.g('push', '-q', '-f', 'origin', f'{main3}:refs/heads/main', 'refs/tags/fork-follow/pre-v10-old')
        self.mergeable = {1: 'CONFLICTING'}
        out = self.run_tool()
        new = r.branch('pr1')
        self.assertNotEqual(new, merged, out)
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', new).split()[1:], [main3])
        self.assertEqual(r.show(new, 'app.txt').splitlines()[1], 'a2 by A')

    def test_no_second_comment_after_a_kill_between_post_and_save(self):
        self.repo.catch_up()

        class Killed(cu.Tool):
            def save(self, st):
                if any(r.get('commented') is True for r in st['prs'].values()):
                    raise Crash()
                return super().save(st)
        with self.assertRaises(Crash):
            self.run_tool(tool_cls=Killed)
        self.assertEqual(len(self.comments()), 1)
        out = self.run_tool()
        self.assertEqual(len(self.comments()), 1, out)
        self.assertIs(self.read_state()['prs']['1']['commented'], True)

    def test_pr_mode_exit_codes(self):
        r = self.repo
        r.catch_up()
        r.push_pr(3, r.commit({'app.txt': lines('a1', 'a2 by C', *APP[2:])}, 'C', parent=r.new_main))
        self.mergeable = {2: 'CONFLICTING', 3: 'MERGEABLE'}
        self.run_tool(only_pr=3)   # MERGEABLE, on today's main: nothing to do
        self.assertEqual(self.code, cu.SKIPPED)
        self.run_tool(only_pr=9)
        self.assertEqual(self.code, cu.SKIPPED)
        self.run_tool(only_pr=2)
        self.assertEqual(self.code, 0)
        out = self.run_tool(only_pr=2)   # already done for this head and main: nothing done now, so not 0
        self.assertEqual(self.code, cu.SKIPPED)
        self.assertTrue(any('#2: nothing done: already handled' in line for line in out), out)
        with open(os.path.join(self.state, 'catch-up.lock'), 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(cu.main(['--config', self.cfg_path]), 0)   # a timer run leaves it to the running one
        # The conveyor's --pr asks once per head and main: it waits for the run that holds the lock, and answers.
        self.held_lock('catch-up.lock', lambda: None)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cu.main(['--config', self.cfg_path, '--pr', '2']), cu.SKIPPED)
        self.assertIn('#2: nothing done: already handled', err.getvalue())

    def test_race_older_item_started_during_fetch(self):
        """The filler starts our older item between the first writer check and the lock: no second item."""
        self.repo.catch_up()
        self.mergeable = {1: 'UNKNOWN', 2: 'CONFLICTING'}
        self.run_tool()
        old = self.ours(2)
        moved = self.repo.commit({'app.txt': lines('a1 by B later', *APP[1:])}, 'B later', parent=self.repo.pr_heads[2])
        self.repo.push_pr(2, moved, branch='pr2')
        test = self

        class Race(cu.Tool):
            def fetch(self, refspecs, **kw):
                if any('refs/pull/' in r for r in refspecs):   # the filler starts our older item meanwhile
                    src = os.path.join(test.queue, old[0])
                    with open(src) as f:
                        item = json.load(f)
                    with open(os.path.join(test.queue, 'started', old[0]), 'w') as f:
                        json.dump(dict(item, taskId='T1', parentThreadId='P'), f)
                    os.remove(src)
                    test.live['P'] = {'T1'}
                return super().fetch(refspecs, **kw)
        out = self.run_tool(tool_cls=Race)
        both = self.ours(2) + [n for n in os.listdir(os.path.join(self.queue, 'started')) if n.startswith('rebase-2-')]
        self.assertEqual(len(both), 1, both)
        self.assertTrue(any('a writer came meanwhile (started rebase-2-' in line for line in out), out)
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')

    def test_writer_queued_during_the_series_check_blocks_the_push(self):
        test = self
        self.repo.catch_up()
        self.mergeable = {1: 'CONFLICTING'}

        class Late(cu.Tool):
            def old_series(self, *a):
                got = super().old_series(*a)
                test.put('w-fix-1', {'id': 'w-fix-1', 'kind': 'writer'})
                return got
        self.run_tool(tool_cls=Late)
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertNotIn('1', self.read_state()['prs'])

    def test_the_push_waits_for_the_filler_to_let_go_of_its_lock(self):
        """The last writer check and the push happen under the filler's lock: the filler starts nobody between. A
        --pr run (the conveyor's, asked once per head and main) waits for the release however long the filler
        holds it, and pushes in the same run: nobody else would try it again."""
        self.repo.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        seen = []
        self.held_lock('filler.lock', lambda: seen.append(self.repo.branch('pr1')))
        out = self.run_tool(only_pr=1)
        self.assertEqual(seen, [self.repo.pr_heads[1]], out)   # nothing pushed while the filler held it
        self.assertEqual((self.code, self.read_state()['prs']['1']['result']), (0, 'pushed'), out)
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])

    def test_older_item_being_started_is_left_alone(self):
        self.repo.catch_up()
        self.mergeable = {1: 'UNKNOWN', 2: 'CONFLICTING'}
        self.run_tool()
        first = self.ours(2)
        moved = self.repo.commit({'app.txt': lines('a1 by B later', *APP[1:])}, 'B later', parent=self.repo.pr_heads[2])
        self.repo.push_pr(2, moved, branch='pr2')
        os.makedirs(os.path.join(self.state, 'inflight'))
        with open(os.path.join(self.state, 'inflight', first[0]), 'w') as f:
            json.dump({'machine': 'main'}, f)
        out = self.run_tool()
        self.assertEqual(self.ours(2), first)
        self.assertTrue(any('is being started' in line for line in out), out)

    def test_branch_moved_back_during_handle_is_not_pushed(self):
        """The author drops a commit while the tool works: the push's lease refuses it, nothing is overwritten."""
        r = self.repo
        r.catch_up()
        a1 = r.commit({'extra.txt': 'author drops this\n'}, 'A2 to be dropped', parent=r.pr_heads[1])
        r.push_pr(1, a1, branch='pr1')
        self.mergeable = {1: 'CONFLICTING'}

        class Reset(cu.Tool):
            def old_series(self, *a, **k):
                got = super().old_series(*a, **k)
                r.g('push', '-q', '-f', 'origin', f'{r.pr_heads[1]}:refs/heads/pr1')   # author drops A2
                return got
        out = self.run_tool(tool_cls=Reset, only_pr=1)
        self.assertEqual(r.branch('pr1'), r.pr_heads[1])
        self.assertEqual(self.code, cu.SKIPPED)
        self.assertTrue(any('push refused' in line for line in out), out)
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')

    def test_same_head_meets_a_second_catch_up(self):
        """Killed after the push: the record keeps head = our merge. The next catch-up must look at it again."""
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}

        class Killed(cu.Tool):
            def record(self, st, n, rec, msg):
                if rec.get('result') == 'pushed' and rec['head'] != rec['commit']:
                    raise Crash()
                return super().record(st, n, rec, msg)
        with self.assertRaises(Crash):
            self.run_tool(tool_cls=Killed)
        self.run_tool()                                          # recorded with head = our merge commit
        c = r.branch('pr1')
        self.assertEqual(self.read_state()['prs']['1']['head'], c)
        r.catch_up_again()
        out = self.run_tool()
        self.assertTrue(r.branch('pr1') != c or self.ours(1), out)
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', r.branch('pr1')).split()[1:], [r.main2])

    def test_queued_writer_that_stopped_meets_a_second_catch_up(self):
        """A writer of the first catch-up stopped without pushing: the second catch-up queues a new item (a new id,
        since the filler refuses an id that is in started/)."""
        r = self.repo
        r.catch_up()
        self.mergeable = {2: 'CONFLICTING'}
        self.run_tool()
        first = self.ours(2)[0]
        with open(os.path.join(self.queue, first)) as f:
            item = json.load(f)
        os.remove(os.path.join(self.queue, first))
        self.put(first[:-5], dict(item, taskId='T1', parentThreadId='P'), started=True)
        self.live = {'P': set()}   # finished, nothing pushed
        r.catch_up_again()
        out = self.run_tool()
        self.assertEqual(len(self.ours(2)), 1, out)
        self.assertNotEqual(self.ours(2), [first])
        self.assertEqual(self.read_state()['tags']['fork-follow/pre-v10-old']['state'], 'done')

    def test_pr_from_an_untagged_older_series_is_never_pushed(self):
        """Forked from an older series no tag kept (catch-ups before tags existed): its merge base with main and
        with every tag is an old upstream point. Never pushed; its one writer gets the refused brief, never the
        replay commands (they would bring the untagged series back)."""
        r = self.repo
        s0 = r.commit({'f0.txt': 'older series\n'}, 'fork series F0 (older, untagged)', parent=r.u0)
        pr = r.commit({'u.txt': lines(*U0[:6], 'u7 by C', *U0[7:])}, 'C', parent=s0)
        r.push_pr(3, pr, branch='pr3')
        r.catch_up()
        self.mergeable = {3: 'CONFLICTING'}
        self.run_tool()
        self.assertEqual(r.branch('pr3'), pr)
        rec = self.read_state()['prs']['3']
        self.assertIn('old upstream point', rec.get('refused', ''), rec)
        self.assertEqual(self.ours(3), [f'{self.item_id(3, pr)}.json'])
        with open(os.path.join(self.queue, 'briefs', self.ours(3)[0][:-5] + '.md')) as f:
            brief = f.read()
        self.assertIn('did not push its replay', brief)
        self.assertNotIn('read-tree', brief)
        self.assertIn('Do NOT merge main into the branch', brief)
        self.assertIn('git rev-list --count origin/main..HEAD', brief)
        self.assertIn(f'git range-diff <old-base>..{pr} origin/main..HEAD', brief)
        self.assertIn('If the push is refused because pr3 moved, stop and report', brief)

    def test_queued_item_dropped_once_the_pr_stops_conflicting_or_closes(self):
        for gone in ('MERGEABLE', 'closed'):
            with self.subTest(gone=gone):
                self.setUp()
                self.repo.catch_up()
                self.mergeable = {1: 'UNKNOWN', 2: 'CONFLICTING'}
                self.run_tool()
                first = self.ours(2)
                if gone == 'closed':
                    del self.mergeable[2]
                else:
                    self.mergeable[2] = 'MERGEABLE'
                out = self.run_tool()
                self.assertEqual(self.ours(2), [], out)
                self.assertEqual(os.listdir(os.path.join(self.tmp, 'cancelled')), first)
                self.assertNotIn('2', self.read_state()['prs'])
                self.mergeable[2] = 'CONFLICTING'   # conflicting again on the same head: queued again
                self.run_tool()
                self.assertEqual(self.ours(2), first)

    def test_a_held_autostep_rebase_item_of_the_current_head_is_left_to_autostep(self):
        """Autostep queues `rebase-<n>-<head7>` for reasons this tool cannot see (a merge-blocked label, a PR on
        another branch) and never queues it again for that head: MERGEABLE or not listed, it stays."""
        for gone in ('MERGEABLE', 'not listed'):
            with self.subTest(gone=gone):
                self.setUp()
                self.repo.catch_up()
                self.mergeable = {1: 'UNKNOWN', 2: 'MERGEABLE'} if gone == 'MERGEABLE' else {1: 'UNKNOWN'}
                name = f'rebase-2-{self.repo.branch("pr2")[:7]}.json'
                os.makedirs(os.path.join(self.queue, 'held'))
                held = os.path.join(self.queue, 'held', name)
                with open(held, 'w') as f:
                    json.dump({'id': name[:-5], 'kind': 'writer', 'autostep': {'pr': 2, 'key': 'k'}}, f)
                out = self.run_tool()
                self.assertTrue(os.path.exists(held), out)

    def test_an_item_both_held_and_queued_by_a_stopped_release_is_cancelled_from_both(self):
        self.repo.catch_up()
        self.mergeable = {1: 'UNKNOWN'}   # PR 2 closed
        os.makedirs(os.path.join(self.queue, 'held'))
        held = os.path.join(self.queue, 'held', 'rebase-2-0000000-1111111.json')
        with open(held, 'w') as f:
            json.dump({'id': 'rebase-2-0000000-1111111', 'kind': 'writer'}, f)
        os.link(held, os.path.join(self.queue, 'rebase-2-0000000-1111111.json'))   # the release's link, no remove
        out = self.run_tool()
        self.assertEqual((os.path.exists(held), self.ours(2)), (False, []), out)

    def test_queued_item_dropped_after_the_catch_up_is_done(self):
        self.repo.catch_up()
        self.mergeable = {2: 'CONFLICTING'}
        self.run_tool()
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'done')
        self.mergeable = {2: 'MERGEABLE'}   # a person merged main into it by hand
        self.run_tool()
        self.assertEqual(self.ours(2), [])
        self.mergeable = {}
        before = len(self.calls())
        self.run_tool()                     # nothing pending and nothing of ours queued: no GitHub call
        self.assertEqual(len(self.calls()), before)

    def test_comment_tries_are_capped(self):
        self.repo.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        with open(os.path.join(self.gh_dir, 'comment-fails'), 'w') as f:
            f.write('99')
        for _ in range(cu.COMMENT_TRIES + 3):
            self.run_tool()
        posts = [c for c in self.calls() if c[:2] == ['pr', 'comment']]
        self.assertEqual(len(posts), cu.COMMENT_TRIES)
        self.assertEqual(self.read_state()['prs']['1']['commented'], 'gave up')

    def landing(self):
        """The 12-06 shape: after a catch-up, F2 lands on main (main_a) and PR 5 forks from it; a landing then
        force-moves main onto upstream U2 with the whole series rebased (main_b), leaves the old tip as
        `backup/main-pre-*` and no fork-follow tag. PR 6 forked from the older catch-up's old tip."""
        r = self.repo
        r.catch_up()
        env = {'GIT_AUTHOR_DATE': '2026-06-01T00:00:00Z'}
        main_a = r.commit({'f2.txt': 'fork F2\n'}, 'fork F2', parent=r.new_main, env=env)
        p5 = r.commit({'app.txt': lines('a1', 'a2 by P', *APP[2:])}, 'P', parent=main_a)
        p6 = r.commit({'app.txt': lines(*APP[:8], 'a9 by Q', 'a10')}, 'Q', parent=r.old_main)
        u2 = r.commit({'up2.txt': 'upstream 2\n'}, 'upstream U2', parent=r.og('rev-parse', f'{r.new_main}^'))
        f1 = r.commit({p: r.show(r.new_main, p) for p in ('u.txt', '.github/fork-ci-tests.txt',
                                                          '.github/.gitattributes')}, 'fork series F1 (landed)',
                      parent=u2)
        main_b = r.commit({'f2.txt': 'fork F2\n'}, 'fork F2', parent=f1, env=env)
        r.push_pr(5, p5)
        r.push_pr(6, p6)
        r.g('tag', 'backup/main-pre-test', main_a)   # a plain tag, as the landing leaves it
        r.g('push', '-q', '-f', 'origin', f'{main_b}:refs/heads/main', 'refs/tags/backup/main-pre-test')
        return main_a, main_b, p5, p6

    def test_landing_replays_own_commits_as_one_commit_on_main(self):
        """A landing's backup tag gives each PR's real fork point, so only its own commit is replayed, and the
        result is one commit on main: main..head is 1, never the old series (12-06: ~1,060)."""
        r = self.repo
        self.run_tool()   # the earlier catch-up, handled
        self.mergeable = {5: 'CONFLICTING', 6: 'CONFLICTING'}
        main_a, main_b, p5, p6 = self.landing()
        out = self.run_tool()
        st = self.read_state()
        self.assertEqual(st['tags']['backup/main-pre-test']['state'], 'done', out)
        for n, subject, line in ((5, 'P', 'a2 by P'), (6, 'Q', 'a9 by Q')):
            head = r.branch(f'pr{n}')
            self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [main_b], out)
            self.assertEqual(r.og('rev-list', '--count', f'{main_b}..{head}'), '1')
            self.assertEqual(r.og('log', '-1', '--format=%s', head), subject)
            self.assertIn(line, r.show(head, 'app.txt'))
            self.assertEqual(r.show(head, 'up2.txt'), 'upstream 2')
            self.assertEqual(st['prs'][str(n)]['result'], 'pushed')
        self.assertEqual(st['prs']['5']['base'], main_a)   # the fork point on the old main, not upstream U1
        self.assertEqual(st['prs']['6']['base'], r.old_main)   # an older old-series tip still gives the fork point
        self.assertTrue(all('ONE commit' in c['body'] for c in self.comments() if c['pr'] in ('5', '6')))

    def test_pr_that_merged_the_rewritten_main_is_put_right_by_pr_mode(self):
        """The writers' 12-06 result: the rewritten main merged into the old branch (MERGEABLE, but the old series
        in its list). `--pr` makes its tree one commit on main; the timer leaves MERGEABLE PRs alone."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        _, main_b, p5, _ = self.landing()
        resolved = r.commit({'app.txt': r.show(p5, 'app.txt')}, 'tree only', parent=main_b)
        merged = r.g('commit-tree', f'{resolved}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        r.push_pr(5, merged)
        self.assertGreater(int(r.og('rev-list', '--count', f'{main_b}..{merged}')), 2)
        self.run_tool()
        self.assertEqual(r.branch('pr5'), merged)
        self.run_tool(only_pr=5)
        self.assertEqual(self.code, 0)
        head = r.branch('pr5')
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [main_b])
        self.assertEqual(r.og('rev-parse', f'{head}^{{tree}}'), r.og('rev-parse', f'{merged}^{{tree}}'))
        self.assertEqual(r.og('log', '-1', '--format=%s', head), 'P')
        self.run_tool(only_pr=5)   # runs again: its head is ours now, nothing carried
        self.assertEqual((r.branch('pr5'), self.code), (head, cu.SKIPPED))

    def test_no_own_change_is_refused_reported_once_and_left(self):
        """A PR whose commits are all on an old series tip, or whose change main already has: never an empty commit
        over its branch, never "replayed"; refused, reported once (a note and a comment), the branch left."""
        r = self.repo
        main_a, main_b, _, _ = self.landing()
        r.push_pr(7, main_a)   # its head is the landing's backup tip itself
        p8 = r.commit({'up2.txt': 'upstream 2\n'}, 'take U2 early', parent=main_a)   # main has it now
        r.push_pr(8, p8)
        self.mergeable = {7: 'CONFLICTING', 8: 'CONFLICTING'}
        out = self.run_tool()
        st = self.read_state()
        for n, head in ((7, main_a), (8, p8)):
            self.assertEqual(r.branch(f'pr{n}'), head, out)
            self.assertEqual((st['prs'][str(n)]['result'], st['prs'][str(n)]['kind']), ('refused', 'no own change'))
        self.assertEqual(sorted(c['pr'] for c in self.comments()), ['7', '8'])
        self.assertTrue(all('did NOT replay' in c['body'] and 'replayed onto' not in c['body']
                            for c in self.comments()))
        self.assertEqual(len(self.notes), 2)
        moved = r.commit({'m.txt': 'm\n'}, 'main moves', parent=main_b)
        r.g('push', '-q', '-f', 'origin', f'{moved}:refs/heads/main')
        self.run_tool(only_pr=7)   # runs again on a new main: refused again, not reported again
        self.assertEqual((len(self.comments()), len(self.notes), r.branch('pr7')), (2, 2, main_a))

    def test_commits_under_its_fork_point_are_refused_not_merged(self):
        """No tag involved, yet the head's commits over main are not its commits since the fork point (main merged
        part of the branch, a criss-cross): refused with a note, never replayed as a merge nor queued for replay,
        also when GitHub calls it MERGEABLE."""
        r = self.repo
        r.catch_up()
        self.run_tool()
        p1 = r.commit({'p1.txt': 'p1\n'}, 'P1', parent=r.new_main)
        m1 = r.commit({'m1.txt': 'm1\n'}, 'M1', parent=r.new_main)
        r.g('checkout', '-q', '--detach', p1)
        r.g('merge', '-q', '--no-ff', '-m', 'merge main', m1)
        h1 = r.g('rev-parse', 'HEAD')
        r.g('checkout', '-q', '--detach', m1)
        r.g('merge', '-q', '--no-ff', '-m', 'main takes P1', p1)
        m2 = r.g('rev-parse', 'HEAD')
        head = r.commit({'p2.txt': 'p2\n'}, 'P2', parent=h1)
        r.g('push', '-q', '-f', 'origin', f'{m2}:refs/heads/main')
        r.push_pr(3, head)
        self.mergeable = {3: 'MERGEABLE'}
        out = self.run_tool(only_pr=3)
        self.assertEqual(r.branch('pr3'), head, out)
        rec = self.read_state()['prs']['3']
        self.assertEqual((rec['result'], rec['kind']), ('refused', 'history'), out)
        self.assertIn('since its fork point', rec['refused'])
        self.assertIn('criss-cross', rec['refused'])   # what it catches: commits main already has
        self.assertNotIn('lacks', rec['refused'])
        self.assertEqual((self.ours(3), len(self.notes)), ([], 1))

    def stale_merge(self, after_author=None):
        """PR 5 after the landing: its writer merged the rewritten main (main_b), added a commit, and merged main
        again after main moved on (main_c)."""
        r = self.repo
        _, main_b, p5, _ = self.landing()
        resolved = r.commit({'app.txt': r.show(p5, 'app.txt')}, 'tree only', parent=main_b)
        m1 = r.g('commit-tree', f'{resolved}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        env = {'GIT_AUTHOR_NAME': 'Second', 'GIT_AUTHOR_EMAIL': 'second@example.invalid'} if after_author else None
        after = r.commit({'app2.txt': 'after\n'}, 'P after', parent=m1, env=env)
        main_c = r.commit({'m3.txt': 'm3\n'}, 'main moves', parent=main_b)
        r.g('push', '-q', '-f', 'origin', f'{main_c}:refs/heads/main')
        r.g('checkout', '-q', '--detach', after)
        r.g('merge', '-q', '--no-ff', '-m', 'Merge main again', main_c)
        head = r.g('rev-parse', 'HEAD')
        r.push_pr(5, head)
        return main_c, head

    def test_repair_keeps_commits_after_the_merge_and_a_second_main_merge(self):
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        main_c, merged = self.stale_merge(after_author=True)
        self.run_tool(only_pr=5)
        self.assertEqual(self.code, 0)
        head = r.branch('pr5')
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [main_c])
        self.assertEqual(r.og('rev-parse', f'{head}^{{tree}}'), r.og('rev-parse', f'{merged}^{{tree}}'))
        body = r.og('log', '-1', '--format=%an%n%B', head)
        self.assertTrue(body.startswith('test\npr5: own changes on main'), body)
        self.assertIn('Own commits:\n- P\n- P after\n', body)
        self.assertIn('Co-authored-by: Second <second@example.invalid>', body)

    def test_one_commit_keeps_subjects_and_authors_after_a_second_force_move(self):
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        main_c, _ = self.stale_merge(after_author=True)
        self.run_tool(only_pr=5)
        ours = r.branch('pr5')
        u3 = r.commit({'up3.txt': 'upstream 3\n'}, 'upstream U3', parent=r.og('rev-parse', f'{main_c}~3'))
        t = r.commit({'up3.txt': 'upstream 3\n'}, 'tree only', parent=main_c)
        main_d = r.g('commit-tree', f'{t}^{{tree}}', '-p', u3, '-m', 'series landed again')
        r.g('tag', 'backup/main-pre-test2', main_c)
        r.g('push', '-q', '-f', 'origin', f'{main_d}:refs/heads/main', 'refs/tags/backup/main-pre-test2')
        self.mergeable = {5: 'CONFLICTING'}
        out = self.run_tool()
        head = r.branch('pr5')
        self.assertNotEqual(head, ours, out)
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [main_d])
        body = r.og('log', '-1', '--format=%an%n%B', head)
        self.assertIn('Own commits:\n- P\n- P after\n', body)
        self.assertIn('Co-authored-by: Second <second@example.invalid>', body)

    def test_pr_mode_replays_a_mergeable_pr_that_merged_an_older_rewritten_main(self):
        """MERGEABLE, but it merged the rewritten main BEFORE main moved on: its head does not have main, yet it
        carries the old series. `--pr` replays its own change as one commit on today's main."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        _, main_b, p5, _ = self.landing()
        resolved = r.commit({'app.txt': r.show(p5, 'app.txt')}, 'tree only', parent=main_b)
        merged = r.g('commit-tree', f'{resolved}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        r.push_pr(5, merged)
        main_c = r.commit({'m3.txt': 'm3\n'}, 'main moves', parent=main_b)
        r.g('push', '-q', '-f', 'origin', f'{main_c}:refs/heads/main')
        out = self.run_tool(only_pr=5)
        self.assertEqual(self.code, 0, out)
        head = r.branch('pr5')
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [main_c])
        self.assertEqual(r.og('log', '-1', '--format=%s', head), 'P')
        self.assertEqual((r.show(head, 'app.txt').splitlines()[1], r.show(head, 'm3.txt')), ('a2 by P', 'm3'))

    def test_repair_that_resolved_main_content_away_is_refused(self):
        """The repair path's content check: a writer's merge that put old content back in a file the PR's own
        commits never touch (up2.txt dropped, as on the old main) is not pushed."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        _, main_b, p5, _ = self.landing()
        resolved = r.commit({'app.txt': r.show(p5, 'app.txt'), 'up2.txt': None}, 'tree only', parent=main_b)
        merged = r.g('commit-tree', f'{resolved}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        r.push_pr(5, merged)
        out = self.run_tool(only_pr=5)
        self.assertEqual(r.branch('pr5'), merged, out)
        rec = self.read_state()['prs']['5']
        self.assertEqual(rec['kind'], 'content')
        self.assertIn('up2.txt', rec['refused'])

    def test_empty_landing_prefix_turns_the_backup_tags_off(self):
        self.set_cu(landingTagPrefix='')
        self.landing()
        self.run_tool()
        st = self.read_state()
        self.assertEqual((sorted(st['tags']), st['prefixes']), ([TAG], ['fork-follow/pre-']))

    def test_state_from_before_the_landing_prefix_acts_only_on_new_backup_tags(self):
        """A state file written before `landingTagPrefix` (no `prefixes`, an old-shape PR record): a backup tag older
        than maxAgeHours is only noted, a new one is pending; the old record stays."""
        r = self.repo
        r.catch_up()
        with open(os.path.join(self.state, 'catch-up.json'), 'w') as f:
            json.dump({'tags': {TAG: {'tip': r.old_main, 'seenAt': '2026-01-01T00:00:00Z', 'state': 'done'}},
                       'prs': {'1': {'head': r.pr_heads[1], 'result': 'pushed', 'commit': r.pr_heads[1],
                                     'commented': True}}}, f)
        r.g('tag', '-a', '-m', 'old', 'backup/main-pre-old', r.old_main,
            env={'GIT_COMMITTER_DATE': '2026-01-01T00:00:00Z'})
        r.g('tag', '-a', '-m', 'new', 'backup/main-pre-new', r.new_main)
        r.g('push', '-q', 'origin', 'refs/tags/backup/main-pre-old', 'refs/tags/backup/main-pre-new')
        self.mergeable = {}
        self.run_tool()
        st = self.read_state()
        self.assertEqual({t: v['state'] for t, v in st['tags'].items()},
                         {TAG: 'done', 'backup/main-pre-old': 'old', 'backup/main-pre-new': 'done'})
        self.assertEqual(st['prs']['1']['result'], 'pushed')

    def test_host_git_config_does_not_apply(self):
        """A global pre-push hook (core.hooksPath) that refuses every push: the tool's git ignores it."""
        self.repo.catch_up()   # the test's own pushes first: the hook would refuse them too
        hooks = os.path.join(self.tmp, 'hooks')
        os.makedirs(hooks)
        with open(os.path.join(hooks, 'pre-push'), 'w') as f:
            f.write('#!/bin/sh\nexit 1\n')
        os.chmod(os.path.join(hooks, 'pre-push'), 0o755)
        with open(os.path.join(self.tmp, '.gitconfig'), 'w') as f:
            f.write(f'[core]\n\thooksPath = {hooks}\n[log]\n\tshowSignature = true\n')
        self.mergeable = {1: 'CONFLICTING'}
        out = self.run_tool()
        self.assertNotEqual(self.repo.branch('pr1'), self.repo.pr_heads[1], out)

    def test_a_file_written_in_its_own_merge_counts_as_its_own(self):
        """#1537/#1401: a generated file regenerated in the PR's own "Merge origin/main" (it differs from both
        parents) is the PR's content, not stray: the replay is pushed with it."""
        r = self.repo
        self.mergeable = {5: 'CONFLICTING'}
        main_a, main_b, _, _ = self.landing()
        p = r.commit({'app.txt': lines('a1', 'a2 by R', *APP[2:])}, 'R', parent=r.new_main)
        t = r.commit({'app.txt': lines('a1', 'a2 by R', *APP[2:]), 'gen.txt': 'generated\n'}, 'tree only',
                     parent=main_a)
        merged = r.g('commit-tree', f'{t}^{{tree}}', '-p', p, '-p', main_a, '-m', 'Merge origin/main into pr5')
        r.push_pr(5, merged)
        out = self.run_tool(only_pr=5)
        head = r.branch('pr5')
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [main_b], out)
        self.assertEqual((r.show(head, 'gen.txt'), r.show(head, 'app.txt').splitlines()[1]),
                         ('generated', 'a2 by R'))

    def test_a_rename_by_main_past_the_default_rename_limit_is_mapped(self):
        """main renamed app.txt (inexactly) next to 1,200 other adds and deletes, past git's default renameLimit:
        the PR's change, now in app_r.txt, is still its own path and the replay is pushed."""
        r = self.repo
        pr = self.renamed_by_main(1200)
        out = self.run_tool(only_pr=3)
        head = r.branch('pr3')
        self.assertNotEqual(head, pr, out)
        self.assertEqual(r.show(head, 'app_r.txt'), lines('a1', 'a2 by S', *APP[2:9], 'a10 main').strip())

    def test_the_rename_map_is_worked_out_outside_the_filler_lock(self):
        """The rename diff (blobs fetched in a blob-less clone) runs before the slot filler's lock is taken, and
        with only the PR's own paths main deleted as sources (the targets: every path main added)."""
        r = self.repo
        pr = self.renamed_by_main(30)
        lock = os.path.join(self.state, 'filler.lock')
        seen = []

        class Watch(cu.Tool):
            def git(self, *args, **kw):
                if '-M' in args:
                    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
                    try:
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        held = False
                    except BlockingIOError:
                        held = True
                    finally:
                        os.close(fd)
                    seen.append((held, sorted(args[args.index('--') + 1:]) if '--' in args else None))
                return super().git(*args, **kw)
        out = self.run_tool(only_pr=3, tool_cls=Watch)
        self.assertNotEqual(r.branch('pr3'), pr, out)
        self.assertTrue(seen, out)
        self.assertEqual({x[0] for x in seen}, {False}, seen)
        added = ['app_r.txt'] + [f'e/{i}.txt' for i in range(30)]   # every path main added: no source but app.txt
        self.assertTrue(all(sorted(set(x[1]) - set(added)) == ['app.txt'] for x in seen), seen)

    def renamed_by_main(self, count):
        """PR 3 changes app.txt; main then renames it to app_r.txt (inexactly) next to `count` other adds and
        deletes."""
        r = self.repo
        r.catch_up()
        self.run_tool()
        r.g('checkout', '-q', '--detach', r.new_main)
        os.makedirs(os.path.join(r.work, 'd'))
        for i in range(count):
            with open(os.path.join(r.work, 'd', f'{i}.txt'), 'w') as f:
                f.write(f'old file {i}\n')
        r.g('add', '-A')
        r.g('commit', '-q', '-m', 'many files')
        m0 = r.g('rev-parse', 'HEAD')
        pr = r.commit({'app.txt': lines('a1', 'a2 by S', *APP[2:])}, 'S', parent=m0)
        r.g('checkout', '-q', '--detach', m0)
        r.g('rm', '-q', '-r', 'd')
        os.makedirs(os.path.join(r.work, 'e'))
        for i in range(count):
            with open(os.path.join(r.work, 'e', f'{i}.txt'), 'w') as f:
                f.write(f'new {i * 7919} {i}\n')
        r.g('mv', 'app.txt', 'app_r.txt')
        with open(os.path.join(r.work, 'app_r.txt'), 'w') as f:
            f.write(lines(*APP[:9], 'a10 main'))
        r.g('add', '-A')
        r.g('commit', '-q', '-m', 'main renames')
        r.g('push', '-q', '-f', 'origin', 'HEAD:refs/heads/main')
        r.push_pr(3, pr)
        self.mergeable = {3: 'CONFLICTING'}
        return pr

    def test_committer_identity_from_an_included_file_and_never_guessed(self):
        """user.email in a file the global config includes is used; with none anywhere nothing is committed (git
        would guess login@host for a public repository)."""
        r = self.repo
        r.catch_up()
        for k in ('GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL', 'EMAIL'):
            old = os.environ.pop(k, None)
            self.addCleanup(lambda k=k, old=old: old is not None and os.environ.__setitem__(k, old))
        self.mergeable = {1: 'CONFLICTING'}
        out = self.run_tool()
        self.assertEqual(r.branch('pr1'), r.pr_heads[1], out)
        self.assertTrue(any('no committer email' in x for x in out), out)
        with open(os.path.join(self.tmp, '.gitconfig'), 'w') as f:
            f.write('[include]\n\tpath = id.inc\n')
        with open(os.path.join(self.tmp, 'id.inc'), 'w') as f:
            f.write('[user]\n\tname = Inc\n\temail = inc@example.invalid\n')
        out = self.run_tool()
        head = r.branch('pr1')
        self.assertNotEqual(head, r.pr_heads[1], out)
        self.assertEqual(r.og('log', '-1', '--format=%cn <%ce>', head), 'Inc <inc@example.invalid>')

    def test_a_merge_base_error_is_retried_then_reported_once(self):
        """A merge-base error is not "no merge base": nothing is pushed and the PR is tried again; once it has
        failed for pendingHours, one note and one "## Rebase" comment say so, never a second."""
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}

        class Broken(cu.Tool):
            def git(self, *args, **kw):
                if args[:1] == ('merge-base',) and '--is-ancestor' not in args:
                    return subprocess.CompletedProcess(args, 128, '', 'fatal: bad object')
                return super().git(*args, **kw)
        t0 = datetime.datetime.now(UTC)
        out = self.run_tool(now=t0, tool_cls=Broken)
        self.assertEqual(r.branch('pr1'), r.pr_heads[1], out)
        self.assertEqual((self.comments(), self.notes), ([], []))
        self.assertEqual(self.read_state()['tags'][TAG]['state'], 'pending')
        self.run_tool(now=t0 + datetime.timedelta(hours=7), tool_cls=Broken)
        self.run_tool(now=t0 + datetime.timedelta(hours=8), only_pr=1, tool_cls=Broken)
        self.assertEqual(r.branch('pr1'), r.pr_heads[1])
        posted = [c['body'] for c in self.comments() if 'catch-up-rebase error' in c['body']]
        self.assertEqual(len(posted), 1)
        self.assertEqual(len(self.notes), 1)
        self.assertIn('bad object', self.notes[0][0])   # the detail: the parent thread's note and the log only
        self.assertNotIn('bad object', posted[0])   # the public comment: fixed wording (stderr can hold local paths)
        self.assertIn('a git or GitHub error', posted[0])

    def test_pr_mode_writer_for_a_mergeable_pr_is_not_cancelled_by_the_timer(self):
        """`--pr` on a MERGEABLE PR that merged an older rewritten main and whose replay conflicts: the writer it
        queues stays when the next timer run sees the PR MERGEABLE."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        _, main_b, p5, _ = self.landing()
        resolved = r.commit({'app.txt': r.show(p5, 'app.txt')}, 'tree only', parent=main_b)
        merged = r.g('commit-tree', f'{resolved}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        r.push_pr(5, merged)
        main_c = r.commit({'app.txt': lines('a1', 'a2 main', *APP[2:])}, 'main changes a2', parent=main_b)
        r.g('push', '-q', '-f', 'origin', f'{main_c}:refs/heads/main')
        out = self.run_tool(only_pr=5)
        self.assertEqual((self.code, len(self.ours(5))), (0, 1), out)
        out = self.run_tool()
        self.assertEqual(len(self.ours(5)), 1, out)

    def test_a_merge_that_mixes_old_series_lines_is_refused(self):
        """A writer's merge of the rewritten main into the old branch that resolved u.txt as a mix (main's with an
        old line put back) differs from both parents, yet its parents carry the old series: not the PR's content.
        Refused on the repair path (main in the head) and on the replay path (main moved on since)."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        _, main_b, p5, _ = self.landing()
        mixed = r.show(main_b, 'u.txt').replace('u4 up', 'u4') + '\n'
        t = r.commit({'app.txt': r.show(p5, 'app.txt') + '\n', 'u.txt': mixed}, 'tree only', parent=main_b)
        merged = r.g('commit-tree', f'{t}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        r.push_pr(5, merged)
        out = self.run_tool(only_pr=5)
        rec = self.read_state()['prs']['5']
        self.assertEqual((r.branch('pr5'), rec['result'], rec.get('kind')), (merged, 'refused', 'content'), out)
        self.assertIn('u.txt', rec['refused'])
        main_c = r.commit({'m3.txt': 'm3\n'}, 'main moves', parent=main_b)
        r.g('push', '-q', '-f', 'origin', f'{main_c}:refs/heads/main')
        out = self.run_tool(only_pr=5)
        rec = self.read_state()['prs']['5']
        self.assertEqual((r.branch('pr5'), rec['against'], rec['kind']), (merged, main_c, 'content'), out)
        self.assertIn('u.txt', rec['refused'])

    def test_an_own_path_main_renamed_is_never_paired_with_a_stray_file(self):
        """main renamed app.txt to app_r.txt, which already has the PR's change (not stray), and added s.txt, a near
        copy of app.txt; the head's s.txt carries a line main does not have. Whether app_r.txt is git's best match
        for app.txt (s.txt changed in 3 lines) or s.txt is (1 line), s.txt stays stray and nothing is pushed (with
        only the stray paths as rename targets, app.txt was paired with s.txt and the head pushed)."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        main_a, main_b, p5, _ = self.landing()
        app = r.show(main_a, 'app.txt') + '\n'
        for near in (app.replace('a4', 'a4 s').replace('a5', 'a5 s').replace('a6', 'a6 s'), app.replace('a5', 'a5 s')):
            main_c = r.commit({'app.txt': None, 'app_r.txt': r.show(p5, 'app.txt') + '\n', 's.txt': near},
                              'main renames app.txt', parent=main_b)
            r.g('push', '-q', '-f', 'origin', f'{main_c}:refs/heads/main')
            t = r.commit({'s.txt': near.replace('a7', 'a7 old')}, 'tree only', parent=main_c)
            merged = r.g('commit-tree', f'{t}^{{tree}}', '-p', p5, '-p', main_c, '-m', 'Merge main into pr5')
            r.push_pr(5, merged)
            out = self.run_tool(only_pr=5)
            rec = self.read_state()['prs']['5']
            self.assertEqual((r.branch('pr5'), rec['result'], rec.get('kind')), (merged, 'refused', 'content'), out)
            self.assertIn('s.txt', rec['refused'])

    def test_no_caller_git_variable_reaches_the_tools_git(self):
        """Every GIT_* variable of the caller is unset for the tool's git, not only a list of known ones: a trace
        file (GIT_TRACE) and a shallow file (GIT_SHALLOW_FILE: commits read as having no parents) change nothing."""
        r = self.repo
        r.catch_up()
        self.mergeable = {1: 'CONFLICTING'}
        heads = {1: r.branch('pr1')}
        trace = os.path.join(self.tmp, 'trace.log')
        shallow = os.path.join(self.tmp, 'shallow')
        with open(shallow, 'w') as f:
            f.write(r.new_main + '\n' + r.pr_heads[1] + '\n')
        with mock.patch.dict(os.environ, {'GIT_TRACE': trace, 'GIT_SHALLOW_FILE': shallow}):
            out = self.run_tool(heads=heads)
        head = r.branch('pr1')
        self.assertFalse(os.path.exists(trace), out)
        self.assertEqual(r.og('rev-list', '--parents', '-n', '1', head).split()[1:], [r.new_main], out)
        self.assertIn('tA', r.show(head, '.github/fork-ci-tests.txt'))

    def test_no_own_change_is_refused_before_the_content_check_which_a_dry_run_skips(self):
        """A PR whose replay is main ends as the "no own change" refusal even when the content check would fail
        (it is not run); a dry run never runs the content check (its rename diff fetches blobs)."""
        r = self.repo
        main_a, _, _, _ = self.landing()
        r.push_pr(7, main_a)
        self.mergeable = {7: 'CONFLICTING'}
        ran = []

        class Broken(cu.Tool):
            def stray_paths(self, *a):
                ran.append(self.dry)
                raise RuntimeError('content check broke')
        out = self.run_tool(tool_cls=Broken)
        rec = self.read_state()['prs'].get('7', {})
        self.assertEqual((rec.get('result'), rec.get('kind'), ran), ('refused', 'no own change', []), out)
        r2 = self.repo
        p9 = r2.commit({'app.txt': lines('a1', 'a2 by D', *APP[2:])}, 'D', parent=main_a)
        r2.push_pr(9, p9)
        self.mergeable = {9: 'CONFLICTING'}
        self.list_prs()
        cfg, c = cu.load_config(self.cfg_path)
        tool = Broken(cfg, c, dry=True, out=[])
        with mock.patch('builtins.print'):
            tool.run(only_pr=9)
        self.assertEqual((ran, r2.branch('pr9')), ([], p9), tool.out)
        self.assertTrue(any('would push' in x for x in tool.out), tool.out)

    def test_committer_identity_ignores_include_if_of_the_callers_directory(self):
        """`--pr` run from inside a checkout whose includeIf gives another identity: the committer is still the
        host's plain global one (the identity is read outside any repository)."""
        r = self.repo
        r.catch_up()
        for k in ('GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL', 'EMAIL'):
            old = os.environ.pop(k, None)
            self.addCleanup(lambda k=k, old=old: old is not None and os.environ.__setitem__(k, old))
        with open(os.path.join(self.tmp, '.gitconfig'), 'w') as f:
            f.write(f'[user]\n\tname = Pub\n\temail = pub@example.invalid\n'
                    f'[includeIf "gitdir:{r.work}/"]\n\tpath = work.inc\n')
        with open(os.path.join(self.tmp, 'work.inc'), 'w') as f:
            f.write('[user]\n\tname = Work\n\temail = work@example.invalid\n')
        self.mergeable = {1: 'CONFLICTING'}
        here = os.getcwd()
        os.chdir(r.work)
        try:
            out = self.run_tool(only_pr=1)
        finally:
            os.chdir(here)
        head = r.branch('pr1')
        self.assertNotEqual(head, r.pr_heads[1], out)
        self.assertEqual(r.og('log', '-1', '--format=%cn <%ce>', head), 'Pub <pub@example.invalid>')

    def test_inherited_git_config_and_identity_env_do_not_apply(self):
        """GIT_CONFIG_COUNT/KEY/VALUE (here a url.insteadOf that sends fetch and push elsewhere) and
        GIT_COMMITTER_* in the caller's environment reach none of the tool's git calls: the committer is the checked
        user.email."""
        r = self.repo
        r.catch_up()
        with open(os.path.join(self.tmp, '.gitconfig'), 'w') as f:
            f.write('[user]\n\tname = Cfg\n\temail = cfg@example.invalid\n')
        self.mergeable = {1: 'CONFLICTING'}
        env = {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': f'url.{self.tmp}/nowhere.git.insteadOf',
               'GIT_CONFIG_VALUE_0': r.origin, 'GIT_CONFIG_PARAMETERS': "'remote.origin.url'='/nowhere'",
               'GIT_COMMITTER_NAME': 'Env', 'GIT_COMMITTER_EMAIL': 'env@example.invalid'}
        with mock.patch.dict(os.environ, env):
            out = self.run_tool()
        head = r.branch('pr1')
        self.assertNotEqual(head, r.pr_heads[1], out)
        self.assertEqual(r.og('log', '-1', '--format=%cn <%ce>', head), 'Cfg <cfg@example.invalid>')

    def test_a_git_timeout_is_an_error_of_that_pr_only(self):
        """A git call that times out stops that PR only (recorded as its error, tried again next run); the run goes
        on to the next PR and ends normally."""
        r = self.repo
        r.catch_up()
        real = subprocess.run
        slow = r.pr_heads[1]

        def run(cmd, *a, **kw):
            if isinstance(cmd, list) and 'merge-tree' in cmd and slow in cmd:
                raise subprocess.TimeoutExpired(cmd, kw.get('timeout'))
            return real(cmd, *a, **kw)
        with mock.patch.object(cu.subprocess, 'run', run):
            out = self.run_tool()
        self.assertEqual(self.code, 0, out)
        self.assertEqual(r.branch('pr1'), slow, out)
        st = self.read_state()
        self.assertIn('timed out', st['errors']['1']['error'])
        self.assertEqual(st['prs']['2']['result'], 'queued', out)   # the next PR was still handled
        self.assertEqual(st['tags'][TAG]['state'], 'pending')

    def test_a_kept_writer_whose_head_moved_is_dropped(self):
        """A `keepWhenMergeable` writer whose PR got a new head (still MERGEABLE) is dropped, not started on the
        old head."""
        r = self.repo
        self.mergeable = {5: 'MERGEABLE'}
        _, main_b, p5, _ = self.landing()
        resolved = r.commit({'app.txt': r.show(p5, 'app.txt')}, 'tree only', parent=main_b)
        merged = r.g('commit-tree', f'{resolved}^{{tree}}', '-p', p5, '-p', main_b, '-m', 'Merge main into pr5')
        r.push_pr(5, merged)
        main_c = r.commit({'app.txt': lines('a1', 'a2 main', *APP[2:])}, 'main changes a2', parent=main_b)
        r.g('push', '-q', '-f', 'origin', f'{main_c}:refs/heads/main')
        out = self.run_tool(only_pr=5)
        self.assertEqual(len(self.ours(5)), 1, out)
        r.push_pr(5, r.commit({'more.txt': 'more\n'}, 'P more', parent=merged))
        out = self.run_tool()
        self.assertEqual(self.ours(5), [], out)
        self.assertNotIn('5', self.read_state()['prs'])

    def test_errors_of_closed_or_skipped_prs_are_dropped_and_never_posted(self):
        """An error report still due (its comment failed) is not posted once the PR is closed or skipped (a draft),
        and its `errors` entry goes."""
        r = self.repo
        r.catch_up()

        class Broken(cu.Tool):
            def git(self, *args, **kw):
                if args[:1] == ('merge-base',) and '--is-ancestor' not in args:
                    return subprocess.CompletedProcess(args, 128, '', 'fatal: bad object')
                return super().git(*args, **kw)
        t0 = datetime.datetime.now(UTC)
        self.run_tool(now=t0, tool_cls=Broken)
        with open(os.path.join(self.gh_dir, 'comment-fails'), 'w') as f:
            f.write('99')
        self.run_tool(now=t0 + datetime.timedelta(hours=7), tool_cls=Broken)
        errs = self.read_state()['errors']
        self.assertEqual(sorted(n for n, e in errs.items() if e.get('due') and e['reported'] is False), ['1', '2'])
        os.remove(os.path.join(self.gh_dir, 'comment-fails'))
        self.mergeable = {2: 'CONFLICTING'}   # 1 closed
        self.drafts = {2}
        out = self.run_tool(now=t0 + datetime.timedelta(hours=8))
        self.assertEqual(self.comments(), [], out)
        self.assertEqual(self.read_state().get('errors'), {}, out)


class WithoutAttributes(Base):
    attrs = False

    def test_without_union_the_list_conflict_needs_a_writer(self):
        self.repo.catch_up()
        self.run_tool()
        self.assertEqual(self.repo.branch('pr1'), self.repo.pr_heads[1])
        self.assertEqual(self.read_state()['prs']['1']['files'], ['.github/fork-ci-tests.txt'])


if __name__ == '__main__':
    unittest.main()
