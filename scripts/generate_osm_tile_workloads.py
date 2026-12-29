#!/usr/bin/env python3
"""Generate deterministic 500 m and 250 m ground-square OSM tile workloads.

Each row is a WGS84 bbox computed from a location center so that the window is
an approximately square ground tile of the requested side length. Tiles are
emitted for every location as bbox-only queries and, where listed, as
tag-filtered queries on the same bbox. The ``scale`` column records the nominal
latitude span in degrees (the physical tile side divided by 111,320 m/degree).
"""

from __future__ import annotations

import argparse
import csv
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "config" / "osm"
FIELD_NAMES = [
    "name",
    "minx",
    "miny",
    "maxx",
    "maxy",
    "region",
    "density",
    "scale",
    "theme",
]
TILE_SIZES = (500, 250)
METERS_PER_DEGREE_LAT = 111_320.0
WORKLOAD_FILES = {
    500: "workload-tiles-500.csv",
    250: "workload-tiles-250.csv",
}

# (slug, center longitude, center latitude, region, density, themes)
LOCATIONS = (
    (
        "buenos-aires",
        -58.38,
        -34.60,
        "Buenos Aires",
        "dense",
        ("buildings", "secondary_roads"),
    ),
    ("zurich", 8.54, 47.37, "Zurich", "dense", ("buildings", "schools")),
    (
        "london",
        -0.13,
        51.51,
        "London",
        "dense",
        ("buildings", "administrative_boundaries"),
    ),
    ("paris", 2.35, 48.86, "Paris", "dense", ("buildings", "railways")),
    ("new-york", -74.00, 40.71, "New York", "dense", ("buildings",)),
    ("tokyo", 139.69, 35.68, "Tokyo", "dense", ("buildings",)),
    ("sydney", 151.21, -33.87, "Sydney", "dense", ("hospitals",)),
    ("tandil", -59.13, -37.32, "Tandil", "urban", ("buildings",)),
    ("patagonia", -69.50, -45.50, "Patagonia", "sparse", ("forests",)),
)


def tile_bounds(
    center_lon: float, center_lat: float, side_m: float
) -> tuple[float, float, float, float]:
    """Return a west/south/east/north bbox approximating a ground square."""
    half_lat = (side_m / METERS_PER_DEGREE_LAT) / 2.0
    half_lon = (
        side_m / (METERS_PER_DEGREE_LAT * math.cos(math.radians(center_lat)))
    ) / 2.0
    return (
        round(center_lon - half_lon, 6),
        round(center_lat - half_lat, 6),
        round(center_lon + half_lon, 6),
        round(center_lat + half_lat, 6),
    )


def rows_for_size(side_m: int) -> list[dict[str, str]]:
    if side_m not in WORKLOAD_FILES:
        raise ValueError(f"unsupported tile side: {side_m}")
    scale = f"{round(side_m / METERS_PER_DEGREE_LAT, 6):.6f}"
    rows: list[dict[str, str]] = []
    for slug, lon, lat, region, density, themes in LOCATIONS:
        minx, miny, maxx, maxy = tile_bounds(lon, lat, side_m)
        prefix = f"{slug}-{side_m}m"
        rows.append(
            {
                "name": prefix,
                "minx": f"{minx:.6f}",
                "miny": f"{miny:.6f}",
                "maxx": f"{maxx:.6f}",
                "maxy": f"{maxy:.6f}",
                "region": region,
                "density": density,
                "scale": scale,
                "theme": "",
            }
        )
        for theme in themes:
            rows.append(
                {
                    "name": f"{prefix}-{theme}",
                    "minx": f"{minx:.6f}",
                    "miny": f"{miny:.6f}",
                    "maxx": f"{maxx:.6f}",
                    "maxy": f"{maxy:.6f}",
                    "region": region,
                    "density": density,
                    "scale": scale,
                    "theme": theme,
                }
            )
    return rows


def write_workload(path: Path, side_m: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELD_NAMES, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows_for_size(side_m))


def generate(output_dir: Path = DEFAULT_OUTPUT) -> list[Path]:
    written = []
    for side_m in TILE_SIZES:
        path = output_dir / WORKLOAD_FILES[side_m]
        write_workload(path, side_m)
        written.append(path)
    return written


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    for path in generate(args.output_dir):
        print(path)


if __name__ == "__main__":
    main()
