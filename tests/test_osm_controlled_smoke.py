import csv
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.fixtures.generate_osm_fixture import generate

ROOT = Path(__file__).parents[1]


class ControlledSmokeTest(unittest.TestCase):
    def test_local_controlled_smoke_matches_and_meters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "osm.parquet"
            generate(fixture)
            workload = root / "smoke.csv"
            workload.write_text(
                "name,minx,miny,maxx,maxy,region,density,scale,theme\n"
                "fixture-small,1.5,1.5,2.5,2.5,test,test,1,\n"
            )
            run_dir = root / "run"
            readers = ["duckdb", "duckdb-arrow"]
            java25 = Path(os.environ.get("JAVA25_HOME", Path.home() / ".sdkman/candidates/java/25.0.2-tem")) / "bin/java"
            java17 = Path(os.environ.get("JAVA17_HOME", "/usr/lib/jvm/java-17-openjdk-amd64")) / "bin/java"
            if (
                java25.exists()
                and java17.exists()
                and (ROOT / "java/target/classpath.txt").is_file()
                and (ROOT / "java-parquet/target/classpath.txt").is_file()
            ):
                readers += ["parquetry", "parquet-java"]
            command = [
                "uv", "run", "--frozen", "python", "scripts/run-osm.py", "smoke",
                "--url", str(fixture),
                "--readers", ",".join(readers),
                "--workload", str(workload),
                "--operation", "features",
                "--repeats", "2",
                "--warmups", "0",
                "--cache-profile", "cache-off",
                "--controlled-server", "local",
                "--run-dir", str(run_dir),
            ]
            subprocess.run(command, cwd=ROOT, check=True)
            manifest = json.loads((run_dir / "manifest.json").read_text())
            self.assertEqual("complete", manifest["status"])
            self.assertEqual("cache-off", manifest["plan"]["cache_profile"])
            self.assertEqual("matched-profile", manifest["plan"]["configuration_arm"])
            self.assertEqual("per_query", manifest["plan"]["query_timeout_scope"])
            self.assertTrue(manifest["plan"]["controlled_server"]["enabled"])
            self.assertEqual(0, manifest["validation"]["mismatches"])
            with (run_dir / "server-metering.csv").open(newline="") as handle:
                metering = list(csv.DictReader(handle))
            self.assertEqual(readers, [row["reader"] for row in metering])
            for row in metering:
                self.assertGreater(int(row["server_http_requests"]), 0)
                self.assertGreater(int(row["server_transferred_bytes"]), 0)
                self.assertNotEqual("mismatch", row["request_reconciliation"])
            with (run_dir / "trials.csv").open(newline="") as handle:
                trials = list(csv.DictReader(handle))
            self.assertTrue(all(row["configuration_arm"] == "matched-profile" for row in trials))
            self.assertEqual(0, manifest["validation"]["mismatches"])
            self.assertGreater(int(manifest["validation"]["comparisons"]), 0)
            self.assertTrue(all(int(row["http_requests"]) > 0 for row in trials))
            server_fields = (
                "server_http_requests",
                "server_requested_bytes",
                "server_transferred_bytes",
                "server_upstream_requests",
                "server_upstream_bytes",
                "server_upstream_cache_hits",
                "server_upstream_cache_misses",
                "server_upstream_cache_waits",
            )
            for row in trials:
                for field in server_fields:
                    self.assertNotEqual("", row.get(field), (field, row))
                    self.assertIsNotNone(row.get(field), (field, row))
            fairness = manifest["upstream_cache_fairness"]
            self.assertEqual("not-applicable", fairness["control"])
            self.assertTrue(fairness["clean"])
            self.assertEqual(0, fairness["contaminated_rows"])
            self.assertEqual(0, fairness["unaccounted_rows"])
            subprocess.run(
                ["uv", "run", "--frozen", "python", "scripts/report-osm.py", str(run_dir)],
                cwd=ROOT, check=True,
            )
            report = (run_dir / "report.md").read_text()
            self.assertIn("cold-first-pass", report)
            self.assertIn("repeat-cache-off", report)
            self.assertIn("Controlled-server metering", report)

    def test_local_run_enforces_cumulative_transfer_budget_for_duckdb(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "osm.parquet"
            generate(fixture)
            workload = root / "smoke.csv"
            workload.write_text(
                "name,minx,miny,maxx,maxy,region,density,scale,theme\n"
                "fixture-small,1.5,1.5,2.5,2.5,test,test,1,\n"
            )
            base = [
                "uv", "run", "--frozen", "python", "scripts/run-osm.py", "smoke",
                "--url", str(fixture),
                "--readers", "duckdb",
                "--workload", str(workload),
                "--operation", "features",
                "--repeats", "1",
                "--warmups", "0",
                "--cache-profile", "cache-off",
                "--controlled-server", "local",
                "--timeout", "30",
            ]
            good_dir = root / "good"
            subprocess.run(
                [*base, "--max-transfer-gib", "1", "--run-dir", str(good_dir)],
                cwd=ROOT,
                check=True,
                capture_output=True,
                text=True,
            )
            with (good_dir / "server-metering.csv").open(newline="") as handle:
                metering = list(csv.DictReader(handle))
            total = int(metering[0]["server_transferred_bytes"])
            self.assertGreater(total, 0)
            budget_bytes = max(1, total // 2)
            budget_gib = f"{budget_bytes / (1 << 30):.15f}"
            bad_dir = root / "bad"
            result = subprocess.run(
                [*base, "--max-transfer-gib", budget_gib, "--run-dir", str(bad_dir)],
                cwd=ROOT,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, result.returncode)
            failed = json.loads((bad_dir / "manifest.json").read_text())
            self.assertEqual("failed", failed["status"])
            self.assertTrue(failed.get("error"))

    def test_proxy_controlled_smoke_with_shared_cache_matches_and_meters(self):
        from python.osm_controlled_server import ControlledRangeServer

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "osm.parquet"
            generate(fixture)
            workload = root / "smoke.csv"
            workload.write_text(
                "name,minx,miny,maxx,maxy,region,density,scale,theme\n"
                "fixture-small,1.5,1.5,2.5,2.5,test,test,1,\n"
            )
            run_dir = root / "run"
            cache_dir = root / "upstream-cache"
            readers = ["duckdb", "duckdb-arrow"]
            java25 = Path(os.environ.get("JAVA25_HOME", Path.home() / ".sdkman/candidates/java/25.0.2-tem")) / "bin/java"
            java17 = Path(os.environ.get("JAVA17_HOME", "/usr/lib/jvm/java-17-openjdk-amd64")) / "bin/java"
            if (
                java25.exists()
                and java17.exists()
                and (ROOT / "java/target/classpath.txt").is_file()
                and (ROOT / "java-parquet/target/classpath.txt").is_file()
            ):
                readers += ["parquetry", "parquet-java"]
            with ControlledRangeServer(root=root, etag='"proxy-smoke-v1"') as upstream:
                environment = os.environ.copy()
                environment["OSM_UPSTREAM_CACHE_DIR"] = str(cache_dir)
                environment["OSM_UPSTREAM_CACHE_BYTES"] = str(64 << 20)
                command = [
                    "uv", "run", "--frozen", "python", "scripts/run-osm.py", "smoke",
                    "--url", upstream.url("osm.parquet"),
                    "--readers", ",".join(readers),
                    "--workload", str(workload),
                    "--operation", "features",
                    "--repeats", "2",
                    "--warmups", "0",
                    "--cache-profile", "cache-off",
                    "--controlled-server", "proxy",
                    "--run-dir", str(run_dir),
                ]
                subprocess.run(command, cwd=ROOT, check=True, env=environment)
            manifest = json.loads((run_dir / "manifest.json").read_text())
            self.assertEqual("complete", manifest["status"])
            cache_plan = manifest["plan"]["controlled_server"]["upstream_cache"]
            self.assertTrue(cache_plan["enabled"])
            self.assertEqual("disk", cache_plan["mode"])
            self.assertEqual(0, manifest["validation"]["mismatches"])
            with (run_dir / "server-metering.csv").open(newline="") as handle:
                metering = list(csv.DictReader(handle))
            self.assertEqual(readers, [row["reader"] for row in metering])
            for row in metering:
                self.assertNotEqual("mismatch", row["request_reconciliation"])
                self.assertNotEqual("mismatch", row["byte_reconciliation"])
                self.assertGreater(int(row["server_http_requests"]), 0)
                self.assertGreater(int(row["server_transferred_bytes"]), 0)
            self.assertGreater(
                sum(int(row["server_upstream_cache_hits"]) for row in metering), 0
            )
            with (run_dir / "trials.csv").open(newline="") as handle:
                trials = list(csv.DictReader(handle))
            for row in trials:
                for field in (
                    "server_http_requests",
                    "server_requested_bytes",
                    "server_transferred_bytes",
                    "server_upstream_requests",
                    "server_upstream_bytes",
                    "server_upstream_cache_hits",
                    "server_upstream_cache_misses",
                    "server_upstream_cache_waits",
                ):
                    self.assertNotEqual("", row.get(field), (field, row))
                    self.assertIsNotNone(row.get(field), (field, row))
            fairness = manifest["upstream_cache_fairness"]
            self.assertEqual("enabled", fairness["control"])
            self.assertGreater(fairness["measured_rows"], 0)
            self.assertGreater(fairness["upstream_cache_hits_total"], 0)
            self.assertFalse(fairness["clean"])
            self.assertGreater(fairness["contaminated_rows"], 0)
            self.assertGreater(fairness["upstream_cache_misses_total"], 0)
            self.assertTrue(
                any(
                    "Upstream-origin cache contamination" in item
                    for item in manifest["limitations"]
                )
            )


if __name__ == "__main__":
    unittest.main()
