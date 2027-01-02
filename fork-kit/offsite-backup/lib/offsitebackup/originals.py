"""Private, append-only provider export. Only integer coverage totals may leave this process."""

import argparse
import hmac
import io
import json
import os
import shutil
import sqlite3
import stat
import tempfile
import time
import zlib
from collections import Counter
from contextlib import closing
from pathlib import Path

from . import sources

if os.name == "nt":
    import msvcrt
else:
    import fcntl


def encode(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode()


def require(ok):
    if not ok:
        raise ValueError("invalid archive")


class Refused(ValueError):
    """An import that changed nothing. Carries counts only, never an ID or a path."""

    def __init__(self, **counts):
        super().__init__()
        self.counts = {k: v for k, v in counts.items() if v}


def item_name(identity):
    # Provider, origin, owner, account and native ID, without the kind of file.
    return (*identity[:4], identity[5])


def initialize(folder):
    # Explicit initialization. Losing a mount or key must never start another history.
    private_path(folder)
    folder.mkdir(mode=0o700)
    key = os.urandom(32)
    (folder / "inventory.key").write_bytes(key)
    with closing(sqlite3.connect(folder / "originals.sqlite")) as db, db:
        db.executescript("""
            CREATE TABLE blocks(id BLOB PRIMARY KEY, data BLOB NOT NULL);
            CREATE TABLE revisions(n INTEGER PRIMARY KEY, record BLOB NOT NULL);
            CREATE TABLE head(version INTEGER PRIMARY KEY, captured INTEGER, seal BLOB);
        """)
        db.execute(
            "INSERT INTO head VALUES(1,0,?)", (hmac.digest(key, b"0", "sha256"),)
        )


class Inventory:
    def __init__(self, db, key, write, counts):
        self.db, self.key, self.write, self.counts = db, key, write, counts
        self.chain = hmac.new(key, digestmod="sha256")
        self.latest = {}
        self.observed = {}
        self.pruned = set()
        self.purged = set()
        self.longest = {}
        self.native = set()
        self.bound = set()
        self.expected = set()
        self.registered = set()
        self.provider_scopes = set()
        self.unread = set()
        self.note = None

    def digest(self, data):
        return hmac.digest(self.key, data, "sha256").hex()

    def index(self, record):
        item = json.loads(record)
        name = tuple(item["identity"])
        self.chain.update(len(record).to_bytes(8, "big") + record)
        self.longest[name] = max(self.longest.get(name, 0), item["length"])
        self.latest[name] = item
        self.counts["revisions"] += 1

    def inspect(self, retry=False):
        if not retry:
            require(self.db.execute("PRAGMA quick_check").fetchall() == [("ok",)])
        [(self.version, self.captured, seal, *extra)] = self.db.execute(
            "SELECT * FROM head"
        )
        require(self.version in (1, 2) and len(extra) == self.version - 1)
        state = extra[0] if extra else None
        require(self.version == 1 or isinstance(state, bytes))
        for (record,) in self.db.execute("SELECT record FROM revisions ORDER BY n"):
            self.index(record)
        require(hmac.compare_digest(self.seal(state), seal))
        self.state = json.loads(state) if state is not None else {}
        self.accepted = {
            tuple(k): v for k, v in self.state.get("acceptedPromptGaps", [])
        }
        self.accepted_losses = {
            tuple(k): v for k, v in self.state.get("acceptedLosses", [])
        }
        require(bool(self.captured) == any(k[0] != "registry" for k in self.latest))
        registry = self.latest.get(("registry", "", "", "", "sources", ""))
        if registry:
            self.registered = {tuple(record) for record in self.read_row(registry)}

    def read_row(self, item):
        buf = io.BytesIO()
        self.read(item, buf)
        return json.loads(buf.getvalue())

    def seal(self, state):
        chain = self.chain.copy()
        chain.update(str(self.captured).encode())
        if state is not None:
            chain.update(b"\0scan\0" + state)
        return chain.digest()

    def begin_scan(self, config):
        period = config.get("fullReadSeconds", 7 * 86400)
        require(type(period) is int and period >= 0)
        self.started = time.time()
        last = self.state.get("scanned", 0)
        full = self.state.get("full", 0)
        reuse = (
            0 < full <= last <= self.started
            and self.captured <= self.started
            and self.started - full < period
        )
        self.full = full if reuse else self.started
        self.previous = (
            {tuple(k): v for k, v in self.state.get("verified", [])} if reuse else {}
        )
        self.retries = {tuple(k): v for k, v in self.state.get("retries", [])}
        # Only the scan right before this one counts. An older kit in between did not keep it.
        saved, torn = self.state.get("torn", (None, []))
        self.torn = {tuple(k): v for k, v in torn} if saved == last else {}
        self.verified = {}
        self.failed = set()
        self.busy = set()
        self.counts.update(
            filesRead=0, filesUnchanged=0, changedWhileRead=0, sourceBytes=0
        )

    def unchanged(self, identity, path, stamps):
        old = self.latest.get(identity)
        if (
            not old
            or old["path"] != path
            or identity in self.observed
            or identity in self.retries
            or self.previous.get(identity) != stamps
        ):
            return False
        self.observed[identity] = old
        self.verified[identity] = stamps
        self.counts["filesUnchanged"] += 1
        return True

    def retry_file(self, identity):
        if identity not in self.busy:
            self.retries[identity] = self.retries.get(identity, 0) + int(self.write)
            self.busy.add(identity)
        self.verified.pop(identity, None)
        self.torn.pop(identity, None)

    def file_read(self, identity, stamps, after, valid, torn=False):
        self.counts["filesRead"] += 1
        before = self.torn.pop(identity, None)
        if stamps != after:
            self.counts["changedWhileRead"] += 1
            if os.name == "nt" and after[0]:
                self.retry_file(identity)
                return
            self.retries[identity] = self.retries.get(identity, 0) + 1
            if self.retries[identity] >= 3 or not after[0]:
                self.failed.add(identity)
        elif os.name == "nt" and not self.write and self.retries.get(identity):
            # A read-only check cannot finish a missed capture.
            return
        elif not valid:
            # Even a pending file first seen by check can disappear before capture.
            self.retries[identity] = 0
            if torn:
                # Archived to its last byte. Settled once a later scan finds it unchanged.
                self.torn[identity] = [stamps, bool(before and before[0] == stamps)]
        else:
            self.retries.pop(identity, None)
            # A coarse filesystem clock can hide another write in the same tick.
            if all(max(s[3] or 0, s[4]) < (self.started - 2) * 1e9 for s in stamps if s):
                self.verified[identity] = stamps

    def track_retries(self, seen):
        if self.busy:
            self.counts["busy"] = len(self.busy)
        if seen is not None and self.write:
            # Let check distinguish loss from an item that appeared after this scan.
            seen.update(self.observed)
            seen.update(self.busy)
            if self.busy:
                self.counts["attempts"] = max(self.retries[k] for k in self.busy)
            return

        self.failed.update(self.retries.keys() - self.observed.keys() - self.busy)
        if seen is None:
            return
        pending = {k for k, item in self.observed.items() if self.latest.get(k) != item}
        self.counts["laterPending"] = len(pending & seen)
        self.counts["laterBusy"] = len(self.busy & seen)
        new = (pending | self.busy) - seen
        if new:
            for identity in new:
                self.retries[identity] = self.retries.get(identity, 0) + 1
            self.counts["attempts"] = max(self.retries[k] for k in new)

    def save_scan(self):
        self.counts["unverified"] += len(self.failed)
        for identity in self.failed:
            self.verified.pop(identity, None)
            self.torn.pop(identity, None)
            self.retries.setdefault(identity, 0)
        self.review_losses()
        finished = time.time()
        if finished < self.started:
            self.verified.clear()
        self.state.update(
            scanned=finished,
            full=self.full,
            verified=list(self.verified.items()),
            retries=list(self.retries.items()),
            torn=[finished, list(self.torn.items())],
        )
        self.save_state()

    def review_losses(self):
        stored = {item_name(k) for k in self.latest}
        # A session that comes back ends its decision. Losing it again is a new loss.
        for name in (stored | {item_name(k) for k in self.present}) & self.accepted_losses.keys():
            del self.accepted_losses[name]
        # First seen by check, gone before any capture. Partly archived items do not qualify.
        vanished = {
            k
            for k in self.retries.keys() - self.present - self.latest.keys()
            if k[:4] in self.provider_scopes
        }
        for counter, names in (
            ("missingNative", self.absent_native),
            ("missingHistory", self.absent_history),
            ("unverified", [item_name(k) for k in vanished & self.failed]),
        ):
            self.counts[ACCEPTED[counter]] = sum(n in self.accepted_losses for n in names)
        # Only a complete read of the provider's folder can prove that an item is gone.
        lost = self.absent_native | self.absent_history | {item_name(k) for k in vanished}
        readable = self.provider_scopes - self.unread
        present = {item_name(k) for k in self.present}
        self.state.update(
            losses=sorted(n for n in lost - stored - present if n[:4] in readable),
            acceptedLosses=list(self.accepted_losses.items()),
        )

    def accept_gaps(self, request):
        require(self.captured and (request.get("items") or request.get("sessions")))
        if request.get("sessions"):
            self.accept_losses(request["sessions"])
        if request.get("items"):
            self.accept_prompts(request)
        self.save_state()

    def accept_losses(self, entries):
        lost = {tuple(name) for name in self.state.get("losses", [])}
        for entry in entries:
            name = tuple(entry[k] for k in ("provider", "origin", "owner", "account", "id"))
            reason = entry["reason"]
            require(isinstance(reason, str) and reason.strip())
            require(name in lost)
            decision = {"reason": reason}
            require(self.accepted_losses.setdefault(name, decision) == decision)
        self.state["acceptedLosses"] = list(self.accepted_losses.items())
        self.counts["acceptedLosses"] = len(self.accepted_losses)

    def accept_prompts(self, request):
        scope = ("t3", request["origin"], request["owner"], request["account"])
        messages_with_events = {
            self.read_row(item)[1]["id"]
            for name, item in self.latest.items()
            if name[:5] == (*scope, "event")
        }
        for entry in request["items"]:
            name = (*scope, "prompt", entry["id"])
            reason = entry["reason"]
            require(isinstance(reason, str) and reason.strip())
            require(name in self.latest and entry["id"] not in messages_with_events)
            prompt = self.latest[name]
            msg = self.read_row(prompt)
            require(
                msg["threadId"] == entry["threadId"]
                and msg["id"] == entry["id"]
                and msg["role"] == "user"
                and isinstance(msg["text"], str)
            )
            decision = {"digest": prompt["digest"], "reason": reason}
            require(self.accepted.setdefault(name, decision) == decision)
        self.state["acceptedPromptGaps"] = list(self.accepted.items())
        self.counts["acceptedPromptGaps"] = len(self.accepted)

    def import_copy(self, request):
        # Another copy, not the original. The sealed note keeps the two apart.
        note, ids = request["note"], request["ids"]
        require(isinstance(note, str) and note.strip())
        require(isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids))
        scope = tuple(request[k] for k in ("provider", "origin", "owner", "account"))
        # Only a scan may start a history. Its time decides whether the archive is stale.
        if not self.captured:
            raise Refused(neverCaptured=1)
        listed = {(*scope, i) for i in ids}
        stored = {item_name(k) for k in self.latest if k[0] != "registry"}
        self.begin_scan(request)
        self.note = note
        sources.collect_copy(scope, request["root"], self)
        found = {item_name(k) for k in self.observed}
        unread = ("conflicts", "duplicates", "locked", "skipped", "torn", "unresolved", "unverified")
        refused = Counter({k: self.counts[k] for k in unread})
        refused.update(
            alreadyArchived=len(listed & stored),
            notFound=len(listed - found),
            notListed=len(found - listed),
            unverified=len(self.failed | self.busy | self.retries.keys() & self.observed.keys()),
        )
        if any(refused.values()):
            raise Refused(**refused)
        # These items are no longer lost, accepted as lost, or waiting for another read.
        for key, name in (("losses", tuple), ("acceptedLosses", lambda e: tuple(e[0]))):
            self.state[key] = [e for e in self.state.get(key, []) if name(e) not in found]
        self.state["retries"] = [
            e for e in self.state.get("retries", []) if item_name(e[0]) not in found
        ]
        self.counts["imported"] = len(found)
        self.save_state()

    def save_state(self):
        state = encode(self.state)
        if self.version == 1:
            self.db.execute("ALTER TABLE head ADD COLUMN scan BLOB")
        self.db.execute(
            "UPDATE head SET version=2,captured=?,seal=?,scan=?",
            (self.captured, self.seal(state), state),
        )

    def read(self, item, target=None):
        digest = hmac.new(self.key, digestmod="sha256")
        length = 0
        for block in item["blocks"]:
            [(packed,)] = self.db.execute(
                "SELECT data FROM blocks WHERE id=?", (bytes.fromhex(block),)
            )
            data = zlib.decompress(packed)
            require(self.digest(data) == block)
            digest.update(data)
            length += len(data)
            if target is not None:
                target.write(data)
        require(length == item["length"] and digest.hexdigest() == item["digest"])

    def verify(self, output=None, after=None):
        if output:
            private_path(output)
            output.mkdir(mode=0o700)
        if after is None:
            rows = self.db.execute("SELECT n,record FROM revisions ORDER BY n")
        else:
            self.counts["verifiedRevisions"] = 0
            rows = self.db.execute("SELECT n,record FROM revisions WHERE n>? ORDER BY n", (after,))
        for n, raw in rows:
            item = json.loads(raw)
            if output:
                # A manifest can never supply an output path.
                with (output / str(n)).open("xb") as target:
                    self.read(item, target)
                (output / f"{n}.json").write_bytes(raw)
            else:
                self.read(item)
            self.counts["verifiedRevisions"] += 1

    def add(self, identity, path, stream):
        digest = hmac.new(self.key, digestmod="sha256")
        blocks = []
        length = 0
        while data := stream.read(256 * 1024):
            block = self.digest(data)
            if (
                self.write
                and not self.db.execute(
                    "SELECT 1 FROM blocks WHERE id=?", (bytes.fromhex(block),)
                ).fetchone()
            ):
                self.db.execute(
                    "INSERT INTO blocks VALUES(?,?)",
                    (bytes.fromhex(block), zlib.compress(data, 1)),
                )
            digest.update(data)
            blocks.append(block)
            length += len(data)
        item = {
            "identity": list(identity),
            "path": path,
            "length": length,
            "digest": digest.hexdigest(),
            "blocks": blocks,
        }
        if self.note:
            item["source"] = self.note
        duplicate = identity in self.observed
        if duplicate:
            self.verified.pop(identity, None)
            if self.observed[identity]["digest"] != item["digest"]:
                self.counts["conflicts"] += 1
                # Preserve both copies, even during an interrupted archive move.
                identity = (*identity, path)
                item["identity"] = list(identity)
            else:
                self.counts["duplicates"] += 1
                return False
        self.observed[identity] = item
        if identity[0] != "registry":
            self.counts["sourceBytes"] += length
        old = self.latest.get(identity)
        shortened = identity[4] in (
            "session",
            "sidecar",
            "media",
        ) and length < self.longest.get(identity, 0)
        # The longer first copy went away. This file is the second one, still whole.
        copy = self.latest.get((*identity, path))
        shortened = shortened and not (copy and copy["digest"] == item["digest"])
        if shortened:
            self.counts["shortened"] += 1
        if old != item:
            if old and old["digest"] == item["digest"]:
                self.counts["moves"] += 1
            elif old and old["length"] == length:
                self.counts["replacements"] += 1
            if self.write:
                record = encode(item)
                self.db.execute("INSERT INTO revisions(record) VALUES(?)", (record,))
                self.index(record)
            else:
                self.counts["pending"] += 1
        return not duplicate and not shortened and self.latest.get(identity) == item

    def second_copy(self, identity, path):
        # The first copy's own read decides its retries once both copies are archived.
        name = (*identity, path)
        name = name if name in self.observed else identity
        return self.latest.get(name) == self.observed[name]

    def row(self, identity, data):
        matched = self.add(identity, "", io.BytesIO(encode(data)))
        if os.name == "nt" and self.write and matched:
            self.retries.pop(identity, None)

    def reconcile(self):
        absent = self.latest.keys() - self.observed.keys() - self.busy
        # A torn file that had settled before it expired has no later bytes to lose.
        for k in absent & self.torn.keys() - self.failed:
            if self.torn[k][1] and k[:4] in self.provider_scopes:
                del self.torn[k]
                self.retries.pop(k, None)
        pruned = absent & self.pruned
        purged = (absent & self.purged) - pruned
        archived = {
            k
            for k in absent
            # A second copy carries its path as a seventh part. It expires like any other.
            if (
                # An imported copy has no provider folder of its own to come back to.
                "source" in self.latest[k]
                or (k[:4] in self.provider_scopes and k[4] in ("session", "sidecar"))
            )
            and k not in self.retries
            and k not in self.failed
        }
        # A Codex sidecar is a second rollout file, which agent history lists by its own name.
        covered = self.native | {
            item_name(k)
            for k in archived | self.observed.keys()
            if k[4] == "session" or (k[0] == "codex" and k[4] == "sidecar")
        }
        self.counts.update(
            archivedOnly=len(archived),
            sourceItems=sum(k[0] != "registry" for k in self.observed),
            destinationItems=sum(k[0] != "registry" for k in self.latest),
            missing=len(absent - pruned - purged - archived),
            prunedEvents=len(pruned),
            deletedThreadRows=len(purged),
            nativeSessions=len(self.native),
            unbound=len(self.native - self.bound),
            missingNative=len(self.bound - covered),
            missingHistory=len(self.expected - covered),
        )
        self.absent_native = self.bound - covered
        self.absent_history = self.expected - covered
        # Unreadable and busy files still exist.
        self.present = self.observed.keys() | self.busy | self.failed
        # Include the ordered chunk references, scope, lengths and restore paths.
        for name, item in self.observed.items():
            if self.latest.get(name) != item and self.write:
                raise ValueError("inventory mismatch")
        if self.write and self.counts["sourceItems"]:
            self.captured = int(time.time())


FAILURES = (
    "busy",
    "missing",
    "missingNative",
    "missingHistory",
    "shortened",
    "conflicts",
    "stale",
    "pending",
    "empty",
    "unverified",
    "skipped",
    "runGaps",
    "promptGaps",
    "unresolved",
    "unknownVersion",
    "torn",
)
# These counters keep the raw total. Losses accepted by name are subtracted from it.
ACCEPTED = {
    "missingNative": "acceptedMissingNative",
    "missingHistory": "acceptedMissingHistory",
    "unverified": "acceptedUnverified",
}


def private_path(folder):
    if os.name == "nt":
        # Python 3.14 creates mode 0700 directories with an owner/admin ACL.
        path = folder.absolute()
        require(path.resolve() == path and Path.home().resolve() in path.parents)


def validate_store(folder):
    private_path(folder)
    for path in (folder, folder / "inventory.key", folder / "originals.sqlite"):
        s = path.lstat()
        if os.name == "nt":
            require(not sources.reparse(s))
        else:
            require(s.st_uid == os.geteuid() and not s.st_mode & 0o077)
        require(
            stat.S_ISDIR(s.st_mode)
            if path == folder
            else stat.S_ISREG(s.st_mode) and s.st_nlink == 1
        )


def run(action, folder, config=None, output=None, *, seen=None, retry=False):
    counts = Counter()
    if action == "init":
        initialize(folder)
        return counts
    validate_store(folder)
    key = (folder / "inventory.key").read_bytes()
    require(len(key) == 32)
    write = action in ("capture", "import")
    if write and shutil.disk_usage(folder).free < config.get("reserveBytes", 8 * 2**30):
        raise OSError("space")
    scan = action in ("capture", "check")
    modify = scan or action in ("accept-gaps", "import")
    mode = "rw" if modify else "ro"
    uri = (folder / "originals.sqlite").absolute().as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE" if modify else "BEGIN")
        archive = Inventory(db, key, write, counts)
        archive.inspect(retry)
        after = db.execute("SELECT coalesce(max(n),0) FROM revisions").fetchone()[0] if retry else None
        if action == "accept-gaps":
            archive.accept_gaps(config)
        if action == "import":
            archive.import_copy(config)
        if scan:
            archive.begin_scan(config)
            sources.scan(config, archive)
            archive.reconcile()
        # A first Windows scan with only busy files has no capture timestamp yet.
        waiting = os.name == "nt" and scan and (archive.busy or counts["pending"])
        if not archive.captured and not waiting:
            counts["empty"] += 1
        if scan and (archive.captured or not waiting):
            if not 0 <= time.time() - archive.captured <= config["maxAgeSeconds"]:
                counts["stale"] += 1
        archive.verify(output, after)
        if scan:
            archive.track_retries(seen)
            archive.save_scan()
        if write and shutil.disk_usage(folder).free < config.get(
            "reserveBytes", 8 * 2**30
        ):
            raise OSError("space")
    return counts


def incomplete(counts, ignore=()):
    return any(
        counts.get(k, 0) > counts.get(ACCEPTED.get(k), 0) for k in FAILURES if k not in ignore
    )


def coverage_gap(receipt):
    capture, check = receipt["capture"], receipt["check"]
    if os.name != "nt":
        return incomplete(capture) or incomplete(check)
    if not check.get("attempts"):
        if check.get("pending", 0) != check.get("laterPending", 0):
            return True
        if check.get("busy", 0) != check.get("laterBusy", 0):
            return True
    return incomplete(capture, ("busy",)) or incomplete(check, ("busy", "pending"))


def receipt_status(receipt, max_age):
    started = receipt["started"]
    if receipt.get("failed"):
        return {"failed": 1}
    if not 0 < started <= receipt["finished"] <= time.time() <= started + max_age:
        return {"stale": 1}
    if coverage_gap(receipt):
        return {"incomplete": 1}
    for counts in (receipt["capture"], receipt["check"]):
        if not counts.get("verifiedRevisions") and not (
            os.name == "nt" and receipt.get("lastFullVerify") and counts.get("verifiedRevisions") == 0
        ):
            return {"incomplete": 1}
    if os.name == "nt" and receipt.get("retry"):
        return {"retry": receipt["retry"]}
    if receipt["capture"].get("busy") or receipt["check"].get("attempts"):
        return {"incomplete": 1}
    return {"ok": 1}


def publish(path, receipt):
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_bytes(encode(receipt))
        staged.replace(path)


def wake(path, config, period, now):
    """Return a skip report or, for an early Windows retry, the last full verification start."""
    try:
        last = json.loads(path.read_bytes())
        report = receipt_status(last, config["maxAgeSeconds"])
        started = last["started"]
        full = last.get("lastFullVerify", started) if os.name == "nt" else started
        if (
            "failed" in report
            or "stale" in report
            or not 0 < full <= started <= now < full + period
            or not all("verifiedRevisions" in last[p] for p in ("capture", "check"))
        ):
            return None, None
    except (FileNotFoundError, ValueError, KeyError, TypeError, AttributeError):
        return None, None
    if sources.new_prune_mark(config, started, now):
        return None, None
    if os.name == "nt" and (last["capture"].get("busy") or last["check"].get("attempts")):
        return None, full
    return report, None


def scheduled(action, target, config):
    max_age = config["maxAgeSeconds"]
    period = config.get("captureEverySeconds", min(86400, max_age))
    require(type(period) is int and type(max_age) is int and 0 < period <= max_age)
    if action == "due":
        due = wake(target, config, period, time.time())[0] is None
        return {"due": int(due)}, int(not due)

    folder = target
    validate_store(folder)
    path = folder / "provider-archive-receipt.json"
    if action == "status":
        report = receipt_status(json.loads(path.read_bytes()), max_age)
        return report, int("ok" not in report)

    # Serialize the due decision through publication, including the gap between
    # the two SQLite transactions. A process exit releases the lock.
    lock_path = folder / ("schedule.lock" if os.name == "nt" else "inventory.key")
    with lock_path.open("a+b" if os.name == "nt" else "rb") as lock:
        if os.name == "nt":
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # T3 marks include milliseconds. Keep subsecond precision so another
        # drain in the same second can tell which marks this run covered.
        started = time.time()
        report, full = wake(path, config, period, started)
        if report is not None:
            return {"skipped": 1, **report}, int("ok" not in report)

        receipt = {"started": started}
        if full is not None:
            receipt["lastFullVerify"] = full
        seen = set() if os.name == "nt" else None
        try:
            for phase in ("capture", "check"):
                receipt[phase] = run(phase, folder, config, seen=seen, retry=full is not None)
        except Exception:
            publish(path, {**receipt, "failed": 1})
            raise
        receipt["finished"] = time.time()
        if os.name == "nt":
            attempts = max(receipt["capture"]["attempts"], receipt["check"]["attempts"])
            if attempts and not coverage_gap(receipt):
                receipt["retry"] = attempts
        publish(path, receipt)
        return receipt, int("ok" not in receipt_status(receipt, max_age))


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action",
        choices=(
            "init",
            "accept-gaps",
            "import",
            "capture",
            "check",
            "verify",
            "restore",
            "due",
            "after-drain",
            "status",
        ),
    )
    parser.add_argument(
        "target", type=Path, help="receipt file for due, store otherwise"
    )
    parser.add_argument("argument", nargs="?", type=Path)
    args = parser.parse_args()
    try:
        config = (
            json.loads(args.argument.read_bytes())
            if args.action
            in ("accept-gaps", "import", "capture", "check", "due", "after-drain", "status")
            else None
        )
        if args.action in ("due", "after-drain", "status"):
            result, code = scheduled(args.action, args.target, config)
            print(json.dumps(result, sort_keys=True))
            return code
        output = args.argument if args.action == "restore" else None
        require(args.action != "restore" or output)
        counts = run(args.action, args.target, config, output)
        print(json.dumps(dict(counts), sort_keys=True))
        return int(incomplete(counts))
    except Refused as exc:
        print(json.dumps({"failed": 1, "error": "Refused", **exc.counts}, sort_keys=True))
        return 2
    except Exception as exc:  # noqa: BLE001 - all input failures must be redacted
        # Never pass SQLite errors, source paths, config, or malformed prompt fragments to the journal.
        print(json.dumps({"failed": 1, "error": type(exc).__name__}))
        return 2
