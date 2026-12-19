"""Who works on what: the slot filler's queue and its started tasks that T3 still lists as live, plus T3's live
children whose title names the pull request. Read the same way catch-up-rebase and the filler's fix-red read it
(fork-kit/slot-filler/README.md, "Red PRs": "Nobody works on it").

When T3 cannot be asked, nothing is known: `names()` answers "unknown", and the caretaker starts no writer for
anybody (fail closed)."""
import glob, json, os, re, time

QUEUE_DIRS = ('', 'held', 'held-pacing', 'held-neon', 'held-offline', 'held-after-writer', 'parked')
STARTED_DAYS = 14
BRIEF_MAX = 200_000


def _num_re(n):
    return re.compile(r'(?:#|\bPR ?#?|pull/)%d\b' % n)


def _id_names(iid, n):
    return str(n) in re.split(r'[-_.]', str(iid or ''))


def _same(a, b):
    return (a or '').lower() == (b or '').lower()


class Work:
    def __init__(self, queue_dir=None, default_repo=None, parents=(), t3=None, now=time.time):
        self.queue_dir = queue_dir
        self.default_repo = default_repo
        self.parents = list(parents)
        self.t3 = t3
        self.now = now
        self.items = []        # (where, item)
        self.started = []      # started records of the last STARTED_DAYS
        self.live = None       # {taskId}: None = T3 could not be asked
        self.live_titles = []
        self.live_envs = set()     # linked machines (T3 environment ids) a live child runs on
        self.error = None
        self._briefs = {}

    def load(self):
        if self.queue_dir and os.path.isdir(self.queue_dir):
            for sub in QUEUE_DIRS:
                for p in sorted(glob.glob(os.path.join(self.queue_dir, sub, '*.json'))):
                    it = _read(p)
                    if isinstance(it, dict):
                        self.items.append((sub or 'queue', p, it))
            back = os.path.join(os.path.dirname(self.queue_dir.rstrip('/')), 'backlog')
            for p in sorted(glob.glob(os.path.join(back, '*.json'))):
                it = _read(p)
                if isinstance(it, dict):
                    self.items.append(('backlog', p, it))
            cutoff = self.now() - STARTED_DAYS * 86400
            for p in glob.glob(os.path.join(self.queue_dir, 'started', '*.json')):
                try:
                    if os.path.getmtime(p) < cutoff:
                        continue
                except OSError:
                    continue
                it = _read(p)
                if isinstance(it, dict):
                    self.started.append(it)
        if self.t3 is None:
            self.live = None
            self.error = 'no T3 server configured'
            return self
        live, titles, envs = set(), [], set()
        try:
            for parent in self.parents:
                data = self.t3.children(parent)
                for k in data.get('children') or []:
                    if k.get('live'):
                        live.add(k.get('taskId'))
                        titles.append(k.get('title') or '')
                        if k.get('environmentId'):
                            envs.add(k['environmentId'])
        except Exception as e:      # T3 down, a token it refuses: nothing is known
            self.error = f'T3 not readable: {e}'
            self.live = None
            return self
        self.live, self.live_titles, self.live_envs = live, titles, envs
        return self

    def _brief(self, path):
        if not path or not isinstance(path, str):
            return ''
        if path not in self._briefs:
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    self._briefs[path] = f.read(BRIEF_MAX)
            except OSError:
                self._briefs[path] = ''
        return self._briefs[path]

    def _item_names(self, it, repo, n, read_brief=True):
        if not _same(it.get('repo') or self.default_repo, repo):
            return False
        ready = it.get('readyWhen') if isinstance(it.get('readyWhen'), dict) else {}
        if it.get('pr') == n or n in (it.get('prs') or []):
            return True
        if ready.get('pr') == n and ready.get('type') != 'pr-merged':
            return True
        auto = it.get('autostep') if isinstance(it.get('autostep'), dict) else {}
        if auto.get('pr') == n:
            return True
        if _id_names(it.get('id'), n):
            return True
        rx = _num_re(n)
        if rx.search(str(it.get('title') or '')):
            return True
        return bool(read_brief and rx.search(self._brief(it.get('brief')) + str(it.get('prompt') or '')))

    def names(self, repo, n):
        """Why somebody works on repo#n: a list of short reasons ([] = nobody); ['unknown: ...'] when T3 could
        not be asked."""
        if self.live is None:
            return [f'unknown: {self.error}']
        why = []
        for where, _p, it in self.items:
            if it.get('kind') == 'lens':
                continue
            if self._item_names(it, repo, n):
                why.append(f'{where} item {it.get("id")}')
        for it in self.started:
            if it.get('taskId') in self.live and it.get('kind') != 'lens' and self._item_names(it, repo, n, False):
                why.append(f'live task {it.get("id")}')
        rx = _num_re(n)
        for t in self.live_titles:
            if rx.search(t):
                why.append(f'live child "{t[:60]}"')
        return why

    def queued_for_closed(self, repo):
        """Queue items (not started; writers only) that name exactly one pull request of `repo` by their `pr`
        field and do not wait for a merge: [(path, item, pr)]. The caller cancels those whose PR finished before
        the item was written."""
        out = []
        for where, p, it in self.items:
            if where == 'backlog' or it.get('kind') != 'writer' or not isinstance(it.get('pr'), int):
                continue
            if it.get('prs') or it.get('waitsFor') or it.get('repeat'):
                continue
            ready = it.get('readyWhen') if isinstance(it.get('readyWhen'), dict) else {}
            if ready.get('type') == 'pr-merged':
                continue
            if not _same(it.get('repo') or self.default_repo, repo):
                continue
            out.append((p, it, it['pr']))
        return out


def _read(p):
    try:
        with open(p) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
