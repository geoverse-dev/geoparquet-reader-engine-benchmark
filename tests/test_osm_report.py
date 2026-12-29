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

    def test_report_exposes_upstream_cache_contamination(self):
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "manifest.json").write_text(
                json.dumps(
                    {
                        "status": "complete",
                        "dataset": {"resolved_url": "fixture", "etag": '"v1"'},
                        "limitations": [],
                        "upstream_cache_fairness": {
                            "control": "enabled",
                            "clean": False,
                            "measured_rows": 2,
                            "contaminated_rows": 1,
                            "contaminated_cold_first_pass_rows": 1,
                            "unaccounted_rows": 0,
                            "upstream_requests_total": 1,
                            "upstream_bytes_total": 4096,
                            "upstream_cache_hits_total": 1,
                            "upstream_cache_misses_total": 1,
                            "upstream_cache_waits_total": 0,
                        },
                    }
                )
            )
            fields = [
                "reader", "operation", "repetition", "run_warmups",
                "total_ms", "server_http_requests", "server_requested_bytes",
                "server_transferred_bytes", "server_upstream_requests",
                "server_upstream_bytes", "server_upstream_cache_hits",
                "server_upstream_cache_misses", "server_upstream_cache_waits",
            ]
            with (run / "trials.csv").open("w", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=fields)
                writer.writeheader()
                writer.writerow({
                    "reader": "parquetry", "operation": "features",
                    "repetition": "0", "run_warmups": "0", "total_ms": "10",
                    "server_http_requests": "1", "server_requested_bytes": "4096",
                    "server_transferred_bytes": "4096",
                    "server_upstream_requests": "1", "server_upstream_bytes": "4096",
                    "server_upstream_cache_hits": "0",
                    "server_upstream_cache_misses": "1",
                    "server_upstream_cache_waits": "0",
                })
                writer.writerow({
                    "reader": "parquetry", "operation": "features",
                    "repetition": "1", "run_warmups": "0", "total_ms": "4",
                    "server_http_requests": "1", "server_requested_bytes": "4096",
                    "server_transferred_bytes": "4096",
                    "server_upstream_requests": "0", "server_upstream_bytes": "0",
                    "server_upstream_cache_hits": "1",
                    "server_upstream_cache_misses": "0",
                    "server_upstream_cache_waits": "0",
                })
            report(run)
            with (run / "summary.csv").open(newline="") as handle:
                summary = list(csv.DictReader(handle))
            self.assertEqual(2, len(summary))
            self.assertEqual("1", summary[0]["contaminated_samples"])
            self.assertEqual("4096", summary[0]["mean_server_upstream_bytes"])
            self.assertEqual("1", summary[0]["mean_server_upstream_cache_misses"])
            self.assertEqual("0", summary[1]["contaminated_samples"])
            markdown = (run / "report.md").read_text()
            self.assertIn("Upstream bytes", markdown)
            self.assertIn("Contaminated n", markdown)
            self.assertIn("## Upstream-cache fairness", markdown)
            self.assertIn("contaminated rows: 1", markdown)
            self.assertIn("contaminated measured rows are not clean-cache", markdown)
