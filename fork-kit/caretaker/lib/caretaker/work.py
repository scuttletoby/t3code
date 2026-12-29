"""Who works on what: the slot filler's queue and its started tasks that T3 still lists as live, plus T3's live
children whose title names the pull request. Read the same way catch-up-rebase and the filler's fix-red read it
(fork-kit/slot-filler/README.md, "Red PRs": "Nobody works on it").

When T3 cannot be asked, nothing is known: `names()` answers "unknown", and the caretaker starts no writer for
anybody (fail closed)."""
import json, os, re

QUEUE_DIRS = ('', 'held', 'held-pacing', 'held-neon', 'held-offline', 'held-after-writer', 'parked')
EXTRA_PARENTS = 32
BRIEF_MAX = 200_000
# slot-filler's TEMPLATE_FIELD_RE leaves shell variables alone.
TEMPLATE_FIELD = re.compile(r'(?<!\$)\{([A-Za-z_][A-Za-z0-9_]{0,63})\}')


def _stamp(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _num_re(n):
    return re.compile(r'(?:#|\bPR ?#?|pull/)%d\b' % n)


def _id_names(iid, n):
    return str(n) in re.split(r'[-_.]', str(iid or ''))


def _same(a, b):
    return (a or '').lower() == (b or '').lower()


class Work:
    def __init__(self, queue_dir=None, default_repo=None, parents=(), t3=None, backlog_dir=None,
                 brief_templates=None):
        self.queue_dir = queue_dir
        self.backlog_dir = backlog_dir
        self.brief_templates = brief_templates
        self.folders = {}
        if queue_dir:
            self.folders = {sub or 'queue': os.path.join(queue_dir, sub) if sub else queue_dir for sub in QUEUE_DIRS}
            self.folders['backlog'] = backlog_dir or os.path.join(os.path.dirname(queue_dir.rstrip('/')), 'backlog')
            self.folders['started'] = os.path.join(queue_dir, 'started')
        self.default_repo = default_repo
        self.parents = list(parents)
        self.t3 = t3
        self.items = []        # (where, path, item)
        self.started = []      # live or not known to have ended
        self.uncertain = set()
        self.stamps = None
        self._files = {}
        self.live = None       # {taskId}: None = T3 could not be asked
        self.live_titles = []
        self.live_envs = set()     # linked machines (T3 environment ids) a live child runs on
        self.error = None
        self._briefs = {}
        self.gaps = []     # what was not read, including briefs read later
        self._brief_errors = {}

    def refresh(self):
        return Work(self.queue_dir, self.default_repo, self.parents, self.t3, self.backlog_dir,
                    self.brief_templates).load()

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
            if not name.endswith('.json'):
                continue
            path = os.path.join(folder, name)
            try:
                with open(path, encoding='utf-8') as f:
                    stamp = _stamp(os.fstat(f.fileno()))
                    item = json.load(f)
            except (OSError, ValueError):
                item = None
            if isinstance(item, dict):
                yield path, item, stamp
            else:
                self.gaps.append(f'{name} not read')

    def work_stamps(self):
        """The filler publishes items by rename. Include missing folders so their creation counts too."""
        stamps = {}
        for folder in self.folders.values():
            try:
                st = os.stat(folder)
            except FileNotFoundError:
                continue
            if not os.access(folder, os.R_OK | os.X_OK):
                raise PermissionError(f'cannot read {folder}')
            stamps[folder] = _stamp(st)
        return stamps

    def unchanged(self, planned=None):
        """Under the filler lock, check membership and the files behind the active work we actually read."""
        # A branch also needs the pre-archive view, even if a new start has already ended.
        if planned and (planned.stamps != self.stamps or planned._files != self._files):
            return False
        return self.stamps == self.work_stamps() and all(
            _stamp(os.stat(path)) == stamp and os.access(path, os.R_OK) for path, stamp in self._files.items()
        )

    def load(self):
        starts = []
        if self.queue_dir:
            try:
                self.stamps = self.work_stamps()
                for where, folder in self.folders.items():
                    for path, item, stamp in self._entries(folder):
                        if where == 'started':
                            starts.append((path, item, stamp))
                        else:
                            self._files[path] = stamp
                            self.items.append((where, path, item))
                if self.stamps != self.work_stamps():
                    self.gaps.append('slot filler work changed during the read')
            except OSError as e:
                self.gaps.append(f'slot filler work unreadable: {e}')
        if self.t3 is None:
            self.live = None
            self.error = 'no T3 server configured'
            return self
        live, titles, envs = set(), [], set()
        try:
            # A single parent can have thousands of starts. Ask once, newest extra parents first.
            parents = list(dict.fromkeys(self.parents))
            latest = {}
            for _path, it, _version in starts:
                parent = it.get('parentThreadId')
                if isinstance(parent, str) and parent and parent not in parents:
                    latest[parent] = max(latest.get(parent, ''), str(it.get('startedAt') or ''))
            extra = sorted(latest, key=latest.get, reverse=True)
            parents.extend(extra[:EXTRA_PARENTS])
            self.uncertain.update(extra[EXTRA_PARENTS:])  # only their started items are known
            for parent in parents:
                data = self.t3.children(parent)
                if data.get('state') == 'refused' and (
                    data.get('code') != 'parent_missing' or not isinstance(data.get('children'), list)
                ):
                    self.uncertain.add(parent)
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
            for _path, it, _version in starts:
                parent = it.get('parentThreadId')
                if isinstance(parent, str) and parent in self.uncertain:
                    if it.get('taskId'):
                        live.add(it['taskId'])
                    titles.append(str(it.get('title') or ''))
        except Exception as e:  # T3 down, a token it refuses: nothing is known
            self.error = f'T3 not readable: {e}'
            self.live = None
            return self
        self.live, self.live_titles, self.live_envs = live, titles, envs
        # Only live or uncertain tasks contribute briefs. Do not stat the entire history for every ref.
        for path, item, stamp in starts:
            if not item.get('taskId') or item['taskId'] in live:
                self.started.append(item)
                self._files[path] = stamp
        if not self.parents:
            self.gaps.append('no T3 parents configured')
        # A queue or parent gap affects every repo. Brief errors only affect writers in the item's repo.
        self._load_gap = self.gaps[0] if self.gaps else None
        return self

    def _read_brief(self, path, errors):
        if not path:
            return ''
        if not isinstance(path, str):
            errors.append('a brief path is not text')
            return ''
        if path not in self._briefs:
            try:
                with open(path, encoding='utf-8') as f:
                    self._files.setdefault(path, _stamp(os.fstat(f.fileno())))
                    text = f.read(BRIEF_MAX + 1)
                    if len(text) > BRIEF_MAX:
                        self._brief_errors[path] = f'brief {os.path.basename(path)} is over {BRIEF_MAX} characters'
                    self._briefs[path] = text[:BRIEF_MAX]
            except (OSError, ValueError) as e:
                self._brief_errors[path] = f'brief {os.path.basename(path)}: {getattr(e, "strerror", None) or e}'
                self._briefs[path] = ''
        if path in self._brief_errors:
            errors.append(self._brief_errors[path])
        return self._briefs[path]

    def _brief(self, it, errors=None, started=False):
        errors = self.gaps if errors is None else errors
        templated = 'template' in it or 'vars' in it
        if started or not templated:  # a started task keeps the brief it got at launch
            path = it.get('brief')
            if templated and not path:
                errors.append('started task missing its rendered brief')
            if not started and isinstance(path, str):
                path = os.path.expanduser(os.path.expandvars(path))
            return self._read_brief(path, errors)
        name, given = it.get('template'), it.get('vars', {})
        if not (
            self.brief_templates
            and os.path.isabs(self.brief_templates)
            and isinstance(name, str)
            and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name)
            and isinstance(given, dict)
            and all(type(v) in (str, int) for v in given.values())
        ):
            errors.append('cannot resolve brief template')
            return ''
        text = self._read_brief(os.path.join(self.brief_templates, name + '.md'), errors)
        fields = TEMPLATE_FIELD.findall(text)
        if not text.strip() or len(text) > 100_000 or set(fields) != given.keys():
            errors.append(f'cannot render brief template {name}')
            return ''
        values = {k: str(v) for k, v in given.items()}
        if sum(len(values[k]) for k in fields) > BRIEF_MAX:
            errors.append(f'brief template {name} too large')
            return ''
        return TEMPLATE_FIELD.sub(lambda m: values[m[1]], text)

    def _item_names(self, it, repo, n, errors, started=False):
        owner = it.get('repo') or self.default_repo
        if owner and not _same(owner, repo):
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
        return bool(rx.search(self._brief(it, errors, started) + '\n' + str(it.get('prompt') or '')))

    def names(self, repo, n):
        """Why somebody works on repo#n, [] if nobody does, or ['unknown: ...'] on incomplete reads."""
        if self.live is None:
            return [f'unknown: {self.error}']
        why, errors = [], []
        for where, _p, it in self.items:
            if it.get('kind') == 'lens':
                continue
            if self._item_names(it, repo, n, errors):
                why.append(f'{where} item {it.get("id")}')
        for it in self.started:
            # An untracked start still protects refs, but only counts as a writer if its parent is uncertain.
            parent = it.get('parentThreadId')
            active = it.get('taskId') in self.live or (isinstance(parent, str) and parent in self.uncertain)
            if active and it.get('kind') != 'lens' and self._item_names(it, repo, n, errors, started=True):
                why.append(f'live task {it.get("id")}')
        rx = _num_re(n)
        for t in self.live_titles:
            if rx.search(t):
                why.append(f'live child "{t[:60]}"')
        if not why and (self._load_gap or errors):
            return [f'unknown: {self._load_gap or errors[0]}']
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
