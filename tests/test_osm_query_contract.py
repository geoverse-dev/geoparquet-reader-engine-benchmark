import math
import unittest

from python.osm_query_contract import (
    BBOX_SQL_PREDICATE,
    CONTRACT_VERSION,
    content_multiset_hash,
    encode_identity,
    encode_row,
    validate_window,
)


class OsmContractTest(unittest.TestCase):
    def test_contract_is_double_and_separate(self):
        self.assertEqual("osm-bbox-v1", CONTRACT_VERSION)
        self.assertEqual(4, BBOX_SQL_PREDICATE.count("CAST(? AS DOUBLE)"))
        self.assertIn("isfinite", BBOX_SQL_PREDICATE)

    def test_composite_identity_and_signed_int64(self):
        self.assertNotEqual(encode_identity("node", 1), encode_identity("way", 1))
        encode_identity("relation", -(1 << 63))
        with self.assertRaises(ValueError):
            encode_identity("node", 1 << 63)

    def test_canonical_tags_nan_zero_and_order(self):
        a = encode_row(
            "node",
            1,
            b"wkb",
            {"xmin": -0.0, "ymin": math.nan, "xmax": 1.0, "ymax": 2.0},
            {"b": "2", "a": "1"},
        )
        b = encode_row(
            "node",
            1,
            b"wkb",
            {"xmin": 0.0, "ymin": float("nan"), "xmax": 1.0, "ymax": 2.0},
            {"a": "1", "b": "2"},
        )
        self.assertEqual(a, b)
        rows = [
            (
                "node",
                1,
                b"wkb",
                {"xmin": 0.0, "ymin": math.nan, "xmax": 1.0, "ymax": 2.0},
                {"a": "1"},
            ),
            ("way", 1, None, None, None),
        ]
        self.assertEqual(
            content_multiset_hash(rows), content_multiset_hash(reversed(rows))
        )

    def test_window_validation(self):
        self.assertEqual((-1.0, -2.0, 3.0, 4.0), validate_window(-1, -2, 3, 4))
        for bad in ((0, 0, -1, 1), (0, -91, 1, 1), (0, 0, math.inf, 1)):
            with self.assertRaises(ValueError):
                validate_window(*bad)
