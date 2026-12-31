"""Disposable local SQLite projection for the read-only dashboard.

Only the supervisor timer builds this index. No scheduling or evidence consumer
reads it. A snapshot checks each candidate against its own current job file.
"""

from contextlib import closing
from hashlib import sha256
import json
import math
import os
import re
import stat
import tempfile

try:
    import sqlite3
except ImportError:  # A minimal Python build can still run the JSON dashboard.
    sqlite3 = None


NAME = "dashboard-v1.sqlite3"
BATCH = 512
ERRORS = (OSError, ValueError, TypeError, AttributeError, OverflowError, RecursionError)
if sqlite3:
    ERRORS += (sqlite3.Error,)


def token(path):
    s = path.lstat()
    if not stat.S_ISREG(s.st_mode):
        return None
    identity = (path.name, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
    return sha256(repr(identity).encode()).digest()


def decision(job):
    """Keep only the calibration inputs. Do not retain whole jobs in memory."""
    plan = job.get("plan") or {}
    if not isinstance(plan, dict):
        return {}
    meta = plan.get("classifier") or {}
    if not isinstance(meta, dict):
        return {}
    fields = (
        "backend",
        "fallback",
        "risk_score",
        "needs_regression",
        "needs_resilience",
    )
    return dict(
        review_result=job.get("review_result"),
        plan=dict(
            depth=plan.get("depth"),
            classifier={k: meta[k] for k in fields if k in meta},
        ),
    )


def project(job):
    # Empty entries are negative cache hits for the writer only. The dashboard
    # always re-reads queued, held, retryable and delivery-sensitive jobs.
    status = job.get("status")
    if status not in ("clear", "posted", "findings", "baseline", "superseded"):
        return None
    if status == "superseded" and job.get("post_attempts"):
        return None
    row = decision(job)
    if not row:
        return None
    meta = row["plan"]["classifier"]
    if not (
        re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", job.get("repo") or "")
        and type(job.get("number")) is int
        and re.fullmatch("[a-f0-9]{40}", job.get("head") or "")
        and row["review_result"] in (None, "clear", "findings")
        and row["plan"]["depth"] in (None, "low", "medium", "high")
        and meta.get("backend") in (None, "jev", "heuristic")
        and meta.get("fallback") in (None, "no_key", "jev_error")
        and all(
            type(value) in (int, float) and math.isfinite(value)
            for key, value in meta.items()
            if key not in ("backend", "fallback")
        )
    ):
        return None
    row.update(status=status, repo=job["repo"], number=job["number"], head=job["head"])
    return row


def load(root):
    """Read an immutable generation. Never create a DB or journal on lookup."""
    if not sqlite3:
        return {}
    path = root / NAME
    try:
        s = path.lstat()
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o077:
            return {}
        uri = path.absolute().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            rows = {}
            for key, payload, digest in db.execute(
                "SELECT key, payload, digest FROM history"
            ):
                if sha256(key + payload).digest() != digest:
                    return {}
                rows[key] = payload
            return rows
    except ERRORS:
        return {}


def lookup(index, path, sampled):
    if not index:
        return None
    try:
        payload = index.get(token(path))
        if payload:
            job = project(json.loads(payload))
            if job and job["head"] not in sampled:
                return job
    except ERRORS:
        pass
    return None


def refresh(root):
    """Under the tick lock, amortize new file reads and publish atomically."""
    if not sqlite3 or (root / NAME).is_symlink():
        return
    old = load(root)
    entries = {}
    budget = BATCH
    for path in (root / "jobs").glob("*.json"):
        try:
            key = token(path)
            if key is None:
                continue
            if key in old:
                entries[key] = old[key]
            elif budget:
                budget -= 1
                row = project(json.loads(path.read_text()))
                if token(path) == key:
                    entries[key] = json.dumps(row).encode() if row else b""
        except ERRORS:
            continue
    if old == entries:
        return
    # Readers can keep using the previous inode throughout the transaction.
    with tempfile.TemporaryDirectory(dir=root) as folder:
        path = os.path.join(folder, NAME)
        with open(path, "xb") as file:
            os.fchmod(file.fileno(), 0o600)
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TABLE history (key BLOB PRIMARY KEY, payload BLOB, digest BLOB)"
            )
            db.executemany(
                "INSERT INTO history VALUES (?, ?, ?)",
                ((k, v, sha256(k + v).digest()) for k, v in entries.items()),
            )
            db.commit()
        os.replace(path, root / NAME)
