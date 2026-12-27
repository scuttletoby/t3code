"""Focused synthetic tests. Run directly with python3 -IB."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from offsitebackup import originals as vault

ID = "11111111-2222-4333-8444-555555555555"
LINE = json.dumps({"sessionId": ID}).encode() + b"\n"


class Archive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "private"
        self.cfg = {"maxAgeSeconds": 3600, "reserveBytes": 0, "sources": []}
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        vault.run("init", self.archive)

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
        self.capture()
        changed = LINE.replace(b"sessionId", b"sessionID")
        mtime = file.stat().st_mtime_ns
        file.write_bytes(changed)
        os.utime(file, ns=(mtime, mtime))
        with (
            patch.object(vault.Inventory, "verify", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.capture()
        self.assertEqual(vault.run("check", self.archive, self.cfg)["pending"], 1)
        self.assertEqual(self.capture()["replacements"], 1)
        file.write_bytes(b"{}\n")
        self.assertEqual(self.capture()["shortened"], 1)
        self.assertEqual(self.capture()["shortened"], 1)
        file.unlink()
        self.assertEqual(self.capture()["missing"], 1)
        self.assertEqual(
            {p.read_bytes() for _, p in self.restored()}, {LINE, changed, b"{}\n"}
        )
        with sqlite3.connect(self.archive / "originals.sqlite") as db:
            db.execute("DELETE FROM revisions WHERE n=1")
        with self.assertRaises(ValueError):
            vault.run("verify", self.archive)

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
        media = root / "media_cas"
        media.mkdir()
        (media / ("b" * 64)).write_bytes(b"image")
        secret = root / "credentials.json"
        secret.write_bytes(b"excluded")
        (media / ("a" * 64)).symlink_to(secret)
        (conv / "settings.db").write_bytes(b"excluded")
        file = self.claude()
        side = file.parent / ID / "subagents"
        side.mkdir(parents=True)
        (side / "agent-abc.jsonl").write_bytes(LINE)
        (side / "token.json").write_bytes(b"excluded")
        (file.parent / ID / "tool-results").mkdir()
        (file.parent / ID / "tool-results" / "credentials.txt").write_bytes(b"excluded")
        self.assertEqual(self.capture()["skipped"], 3)
        result = self.restored()
        self.assertEqual(len(result), 4)
        for item, p in result:
            self.assertNotIn(b"excluded", p.read_bytes())
            if item["path"].endswith(".db"):
                with sqlite3.connect(p) as restored:
                    self.assertEqual(
                        restored.execute("SELECT * FROM steps").fetchall(), [(7,)]
                    )
        self.assertTrue(any(item["path"].endswith(".db") for item, _ in result))

    def test_ordered_events_bindings_and_independent_expectations(self):
        self.claude()
        root = self.source("t3", accounts={"assistant": "one"})
        db = sqlite3.connect(root / "statev2.sqlite")
        self.addCleanup(db.close)
        db.executescript("""
        CREATE TABLE orchestration_events(sequence,event_id,application_event_version,payload_json,event_type);
        CREATE TABLE orchestration_v2_projection_messages(message_id,payload_json,role);
        CREATE TABLE orchestration_v2_projection_runs(run_id,payload_json);
        CREATE TABLE orchestration_v2_projection_provider_threads(provider_thread_id,payload_json);
        """)
        for seq, text in [(8, "last"), (2, "first")]:
            msg = json.dumps({"id": "m", "threadId": "t", "role": "user", "text": text})
            db.execute(
                "INSERT INTO orchestration_events VALUES(?,?,2,?,'message.updated')",
                (seq, str(seq), msg),
            )
            if seq == 8:
                db.execute(
                    "INSERT INTO orchestration_v2_projection_messages VALUES('m',?,'user')",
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
        with sqlite3.connect(old / "statev2.sqlite") as db:
            db.execute("CREATE TABLE unrelated(n)")

        self.assertTrue(self.capture()["unverified"])
        self.assertTrue(vault.run("check", self.archive, self.cfg)["stale"])
        self.cfg["sources"].clear()
        self.claude()
        self.assertEqual(self.capture()["unverified"], 1)
        self.capture()
        with patch("time.time", return_value=1):
            self.assertTrue(vault.run("check", self.archive, self.cfg)["stale"])
        with sqlite3.connect(self.archive / "originals.sqlite") as db:
            db.execute("DELETE FROM blocks")
        with self.assertRaises(ValueError):
            vault.run("check", self.archive, self.cfg)
        shutil.rmtree(self.archive)
        with self.assertRaises(FileNotFoundError):
            self.capture()


if __name__ == "__main__":
    unittest.main()
