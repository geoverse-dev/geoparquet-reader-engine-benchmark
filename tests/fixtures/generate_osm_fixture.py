#!/usr/bin/env python3
"""Generate a small multi-row-group OSM-like GeoParquet fixture."""

import argparse
import struct
from pathlib import Path

import duckdb
import pyarrow.parquet as pq


def point(x, y):
    return struct.pack("<BIdd", 1, 1, x, y)


ROWS = [
    ("node", 1, {"amenity": "school", "name": "A"}, point(1, 1), (1.0, 1.0, 1.0, 1.0)),
    ("way", 1, {"highway": "secondary"}, point(2, 2), (2.0, 2.0, 3.0, 3.0)),
    ("relation", 9223372036854775807, {}, point(10, 10), (10.0, 10.0, 11.0, 11.0)),
    ("node", -7, None, point(0, 0), (-1.0, -1.0, 0.0, 0.0)),
    ("way", 5, {"building": "yes"}, point(5, 5), (5.0, 5.0, 6.0, 6.0)),
    ("node", 6, {"natural": "wood"}, point(7, 7), (float("nan"), 7.0, 8.0, 8.0)),
    ("way", 7, {"railway": None}, point(8, 8), (9.0, 9.0, 8.0, 8.0)),
    ("relation", 8, {"boundary": "administrative"}, point(20, 20), None),
]


def generate(destination: Path):
    destination.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(":memory:")
    con.execute(
        "CREATE TABLE osm(osm_type VARCHAR, osm_id BIGINT, tags MAP(VARCHAR,VARCHAR), geometry BLOB, bbox STRUCT(xmin DOUBLE,ymin DOUBLE,xmax DOUBLE,ymax DOUBLE))"
    )
    for osm_type, osm_id, tags, geometry, bbox in ROWS:
        value = (
            None if bbox is None else dict(zip(("xmin", "ymin", "xmax", "ymax"), bbox))
        )
        con.execute(
            "INSERT INTO osm VALUES (?,?,?,?,?)",
            [osm_type, osm_id, tags, geometry, value],
        )
    target = str(destination).replace("'", "''")
    con.execute(f"COPY osm TO '{target}' (FORMAT PARQUET, COMPRESSION UNCOMPRESSED)")
    con.close()
    table = pq.read_table(destination)
    pq.write_table(table, destination, compression="NONE", row_group_size=3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    generate(parser.parse_args().destination)
