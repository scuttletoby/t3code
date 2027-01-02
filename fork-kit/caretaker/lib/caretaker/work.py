"""Who works on what: the slot filler's queue and started tasks, including make-room pauses, plus T3's live
children whose title names the pull request. Read the same way catch-up-rebase and the filler's fix-red read it
(fork-kit/slot-filler/README.md, "Red PRs": "Nobody works on it").

When T3 cannot be asked, nothing is known: `names()` answers "unknown", and the caretaker starts no writer for
anybody (fail closed)."""
import ctypes, json, os, re, select, weakref

import filler_work

QUEUE_DIRS = ('', 'held', 'held-pacing', 'held-neon', 'held-offline', 'held-after-writer', 'parked')
EXTRA_PARENTS = 32
BRIEF_MAX = 200_000


def _num_re(n):
    return re.compile(r'(?:#|\bPR ?#?|pull/)%d\b' % n)


def _id_names(iid, n):
    return str(n) in re.split(r'[-_.]', str(iid or ''))


def _same(a, b):
    return isinstance(a, str) and isinstance(b, str) and a.lower() == b.lower()


def _valid_pr_fields(item):
    prs = item.get('prs', [])
    if not isinstance(prs, list) or any(type(n) is not int or n <= 0 for n in prs):
        return False
    for row in (item, item.get('readyWhen', {}), item.get('autostep', {})):
        if not isinstance(row, dict) or ('pr' in row and (type(row['pr']) is not int or row['pr'] <= 0)):
            return False
    return True


def _watch_starts(work, folder):
    """Watch before listing. Never drain the queue: edits, overflow and watch loss all invalidate the read."""
    try:
        libc = ctypes.CDLL(None)
        fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        if fd < 0:
            return None
        weakref.finalize(work, os.close, fd)
        # Linux inotify.h. Directory stamps cover membership changes as well.
        modify, attrib, close_write = 0x02, 0x04, 0x08
        delete_self, move_self, only_dir = 0x400, 0x800, 0x01000000
        mask = modify | attrib | close_write | delete_self | move_self | only_dir
        if libc.inotify_add_watch(fd, os.fsencode(folder), mask) < 0:
            return None
        events = select.poll()
        events.register(fd, select.POLLIN)
        return events
    except (AttributeError, OSError):
        return None


class Work:
    def __init__(
        self,
        queue_dir=None,
        default_repo=None,
        parents=(),
        t3=None,
        backlog_dir=None,
        brief_templates=None,
        state_dir=None,
        config_source=None,
    ):
        self.config_source = config_source
        self.queue_dir = queue_dir
        self.state_dir = state_dir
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
        self._ended = {}
        self._watch = None
        self._inline = {}
        self._bad_prs = set()
        self.live = None       # {taskId}: None = T3 could not be asked
        self.live_titles = []
        self.live_envs = set()     # linked machines (T3 environment ids) a live child runs on
        self.error = None
        self._briefs = {}
        self._instructions = {}
        self.gaps = []     # what was not read, including briefs read later
        self._brief_errors = {}

    def refresh(self):
        return Work(
            self.queue_dir,
            self.default_repo,
            self.parents,
            self.t3,
            self.backlog_dir,
            self.brief_templates,
            self.state_dir,
            self.config_source,
        ).load()

    def _entries(self, folder):
        try:
            with os.scandir(folder) as entries:
                names = sorted((e.name, e.is_symlink()) for e in entries if e.name.endswith('.json'))
        except FileNotFoundError:
            if folder == self.queue_dir:
                self.gaps.append('the queue folder is missing')
            return
        except OSError as e:
            self.gaps.append(f'{os.path.basename(folder)}: {e.strerror or e}')
            return
        for name, symlink in names:
            path = os.path.join(folder, name)
            try:
                with open(path, encoding='utf-8') as f:
                    st = os.fstat(f.fileno())
                    stamp = filler_work.stamp(st)
                    # A directory watch cannot see edits through another name for the same file.
                    if folder == self.folders['started'] and (st.st_nlink != 1 or symlink):
                        self._files[path] = stamp
                    item = json.load(f)
            except (OSError, ValueError, RecursionError):
                item = None
            if isinstance(item, dict):
                yield path, item, stamp
            else:
                self.gaps.append(f'{name} not read')

    def _routable(self, item):
        # Bad repository data affects everyone. Bad PR metadata affects pruning and that repo's writers.
        repo = item.get('repo', self.default_repo)
        if ('repo' in item or repo is not None) and not (
            isinstance(repo, str) and filler_work.ITEM_REPO_RE.fullmatch(repo)
        ):
            self.gaps.append('invalid work repository')
            return False
        if not _valid_pr_fields(item):
            self._bad_prs.add(repo.lower() if repo else None)
            return False
        return True

    def work_stamps(self):
        """The filler publishes items by rename. Include missing folders so their creation counts too."""
        return {p: filler_work.version(p, directory=True) for p in self.folders.values()}

    def unchanged(self, planned=None):
        """Under the filler lock, check membership and the files behind the active work we actually read."""
        # A branch also needs the pre-archive view, even if a new start has already ended.
        if planned and (planned.stamps != self.stamps or planned._files != self._files or not planned._history_ok()):
            return False
        return filler_work.unchanged(self.stamps, self._files) and self._history_ok()

    def _history_ok(self):
        # Never rescan all ended starts per ref. If we could not monitor them, defer pruning.
        return not self._ended or (self._watch is not None and not self._watch.poll(0))

    def writer_condition(self):
        """A separate add process can check identity stamps once per writer, without reading ended briefs."""
        return {'folders': self.stamps, 'files': self._files, 'ended': self._ended}

    def load(self):
        starts, stopped = [], {}
        if self.queue_dir:
            try:
                if self.config_source:
                    config = filler_work.read_input(self.config_source, self._files, as_json=True)
                    parked = filler_work.parked_dirs(config)
                    for key, expected in (('queueDir', self.queue_dir), ('stateDir', self.state_dir)):
                        value = config.get(key)
                        if not isinstance(value, str) or os.path.realpath(
                            os.path.expanduser(os.path.expandvars(value))
                        ) != os.path.realpath(expected):
                            raise ValueError(f'wrong filler {key}')
                    for i, directory in enumerate(parked):
                        self.folders[f'parked {i + 1}'] = directory
                self.stamps = self.work_stamps()
                started = self.folders['started']
                if self.stamps[started] is not None:
                    self._watch = _watch_starts(self, started)
                if self.state_dir:
                    room = os.path.join(self.state_dir, filler_work.ROOM_FILE)
                    stopped = filler_work.stopped_tasks(filler_work.read_rooms(room, self._files))
                seen = set()
                for where, folder in self.folders.items():
                    # Stamp every name, including missing paths and aliases that might be retargeted later.
                    stamp = self.stamps[folder]
                    if stamp and tuple(stamp[:2]) in seen:
                        continue
                    if stamp:
                        seen.add(tuple(stamp[:2]))
                    for path, item, stamp in self._entries(folder):
                        if where == 'started':
                            if 'taskId' in item and not (isinstance(item['taskId'], str) and item['taskId'].strip()):
                                self.gaps.append('invalid started task id')
                                continue
                            starts.append((path, item, stamp))
                        else:
                            self._files[path] = stamp
                            if self._routable(item):
                                self.items.append((where, path, item))
                if self.stamps != self.work_stamps():
                    self.gaps.append('slot filler work changed during the read')
            except (OSError, ValueError) as e:
                self.gaps.append(f'slot filler work unreadable: {e}')
        if self.t3 is None:
            self.live = None
            self.error = 'no T3 server configured'
            return self
        live = set(stopped)
        titles, envs = [rec['title'] for rec in stopped.values()], set()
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
                    if k['live'] or k['taskId'] in stopped:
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
                self._files[path] = stamp
                if not self._routable(item):
                    continue
                self.started.append(item)
                if 'inlineSha256' in item:
                    self._inline[id(item)] = path
            elif path not in self._files:
                self._ended[path] = stamp
        if not self.parents:
            self.gaps.append('no T3 parents configured')
        self._load_gap = self.gaps[0] if self.gaps else None
        if self._bad_prs:
            self.gaps.append('invalid work PR metadata')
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
                    self._files.setdefault(path, filler_work.stamp(os.fstat(f.fileno())))
                    text = f.read(BRIEF_MAX + 1)
                    if not text:
                        self._brief_errors[path] = f'brief {os.path.basename(path)} is empty'
                    elif len(text) > BRIEF_MAX:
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
            text = self._read_brief(path, errors)
            if (templated and isinstance(path, str) and re.search(r'\.[0-9a-f]{12}\.md$', path)
                    and not path.endswith(filler_work.rendered_suffix(text))):
                errors.append('started task has a changed rendered brief')
            return text
        try:
            if not self.brief_templates or not os.path.isabs(self.brief_templates):
                raise ValueError('cannot resolve brief template')
            _, text, _ = filler_work.template_brief(it, self.brief_templates, self.queue_dir, self._files)
            return text
        except (OSError, ValueError) as e:
            errors.append(str(e))
            return ''

    def instructions(self, it, errors=None, started=False):
        errors = self.gaps if errors is None else errors
        # Item objects live as long as this snapshot. Resolve each only once across all PRs and refs.
        key = id(it)
        if key not in self._instructions:
            gaps = []
            text = self._brief(it, gaps, started) + '\n' + str(it.get('prompt') or '')
            if started and key in self._inline:
                if not it.get('brief'):
                    gaps.append('missing original brief')
                try:
                    text += '\n' + filler_work.read_inline(self._inline[key], it['inlineSha256'], self._files)
                except (OSError, ValueError):
                    gaps.append('missing or changed inline instructions')
            try:
                text += filler_work.owner_instructions(it)
                if not started and self.state_dir and it.get('ownerChoices', {}).get('type') == 'ask-first':
                    text += '\n' + filler_work.pending_answer(it, self.state_dir, self._files)
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                gaps.append('cannot read owner instructions')
            self._instructions[key] = text, gaps
        text, gaps = self._instructions[key]
        errors.extend(gaps)
        return text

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
        return bool(rx.search(self.instructions(it, errors, started)))

    def names(self, repo, n):
        """Why somebody works on repo#n, [] if nobody does, or ['unknown: ...'] on incomplete reads."""
        if self.live is None:
            return [f'unknown: {self.error}']
        if None in self._bad_prs or (isinstance(repo, str) and repo.lower() in self._bad_prs):
            return ['unknown: invalid work PR metadata']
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
