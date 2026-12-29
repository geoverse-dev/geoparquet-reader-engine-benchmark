import csv
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.generate_osm_tile_workloads import (
    FIELD_NAMES,
    TILE_SIZES,
    WORKLOAD_FILES,
    rows_for_size,
    write_workload,
)

ROOT = Path(__file__).parents[1]
CONFIG_DIR = ROOT / "config" / "osm"
ALLOWED_THEMES = {
    "secondary_roads",
    "primary_roads",
    "buildings",
    "schools",
    "hospitals",
    "railways",
    "forests",
    "administrative_boundaries",
}


def haversine_m(lon1, lat1, lon2, lat2):
    radius = 6_371_008.8
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * radius * math.asin(math.sqrt(a))


class OsmTileWorkloadTest(unittest.TestCase):
    def test_committed_files_match_generator(self):
        with tempfile.TemporaryDirectory() as directory:
            for side_m in TILE_SIZES:
                generated = Path(directory) / WORKLOAD_FILES[side_m]
                write_workload(generated, side_m)
                committed = CONFIG_DIR / WORKLOAD_FILES[side_m]
                self.assertEqual(committed.read_bytes(), generated.read_bytes())

    def test_tile_dimensions_and_query_variants(self):
        for side_m in TILE_SIZES:
            with self.subTest(side_m=side_m):
                path = CONFIG_DIR / WORKLOAD_FILES[side_m]
                with path.open(newline="", encoding="utf-8") as handle:
                    reader = csv.DictReader(handle)
                    self.assertEqual(FIELD_NAMES, reader.fieldnames)
                    rows = list(reader)
                self.assertEqual(rows_for_size(side_m), rows)
                self.assertEqual(len(rows), len({row["name"] for row in rows}))
                plains = [row for row in rows if not row["theme"]]
                themed = [row for row in rows if row["theme"]]
                self.assertTrue(plains)
                self.assertTrue(themed)
                self.assertTrue(all(row["theme"] in ALLOWED_THEMES for row in themed))
                self.assertTrue(
                    any(row["theme"] == "buildings" for row in themed)
                )
                for row in rows:
                    self.assertIn(f"-{side_m}m", row["name"])
                    minx, miny, maxx, maxy = (
                        float(row[key])
                        for key in ("minx", "miny", "maxx", "maxy")
                    )
                    self.assertLess(minx, maxx)
                    self.assertLess(miny, maxy)
                    center_lon = (minx + maxx) / 2.0
                    center_lat = (miny + maxy) / 2.0
                    north_south = haversine_m(
                        center_lon, miny, center_lon, maxy
                    )
                    east_west = haversine_m(minx, center_lat, maxx, center_lat)
                    self.assertAlmostEqual(side_m, north_south, delta=2.0)
                    self.assertAlmostEqual(side_m, east_west, delta=2.0)
                    self.assertGreater(minx, -180.0)
                    self.assertLess(maxx, 180.0)
                    self.assertGreater(miny, -90.0)
                    self.assertLess(maxy, 90.0)

    def test_registry_and_cli_modes(self):
        registry = json.loads((CONFIG_DIR / "workloads.json").read_text())
        for name in ("tiles-500", "tiles-250"):
            self.assertIn(name, registry["workloads"])
            self.assertTrue(
                (CONFIG_DIR / registry["workloads"][name]["file"]).is_file()
            )
        help_result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/run-osm.py"), "--help"],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertIn("tiles-500", help_result.stdout)
        self.assertIn("tiles-250", help_result.stdout)

    def test_matrix_plan_accepts_tile_workloads(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/run-osm-matrix.py"),
                    "--out",
                    str(Path(directory) / "matrix"),
                    "--readers",
                    "duckdb",
                    "--cache-profiles",
                    "cache-on",
                    "--transports",
                    "single-sequential",
                    "--workloads",
                    "tiles-500,tiles-250",
                    "--operations",
                    "ids,features",
                ],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            plan = json.loads(result.stdout)
            self.assertEqual({"tiles-500", "tiles-250"}, {
                job["workload"] for job in plan["jobs"]
            })
            self.assertEqual(4, len(plan["jobs"]))
            self.assertEqual(4, plan["total_planned_jobs"])
            labels = {job["label"] for job in plan["jobs"]}
            self.assertTrue(any("-tiles-500-" in label for label in labels))
            self.assertTrue(any("-tiles-250-" in label for label in labels))


if __name__ == "__main__":
    unittest.main()
