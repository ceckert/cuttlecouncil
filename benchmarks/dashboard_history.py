"""Compare dashboard history lookup on invented local data with no accounts."""

import json
from pathlib import Path
from statistics import median
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import dashboard
import history_index
import system_one


def run(root, size=2000):
    jobs = root / "jobs"
    jobs.mkdir()
    config = dict(slugs={"example": "example/project"}, providers=[])
    for n in range(size):
        job = dict(
            repo="example",
            number=n + 1,
            head=f"{n:040x}",
            status="clear",
            updated=n,
            review_result="clear",
            details="sample " * 1400,
            plan=dict(depth="medium", classifier=dict(backend="jev", risk_score=1)),
        )
        (jobs / f"{n}.json").write_text(json.dumps(job))

    def snapshot():
        return dashboard.snapshot(root, config)

    expected = snapshot()
    if expected["learning"]["jev"]["decisions"] != size:
        raise RuntimeError("Incomplete sample")

    def measure():
        times = []
        for _ in range(5):
            start = time.perf_counter()
            output = snapshot()
            times.append(1000 * (time.perf_counter() - start))
            if output != expected:
                raise RuntimeError("Snapshot mismatch")
        return round(median(times), 1)

    # Reproduce the old extra read of every job, with the current renderer.
    report = system_one.configured_report
    with patch.object(
        system_one, "configured_report", lambda root, cfg, **kw: report(root, cfg)
    ):
        dual = measure()
    single = measure()
    start = time.perf_counter()
    for _ in range((size + history_index.BATCH - 1) // history_index.BATCH):
        history_index.refresh(root)
    build = round(1000 * (time.perf_counter() - start), 1)
    if len(history_index.load(root)) != size:
        raise RuntimeError("History index unavailable")
    warm = measure()
    print(
        json.dumps(
            dict(
                jobs=size,
                equal=True,
                extra_scan_ms=dual,
                single_ms=single,
                build_ms=build,
                indexed_ms=warm,
            )
        )
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        run(Path(directory))
