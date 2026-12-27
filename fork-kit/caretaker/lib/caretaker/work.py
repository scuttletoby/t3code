"""Who works on what: the slot filler's queue and its started tasks that T3 still lists as live, plus T3's live
children whose title names the pull request. Read the same way catch-up-rebase and the filler's fix-red read it
(fork-kit/slot-filler/README.md, "Red PRs": "Nobody works on it").

When T3 cannot be asked, nothing is known: `names()` answers "unknown", and the caretaker starts no writer for
anybody (fail closed)."""
import json, os, re

QUEUE_DIRS = ('', 'held', 'held-pacing', 'held-neon', 'held-offline', 'held-after-writer', 'parked')
EXTRA_PARENTS = 32
BRIEF_MAX = 200_000


def _num_re(n):
    return re.compile(r'(?:#|\bPR ?#?|pull/)%d\b' % n)


def _id_names(iid, n):
    return str(n) in re.split(r'[-_.]', str(iid or ''))


def _same(a, b):
    return (a or '').lower() == (b or '').lower()


class Work:
    def __init__(self, queue_dir=None, default_repo=None, parents=(), t3=None):
        self.queue_dir = queue_dir
        self.default_repo = default_repo
        self.parents = list(parents)
        self.t3 = t3
        self.items = []        # (where, item)
        self.started = []
        self.starts = None
        self.live = None       # {taskId}: None = T3 could not be asked
        self.live_titles = []
        self.live_envs = set()     # linked machines (T3 environment ids) a live child runs on
        self.error = None
        self._briefs = {}
        self.gaps = []     # what was not read (pruning tells unreadable work from an empty queue: no tag goes)

    def refresh(self):
        return Work(self.queue_dir, self.default_repo, self.parents, self.t3).load()

    def _entries(self, folder):
        try:
            names = sorted(os.listdir(folder))
        except FileNotFoundError:
            if folder == self.queue_dir:
                self.gaps.append('the queue folder is missing')
            return
        except OSError as e:
            self.gaps.append(f'{os.path.basename(folder)}: {e.strerror or e}')
            return
        for name in names:
            if name.startswith('.') or not name.endswith('.json'):
                continue
            path = os.path.join(folder, name)
            item = _read(path)
            if isinstance(item, dict):
                yield path, item
            else:
                self.gaps.append(f'{name} not read')

    def start_stamp(self):
        """The filler publishes a start by atomic rename into started/, even when reusing an item id."""
        try:
            st = os.stat(os.path.join(self.queue_dir, 'started'))
        except FileNotFoundError:
            return None
        return st.st_ino, st.st_mtime_ns

    def load(self):
        if self.queue_dir and os.path.isdir(self.queue_dir):
            self.starts = self.start_stamp()
            for sub in QUEUE_DIRS:
                for path, item in self._entries(os.path.join(self.queue_dir, sub) if sub else self.queue_dir):
                    self.items.append((sub or 'queue', path, item))
            back = os.path.join(os.path.dirname(self.queue_dir.rstrip('/')), 'backlog')
            self.items.extend(('backlog', path, item) for path, item in self._entries(back))
            self.started.extend(item for _, item in self._entries(os.path.join(self.queue_dir, 'started')))
        elif self.queue_dir:
            self.gaps.append('the queue folder is missing')
        if self.t3 is None:
            self.live = None
            self.error = 'no T3 server configured'
            return self
        live, titles, envs = set(), [], set()
        try:
            # A single parent can have thousands of starts. Ask once, newest extra parents first.
            parents = list(dict.fromkeys(self.parents))
            latest = {}
            for it in self.started:
                parent = it.get('parentThreadId')
                if isinstance(parent, str) and parent and parent not in parents:
                    latest[parent] = max(latest.get(parent, ''), str(it.get('startedAt') or ''))
            extra = sorted(latest, key=latest.get, reverse=True)
            parents.extend(extra[:EXTRA_PARENTS])
            uncertain = set(extra[EXTRA_PARENTS:])     # only their started items are known: they are held below
            for parent in parents:
                data = self.t3.children(parent)
                if data.get('state') == 'refused' and (
                    data.get('code') != 'parent_missing' or not isinstance(data.get('children'), list)
                ):
                    uncertain.add(parent)
                    if parent in self.parents:     # children started by hand under it are unknown
                        self.gaps.append(f'T3 refused the children of parent {parent[:24]}')
                    continue
                if not isinstance(data.get('children'), list):
                    raise ValueError('missing child list')
                for k in data['children']:
                    if not isinstance(k.get('live'), bool) or not k.get('taskId'):
                        raise ValueError('invalid child status')
                    if k['live']:
                        live.add(k.get('taskId'))
                        if not isinstance(k.get('title'), str):
                            self.gaps.append(f'live task {str(k["taskId"])[:24]} has no title')
                        titles.append(str(k.get('title') or ''))
                        if k.get('environmentId'):
                            envs.add(k['environmentId'])
            # No answer for one parent: hold its own items without stopping unrelated work.
            for it in self.started:
                parent = it.get('parentThreadId')
                if isinstance(parent, str) and parent in uncertain:
                    live.add(it.get('taskId'))
                    titles.append(it.get('title') or '')
        except Exception as e:  # T3 down, a token it refuses: nothing is known
            self.error = f'T3 not readable: {e}'
            self.live = None
            return self
        self.live, self.live_titles, self.live_envs = live, titles, envs
        return self

    def _brief(self, path):
        if not path:
            return ''
        if not isinstance(path, str):
            self.gaps.append('a brief path is not text')
            return ''
        if path not in self._briefs:
            try:
                with open(path, encoding='utf-8', errors='replace') as f:
                    text = f.read(BRIEF_MAX + 1)
                    if len(text) > BRIEF_MAX:
                        self.gaps.append(f'brief {os.path.basename(path)} is over {BRIEF_MAX} characters')
                    self._briefs[path] = text[:BRIEF_MAX]
            except (OSError, ValueError) as e:
                self.gaps.append(f'brief {os.path.basename(path)}: {getattr(e, "strerror", None) or e}')
                self._briefs[path] = ''
        return self._briefs[path]

    def _item_names(self, it, repo, n):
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
        return bool(rx.search(self._brief(it.get('brief')) + str(it.get('prompt') or '')))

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
            if it.get('taskId') in self.live and it.get('kind') != 'lens' and self._item_names(it, repo, n):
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
