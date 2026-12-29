import csv
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from python.osm_duckdb_bench import connect, query
from tests.fixtures.generate_osm_fixture import generate

ROOT = Path(__file__).parents[1]


class OsmJavaEnginesTest(unittest.TestCase):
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
        cls.java17 = (
            Path(os.environ.get("JAVA17_HOME", "/usr/lib/jvm/java-17-openjdk-amd64"))
            / "bin/java"
        )
        required = [
            cls.java25,
            cls.java17,
            ROOT / "java/target/classpath.txt",
            ROOT / "java-parquet/target/classpath.txt",
        ]
        if not all(path.exists() for path in required):
            raise unittest.SkipTest("run make osm-build first")

    def test_ids_features_and_thematic_match_duckdb(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fixture = root / "osm.parquet"
            generate(fixture)
            workload = root / "work.csv"
            workload.write_text(
                "name,minx,miny,maxx,maxy,region,density,scale,theme\nfixture,0,0,3,3,test,test,3,secondary_roads\n"
            )
            con = connect()
            expected_ids = query(
                con, str(fixture), (0, 0, 3, 3), "ids", "secondary_roads"
            )
            expected_features = query(
                con, str(fixture), (0, 0, 3, 3), "features", "secondary_roads"
            )
            expected_theme = query(
                con, str(fixture), (0, 0, 3, 3), "thematic", "secondary_roads"
            )
            con.close()
            self.assertGreater(int(expected_ids["rows"]), 0)
            for operation, expected in (
                ("ids", expected_ids),
                ("features", expected_features),
                ("thematic", expected_theme),
            ):
                for engine, command in self.commands(fixture, workload, operation):
                    result = subprocess.run(
                        command, cwd=ROOT, text=True, capture_output=True, check=True
                    )
                    row = next(
                        csv.reader(
                            line
                            for line in result.stdout.splitlines()
                            if line and not line.startswith("#")
                        )
                    )
                    self.assertEqual(str(expected["rows"]), row[8], engine)
                    self.assertEqual(expected["id_hash"], row[9], engine)
                    self.assertEqual(expected["content_hash"] or "", row[10], engine)
            parquetry = self.commands(fixture, workload, "features")[0][1]
            parquetry[-3] = "1"
            parquetry[-2] = "on"
            parquetry.extend(["10000000", "1000000"])
            result = subprocess.run(
                parquetry, cwd=ROOT, text=True, capture_output=True, check=True
            )
            row = next(csv.reader(result.stdout.splitlines()))
            self.assertEqual("0", row[16])
            self.assertGreater(int(row[18]), 0)

    def commands(self, fixture, workload, operation):
        parquetry_cp = f"java/target/classes:{(ROOT / 'java/target/classpath.txt').read_text().strip()}"
        parquet_java_cp = f"java-parquet/target/classes:{(ROOT / 'java-parquet/target/classpath.txt').read_text().strip()}"
        return [
            (
                "parquetry",
                [
                    str(self.java25),
                    "--enable-preview",
                    "--enable-native-access=ALL-UNNAMED",
                    "-cp",
                    parquetry_cp,
                    "dev.geoverse.bench.OsmParquetryBench",
                    str(fixture),
                    str(workload),
                    operation,
                    "1",
                    "0",
                    "off",
                    "10000000",
                ],
            ),
            (
                "parquet-java",
                [
                    str(self.java17),
                    "-cp",
                    parquet_java_cp,
                    "dev.geoverse.bench.OsmParquetJavaBench",
                    str(fixture),
                    str(workload),
                    operation,
                    "1",
                    "0",
                ],
            ),
        ]
