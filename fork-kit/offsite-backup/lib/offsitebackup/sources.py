"""Read-only adapters for explicitly registered roots. Never recurse into an entire provider profile."""

import io
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
from collections import Counter
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime
from pathlib import Path

UUID = r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
CLAUDE = re.compile(rf"[^/]+/({UUID})\.jsonl")
CODEX = re.compile(
    rf"(?:sessions/\d{{4}}/\d{{2}}/\d{{2}}|archived_sessions)/"
    rf"rollout-[0-9T:-]+-({UUID})(?:_({UUID}))?\.jsonl(?:\.zst)?"
)
CONVERSATION = re.compile(rf"conversations/({UUID})\.db")
MEDIA = re.compile(
    r"media_cas/(?:[a-f0-9]{2}/)?[a-f0-9]{32,64}(?:\.(?:png|jpg|webp|gif|mp4|wav|pdf))?"
)
SIDECAR = re.compile(
    rf"[^/]+/{UUID}/(?:custom-title\.json|"
    r"subagents/(?:[^/]+/)*(?:agent-[a-zA-Z0-9_-]+\.(?:jsonl|meta\.json)|calls\.jsonl\.record|journal\.jsonl)|"
    r"tool-results/(?:[\w-]+/)?[\w-]+\.(?:txt|jpg|jpeg|png|pdf|html|webp|gif))"
)
SECRET = re.compile(
    r"(?:^|[_.-])(?:auth|credentials?|tokens?|secrets?|passwords?|private[-_]key)(?:[_.-]|$)",
    re.IGNORECASE,
)
DRIVERS = {"claudeAgent": "claude", "codex": "codex", "antigravity": "neon"}
FOLDERS = {
    "claude": [""],
    "codex": ["sessions", "archived_sessions"],
    "neon": ["conversations", "media_cas"],
}
ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error)


def reparse(s):
    return os.name == "nt" and s.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT


def history_key(provider, native):
    # Agent history names a Codex session by its rollout file, the archive by its UUIDs.
    match = CODEX.fullmatch(f"archived_sessions/{native}.jsonl") if provider == "codex" else None
    return "_".join(filter(None, match.groups())) if match else native


def signature(s):
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or reparse(s):
        raise ValueError("unsafe file")
    if os.name == "nt":
        return [None, None, s.st_size, None, s.st_mtime_ns]
    return [s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns]


@contextmanager
def opened(directory, name):
    if os.name == "nt":
        import _winapi
        import msvcrt

        path = directory / name
        if path.resolve(strict=True) != path.absolute():
            raise ValueError("link")
        # SHARE_READ | SHARE_WRITE | SHARE_DELETE, OPEN_REPARSE_POINT.
        handle = _winapi.CreateFile(
            str(path), _winapi.GENERIC_READ, 7, 0, _winapi.OPEN_EXISTING, 0x00200000, 0
        )
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            _winapi.CloseHandle(handle)
            raise
    else:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        signature(os.fstat(fd))
        yield stream


def stamp(directory, name):
    try:
        if os.name == "nt":
            return signature((directory / name).lstat())
        return signature(os.stat(name, dir_fd=directory, follow_symlinks=False))
    except FileNotFoundError:
        return None


def safe_stamp(directory, name, counts):
    # A link is refused and counted. The walk goes on, so the files after it are still read.
    try:
        return stamp(directory, name)
    except ERRORS:
        counts["unverified"] += 1
        return True


@contextmanager
def snapshot(directory, names, before):
    if os.name == "nt":
        # A read transaction pins one committed view including WAL pages.
        with closing(readonly(directory / names[0], timeout=0)) as src:
            check_conversation(src)
            # SQLite serialization preserves the schema cookie that backup() rewrites.
            data = src.serialize()
        with io.BytesIO(data) as result:
            yield result
        return
    # Stage a stable pair before SQLite opens it. No checkpoint, recovery, shm creation or
    # symlink following on the source. A concurrent write/checkpoint invalidates the pair.
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / names[0]
        for n, exists in zip(names, before):
            if exists:
                with opened(directory, n) as src, (Path(tmp) / n).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                    if signature(os.fstat(src.fileno())) != exists:
                        raise ValueError("changed")
        if before != [stamp(directory, n) for n in names]:
            raise ValueError("changed")
        target = Path(tmp) / "conversation.sqlite"
        with (
            closing(sqlite3.connect(base)) as src,
            closing(sqlite3.connect(target)) as dst,
        ):
            src.execute("PRAGMA trusted_schema=OFF")
            check_conversation(src)
            src.backup(dst)
            if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("integrity")
        with target.open("rb") as result:
            yield result


def check_conversation(db):
    tables = {
        r[0]
        for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not {"steps", "trajectory_metadata_blob"} <= tables:
        raise ValueError("unknown conversation")
    if os.name == "nt" and db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("integrity")


def files(root, counts):
    def failed(_):
        counts["unverified"] += 1

    if os.name == "nt":
        for folder, dirs, names in os.walk(root, onerror=failed):
            directory = Path(folder)
            for d in dirs.copy():
                if reparse((directory / d).lstat()):
                    dirs.remove(d)
                    counts["skipped"] += 1
            for name in sorted(names):
                yield directory, name, (directory / name).relative_to(root).as_posix()
        return

    for folder, dirs, names, fd in os.fwalk(
        root, onerror=failed, follow_symlinks=False
    ):
        for d in dirs:
            if not stat.S_ISDIR(os.stat(d, dir_fd=fd, follow_symlinks=False).st_mode):
                counts["skipped"] += 1
        for name in sorted(names):
            yield fd, name, (Path(folder) / name).relative_to(root).as_posix()


def session_valid(stream, kind, key, counts):
    # Metadata can identify aliases. Never relabel a file on a guess.
    first = stream.readline(8 * 1024 * 1024)
    valid = True
    try:
        row = json.loads(first)
        native = row.get("sessionId") if kind == "claude" else row["payload"]["id"]
        if native and native != key:
            counts["unresolved"] += 1
            valid = False
    except (ValueError, KeyError, TypeError, AttributeError):
        counts["torn"] += 1
        valid = False
    if first:
        stream.seek(-1, os.SEEK_END)
    if stream.read(1) != b"\n":
        counts["torn"] += 1
        valid = False
    stream.seek(0)
    return valid


@contextmanager
def decoded(stream, compressed):
    if not compressed:
        yield stream
        return
    if os.name == "nt":
        from compression import zstd

        with tempfile.TemporaryFile() as output:
            try:
                with zstd.open(stream, "rb") as reader:
                    shutil.copyfileobj(reader, output)
            except (EOFError, zstd.ZstdError) as exc:
                raise ValueError("invalid zstd") from exc
            output.seek(0)
            yield output
        return
    # launchd omits Homebrew from PATH. Feed the already checked descriptor to zstd.
    paths = [p for p in os.get_exec_path() if os.path.isabs(p)]
    paths.extend(["/opt/homebrew/bin", "/usr/local/bin"])
    zstd = shutil.which("zstd", path=os.pathsep.join(paths))
    if not zstd:
        raise ValueError("missing zstd")
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(
            [zstd, "-qdc"],
            stdin=stream,
            stdout=output,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if result.returncode:
            raise ValueError("invalid zstd")
        output.seek(0)
        yield output


@contextmanager
def stable_input(data, size):
    # Bound a growing input. Never pass a partial revision to the inventory.
    with tempfile.SpooledTemporaryFile(max_size=2**20) as staged:
        remaining = size
        while remaining and (block := data.read(min(remaining, 256 * 1024))):
            staged.write(block)
            remaining -= len(block)
        if remaining:
            raise ValueError("short read")
        staged.seek(0)
        yield staged


def collect_file(directory, name, identity, path, archive):
    kind, _, _, _, category, key = identity
    database = kind == "neon" and category == "session"

    names = (name, name + "-wal", name + "-journal") if database else (name,)
    before = [stamp(directory, n) for n in names]
    if not before[0] or (database and before[2]):
        raise ValueError("unavailable")
    if archive.unchanged(identity, path, before):
        return

    def read_stamps(stream):
        after = [stamp(directory, n) for n in names]
        if not database and before == after:
            after = [signature(os.fstat(stream.fileno()))]
            if before == after and stream.tell() != before[0][2]:
                raise ValueError("incomplete read")
        return after

    source = snapshot(directory, names, before) if database else opened(directory, name)
    compressed = kind == "codex" and name.endswith(".zst")
    with source as stream, decoded(stream, compressed) as data:
        validation = Counter() if os.name == "nt" else archive.counts
        unresolved = validation["unresolved"]
        valid = (
            database
            or (category != "session" and kind != "codex")
            or session_valid(data, kind, key.split("_", 1)[0], validation)
        )
        stage = os.name == "nt" and not database and not compressed
        with (stable_input(data, before[0][2]) if stage else nullcontext(data)) as ready:
            if os.name == "nt":
                after = read_stamps(stream)
                if before != after:
                    archive.file_read(identity, before, after, False)
                    return
                archive.counts.update(validation)
            second = identity in archive.observed
            matched = archive.add(identity, path, ready)
        after = read_stamps(stream)
        if second and valid and before == after and archive.second_copy(identity, path):
            archive.counts["filesRead"] += 1
            return
        # A torn file is still archived whole. One that names another session proves nothing.
        torn = matched and not valid and validation["unresolved"] == unresolved
        archive.file_read(identity, before, after, valid and matched, torn)


def collect(root, sub, scope, archive):
    kind, origin, owner, account = scope
    counts = archive.counts
    try:
        info = (root / sub).lstat()
    except FileNotFoundError:
        if kind == "neon" and sub == "media_cas":
            return 0
        # Codex creates this folder when it archives its first session.
        if (kind, sub) == ("codex", "archived_sessions") and not any(
            name[:4] == scope and item["path"].startswith(f"{sub}/")
            for name, item in archive.latest.items()
        ):
            return 0
        raise
    if not stat.S_ISDIR(info.st_mode) or reparse(info):
        raise ValueError("link")
    sessions = 0
    for directory, name, relative in files(root / sub, counts):
        path = (Path(sub) / relative).as_posix()
        match = {"claude": CLAUDE, "codex": CODEX, "neon": CONVERSATION}[
            kind
        ].fullmatch(path)
        if match:
            category, key = "session", match[1]
            if kind == "codex":
                path = path.removesuffix(".zst")
                if match[2]:
                    # A second UUID names a separate rollout sharing the session ID.
                    category, key = "sidecar", f"{key}_{match[2]}"
        elif kind == "claude" and re.fullmatch(r"[^/]+/memory/[^/]+\.md", path):
            safe_stamp(directory, name, counts)
            continue
        elif kind == "claude" and SIDECAR.fullmatch(path) and not SECRET.search(name):
            category, key = "sidecar", path
        elif kind == "neon" and MEDIA.fullmatch(path):
            category, key = "media", path
        elif kind == "neon" and re.fullmatch(
            rf"conversations/{UUID}\.db-(?:wal|shm)", path
        ):
            if not safe_stamp(directory, name.rsplit("-", 1)[0], counts):
                counts["skipped"] += 1
            continue
        else:
            counts["skipped"] += 1
            continue
        identity = (*scope, category, key)
        try:
            collect_file(directory, name, identity, path, archive)
        except ERRORS as exc:
            if getattr(exc, "winerror", None) not in (32, 33):
                archive.failed.add(identity)
                continue
            counts["locked"] += 1
            archive.retry_file(identity)
        if category == "session":
            sessions += 1
            archive.native.add((kind, origin, owner, account, key))
    return sessions


def readonly(path, *, timeout=5.0):
    for suffix in ("", "-wal", "-shm", "-journal"):
        try:
            signature(Path(str(path) + suffix).lstat())
        except FileNotFoundError:
            if not suffix:
                raise
    db = sqlite3.connect(
        path.absolute().as_uri() + "?mode=ro", uri=True, timeout=timeout
    )
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("BEGIN")
    return db


def new_prune_mark(config, started, now):
    # A mark schedules the next deletion. A busy or old source must not
    # delay a drain or hide a newer mark on another registered source.
    for source in config["sources"]:
        if source["kind"] != "t3" or not source.get("root"):
            continue
        try:
            root = Path(source["root"]).expanduser()
            if root.resolve(strict=True) != root.absolute():
                continue
            with closing(readonly(root / "statev2.sqlite", timeout=0)) as db:
                row = db.execute("""
                    SELECT updated_at FROM orchestration_v2_projection_metadata
                    WHERE projection_name='event-log-prune-mark'""").fetchone()
            if row:
                mark = datetime.fromisoformat(row[0])
                if mark.tzinfo is not None and started < mark.timestamp() <= now:
                    return True
        except ERRORS:
            continue
    return False


def deleted_threads(db):
    try:
        return {
            row[0]
            for row in db.execute(
                "SELECT thread_id FROM orchestration_v2_projection_threads WHERE deleted_at IS NOT NULL"
            )
        }
    except sqlite3.Error:
        # Without T3's mark every absent row stays a loss.
        return set()


def purged_rows(scope, deleted, archive):
    # T3 removes the messages, message events and runs of a deleted thread for good. It keeps
    # the thread row with its mark, and the provider bindings, so an absent binding is a loss.
    threads = {
        "prompt": lambda row: row["threadId"],
        "event": lambda row: row[1]["threadId"],
        "run": lambda row: row[0],
    }
    return {
        name
        for name, item in archive.latest.items()
        if deleted
        and name[:4] == scope
        and name[4] in threads
        and name not in archive.observed
        and threads[name[4]](archive.read_row(item)) in deleted
    }


def prune_candidates(db, scope, archive, fingerprint):
    # ProjectionMaintenance publishes the inclusive boundary before deleting
    # pages. Only consider absent user events, never the mark for the next pass.
    prefix = (*scope, "event")
    missing = [
        name
        for name in archive.latest
        if len(name) == 6 and name[:5] == prefix and name not in archive.observed
    ]
    if not missing:
        return {}
    try:
        [(through,)] = db.execute("""
            SELECT last_sequence FROM orchestration_v2_projection_metadata
            WHERE projection_name='event-log-pruned-through'""")
        if type(through) is not int or through <= 0:
            return {}
        # Both prune paths retain stream heads and anchors borrowed by
        # surviving subagent and turn item events.
        anchors = {
            row[0]
            for row in db.execute(
                """
                SELECT json_extract(payload_json,'$.promptSequence')
                FROM orchestration_events AS e
                WHERE event_type IN ('subagent.updated','turn-item.updated')
                  AND json_type(payload_json,'$.promptSequence')='integer'
                  AND (sequence > ? OR sequence = (
                    SELECT MAX(sequence) FROM orchestration_events
                    WHERE aggregate_kind=e.aggregate_kind AND stream_id=e.stream_id
                  ))""",
                (through,),
            )
        }
        candidates = {}
        for name in missing:
            seq, msg = archive.read_row(archive.latest[name])
            if (
                type(seq) is not int
                or not 0 < seq <= through
                or seq in anchors
                or not isinstance(msg, dict)
                or msg.get("role") != "user"
                or not all(
                    isinstance(msg.get(k), str) and msg[k] for k in ("threadId", "id")
                )
                or not isinstance(msg.get("text"), str)
            ):
                continue
            thread = msg["threadId"]
            if db.execute(
                """
                SELECT 1 FROM orchestration_events
                WHERE aggregate_kind='thread' AND stream_id=? AND sequence>?
                  AND NOT EXISTS (SELECT 1 FROM orchestration_events WHERE sequence=? OR event_id=?)
                LIMIT 1""",
                (thread, seq, seq, name[-1]),
            ).fetchone():
                candidates.setdefault((thread, msg["id"]), []).append(
                    (name, seq, fingerprint(msg))
                )
        return candidates
    except (sqlite3.Error, ValueError):
        return {}


def prompts(db, scope, accounts, archive):
    counts = archive.counts

    def fingerprint(msg):
        return archive.digest(
            json.dumps(
                [
                    msg.get(k)
                    for k in ("id", "threadId", "runId", "text", "attachments")
                ],
                sort_keys=True,
            ).encode()
        )

    events = {}
    projected = {}
    message_runs = set()
    bindings = {}
    runs = set()
    for seq, eid, version, raw in db.execute("""
        SELECT sequence,event_id,application_event_version,payload_json FROM orchestration_events
        WHERE event_type='message.updated' ORDER BY sequence"""):
        if version != 2:
            counts["unknownVersion"] += 1
            continue
        msg = json.loads(raw)
        if msg["role"] != "user":
            continue
        if not isinstance(msg.get("text"), str):
            counts["promptGaps"] += 1
        archive.row((*scope, "event", eid), [seq, msg])
        events[msg["id"]] = (seq, fingerprint(msg))
        counts["promptEvents"] += 1
    deleted = deleted_threads(db)
    candidates = prune_candidates(db, scope, archive, fingerprint)
    for mid, thread, raw in db.execute(
        "SELECT message_id,thread_id,payload_json FROM orchestration_v2_projection_messages WHERE role='user'"
    ):
        msg = json.loads(raw)
        projected[mid] = msg["threadId"]
        if msg.get("runId"):
            message_runs.add(msg["runId"])
        # Compare the newest update even when only part of a prune has run.
        identity = (*scope, "prompt", mid)
        archive.row(identity, msg)
        updates = candidates.get((thread, mid), [])
        latest = events.get(mid, (0, None))
        for _, seq, digest in updates:
            if seq > latest[0]:
                latest = (seq, digest)
        if (
            not isinstance(msg.get("text"), str)
            or msg.get("id") != mid
            or msg.get("threadId") != thread
            or msg.get("role") != "user"
        ):
            counts["promptGaps"] += 1
        elif latest[1] == fingerprint(msg):
            archive.pruned.update(name for name, _, _ in updates)
        elif (
            latest[1] is None
            and archive.accepted.get(identity, {}).get("digest")
            == archive.observed[identity]["digest"]
        ):
            counts["acceptedPromptGaps"] += 1
        else:
            counts["promptGaps"] += 1
    counts["prompts"] += len(projected)
    counts["eventOnly"] += len(events.keys() - projected.keys())
    if not projected:
        counts["empty"] += 1
    for tid, raw in db.execute(
        "SELECT provider_thread_id,payload_json FROM orchestration_v2_projection_provider_threads"
    ):
        t = json.loads(raw)
        native = (t.get("nativeThreadRef") or {}).get("nativeId")
        kind = DRIVERS.get(t["driver"])
        account = accounts.get(t["providerInstanceId"])
        bindings[tid] = t["appThreadId"]
        archive.row(
            (*scope, "binding", tid),
            [t["appThreadId"], t["driver"], t["providerInstanceId"], account, native],
        )
        if not (native and account and kind):
            counts["unresolved"] += 1
        else:
            archive.bound.add((kind, scope[1], scope[2], account, native))
    for rid, raw in db.execute(
        "SELECT run_id,payload_json FROM orchestration_v2_projection_runs"
    ):
        run = json.loads(raw)
        runs.add(rid)
        mid = run.get("userMessageId")
        tid = run.get("providerThreadId")
        thread = run["threadId"]
        archive.row(
            (*scope, "run", rid),
            [thread, mid, tid, run.get("providerInstanceId"), run["ordinal"]],
        )
        if mid:
            counts["runReferences"] += 1
            # A purge removes the messages of a deleted thread before its runs.
            if projected.get(mid) != thread and (mid in projected or thread not in deleted):
                counts["runGaps"] += 1
        if tid and bindings.get(tid) != thread:
            counts["runGaps"] += 1

    counts["runGaps"] += len(message_runs - runs)
    archive.purged |= purged_rows(scope, deleted, archive)


def real_folder(path):
    root = Path(path).expanduser()
    info = root.lstat()
    if root.resolve(strict=True) != root.absolute() or not stat.S_ISDIR(info.st_mode):
        raise ValueError("link")
    return root, info


def collect_copy(scope, path, archive):
    """Read one folder without registering it as a source."""
    if not all(isinstance(s, str) and s for s in scope):
        raise ValueError("scope")
    root, _ = real_folder(path)
    for sub in FOLDERS[scope[0]]:
        # A copy need not hold every folder. The list of IDs proves it is complete.
        if os.path.lexists(root / sub):
            collect(root, sub, scope, archive)


def scan(config, archive):
    counts = archive.counts
    roots = {}
    registered = set()
    if not config["sources"]:
        counts["empty"] += 1
    for source in config["sources"]:
        scope = tuple(source[k] for k in ("kind", "origin", "owner", "account"))
        kind, origin, owner, _ = scope
        if not all(isinstance(s, str) and s for s in scope):
            raise ValueError("scope")
        registered.add(scope)
        # A registered but unreachable scope never falls back to a cache.
        if not source.get("root"):
            counts["unverified"] += 1
            archive.unread.add(scope)
            continue
        try:
            root, info = real_folder(source["root"])
            identity = (
                (kind, root.absolute())
                if os.name == "nt"
                else (kind, info.st_dev, info.st_ino)
            )
            if identity in roots:
                counts["duplicates" if scope == roots[identity] else "conflicts"] += 1
                continue
            roots[identity] = scope
            if kind == "t3":
                with closing(readonly(root / "statev2.sqlite")) as db:
                    prompts(db, scope, source["accounts"], archive)
            elif kind == "history":
                before = len(archive.expected)
                with closing(readonly(root / "history.sqlite")) as db:
                    for provider, label, native in db.execute(
                        "SELECT source,account,session_id FROM sessions WHERE machine=? AND is_subagent=0",
                        (origin,),
                    ):
                        key = history_key(provider, native)
                        archive.expected.add((provider, origin, owner, label, key))
                if len(archive.expected) == before:
                    counts["empty"] += 1
            else:
                archive.provider_scopes.add(scope)
                unverified = counts["unverified"]
                found = 0
                for sub in FOLDERS[kind]:
                    try:
                        found += collect(root, sub, scope, archive)
                    except ERRORS:
                        counts["unverified"] += 1
                if not found:
                    counts["empty"] += 1
                if not found or counts["unverified"] != unverified:
                    archive.unread.add(scope)
        except ERRORS:
            counts["unverified"] += 1
            archive.unread.add(scope)

    # A missing configuration entry is still a gap even for a source which never
    # returned a file. Its registration is independent of the source inventory.
    if registered:
        archive.row(
            ("registry", "", "", "", "sources", ""),
            sorted(registered | archive.registered),
        )
    counts["unverified"] += len(archive.registered - registered)
