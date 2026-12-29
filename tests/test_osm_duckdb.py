import tempfile
import threading
import unittest
from pathlib import Path

from python.osm_duckdb_bench import connect, query, run_with_query_timeout
from tests.fixtures.generate_osm_fixture import generate


class OsmDuckDbTest(unittest.TestCase):
    def test_ids_features_themes_and_arrow_agree(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "osm.parquet"
            generate(fixture)
            con = connect()
            window = (0, 0, 3, 3)
            ids = query(con, str(fixture), window, "ids")
            rows = query(con, str(fixture), window, "features")
            arrow = query(con, str(fixture), window, "features", arrow=True)
            themed = query(con, str(fixture), window, "thematic", "secondary_roads")
            con.close()
        self.assertEqual(3, ids["rows"])
        self.assertEqual(ids["id_hash"], rows["id_hash"])
        self.assertEqual(rows["content_hash"], arrow["content_hash"])
        self.assertEqual(1, themed["rows"])

    def test_query_timeout_interrupts_only_slow_query(self):
        interrupted = threading.Event()

        class StubConnection:
            def interrupt(self):
                interrupted.set()

        def slow_action():
            if not interrupted.wait(2):
                return "late"
            raise RuntimeError("interrupted")

        con = StubConnection()
        with self.assertRaises(TimeoutError):
            run_with_query_timeout(con, 0.01, slow_action)
        self.assertTrue(interrupted.is_set())
        self.assertEqual(
            "ok", run_with_query_timeout(con, 5.0, lambda: "ok")
        )
