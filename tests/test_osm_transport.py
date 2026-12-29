import csv
import http.server
import io
import os
import socketserver
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path

from python.osm_duckdb_bench import connect, query
from tests.fixtures.generate_osm_fixture import generate

ROOT = Path(__file__).parents[1]


class FixtureHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    data = b""
    etag = '"fixture-v1"'
    events = []
    lock = threading.Lock()

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.data)))
        self.send_header("ETag", self.etag)
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):
        if self.headers.get("If-Match") != self.etag:
            self.send_response(412)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        match = self.headers.get("Range", "")
        if not match.startswith("bytes=") or "-" not in match:
            self.send_response(416)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start_text, end_text = match.removeprefix("bytes=").split("-", 1)
        start, end = int(start_text), int(end_text)
        body = self.data[start : end + 1]
        with self.lock:
            self.events.append(
                {"range": match, "status": 206, "bytes": len(body)}
            )
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(self.data)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ThreadingHTTP(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class OsmTransportIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.java25 = (
            Path(
                os.environ.get(
                    "JAVA25_HOME", Path.home() / ".sdkman/candidates/java/25.0.2-tem"
                )
            )
            / "bin/java"
        )
        cls.classpath_file = ROOT / "java/target/classpath.txt"
        cls.classes = ROOT / "java/target/classes"
        cls.test_classes = ROOT / "java/target/test-classes"
        required = [
            cls.java25,
            cls.classpath_file,
            cls.classes,
            cls.test_classes / "dev/geoverse/bench/OsmHttpRangeReaderProbe.class",
        ]
        if not all(path.exists() for path in required):
            raise unittest.SkipTest("run make osm-build first")
        cls.directory = tempfile.TemporaryDirectory()
        cls.temp = Path(cls.directory.name)
        cls.fixture = cls.temp / "fixture.parquet"
        generate(cls.fixture)
        FixtureHandler.data = cls.fixture.read_bytes()
        FixtureHandler.events = []
        FixtureHandler.lock = threading.Lock()
        cls.server = ThreadingHTTP(("127.0.0.1", 0), FixtureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/fixture.parquet"
        cls.workload = cls.temp / "workload.csv"
        cls.workload.write_text(
            "name,minx,miny,maxx,maxy,region,density,scale,theme\n"
            "fixture,0,0,30,30,test,test,3,secondary_roads\n"
        )
        cls.java_common = [
            str(cls.java25),
            "-Xmx1g",
            "--enable-preview",
            "--enable-native-access=ALL-UNNAMED",
        ]
        cls.classpath = (
            f"{cls.test_classes}:{cls.classes}:{cls.classpath_file.read_text().strip()}"
        )
        con = connect()
        cls.expected = query(
            con, str(cls.fixture), (0, 0, 30, 30), "features", "secondary_roads"
        )
        con.close()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.directory.cleanup()

    def setUp(self):
        with FixtureHandler.lock:
            FixtureHandler.events.clear()

    def run_probe(self):
        result = subprocess.run(
            [*self.java_common, "-cp", self.classpath,
             "dev.geoverse.bench.OsmHttpRangeReaderProbe"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        self.assertIn("ALL PASSED", result.stdout)

    def run_benchmark(
        self,
        profile,
        *,
        gap,
        maximum,
        parallelism,
        cache_mode="off",
        repeats=1,
        cache_bytes=0,
        cache_max_read_bytes=0,
    ):
        command = [
            *self.java_common,
            "-cp",
            f"{self.classes}:{self.classpath_file.read_text().strip()}",
            "dev.geoverse.bench.OsmParquetryBench",
            self.url,
            str(self.workload),
            "features",
            str(repeats),
            "0",
            cache_mode,
            str(1 << 30),
            str(cache_bytes),
            str(cache_max_read_bytes),
            profile,
            str(gap),
            str(maximum),
            str(parallelism),
        ]
        result = subprocess.run(
            command, cwd=ROOT, text=True, capture_output=True, check=True
        )
        rows = list(csv.reader(io.StringIO(result.stdout)))
        for row in rows:
            self.assertEqual(40, len(row), row)
            self.assertEqual(str(self.expected["rows"]), row[8])
            self.assertEqual(self.expected["id_hash"], row[9])
            self.assertEqual(self.expected["content_hash"], row[10])
        return rows

    def server_stats(self):
        with FixtureHandler.lock:
            events = list(FixtureHandler.events)
        return len(events), sum(event["bytes"] for event in events)

    def footer_stats(self, profile, **options):
        """Measure HTTP traffic made while opening the Parquet footer.

        The benchmark resets its transport counters per query, so query rows
        exclude the initial footer fetch. The offline fixture separates that
        fixed setup traffic from query traffic by opening the dataset without
        running a query.
        """
        with FixtureHandler.lock:
            FixtureHandler.events.clear()
        self.run_benchmark(
            profile,
            gap=options.get("gap", 0),
            maximum=options.get("maximum", 0),
            parallelism=options.get("parallelism", 1),
            cache_mode=options.get("cache_mode", "off"),
            repeats=0,
            cache_bytes=options.get("cache_bytes", 0),
            cache_max_read_bytes=options.get("cache_max_read_bytes", 0),
        )
        return self.server_stats()

    def clear_events(self):
        with FixtureHandler.lock:
            FixtureHandler.events.clear()

    def test_java_transport_probe(self):
        self.run_probe()

    def test_single_sequential_counts_match_wire(self):
        footer_requests, footer_bytes = self.footer_stats("single-sequential")
        self.clear_events()
        rows = self.run_benchmark(
            "single-sequential", gap=0, maximum=0, parallelism=1
        )
        self.assertEqual(1, len(rows))
        row = rows[0]
        requests, transferred = self.server_stats()
        requests -= footer_requests
        transferred -= footer_bytes
        self.assertGreater(requests, 0)
        self.assertEqual(requests, int(row[16]))
        self.assertEqual(transferred, int(row[17]))
        self.assertEqual("single-sequential", row[22])
        self.assertEqual(0, int(row[30]))
        self.assertEqual(0, int(row[31]))
        self.assertEqual(int(row[28]), requests)
        self.assertEqual(int(row[29]), transferred)
        self.assertEqual(0, int(row[18]))

    def test_coalesced_reduces_http_requests_and_keeps_results(self):
        footer_requests, footer_bytes = self.footer_stats("single-sequential")
        self.clear_events()
        single = self.run_benchmark(
            "single-sequential", gap=0, maximum=0, parallelism=1
        )[0]
        single_requests = self.server_stats()[0] - footer_requests
        footer_requests, footer_bytes = self.footer_stats(
            "coalesced", gap=65536, maximum=4 << 20, parallelism=1
        )
        self.clear_events()
        coalesced = self.run_benchmark(
            "coalesced", gap=65536, maximum=4 << 20, parallelism=1
        )[0]
        coalesced_requests, coalesced_bytes = self.server_stats()
        coalesced_requests -= footer_requests
        coalesced_bytes -= footer_bytes
        self.assertLessEqual(coalesced_requests, single_requests)
        self.assertEqual(coalesced_requests, int(coalesced[16]))
        self.assertEqual(coalesced_bytes, int(coalesced[17]))
        self.assertEqual("coalesced", coalesced[22])
        self.assertEqual(65536, int(coalesced[23]))
        self.assertEqual(4 << 20, int(coalesced[24]))
        self.assertEqual(1, int(coalesced[25]))
        self.assertEqual(int(single[28]), int(coalesced[28]))
        self.assertEqual(int(single[29]), int(coalesced[29]))
        self.assertGreaterEqual(int(coalesced[30]), 1)
        self.assertGreaterEqual(int(coalesced[31]), 0)
        self.assertEqual(single[9], coalesced[9])
        self.assertEqual(single[10], coalesced[10])

    def test_parquetry_budget_is_cumulative_across_repeats(self):
        footer_requests, footer_bytes = self.footer_stats("single-sequential")
        self.clear_events()
        baseline = self.run_benchmark(
            "single-sequential", gap=0, maximum=0, parallelism=1, repeats=1
        )
        query_bytes = int(baseline[0][17])
        self.assertGreater(query_bytes, 0)
        budget = footer_bytes + query_bytes + max(1, query_bytes // 2)
        self.clear_events()
        failed = subprocess.run(
            [
                *self.java_common,
                "-cp",
                f"{self.classes}:{self.classpath_file.read_text().strip()}",
                "dev.geoverse.bench.OsmParquetryBench",
                self.url,
                str(self.workload),
                "features",
                "2",
                "0",
                "off",
                str(budget),
                "0",
                "0",
                "single-sequential",
                "0",
                "0",
                "1",
            ],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(0, failed.returncode)
        self.assertIn("transfer budget exceeded", failed.stderr)
        completed = [line for line in failed.stdout.splitlines() if line.strip()]
        self.assertEqual(1, len(completed))

    def test_parquet_java_budget_is_cumulative_across_repeats(self):
        java17 = (
            Path(
                os.environ.get(
                    "JAVA17_HOME", "/usr/lib/jvm/java-17-openjdk-amd64"
                )
            )
            / "bin/java"
        )
        classpath_file = ROOT / "java-parquet/target/classpath.txt"
        classes = ROOT / "java-parquet/target/classes"
        if not all(path.exists() for path in (java17, classpath_file, classes)):
            raise unittest.SkipTest("run make osm-build first")
        command = [
            str(java17),
            "-cp",
            f"{classes}:{classpath_file.read_text().strip()}",
            "dev.geoverse.bench.OsmParquetJavaBench",
            self.url,
            str(self.workload),
            "features",
        ]
        self.clear_events()
        subprocess.run(
            [*command, "0", "0"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        footer_bytes = self.server_stats()[1]
        self.clear_events()
        baseline = subprocess.run(
            [*command, "1", "0", str(1 << 30)],
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        baseline_rows = [
            line for line in baseline.stdout.splitlines() if line.strip()
        ]
        self.assertEqual(1, len(baseline_rows))
        baseline_row = next(csv.reader(baseline_rows))
        query_bytes = int(baseline_row[17])
        self.assertGreater(query_bytes, 0)
        budget = footer_bytes + query_bytes + max(1, query_bytes // 2)
        self.clear_events()
        failed = subprocess.run(
            [*command, "2", "0", str(budget)],
            cwd=ROOT,
            text=True,
            capture_output=True,
        )
        self.assertNotEqual(0, failed.returncode)
        self.assertIn("transfer budget exceeded", failed.stderr)
        completed = [line for line in failed.stdout.splitlines() if line.strip()]
        self.assertEqual(1, len(completed))

    def test_cache_on_repeats_reuse_cached_ranges(self):
        options = dict(
            gap=65536,
            maximum=4 << 20,
            parallelism=8,
            cache_mode="on",
            cache_bytes=2 << 30,
            cache_max_read_bytes=512 << 20,
        )
        footer_requests, footer_bytes = self.footer_stats(
            "coalesced-parallel-8", **options
        )
        self.clear_events()
        rows = self.run_benchmark("coalesced-parallel-8", repeats=2, **options)
        self.assertEqual(2, len(rows))
        first, second = rows
        requests, transferred = self.server_stats()
        requests -= footer_requests
        transferred -= footer_bytes
        self.assertEqual(requests, int(first[16]) + int(second[16]))
        self.assertEqual(transferred, int(first[17]) + int(second[17]))
        self.assertEqual("coalesced-parallel-8", first[22])
        self.assertEqual(65536, int(first[23]))
        self.assertEqual(4 << 20, int(first[24]))
        self.assertEqual(8, int(first[25]))
        self.assertGreater(int(first[19]), 0)
        self.assertGreater(int(second[18]), 0)
        self.assertLessEqual(int(second[16]), int(first[16]))
        self.assertLessEqual(int(second[17]), int(first[17]))
        self.assertGreater(int(first[16]), 0)


if __name__ == "__main__":
    unittest.main()
