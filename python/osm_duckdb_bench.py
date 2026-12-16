#!/usr/bin/env python3
"""DuckDB/httpfs adapter for osm-bbox-v1 (rows or Arrow materialization)."""

import argparse
import csv
import json
import sys
import time
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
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


def connect(memory="4GB", threads=4):
    con = duckdb.connect(":memory:")
    con.execute("SET enable_geoparquet_conversion=false")
    con.execute("SET memory_limit=?", [memory])
    con.execute("SET threads=?", [threads])
    return con


def query(con, source, window, operation="ids", theme=None, arrow=False):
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
    started = time.monotonic_ns()
    relation = con.execute(sql, parameters)
    materialized = relation.to_arrow_table() if arrow else relation.fetchall()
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
    return {
        "rows": len(tuples),
        "id_hash": id_hash,
        "content_hash": content_hash,
        "read_materialize_ms": read_ms,
        "validation_ms": validation_ms,
        "total_ms": (time.monotonic_ns() - started) / 1e6,
        "physical_projection": projection,
        "predicate": BBOX_SQL_PREDICATE + thematic,
    }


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
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    con = connect(args.memory, args.threads)
    if args.url.startswith(("http://", "https://")):
        con.execute("INSTALL httpfs")
        con.execute("LOAD httpfs")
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
    ]
    with args.output.open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=fields)
        writer.writeheader()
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
                        }
                    )
    con.close()
    print(
        json.dumps({"output": str(args.output), "trials": len(workload) * args.repeats})
    )


if __name__ == "__main__":
    main()
