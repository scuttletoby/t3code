"""The `checkpoints` rule: prune T3 checkpoint refs (`refs/t3/...`) in configured git repositories while keeping every
ref any live thread can still restore to.

Upstream T3 (`apps/server/src/storageCleanup.ts`) only removes checkpoint refs of deleted threads. Settled threads,
archived threads, and superseded provider sessions of long-lived threads (after a context handoff) accumulate refs
indefinitely. This rule reads T3's SQLite databases read-only (`mode=ro`, matching `facts.read_workspaces`) and prunes:
- deleted threads (not in a live thread's run-fork ancestry, and with no pending/running outbox work);
- archived or settled threads older than `days` (both thread timestamp and ref committer timestamp);
- superseded provider-thread checkpoints of live threads older than `supersededDays`, always keeping `ordinal/0`,
  every checkpoint of the active provider thread, its parent baseline, every checkpoint with no recorded provider
  thread, any unrecorded ordinal, and every ref when the thread has pending/running outbox work or is a run-fork
  ancestor of another live thread.

Ownership comes strictly from the database records, never from absence: a ref whose scope or thread is not in any local
T3 database is always kept (another T3 home may own it). Unreadable or unrecognized databases fail closed (nothing
deleted, exit 1). Ref deletion uses one atomic `git update-ref --no-deref -z --stdin` CAS transaction (`delete ref
old-oid`), followed by a plain `git gc`: git's own `gc.pruneExpire` (2 weeks by default) still holds every unreachable
object, so a deleted branch or dropped stash elsewhere in the repository stays recoverable.
"""
import base64, datetime, glob, hashlib, json, os, re, sqlite3, stat

from .config import must_keep_match
from .facts import Unreadable, git
from .guard import Refusal

RULE = 'checkpoints'
DAY = 86400
V2_PREFIX = 'refs/t3/orchestration-v2/checkpoints/'
V1_PREFIX = 'refs/t3/checkpoints/'
V2_REF_RE = re.compile(r'^refs/t3/orchestration-v2/checkpoints/([A-Za-z0-9_-]+)/ordinal/(0|[1-9]\d*)$')
V1_REF_RE = re.compile(r'^refs/t3/checkpoints/([A-Za-z0-9_-]+)/turn/(0|[1-9]\d*)$')
THREAD_TABLES = ('projection_threads', 'orchestration_v2_projection_threads')
LOCK_FILES = ('index.lock', 'packed-refs.lock')


def scope_key(scope_id):
    """Exact match to T3's `CheckpointService.ts` `scopeRef`: base64url(sha256(scopeId).hex[:32]) without padding."""
    digest = hashlib.sha256(scope_id.encode('utf-8')).hexdigest()[:32]
    return base64.urlsafe_b64encode(digest.encode('ascii')).decode('ascii').rstrip('=')


def thread_key(thread_id):
    """Exact match to T3's legacy V1 checkpoint ref prefix: base64url(threadId) without padding."""
    return base64.urlsafe_b64encode(thread_id.encode('utf-8')).decode('ascii').rstrip('=')


def _parse_iso(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        text = value[:-1] + '+00:00' if value.endswith('Z') else value
        dt = datetime.datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _max_ts(*values):
    parsed = [v for v in values if v is not None]
    return max(parsed) if parsed else None


class CheckpointState:
    """Merged read-only view across all matched T3 databases on this host."""

    def __init__(self):
        # thread_id -> 'live' | 'deleted' | 'archived' | 'settled'
        self.thread_status = {}
        # thread_id -> float timestamp of newest dead/update mark (for archived/settled age check)
        self.thread_dead_ts = {}
        # Threads whose refs must all stay (in-flight outbox, run-fork ancestors of live threads, or live without
        # active provider-thread checkpoint rows).
        self.keep_all_threads = set()
        # scope_key (V2) -> set of thread_ids owning it
        self.v2_scopes = {}
        # v1_key (V1) -> set of thread_ids owning it
        self.v1_threads = {}
        # (scope_key, ordinal) -> float captured_at timestamp (only for definitively superseded live-thread refs)
        self.superseded_ordinals = {}
        # (scope_key, ordinal) that at least one DB marks active/parent/baseline (overrides superseded_ordinals)
        self.live_kept_ordinals = set()
        # scope_keys where at least one DB cannot safely determine superseded ordinals
        self.keep_all_scopes = set()

    def _mark_thread(self, tid, status, dead_ts):
        prev = self.thread_status.get(tid)
        # Live in any DB always wins over dead in another DB.
        if prev == 'live' or status == 'live':
            self.thread_status[tid] = 'live'
            self.thread_dead_ts.pop(tid, None)
            return
        # Settled/archived wins over deleted if two DBs disagree, so the age floor always holds.
        if prev in ('archived', 'settled') and status == 'deleted':
            return
        self.thread_status[tid] = status
        if dead_ts is not None:
            prev_ts = self.thread_dead_ts.get(tid)
            self.thread_dead_ts[tid] = dead_ts if prev_ts is None else max(prev_ts, dead_ts)


def _read_one_db(db, path, state):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not tables.intersection(THREAD_TABLES):
        raise Unreadable(f'{path}: none of the thread tables T3 keeps ({", ".join(THREAD_TABLES)})')

    if 'orchestration_v2_projection_threads' in tables:
        _read_v2(db, path, tables, state)
    if 'projection_threads' in tables:
        _read_v1(db, path, state)


def _read_v1(db, path, state):
    cols = {row[1] for row in db.execute('PRAGMA table_info(projection_threads)')}
    id_col = 'thread_id' if 'thread_id' in cols else ('id' if 'id' in cols else None)
    if id_col is None:
        raise Unreadable(f'{path}: projection_threads has no thread id column')
    sel_del = 'deleted_at' if 'deleted_at' in cols else 'NULL'
    sel_arch = 'archived_at' if 'archived_at' in cols else 'NULL'
    sel_upd = 'updated_at' if 'updated_at' in cols else 'NULL'
    for tid, deleted_at, archived_at, updated_at in db.execute(
        f'SELECT {id_col}, {sel_del}, {sel_arch}, {sel_upd} FROM projection_threads'
    ):
        if not isinstance(tid, str) or not tid:
            continue
        state.v1_threads.setdefault(thread_key(tid), set()).add(tid)
        if deleted_at is not None:
            state._mark_thread(tid, 'deleted', _max_ts(_parse_iso(deleted_at), _parse_iso(updated_at)))
        elif archived_at is not None:
            state._mark_thread(tid, 'archived', _max_ts(_parse_iso(archived_at), _parse_iso(updated_at)))
        else:
            state._mark_thread(tid, 'live', None)
            state.keep_all_threads.add(tid)


def _read_v2(db, path, tables, state):
    cols = {row[1] for row in db.execute('PRAGMA table_info(orchestration_v2_projection_threads)')}
    needed = {'thread_id', 'updated_at', 'archived_at', 'deleted_at', 'payload_json'}
    if not needed.issubset(cols):
        raise Unreadable(f'{path}: orchestration_v2_projection_threads is missing expected columns')
    has_active_pt = 'active_provider_thread_id' in cols
    sel_pt = 'active_provider_thread_id' if has_active_pt else 'NULL'

    local_live = set()
    active_pts = {}
    forked_from = {}
    for tid, updated_at, archived_at, deleted_at, active_pt, payload_json in db.execute(
        f'SELECT thread_id, updated_at, archived_at, deleted_at, {sel_pt}, payload_json '
        'FROM orchestration_v2_projection_threads'
    ):
        if not isinstance(tid, str) or not tid:
            continue
        payload = {}
        if payload_json is not None:
            try:
                payload = json.loads(payload_json)
            except (TypeError, ValueError):
                raise Unreadable(f'{path}: orchestration_v2_projection_threads.payload_json is not JSON') from None
            if not isinstance(payload, dict):
                raise Unreadable(f'{path}: orchestration_v2_projection_threads.payload_json is not an object')
        state.v1_threads.setdefault(thread_key(tid), set()).add(tid)
        ff = payload.get('forkedFrom')
        if isinstance(ff, dict) and ff.get('type') == 'run' and isinstance(ff.get('threadId'), str):
            forked_from[tid] = ff['threadId']

        settled_at = payload.get('settledAt')
        settled_override = payload.get('settledOverride')
        upd_ts = _parse_iso(updated_at)
        if deleted_at is not None:
            state._mark_thread(tid, 'deleted', _max_ts(_parse_iso(deleted_at), upd_ts))
        elif archived_at is not None:
            state._mark_thread(tid, 'archived', _max_ts(_parse_iso(archived_at), upd_ts))
        elif settled_at is not None or settled_override == 'settled':
            state._mark_thread(tid, 'settled', _max_ts(_parse_iso(settled_at), upd_ts))
        else:
            state._mark_thread(tid, 'live', None)
            local_live.add(tid)
            if isinstance(active_pt, str) and active_pt:
                active_pts[tid] = active_pt

    in_flight = set()
    if 'orchestration_v2_effect_outbox' in tables:
        ob_cols = {row[1] for row in db.execute('PRAGMA table_info(orchestration_v2_effect_outbox)')}
        if {'thread_id', 'status'}.issubset(ob_cols):
            for (tid,) in db.execute(
                "SELECT DISTINCT thread_id FROM orchestration_v2_effect_outbox WHERE status IN ('pending', 'running')"
            ):
                if isinstance(tid, str) and tid:
                    in_flight.add(tid)
                    state._mark_thread(tid, 'live', None)
                    state.keep_all_threads.add(tid)

    # Keep run-fork ancestry of every live or in-flight thread (matches upstream storageCleanup.ts).
    ancestors = set()
    walk = list(local_live | in_flight)
    while walk:
        cur = walk.pop()
        src = forked_from.get(cur)
        if src and src not in ancestors:
            ancestors.add(src)
            state._mark_thread(src, 'live', None)
            state.keep_all_threads.add(src)
            walk.append(src)

    scope_to_key = {}
    thread_scopes = {}
    if 'orchestration_v2_projection_checkpoint_scopes' in tables:
        sc_cols = {row[1] for row in db.execute('PRAGMA table_info(orchestration_v2_projection_checkpoint_scopes)')}
        if {'scope_id', 'thread_id'}.issubset(sc_cols):
            for sid, tid in db.execute('SELECT scope_id, thread_id FROM orchestration_v2_projection_checkpoint_scopes'):
                if isinstance(sid, str) and sid and isinstance(tid, str) and tid:
                    sk = scope_key(sid)
                    scope_to_key[sid] = sk
                    state.v2_scopes.setdefault(sk, set()).add(tid)
                    thread_scopes.setdefault(tid, set()).add(sk)

    has_cp_tables = (
        'orchestration_v2_projection_checkpoints' in tables
        and 'orchestration_v2_projection_runs' in tables
    )
    if not has_cp_tables:
        for tid in local_live:
            state.keep_all_threads.add(tid)
        return

    cp_cols = {row[1] for row in db.execute('PRAGMA table_info(orchestration_v2_projection_checkpoints)')}
    run_cols = {row[1] for row in db.execute('PRAGMA table_info(orchestration_v2_projection_runs)')}
    if not {'scope_id', 'checkpoint_id', 'parent_checkpoint_id', 'ordinal_within_scope', 'captured_at', 'run_id',
            'thread_id'}.issubset(cp_cols) or not {'run_id', 'provider_thread_id'}.issubset(run_cols):
        for tid in local_live:
            state.keep_all_threads.add(tid)
        return

    # For live threads that are neither in-flight nor a fork ancestor of another live thread,
    # identify checkpoints belonging to superseded provider threads (from past handoffs).
    for tid in local_live:
        if tid in in_flight or tid in ancestors:
            continue
        apt = active_pts.get(tid)
        if not apt:
            state.keep_all_threads.add(tid)
            continue
        rows = db.execute(
            'SELECT c.scope_id, c.checkpoint_id, c.parent_checkpoint_id, c.ordinal_within_scope, '
            '       c.captured_at, r.provider_thread_id '
            'FROM orchestration_v2_projection_checkpoints c '
            'LEFT JOIN orchestration_v2_projection_runs r ON r.run_id = c.run_id '
            'WHERE c.thread_id = ?',
            (tid,),
        ).fetchall()
        by_scope = {}
        for row in rows:
            by_scope.setdefault(row[0], []).append(row)
        for sid, srows in by_scope.items():
            sk = scope_to_key.get(sid) or scope_key(sid)
            state.v2_scopes.setdefault(sk, set()).add(tid)
            active_ords = [r[3] for r in srows if r[5] == apt and isinstance(r[3], int)]
            if not active_ords:
                state.keep_all_scopes.add(sk)
                continue
            keep_ids = set()
            for _, cid, pid, ordn, _, pt in srows:
                if ordn == 0 or pt == apt:
                    keep_ids.add(cid)
                    if pid:
                        keep_ids.add(pid)
                elif pt is None:
                    # No recorded provider thread (a baseline, or a run row that is missing): nothing says it
                    # is superseded.
                    keep_ids.add(cid)
            for _, cid, _, ordn, captured_at, _ in srows:
                if not isinstance(ordn, int):
                    continue
                if cid in keep_ids:
                    state.live_kept_ordinals.add((sk, ordn))
                else:
                    ts = _parse_iso(captured_at)
                    if ts is None:
                        state.live_kept_ordinals.add((sk, ordn))
                    else:
                        prev = state.superseded_ordinals.get((sk, ordn))
                        state.superseded_ordinals[(sk, ordn)] = ts if prev is None else max(prev, ts)


def read_checkpoint_state(globs):
    """Read-only checkpoint retention state from all T3 databases matching `globs`. Raises Unreadable on any open,
    schema or parse failure so nothing is pruned on partial data. Matching no files yields an empty state (nothing
    known, so nothing is pruned)."""
    state = CheckpointState()
    seen = set()
    for pattern in globs:
        for path in sorted(glob.glob(pattern)):
            real = os.path.realpath(path)
            if real in seen:
                continue
            seen.add(real)
            try:
                db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=30)
                try:
                    _read_one_db(db, path, state)
                finally:
                    db.close()
            except sqlite3.Error as ex:
                raise Unreadable(f'{path}: {ex}') from None
    return state


def _git_dirs(repo):
    """(git_dir, common_dir) as absolute paths, or None when `repo` is not a git repository."""
    try:
        out = git(repo, 'rev-parse', '--path-format=absolute', '--git-dir', '--git-common-dir')
    except Unreadable:
        return None
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    return lines[0], lines[1]


def _busy_lock(git_dir, common_dir):
    for folder in dict.fromkeys((git_dir, common_dir)):
        for name in LOCK_FILES:
            if os.path.lexists(os.path.join(folder, name)):
                return os.path.join(folder, name)
    return None


def _list_refs(repo):
    out = git(
        repo,
        'for-each-ref',
        '--format=%(refname)%00%(objectname)%00%(committerdate:unix)%00%(symref)',
        V1_PREFIX,
        V2_PREFIX,
    )
    refs = []
    for line in out.splitlines():
        if not line:
            continue
        parts = line.split('\0')
        if len(parts) < 4:
            continue
        ref, oid, ts_text, symref = parts[0], parts[1], parts[2], parts[3]
        if symref:
            continue  # never touch symbolic refs
        try:
            ref_ts = int(ts_text)
        except ValueError:
            ref_ts = None
        refs.append((ref, oid, ref_ts))
    return refs


def _classify_ref(cfg, state, now, ref, ref_ts):
    """('prune', reason) or ('keep', reason) for one checkpoint ref."""
    m2 = V2_REF_RE.match(ref)
    if m2:
        sk, ordn = m2.group(1), int(m2.group(2))
        tids = state.v2_scopes.get(sk)
        is_v2 = True
    else:
        m1 = V1_REF_RE.match(ref)
        if not m1:
            return 'keep', 'unknown'
        sk, ordn = m1.group(1), int(m1.group(2))
        tids = state.v1_threads.get(sk)
        is_v2 = False

    if not tids:
        return 'keep', 'unknown'

    if any(tid in state.keep_all_threads for tid in tids):
        return 'keep', 'live'

    statuses = [state.thread_status.get(tid) for tid in tids]
    if any(s is None for s in statuses):
        return 'keep', 'unknown'

    if any(s == 'live' for s in statuses):
        if not is_v2 or sk in state.keep_all_scopes or (sk, ordn) in state.live_kept_ordinals:
            return 'keep', 'live'
        sup_ts = state.superseded_ordinals.get((sk, ordn))
        if sup_ts is None or ref_ts is None:
            return 'keep', 'live'
        age_ts = max(sup_ts, ref_ts)
        if now - age_ts >= cfg.checkpoint_superseded_days * DAY:
            return 'prune', 'superseded'
        return 'keep', 'recent'

    if all(s == 'deleted' for s in statuses):
        return 'prune', 'deleted'

    # Settled or archived: require both thread timestamp and ref committer timestamp to be older than `days`.
    if ref_ts is None:
        return 'keep', 'recent'
    dead_times = [state.thread_dead_ts.get(tid) for tid in tids if state.thread_status.get(tid) != 'deleted']
    if any(t is None for t in dead_times):
        return 'keep', 'recent'
    newest = max(max(dead_times), ref_ts)
    if now - newest >= cfg.checkpoint_days * DAY:
        return 'prune', 'settled/archived'
    return 'keep', 'recent'


def repo_answer(cfg, facts, repo):
    """(refusal, refs_to_prune, kept_counts, why) for one configured checkpoint repository."""
    try:
        st = os.lstat(repo)
    except FileNotFoundError:
        return Refusal('missing', 'folder is not there'), (), {}, ''
    except OSError as ex:
        return Refusal('could not read', f'{repo}: {ex.strerror}'), (), {}, ''
    if stat.S_ISLNK(st.st_mode):
        return Refusal('symbolic link', 'never follows a link'), (), {}, ''
    if not stat.S_ISDIR(st.st_mode):
        return Refusal('not a repository', 'not a folder'), (), {}, ''
    if st.st_uid != os.getuid():
        return Refusal('another owner', f'owned by uid {st.st_uid}'), (), {}, ''
    kept_mk = must_keep_match(cfg.must_keep, repo)
    if kept_mk is not None:
        return Refusal('must keep', f'in must-keep path /{"/".join(kept_mk)}'), (), {}, ''
    if os.path.lexists(os.path.join(repo, 'KEEP')):
        return Refusal('KEEP file', f'{repo}/KEEP'), (), {}, ''

    dirs = _git_dirs(repo)
    if dirs is None:
        return Refusal('not a repository', 'not a git repository'), (), {}, ''
    git_dir, common_dir = dirs
    lock = _busy_lock(git_dir, common_dir)
    if lock is not None:
        return Refusal('git busy', f'lock file present: {lock}'), (), {}, ''

    try:
        state = facts.checkpoints()
        refs = _list_refs(repo)
    except Unreadable as ex:
        return Refusal('could not read', str(ex)), (), {}, ''

    prune = []
    prune_reasons = {}
    kept_reasons = {}
    for ref, oid, ref_ts in refs:
        action, reason = _classify_ref(cfg, state, facts.now, ref, ref_ts)
        if action == 'prune':
            prune.append((ref, oid))
            prune_reasons[reason] = prune_reasons.get(reason, 0) + 1
        else:
            kept_reasons[reason] = kept_reasons.get(reason, 0) + 1

    if not prune:
        return None, (), kept_reasons, ''

    parts = [f'{n} {r}' for r, n in sorted(prune_reasons.items())]
    kept_total = sum(kept_reasons.values())
    why = f'{len(prune)} checkpoint ref(s) ({", ".join(parts)}); keeping {kept_total}'
    return None, tuple(prune), kept_reasons, why


def _dir_bytes(folder):
    total = 0
    seen = set()
    stack = [folder]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    key = (st.st_dev, st.st_ino)
                    if stat.S_ISDIR(st.st_mode):
                        if key not in seen:
                            seen.add(key)
                            stack.append(entry.path)
                    else:
                        if st.st_nlink <= 1 or key not in seen:
                            if st.st_nlink > 1:
                                seen.add(key)
                            total += st.st_blocks * 512
        except OSError:
            continue
    return total


def plan_checkpoints(cfg, facts, plan, measure):
    from .rules import Item, Kept

    for repo in cfg.checkpoint_repos:
        refusal, prune, kept_reasons, why = repo_answer(cfg, facts, repo)
        if refusal is not None:
            plan.kept.append(Kept(repo, RULE, refusal.code, refusal.detail, 0))
            continue
        if not prune:
            if kept_reasons:
                detail = ', '.join(f'{n} {r}' for r, n in sorted(kept_reasons.items()))
                plan.kept.append(Kept(repo, RULE, 'all refs kept', detail, 0))
            continue
        item = Item('checkpoint-refs', repo, RULE, why, 0)
        item.refs = prune
        plan.items.append(item)


def recheck(cfg, facts, item):
    if item.path not in cfg.checkpoint_repos:
        return Refusal('not a candidate', 'repository is no longer in cleaner.checkpoints.repos')
    refusal, prune, _, why = repo_answer(cfg, facts, item.path)
    if refusal is not None:
        return refusal
    if not prune:
        return Refusal('not a candidate', 'no prunable checkpoint refs remain')
    item.refs = prune
    item.why = why
    return None


def delete(item):
    from .rules import human

    refs = getattr(item, 'refs', ())
    if not refs:
        return
    dirs = _git_dirs(item.path)
    common_dir = dirs[1] if dirs is not None else None
    before = _dir_bytes(common_dir) if common_dir else 0
    payload = ''.join(f'delete {ref}\0{oid}\0' for ref, oid in refs)
    git(item.path, 'update-ref', '--no-deref', '-z', '--stdin', stdin=payload)
    gc_note = ''
    try:
        git(item.path, 'gc', '--quiet')
    except Unreadable as ex:
        gc_note = f'; gc skipped: {ex}'
    after = _dir_bytes(common_dir) if common_dir else before
    freed = max(0, before - after)
    item.size = freed
    item.result = f'{item.label} ({human(freed)}, {item.rule}: {item.why}{gc_note})'
