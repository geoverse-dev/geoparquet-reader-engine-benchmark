#!/usr/bin/env python3
"""Run a fresh-directory OSM matrix with explicit profiles and controlled metering.

Heavy execution requires --execute and ALLOW_LARGE_RUN=1 for non-smoke modes.
Without --execute the resolved plan is printed only.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import datetime as dt
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from python.osm_profiles import CACHE_PROFILES, resolve_cache_profile
from python.osm_snapshot import (
    probe_snapshot,
    snapshot_identity,
    snapshot_matches,
    snapshot_validators,
    source_kind,
)

DEFAULT_READERS = ("duckdb", "duckdb-arrow", "parquetry", "parquet-java")
DEFAULT_TRANSPORTS = (
    "single-sequential",
    "coalesced",
    "coalesced-parallel-8",
)
WORKLOAD_NAMES = (
    "smoke",
    "spatial",
    "thematic",
    "jumps",
    "cache-probe",
    "tiles-500",
    "tiles-250",
)
READER_TRANSPORTS = {
    "parquetry": None,
    "duckdb": ("native",),
    "duckdb-arrow": ("native",),
    "parquet-java": ("native",),
}
GIB = 1 << 30


def dataset_snapshot(manifest):
    dataset = manifest.get("dataset", {})
    return {
        "etag": dataset.get("etag"),
        "size": dataset.get("size"),
        "last_modified": dataset.get("last_modified"),
    }


def split(value):
    return [item.strip() for item in value.split(",") if item.strip()]


def non_empty_cpuset(workers):
    """Partition available CPUs into one dedicated set per concurrent job."""
    if workers <= 1 or not hasattr(os, "sched_getaffinity"):
        return [None] * max(1, workers)
    try:
        available = sorted(os.sched_getaffinity(0))
    except OSError:
        return [None] * workers
    if len(available) < workers * 2:
        return [None] * workers
    groups = []
    base, remainder = divmod(len(available), workers)
    start = 0
    for index in range(workers):
        size = base + (1 if index < remainder else 0)
        groups.append(",".join(str(cpu) for cpu in available[start:start + size]))
        start += size
    return groups


def prepare_shared_cache(args):
    """Return (cache_dir, cache_bytes, temporary, note) or (None, 0, False, note)."""
    requested_bytes = int(args.upstream_cache_gib * GIB)
    if requested_bytes <= 0:
        return None, 0, False, "disabled by configuration"
    if args.upstream_cache_dir is not None:
        cache_dir = args.upstream_cache_dir.resolve()
        cache_dir.mkdir(parents=True, exist_ok=True)
        return cache_dir, requested_bytes, False, "explicit directory reused"
    cache_parent = Path(tempfile.gettempdir())
    cache_dir = Path(
        tempfile.mkdtemp(prefix="opd-osm-upstream-cache-", dir=str(cache_parent))
    )
    free = shutil.disk_usage(cache_dir).free
    effective_bytes = requested_bytes
    note = "temporary directory; removed after matrix"
    if effective_bytes > max(0, free - 8 * GIB):
        effective_bytes = max(1 * GIB, free - 8 * GIB)
        note += f"; capped from {requested_bytes} to {effective_bytes} bytes by free space"
    return cache_dir, effective_bytes, True, note


VALIDATION_FIELDS = [
    "workload", "operation", "query", "repetition", "reference_run",
    "run_label", "reader",
    "reference_snapshot_etag", "reference_snapshot_size",
    "reference_snapshot_last_modified",
    "snapshot_etag", "snapshot_size", "snapshot_last_modified",
    "snapshot_match", "rows_match", "id_hash_match", "content_hash_match",
    "reference_upstream_requests", "reference_upstream_bytes",
    "reference_upstream_cache_hits", "reference_upstream_cache_misses",
    "reference_upstream_cache_waits",
    "upstream_requests", "upstream_bytes", "upstream_cache_hits",
    "upstream_cache_misses", "upstream_cache_waits",
    "reference_upstream_cache_clean", "upstream_cache_clean",
    "upstream_cache_match", "status",
]


def _cache_counter(record, field):
    raw = record.get(field, "")
    if raw in (None, ""):
        return 0
    try:
        return int(float(raw))
    except (TypeError, ValueError):
        return 0


def _upstream_cache_state(record):
    requests = _cache_counter(record, "upstream_requests")
    misses = _cache_counter(record, "upstream_cache_misses")
    waits = _cache_counter(record, "upstream_cache_waits")
    upstream_bytes = _cache_counter(record, "upstream_bytes")
    hits = _cache_counter(record, "upstream_cache_hits")
    clean = (
        requests == 0 and misses == 0 and waits == 0 and upstream_bytes == 0
    )
    return requests, misses, waits, upstream_bytes, hits, clean


def build_validation(run_trials, enforce_upstream_cache=True):
    """Compare runs only within a workload/query/repetition group.

    Snapshot identity is part of the check: cross-snapshot comparisons are
    rejected as `snapshot_mismatch` instead of being misreported as content
    mismatches. Measured rows are also checked for clean upstream-origin
    conditions (zero origin bytes/misses/waits); when enforcement is enabled a
    content match with unequal origin-fetch conditions is reported as
    `upstream_cache_mismatch`.
    """
    groups = {}
    for record in run_trials:
        key = (
            record["workload"], record["operation"], record["query"],
            record["repetition"],
        )
        groups.setdefault(key, []).append(record)
    rows = []
    content_mismatches = []
    snapshot_mismatches = []
    cache_mismatches = []
    for (workload, operation, query, repetition), values in sorted(groups.items()):
        reference = values[0]
        reference_snapshot = (
            reference.get("snapshot_etag"),
            reference.get("snapshot_size"),
            reference.get("snapshot_last_modified"),
        )
        (
            reference_requests,
            reference_misses,
            reference_waits,
            reference_bytes,
            reference_hits,
            reference_cache_clean,
        ) = _upstream_cache_state(reference)
        for value in values[1:]:
            value_snapshot = (
                value.get("snapshot_etag"),
                value.get("snapshot_size"),
                value.get("snapshot_last_modified"),
            )
            snapshot_match = reference_snapshot == value_snapshot
            checks = (
                value["rows"] == reference["rows"],
                value["id_hash"] == reference["id_hash"],
                value["content_hash"] == reference["content_hash"],
            )
            (
                cache_requests,
                cache_misses,
                cache_waits,
                cache_bytes,
                cache_hits,
                cache_clean,
            ) = _upstream_cache_state(value)
            # Equivalent origin-fetch cost for a controlled cold comparison
            # means both rows observed a clean (already warm) shared upstream
            # cache with zero origin fetches or coalesced origin waits.
            upstream_cache_match = reference_cache_clean and cache_clean
            if not snapshot_match:
                status = "snapshot_mismatch"
            elif not all(checks):
                status = "mismatch"
            elif enforce_upstream_cache and not upstream_cache_match:
                status = "upstream_cache_mismatch"
            else:
                status = "match"
            item = {
                "workload": workload,
                "operation": operation,
                "query": query,
                "repetition": repetition,
                "reference_run": reference["run_label"],
                "run_label": value["run_label"],
                "reader": value["reader"],
                "reference_snapshot_etag": reference_snapshot[0],
                "reference_snapshot_size": reference_snapshot[1],
                "reference_snapshot_last_modified": reference_snapshot[2],
                "snapshot_etag": value_snapshot[0],
                "snapshot_size": value_snapshot[1],
                "snapshot_last_modified": value_snapshot[2],
                "snapshot_match": snapshot_match,
                "rows_match": checks[0],
                "id_hash_match": checks[1],
                "content_hash_match": checks[2],
                "reference_upstream_requests": reference_requests,
                "reference_upstream_bytes": reference_bytes,
                "reference_upstream_cache_hits": reference_hits,
                "reference_upstream_cache_misses": reference_misses,
                "reference_upstream_cache_waits": reference_waits,
                "upstream_requests": cache_requests,
                "upstream_bytes": cache_bytes,
                "upstream_cache_hits": cache_hits,
                "upstream_cache_misses": cache_misses,
                "upstream_cache_waits": cache_waits,
                "reference_upstream_cache_clean": reference_cache_clean,
                "upstream_cache_clean": cache_clean,
                "upstream_cache_match": upstream_cache_match,
                "status": status,
            }
            rows.append(item)
            if status == "snapshot_mismatch":
                snapshot_mismatches.append(item)
            elif status == "mismatch":
                content_mismatches.append(item)
            elif status == "upstream_cache_mismatch":
                cache_mismatches.append(item)
    return rows, content_mismatches, snapshot_mismatches, cache_mismatches


def load_trial_rows(run_dir, label, manifest, workload, operation):
    """Load per-trial validation rows for one completed matrix run."""
    run_snapshot = dataset_snapshot(manifest)
    snapshot_row_fields = {
        "snapshot_etag": run_snapshot["etag"],
        "snapshot_size": run_snapshot["size"],
        "snapshot_last_modified": run_snapshot["last_modified"],
    }
    trial_rows = []
    with (Path(run_dir) / "trials.csv").open(newline="") as handle:
        for row in csv.DictReader(handle):
            trial_rows.append(
                {
                    "run_label": label,
                    "workload": workload,
                    "operation": operation,
                    "query": row["query"],
                    "repetition": row["repetition"],
                    "reader": row["reader"],
                    "rows": row["rows"],
                    "id_hash": row["id_hash"],
                    "content_hash": row["content_hash"],
                    "upstream_requests": row.get("server_upstream_requests", ""),
                    "upstream_bytes": row.get("server_upstream_bytes", ""),
                    "upstream_cache_hits": row.get(
                        "server_upstream_cache_hits", ""
                    ),
                    "upstream_cache_misses": row.get(
                        "server_upstream_cache_misses", ""
                    ),
                    "upstream_cache_waits": row.get(
                        "server_upstream_cache_waits", ""
                    ),
                    **snapshot_row_fields,
                }
            )
    return trial_rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default=os.environ.get("URL", "https://download.openplanetdata.com/osm/planet/geoparquet/v1/planet-latest.osm.parquet"))
    parser.add_argument("--readers", default=",".join(DEFAULT_READERS))
    parser.add_argument("--cache-profiles", default=",".join(CACHE_PROFILES))
    parser.add_argument("--transports", default=",".join(DEFAULT_TRANSPORTS))
    parser.add_argument("--workloads", default=",".join(WORKLOAD_NAMES))
    parser.add_argument("--operations", default="ids,features")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=0)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--memory", default="4GB")
    parser.add_argument("--server-latency-ms", type=float, default=30.0)
    parser.add_argument("--server-mbps", type=float, default=500.0)
    parser.add_argument("--controlled-server", choices=("auto", "proxy", "local", "off"), default="auto")
    parser.add_argument("--max-transfer-gib", default=os.environ.get("MAX_TRANSFER_GIB", "512"))
    parser.add_argument("--timeout", default="1800")
    parser.add_argument(
        "--jobs",
        type=int,
        default=int(os.environ.get("MATRIX_JOBS", "3")),
        help="Independent benchmark jobs to execute at once on disjoint CPU sets",
    )
    parser.add_argument(
        "--upstream-cache-gib",
        type=float,
        default=float(os.environ.get("UPSTREAM_CACHE_GIB", "64")),
        help="Shared controlled-server upstream block cache budget in GiB (0 disables)",
    )
    parser.add_argument(
        "--upstream-cache-dir",
        type=Path,
        default=Path(os.environ["OSM_UPSTREAM_CACHE_DIR"])
        if os.environ.get("OSM_UPSTREAM_CACHE_DIR")
        else None,
        help="Optional persistent shared cache directory (default: temporary)",
    )
    parser.add_argument(
        "--cache-retries",
        type=int,
        default=int(os.environ.get("OSM_CACHE_RETRIES", "2")),
        help=(
            "Warm-cache retries for jobs whose measured rows incurred upstream "
            "origin fetch misses/waits (only when the shared cache is enabled)"
        ),
    )
    parser.add_argument(
        "--only-labels",
        default="",
        help=(
            "Optional comma-separated exact job labels from the full expanded "
            "matrix; retains original indices and emits a partial/subset matrix"
        ),
    )
    parser.add_argument(
        "--pinned-snapshot",
        type=Path,
        default=None,
        help="JSON snapshot file the source must match before and during execution",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args()
    if args.repeats < 1 or args.warmups < 0 or args.threads < 1:
        parser.error("repeats/threads must be >= 1 and warmups >= 0")
    if args.jobs < 1:
        parser.error("--jobs must be >= 1")
    if args.upstream_cache_gib < 0:
        parser.error("--upstream-cache-gib must be >= 0")
    if args.cache_retries < 0:
        parser.error("--cache-retries must be >= 0")
    try:
        max_transfer_bytes = int(float(args.max_transfer_gib) * GIB)
    except ValueError:
        parser.error("--max-transfer-gib must be a number")
    if max_transfer_bytes <= 0:
        parser.error("--max-transfer-gib must be > 0")
    readers = split(args.readers)
    if any(reader not in READER_TRANSPORTS for reader in readers):
        parser.error(f"unknown readers: {readers}")
    cache_profiles = split(args.cache_profiles)
    for name in cache_profiles:
        resolve_cache_profile(name)
    transports = split(args.transports)
    workloads = split(args.workloads)
    operations = split(args.operations)
    for workload in workloads:
        if workload not in WORKLOAD_NAMES:
            parser.error(f"unknown workload: {workload}")
    out = args.out.resolve()
    if out.exists() and any(out.iterdir()):
        raise FileExistsError(f"refusing to overwrite non-empty matrix directory: {out}")
    all_jobs = []
    for reader in readers:
        reader_transports = transports if reader == "parquetry" else ["native"]
        for cache_name in cache_profiles:
            for transport in reader_transports:
                for workload in workloads:
                    for operation in operations:
                        all_jobs.append(
                            (reader, cache_name, transport, workload, operation)
                        )
    requested_labels = split(args.only_labels)
    if requested_labels:
        if len(set(requested_labels)) != len(requested_labels):
            parser.error("--only-labels contains duplicate labels")
        available_labels = [
            f"{index:03d}-{reader}-{cache_name}-{transport}-{workload}-{operation}"
            for index, (
                reader,
                cache_name,
                transport,
                workload,
                operation,
            ) in enumerate(all_jobs, 1)
        ]
        unknown = sorted(set(requested_labels) - set(available_labels))
        if unknown:
            parser.error(f"unknown job labels: {unknown}")
        selected = set(requested_labels)
        indexed_jobs = [
            (index, job)
            for index, job in enumerate(all_jobs, 1)
            if available_labels[index - 1] in selected
        ]
    else:
        indexed_jobs = list(enumerate(all_jobs, 1))
    jobs = [job for _index, job in indexed_jobs]
    job_by_index = {index: job for index, job in indexed_jobs}
    total_jobs = len(all_jobs)
    partial = len(jobs) != total_jobs
    workers = min(args.jobs, len(jobs))
    cpu_groups = non_empty_cpuset(workers)
    expected_pin = None
    if args.pinned_snapshot is not None:
        expected_pin = json.loads(
            args.pinned_snapshot.read_text(encoding="utf-8")
        )
    plan = {
        "schema_version": 1,
        "created_utc": dt.datetime.now(dt.UTC).isoformat(),
        "url": args.url,
        "readers": readers,
        "cache_profiles": cache_profiles,
        "transports": transports,
        "workloads": workloads,
        "operations": operations,
        "repeats": args.repeats,
        "warmups": args.warmups,
        "threads": args.threads,
        "memory": args.memory,
        "controlled_server": args.controlled_server,
        "server_latency_ms": args.server_latency_ms,
        "server_mbps": args.server_mbps,
        "query_timeout_seconds": float(args.timeout),
        "query_timeout_scope": "per_query",
        "max_transfer_gib": float(args.max_transfer_gib),
        "max_transfer_bytes": max_transfer_bytes,
        "pinned_snapshot": snapshot_validators(expected_pin)
        if expected_pin is not None
        else None,
        "total_planned_jobs": total_jobs,
        "selected_jobs": len(jobs),
        "partial": partial,
        "only_labels": sorted(requested_labels) if requested_labels else None,
        "snapshot": None,
        "execution_jobs": workers,
        "execution_isolation": (
            "independent controlled server and reader process per job; "
            "concurrent jobs use disjoint CPU affinity sets when supported; "
            "per-job latency/throughput controls are unchanged"
            if workers > 1
            else "single job at a time"
        ),
        "cpu_affinity_sets": cpu_groups,
        "shared_upstream_cache": {
            "enabled": bool(
                args.upstream_cache_gib > 0
                and args.controlled_server in ("auto", "proxy")
            ),
            "requested_gib": args.upstream_cache_gib,
            "effective_bytes": 0,
            "directory": None,
            "temporary": False,
        },
        "upstream_cache_policy": {
            "clean_measured_rows_required": bool(
                args.upstream_cache_gib > 0
                and args.controlled_server in ("auto", "proxy")
            ),
            "max_warm_retries": args.cache_retries,
            "retry_trigger": (
                "measured row with upstream origin requests/bytes/misses/waits > 0"
            ),
            "cold_definition": (
                "fresh reader/engine caches with zero origin fetches or coalesced "
                "origin waits during measured phases; shared server cache is warm"
            ),
            "archived_contaminated_attempts": "attempts/cache-contaminated/",
        },
        "runs": [],
    }
    if not args.execute:
        plan["jobs"] = [
            {
                "index": index,
                "label": (
                    f"{index:03d}-{r}-{c}-{t}-{w}-{o}"
                ),
                "reader": r,
                "cache_profile": c,
                "transport": t,
                "workload": w,
                "operation": o,
            }
            for index, (r, c, t, w, o) in indexed_jobs
        ]
        print(json.dumps(plan, indent=2))
        return
    observed_snapshot = probe_snapshot(
        args.url,
        timeout=float(args.timeout),
        budget_bytes=1 << 20,
    )
    if expected_pin is not None and not snapshot_matches(
        observed_snapshot, expected_pin
    ):
        raise SystemExit(
            "dataset snapshot does not match pinned snapshot: "
            f"expected {snapshot_validators(expected_pin)}, "
            f"observed {snapshot_validators(observed_snapshot)}"
        )
    out.mkdir(parents=True, exist_ok=False)
    (out / "logs").mkdir()
    cache_dir = None
    cache_bytes = 0
    cache_temporary = False
    pinned_snapshot = observed_snapshot
    pinned_validators = snapshot_validators(pinned_snapshot)
    try:
        plan["snapshot"] = {
            **snapshot_identity(pinned_snapshot),
            "captured_utc": dt.datetime.now(dt.UTC).isoformat(),
        }
        (out / "snapshot.json").write_text(
            json.dumps(plan["snapshot"], indent=2) + "\n"
        )
        if args.controlled_server in ("auto", "proxy"):
            cache_dir, cache_bytes, cache_temporary, cache_note = prepare_shared_cache(args)
            plan["shared_upstream_cache"].update(
                {
                    "enabled": cache_dir is not None and cache_bytes > 0,
                    "effective_bytes": cache_bytes,
                    "directory": str(cache_dir) if cache_dir is not None else None,
                    "temporary": cache_temporary,
                    "note": cache_note,
                }
            )
        enforce_clean_cache = bool(plan["shared_upstream_cache"]["enabled"])
        plan["upstream_cache_policy"]["clean_measured_rows_required"] = (
            enforce_clean_cache
        )
        plan["upstream_cache_policy"]["enforcement"] = (
            "enforced" if enforce_clean_cache else "not_enforced"
        )
        plan["upstream_cache_policy"]["max_warm_retries"] = args.cache_retries
        if not enforce_clean_cache:
            plan["upstream_cache_policy"]["exemption"] = (
                "shared upstream cache disabled (UPSTREAM_CACHE_GIB=0 or "
                "non-proxy controlled server); origin misses are unavoidable, "
                "measured rows are flagged and comparisons are not failed or retried"
            )
            plan.setdefault("limitations", []).append(
                "Shared upstream cache clean-row enforcement is disabled "
                "(UPSTREAM_CACHE_GIB=0 or non-proxy controlled server); cold/warm "
                "comparisons may include unequal origin-fetch costs."
            )
        plan["execution_jobs"] = workers
        plan["cpu_affinity_sets"] = cpu_groups
        (out / "matrix-plan.json").write_text(json.dumps(plan, indent=2) + "\n")
        taskset = shutil.which("taskset")
        slots: queue.Queue[str | None] = queue.Queue()
        for index in range(workers):
            slots.put(cpu_groups[index] if taskset else None)
        print_lock = threading.Lock()
        started_all = time.monotonic()

        def run_job(index, job):
            reader, cache_name, transport, workload, operation = job
            label = f"{index:03d}-{reader}-{cache_name}-{transport}-{workload}-{operation}"
            run_dir = out / "runs" / label
            effective_transport = transport if reader == "parquetry" else "single-sequential"
            environment = os.environ.copy()
            if cache_dir is not None and cache_bytes > 0:
                environment["OSM_UPSTREAM_CACHE_DIR"] = str(cache_dir)
                environment["OSM_UPSTREAM_CACHE_BYTES"] = str(cache_bytes)
            else:
                environment.pop("OSM_UPSTREAM_CACHE_DIR", None)
                environment["OSM_UPSTREAM_CACHE_BYTES"] = "0"
            cpus = slots.get()
            job_started = time.monotonic()
            contaminated_attempts = []
            max_attempts = 1 + (args.cache_retries if enforce_clean_cache else 0)
            task_prefix = [taskset, "-c", cpus] if (taskset and cpus) else []
            log_path = out / "logs" / f"{label}.log"
            try:
                for attempt in range(1, max_attempts + 1):
                    command = [
                        *task_prefix,
                        sys.executable, str(ROOT / "scripts/run-osm.py"), workload,
                        "--url", args.url,
                        "--readers", reader,
                        "--operation", operation,
                        "--repeats", str(args.repeats),
                        "--warmups", str(args.warmups),
                        "--threads", str(args.threads),
                        "--memory", args.memory,
                        "--cache-profile", cache_name,
                        "--transport", effective_transport,
                        "--controlled-server", args.controlled_server,
                        "--server-latency-ms", str(args.server_latency_ms),
                        "--server-mbps", str(args.server_mbps),
                        "--max-transfer-gib", args.max_transfer_gib,
                        "--pinned-snapshot", str(out / "snapshot.json"),
                        "--timeout", args.timeout,
                        "--run-dir", str(run_dir),
                    ]
                    attempt_started = time.monotonic()
                    log_mode = "a" if attempt > 1 else "w"
                    with log_path.open(log_mode) as log_handle:
                        if attempt > 1:
                            log_handle.write(
                                f"\n=== cache-warm retry attempt {attempt} ===\n"
                            )
                            log_handle.flush()
                        try:
                            subprocess.run(
                                command,
                                cwd=ROOT,
                                check=True,
                                stdout=log_handle,
                                stderr=subprocess.STDOUT,
                                env=environment,
                            )
                            subprocess.run(
                                [sys.executable, str(ROOT / "scripts/report-osm.py"), str(run_dir)],
                                cwd=ROOT,
                                check=True,
                                stdout=log_handle,
                                stderr=subprocess.STDOUT,
                            )
                        except subprocess.CalledProcessError as exc:
                            attempt_elapsed = time.monotonic() - attempt_started
                            total_elapsed = time.monotonic() - job_started
                            with print_lock:
                                print(
                                    f"[{index}/{len(jobs)}] {label} FAILED rc={exc.returncode} "
                                    f"({attempt_elapsed:.1f}s; see logs/{label}.log)",
                                    flush=True,
                                )
                            entry = {
                                "index": index,
                                "label": label,
                                "status": "failed",
                                "returncode": exc.returncode,
                                "elapsed_seconds": round(total_elapsed, 3),
                                "attempt_elapsed_seconds": round(attempt_elapsed, 3),
                                "cache_attempts": attempt,
                                "cache_retries": attempt - 1,
                                "log": f"logs/{label}.log",
                            }
                            if contaminated_attempts:
                                entry["cache_contaminated_attempts"] = (
                                    contaminated_attempts
                                )
                            try:
                                failed_manifest = json.loads(
                                    (run_dir / "manifest.json").read_text()
                                )
                                entry["error"] = failed_manifest.get("error")
                                entry["snapshot"] = dataset_snapshot(failed_manifest)
                                entry["snapshot_pin"] = failed_manifest.get("snapshot_pin")
                            except (OSError, ValueError):
                                pass
                            return entry
                    attempt_elapsed = time.monotonic() - attempt_started
                    manifest = json.loads((run_dir / "manifest.json").read_text())
                    run_snapshot = dataset_snapshot(manifest)
                    fairness = manifest.get("upstream_cache_fairness", {})
                    contamination = int(fairness.get("contaminated_rows", 0) or 0)
                    unaccounted = int(fairness.get("unaccounted_rows", 0) or 0)
                    cache_unclean = bool(
                        enforce_clean_cache and (contamination or unaccounted)
                    )
                    if cache_unclean:
                        archive = (
                            out
                            / "attempts"
                            / "cache-contaminated"
                            / f"{label}-attempt{attempt}"
                        )
                        archive.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(run_dir), str(archive))
                        contaminated_attempts.append(
                            {
                                "label": label,
                                "attempt": attempt,
                                "archive": str(archive.relative_to(out)),
                                "elapsed_seconds": round(attempt_elapsed, 3),
                                "upstream_cache_fairness": fairness,
                            }
                        )
                        with print_lock:
                            action = (
                                "retrying with warmed shared cache"
                                if attempt < max_attempts
                                else "retries exhausted"
                            )
                            print(
                                f"[{index}/{len(jobs)}] {label} attempt {attempt} "
                                f"upstream-cache contaminated "
                                f"(rows={contamination}, unaccounted={unaccounted}, "
                                f"misses={fairness.get('upstream_cache_misses_total', 0)}, "
                                f"waits={fairness.get('upstream_cache_waits_total', 0)}, "
                                f"bytes={fairness.get('upstream_bytes_total', 0)}); {action}",
                                flush=True,
                            )
                        if attempt < max_attempts:
                            continue
                        total_elapsed = time.monotonic() - job_started
                        return {
                            "index": index,
                            "label": label,
                            "status": "failed",
                            "returncode": None,
                            "error": (
                                "upstream cache contamination persisted after "
                                f"{attempt} attempts"
                            ),
                            "elapsed_seconds": round(total_elapsed, 3),
                            "cache_attempts": attempt,
                            "cache_retries": attempt - 1,
                            "cache_contaminated_attempts": contaminated_attempts,
                            "upstream_cache_fairness": fairness,
                            "log": f"logs/{label}.log",
                        }
                    total_elapsed = time.monotonic() - job_started
                    trial_rows = load_trial_rows(
                        run_dir, label, manifest, workload, operation
                    )
                    summary_rows = []
                    summary_path = run_dir / "summary.csv"
                    if summary_path.is_file():
                        with summary_path.open(newline="") as handle:
                            for row in csv.DictReader(handle):
                                summary_rows.append(
                                    {
                                        "run_label": label,
                                        "reader_requested": reader,
                                        "cache_profile_requested": cache_name,
                                        "transport_requested": transport,
                                        "run_snapshot_etag": run_snapshot["etag"],
                                        "run_snapshot_size": run_snapshot["size"],
                                        "run_snapshot_last_modified": run_snapshot[
                                            "last_modified"
                                        ],
                                        **row,
                                    }
                                )
                    with print_lock:
                        print(
                            f"[{index}/{len(jobs)}] {label} complete "
                            f"({total_elapsed:.1f}s; attempt {attempt}; elapsed "
                            f"{time.monotonic() - started_all:.1f}s)",
                            flush=True,
                        )
                    return {
                        "index": index,
                        "label": label,
                        "status": "complete",
                        "elapsed_seconds": round(total_elapsed, 3),
                        "attempt_elapsed_seconds": round(attempt_elapsed, 3),
                        "cache_attempts": attempt,
                        "cache_retries": attempt - 1,
                        "cache_contaminated_attempts": contaminated_attempts,
                        "upstream_cache_fairness": fairness,
                        "log": f"logs/{label}.log",
                        "snapshot": run_snapshot,
                        "snapshot_pin": manifest.get("snapshot_pin"),
                        "trial_rows": trial_rows,
                        "summary_rows": summary_rows,
                    }
            finally:
                slots.put(cpus)

        results = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
            future_map = {
                executor.submit(run_job, index, job): (index, job)
                for index, job in indexed_jobs
            }
            for future in concurrent.futures.as_completed(future_map):
                try:
                    results.append(future.result())
                except Exception as exc:  # keep the remaining jobs running
                    index, job = future_map[future]
                    label = f"{index:03d}-" + "-".join(job)
                    with print_lock:
                        print(
                            f"[{index}/{total_jobs}] {label} FAILED orchestration: {exc}",
                            flush=True,
                        )
                    results.append(
                        {
                            "index": index,
                            "label": label,
                            "status": "failed",
                            "error": str(exc),
                        }
                    )
        results.sort(key=lambda item: item["index"])
        combined = []
        failures = []
        run_trials = []
        pin_mismatches = []
        remote_source = source_kind(args.url)[0] == "remote"
        cache_contaminated_attempts = []
        for result in results:
            entry = {key: value for key, value in result.items() if key != "index"}
            for key in ("trial_rows", "summary_rows"):
                entry.pop(key, None)
            plan["runs"].append(entry)
            cache_contaminated_attempts.extend(
                result.get("cache_contaminated_attempts", [])
            )
            if result["status"] != "complete":
                failures.append(
                    {
                        "label": result["label"],
                        "returncode": result.get("returncode"),
                        "error": result.get("error"),
                    }
                )
                continue
            if pinned_validators is not None:
                pinned_ok = result.get("snapshot_pin") == pinned_validators
                if remote_source:
                    pinned_ok = pinned_ok and snapshot_validators(
                        result.get("snapshot", {})
                    ) == pinned_validators
                if not pinned_ok:
                    pin_mismatches.append(result["label"])
            run_trials.extend(result.get("trial_rows", []))
            combined.extend(result.get("summary_rows", []))
        (
            validation_rows,
            validation_mismatches,
            snapshot_mismatches,
            upstream_cache_mismatches,
        ) = build_validation(
            run_trials, enforce_upstream_cache=enforce_clean_cache
        )
        unclean_cache_comparisons = sum(
            1 for row in validation_rows if not row["upstream_cache_match"]
        )
        with (out / "matrix-validation.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=VALIDATION_FIELDS)
            writer.writeheader()
            writer.writerows(validation_rows)
        if combined:
            fields = list(combined[0])
            for row in combined[1:]:
                for key in row:
                    if key not in fields:
                        fields.append(key)
            with (out / "matrix-summary.csv").open("w", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                writer.writerows(combined)
        plan["completed_utc"] = dt.datetime.now(dt.UTC).isoformat()
        plan["elapsed_seconds"] = round(time.monotonic() - started_all, 3)
        plan["failures"] = failures
        plan["cache_contaminated_attempts"] = cache_contaminated_attempts
        plan["validation"] = {
            "comparisons": len(validation_rows),
            "matches": sum(1 for row in validation_rows if row["status"] == "match"),
            "mismatches": len(validation_mismatches),
            "snapshot_mismatches": len(snapshot_mismatches),
            "upstream_cache_mismatches": len(upstream_cache_mismatches),
            "unclean_upstream_cache_comparisons": unclean_cache_comparisons,
            "upstream_cache_enforcement": (
                "enforced" if enforce_clean_cache else "not_enforced"
            ),
            "pin_mismatches": pin_mismatches,
            "pinned_snapshot": pinned_validators,
            "status": "passed"
            if not validation_mismatches
            and not snapshot_mismatches
            and not upstream_cache_mismatches
            and not pin_mismatches
            else "failed",
            "report": "matrix-validation.csv",
        }
        plan["summary_rows"] = len(combined)
        (out / "matrix-report.json").write_text(json.dumps(plan, indent=2) + "\n")
        succeeded = (
            not failures
            and not validation_mismatches
            and not snapshot_mismatches
            and not upstream_cache_mismatches
            and not pin_mismatches
        )
        snapshot_line = (
            f"- Pinned snapshot: ETag `{pinned_validators['etag']}`, "
            f"size `{pinned_validators['size']}`, Last-Modified "
            f"`{pinned_validators['last_modified']}`"
            if pinned_validators is not None
            else "- Pinned snapshot: not probed"
        )
        lines = [
            "# OSM controlled matrix",
            "",
            f"Status: **{'complete' if succeeded else 'failed'}**",
            "",
            snapshot_line,
            f"- Per-run cumulative transfer budget: `{max_transfer_bytes}` bytes",
            f"- Readers: `{', '.join(readers)}`",
            f"- Cache profiles: `{', '.join(cache_profiles)}`",
            f"- Transports (Parquetry only): `{', '.join(transports)}`",
            f"- Workloads: `{', '.join(workloads)}`",
            f"- Operations: `{', '.join(operations)}`",
            f"- Controlled server: `{args.controlled_server}` "
            f"({args.server_latency_ms} ms, {args.server_mbps} Mbps)",
            f"- Repeats/warmups: {args.repeats}/{args.warmups}",
            f"- Concurrent jobs: {workers} (independent server/reader per job; "
            f"disjoint CPU affinity sets: `{cpu_groups}`)",
            f"- Shared upstream cache: `{plan['shared_upstream_cache'].get('effective_bytes', 0)}` "
            f"bytes at `{plan['shared_upstream_cache'].get('directory')}`",
            f"- Upstream-cache clean-row fairness: "
            f"`{'enforced' if enforce_clean_cache else 'not_enforced'}` "
            f"(max warm retries `{args.cache_retries}`; "
            f"archived contaminated attempts: `{len(cache_contaminated_attempts)}`)",
            "",
            "Cold first-pass (repeat 0) means fresh reader/engine caches; when clean-row",
            "fairness is enforced, every included measured row observed a warm shared",
            "upstream cache with zero origin fetches or coalesced origin waits.",
            "Contaminated attempts are discarded under `attempts/cache-contaminated/`.",
            "Warm repeats are reported separately in each run's `summary.csv`/`windows.csv`.",
            "Controlled-server totals are authoritative for request/byte accounting.",
            "Historical runs are kept in separate directories.",
            "",
            f"Run failures: {len(failures)}",
            f"Cache-warm retries archived: {len(cache_contaminated_attempts)}",
            f"Cross-run validation comparisons: {len(validation_rows)} "
            f"(content mismatches: {len(validation_mismatches)}, snapshot mismatches: "
            f"{len(snapshot_mismatches)}, upstream-cache mismatches: "
            f"{len(upstream_cache_mismatches)}, pin mismatches: {len(pin_mismatches)}; "
            f"unclean upstream-cache pairs observed: {unclean_cache_comparisons}; "
            "see `matrix-validation.csv`)",
            "",
        ]
        (out / "README.md").write_text("\n".join(lines))
        if (
            not enforce_clean_cache
            and unclean_cache_comparisons
        ):
            lines.append(
                "- Limitation: upstream-cache clean-row enforcement was disabled; "
                "origin-fetch conditions may differ across runs."
            )
            (out / "README.md").write_text("\n".join(lines))
        if (
            failures
            or validation_mismatches
            or snapshot_mismatches
            or upstream_cache_mismatches
            or pin_mismatches
        ):
            raise SystemExit(
                f"matrix failures={failures} validation_mismatches={len(validation_mismatches)} "
                f"snapshot_mismatches={len(snapshot_mismatches)} "
                f"upstream_cache_mismatches={len(upstream_cache_mismatches)} "
                f"pin_mismatches={pin_mismatches}"
            )
    finally:
        if cache_temporary and cache_dir is not None:
            shutil.rmtree(cache_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
