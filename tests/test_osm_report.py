import csv
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "report_osm", Path(__file__).parents[1] / "scripts/report-osm.py"
)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
report = _module.report


class OsmReportTest(unittest.TestCase):
    def test_report_handles_missing_metrics_and_failure_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "manifest.json").write_text(
                json.dumps(
                    {
                        "status": "failed",
                        "dataset": {"resolved_url": "fixture", "etag": '"v1"'},
                        "limitations": ["synthetic"],
                    }
                )
            )
            with (run / "trials.csv").open("w", newline="") as target:
                writer = csv.DictWriter(
                    target,
                    fieldnames=["reader", "operation", "total_ms", "network_bytes"],
                )
                writer.writeheader()
                writer.writerow(
                    {
                        "reader": "duckdb",
                        "operation": "ids",
                        "total_ms": "2.5",
                        "network_bytes": "",
                    }
                )
            report(run)
            self.assertIn("failed", (run / "report.md").read_text())
            self.assertTrue((run / "report.html").exists())
            with (run / "summary.csv").open() as handle:
                self.assertEqual("1", next(csv.DictReader(handle))["samples"])
