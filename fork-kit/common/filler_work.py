"""Slot filler inputs shared with the caretaker. A missing optional file is part of a snapshot too."""

import hashlib
import json
import os
import re
import stat

ROOM_FILE = 'room.json'
MAX_INLINE = 100_000
TEMPLATE_FIELD_RE = re.compile(r'(?<!\$)\{([A-Za-z_][A-Za-z0-9_]{0,63})\}')
ITEM_REPO_RE = re.compile(r'^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$')


def inline_path(start):
    # Derive from the actual record, never a path or id supplied by a queue item.
    return os.path.join(os.path.dirname(os.path.dirname(start)), 'inline', os.path.basename(start)[:-5] + '.txt')


def parked_dirs(config):
    """The filler and the caretaker expand retire.dirs from the same configuration."""
    if not isinstance(config, dict) or not isinstance(config.get('retire', {}), dict):
        raise ValueError('invalid slot filler configuration')
    dirs = config.get('retire', {}).get('dirs', [])
    if not isinstance(dirs, list) or not all(isinstance(d, str) and d.strip() for d in dirs):
        raise ValueError('invalid parked folders')
    return [os.path.expanduser(os.path.expandvars(d)) for d in dirs]


def covers_parked(config, folders, files):
    """An old caretaker may have omitted parked work. Verify coverage before accepting its stamps."""
    checked = set()
    for folder in parked_dirs(config):
        if folder not in folders:
            return False
        if folders[folder] is None or tuple(folders[folder]) in checked:
            continue
        checked.add(tuple(folders[folder]))
        # Work reads each directory under just one of its aliases.
        aliases = [p for p, stamp in folders.items() if stamp == folders[folder]]
        if os.path.join(config['queueDir'], 'started') in aliases:
            continue  # Covered separately, including discarded history.
        for name in os.listdir(folder):
            if name.endswith('.json') and not any(os.path.join(p, name) in files for p in aliases):
                return False
    return True


def launch_pending(state):
    folder = os.path.join(state, 'inflight')
    if version(folder, directory=True) is None:
        return False
    return any(n.endswith('.json') for n in os.listdir(folder))


def stamp(st):
    # Lists survive the JSON round trip to slot-filler add.
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def version(path, directory=False):
    try:
        st = os.stat(path)
    except FileNotFoundError:
        # A dangling symlink is unreadable, not an absent optional file.
        try:
            os.lstat(path)
        except FileNotFoundError:
            return None
        raise
    if not (stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)):
        raise OSError(f'unexpected file type: {path}')
    if not os.access(path, os.R_OK | (os.X_OK if directory else 0)):
        raise PermissionError(f'cannot read {path}')
    return stamp(st)


def unchanged(folders, files):
    return all(version(path, directory=True) == old for path, old in folders.items()) and all(
        version(path) == old for path, old in files.items()
    )


def read_input(path, versions, *, optional=False, as_json=False, limit=MAX_INLINE, newline=None):
    old = version(path)
    if versions is not None and versions.setdefault(path, old) != old:
        raise OSError(f'{path} changed while reading')
    if optional and old is None:
        return {} if as_json else None
    with open(path, encoding='utf-8', newline=newline) as f:
        if stamp(os.fstat(f.fileno())) != old:
            raise OSError(f'{path} changed while reading')
        if as_json:
            try:
                return json.load(f)
            except RecursionError as e:
                raise ValueError('JSON is nested too deeply') from e
        return f.read(limit + 1)


def read_inline(start, digest, versions=None):
    # Allow room for the launch wrapper and owner instructions beyond the inline brief limit.
    limit = 2 * MAX_INLINE
    text = read_input(inline_path(start), versions, limit=limit, newline='')
    if not text or len(text) > limit or hashlib.sha256(text.encode()).hexdigest() != digest:
        raise ValueError('missing or changed inline instructions')
    return text


def read_rooms(path, versions=None):
    """Only absence means no stopped jobs. A broken record must never look like an empty list."""
    rooms = read_input(path, versions, optional=True, as_json=True)
    if not isinstance(rooms, dict):
        raise ValueError('expected a host map')
    for room in rooms.values():
        if not (
            isinstance(room, dict)
            and isinstance(room.get('held'), bool)
            and isinstance(room.get('release'), list)
            and all(isinstance(s, str) for s in room['release'])
            and (
                type(room.get('floorMb')) is int
                or (isinstance(room.get('floorMb'), float) and room['floorMb'].is_integer())
            )
            and room['floorMb'] >= 0
            and isinstance(room.get('stopped'), list)
        ):
            raise ValueError('invalid room')
        for rec in room['stopped']:
            if not (
                isinstance(rec, dict)
                and (
                    'continuedTaskId' not in rec
                    or (isinstance(rec['continuedTaskId'], str) and rec['continuedTaskId'].strip())
                )
                and all(
                    isinstance(rec.get(k), str) and rec[k].strip()
                    for k in ('taskId', 'parentThreadId', 'machine', 'title')
                )
            ):
                raise ValueError('invalid stopped task')
    return rooms


def stopped_tasks(rooms):
    # A crash while updating a batch can leave starts under either id.
    return {
        task: rec
        for room in rooms.values()
        for rec in room['stopped']
        for task in (rec['taskId'], rec.get('continuedTaskId'))
        if task
    }


def owner_key(it):
    value = [it['repo'].lower(), it.get('backlog') or it.get('retryOf') or it['id'], it['ownerChoices']]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def choice_path(state, folder, key):
    return os.path.join(state, 'owner-choices', folder, key + '.json')


def pending_answer(it, state, versions):
    """owner_wait prefers closed questions. A job may still be queued after the answer was saved."""
    key = owner_key(it)
    for folder in ('closed', 'questions'):
        path = choice_path(state, folder, key)
        record = read_input(path, versions, optional=True, as_json=True)
        if versions[path] is not None:
            answer = record.get('answer')
            if answer is not None and not isinstance(answer, str):
                raise ValueError('invalid owner answer')
            return answer or ''
    return ''


def owner_instructions(it):
    choices = it.get('ownerChoices', {})
    if choices.get('type') == 'listed':
        return '\n\nChoices to implement:\n' + '\n'.join(
            f'- {row["choice"]}: {row["pick"]}' for row in choices['entries']
        )
    if choices.get('type') == 'ask-first':
        return f'\n\n{choices["question"]}\n' + '\n'.join(choices['options']) + '\n' + it.get('ownerAnswer', '')
    return ''


def rendered_suffix(text):
    # Repeats and retries get new run ids after rendering. The text still has the same suffix.
    return f'.{hashlib.sha256(text.encode()).hexdigest()[:12]}.md'


def template_brief(it, folder, queue, versions=None):
    """Resolve the exact input and output and verify a previously saved copy before reuse."""
    name, given = it.get('template'), it.get('vars', {})
    if not (isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9_-]{1,64}', name)):
        raise ValueError('"template" must name a template (letters, digits, _ -), a file <name>.md of "briefTemplates"')
    if not (
        isinstance(given, dict)
        and all(re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,63}', k) and type(v) in (str, int) for k, v in given.items())
    ):
        raise ValueError('"vars" must map names to text or whole numbers')
    iid = it.get('id')
    if not isinstance(iid, str) or not re.fullmatch(r'[A-Za-z0-9._-]{1,100}', iid):
        raise ValueError('invalid template item id')
    if not folder:
        raise ValueError('the config names no "briefTemplates" folder: give a "brief" file')
    path = os.path.join(folder, name + '.md')
    try:
        text = read_input(path, versions)
    except FileNotFoundError:
        raise ValueError(f'no template {name} ({path} is missing)') from None
    fields = TEMPLATE_FIELD_RE.findall(text)
    missing, unused = sorted(set(fields) - given.keys()), sorted(given.keys() - set(fields))
    if not text.strip():
        raise ValueError(f'template {path} is empty')
    if missing:
        raise ValueError(f'template {name} needs vars: {", ".join(missing)}')
    if unused:
        raise ValueError(f'template {name} does not use vars: {", ".join(unused)}')
    values = {k: str(v) for k, v in given.items()}
    if len(text) > MAX_INLINE or sum(len(values[k]) for k in fields) > MAX_INLINE:
        raise ValueError(f'template {name} is over {MAX_INLINE} characters')
    text = TEMPLATE_FIELD_RE.sub(lambda m: values[m[1]], text)
    if len(text) > MAX_INLINE:
        raise ValueError(f'rendered template {name} is over {MAX_INLINE} characters')
    brief = os.path.join(queue, 'briefs', iid + rendered_suffix(text))
    saved = read_input(brief, versions, optional=True)
    if saved is not None and saved != text:
        raise ValueError(f'saved brief {brief} differs from its template expansion')
    return brief, text, saved is not None
