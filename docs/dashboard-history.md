# Dashboard history index

The terminal, Waybar and macOS snapshots share one directory scan. The scan also feeds the Jev calibration summary. Running a status command leaves the index and job history untouched.

The timer maintains `dashboard-v1.sqlite3` under the private supervisor directory after polling. The first build can take several polls. Each poll reads at most 512 new or changed job files for indexing. It checks file metadata across the directory and rebuilds a generation only if the index contents changed. The writer holds the supervisor lock and publishes a complete private file by atomic replacement. Readers can finish on the previous generation.

The index contains local repository names, PR numbers, revision IDs, settled outcomes and a small set of numeric or enumerated classifier fields. Other jobs can have an empty entry keyed by a fingerprint of the file name and metadata. Findings, prompts, patch text and quota data stay out of this file. Keep the index private.

The dashboard enumerates the current JSON files even with a warm index. Each cached row is bound to the file name, device, inode, size, modification time and change time. A checksum detects accidental payload damage. Recent samples, current audit items, active work, holds, retries and uncertain deliveries still use JSON directly. A missing, corrupt, incompatible or unavailable index falls back to JSON. The next timer polls can reconstruct the index if the file is removed. Python builds without SQLite still use the single scan.

Only dashboard history uses the projection. The supervisor, publisher, grader and routing decisions continue to read their original inputs.

## Offline performance check

Run from the repository root with Python 3.12+ and SQLite.

~~~sh
python3 -IB benchmarks/dashboard_history.py
python3 -IB -m unittest discover -v -p test_history_index.py
~~~

The benchmark checks snapshot equality on 2,000 synthetic jobs. It reports the median milliseconds of five in-process refreshes with an extra calibration scan, a single scan and a warm index. The separate build time includes all batches. The extra scan recreates duplicate file reads using the current renderer. It approximates the old work and includes the new calibration projection cost. The benchmark excludes interpreter launch, UI drawing and hosted reviews. Compare runs on the same machine without changing the synthetic workload.
