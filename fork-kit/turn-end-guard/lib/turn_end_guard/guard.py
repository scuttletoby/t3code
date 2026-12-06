"""turn_end_guard.guard: decide whether a registered orchestrator thread may end its turn.

A stop is blocked while something open has no way to wake the thread again: a ledger line with no wake or with a
wake that can no longer fire, an open pull request of the project's author that no live wait, arm process or ledger
line covers, or a wait of the thread that ended without sending its message. Everything else stops as usual.

Fails open, loudly: an error of the guard itself, or a source it cannot read (gh, the wait list), allows the stop
and says so in a systemMessage, so no session is ever trapped by the guard.
"""
import datetime, fcntl, hashlib, json, os, re, subprocess, tempfile, time

NAME = 'turn-end-guard'
CONFIG_VERSION = 1
LIVE_WAIT_STATES = frozenset({'waiting', 'delivering'})
QUIET_WAIT_STATES = frozenset({'delivered', 'cancelled'})   # a message went out, or the thread cancelled it
WAKE_KINDS = ('owner', 'agent', 'wait', 'bg', 'thread')
LOOP_LIMIT = 3              # blocks in a row with one reason, then the stop goes through (escalated)
GH_TIMEOUT = 1.2            # seconds; the whole hook stays under 3 s
WAIT_LIST_TIMEOUT = 1.0
LEDGER_MAX = 256 << 10
TRANSCRIPT_TAIL = 4 << 20
CONFIG_MAX = 1 << 20
PROJECT_KEYS = {'repo', 'author', 'waitListCommand', 'armPattern', 'prCacheSeconds', 'silentEndHours'}

OPEN_LINE = re.compile(r'^\s*[-*+]\s+\[ \]\s*(.*)$')
WAKE = re.compile(r'\|\s*wake:\s*([^|\s]*)', re.I)
PR_REF = re.compile(r'#(\d+)(?!\d)')
REPO = re.compile(r'^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$')


class Paths:
    """Where the guard reads and writes; every root comes from the environment so tests need no real home."""

    def __init__(self, environ, proc='/proc'):
        home = environ.get('HOME') or os.path.expanduser('~')
        self.home = home
        config_home = environ.get('XDG_CONFIG_HOME') or os.path.join(home, '.config')
        state_home = environ.get('XDG_STATE_HOME') or os.path.join(home, '.local', 'state')
        self.config = os.path.join(config_home, NAME, 'config.json')
        self.state = os.path.join(state_home, NAME)
        self.proc = proc

    def ledger(self, thread):
        return os.path.join(self.state, safe(thread) + '.md')

    def loop(self, thread):
        return os.path.join(self.state, safe(thread) + '.loop.json')

    def escalations(self):
        return os.path.join(self.state, 'escalations.log')


def safe(thread):
    """The thread id as a file name: letters, digits and . _ - : kept, every other character an underscore."""
    return re.sub(r'[^A-Za-z0-9._:-]', '_', thread)[:200] or '_'


def expand(path, home):
    return home + path[1:] if path == '~' or path.startswith('~/') else path


# -- config ----------------------------------------------------------------------------------------------------------

def load_config(paths, thread):
    """(project settings or None, [warnings]). None with no warning: this thread is not registered (or there is no
    config at all), so the guard stays out of the way. A config that cannot be used warns only the threads it names,
    so a broken file never nags every other session of the user."""
    try:
        with open(paths.config, 'rb') as f:
            raw = f.read(CONFIG_MAX + 1)
    except FileNotFoundError:
        return None, []
    except OSError as e:
        return None, [f'cannot read {paths.config} ({e}): whether this thread is registered is unknown']
    named = thread.encode() in raw
    try:
        if len(raw) > CONFIG_MAX:
            raise ValueError('larger than 1 MiB')
        cfg = json.loads(raw.decode('utf-8'))
        if not isinstance(cfg, dict):
            raise ValueError('not a JSON object')
        if cfg.get('version') != CONFIG_VERSION:
            raise ValueError(f'"version" must be {CONFIG_VERSION}')
        threads = cfg.get('threads') or {}
        projects = cfg.get('projects') or {}
        if not isinstance(threads, dict) or not isinstance(projects, dict):
            raise ValueError('"threads" and "projects" must be objects')
    except (ValueError, UnicodeDecodeError) as e:
        return None, ([f'{paths.config} cannot be used ({e}): this thread\'s turn ends are NOT checked'] if named
                      else [])
    name = threads.get(thread)
    if name is None:
        return None, []
    project = projects.get(name) if isinstance(name, str) else None
    if not isinstance(project, dict):
        return None, [f'{paths.config} registers this thread for project {name!r}, which "projects" does not '
                      'define: this thread\'s turn ends are NOT checked']
    return check_project(name, project, paths.home)


def check_project(name, p, home):
    """The project adapter's settings, each bad one turned off with a warning (the rest still guard)."""
    warns, out = [], {'name': name, 'prCacheSeconds': 60, 'silentEndHours': 24}
    unknown = sorted(set(p) - PROJECT_KEYS)
    if unknown:
        warns.append(f'project {name!r}: unknown key(s) {", ".join(unknown)} ignored (a typo?)')
    repo, author = p.get('repo'), p.get('author')
    if repo is not None or author is not None:
        if isinstance(repo, str) and REPO.match(repo) and isinstance(author, str) and author.strip():
            out['repo'], out['author'] = repo, author.strip()
        else:
            warns.append(f'project {name!r}: "repo" (OWNER/NAME) and "author" must both be set: open pull requests '
                         'are NOT checked')
    cmd = p.get('waitListCommand')
    if cmd is not None:
        if isinstance(cmd, list) and cmd and all(isinstance(a, str) and a for a in cmd):
            out['waitListCommand'] = [expand(a, home) for a in cmd]
        else:
            warns.append(f'project {name!r}: "waitListCommand" must be a list of words: waits are NOT checked')
    pat = p.get('armPattern')
    if pat is not None:
        try:
            if not isinstance(pat, str) or not pat:
                raise re.error('not a text')
            re.compile(pat.replace('{pr}', '1'))
            out['armPattern'] = pat
        except re.error as e:
            warns.append(f'project {name!r}: "armPattern" is no regular expression ({e}): arm processes are NOT '
                         'counted')
    for key, lo, hi in (('prCacheSeconds', 0, 3600), ('silentEndHours', 0, 24 * 30)):
        v = p.get(key)
        if v is None:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi:
            out[key] = v
        else:
            warns.append(f'project {name!r}: "{key}" must be a number from {lo} to {hi}: {out[key]} used')
    return out, warns


# -- the ledger ------------------------------------------------------------------------------------------------------

def read_ledger(path):
    """(text, [(line number, item, [wake])] of the open lines). No ledger yet is an empty one. Lines that are not
    open checklist items are notes and never block."""
    try:
        with open(path, 'rb') as f:
            text = f.read(LEDGER_MAX).decode('utf-8', errors='replace')
    except FileNotFoundError:
        return '', []
    items = []
    for n, line in enumerate(text.splitlines(), 1):
        m = OPEN_LINE.match(line)
        if m:
            body = m.group(1)
            items.append((n, body.split('|', 1)[0].strip() or '(no text)', WAKE.findall(body)))
    return text, items


# -- outside sources -------------------------------------------------------------------------------------------------

def run_json(argv, timeout):
    """(parsed JSON, None) or (None, why not)."""
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return None, f'{argv[0]} not found'
    except subprocess.TimeoutExpired:
        return None, f'{argv[0]} took over {timeout} s'
    except OSError as e:
        return None, f'{argv[0]}: {e}'
    if r.returncode != 0:
        err = r.stderr.decode('utf-8', errors='replace').strip().splitlines()
        return None, f'{os.path.basename(argv[0])} exit {r.returncode}' + (f': {err[-1][:160]}' if err else '')
    try:
        return json.loads(r.stdout.decode('utf-8')), None
    except (ValueError, UnicodeDecodeError) as e:
        return None, f'{os.path.basename(argv[0])} printed no JSON ({e})'


def wait_records(project):
    """([wait record], None) or (None, why the waits are unknown). Takes T3's wait store shape ({"waits": [...]})
    or a plain list."""
    cmd = project.get('waitListCommand')
    if not cmd:
        return None, 'no waitListCommand in the project adapter'
    data, err = run_json(cmd, WAIT_LIST_TIMEOUT)
    if err:
        return None, f'the wait list command failed ({err})'
    waits = data.get('waits') if isinstance(data, dict) else data
    if not isinstance(waits, list):
        return None, 'the wait list command printed no list of waits'
    return [w for w in waits if isinstance(w, dict) and isinstance(w.get('id'), str)], None


def open_prs(project, paths, now):
    """([pr number], None) or (None, why unknown). One `gh pr list` per repo and author per prCacheSeconds for every
    thread of the user (a shared API budget); a failure is cached as long, so a rate limit is not hammered."""
    key = hashlib.sha256(f'{project["repo"]}\0{project["author"]}'.encode()).hexdigest()[:16]
    cache = os.path.join(paths.state, f'pr-cache-{key}.json')
    os.makedirs(paths.state, mode=0o700, exist_ok=True)
    fd = os.open(cache + '.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            with open(cache, encoding='utf-8') as f:
                c = json.load(f)
            if 0 <= now - float(c['at']) < project['prCacheSeconds']:
                return (c['prs'], None) if c.get('prs') is not None else (None, str(c.get('error')) + ' (cached)')
        except (OSError, ValueError, KeyError, TypeError):
            pass
        data, err = run_json(['gh', 'pr', 'list', '--repo', project['repo'], '--author', project['author'],
                              '--state', 'open', '--json', 'number', '--limit', '200'], GH_TIMEOUT)
        prs = None
        if err is None:
            if isinstance(data, list) and all(isinstance(d, dict) and isinstance(d.get('number'), int) for d in data):
                prs = sorted(d['number'] for d in data)
            else:
                err = 'gh printed no list of pull requests'
        write_json(cache, {'at': now, 'prs': prs, 'error': err})
        return prs, (f'gh pr list failed ({err})' if err else None)
    finally:
        os.close(fd)


def proc_pids(paths):
    try:
        return [int(d) for d in os.listdir(paths.proc) if d.isdigit()]
    except OSError:
        return []


def cmdline(paths, pid):
    try:
        with open(f'{paths.proc}/{pid}/cmdline', 'rb') as f:
            return f.read().replace(b'\0', b' ').decode(errors='replace').strip()
    except OSError:
        return ''


def running(paths, pid):
    try:
        with open(f'{paths.proc}/{pid}/stat') as f:
            return f.read().rsplit(')', 1)[1].split()[0] not in ('Z', 'X')
    except (OSError, IndexError):
        return False


def bg_alive(paths, ref, others):
    """A `bg:` ref still running: a PID, or a background task whose output file (…/<ref>.output) a process holds
    open, or a process whose command line has the ref as a word (a unit or session name)."""
    if ref.isdigit():
        return running(paths, int(ref))
    word = re.compile(r'(^|[\s/=:])' + re.escape(ref) + r'($|[\s.:])')
    for pid in others:
        if len(ref) >= 4 and word.search(cmdline(paths, pid)):
            return True
        try:
            fds = os.listdir(f'{paths.proc}/{pid}/fd')
        except OSError:
            continue
        for fd in fds:
            try:
                if os.readlink(f'{paths.proc}/{pid}/fd/{fd}').endswith(f'/{ref}.output'):
                    return True
            except OSError:
                pass
    return False


def result_posted(transcript, ref):
    """Whether Claude Code's notice that background task `ref` ended is in the session's transcript."""
    if not transcript:
        return False
    try:
        with open(transcript, 'rb') as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - TRANSCRIPT_TAIL))
            tail = f.read()
    except OSError:
        return False
    return f'<task-id>{ref}</task-id>'.encode() in tail


def my_chain(paths):
    out, pid = set(), os.getpid()
    while pid > 1 and pid not in out:
        out.add(pid)
        try:
            with open(f'{paths.proc}/{pid}/stat') as f:
                pid = int(f.read().rsplit(')', 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return out


# -- the decision ----------------------------------------------------------------------------------------------------

def parse_time(text):
    try:
        return datetime.datetime.fromisoformat(str(text).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def describe_wait(w):
    spec = w.get('spec') if isinstance(w.get('spec'), dict) else {}
    what = spec.get('number') and f'#{spec["number"]}' or spec.get('path') or spec.get('unit') or spec.get('name')
    return ' '.join(str(x) for x in (w.get('kind'), what) if x) or 'wait'


def judge(thread, project, paths, event, now):
    """(blocking items, warnings): each item one line the agent can act on, in a stable order (the loop guard
    compares reasons)."""
    items, warns = [], []
    ledger = paths.ledger(thread)
    text, lines = read_ledger(ledger)
    waits, wait_err = (None, None)
    need_waits = any(w.lower().startswith('wait:') for _n, _i, ws in lines for w in ws) or 'repo' in project \
        or 'waitListCommand' in project
    if need_waits:
        waits, wait_err = wait_records(project)
        if wait_err:
            warns.append(f'waits not checked: {wait_err}')
    by_id = {w['id']: w for w in waits or []}
    others = None

    def other_pids():
        nonlocal others
        if others is None:
            mine = my_chain(paths)
            others = [p for p in proc_pids(paths) if p not in mine]
        return others

    covered_by_ledger = set()
    for n, item, wakes in lines:
        if not wakes:
            items.append(f'ledger line {n} "{item}": no wake')
            continue
        dead = []
        for wake in wakes:
            kind, _, ref = wake.partition(':')
            kind = kind.lower()
            if kind not in WAKE_KINDS or (kind != 'owner' and not ref):
                dead.append(f'"{wake}" is no wake (owner, agent:<name>, wait:<id>, bg:<task>, thread:<id>)')
            elif kind == 'wait':
                if waits is None:
                    break                       # unknown: never blocks (warned above)
                w = by_id.get(ref)
                if w is None:
                    dead.append(f'wait {ref} is not in the wait list')
                elif w.get('state') not in LIVE_WAIT_STATES:
                    outcome = (w.get('result') or {}).get('outcome') if isinstance(w.get('result'), dict) else None
                    dead.append(f'wait {ref} already ended ({w.get("state")}{": " + outcome if outcome else ""})')
                else:
                    break
            elif kind == 'bg':
                if bg_alive(paths, ref, other_pids()):
                    break
                dead.append(f'bg {ref} has ended and its result is in this conversation' if result_posted(
                    event.get('transcript_path'), ref) else f'bg {ref} is gone and no result reached you')
            else:
                break                           # owner, agent:, thread: wake the thread from outside
        else:
            items.append(f'ledger line {n} "{item}": ' + '; '.join(dead))
            continue
        covered_by_ledger.update(int(x) for x in PR_REF.findall(item))
        covered_by_ledger.update(int(x) for w in wakes for x in PR_REF.findall(w))

    mine_waits = [w for w in waits or [] if w.get('threadId') == thread]
    horizon = now - project['silentEndHours'] * 3600
    for w in sorted(mine_waits, key=lambda w: w['id']):
        state = w.get('state')
        if state in LIVE_WAIT_STATES or state in QUIET_WAIT_STATES or w['id'] in text:
            continue
        ended = next((t for t in (parse_time(w.get('endedAt')), parse_time((w.get('result') or {}).get('at')
                      if isinstance(w.get('result'), dict) else None)) if t is not None), None)
        if ended is not None and ended < horizon:
            continue
        items.append(f'wait {w["id"]} ({describe_wait(w)}) ended without waking you ({state}): its condition was '
                     f'never reported; check it, then name {w["id"]} in a closed ledger line')

    if 'repo' in project:
        prs, err = open_prs(project, paths, now)
        if err:
            warns.append(f'open pull requests not checked: {err}')
            prs = []
        covered = set(covered_by_ledger)
        for w in mine_waits:
            if w.get('state') in LIVE_WAIT_STATES:
                spec = w.get('spec') if isinstance(w.get('spec'), dict) else {}
                if w.get('kind') == 'pr' and isinstance(spec.get('number'), int):
                    covered.add(spec['number'])
                covered.update(int(x) for x in PR_REF.findall(str(w.get('note') or '')))
        left = [n for n in prs if n not in covered]
        if left and project.get('armPattern'):
            lines_now = [c for c in (cmdline(paths, p) for p in other_pids()) if c]
            left = [n for n in left if not any(arm_match(project['armPattern'], n, c) for c in lines_now)]
        if left and waits is None:
            warns.append(f'open pull request(s) {", ".join(f"#{n}" for n in left)} not checked: the waits are '
                         'unknown')
            left = []
        for n in left:
            items.append(f'open pull request #{n} of {project["author"]} in {project["repo"]}: no live wait, arm '
                         'process or ledger line covers it')
    return items, warns


def arm_match(pattern, n, line):
    if '{pr}' in pattern:
        return re.search(pattern.replace('{pr}', str(n)), line) is not None
    return re.search(pattern, line) is not None and re.search(rf'(?<!\d){n}(?!\d)', line) is not None


def reason_text(items, ledger):
    return ('turn-end-guard: you are ending your turn, but nothing will wake you for these:\n'
            + '\n'.join(f'{i}. {t}' for i, t in enumerate(items, 1))
            + f'\nFor each one: do it now, or add the wake that will bring you back, as a line in {ledger}: '
              '`- [ ] <item> | wake: <owner | agent:<name> | wait:<id> | bg:<task> | thread:<id>>` '
              '(a pull request line names it as #<number>; close a done line as `- [x]`). Then stop again.')


# -- state -----------------------------------------------------------------------------------------------------------

def write_json(path, obj):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.' + os.path.basename(path) + '.', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def loop_step(paths, thread, reason, active):
    """True when this block may go out; False when the same reason already blocked LOOP_LIMIT times in a row."""
    path = paths.loop(thread)
    digest = hashlib.sha256(reason.encode()).hexdigest()
    try:
        with open(path, encoding='utf-8') as f:
            prev = json.load(f)
        same, count = prev.get('digest') == digest, int(prev.get('count') or 0)
    except (OSError, ValueError, AttributeError, TypeError):
        same, count = False, 0
    if active and same and count >= LOOP_LIMIT:
        write_json(path, {'digest': digest, 'count': 0})
        return False
    write_json(path, {'digest': digest, 'count': count + 1 if active and same else 1})
    return True


def clear_loop(paths, thread):
    try:
        os.unlink(paths.loop(thread))
    except FileNotFoundError:
        pass


def escalate(paths, thread, project, text):
    try:
        os.makedirs(paths.state, mode=0o700, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        with open(paths.escalations(), 'a', encoding='utf-8') as f:
            f.write(f'{stamp}\t{thread}\t{project}\t{" ".join(text.split())[:600]}\n')
    except OSError:
        pass


# -- the hook --------------------------------------------------------------------------------------------------------

def decide(event, environ, paths=None, now=None, record=True):
    """The hook's JSON answer, or None to let the stop through silently."""
    thread = environ.get('T3CODE_THREAD_ID') or ''
    if not thread:
        return None
    paths = paths or Paths(environ)
    project, warns = load_config(paths, thread)
    if project is None:
        return {'systemMessage': f'{NAME}: ' + '; '.join(warns)} if warns else None
    items, more = judge(thread, project, paths, event, time.time() if now is None else now)
    warns += more
    note = f'{NAME}: ' + '; '.join(warns) if warns else None
    if not items:
        if record:
            clear_loop(paths, thread)
        return {'systemMessage': note} if note else None
    reason = reason_text(items, paths.ledger(thread))
    if record and not loop_step(paths, thread, reason, bool(event.get('stop_hook_active'))):
        escalate(paths, thread, project['name'], reason)
        return {'systemMessage': f'{NAME}: ESCALATED: the same open items blocked this stop {LOOP_LIMIT} times in a '
                                 f'row, so the stop was let through. Nothing will wake this thread for: '
                                 + '; '.join(items) + f' (logged in {paths.escalations()})'
                                 + (f'. Also: {note}' if note else '')}
    out = {'decision': 'block', 'reason': reason}
    if note:
        out['systemMessage'] = note
    return out


def crashed(error, environ):
    """The answer when the guard itself fails: the stop goes through, and everyone sees why."""
    text = (f'{NAME}: internal error ({type(error).__name__}: {error}): this stop was let through WITHOUT the '
            'check. Tell the owner.')
    try:
        escalate(Paths(environ), environ.get('T3CODE_THREAD_ID') or '-', '-', text)
    except Exception:  # noqa: BLE001 - the answer must still go out
        pass
    return {'systemMessage': text}
