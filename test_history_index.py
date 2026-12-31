"""Offline JSON parity and recovery checks for the dashboard projection."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dashboard
import history_index as index
import system_one
import updates


class IndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.jobs = self.root / "jobs"
        self.jobs.mkdir()
        self.cfg = dict(
            slugs={"app": "example/app"},
            providers=[],
            jev_thresholds={"regression": 0.7},
        )
        for n in range(110):
            self.write(n)

    def write(self, n, **changes):
        job = dict(
            repo="app",
            number=n,
            status="clear",
            updated=n,
            head=f"{n:040x}",
            review_result="clear",
            kind="review",
            detail="PRIVATE",
            plan=dict(
                depth="medium",
                classifier=dict(
                    backend="jev", prompt="PRIVATE", risk_score=1, needs_regression=0.6
                ),
            ),
        )
        job.update(changes)
        path = self.jobs / f"{n}.json"
        path.write_text(json.dumps(job))
        os.utime(path, (n, n))
        return path

    def snapshot(self):
        return dashboard.snapshot(self.root, self.cfg)

    def test_jev_reuses_one_job_scan(self):
        original = Path.read_text
        seen = []

        def read(path, *args, **kwargs):
            if path.parent == self.jobs:
                seen.append(path)
            return original(path, *args, **kwargs)

        with patch.object(Path, "read_text", read):
            snap = self.snapshot()
        self.assertEqual(len(seen), 110)
        self.assertEqual(
            snap["learning"]["jev"], system_one.configured_report(self.root, self.cfg)
        )

    @patch("dashboard.time.time", new=lambda: 2_000_000)  # Hold running-job age constant.
    def test_private_warm_index_reuses_only_old_history(self):
        # A fall-back, an active job, and an old unconfirmed delivery.
        self.write(
            0, plan=dict(classifier=dict(backend="heuristic", fallback="jev_error"))
        )
        self.write(1, status="running")
        self.write(2, status="superseded", post_attempts=1)
        self.write(3, status="inspection_required")
        self.write(4, status="interrupted")
        expected = self.snapshot()
        path = self.root / index.NAME
        self.assertFalse(path.exists())
        index.refresh(self.root)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(b"PRIVATE", path.read_bytes())
        original = path.stat()
        with patch.object(dashboard, "read", wraps=dashboard.read) as reader:
            self.assertEqual(expected, self.snapshot())
        reads = {a.args[0] for a in reader.call_args_list}
        self.assertNotIn(self.jobs / "0.json", reads)
        for n in (1, 2, 3, 4, 109):
            self.assertIn(self.jobs / f"{n}.json", reads)
        self.assertEqual(expected["learning"]["jev"]["fallbacks"], {"jev_error": 1})
        self.assertEqual(path.stat().st_mtime_ns, original.st_mtime_ns)
        index.refresh(self.root)
        self.assertEqual(path.stat().st_ino, original.st_ino)

    def test_stale_same_size_replacement_and_deleted_jobs(self):
        self.write(1, status="posted")
        index.refresh(self.root)
        target = self.jobs / "1.json"
        changed = self.root / "new"
        changed.write_text(
            target.read_text().replace('"status": "posted"', '"status": "queued"')
        )
        self.assertEqual(changed.stat().st_size, target.stat().st_size)
        os.utime(changed, (1, 1))
        changed.replace(target)
        self.write(
            2,
            plan=dict(
                depth="medium",
                classifier=dict(backend="jev", risk_score=3, needs_regression=0.8),
            ),
        )
        (self.jobs / "3.json").unlink()
        snap = self.snapshot()
        self.assertEqual(snap["active"], 1)
        self.assertEqual(
            snap["learning"]["jev"], system_one.configured_report(self.root, self.cfg)
        )
        index.refresh(self.root)
        self.assertEqual(len(index.load(self.root)), 109)
        self.assertEqual(self.snapshot(), snap)

    def test_reselect_newest_and_audit_members_from_json(self):
        index.refresh(self.root)
        self.assertIsNone(
            index.lookup(index.load(self.root), self.jobs / "0.json", {"0" * 40})
        )
        for n in range(10, 20):
            (self.jobs / f"{n}.json").unlink()
        with patch.object(dashboard, "read", wraps=dashboard.read) as reader:
            self.snapshot()
        self.assertIn(self.jobs / "0.json", {a.args[0] for a in reader.call_args_list})

    def test_corrupt_index_falls_back_and_recovers(self):
        from contextlib import closing

        expected = self.snapshot()
        path = self.root / index.NAME
        path.write_bytes(b"broken")
        path.chmod(0o600)
        self.assertEqual(self.snapshot(), expected)
        self.assertEqual(path.read_bytes(), b"broken")
        index.refresh(self.root)
        self.assertEqual(len(index.load(self.root)), 110)
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE history SET payload = ?", (b"{}",))
            db.commit()
        self.assertFalse(index.load(self.root))
        self.assertEqual(self.snapshot(), expected)
        index.refresh(self.root)
        self.assertEqual(len(index.load(self.root)), 110)
        with patch.object(index, "sqlite3", None):
            index.refresh(self.root)
            self.assertEqual(self.snapshot(), expected)

    def test_symlinks_are_never_followed_by_index(self):
        dest = self.root / "target"
        dest.write_bytes(b"PRIVATE")
        (self.root / index.NAME).symlink_to(dest)
        index.refresh(self.root)
        self.assertEqual(dest.read_bytes(), b"PRIVATE")
        self.assertFalse(index.load(self.root))

    def test_concurrent_refresh_serves_complete_snapshots(self):
        expected = self.snapshot()
        with patch.object(index, "BATCH", 41):
            index.refresh(self.root)
            self.assertEqual(len(index.load(self.root)), 41)
            with ThreadPoolExecutor(max_workers=2) as pool:
                snapshots = [pool.submit(self.snapshot) for _ in range(3)]
                index.refresh(self.root)
                for result in snapshots:
                    self.assertEqual(result.result(), expected)
            self.assertEqual(len(index.load(self.root)), 82)
            index.refresh(self.root)
            self.assertEqual(len(index.load(self.root)), 110)

    def test_upgrade(self):
        old = tuple(k for k in updates.RUNTIME if k != "history_index.py")
        with patch.object(updates, "RUNTIME", old):
            self.assertIn(
                "history_index.py",
                updates.target_runtime(Path(updates.__file__).parent),
            )
