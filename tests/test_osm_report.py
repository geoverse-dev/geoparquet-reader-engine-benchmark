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

    def test_report_summarizes_transport_and_cache_counters(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "manifest.json").write_text(
                json.dumps(
                    {
                        "status": "complete",
                        "dataset": {"resolved_url": "fixture", "etag": '"v1"'},
                        "plan": {
                            "transport_profile": "coalesced-parallel-4",
                            "transport_coalesce": True,
                            "transport_coalesce_gap_bytes": 65536,
                            "transport_coalesce_max_bytes": 4194304,
                            "transport_parallelism": 4,
                            "cache_mode": "on",
                            "cache_bytes": 2147483648,
                            "cache_max_read_bytes": 536870912,
                        },
                        "limitations": [],
                    }
                )
            )
            fields = [
                "reader", "operation", "total_ms", "http_requests",
                "network_bytes_transferred", "requested_bytes",
                "overfetch_bytes", "logical_range_requests",
                "single_range_calls", "batch_range_calls",
                "coalesced_requests", "cache_hits", "cache_misses",
                "cache_bypass_calls", "cache_bypass_bytes",
                "transport_profile",
            ]
            with (run / "trials.csv").open("w", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=fields)
                writer.writeheader()
                writer.writerow({
                    "reader": "parquetry", "operation": "features",
                    "total_ms": "10", "http_requests": "4",
                    "network_bytes_transferred": "120",
                    "requested_bytes": "100", "overfetch_bytes": "20",
                    "logical_range_requests": "6", "single_range_calls": "1",
                    "batch_range_calls": "2", "coalesced_requests": "1",
                    "cache_hits": "5", "cache_misses": "2",
                    "cache_bypass_calls": "1", "cache_bypass_bytes": "7",
                    "transport_profile": "coalesced-parallel-4",
                })
            report(run)
            with (run / "summary.csv").open() as handle:
                summary = next(csv.DictReader(handle))
            self.assertEqual("4", summary["mean_http_requests"])
            self.assertEqual("20", summary["mean_overfetch_bytes"])
            self.assertEqual("5", summary["cache_hits"])
            self.assertEqual("coalesced-parallel-4", summary["transport_profile"])
            markdown = (run / "report.md").read_text()
            self.assertIn("coalesced-parallel-4", markdown)
            self.assertIn("Cache mode: `on`", markdown)
