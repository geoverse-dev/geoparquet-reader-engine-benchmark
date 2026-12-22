import tempfile
import unittest
from pathlib import Path

import duckdb
import pyarrow.parquet as pq

from python.osm_query_contract import BBOX_SQL_PREDICATE
from tests.fixtures.generate_osm_fixture import generate


class OsmFixtureTest(unittest.TestCase):
    def test_schema_groups_and_valid_bbox_semantics(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / "osm.parquet"
            generate(fixture)
            parquet = pq.ParquetFile(fixture)
            self.assertGreaterEqual(parquet.metadata.num_row_groups, 2)
            self.assertIn("double", str(parquet.schema_arrow.field("bbox")).lower())
            con = duckdb.connect(":memory:")
            rows = con.execute(
                f"SELECT osm_type,osm_id FROM read_parquet(?) WHERE {BBOX_SQL_PREDICATE}",
                [str(fixture), 3.0, 0.0, 3.0, 0.0],
            ).fetchall()
            con.close()
            self.assertCountEqual(rows, [("node", 1), ("way", 1), ("node", -7)])
