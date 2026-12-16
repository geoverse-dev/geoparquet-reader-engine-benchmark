#!/usr/bin/env python3
"""Bounded footer/schema and conservative row-group pruning diagnostics."""

import argparse
import csv
import hashlib
import json
import sys
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from python.osm_http import RangeClient, RangeFile


def inspect(url, budget, timeout, workload, output):
    client = RangeClient(url, budget_bytes=budget, timeout=timeout)
    snapshot = client.probe()
    source = pa.PythonFile(RangeFile(client), mode="r")
    parquet = pq.ParquetFile(source)
    metadata = parquet.metadata
    schema = parquet.schema_arrow
    names = set(schema.names)
    required = {"osm_type", "osm_id", "tags", "bbox", "geometry"}
    schema_supported = required <= names
    if schema_supported:
        bbox = schema.field("bbox").type
        schema_supported = (
            pa.types.is_struct(bbox)
            and all(
                pa.types.is_float64(bbox.field(name).type)
                for name in ("xmin", "ymin", "xmax", "ymax")
            )
            and pa.types.is_integer(schema.field("osm_id").type)
            and schema.field("osm_id").type.bit_width == 64
            and pa.types.is_map(schema.field("tags").type)
            and (
                pa.types.is_binary(schema.field("geometry").type)
                or pa.types.is_large_binary(schema.field("geometry").type)
            )
        )
    row_groups = []
    for index in range(metadata.num_row_groups):
        group = metadata.row_group(index)
        columns = []
        for col_index in range(group.num_columns):
            col = group.column(col_index)
            stats = col.statistics
            columns.append(
                {
                    "path": col.path_in_schema,
                    "compressed_bytes": col.total_compressed_size,
                    "uncompressed_bytes": col.total_uncompressed_size,
                    "min": None
                    if stats is None or not stats.has_min_max
                    else stats.min,
                    "max": None
                    if stats is None or not stats.has_min_max
                    else stats.max,
                }
            )
        row_groups.append(
            {
                "row_group": index,
                "rows": group.num_rows,
                "compressed_bytes": sum(c["compressed_bytes"] for c in columns),
                "columns": columns,
            }
        )
    common = metadata.metadata or {}
    footer_fingerprint = hashlib.sha256(
        json.dumps(row_groups, sort_keys=True, default=str).encode()
    ).hexdigest()
    output.mkdir(parents=True, exist_ok=True)
    schema_doc = {
        "url": snapshot.url,
        "resolved_url": snapshot.resolved_url,
        "size_bytes": snapshot.size,
        "etag": snapshot.etag,
        "last_modified": snapshot.last_modified,
        "schema": str(schema),
        "schema_supported": schema_supported,
        "geoparquet_metadata": common.get(b"geo", b"").decode("utf-8", "replace"),
        "rows": metadata.num_rows,
        "row_group_count": metadata.num_row_groups,
        "footer_fingerprint_sha256": footer_fingerprint,
        "range_bytes_transferred": client.bytes_transferred,
    }
    (output / "schema.json").write_text(json.dumps(schema_doc, indent=2) + "\n")
    with (output / "row_groups.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "row_group",
                "rows",
                "compressed_bytes",
                "column",
                "column_compressed_bytes",
                "min",
                "max",
            ]
        )
        for group in row_groups:
            for col in group["columns"]:
                writer.writerow(
                    [
                        group["row_group"],
                        group["rows"],
                        group["compressed_bytes"],
                        col["path"],
                        col["compressed_bytes"],
                        col["min"],
                        col["max"],
                    ]
                )
    if workload:
        write_pruning(row_groups, workload, output / "pruning.csv")
    client.head()
    return schema_doc


def write_pruning(groups, workload, destination):
    def bounds(group):
        cols = {c["path"]: c for c in group["columns"]}
        try:
            return (
                cols["bbox.xmin"]["min"],
                cols["bbox.ymin"]["min"],
                cols["bbox.xmax"]["max"],
                cols["bbox.ymax"]["max"],
            )
        except (KeyError, TypeError):
            return None

    with (
        open(workload, newline="") as source,
        destination.open("w", newline="") as target,
    ):
        writer = csv.writer(target)
        writer.writerow(
            [
                "query",
                "candidate_groups",
                "candidate_rows",
                "candidate_compressed_bytes",
                "estimate_only",
            ]
        )
        for query in csv.DictReader(source):
            window = tuple(float(query[k]) for k in ("minx", "miny", "maxx", "maxy"))
            candidates = []
            for group in groups:
                extent = bounds(group)
                if extent is None or (
                    extent[0] <= window[2]
                    and extent[2] >= window[0]
                    and extent[1] <= window[3]
                    and extent[3] >= window[1]
                ):
                    candidates.append(group)
            writer.writerow(
                [
                    query["name"],
                    len(candidates),
                    sum(g["rows"] for g in candidates),
                    sum(g["compressed_bytes"] for g in candidates),
                    True,
                ]
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--budget-bytes", type=int, default=128 << 20)
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--workload")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(
        json.dumps(
            inspect(
                args.url, args.budget_bytes, args.timeout, args.workload, args.output
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
