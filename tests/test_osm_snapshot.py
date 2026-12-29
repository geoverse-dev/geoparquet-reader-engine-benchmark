import csv
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from python.osm_controlled_server import ControlledRangeServer
from python.osm_snapshot import (
    local_snapshot,
    snapshot_identity,
    snapshot_validators,
)
from tests.fixtures.generate_osm_fixture import generate

ROOT = Path(__file__).parents[1]

_spec = importlib.util.spec_from_file_location(
    "run_osm_matrix", ROOT / "scripts/run-osm-matrix.py"
)
_matrix = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_matrix)


class OsmSnapshotTest(unittest.TestCase):
    def test_matrix_validation_rejects_cross_snapshot_comparisons(self):
        base = {
            "workload": "smoke",
            "operation": "ids",
            "query": "fixture",
            "repetition": "0",
            "rows": "3",
            "id_hash": "ids",
            "content_hash": "",
            "snapshot_etag": '"v1"',
            "snapshot_size": 100,
            "snapshot_last_modified": "t1",
        }
        rows, content, snapshots, cache = _matrix.build_validation(
            [
                {**base, "run_label": "001-duckdb", "reader": "duckdb"},
                {
                    **base,
                    "run_label": "002-parquetry",
                    "reader": "parquetry",
                    "id_hash": "different",
                },
            ]
        )
        self.assertEqual(1, len(rows))
        self.assertEqual("mismatch", rows[0]["status"])
        self.assertEqual(1, len(content))
        self.assertEqual(0, len(snapshots))
        self.assertEqual(0, len(cache))

        rows, content, snapshots, cache = _matrix.build_validation(
            [
                {**base, "run_label": "001-duckdb", "reader": "duckdb"},
                {
                    **base,
                    "run_label": "002-parquetry",
                    "reader": "parquetry",
                    "snapshot_etag": '"v2"',
                    "id_hash": "different",
                },
            ]
        )
        self.assertEqual(1, len(rows))
        self.assertEqual("snapshot_mismatch", rows[0]["status"])
        self.assertFalse(rows[0]["snapshot_match"])
        self.assertEqual(0, len(content))
        self.assertEqual(1, len(snapshots))
        self.assertEqual(0, len(cache))

    def test_matrix_validation_rejects_unequal_origin_fetch_conditions(self):
        base = {
            "workload": "smoke",
            "operation": "ids",
            "query": "fixture",
            "repetition": "0",
            "rows": "3",
            "id_hash": "ids",
            "content_hash": "",
            "snapshot_etag": '"v1"',
            "snapshot_size": 100,
            "snapshot_last_modified": "t1",
            "upstream_cache_misses": "4",
            "upstream_cache_waits": "0",
            "upstream_bytes": "4096",
        }
        rows, content, snapshots, cache = _matrix.build_validation(
            [
                {**base, "run_label": "001-duckdb", "reader": "duckdb"},
                {
                    **base,
                    "run_label": "002-parquetry",
                    "reader": "parquetry",
                    "upstream_cache_misses": "0",
                    "upstream_bytes": "0",
                },
            ],
            enforce_upstream_cache=True,
        )
        self.assertEqual(1, len(rows))
        self.assertEqual("upstream_cache_mismatch", rows[0]["status"])
        self.assertFalse(rows[0]["upstream_cache_match"])
        self.assertFalse(rows[0]["reference_upstream_cache_clean"])
        self.assertTrue(rows[0]["upstream_cache_clean"])
        self.assertEqual(4, rows[0]["reference_upstream_cache_misses"])
        self.assertEqual(0, rows[0]["upstream_cache_misses"])
        self.assertEqual(0, len(content))
        self.assertEqual(0, len(snapshots))
        self.assertEqual(1, len(cache))

        rows, content, snapshots, cache = _matrix.build_validation(
            [
                {**base, "run_label": "001-duckdb", "reader": "duckdb"},
                {
                    **base,
                    "run_label": "002-parquetry",
                    "reader": "parquetry",
                    "upstream_cache_misses": "0",
                    "upstream_bytes": "0",
                },
            ],
            enforce_upstream_cache=False,
        )
        self.assertEqual("match", rows[0]["status"])
        self.assertFalse(rows[0]["upstream_cache_match"])
        self.assertEqual(0, len(content))
        self.assertEqual(0, len(cache))
        self.assertEqual('"v1"', rows[0]["reference_snapshot_etag"])
        self.assertEqual('"v1"', rows[0]["snapshot_etag"])

        rows, content, snapshots, cache = _matrix.build_validation(
            [
                {
                    **base,
                    "run_label": "001-duckdb",
                    "reader": "duckdb",
                    "upstream_cache_misses": "0",
                    "upstream_cache_waits": "0",
                    "upstream_bytes": "0",
                    "upstream_requests": "1",
                },
                {
                    **base,
                    "run_label": "002-parquetry",
                    "reader": "parquetry",
                    "upstream_cache_misses": "0",
                    "upstream_cache_waits": "0",
                    "upstream_bytes": "0",
                    "upstream_requests": "0",
                },
            ],
            enforce_upstream_cache=True,
        )
        self.assertEqual("upstream_cache_mismatch", rows[0]["status"])
        self.assertEqual(1, rows[0]["reference_upstream_requests"])
        self.assertFalse(rows[0]["reference_upstream_cache_clean"])
        self.assertEqual(1, len(cache))

    def test_run_osm_refuses_pinned_snapshot_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "osm.parquet"
            generate(fixture)
            workload = root / "smoke.csv"
            workload.write_text(
                "name,minx,miny,maxx,maxy,region,density,scale,theme\n"
                "fixture-small,1.5,1.5,2.5,2.5,test,test,1,\n"
            )
            pin = snapshot_identity(local_snapshot(fixture))
            pin_path = root / "snapshot.json"
            pin_path.write_text(json.dumps(pin))
            base = [
                "uv", "run", "--frozen", "python", "scripts/run-osm.py", "smoke",
                "--url", str(fixture),
                "--readers", "duckdb",
                "--workload", str(workload),
                "--operation", "ids",
                "--repeats", "1",
                "--warmups", "0",
                "--cache-profile", "cache-off",
                "--controlled-server", "local",
                "--pinned-snapshot", str(pin_path),
                "--timeout", "30",
            ]
            good_dir = root / "good"
            subprocess.run(
                [*base, "--run-dir", str(good_dir)],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            good = json.loads((good_dir / "manifest.json").read_text())
            self.assertEqual("complete", good["status"])
            self.assertEqual(
                snapshot_validators(pin), good["snapshot_pin"]
            )
            bad_pin = dict(pin)
            bad_pin["last_modified"] = "1999-01-01T00:00:00+00:00"
            bad_pin_path = root / "bad-snapshot.json"
            bad_pin_path.write_text(json.dumps(bad_pin))
            bad_dir = root / "bad"
            command = [
                value if value != str(pin_path) else str(bad_pin_path)
                for value in base
            ]
            result = subprocess.run(
                [*command, "--run-dir", str(bad_dir)],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, result.returncode)
            self.assertIn("does not match pinned snapshot", result.stderr)
            failed = json.loads((bad_dir / "manifest.json").read_text())
            self.assertEqual("failed", failed["status"])
            self.assertIn("does not match pinned snapshot", failed["error"])
            self.assertFalse((bad_dir / "trials.csv").exists())

    def test_matrix_pins_snapshot_and_records_it_in_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            fixture = source / "osm.parquet"
            generate(fixture)
            matrix_dir = root / "matrix"
            with ControlledRangeServer(
                root=source, etag='"matrix-v1"'
            ) as upstream:
                command = [
                    "uv", "run", "--frozen", "python", "scripts/run-osm-matrix.py",
                    "--out", str(matrix_dir),
                    "--execute",
                    "--url", upstream.url("osm.parquet"),
                    "--readers", "duckdb,duckdb-arrow",
                    "--cache-profiles", "cache-off",
                    "--transports", "single-sequential",
                    "--workloads", "smoke",
                    "--operations", "ids",
                    "--repeats", "1",
                    "--warmups", "0",
                    "--jobs", "1",
                    "--upstream-cache-gib", "0",
                    "--max-transfer-gib", "1",
                    "--timeout", "60",
                ]
                subprocess.run(
                    command,
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                )
            pinned = json.loads((matrix_dir / "snapshot.json").read_text())
            self.assertEqual('"matrix-v1"', pinned["etag"])
            self.assertEqual(fixture.stat().st_size, pinned["size"])
            plan = json.loads((matrix_dir / "matrix-plan.json").read_text())
            self.assertEqual(pinned["etag"], plan["snapshot"]["etag"])
            self.assertEqual(1 << 30, plan["max_transfer_bytes"])
            report = json.loads((matrix_dir / "matrix-report.json").read_text())
            self.assertEqual([], report["failures"])
            self.assertEqual("passed", report["validation"]["status"])
            self.assertEqual(0, report["validation"]["mismatches"])
            self.assertEqual(0, report["validation"]["snapshot_mismatches"])
            self.assertGreater(report["validation"]["comparisons"], 0)
            self.assertEqual(
                snapshot_validators(pinned), report["validation"]["pinned_snapshot"]
            )
            with (matrix_dir / "matrix-validation.csv").open(newline="") as handle:
                reader = csv.DictReader(handle)
                self.assertIn("snapshot_etag", reader.fieldnames)
                self.assertIn("snapshot_match", reader.fieldnames)
                rows = list(reader)
            self.assertGreater(len(rows), 0)
            for row in rows:
                self.assertEqual("match", row["status"])
                self.assertEqual("True", row["snapshot_match"])
                self.assertEqual('"matrix-v1"', row["snapshot_etag"])
                self.assertEqual('"matrix-v1"', row["reference_snapshot_etag"])
                self.assertEqual(str(fixture.stat().st_size), row["snapshot_size"])
            self.assertEqual(
                "not_enforced", report["upstream_cache_policy"]["enforcement"]
            )
            self.assertIn("exemption", report["upstream_cache_policy"])
            self.assertEqual(
                "not_enforced", report["validation"]["upstream_cache_enforcement"]
            )
            self.assertEqual(0, report["validation"]["upstream_cache_mismatches"])
            self.assertGreater(
                report["validation"]["unclean_upstream_cache_comparisons"], 0
            )
            self.assertEqual([], report["cache_contaminated_attempts"])
            self.assertIn(
                "upstream-cache clean-row enforcement was disabled",
                (matrix_dir / "README.md").read_text(),
            )
            for row in rows:
                self.assertFalse(bool(row["upstream_cache_clean"] == "True"))
                self.assertFalse(bool(row["upstream_cache_match"] == "True"))
                self.assertGreater(int(row["upstream_requests"]), 0)
                self.assertGreater(int(row["upstream_bytes"]), 0)
            for run_dir in (matrix_dir / "runs").iterdir():
                manifest = json.loads((run_dir / "manifest.json").read_text())
                self.assertEqual(
                    snapshot_validators(pinned), manifest["snapshot_pin"]
                )
                fairness = manifest["upstream_cache_fairness"]
                self.assertEqual("disabled", fairness["control"])
                self.assertFalse(fairness["clean"])
                self.assertGreater(fairness["contaminated_rows"], 0)

    def test_matrix_retries_contaminated_jobs_after_warmup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            fixture = source / "osm.parquet"
            generate(fixture)
            matrix_dir = root / "matrix"
            cache_dir = root / "cache"
            with ControlledRangeServer(
                root=source, etag='"matrix-cache-v1"'
            ) as upstream:
                command = [
                    "uv", "run", "--frozen", "python", "scripts/run-osm-matrix.py",
                    "--out", str(matrix_dir),
                    "--execute",
                    "--url", upstream.url("osm.parquet"),
                    "--readers", "duckdb,duckdb-arrow",
                    "--cache-profiles", "cache-off",
                    "--transports", "single-sequential",
                    "--workloads", "smoke",
                    "--operations", "features",
                    "--repeats", "1",
                    "--warmups", "0",
                    "--jobs", "1",
                    "--upstream-cache-gib", "1",
                    "--upstream-cache-dir", str(cache_dir),
                    "--cache-retries", "2",
                    "--server-latency-ms", "0",
                    "--server-mbps", "0",
                    "--max-transfer-gib", "1",
                    "--timeout", "60",
                ]
                subprocess.run(
                    command,
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                )
            report = json.loads((matrix_dir / "matrix-report.json").read_text())
            self.assertEqual([], report["failures"])
            self.assertEqual("passed", report["validation"]["status"])
            self.assertEqual("enforced", report["upstream_cache_policy"]["enforcement"])
            self.assertGreater(report["validation"]["comparisons"], 0)
            archived = report["cache_contaminated_attempts"]
            self.assertGreaterEqual(len(archived), 1)
            self.assertEqual(
                len(archived), sum(row["cache_retries"] for row in report["runs"])
            )
            for run in report["runs"]:
                self.assertEqual("complete", run["status"])
                self.assertGreaterEqual(run["cache_attempts"], 1)
                self.assertEqual(run["cache_attempts"] - 1, run["cache_retries"])
                self.assertEqual(len(run["cache_contaminated_attempts"]), run["cache_retries"])
                fairness = run["upstream_cache_fairness"]
                self.assertTrue(fairness["clean"])
                self.assertEqual(0, fairness["contaminated_rows"])
                self.assertEqual(0, fairness["unaccounted_rows"])
            for attempt in archived:
                archive_dir = matrix_dir / attempt["archive"]
                self.assertTrue((archive_dir / "manifest.json").is_file())
                self.assertTrue((archive_dir / "trials.csv").is_file())
                archived_manifest = json.loads(
                    (archive_dir / "manifest.json").read_text()
                )
                self.assertEqual("complete", archived_manifest["status"])
                fairness = archived_manifest["upstream_cache_fairness"]
                self.assertEqual("enabled", fairness["control"])
                self.assertFalse(fairness["clean"])
                self.assertGreater(fairness["contaminated_rows"], 0)
                self.assertGreater(fairness["upstream_cache_misses_total"], 0)
            with (matrix_dir / "matrix-validation.csv").open(newline="") as handle:
                validation = list(csv.DictReader(handle))
            self.assertGreater(len(validation), 0)
            for row in validation:
                self.assertEqual("match", row["status"])
                self.assertEqual("True", row["upstream_cache_clean"])
                self.assertEqual("True", row["upstream_cache_match"])
                self.assertEqual("True", row["reference_upstream_cache_clean"])
                self.assertEqual("0", row["upstream_requests"])
                self.assertEqual("0", row["upstream_bytes"])
                self.assertEqual("0", row["upstream_cache_misses"])
                self.assertEqual("0", row["reference_upstream_cache_misses"])
            self.assertTrue((matrix_dir / "snapshot.json").is_file())


if __name__ == "__main__":
    unittest.main()
