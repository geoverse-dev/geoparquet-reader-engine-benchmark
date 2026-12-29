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
from python.osm_controlled_server import (
    UPSTREAM_CACHE_BLOCK_BYTES,
    UPSTREAM_CACHE_SMALL_MAX_BYTES,
    ControlledRangeServer,
    server_stats,
)
from python.osm_http import RangeClient, RangeError
from python.osm_profiles import cache_profile_metadata, resolve_cache_profile
from python.osm_snapshot import (
    local_snapshot as local_source_snapshot,
    source_kind,
    snapshot_matches,
    snapshot_validators,
)
from python.osm_transport import resolve_transport_profile

DEFAULT_URL = "https://download.openplanetdata.com/osm/planet/geoparquet/v1/planet-latest.osm.parquet"
EXPENSIVE = {"spatial", "concurrent", "versions", "memory"}
WORKLOADS = {
    "smoke": "workload-smoke.csv",
    "quick": "workload-spatial.csv",
    "spatial": "workload-spatial.csv",
    "thematic": "workload-thematic.csv",
    "cache": "workload-cache-probe.csv",
    "jumps": "workload-jumps.csv",
    "cache-probe": "workload-cache-probe.csv",
    "tiles-500": "workload-tiles-500.csv",
    "tiles-250": "workload-tiles-250.csv",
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
    "server_http_requests",
    "server_requested_bytes",
    "server_transferred_bytes",
    "server_upstream_requests",
    "server_upstream_bytes",
    "server_upstream_cache_hits",
    "server_upstream_cache_misses",
    "server_upstream_cache_waits",
    "cache_profile",
    "configuration_arm",
    "cache_mode",
    "transport_requested",
    "transport_effective",
    "worker_threads",
    "memory_limit",
    "run_warmups",
    "run_repeats",
    "lifecycle",
]
TRANSPORT_EFFECTIVE = {
    "duckdb": "duckdb-httpfs-native",
    "duckdb-arrow": "duckdb-httpfs-native",
    "parquetry": None,
    "parquet-java": "parquet-java-single-range",
}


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


def reader_version(reader):
    if reader.startswith("duckdb"):
        return __import__("duckdb").__version__
    if reader == "parquetry":
        configured = os.environ.get("PARQUETRY_VERSION_LABEL")
        if configured:
            return configured
        return subprocess.check_output(
            ["git", "-C", "vendor/parquetry", "rev-parse", "HEAD"], text=True
        ).strip()
    return os.environ.get("PARQUET_JAVA_VERSION", "1.17.0")


def parse_cache_profile(args):
    value = args.cache_profile or os.environ.get("OSM_CACHE_PROFILE")
    if not value:
        legacy = os.environ.get("CACHE_MODE")
        if legacy:
            mapping = {"off": "cache-off", "on": "cache-on"}
            if legacy not in mapping:
                raise ValueError(f"invalid CACHE_MODE: {legacy}")
            value = mapping[legacy]
        else:
            value = "native-default"
    return resolve_cache_profile(value)


def metered_reader_rows(rows, reader, cache_profile, transport_profile, args):
    processor = []
    for raw in rows:
        row = {field: raw.get(field) or "" for field in TRIAL_FIELDS}
        if reader.startswith("duckdb"):
            requests = row.get("server_http_requests", "")
            transferred = row.get("server_transferred_bytes", "")
            requested = row.get("server_requested_bytes", "")
            if requests not in ("", None):
                row["http_requests"] = requests
                row["network_bytes_transferred"] = transferred
                row["requested_bytes"] = requested
                try:
                    overfetch = int(requested) - int(transferred)
                except (TypeError, ValueError):
                    overfetch = 0
                row["overfetch_bytes"] = max(0, overfetch)
        row["transport_profile"] = (
            row.get("transport_profile")
            or TRANSPORT_EFFECTIVE[reader]
            or transport_profile.name
        )
        row["cache_profile"] = cache_profile.name
        row["configuration_arm"] = cache_profile.configuration_arm
        row["cache_mode"] = cache_profile.parquetry_cache_mode
        row["transport_requested"] = (
            transport_profile.name if reader == "parquetry" else TRANSPORT_EFFECTIVE[reader]
        )
        row["transport_effective"] = (
            transport_profile.name if reader == "parquetry" else TRANSPORT_EFFECTIVE[reader]
        )
        row["worker_threads"] = args.threads
        row["memory_limit"] = args.memory
        row["run_warmups"] = args.warmups
        row["run_repeats"] = args.repeats
        row["lifecycle"] = "persistent_engine_session_per_reader_run"
        processor.append(row)
    return processor


UPSTREAM_ACCOUNTING_FIELDS = (
    "server_upstream_requests",
    "server_upstream_bytes",
    "server_upstream_cache_hits",
    "server_upstream_cache_misses",
    "server_upstream_cache_waits",
)


def upstream_cache_summary(trials_path, server, server_mode):
    """Summarize per-phase upstream-origin cache cleanliness from trials.csv."""
    with Path(trials_path).open(newline="") as handle:
        rows = list(csv.DictReader(handle))
    unaccounted = 0
    contaminated = 0
    contaminated_cold = 0
    totals = {field: 0 for field in UPSTREAM_ACCOUNTING_FIELDS}
    for row in rows:
        values = {}
        missing = False
        for field in UPSTREAM_ACCOUNTING_FIELDS:
            raw = row.get(field)
            if raw in (None, ""):
                missing = True
                continue
            try:
                values[field] = int(float(raw))
            except (TypeError, ValueError):
                missing = True
        if server is not None and missing:
            unaccounted += 1
        for field, value in values.items():
            totals[field] += value
        if values.get("server_upstream_bytes", 0) > 0 or values.get(
            "server_upstream_requests", 0
        ) > 0 or values.get("server_upstream_cache_misses", 0) > 0 or values.get(
            "server_upstream_cache_waits", 0
        ) > 0:
            contaminated += 1
            try:
                warmups = int(row.get("run_warmups") or 0)
                repetition = int(row.get("repetition") or 0)
            except (TypeError, ValueError):
                warmups, repetition = 0, 0
            if repetition == 0 and warmups == 0:
                contaminated_cold += 1
    if server is None:
        control = "not-applicable"
    elif server_mode == "proxy":
        control = "enabled" if server.upstream_cache_enabled else "disabled"
    else:
        control = "not-applicable"
    return {
        "control": control,
        "measured_rows": len(rows),
        "unaccounted_rows": unaccounted,
        "contaminated_rows": contaminated,
        "contaminated_cold_first_pass_rows": contaminated_cold,
        "upstream_requests_total": totals["server_upstream_requests"],
        "upstream_bytes_total": totals["server_upstream_bytes"],
        "upstream_cache_hits_total": totals["server_upstream_cache_hits"],
        "upstream_cache_misses_total": totals["server_upstream_cache_misses"],
        "upstream_cache_waits_total": totals["server_upstream_cache_waits"],
        "clean": unaccounted == 0 and contaminated == 0,
    }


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
    parser.add_argument("--timeout", default=os.environ.get("QUERY_TIMEOUT", "1800"))
    parser.add_argument("--run-dir", default=os.environ.get("RUN_DIR"))
    parser.add_argument(
        "--pinned-snapshot",
        default=None,
        help="JSON snapshot file that the source must match before execution",
    )
    parser.add_argument("--cache-profile", default=None)
    parser.add_argument(
        "--transport", default=os.environ.get("OSM_TRANSPORT", "single-sequential")
    )
    parser.add_argument(
        "--controlled-server",
        choices=("auto", "proxy", "local", "off"),
        default=os.environ.get("OSM_CONTROLLED_SERVER", "auto"),
    )
    parser.add_argument(
        "--server-latency-ms",
        type=float,
        default=float(os.environ.get("SERVER_LATENCY_MS", "0")),
    )
    parser.add_argument(
        "--server-mbps",
        type=float,
        default=float(os.environ.get("SERVER_MBPS", "0")),
    )
    args = parser.parse_args()
    if args.server_latency_ms < 0 or args.server_mbps < 0:
        parser.error("server latency/mbps must be >= 0")
    repeats = positive("REPEATS", args.repeats)
    warmups = positive("WARMUPS", args.warmups, True)
    threads = positive("THREADS", args.threads)
    budget = int(float(args.max_transfer_gib) * (1 << 30))
    if budget <= 0:
        raise ValueError("--max-transfer-gib must be > 0")
    cache_bytes = positive("CACHE_BYTES", os.environ.get("CACHE_BYTES", str(2 << 30)))
    cache_max_read_bytes = positive(
        "CACHE_MAX_READ_BYTES", os.environ.get("CACHE_MAX_READ_BYTES", str(512 << 20))
    )
    transport_profile = resolve_transport_profile(
        args.transport,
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
    cache_profile = parse_cache_profile(args)
    upstream_cache_dir = (
        Path(os.environ["OSM_UPSTREAM_CACHE_DIR"])
        if os.environ.get("OSM_UPSTREAM_CACHE_DIR")
        else None
    )
    default_upstream_cache = str((32 << 30) if upstream_cache_dir else (2 << 30))
    upstream_cache_bytes = positive(
        "OSM_UPSTREAM_CACHE_BYTES",
        os.environ.get("OSM_UPSTREAM_CACHE_BYTES", default_upstream_cache),
        allow_zero=True,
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
    kind, local_path = source_kind(args.url)
    if kind == "local" and not local_path.is_file():
        raise FileNotFoundError(f"local dataset not found: {local_path}")
    server_mode = args.controlled_server
    if server_mode == "auto":
        server_mode = "proxy" if kind == "remote" else "local"
    if server_mode == "proxy" and kind != "remote":
        parser.error("controlled-server=proxy requires an http(s) URL")
    if server_mode == "local" and kind != "local":
        parser.error("controlled-server=local requires a local file path or file:// URL")
    workload = (
        Path(args.workload)
        if args.workload
        else ROOT / "config" / "osm" / WORKLOADS.get(args.mode, "workload-smoke.csv")
    )
    destination = new_run_dir(args.run_dir, args.mode)
    sha, dirty = repo_state()
    workload_hash = hashlib.sha256(workload.read_bytes()).hexdigest()
    server = None
    try:
        if server_mode == "local":
            server = ControlledRangeServer(
                root=local_path.parent,
                latency_ms=args.server_latency_ms,
                mbps=args.server_mbps,
                timeout=timeout,
                max_transfer_bytes=budget,
            ).start()
            engine_url = server.url(local_path.name)
        elif server_mode == "proxy":
            server = ControlledRangeServer(
                upstream_url=args.url,
                latency_ms=args.server_latency_ms,
                mbps=args.server_mbps,
                timeout=timeout,
                upstream_cache_bytes=upstream_cache_bytes,
                upstream_cache_dir=upstream_cache_dir,
                max_transfer_bytes=budget,
            ).start()
            engine_url = server.url("source.parquet")
        elif kind == "remote":
            engine_url = args.url
        else:
            engine_url = str(local_path)
        if kind == "remote":
            snapshot = RangeClient(
                args.url, budget_bytes=min(budget, 1 << 20), timeout=timeout
            ).probe()
        elif server is not None:
            snapshot = RangeClient(
                engine_url, budget_bytes=min(budget, 1 << 20), timeout=timeout
            ).probe()
        else:
            stat = local_path.stat()
            snapshot = __import__("python.osm_http", fromlist=["Snapshot"]).Snapshot(
                str(local_path),
                str(local_path),
                stat.st_size,
                None,
                dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC).isoformat(),
            )
        if server is not None:
            server.reset()
        dataset = dict(snapshot.__dict__)
        dataset.update(
            {
                "source_url": args.url if kind == "remote" else str(local_path),
                "source_kind": kind,
                "engine_url": engine_url,
                "served_via": f"controlled-{server_mode}"
                if server is not None
                else "direct",
            }
        )
        pinned_snapshot = None
        if args.pinned_snapshot:
            pinned_snapshot = json.loads(
                Path(args.pinned_snapshot).read_text(encoding="utf-8")
            )
            observed_pin = (
                snapshot
                if kind == "remote"
                else local_source_snapshot(local_path)
            )
            if not snapshot_matches(observed_pin, pinned_snapshot):
                raise RangeError(
                    "dataset snapshot does not match pinned snapshot: "
                    f"expected {snapshot_validators(pinned_snapshot)}, "
                    f"observed {snapshot_validators(observed_pin)}"
                )
        plan = {
            "mode": args.mode,
            "url": args.url,
            "source_kind": kind,
            "engine_url": engine_url,
            "readers": readers,
            "workload": str(workload),
            "workload_sha256": workload_hash,
            "operation": args.operation,
            "operation_contract": "osm-bbox-v1",
            "repeats": repeats,
            "warmups": warmups,
            "threads": threads,
            "memory": args.memory,
            "max_transfer_bytes": budget,
            "pinned_snapshot": snapshot_validators(pinned_snapshot)
            if pinned_snapshot is not None
            else None,
            "cache_profile": cache_profile.name,
            "cache_mode": cache_profile.parquetry_cache_mode,
            "configuration_arm": cache_profile.configuration_arm,
            "cache_settings": cache_profile_metadata(
                cache_profile,
                cache_bytes=cache_bytes,
                cache_max_read_bytes=cache_max_read_bytes,
            ),
            "cache_bytes": cache_bytes,
            "cache_max_read_bytes": cache_max_read_bytes,
            "transport_requested": (
                transport_profile.name
                if "parquetry" in readers
                else "not-applicable-engine-native"
            ),
            "transport_scope": "parquetry-only",
            "transport_profile": transport_profile.name,
            "transport_coalesce": transport_profile.coalesce,
            "transport_coalesce_gap_bytes": transport_profile.gap_bytes,
            "transport_coalesce_max_bytes": transport_profile.max_bytes,
            "transport_parallelism": transport_profile.parallelism,
            "query_timeout_seconds": timeout,
            "query_timeout_scope": "per_query",
            "run_dir": str(destination),
            "lifecycle": "persistent_engine_session_per_reader_run",
            "controlled_server": {
                "enabled": server is not None,
                "mode": server_mode,
                "url": engine_url,
                "control_url": server.control_url if server is not None else None,
                "latency_ms": args.server_latency_ms,
                "mbps": args.server_mbps,
                "upstream_cache": {
                    "enabled": bool(
                        server is not None and server.upstream_cache_enabled
                    ),
                    "mode": (
                        "disk"
                        if server is not None
                        and server.upstream_cache_enabled
                        and server.upstream_cache_dir is not None
                        else "memory"
                        if server is not None and server.upstream_cache_enabled
                        else "off"
                    ),
                    "capacity_bytes": (
                        server.upstream_cache_bytes if server is not None else 0
                    ),
                    "block_bytes": UPSTREAM_CACHE_BLOCK_BYTES,
                    "small_range_max_bytes": UPSTREAM_CACHE_SMALL_MAX_BYTES,
                    "directory": (
                        str(server.upstream_cache_dir)
                        if server is not None
                        and server.upstream_cache_enabled
                        and server.upstream_cache_dir is not None
                        else None
                    ),
                },
            },
        }
        print(json.dumps(plan, indent=2))
        (destination / "plan.json").write_text(json.dumps(plan, indent=2) + "\n")
        limitations = [
            "Cache-off/on and cold-first-pass/warm-repeat are distinct regimes and must not be mixed.",
            "Parquetry transport profiles apply only to the Parquetry adapter; DuckDB and parquet-java have fixed native HTTP transports recorded separately.",
            "Performance comparisons distinguish reader engine from cache/transport configuration.",
        ]
        if server is None:
            limitations.append(
                "Controlled metering server disabled: DuckDB native HTTP traffic and remote bytes are not hard-metered, and direct remote DuckDB does not enforce MAX_TRANSFER_GIB; Java adapters enforce the cumulative budget themselves."
            )
        else:
            limitations.append(
                "All readers were served through the same controlled localhost HTTP Range server; latency/throughput limits are synthetic controls, not public-Internet claims."
            )
            limitations.append(
                "Server metering is authoritative in server-metering.csv; per-trial engine counters may exclude dataset-open/footer reads outside the measured query loop."
            )
            limitations.append(
                "MAX_TRANSFER_GIB is enforced cumulatively per reader run by both Java adapters and the controlled server, including setup/footer traffic."
            )
        manifest = {
            "status": "running",
            "started_utc": dt.datetime.now(dt.UTC).isoformat(),
            "dataset": dataset,
            "snapshot_assurance": "strong_etag_if_match_probe"
            if snapshot.etag and not snapshot.etag.startswith("W/")
            else "validator_probe_only",
            "snapshot_pin": snapshot_validators(pinned_snapshot)
            if pinned_snapshot is not None
            else None,
            "repo_sha": sha,
            "repo_dirty": dirty,
            "python": sys.version,
            "os": platform.platform(),
            "plan": plan,
            "reader_configurations": {
                reader: {
                    "reader_version": reader_version(reader),
                    "cache_profile": cache_profile.name,
                    "configuration_arm": cache_profile.configuration_arm,
                    "cache_mode": cache_profile.parquetry_cache_mode,
                    "transport_requested": transport_profile.name
                    if reader == "parquetry"
                    else TRANSPORT_EFFECTIVE[reader],
                    "transport_effective": transport_profile.name
                    if reader == "parquetry"
                    else TRANSPORT_EFFECTIVE[reader],
                    "threads": threads,
                    "memory": args.memory,
                    "warmups": warmups,
                    "repeats": repeats,
                    "lifecycle": "persistent_engine_session_per_reader_run",
                }
                for reader in readers
            },
            "limitations": limitations,
        }
        (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        outputs = []
        server_metering = []
        child_env = os.environ.copy()
        if server is not None:
            child_env["OSM_METERING_URL"] = server.control_url
        else:
            child_env.pop("OSM_METERING_URL", None)
        for reader in readers:
            output = destination / f"trials-{reader}.csv"
            mark = server.mark() if server is not None else None
            if reader.startswith("duckdb"):
                command = [
                    sys.executable,
                    str(ROOT / "python/osm_duckdb_bench.py"),
                    "--url",
                    engine_url,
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
                    "--cache-profile",
                    cache_profile.name,
                    "--query-timeout",
                    str(timeout),
                    "--output",
                    str(output),
                ]
                if reader == "duckdb-arrow":
                    command.append("--arrow")
                if server is not None:
                    command += ["--metering-url", server.control_url]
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
                    engine_url,
                    str(workload),
                    args.operation,
                    str(repeats),
                    str(warmups),
                    cache_profile.parquetry_cache_mode,
                    str(budget),
                    str(cache_bytes),
                    str(cache_max_read_bytes),
                    transport_profile.name,
                    str(transport_profile.gap_bytes),
                    str(transport_profile.max_bytes),
                    str(transport_profile.parallelism),
                    str(timeout),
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
                    engine_url,
                    str(workload),
                    args.operation,
                    str(repeats),
                    str(warmups),
                    str(budget),
                    str(timeout),
                ]
                stdout = output.open("w", newline="")
                csv.writer(stdout).writerow(TRIAL_FIELDS)
                stdout.flush()
            with workload.open() as workload_handle:
                query_count = sum(1 for _ in csv.DictReader(workload_handle))
            # Adapters enforce the per-query timeout and flush each completed row;
            # this outer timeout is only a last-resort guard for oracle/startup hangs.
            try:
                subprocess.run(
                    command,
                    cwd=ROOT,
                    check=True,
                    stdout=stdout,
                    env=child_env,
                    timeout=timeout * (repeats + warmups) * max(1, query_count) + 60,
                )
            finally:
                if stdout is not None:
                    stdout.close()
            outputs.append(output)
            if server is not None:
                stats = server_stats(server, mark)
                rows = []
                with output.open(newline="") as handle:
                    rows = list(csv.DictReader(handle))
                attributed_requests = sum(
                    int(row.get("http_requests") or row.get("server_http_requests") or 0)
                    for row in rows
                )
                attributed_bytes = sum(
                    int(
                        row.get("network_bytes_transferred")
                        or row.get("server_transferred_bytes")
                        or 0
                    )
                    for row in rows
                )
                if attributed_requests == stats["requests"]:
                    reconciliation = "match"
                elif stats["requests"] > attributed_requests:
                    reconciliation = "server_includes_unattributed_lifecycle_requests"
                else:
                    reconciliation = "mismatch"
                byte_reconciliation = (
                    "match"
                    if attributed_bytes == stats["transferred_bytes"]
                    else "server_includes_unattributed_lifecycle_bytes"
                    if stats["transferred_bytes"] > attributed_bytes
                    else "mismatch"
                )
                server_metering.append(
                    {
                        "reader": reader,
                        "server_http_requests": stats["requests"],
                        "server_head_requests": stats["head_requests"],
                        "server_budget_exceeded_requests": stats[
                            "budget_exceeded_requests"
                        ],
                        "server_requested_bytes": stats["requested_bytes"],
                        "server_transferred_bytes": stats["transferred_bytes"],
                        "server_upstream_bytes": stats["upstream_bytes"],
                        "server_upstream_requests": stats["upstream_requests"],
                        "server_upstream_cache_hits": stats["cache_hits"],
                        "server_upstream_cache_misses": stats["cache_misses"],
                        "server_upstream_cache_waits": stats["cache_waits"],
                        "attributed_http_requests": attributed_requests,
                        "attributed_network_bytes": attributed_bytes,
                        "request_reconciliation": reconciliation,
                        "byte_reconciliation": byte_reconciliation,
                    }
                )
        with (destination / "trials.csv").open("w", newline="") as target:
            writer = None
            for reader, output in zip(readers, outputs):
                with output.open(newline="") as source:
                    rows = list(csv.DictReader(source))
                enriched = metered_reader_rows(
                    rows, reader, cache_profile, transport_profile, args
                )
                version = reader_version(reader)
                transport = (
                    "duckdb_httpfs"
                    if reader.startswith("duckdb")
                    else "tileverse_custom_http_range"
                    if reader == "parquetry"
                    else "parquet_java_custom_http_range"
                )
                for row in enriched:
                    row = {"reader": reader, "reader_version": version, "transport": transport, **row}
                    if writer is None:
                        writer = csv.DictWriter(target, fieldnames=row.keys())
                        writer.writeheader()
                    writer.writerow(row)
        if server_metering:
            with (destination / "server-metering.csv").open("w", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=list(server_metering[0]))
                writer.writeheader()
                writer.writerows(server_metering)
            manifest["server_metering"] = server_metering
        validate_outputs(destination / "trials.csv", destination / "validation.csv")
        manifest["validation"] = validation_summary(destination / "validation.csv")
        fairness = upstream_cache_summary(
            destination / "trials.csv", server, server_mode
        )
        manifest["upstream_cache_fairness"] = fairness
        if not fairness["clean"]:
            manifest.setdefault("limitations", []).append(
                "Upstream-origin cache contamination detected during measured rows "
                f"({fairness['contaminated_rows']} contaminated, "
                f"{fairness['unaccounted_rows']} unaccounted; "
                f"{fairness['contaminated_cold_first_pass_rows']} cold-first-pass). "
                "Cold comparisons require equivalent clean-cache conditions or matrix retry."
            )
        if server is not None:
            if kind == "remote":
                final_snapshot = RangeClient(
                    args.url, budget_bytes=min(budget, 1 << 20), timeout=timeout
                ).probe()
            else:
                final_snapshot = RangeClient(
                    engine_url, budget_bytes=min(budget, 1 << 20), timeout=timeout
                ).probe()
            if final_snapshot != snapshot:
                raise RangeError("dataset snapshot changed during run")
        elif kind == "local":
            stat = local_path.stat()
            final_snapshot = __import__(
                "python.osm_http", fromlist=["Snapshot"]
            ).Snapshot(
                str(local_path),
                str(local_path),
                stat.st_size,
                None,
                dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC).isoformat(),
            )
            if final_snapshot != snapshot:
                raise RangeError("dataset snapshot changed during run")
        else:
            RangeClient(args.url, budget_bytes=1 << 20, timeout=timeout).probe()
        manifest["status"] = "complete"
    except Exception as exc:
        manifest = {
            "status": "failed",
            "error": str(exc),
            "dataset": dataset if "dataset" in locals() else {"url": args.url},
            "limitations": limitations if "limitations" in locals() else [],
            "plan": plan if "plan" in locals() else {},
        }
        manifest["ended_utc"] = dt.datetime.now(dt.UTC).isoformat()
        (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        raise
    finally:
        if server is not None:
            server.stop()
    manifest["ended_utc"] = dt.datetime.now(dt.UTC).isoformat()
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


def validation_summary(validation_path):
    with validation_path.open(newline="") as source:
        rows = list(csv.DictReader(source))
    return {
        "comparisons": len(rows),
        "matches": sum(1 for row in rows if row["status"] == "match"),
        "mismatches": sum(1 for row in rows if row["status"] != "match"),
        "status": "passed" if all(row["status"] == "match" for row in rows) else "failed",
    }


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
