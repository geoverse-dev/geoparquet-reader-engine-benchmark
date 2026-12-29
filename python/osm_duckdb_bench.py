#!/usr/bin/env python3
"""DuckDB/httpfs adapter for osm-bbox-v1 (rows or Arrow materialization)."""

import argparse
import csv
import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from python.osm_profiles import resolve_cache_profile
from python.osm_query_contract import (
    BBOX_SQL_PREDICATE,
    content_multiset_hash,
    identity_multiset_hash,
    validate_window,
)

THEMES = {
    "secondary_roads": "map_extract_value(tags, 'highway') = 'secondary'",
    "primary_roads": "map_extract_value(tags, 'highway') = 'primary'",
    "buildings": "map_contains(tags, 'building')",
    "schools": "map_extract_value(tags, 'amenity') = 'school'",
    "hospitals": "map_extract_value(tags, 'amenity') = 'hospital'",
    "railways": "map_contains(tags, 'railway')",
    "forests": "(map_extract_value(tags, 'landuse') = 'forest' OR map_extract_value(tags, 'natural') = 'wood')",
    "administrative_boundaries": "map_extract_value(tags, 'boundary') = 'administrative'",
}
PROJECTIONS = {
    "ids": "osm_type,osm_id",
    "geometry": "osm_type,osm_id,geometry,bbox",
    "tags": "osm_type,osm_id,tags",
    "features": "osm_type,osm_id,geometry,bbox,tags",
    "thematic": "osm_type,osm_id,geometry,bbox,tags",
}


def apply_cache_profile(con, profile_name):
    profile = resolve_cache_profile(profile_name)
    for name, value in profile.duckdb_settings.items():
        sql_value = value if value in {"true", "false"} else f"'{value}'"
        con.execute(f"SET {name}={sql_value}")
    return profile


def connect(memory="4GB", threads=4, cache_profile="native-default"):
    con = duckdb.connect(":memory:")
    con.execute("SET enable_geoparquet_conversion=false")
    con.execute("SET memory_limit=?", [memory])
    con.execute("SET threads=?", [threads])
    apply_cache_profile(con, cache_profile)
    return con


def _control_get(base, path):
    with urllib.request.urlopen(base.rstrip("/") + path, timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def _control_mark(base):
    return int(_control_get(base, "/mark")["mark"])


def _control_events(base, mark):
    accounting = _control_get(base, f"/accounting?mark={mark}")
    return {
        "server_http_requests": int(accounting["http_requests"]),
        "server_requested_bytes": int(accounting["requested_bytes"]),
        "server_transferred_bytes": int(accounting["transferred_bytes"]),
        "server_upstream_requests": int(accounting["upstream_requests"]),
        "server_upstream_bytes": int(accounting["upstream_bytes"]),
        "server_upstream_cache_hits": int(accounting["cache_hits"]),
        "server_upstream_cache_misses": int(accounting["cache_misses"]),
        "server_upstream_cache_waits": int(accounting["cache_waits"]),
    }


def run_with_query_timeout(con, timeout_seconds, action, label="query"):
    if not timeout_seconds or timeout_seconds <= 0:
        return action()
    state_lock = threading.Lock()
    done = False
    timed_out = False

    def expire():
        nonlocal timed_out
        with state_lock:
            if done:
                return
            timed_out = True
        try:
            con.interrupt()
        except Exception:
            pass

    timer = threading.Timer(timeout_seconds, expire)
    timer.daemon = True
    timer.start()
    try:
        result = action()
    except Exception as exc:
        with state_lock:
            done = True
        timer.cancel()
        if timed_out:
            raise TimeoutError(f"{label} exceeded {timeout_seconds}s") from exc
        raise
    with state_lock:
        done = True
    timer.cancel()
    if timed_out:
        raise TimeoutError(f"{label} exceeded {timeout_seconds}s")
    return result


def query(con, source, window, operation="ids", theme=None, arrow=False,
          metering_url=None, query_timeout=0):
    minx, miny, maxx, maxy = validate_window(*window)
    projection = PROJECTIONS[operation]
    thematic = ""
    if theme:
        if theme not in THEMES:
            raise ValueError(f"unknown theme: {theme}")
        thematic = " AND " + THEMES[theme]
    sql = (
        f"SELECT {projection} FROM read_parquet(?) WHERE {BBOX_SQL_PREDICATE}{thematic}"
    )
    parameters = [source, maxx, minx, maxy, miny]
    mark = _control_mark(metering_url) if metering_url else None
    started = time.monotonic_ns()

    def execute_and_materialize():
        relation = con.execute(sql, parameters)
        return relation.to_arrow_table() if arrow else relation.fetchall()

    materialized = run_with_query_timeout(
        con,
        query_timeout,
        execute_and_materialize,
        label=f"operation={operation} window={window}",
    )
    read_ms = (time.monotonic_ns() - started) / 1e6
    validation_started = time.monotonic_ns()
    rows = materialized.to_pylist() if arrow else materialized
    if arrow:
        tuples = [
            tuple(row.get(name) for name in projection.split(",")) for row in rows
        ]
    else:
        tuples = rows
    identities = [(row[0], row[1]) for row in tuples]
    id_hash = identity_multiset_hash(identities)
    content_hash = None
    if operation in ("geometry", "features", "thematic"):
        normalized = []
        for row in tuples:
            geometry = row[2]
            bbox = row[3]
            tags = row[4] if len(row) > 4 else None
            normalized.append((row[0], row[1], geometry, bbox, tags))
        content_hash = content_multiset_hash(normalized)
    validation_ms = (time.monotonic_ns() - validation_started) / 1e6
    result = {
        "rows": len(tuples),
        "id_hash": id_hash,
        "content_hash": content_hash,
        "read_materialize_ms": read_ms,
        "validation_ms": validation_ms,
        "total_ms": (time.monotonic_ns() - started) / 1e6,
        "physical_projection": projection,
        "predicate": BBOX_SQL_PREDICATE + thematic,
    }
    if metering_url:
        result.update(_control_events(metering_url, mark))
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--workload", required=True)
    parser.add_argument("--operation", choices=PROJECTIONS, default="ids")
    parser.add_argument("--arrow", action="store_true")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--warmups", type=int, default=0)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--memory", default="4GB")
    parser.add_argument("--cache-profile", default="native-default")
    parser.add_argument("--query-timeout", type=float, default=0.0)
    parser.add_argument("--metering-url")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cache_profile = resolve_cache_profile(args.cache_profile)
    con = connect(args.memory, args.threads)
    if args.url.startswith(("http://", "https://")):
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
    apply_cache_profile(con, cache_profile.name)
    with open(args.workload, newline="") as source:
        workload = list(csv.DictReader(source))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    fields = [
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
        "cache_profile",
        "configuration_arm",
        "server_http_requests",
        "server_requested_bytes",
        "server_transferred_bytes",
        "server_upstream_requests",
        "server_upstream_bytes",
        "server_upstream_cache_hits",
        "server_upstream_cache_misses",
        "server_upstream_cache_waits",
        "cache_hits",
        "cache_misses",
        "cache_bypass_calls",
        "cache_bypass_bytes",
    ]
    try:
        with args.output.open("w", newline="") as target:
            writer = csv.DictWriter(target, fieldnames=fields)
            writer.writeheader()
            target.flush()
            for repetition in range(-args.warmups, args.repeats):
                for item in workload:
                    theme = item.get("theme") or None
                    result = query(
                        con,
                        args.url,
                        tuple(item[k] for k in ("minx", "miny", "maxx", "maxy")),
                        args.operation,
                        theme,
                        args.arrow,
                        metering_url=args.metering_url,
                        query_timeout=args.query_timeout,
                    )
                    if repetition >= 0:
                        writer.writerow(
                            {
                                "query": item["name"],
                                "repetition": repetition,
                                "operation": args.operation,
                                "theme": theme or "",
                                **{k: item[k] for k in ("minx", "miny", "maxx", "maxy")},
                                **result,
                                "cache_profile": cache_profile.name,
                                "configuration_arm": cache_profile.configuration_arm,
                                "cache_hits": "",
                                "cache_misses": "",
                                "cache_bypass_calls": "",
                                "cache_bypass_bytes": "",
                            }
                        )
                        target.flush()
    except TimeoutError as exc:
        print(f"query timeout: {exc}", file=sys.stderr, flush=True)
        con.close()
        raise SystemExit(124) from exc
    con.close()
    print(
        json.dumps({"output": str(args.output), "trials": len(workload) * args.repeats})
    )


if __name__ == "__main__":
    main()
