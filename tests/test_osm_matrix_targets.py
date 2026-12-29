import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from python.osm_controlled_server import ControlledRangeServer
from tests.fixtures.generate_osm_fixture import generate

ROOT = Path(__file__).parents[1]
LABELS = [
    "001-duckdb-cache-off-native-smoke-ids",
    "002-duckdb-cache-off-native-smoke-features",
    "003-duckdb-arrow-cache-off-native-smoke-ids",
    "004-duckdb-arrow-cache-off-native-smoke-features",
]


def matrix_command(out, *extra):
    return [
        sys.executable,
        str(ROOT / "scripts/run-osm-matrix.py"),
        "--out",
        str(out),
        "--readers",
        "duckdb,duckdb-arrow",
        "--cache-profiles",
        "cache-off",
        "--transports",
        "single-sequential",
        "--workloads",
        "smoke",
        "--operations",
        "ids,features",
        *extra,
    ]


class OsmMatrixTargetTest(unittest.TestCase):
    def test_only_labels_retains_original_indices_and_marks_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "matrix"
            selected = [LABELS[1], LABELS[3]]
            result = subprocess.run(
                matrix_command(out, "--only-labels", ",".join(selected)),
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            plan = json.loads(result.stdout)
            self.assertEqual(4, plan["total_planned_jobs"])
            self.assertEqual(2, plan["selected_jobs"])
            self.assertTrue(plan["partial"])
            self.assertEqual(sorted(selected), plan["only_labels"])
            self.assertEqual([2, 4], [job["index"] for job in plan["jobs"]])
            self.assertEqual(selected, [job["label"] for job in plan["jobs"]])
            self.assertFalse(out.exists())

    def test_only_labels_rejects_unknown_and_duplicate_labels(self):
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "matrix"
            unknown = subprocess.run(
                matrix_command(out, "--only-labels", "999-unknown"),
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, unknown.returncode)
            self.assertIn("unknown job labels", unknown.stderr)
            duplicate = subprocess.run(
                matrix_command(
                    out, "--only-labels", f"{LABELS[0]},{LABELS[0]}"
                ),
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, duplicate.returncode)
            self.assertIn("duplicate labels", duplicate.stderr)

    def test_only_labels_executes_target_job_only(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source"
            source.mkdir()
            generate(source / "osm.parquet")
            matrix_dir = root / "matrix"
            with ControlledRangeServer(
                root=source, etag='"matrix-target-v1"'
            ) as upstream:
                command = matrix_command(
                    matrix_dir,
                    "--execute",
                    "--url",
                    upstream.url("osm.parquet"),
                    "--only-labels",
                    LABELS[1],
                    "--repeats",
                    "1",
                    "--warmups",
                    "0",
                    "--jobs",
                    "1",
                    "--upstream-cache-gib",
                    "0",
                    "--max-transfer-gib",
                    "1",
                    "--timeout",
                    "60",
                )
                subprocess.run(
                    command,
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                    text=True,
                )
            plan = json.loads((matrix_dir / "matrix-plan.json").read_text())
            self.assertTrue(plan["partial"])
            self.assertEqual(1, plan["selected_jobs"])
            self.assertEqual(LABELS[1], plan["only_labels"][0])
            run_dirs = sorted(path.name for path in (matrix_dir / "runs").iterdir())
            self.assertEqual([LABELS[1]], run_dirs)
            report = json.loads((matrix_dir / "matrix-report.json").read_text())
            self.assertEqual(1, len(report["runs"]))
            self.assertEqual(LABELS[1], report["runs"][0]["label"])
            self.assertEqual("complete", report["runs"][0]["status"])
            self.assertEqual([], report["failures"])
            self.assertEqual("passed", report["validation"]["status"])


if __name__ == "__main__":
    unittest.main()
