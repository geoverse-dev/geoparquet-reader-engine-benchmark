#!/usr/bin/env python3
"""Safe OSM benchmark orchestrator. Remote work occurs only for explicit run modes."""

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from python.osm_http import RangeClient
from python.osm_transport import resolve_transport_profile

DEFAULT_URL = "https://download.openplanetdata.com/osm/planet/geoparquet/v1/planet-latest.osm.parquet"
EXPENSIVE = {"spatial", "concurrent", "versions", "memory"}
WORKLOADS = {
    "smoke": "workload-smoke.csv",
    "quick": "workload-spatial.csv",
    "spatial": "workload-spatial.csv",
    "thematic": "workload-thematic.csv",
    "cache": "workload-jumps.csv",
    "memory": "workload-jumps.csv",
}
SUPPORTED = {"duckdb", "duckdb-arrow", "parquetry", "parquet-java"}
KNOWN = SUPPORTED
TRIAL_FIELDS = [
    "query",
    "repetition",
    "operation",
    "theme",
    "minx",
    "miny",
    "maxx",
    "maxy",
    "rows",
    "id_hash",
    "content_hash",
    "read_materialize_ms",
    "validation_ms",
    "total_ms",
    "physical_projection",
    "predicate",
    "http_requests",
    "network_bytes_transferred",
    "cache_hits",
    "cache_misses",
    "cache_bypass_calls",
    "cache_bypass_bytes",
    "transport_profile",
    "transport_coalesce_gap_bytes",
    "transport_coalesce_max_bytes",
    "transport_parallelism",
    "single_range_calls",
    "batch_range_calls",
    "logical_range_requests",
    "requested_bytes",
    "coalesced_requests",
    "overfetch_bytes",
]


def positive(name, value, allow_zero=False):
    number = int(value)
    minimum = 0 if allow_zero else 1
    if number < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return number


def repo_state():
    sha = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
    ).strip()
    dirty = bool(
        subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=ROOT, text=True
        ).strip()
    )
    return sha, dirty


def new_run_dir(value, mode):
    if value:
        destination = Path(value)
    else:
        destination = (
            ROOT
            / "results"
            / "osm"
            / (dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ") + "-" + mode)
        )
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError(f"refusing to overwrite non-empty RUN_DIR: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    (destination / "logs").mkdir()
    return destination


def java_binary(home_variable, fallback):
    configured = os.environ.get(home_variable)
    if configured:
        return str(Path(configured) / "bin" / "java")
    if fallback.exists():
        return str(fallback)
    return "java"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=[*WORKLOADS, "concurrent", "versions"])
    parser.add_argument("--url", default=os.environ.get("URL", DEFAULT_URL))
    parser.add_argument(
        "--readers", default=os.environ.get("READERS", "duckdb,duckdb-arrow")
    )
    parser.add_argument("--workload", default=os.environ.get("WORKLOAD"))
    parser.add_argument("--operation", default=os.environ.get("OPERATIONS", "ids"))
    parser.add_argument("--repeats", default=os.environ.get("REPEATS", "1"))
    parser.add_argument("--warmups", default=os.environ.get("WARMUPS", "0"))
    parser.add_argument("--threads", default=os.environ.get("THREADS", "4"))
    parser.add_argument("--memory", default=os.environ.get("MEMORY", "4GB"))
    parser.add_argument(
        "--max-transfer-gib", default=os.environ.get("MAX_TRANSFER_GIB", "2")
    )
    parser.add_argument("--timeout", default=os.environ.get("QUERY_TIMEOUT", "60"))
    parser.add_argument("--run-dir", default=os.environ.get("RUN_DIR"))
    args = parser.parse_args()
    repeats = positive("REPEATS", args.repeats)
    warmups = positive("WARMUPS", args.warmups, True)
    threads = positive("THREADS", args.threads)
    budget = int(float(args.max_transfer_gib) * (1 << 30))
    cache_bytes = positive("CACHE_BYTES", os.environ.get("CACHE_BYTES", str(2 << 30)))
    cache_max_read_bytes = positive(
        "CACHE_MAX_READ_BYTES", os.environ.get("CACHE_MAX_READ_BYTES", str(512 << 20))
    )
    transport_profile = resolve_transport_profile(
        os.environ.get("OSM_TRANSPORT", "single-sequential"),
        gap_bytes=(
            int(os.environ["COALESCE_GAP_BYTES"])
            if os.environ.get("COALESCE_GAP_BYTES")
            else None
        ),
        max_bytes=(
            int(os.environ["COALESCE_MAX_BYTES"])
            if os.environ.get("COALESCE_MAX_BYTES")
            else None
        ),
        parallelism=(
            int(os.environ["TRANSPORT_PARALLELISM"])
            if os.environ.get("TRANSPORT_PARALLELISM")
            else None
        ),
    )
    timeout = float(args.timeout)
    readers = [item.strip() for item in args.readers.split(",") if item.strip()]
    unknown = set(readers) - KNOWN
    if unknown:
        raise ValueError(f"unknown readers: {sorted(unknown)}")
    if args.mode in {"concurrent", "memory"}:
        raise RuntimeError(
            f"{args.mode} orchestration is not implemented; refusing to emit sequential results under that label"
        )
    if args.mode in EXPENSIVE and os.environ.get("ALLOW_LARGE_RUN") != "1":
        raise RuntimeError(f"{args.mode} requires ALLOW_LARGE_RUN=1")
    workload = (
        Path(args.workload)
        if args.workload
        else ROOT / "config" / "osm" / WORKLOADS.get(args.mode, "workload-smoke.csv")
    )
    destination = new_run_dir(args.run_dir, args.mode)
    sha, dirty = repo_state()
    workload_hash = hashlib.sha256(workload.read_bytes()).hexdigest()
    plan = {
        "mode": args.mode,
        "url": args.url,
        "readers": readers,
        "workload": str(workload),
        "workload_sha256": workload_hash,
        "operation": args.operation,
        "repeats": repeats,
        "warmups": warmups,
        "threads": threads,
        "memory": args.memory,
        "max_transfer_bytes": budget,
        "cache_mode": os.environ.get("CACHE_MODE", "on"),
        "cache_profile": os.environ.get("CACHE_MODE", "on"),
        "cache_bytes": cache_bytes,
        "cache_max_read_bytes": cache_max_read_bytes,
        "transport_profile": transport_profile.name,
        "transport_coalesce": transport_profile.coalesce,
        "transport_coalesce_gap_bytes": transport_profile.gap_bytes,
        "transport_coalesce_max_bytes": transport_profile.max_bytes,
        "transport_parallelism": transport_profile.parallelism,
        "query_timeout_seconds": timeout,
        "run_dir": str(destination),
    }
    print(json.dumps(plan, indent=2))
    (destination / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
    snapshot = RangeClient(
        args.url, budget_bytes=min(budget, 1 << 20), timeout=timeout
    ).probe()
    manifest = {
        "status": "running",
        "started_utc": dt.datetime.now(dt.UTC).isoformat(),
        "dataset": snapshot.__dict__,
        "snapshot_assurance": "strong_etag_if_match_probe"
        if snapshot.etag and not snapshot.etag.startswith("W/")
        else "validator_probe_only",
        "repo_sha": sha,
        "repo_dirty": dirty,
        "python": sys.version,
        "os": platform.platform(),
        "plan": plan,
        "limitations": [
            "DuckDB native HTTP traffic is not hard-metered; budget is preflight/timeout only"
        ],
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    try:
        outputs = []
        for reader in readers:
            output = destination / f"trials-{reader}.csv"
            if reader.startswith("duckdb"):
                command = [
                    sys.executable,
                    str(ROOT / "python/osm_duckdb_bench.py"),
                    "--url",
                    args.url,
                    "--workload",
                    str(workload),
                    "--operation",
                    args.operation,
                    "--repeats",
                    str(repeats),
                    "--warmups",
                    str(warmups),
                    "--threads",
                    str(threads),
                    "--memory",
                    args.memory,
                    "--output",
                    str(output),
                ]
                if reader == "duckdb-arrow":
                    command.append("--arrow")
                stdout = None
            elif reader == "parquetry":
                classpath = f"java/target/classes:{(ROOT / 'java/target/classpath.txt').read_text().strip()}"
                parquetry_java = os.environ.get("PARQUETRY_JAVA_BIN") or java_binary(
                    "JAVA25_HOME",
                    Path.home() / ".sdkman/candidates/java/25.0.2-tem/bin/java",
                )
                command = [
                    parquetry_java,
                    f"-Xmx{os.environ.get('JVM_HEAP', '4g')}",
                    "--enable-preview",
                    "--enable-native-access=ALL-UNNAMED",
                    "-cp",
                    classpath,
                    "dev.geoverse.bench.OsmParquetryBench",
                    args.url,
                    str(workload),
                    args.operation,
                    str(repeats),
                    str(warmups),
                    os.environ.get("CACHE_MODE", "on"),
                    str(budget),
                    str(cache_bytes),
                    str(cache_max_read_bytes),
                    transport_profile.name,
                    str(transport_profile.gap_bytes),
                    str(transport_profile.max_bytes),
                    str(transport_profile.parallelism),
                ]
                stdout = output.open("w", newline="")
                csv.writer(stdout).writerow(TRIAL_FIELDS)
                stdout.flush()
            else:
                classpath = f"java-parquet/target/classes:{(ROOT / 'java-parquet/target/classpath.txt').read_text().strip()}"
                parquet_java = os.environ.get("PARQUET_JAVA_BIN") or java_binary(
                    "JAVA17_HOME", Path("/usr/lib/jvm/java-17-openjdk-amd64/bin/java")
                )
                command = [
                    parquet_java,
                    "-cp",
                    classpath,
                    "dev.geoverse.bench.OsmParquetJavaBench",
                    args.url,
                    str(workload),
                    args.operation,
                    str(repeats),
                    str(warmups),
                ]
                command.append(str(budget))
                stdout = output.open("w", newline="")
                csv.writer(stdout).writerow(TRIAL_FIELDS)
                stdout.flush()
            with workload.open() as workload_handle:
                query_count = sum(1 for _ in csv.DictReader(workload_handle))
            try:
                subprocess.run(
                    command,
                    cwd=ROOT,
                    check=True,
                    stdout=stdout,
                    timeout=timeout * (repeats + warmups) * max(1, query_count),
                )
            finally:
                if stdout is not None:
                    stdout.close()
            outputs.append(output)
        with (destination / "trials.csv").open("w", newline="") as target:
            writer = None
            for reader, output in zip(readers, outputs):
                with output.open(newline="") as source:
                    rows = list(csv.DictReader(source))
                for row in rows:
                    version = (
                        __import__("duckdb").__version__
                        if reader.startswith("duckdb")
                        else subprocess.check_output(
                            ["git", "-C", "vendor/parquetry", "rev-parse", "HEAD"],
                            text=True,
                        ).strip()
                        if reader == "parquetry"
                        else "1.17.0"
                    )
                    transport = (
                        "duckdb_httpfs"
                        if reader.startswith("duckdb")
                        else "tileverse_custom_http_range"
                        if reader == "parquetry"
                        else "parquet_java_custom_http_range"
                    )
                    row = {
                        "reader": reader,
                        "reader_version": version,
                        "transport": transport,
                        **{field: row.get(field, "") for field in TRIAL_FIELDS},
                    }
                    if writer is None:
                        writer = csv.DictWriter(target, fieldnames=row.keys())
                        writer.writeheader()
                    writer.writerow(row)
        validate_outputs(destination / "trials.csv", destination / "validation.csv")
        RangeClient(args.url, budget_bytes=1 << 20, timeout=timeout).probe()
        manifest["status"] = "complete"
    except Exception as exc:
        manifest["status"] = "failed"
        manifest["error"] = str(exc)
        raise
    finally:
        manifest["ended_utc"] = dt.datetime.now(dt.UTC).isoformat()
        (destination / "manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n"
        )


def validate_outputs(trials_path, validation_path):
    with trials_path.open(newline="") as source:
        rows = list(csv.DictReader(source))
    groups = {}
    for row in rows:
        groups.setdefault(
            (row["query"], row["repetition"], row["operation"]), []
        ).append(row)
    fields = [
        "query",
        "repetition",
        "operation",
        "reference_reader",
        "reader",
        "rows_match",
        "id_hash_match",
        "content_hash_match",
        "status",
    ]
    failures = []
    with validation_path.open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fields)
        writer.writeheader()
        for key, values in groups.items():
            reference = values[0]
            for value in values[1:]:
                checks = (
                    value["rows"] == reference["rows"],
                    value["id_hash"] == reference["id_hash"],
                    value["content_hash"] == reference["content_hash"],
                )
                status = "match" if all(checks) else "mismatch"
                writer.writerow(
                    dict(
                        zip(
                            fields,
                            [
                                *key,
                                reference["reader"],
                                value["reader"],
                                *checks,
                                status,
                            ],
                        )
                    )
                )
                if status != "match":
                    failures.append((key, reference["reader"], value["reader"]))
    if failures:
        raise RuntimeError(f"cross-reader validation failed: {failures[:5]}")


if __name__ == "__main__":
    main()
