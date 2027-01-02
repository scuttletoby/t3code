"""Focused synthetic tests. Run directly with python3 -IB."""

# fork-ci: may skip Archive.test_windows_items_first_seen_by_check
import hmac
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from offsitebackup import originals as vault

WINDOWS = os.name == "nt"
ID = "11111111-2222-4333-8444-555555555555"
LINE = json.dumps({"sessionId": ID}).encode() + b"\n"


class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home() if WINDOWS else None)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.archive = self.root / "private"
        self.cfg = {"maxAgeSeconds": 3600, "reserveBytes": 0, "sources": []}
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        vault.run("init", self.archive)
        self.sleep = self.enterContext(patch("time.sleep"))

    def source(self, kind, account="one", **extra):
        root = self.root / kind / account
        root.mkdir(parents=True)
        self.cfg["sources"].append(
            dict(
                kind=kind,
                account=account,
                origin="local",
                owner="user",
                root=str(root),
                **extra,
            )
        )
        return root

    def capture(self):
        return vault.run("capture", self.archive, self.cfg)

    def check(self):
        return vault.run("check", self.archive, self.cfg)

    def restored(self):
        folder = self.root / "restored"
        vault.run("restore", self.archive, output=folder)
        return [
            (json.loads(p.read_bytes()), p.with_suffix(""))
            for p in sorted(folder.glob("*.json"))
            if json.loads(p.read_bytes())["identity"][0] != "registry"
        ]

    def claude(self, account="one"):
        project = self.source("claude", account) / "project"
        project.mkdir()
        file = project / f"{ID}.jsonl"
        file.write_bytes(LINE)
        return file

    def test_history_job_orders_capture_and_only_runs_when_due(self):
        file = self.claude()
        self.capture()  # A manually populated store has no scheduled receipt.
        config = self.root / "private config.json"
        config.write_bytes(vault.encode(self.cfg))
        kit = Path(__file__).resolve().parents[1]
        job = kit / "macos/drain-and-capture"

        def windows(action, notify=False):
            script = kit / "windows/provider-archive.ps1"
            if notify:
                wrapper = self.root / "notify.ps1"
                wrapper.write_text(
                    "function New-Object { [pscustomobject]@{} | Add-Member "
                    "ScriptMethod Popup { Write-Host POPUP } -PassThru }\n"
                    "& $args[0] Monitor $args[1] $args[2] $args[3] -Notify\n"
                    "exit $LASTEXITCODE"
                )
            return subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    *([wrapper, script] if notify else [script, action]),
                    self.archive,
                    config,
                    sys.executable,
                ],
                capture_output=True,
            )

        def drain(script):
            if WINDOWS:
                with file.open("ab") as stream:
                    stream.write(b"{}\n")
                return windows("Capture")
            return subprocess.run(
                [job, self.archive, config, "/bin/sh", "-c", script, "drain", file],
                capture_output=True,
                check=False,
            )

        with self.assertRaises(FileNotFoundError):
            vault.scheduled("status", self.archive, self.cfg)
        if WINDOWS:
            monitor = windows("Monitor")
            self.assertEqual(monitor.returncode, 1)
            self.assertIn(b"RED", monitor.stdout)
            state = Path(f"{config}.monitor.json")

            def age(seconds, *, asleep=False):
                prior = json.loads(state.read_bytes())
                for key in ("since", "outage", "resume"):
                    if prior.get(key):
                        prior[key] -= seconds
                if asleep:
                    prior["lastMonitor"] -= seconds
                vault.publish(state, prior)

            waiting = windows("Monitor", notify=True)
            self.assertEqual((waiting.returncode, waiting.stdout.strip()), (0, b"PENDING"))
            game = vault.encode(dict(self.cfg, deferWhileRunning=["powershell"]))
            config.write_bytes(game)
            deferred = windows("Capture")
            self.assertEqual(json.loads(deferred.stdout), {"deferred": 1})
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(5 * 3600)
            config.write_bytes(vault.encode(self.cfg))
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
        else:
            self.assertEqual(drain("exit 7").returncode, 7)
        with self.assertRaises(FileNotFoundError):
            vault.scheduled("status", self.archive, self.cfg)

        first = drain('printf "{}\\n" >> "$1"')
        self.assertEqual(first.returncode, 0, (first.stdout, first.stderr))
        receipt = json.loads(first.stdout)
        self.assertEqual(receipt["capture"]["revisions"], 3)
        self.assertEqual(receipt["check"]["verifiedRevisions"], 3)
        self.assertEqual(vault.scheduled("status", self.archive, self.cfg)[1], 0)
        if WINDOWS:
            monitor = windows("Monitor")
            self.assertEqual(monitor.returncode, 0)
            self.assertIn(b"GREEN", monitor.stdout)
            import msvcrt

            path = self.archive / "provider-archive-receipt.json"
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"GREEN")
            stale = dict(receipt, started=receipt["started"] - 86400)
            vault.publish(path, stale)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            config.write_bytes(game)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(5 * 3600)
            config.write_bytes(vault.encode(self.cfg))
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(901)
            with (self.archive / "schedule.lock").open("r+b") as lock:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
                self.assertEqual(json.loads(state.read_bytes())["condition"], "Running")
                self.assertEqual(vault.scheduled("status", self.archive, self.cfg)[1], 1)
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            with (self.archive / "schedule.lock").open("r+b") as lock:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                age(7201)
                self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"RED")
            vault.publish(path, receipt)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"GREEN")
            vault.publish(path, stale)
            for _ in range(2):
                config.write_bytes(game)
                self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
                age(11 * 3600)
                config.write_bytes(vault.encode(self.cfg))
                self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            config.write_bytes(game)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(2 * 3600 + 1)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"RED")
            config.write_bytes(vault.encode(self.cfg))
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            vault.publish(path, receipt)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"GREEN")
            vault.publish(path, dict(receipt, retry=1))
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(30 * 3600, asleep=True)
            written = path.stat().st_mtime - 30 * 3600
            os.utime(path, (written, written))
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(901)
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            vault.publish(path, receipt)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"GREEN")

            # The PC was off between the retry receipt and the first monitor run after green.
            vault.publish(path, dict(receipt, retry=1))
            written = path.stat().st_mtime - 7200
            os.utime(path, (written, written))
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            age(901)
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            vault.publish(path, receipt)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"GREEN")

            vault.publish(path, dict(receipt, retry=1))
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            for _ in range(3):
                age(13 * 3600)
                vault.publish(path, dict(receipt, retry=1))
                self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"PENDING")
            os.utime(path, (1, 1))
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            vault.publish(path, dict(receipt, retry=3))
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            for problem in ({"failed": 1}, {"check": {"missing": 1}}):
                vault.publish(path, dict(receipt, **problem))
                config.write_bytes(game)
                red = windows("Monitor", notify=True)
                self.assertEqual((red.returncode, red.stdout.strip()), (1, b"RED"))
                config.write_bytes(vault.encode(self.cfg))
                self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
                self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"RED")
            vault.publish(path, receipt)
            self.assertEqual(windows("Monitor", notify=True).stdout.strip(), b"GREEN")
            self.assertFalse(state.exists())
            key = self.archive / "inventory.key"
            moved = key.rename(self.root / "key")
            self.assertIn(b"POPUP", windows("Monitor", notify=True).stdout)
            moved.rename(key)
        again = drain('printf "{}\\n" >> "$1"')
        self.assertEqual(json.loads(again.stdout), {"skipped": 1, "ok": 1})

        with patch("time.time", return_value=receipt["started"] + 3601):
            self.assertEqual(
                vault.scheduled("status", self.archive, self.cfg), ({"stale": 1}, 1)
            )
            result, code = vault.scheduled("after-drain", self.archive, self.cfg)
            self.assertEqual((code, result["capture"]["revisions"]), (0, 4))
        self.assertEqual(
            [p.read_bytes() for _, p in self.restored()],
            [LINE, LINE + b"{}\n", file.read_bytes()],
        )

    def test_wake_after_a_long_capture_is_already_due(self):
        file = self.claude()
        clock = self.enterContext(patch("time.time", return_value=1700000000))
        scan = vault.sources.scan

        def sleep_after_scan(config, archive):
            scan(config, archive)
            if archive.write:
                clock.return_value += config["maxAgeSeconds"] + 1
                file.write_bytes(LINE * 2)

        with patch.object(vault.sources, "scan", sleep_after_scan):
            self.assertEqual(
                vault.scheduled("after-drain", self.archive, self.cfg)[1], 1
            )
        self.assertEqual(
            vault.scheduled("status", self.archive, self.cfg), ({"stale": 1}, 1)
        )
        self.assertEqual(vault.scheduled("after-drain", self.archive, self.cfg)[1], 0)
        self.assertEqual([p.read_bytes() for _, p in self.restored()], [LINE, LINE * 2])
        if WINDOWS:

            def append_after_capture(config, archive):
                scan(config, archive)
                if archive.write:
                    with file.open("ab") as writer:
                        writer.write(LINE)

            with patch.object(vault.sources, "scan", append_after_capture):
                for _ in range(4):
                    clock.return_value += self.cfg["maxAgeSeconds"]
                    result, code = vault.scheduled("after-drain", self.archive, self.cfg)
                    self.assertEqual((result["check"]["pending"], code), (1, 0))
                    self.assertEqual(vault.scheduled("status", self.archive, self.cfg)[1], 0)
                    self.assertEqual(
                        vault.scheduled("after-drain", self.archive, self.cfg),
                        ({"skipped": 1, "ok": 1}, 0),
                    )

    @unittest.skipUnless(WINDOWS, "Windows capture and check scheduling")
    def test_windows_items_first_seen_by_check(self):
        db = self.t3()
        project = self.root / "claude/one/project"
        new_id = ID.replace("1", "3")
        session = project / f"{new_id}.jsonl"
        sidecar = project / new_id / "subagents" / "agent-abc.jsonl"
        sidecar.parent.mkdir(parents=True)
        scan = vault.sources.scan
        receipt_path = self.archive / "provider-archive-receipt.json"

        def wake():
            return vault.scheduled("after-drain", self.archive, self.cfg)

        def appear(config, archive):
            scan(config, archive)
            if archive.write:
                session.write_bytes(LINE.replace(ID.encode(), new_id.encode()))
                sidecar.write_bytes(LINE)
                db.execute(
                    "INSERT INTO orchestration_v2_projection_runs VALUES('new',?)",
                    (json.dumps({"threadId": "t", "ordinal": 2}),),
                )
                db.commit()

        with patch.object(vault.sources, "scan", appear):
            receipt, code = wake()
        self.assertEqual((receipt["check"]["pending"], receipt["retry"], code), (3, 1, 1))
        self.assertEqual(vault.scheduled("due", receipt_path, self.cfg)[1], 0)
        recovered, code = wake()
        self.assertEqual(code, 0)
        self.assertEqual(recovered["capture"]["verifiedRevisions"], 3)
        self.assertEqual(wake(), ({"skipped": 1, "ok": 1}, 0))

        def new_session(config, archive):
            scan(config, archive)
            if archive.write:
                late.write_bytes(LINE.replace(ID.encode(), late.stem.encode()))

        with patch("time.time", return_value=recovered["started"] + 3601) as clock:
            late = project / f"{ID.replace('1', '4')}.jsonl"
            with patch.object(vault.sources, "scan", new_session):
                for attempt in (1, 2, 3):
                    late.unlink(missing_ok=True)
                    self.assertEqual(wake()[0]["retry"], attempt)
                    self.assertEqual(
                        vault.scheduled("status", self.archive, self.cfg), ({"retry": attempt}, 1)
                    )
            self.assertEqual(wake()[1], 0)

            clock.return_value += 3601
            late = project / f"{ID.replace('1', '5')}.jsonl"
            with patch.object(vault.sources, "scan", new_session):
                self.assertEqual(wake()[0]["retry"], 1)
            late.unlink()
            self.assertEqual(wake()[1], 1)
            self.assertEqual(
                vault.scheduled("status", self.archive, self.cfg), ({"incomplete": 1}, 1)
            )

    def test_interrupted_schedule_retains_history_and_retries(self):
        def schedule(action="after-drain"):
            return vault.scheduled(action, self.archive, self.cfg)

        self.cfg["captureEverySeconds"] = 60
        clock = self.enterContext(patch("time.time", return_value=1700000000))
        self.assertEqual(schedule()[1], 1)
        self.assertEqual(schedule("status")[1], 1)
        file = self.claude()
        clock.return_value += 60
        self.assertEqual(schedule()[1], 0)
        file.write_bytes(LINE * 2)
        clock.return_value += 60
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            schedule()
        self.assertEqual(vault.run("verify", self.archive)["verifiedRevisions"], 2)
        self.assertEqual(schedule("status")[1], 1)
        with (
            patch.object(vault, "publish", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            schedule()
        self.assertEqual(schedule("status")[1], 1)
        self.assertEqual(schedule()[0]["capture"]["revisions"], 3)
        self.assertEqual(schedule(), ({"skipped": 1, "ok": 1}, 0))
        if WINDOWS:
            import msvcrt

            with (self.archive / "schedule.lock").open("r+b") as lock:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                with self.assertRaises(OSError):
                    schedule()
        path = self.archive / "provider-archive-receipt.json"
        for partial in (
            b"{",
            vault.encode({"started": clock.return_value}),
            vault.encode({"started": 1, "finished": 1}),
            vault.encode(
                {
                    "started": clock.return_value,
                    "finished": clock.return_value,
                    "capture": {},
                }
            ),
        ):
            path.write_bytes(partial)
            self.assertEqual(schedule()[0]["capture"]["revisions"], 3)
        clock.return_value += 60
        file.write_bytes(b"{}\n")
        receipt, code = schedule()
        self.assertEqual((receipt["capture"]["shortened"], code), (1, 1))
        self.assertEqual(schedule("status")[1], 1)
        self.assertEqual(
            [p.read_bytes() for _, p in self.restored()], [LINE, LINE * 2, b"{}\n"]
        )

    @unittest.skipUnless(WINDOWS or shutil.which("zstd"), "requires zstd")
    def test_compressed_rollouts_keep_session_and_distinct_parts(self):
        root = self.source("codex")
        (root / "archived_sessions").mkdir()
        active = root / "sessions/2025/01/01"
        active.mkdir(parents=True)
        stem = f"rollout-2025-01-01T00-00-00-{ID}"
        line = json.dumps({"payload": {"id": ID}}).encode() + b"\n"
        plain = active / f"{stem}.jsonl"
        plain.write_bytes(line)
        self.capture()
        plain.unlink()
        for suffix, data in [("", line), (f"_{ID.replace('1', 'a')}", line * 2)]:
            path = active / f"{stem}{suffix}.jsonl.zst"
            if WINDOWS:
                from compression import zstd

                path.write_bytes(zstd.compress(data))
            else:
                path.write_bytes(subprocess.check_output(["zstd", "-qc"], input=data))
        result = self.capture()
        self.assertFalse(vault.incomplete(result), result)
        self.assertEqual((result["nativeSessions"], result["destinationItems"]), (1, 2))
        self.assertEqual([p.read_bytes() for _, p in self.restored()], [line, line * 2])
        path.write_bytes(path.read_bytes()[:-1])
        self.assertEqual(self.check()["unverified"], 1)

    def test_scopes_moves_and_aliases(self):
        self.claude()
        self.claude("two")
        codex = self.source("codex")
        self.cfg["sources"].append(self.cfg["sources"][-1].copy())
        active = codex / "sessions/2025/01/01"
        active.mkdir(parents=True)
        archived = codex / "archived_sessions"
        archived.mkdir()
        path = active / f"rollout-2025-01-01T00-00-00-{ID}.jsonl"
        path.write_text(json.dumps({"payload": {"id": ID}}) + "\n")
        result = self.capture()
        self.assertEqual(
            (result["duplicates"], result["nativeSessions"], result["unbound"]),
            (1, 3, 3),
        )
        path.rename(archived / path.name)
        result = self.capture()
        self.assertEqual(
            (result["moves"], result["missing"], result["destinationItems"]), (1, 0, 3)
        )
        self.assertEqual(self.capture()["revisions"], 5)
        self.cfg["sources"].pop(0)
        self.assertEqual(self.capture()["missing"], 1)

    def test_rollback_replacement_shrink_loss_and_retry(self):
        self.assertTrue(self.capture()["empty"])
        file = self.claude()
        initial = file.stat()
        self.enterContext(patch("time.time", return_value=initial.st_ctime + 10))
        self.capture()
        changed = LINE.replace(b"sessionId", b"sessionID")
        mtime = file.stat().st_mtime_ns
        file.write_bytes(changed)
        os.utime(file, ns=(mtime, mtime))
        if WINDOWS:
            # A same-size edit with restored mtime requires the periodic full scan.
            self.cfg["fullReadSeconds"] = 0
        else:
            self.assertNotEqual(file.stat().st_ctime_ns, initial.st_ctime_ns)
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.capture()
        check = self.check()
        self.assertEqual((check["filesRead"], check["pending"]), (1, 1))
        self.assertEqual(self.capture()["replacements"], 1)
        file.write_bytes(b"{}\n")
        self.assertEqual(self.capture()["shortened"], 1)
        self.assertEqual(self.capture()["shortened"], 1)
        file.unlink()
        self.assertEqual(self.capture()["missing"], 1)
        file.write_bytes(changed)
        self.assertEqual(self.capture()["filesRead"], 1)
        self.assertEqual(
            {p.read_bytes() for _, p in self.restored()}, {LINE, changed, b"{}\n"}
        )
        with closing(sqlite3.connect(self.archive / "originals.sqlite")) as db, db:
            db.execute("DELETE FROM revisions WHERE n=1")
        with self.assertRaises(ValueError):
            vault.run("verify", self.archive)

    def test_verified_files_skip_opens_until_due_or_uncertain(self):
        file = self.claude()
        now = file.stat().st_ctime
        self.cfg["fullReadSeconds"] = 100
        with (
            patch("time.time", return_value=now) as clock,
            patch.object(vault.sources, "opened", wraps=vault.sources.opened) as opened,
        ):
            self.capture()
            clock.return_value += 10
            # The first capture was too close to the last write.
            self.assertEqual(self.capture()["filesRead"], 1)
            self.assertEqual(opened.call_count, 2)
            opened.reset_mock()
            for scan in (self.capture, self.check):
                result = scan()
                self.assertEqual(
                    (result["filesRead"], result["filesUnchanged"]), (0, 1)
                )
                self.assertEqual(result["sourceBytes"], 0)
                self.assertEqual(result["nativeSessions"], 1)
                self.assertEqual(result["verifiedRevisions"], 2)
                self.assertFalse(any(result[k] for k in vault.FAILURES))
            opened.assert_not_called()
            clock.return_value = now + 100
            self.assertEqual(self.check()["filesRead"], 1)
            clock.return_value -= 5
            self.assertEqual(self.capture()["filesRead"], 1)
            signature = vault.sources.signature
            with patch.object(
                vault.sources, "signature", lambda s: [s.st_dev + 1, *signature(s)[1:]]
            ):
                self.assertEqual(self.check()["filesRead"], 1)
            self.assertEqual(opened.call_count, 3)
            file.write_bytes(b"broken")
            for scan in (self.capture, self.check):
                self.assertTrue(scan()["torn"])

    def test_changed_while_read_retries_escalates_and_survives_loss(self):
        file = self.claude()
        if WINDOWS:
            import _winapi

            with vault.sources.opened(file.parent, file.name):
                rotated = file.rename(file.with_suffix(".old"))
                rotated.rename(file)
            lock = _winapi.CreateFile(
                str(file), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0
            )
            try:
                locked, code = vault.scheduled("after-drain", self.archive, self.cfg)
                self.assertEqual(code, 1)
                self.assertEqual(locked["capture"]["unverified"], 0)
                self.assertEqual(
                    vault.scheduled("status", self.archive, self.cfg), ({"retry": 1}, 1)
                )
                self.assertEqual(locked["capture"]["locked"], 1)
                for attempt in (2, 3):
                    retry, code = vault.scheduled("after-drain", self.archive, self.cfg)
                    self.assertEqual((retry["retry"], code), (attempt, 1))
                    for phase in ("capture", "check"):
                        self.assertEqual(retry[phase]["verifiedRevisions"], 0)
            finally:
                _winapi.CloseHandle(lock)
            read = vault.sources.session_valid

            def append(*args):
                valid = read(*args)
                if file.stat().st_size == len(LINE):
                    with file.open("ab") as writer:
                        writer.write(LINE)
                return valid

            with patch.object(vault.sources, "session_valid", append):
                receipt, code = vault.scheduled("after-drain", self.archive, self.cfg)
            self.assertEqual(code, 1)
            self.assertEqual(receipt["retry"], 4)
            changed = receipt["capture"]
            self.assertEqual((changed["changedWhileRead"], changed["unverified"]), (1, 0))
            self.assertEqual(changed["destinationItems"], 0)
            stable = self.claude("stable")
            os.utime(stable, (1, 1))
            lock = _winapi.CreateFile(
                str(stable), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0
            )
            try:
                other, code = vault.scheduled("after-drain", self.archive, self.cfg)
                self.assertEqual((other["retry"], code), (1, 1))
            finally:
                _winapi.CloseHandle(lock)
            clock = self.enterContext(patch("time.time", return_value=locked["started"] + 900))
            retry, code = vault.scheduled("after-drain", self.archive, self.cfg)
            self.assertEqual(code, 0)
            self.assertEqual(retry["check"]["filesUnchanged"], 2)
            self.assertEqual(retry["capture"]["verifiedRevisions"], 1)
            self.assertEqual(retry["lastFullVerify"], locked["started"])
            self.assertEqual(vault.scheduled("status", self.archive, self.cfg)[1], 0)
            file.write_bytes(LINE * 3)
            self.assertEqual(self.check()["pending"], 1)
            clock.return_value = locked["started"] + self.cfg["maxAgeSeconds"]
            retry, code = vault.scheduled("after-drain", self.archive, self.cfg)
            self.assertEqual(code, 0)
            self.assertEqual(retry["capture"]["verifiedRevisions"], 5)
            self.assertEqual(retry["capture"]["filesUnchanged"], 1)
            self.assertEqual(retry["capture"]["sourceBytes"], len(LINE * 3))
            self.assertEqual(
                [p.read_bytes() for _, p in self.restored()], [LINE * 2, LINE, LINE * 3]
            )
            file.write_bytes(LINE)
            with patch.object(vault.sources, "session_valid", append):
                self.assertEqual(self.capture()["busy"], 1)
            file.unlink()
            lost = self.check()
            self.assertEqual((lost["missing"], lost["unverified"]), (1, 1))
            return
        add = vault.Inventory.add

        def busy(archive, identity, path, stream):
            matched = add(archive, identity, path, stream)
            if path:
                stamp = file.stat().st_mtime_ns + 1_000_000_000
                os.utime(file, ns=(stamp, stamp))
            return matched

        with patch("time.time", return_value=file.stat().st_ctime + 60):
            with patch.object(vault.Inventory, "add", busy):
                for i, scan in enumerate((self.capture, self.check, self.check)):
                    result = scan()
                    self.assertEqual(result["changedWhileRead"], 1)
                    self.assertEqual(result["filesRead"], 1)
                    self.assertEqual(result["unverified"], int(i == 2))
                    self.assertEqual(any(result[k] for k in vault.FAILURES), i == 2)
            file.unlink()
            for scan in (self.capture, self.check):
                result = scan()
                self.assertEqual((result["missing"], result["unverified"]), (1, 1))
            file.write_bytes(LINE)
            self.assertEqual(self.capture()["filesRead"], 1)
            self.assertEqual(self.check()["filesUnchanged"], 1)
            self.cfg["fullReadSeconds"] = 0
            with patch.object(vault.Inventory, "add", busy):
                self.assertFalse(self.check()["unverified"])
            self.assertEqual(self.capture()["filesRead"], 1)
            with patch.object(vault.Inventory, "add", busy):
                self.assertEqual(self.capture()["changedWhileRead"], 1)
            file.unlink()
            self.assertEqual(self.check()["unverified"], 1)
            self.assertEqual(self.restored()[0][1].read_bytes(), LINE)

    def version_one(self):
        # Rebuild the original v1 head over the actual ordered revision bytes.
        key = (self.archive / "inventory.key").read_bytes()
        chain = hmac.new(key, digestmod="sha256")
        db = sqlite3.connect(self.archive / "originals.sqlite")
        self.addCleanup(db.close)
        with db:
            for (record,) in db.execute("SELECT record FROM revisions ORDER BY n"):
                chain.update(len(record).to_bytes(8, "big") + record)
            (captured,) = db.execute("SELECT captured FROM head").fetchone()
            chain.update(str(captured).encode())
            db.execute("ALTER TABLE head DROP COLUMN scan")
            db.execute("UPDATE head SET version=1, seal=?", (chain.digest(),))
        return db

    def old_copy(self, *ids):
        project = self.root / "old sync/project"
        project.mkdir(parents=True, exist_ok=True)
        for i in ids:
            (project / f"{i}.jsonl").write_bytes(LINE.replace(ID.encode(), i.encode()))
        return project

    def import_copy(self, *ids, **changed):
        request = dict(provider="claude", origin="old", owner="user", account="one")
        request.update(root=str(self.root / "old sync"), note="old sync", ids=list(ids), reserveBytes=0)
        return vault.run("import", self.archive, request | changed)

    def test_upgrade_keeps_sealed_history_and_rolls_back_with_scan(self):
        file = self.claude()
        self.capture()
        file.write_bytes(LINE * 2)
        self.capture()
        db = self.version_one()
        self.assertEqual(vault.run("verify", self.archive)["verifiedRevisions"], 3)
        save = vault.Inventory.save_scan

        def fail_after_save(archive):
            save(archive)
            raise OSError

        with (
            patch.object(vault.Inventory, "save_scan", fail_after_save),
            self.assertRaises(OSError),
        ):
            self.capture()
        self.assertEqual(db.execute("SELECT version FROM head").fetchone(), (1,))
        with patch("time.time", return_value=file.stat().st_ctime + 60):
            result = self.capture()
            self.assertEqual((result["filesRead"], result["revisions"]), (1, 3))
            self.assertEqual(self.check()["filesUnchanged"], 1)
        self.assertEqual(vault.run("verify", self.archive)["verifiedRevisions"], 3)
        self.assertEqual([p.read_bytes() for _, p in self.restored()], [LINE, LINE * 2])
        with db:
            db.execute("UPDATE head SET scan=x'7b7d'")
        with self.assertRaises(ValueError):
            self.check()

    def test_wal_media_and_secret_exclusion(self):
        root = self.source("neon")
        conv = root / "conversations"
        conv.mkdir()
        db = sqlite3.connect(conv / f"{ID}.db")
        self.addCleanup(db.close)
        db.executescript(
            "PRAGMA journal_mode=WAL; CREATE TABLE steps(x); CREATE TABLE trajectory_metadata_blob(data); PRAGMA wal_checkpoint(TRUNCATE); INSERT INTO steps VALUES(7);"
        )
        self.assertGreater((conv / f"{ID}.db-wal").stat().st_size, 0)
        if WINDOWS:
            committed = db.serialize()
        media = root / "media_cas"
        self.assertFalse(vault.incomplete(self.capture()))
        media.mkdir()
        (media / ("b" * 64)).write_bytes(b"image")
        secret = root / "credentials.json"
        secret.write_bytes(b"excluded")
        link = media / ("a" * 64)
        if WINDOWS:
            link.hardlink_to(secret)
        else:
            link.symlink_to(secret)
        (conv / "settings.db").write_bytes(b"excluded")
        file = self.claude()
        side = file.parent / ID / "subagents"
        side.mkdir(parents=True)
        (side / "agent-abc.jsonl").write_bytes(LINE)
        (side / "token.json").write_bytes(b"excluded")
        (file.parent / ID / "tool-results").mkdir()
        (file.parent / ID / "tool-results" / "credentials.txt").write_bytes(b"excluded")
        with patch("time.time", return_value=file.stat().st_ctime + 60):
            self.assertEqual(self.capture()["skipped"], 3)
            self.assertEqual(self.check()["filesUnchanged"], 4)
            db.execute("INSERT INTO steps VALUES(8)")
            db.commit()
            changed = self.check()
            self.assertEqual((changed["filesRead"], changed["pending"]), (1, 1))
        media.rename(root / "old-media")
        self.assertEqual(self.check()["missing"], 1)
        result = self.restored()
        self.assertEqual(len(result), 4)
        for item, p in result:
            self.assertNotIn(b"excluded", p.read_bytes())
            if item["path"].endswith(".db"):
                if WINDOWS:
                    self.assertEqual(p.read_bytes(), committed)
                with closing(
                    sqlite3.connect(p.as_uri() + "?mode=ro", uri=True)
                ) as restored:
                    self.assertEqual(
                        restored.execute("SELECT * FROM steps").fetchall(), [(7,)]
                    )
        self.assertTrue(any(item["path"].endswith(".db") for item, _ in result))

    def t3(self):
        self.claude()
        root = self.source("t3", accounts={"assistant": "one"})
        db = sqlite3.connect(root / "statev2.sqlite")
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE orchestration_events(sequence INTEGER PRIMARY KEY,event_id,application_event_version,
            payload_json,event_type,aggregate_kind DEFAULT 'thread',stream_id DEFAULT 't');
        CREATE TABLE orchestration_v2_projection_metadata(projection_name,last_sequence);
        CREATE TABLE orchestration_v2_projection_messages(message_id,payload_json,role,thread_id DEFAULT 't');
        CREATE TABLE orchestration_v2_projection_runs(run_id,payload_json);
        CREATE TABLE orchestration_v2_projection_provider_threads(provider_thread_id,payload_json);
        """)
        for seq, text in [(8, "last"), (2, "first")]:
            msg = json.dumps({"id": "m", "threadId": "t", "role": "user", "text": text})
            db.execute(
                """INSERT INTO orchestration_events
                   (sequence,event_id,application_event_version,payload_json,event_type)
                   VALUES(?,?,2,?,'message.updated')""",
                (seq, str(seq), msg),
            )
            if seq == 8:
                db.execute(
                    "INSERT INTO orchestration_v2_projection_messages VALUES('m',?,'user','t')",
                    (msg,),
                )
        db.execute(
            "INSERT INTO orchestration_v2_projection_runs VALUES('r',?)",
            (
                json.dumps(
                    {
                        "threadId": "t",
                        "ordinal": 1,
                        "userMessageId": "m",
                        "providerThreadId": "p",
                    }
                ),
            ),
        )
        db.execute(
            "INSERT INTO orchestration_v2_projection_provider_threads VALUES('p',?)",
            (
                json.dumps(
                    {
                        "driver": "claudeAgent",
                        "providerInstanceId": "assistant",
                        "appThreadId": "t",
                        "nativeThreadRef": {"nativeId": ID},
                    }
                ),
            ),
        )
        db.commit()
        return db

    def session(self, kind, native):
        root = self.root / kind / "one"
        if kind == "neon":
            file = root / "conversations" / f"{native}.db"
            file.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(file)) as db, db:
                db.executescript("CREATE TABLE steps(x); CREATE TABLE trajectory_metadata_blob(x);")
        elif kind == "codex":
            (root / "archived_sessions").mkdir(exist_ok=True)
            file = root / f"sessions/2026/01/01/rollout-2026-01-01T00-00-00-{native}.jsonl"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(json.dumps({"payload": {"id": native}}) + "\n")
        else:
            file = root / "project" / f"{native}.jsonl"
            file.write_bytes(LINE.replace(ID.encode(), native.encode()))
        return file

    def references(self):
        """Return a function that makes T3 and agent-history know a session."""
        db = self.t3()
        history = sqlite3.connect(self.source("history") / "history.sqlite")
        self.addCleanup(history.close)
        history.execute("CREATE TABLE sessions(machine,source,account,session_id,is_subagent)")
        history.execute("INSERT INTO sessions VALUES('local','claude','one',?,0)", (ID,))
        history.commit()

        def know(kind, native):
            driver = {v: k for k, v in vault.sources.DRIVERS.items()}[kind]
            thread = {
                "driver": driver,
                "providerInstanceId": "assistant",
                "appThreadId": "t",
                "nativeThreadRef": {"nativeId": native},
            }
            db.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES(?,?)",
                (native, json.dumps(thread)),
            )
            db.commit()
            name = f"rollout-2026-01-01T00-00-00-{native}" if kind == "codex" else native
            history.execute("INSERT INTO sessions VALUES('local',?,'one',?,0)", (kind, name))
            history.commit()

        return know

    def during(self, kind, action):
        """Run an action once, after the scan listed the folders of a provider."""
        collect = vault.sources.collect
        todo = [action]

        def listed(root, sub, scope, *args):
            found = collect(root, sub, scope, *args)
            if scope[0] == kind and sub == vault.sources.FOLDERS[kind][-1] and todo:
                todo.pop()()
            return found

        return patch.object(vault.sources, "collect", listed)

    def lost(self, result):
        return tuple(result[k] for k in ("missingNative", "missingHistory", "unverified"))

    def test_session_started_during_a_scan_is_not_a_loss(self):
        know = self.references()
        kinds = ("claude", "codex", "neon")
        for kind in kinds[1:]:
            self.source(kind)
            self.session(kind, ID)
        self.cfg["sources"].sort(key=lambda s: s["kind"] not in kinds)
        self.assertFalse(vault.incomplete(self.capture()))
        for n, kind in enumerate(kinds):
            with self.subTest(kind):
                new, late, later = (ID.replace("1", c[n]) for c in ("abc", "def", "345"))

                def start():
                    self.session(kind, new)
                    know(kind, new)

                with self.during(kind, start):
                    result = self.capture()
                self.assertEqual(self.lost(result), (0, 0, 0))
                self.assertFalse(vault.incomplete(result))
                # The new T3 row waits for the next capture.
                self.assertFalse(vault.incomplete(self.check(), ("pending",)))

                # T3 knows the session a few seconds before its file exists.
                know(kind, late)
                with self.during(kind, lambda: self.session(kind, late)):
                    result = self.capture()
                self.assertEqual(self.lost(result), (0, 0, 0))
                self.assertFalse(vault.incomplete(result))

                # The whole scan is shorter than those seconds.
                know(kind, later)
                self.sleep.side_effect = lambda _: self.session(kind, later)
                result = self.capture()
                self.sleep.side_effect = None
                self.assertEqual(self.lost(result), (0, 0, 0))
                self.assertFalse(vault.incomplete(result))
        # A lost session gets that time once.
        know("claude", ID.replace("1", "6"))
        for wait in (True, False):
            self.sleep.reset_mock()
            self.assertEqual(self.lost(self.capture()), (1, 1, 0))
            self.assertEqual(self.sleep.called, wait)

    def test_session_without_an_original_is_missing_at_the_next_scan(self):
        know = self.references()
        # The first scan of an empty store.
        with self.during("claude", lambda: know("claude", ID.replace("1", "3"))):
            first = self.capture()
        self.assertEqual((*self.lost(first), first["notCapturedYet"]), (0, 0, 0, 1))
        # An interrupted scan decides nothing, and every later scan reports the loss.
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.capture()
        for scan in (self.capture, self.check, self.capture, self.capture):
            result = scan()
            self.assertEqual((*self.lost(result), result["notCapturedYet"]), (1, 1, 0, 0))
            self.assertTrue(vault.incomplete(result))
        # A store from before the scan state existed gets the same answer.
        self.version_one()
        self.assertEqual(self.lost(self.capture()), (1, 1, 0))

        # Written late and deleted again before a capture could read it.
        gone = ID.replace("1", "4")
        with self.during("claude", lambda: know("claude", gone)):
            self.assertEqual(self.lost(self.capture()), (1, 1, 0))
        file = self.session("claude", gone)
        self.assertEqual(self.check()["pending"], 2)
        file.unlink()
        self.assertEqual(self.lost(self.capture()), (2, 2, 1))

    @unittest.skipIf(WINDOWS, "Windows schedules its own retry")
    def test_scheduled_run_accepts_a_session_first_seen_by_its_check(self):
        know = self.references()
        scan = vault.sources.scan
        file = self.root / "claude/one/project" / f"{ID.replace('1', '3')}.jsonl"

        def start(config, archive):
            scan(config, archive)
            if archive.write:
                self.session("claude", file.stem)
                know("claude", file.stem)

        clock = self.enterContext(patch("time.time", return_value=file.parent.stat().st_ctime + 60))
        with patch.object(vault.sources, "scan", start):
            receipt, code = vault.scheduled("after-drain", self.archive, self.cfg)
        self.assertEqual((*self.lost(receipt["check"]), code), (0, 0, 0, 0))
        self.assertEqual(receipt["check"]["pending"], 2)
        self.assertEqual(vault.scheduled("status", self.archive, self.cfg), ({"ok": 1}, 0))
        file.unlink()
        clock.return_value += self.cfg["maxAgeSeconds"]
        receipt, code = vault.scheduled("after-drain", self.archive, self.cfg)
        self.assertEqual((*self.lost(receipt["capture"]), code), (1, 1, 1, 1))

    def test_live_neon_database_waits_and_a_damaged_one_fails(self):
        know = self.references()
        self.source("neon")
        self.session("neon", ID)
        self.assertFalse(vault.incomplete(self.capture()))
        live = ID.replace("1", "3")
        file = self.session("neon", live)
        know("neon", live)
        journal = file.with_name(file.name + "-journal")
        waiting = "busy" if WINDOWS else "notCapturedYet"

        # Settles while the scan is still running.
        journal.touch()
        self.sleep.side_effect = lambda _: journal.unlink()
        self.assertFalse(vault.incomplete(self.capture()))
        self.assertEqual(self.restored()[-1][0]["identity"][-1], live)
        self.sleep.side_effect = None

        # A new session that is being written in three captures in a row.
        live = ID.replace("1", "4")
        know("neon", live)
        file = self.root / "neon/one/conversations" / f"{live}.db"
        file.touch()
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.capture()
        for attempt in (1, 2, 3):
            for scan in (self.capture, self.check):
                result = scan()
                failed = int(attempt == 3 and not WINDOWS)
                self.assertEqual(self.lost(result), (0, 0, failed))
                self.assertEqual(result[waiting], 1 - failed)
                self.assertEqual(result["missing"], 0)
        self.session("neon", live)
        self.assertFalse(vault.incomplete(self.capture()))
        self.assertFalse(vault.incomplete(self.check()))

        # An archived conversation never goes back to an empty file.
        whole = file.read_bytes()
        file.write_bytes(b"")
        self.assertEqual(self.capture()["unverified"], 1)
        file.write_bytes(b"not a database, whatever its name says" * 99)
        self.assertEqual(self.capture()["unverified"], 1)
        file.write_bytes(whole)
        self.assertFalse(vault.incomplete(self.capture()))

        # Deleted after a missed capture, before any capture could read it.
        live = ID.replace("1", "5")
        know("neon", live)
        file = file.with_name(f"{live}.db")
        file.touch()
        self.assertEqual(self.lost(self.capture()), (0, 0, 0))
        file.unlink()
        self.assertEqual(self.lost(self.capture()), (1, 1, 1))

    @unittest.skipIf(WINDOWS, "SQLite pins one view of a live database on Windows")
    def test_neon_database_changed_while_copied_is_read_again(self):
        self.references()
        self.source("neon")
        file = self.session("neon", ID)
        opened = vault.sources.opened
        writes = []

        def write(directory, name):
            if name == file.name and len(writes) < limit:
                writes.append(name)
                os.utime(file, (len(writes), len(writes)))
            return opened(directory, name)

        with patch.object(vault.sources, "opened", write):
            for limit, waiting in ((1, 0), (99, 1)):
                writes.clear()
                self.cfg["fullReadSeconds"] = 0
                result = self.capture()
                self.assertEqual((self.lost(result), result["notCapturedYet"]), ((0, 0, 0), waiting))
                self.assertFalse(vault.incomplete(result))

    def test_coverage_survives_local_expiry_but_requires_the_right_scope(self):
        self.t3()
        project = self.root / "claude/one/project"
        memory = project / "memory"
        memory.mkdir()
        (memory / "notes.md").write_text("notes")
        side = project / ID / "tool-results"
        side.mkdir(parents=True)
        (side / "result.txt").write_text("output")
        other = ID.replace("1", "2")
        (project / f"{other}.jsonl").write_text(json.dumps({"sessionId": other}) + "\n")
        history = sqlite3.connect(self.source("history") / "history.sqlite")
        self.addCleanup(history.close)
        history.execute(
            "CREATE TABLE sessions(machine,source,account,session_id,is_subagent)"
        )
        history.execute(
            "INSERT INTO sessions VALUES('local','claude','one',?,0)", (ID,)
        )
        history.commit()
        recovery = self.root / "cache/project"
        recovery.mkdir(parents=True)
        (project / f"{ID}.jsonl").rename(recovery / f"{ID}.jsonl")
        self.assertEqual(self.check()["missingNative"], 1)
        self.cfg["sources"].append(
            dict(self.cfg["sources"][0], root=str(recovery.parent))
        )
        self.assertFalse(vault.incomplete(self.capture()))
        self.cfg["sources"].pop()
        (side / "result.txt").rename(self.root / "output")
        for scan in (self.check, self.capture, self.check):
            result = scan()
            self.assertEqual(result["archivedOnly"], 2)
            self.assertFalse(vault.incomplete(result))
        history.execute("UPDATE sessions SET account='two'")
        history.commit()
        self.assertEqual(self.check()["missingHistory"], 1)
        (memory / "unknown.jsonl").write_bytes(LINE)
        self.assertEqual(self.check()["skipped"], 1)

    def test_codex_history_file_names_match_archived_sessions(self):
        root = self.source("codex")
        folder = root / "sessions/2026/01/01"
        folder.mkdir(parents=True)
        (root / "archived_sessions").mkdir()
        stem = f"rollout-2026-01-01T00-00-00-{ID}"
        second = f"{stem}_{ID.replace('1', '2')}"
        lost = stem.replace("1111", "3333")
        history = sqlite3.connect(self.source("history") / "history.sqlite")
        self.addCleanup(history.close)
        history.execute("CREATE TABLE sessions(machine,source,account,session_id,is_subagent)")

        def record(name):
            history.execute("INSERT INTO sessions VALUES('local','codex','one',?,0)", (name,))
            history.commit()

        for name in (stem, second):
            (folder / f"{name}.jsonl").write_text(json.dumps({"payload": {"id": ID}}) + "\n")
            record(name)
        # A repeated run, and originals that only the archive still has, stay covered.
        for scan in (self.capture, self.check, self.capture):
            self.assertFalse(vault.incomplete(scan()))
        (folder / f"{second}.jsonl").unlink()
        self.assertFalse(vault.incomplete(self.check()))
        # Neither file name may vouch for a session that was never archived.
        record(lost)
        record(f"{stem}_{ID.replace('1', '4')}")
        self.assertEqual(self.check()["missingHistory"], 2)

    def test_explicit_gap_acceptance_is_atomic_and_never_covers_a_new_gap(self):
        db = self.t3()
        db.executescript("DELETE FROM orchestration_events")
        item = {"id": "m", "threadId": "t", "reason": "ordering lost before capture"}
        request = {
            "origin": "local",
            "owner": "user",
            "account": "one",
            "items": [item],
        }

        def accept():
            return vault.run("accept-gaps", self.archive, request)

        with self.assertRaises(ValueError):
            accept()
        self.assertEqual(self.capture()["promptGaps"], 1)
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            accept()
        self.assertEqual(self.check()["promptGaps"], 1)
        with self.assertRaises(ValueError):
            vault.run(
                "accept-gaps",
                self.archive,
                dict(request, items=[item, dict(item, id="absent")]),
            )
        self.assertEqual(self.check()["promptGaps"], 1)
        for _ in range(2):
            accept()
            for scan in (self.capture, self.check):
                result = scan()
                self.assertEqual(result["acceptedPromptGaps"], 1)
                self.assertFalse(vault.incomplete(result))
        db.executescript("""
            INSERT INTO orchestration_v2_projection_messages
            SELECT 'new', json_set(payload_json,'$.id','new'), 'user','t'
            FROM orchestration_v2_projection_messages;
        """)
        for scan in (self.capture, self.check):
            result = scan()
            self.assertEqual(
                (result["promptGaps"], result["acceptedPromptGaps"]), (1, 1)
            )
            self.assertTrue(vault.incomplete(result))
        self.assertEqual(vault.scheduled("after-drain", self.archive, self.cfg)[1], 1)
        self.assertEqual(vault.scheduled("status", self.archive, self.cfg)[1], 1)
        db.executescript("""
            UPDATE orchestration_v2_projection_messages
            SET payload_json=replace(payload_json,'last','edit')
        """)
        self.assertEqual(self.capture()["promptGaps"], 2)
        with self.assertRaises(ValueError):
            accept()

    def test_lost_sessions_are_accepted_by_name_until_they_come_back(self):
        db = self.t3()
        project = self.root / "claude/one/project"
        history = sqlite3.connect(self.source("history") / "history.sqlite")
        self.addCleanup(history.close)
        history.execute("CREATE TABLE sessions(machine,source,account,session_id,is_subagent)")
        bound, other, late, new = (ID.replace("1", n) for n in "2345")
        history.execute("INSERT INTO sessions VALUES('local','claude','one',?,0)", (bound,))
        history.commit()

        def bind(native):
            db.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads "
                "SELECT ?,json_set(payload_json,'$.nativeThreadRef.nativeId',?) "
                "FROM orchestration_v2_projection_provider_threads WHERE provider_thread_id='p'",
                (native, native),
            )
            db.commit()

        def write(native):
            path = project / f"{native}.jsonl"
            path.write_bytes(LINE.replace(ID.encode(), native.encode()))
            return path

        def accept(*ids, reason="machine was wiped", **changed):
            scope = dict(provider="claude", origin="local", owner="user", account="one")
            entries = [dict(scope, id=i, reason=reason) | changed for i in ids]
            return vault.run("accept-gaps", self.archive, {"sessions": entries})

        def refused(*ids, **changed):
            with self.assertRaises(ValueError):
                accept(*ids, **changed)

        def scan(missing, accepted, *, red, late=(0, 0)):
            for result in (self.capture(), self.check()):
                self.assertEqual(
                    (result["missingNative"], result["acceptedMissingNative"]), (missing, accepted)
                )
                self.assertEqual((result["unverified"], result["acceptedUnverified"]), late)
                self.assertEqual(vault.incomplete(result), red)
            return result

        bind(bound)
        bind(other)
        self.capture()
        path = write(late)
        self.assertEqual(self.check()["pending"], 1)
        refused(late)  # It still exists.
        path.unlink()
        scan(2, 0, red=True, late=(1, 0))
        # Archived, unknown, in another account, without a reason, or next to a bad entry.
        for ids, changed in (
            ([ID], {}),
            ([new], {}),
            ([bound], {"account": "two"}),
            ([bound], {"reason": " "}),
            ([bound, new], {}),
        ):
            refused(*ids, **changed)
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            accept(bound)
        scan(2, 0, red=True, late=(1, 0))

        for _ in range(2):
            self.assertEqual(accept(bound, late)["acceptedLosses"], 2)
            result = scan(2, 1, red=True, late=(1, 1))
            self.assertEqual((result["missingHistory"], result["acceptedMissingHistory"]), (1, 1))
        refused(bound, reason="another reason")
        accept(other)
        scan(2, 2, red=False, late=(1, 1))
        self.assertEqual(vault.scheduled("after-drain", self.archive, self.cfg)[1], 0)
        self.assertEqual(vault.scheduled("status", self.archive, self.cfg)[1], 0)

        bind(new)
        scan(3, 2, red=True, late=(1, 1))
        # An absent or empty folder (a lost mount) proves nothing about its sessions.
        moved = project.parent.rename(self.root / "offline")
        self.check()
        refused(new)
        project.parent.mkdir()
        self.assertTrue(self.check()["empty"])
        refused(new)
        project.parent.rmdir()
        moved.rename(project.parent)
        write(new)
        scan(2, 2, red=False, late=(1, 1))

        write(bound)
        scan(1, 1, red=False, late=(1, 1))
        # It came back, and check alone saw it. Losing it again needs a new decision.
        path = write(late)
        self.assertEqual(self.check()["acceptedUnverified"], 0)
        path.unlink()
        scan(1, 1, red=True, late=(1, 0))
        accept(late, reason="deleted again before capture")
        scan(1, 1, red=False, late=(1, 1))

    def test_imported_copy_names_its_source_and_stays_archived_only(self):
        project = self.claude().parent
        root = self.source("history")
        self.cfg["sources"][-1]["origin"] = "old"
        with closing(sqlite3.connect(root / "history.sqlite")) as db, db:
            db.execute("CREATE TABLE sessions(machine,source,account,session_id,is_subagent)")
            db.execute("INSERT INTO sessions VALUES('old','claude','one',?,0)", (ID,))
        self.assertEqual(self.capture()["missingHistory"], 1)
        captured = self.version_one().execute("SELECT captured FROM head").fetchone()
        sidecar = f"project/{ID}/subagents/agent-a.jsonl"
        (self.old_copy(ID) / ID / "subagents").mkdir(parents=True)
        (self.root / "old sync" / sidecar).write_bytes(b"{}\n")
        result = self.import_copy(ID, sidecar)
        self.assertEqual((result["imported"], vault.incomplete(result)), (2, False))
        with closing(sqlite3.connect(self.archive / "originals.sqlite")) as db:
            self.assertEqual(db.execute("SELECT captured FROM head").fetchone(), captured)
        shutil.rmtree(self.root / "old sync")
        for result in (self.capture(), self.check()):
            self.assertEqual((result["archivedOnly"], result["missing"]), (2, 0))
            self.assertFalse(vault.incomplete(result))

        # Check saw this one in a registered folder before it was lost.
        late = ID.replace("1", "2")
        path = project / f"{late}.jsonl"
        path.write_bytes(LINE.replace(ID.encode(), late.encode()))
        self.check()
        path.unlink()
        self.assertEqual(self.capture()["unverified"], 1)
        self.old_copy(late)
        self.import_copy(late, origin="local")
        for result in (self.capture(), self.check()):
            self.assertEqual(result["archivedOnly"], 3)
            self.assertFalse(vault.incomplete(result))
        self.assertEqual(
            [(i["identity"][1], i.get("source"), p.read_bytes()) for i, p in self.restored()],
            [
                ("local", None, LINE),
                ("old", "old sync", LINE),
                ("old", "old sync", b"{}\n"),
                ("local", "old sync", LINE.replace(ID.encode(), late.encode())),
            ],
        )

    def test_import_adds_the_whole_list_or_nothing(self):
        other, absent = (ID.replace("1", n) for n in "23")
        project = self.old_copy(ID, other)

        def refused(*ids, **counts):
            before = (self.archive / "originals.sqlite").read_bytes()
            with self.assertRaises(vault.Refused) as caught:
                self.import_copy(*ids)
            self.assertEqual(caught.exception.counts, counts)
            self.assertEqual((self.archive / "originals.sqlite").read_bytes(), before)

        refused(ID, other, neverCaptured=1)
        self.claude()
        self.capture()
        refused(ID, notListed=1)
        refused(ID, other, absent, notFound=1)
        (project / "unknown.bin").write_bytes(b"x")
        refused(ID, other, skipped=1)
        (project / "unknown.bin").unlink()
        whole = (project / f"{other}.jsonl").read_bytes()
        (project / f"{other}.jsonl").write_bytes(whole[:-1])
        refused(ID, other, torn=1, unverified=1)
        (project / f"{other}.jsonl").write_bytes(whole)
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.import_copy(ID, other)
        self.assertEqual(self.import_copy(ID, other)["imported"], 2)
        refused(ID, other, alreadyArchived=2)
        self.assertFalse(vault.incomplete(self.check()))

    def test_drain_captures_marked_updates_before_pruning(self):
        db = self.t3()
        self.cfg["maxAgeSeconds"] = 90000
        clock = self.enterContext(patch("time.time", return_value=1700000000))

        def drain():
            result, code = vault.scheduled("after-drain", self.archive, self.cfg)
            self.assertEqual(code, 0, result)
            return result

        drain()
        self.assertIn("skipped", drain())  # Old metadata without updated_at.
        db.executescript("""
            ALTER TABLE orchestration_v2_projection_metadata ADD COLUMN updated_at;
            UPDATE orchestration_v2_projection_messages SET payload_json =
                json_set(payload_json, '$.text', 'edited');
            INSERT INTO orchestration_events
                SELECT 9,'9',2,payload_json,'message.updated','thread','t'
                FROM orchestration_v2_projection_messages;
            INSERT INTO orchestration_v2_projection_metadata
                VALUES('event-log-prune-mark',9,'2023-11-14T22:13:20.125Z');
        """)
        clock.return_value += 0.5
        self.assertEqual(drain()["capture"]["promptEvents"], 3)
        self.assertEqual(drain(), {"skipped": 1, "ok": 1})

        clock.return_value = 1700000000.125 + 86400
        db.executescript("""
            INSERT INTO orchestration_events VALUES(10,'10',2,'{}','node.updated','thread','t');
            INSERT INTO orchestration_v2_projection_metadata
                VALUES('event-log-pruned-through',9,NULL);
            DELETE FROM orchestration_events WHERE sequence<=9;
            UPDATE orchestration_v2_projection_metadata SET updated_at='2023-11-15T22:13:20.125Z'
                WHERE projection_name='event-log-prune-mark';
        """)
        result = drain()
        for phase in ("capture", "check"):
            self.assertEqual(result[phase]["prunedEvents"], 3)
            self.assertEqual(result[phase]["promptGaps"], 0)

    def test_external_job_only_skips_with_a_complete_recent_receipt(self):
        self.claude()
        self.cfg.update(maxAgeSeconds=90000, captureEverySeconds=72000)
        config = self.root / "job.json"
        config.write_bytes(vault.encode(self.cfg))
        receipt = self.root / "last-ok"
        tool = Path(__file__).resolve().parents[1] / "bin/provider-archive"

        def due(expected):
            self.assertEqual(
                vault.scheduled("due", receipt, self.cfg),
                ({"due": int(expected)}, int(not expected)),
            )

        due(True)
        self.assertFalse(receipt.exists())
        receipt.touch()  # Legacy completion stamp, no start time.
        due(True)
        run, _ = vault.scheduled("after-drain", self.archive, self.cfg)
        receipt.write_bytes(vault.encode(dict(run, started=run["started"] - 72000)))
        due(True)
        receipt.write_bytes(vault.encode(dict(run, started=int(run["started"]))))
        original = receipt.read_bytes()
        due(False)
        command = [sys.executable, "-IB", tool] if WINDOWS else [tool]
        result = subprocess.run(
            [*command, "due", receipt, config], capture_output=True, check=False
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(json.loads(result.stdout), {"due": 0})
        self.assertEqual(receipt.read_bytes(), original)
        receipt.write_bytes(vault.encode(dict(run, failed=1)))
        due(True)
        receipt.write_bytes(vault.encode(dict(run, check={})))
        due(True)
        del run["check"]
        receipt.write_bytes(vault.encode(run))
        due(True)

    def test_mark_during_capture_and_daily_fallback(self):
        db = self.t3()
        self.cfg["maxAgeSeconds"] = 90000
        clock = self.enterContext(patch("time.time", return_value=1700000000))
        scan = vault.sources.scan

        def mark_after_scan(config, archive):
            scan(config, archive)
            if archive.write:
                db.executescript("""
                    ALTER TABLE orchestration_v2_projection_metadata ADD COLUMN updated_at;
                    INSERT INTO orchestration_v2_projection_metadata
                        VALUES('event-log-prune-mark',8,'2023-11-14T22:13:21Z');
                """)
                clock.return_value += 2

        def drain():
            path = self.archive / "provider-archive-receipt.json"
            due, code = vault.scheduled("due", path, self.cfg)
            receipt, _ = vault.scheduled("after-drain", self.archive, self.cfg)
            self.assertEqual(due, {"due": int("capture" in receipt)})
            self.assertEqual(code, int("skipped" in receipt))
            return receipt

        with patch.object(vault.sources, "scan", mark_after_scan):
            self.assertIn("capture", drain())
        self.assertIn("capture", drain())
        self.assertIn("skipped", drain())
        db.executescript("DELETE FROM orchestration_v2_projection_metadata;")
        self.assertIn("skipped", drain())
        db.executescript("DROP TABLE orchestration_v2_projection_metadata;")
        self.assertIn("skipped", drain())
        db.execute("BEGIN EXCLUSIVE")
        self.assertIn("skipped", drain())
        db.rollback()
        clock.return_value += 86400
        self.assertIn("capture", drain())

    def test_prune_between_capture_and_check_and_interrupted_rescan(self):
        db = self.t3()
        db.execute(
            "INSERT INTO orchestration_events VALUES(9,'9',2,'{}','node.updated','thread','t')"
        )
        db.commit()
        before = self.capture()
        db.executescript("""
            INSERT INTO orchestration_v2_projection_metadata VALUES('event-log-pruned-through',8);
            DELETE FROM orchestration_events WHERE sequence=8;
        """)
        # Boundary published, deletion only partly complete. The last update
        # is archived while the first one is still in the source.
        result = self.check()
        self.assertEqual((result["missing"], result["prunedEvents"]), (0, 1))
        self.assertFalse(any(result[k] for k in vault.FAILURES))
        db.executescript("DELETE FROM orchestration_events WHERE sequence=2;")
        with (
            patch.object(vault.Inventory, "save_scan", side_effect=InterruptedError),
            self.assertRaises(InterruptedError),
        ):
            self.capture()
        for result in (self.capture(), self.check()):
            self.assertEqual(result["prunedEvents"], 2)
            self.assertEqual(result["verifiedRevisions"], before["revisions"])
            self.assertFalse(any(result[k] for k in vault.FAILURES))
        db.executescript("DELETE FROM orchestration_v2_projection_messages;")
        result = self.check()
        self.assertEqual((result["missing"], result["prunedEvents"]), (3, 0))

    def test_prune_never_excuses_other_losses(self):
        db = self.t3()
        self.capture()
        db.executescript("""
            DELETE FROM orchestration_events WHERE sequence=2;
            INSERT INTO orchestration_v2_projection_metadata VALUES('event-log-pruned-through',2);
            DELETE FROM orchestration_v2_projection_runs;
        """)
        result = self.capture()
        self.assertEqual((result["missing"], result["prunedEvents"]), (1, 1))
        self.assertEqual([k for k in vault.FAILURES if result[k]], ["missing"])
        for sql in (
            "UPDATE orchestration_v2_projection_metadata SET last_sequence=1",
            "UPDATE orchestration_v2_projection_metadata SET last_sequence='bad'",
            "DELETE FROM orchestration_v2_projection_metadata",
            "DROP TABLE orchestration_v2_projection_metadata",
        ):
            with self.subTest(sql=sql):
                db.executescript(sql)
                result = self.check()
                self.assertEqual((result["missing"], result["prunedEvents"]), (2, 0))

    def test_prune_requires_successor_and_matching_prompt(self):
        db = self.t3()
        self.capture()
        db.executescript("""
            DELETE FROM orchestration_events WHERE sequence=8;
            INSERT INTO orchestration_v2_projection_metadata VALUES('event-log-pruned-through',8);
        """)
        for sql in (
            "INSERT INTO orchestration_events VALUES(9,'9',2,'{}','node.updated','thread','other')",
            """INSERT INTO orchestration_events VALUES(10,'10',2,'{"promptSequence":8}',
               'subagent.updated','thread','t')""",
            """DELETE FROM orchestration_events WHERE sequence=10;
               INSERT INTO orchestration_events VALUES(11,'11',2,'{}','node.updated','thread','t');
               UPDATE orchestration_v2_projection_messages SET thread_id='other'""",
            """UPDATE orchestration_v2_projection_messages SET thread_id='t',
               payload_json=replace(payload_json,'last','changed')""",
        ):
            with self.subTest(sql=sql):
                db.executescript(sql)
                result = self.check()
                self.assertEqual((result["missing"], result["prunedEvents"]), (1, 0))
                self.assertTrue(result["promptGaps"])

    def test_ordered_events_bindings_and_independent_expectations(self):
        db = self.t3()
        history = sqlite3.connect(self.source("history") / "history.sqlite")
        self.addCleanup(history.close)
        history.executescript(
            "CREATE TABLE sessions(machine,source,account,session_id,is_subagent); INSERT INTO sessions VALUES('local','claude','one','lost',0);"
        )
        result = self.capture()
        self.assertEqual(
            (result["promptEvents"], result["runReferences"], result["missingHistory"]),
            (2, 1, 1),
        )
        self.assertFalse(
            result["unverified"]
            or result["promptGaps"]
            or result["runGaps"]
            or result["unbound"]
        )
        db.executescript(
            "DELETE FROM orchestration_v2_projection_messages; DELETE FROM orchestration_events;"
        )
        result = self.capture()
        self.assertEqual((result["missing"], result["runGaps"]), (3, 1))
        self.assertEqual(
            [
                json.loads(p.read_bytes())[0]
                for item, p in self.restored()
                if item["identity"][-2] == "event"
            ],
            [2, 8],
        )

    def test_old_empty_inaccessible_stale_and_destination_damage(self):
        old = self.source("t3", accounts={})
        with closing(sqlite3.connect(old / "statev2.sqlite")) as db, db:
            db.execute("CREATE TABLE unrelated(n)")

        self.assertTrue(self.capture()["unverified"])
        self.assertTrue(vault.run("check", self.archive, self.cfg)["stale"])
        self.cfg["sources"].clear()
        self.claude()
        self.assertEqual(self.capture()["unverified"], 1)
        self.capture()
        with patch("time.time", return_value=1):
            self.assertTrue(vault.run("check", self.archive, self.cfg)["stale"])
        with closing(sqlite3.connect(self.archive / "originals.sqlite")) as db, db:
            db.execute("DELETE FROM blocks")
        with self.assertRaises(ValueError):
            vault.run("check", self.archive, self.cfg)
        shutil.rmtree(self.archive)
        with self.assertRaises(FileNotFoundError):
            self.capture()


if __name__ == "__main__":
    unittest.main()
