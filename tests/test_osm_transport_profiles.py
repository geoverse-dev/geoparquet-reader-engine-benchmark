import unittest

from python.osm_transport import resolve_transport_profile


class TransportProfileTest(unittest.TestCase):
    def test_default_is_legacy_single_sequential(self):
        profile = resolve_transport_profile()
        self.assertEqual("single-sequential", profile.name)
        self.assertFalse(profile.coalesce)
        self.assertEqual(0, profile.gap_bytes)
        self.assertEqual(0, profile.max_bytes)
        self.assertEqual(1, profile.parallelism)

    def test_coalesced_profiles_share_generic_defaults(self):
        coalesced = resolve_transport_profile("coalesced")
        self.assertTrue(coalesced.coalesce)
        self.assertEqual(64 * 1024, coalesced.gap_bytes)
        self.assertEqual(4 * 1024 * 1024, coalesced.max_bytes)
        self.assertEqual(1, coalesced.parallelism)

        parallel = resolve_transport_profile("coalesced-parallel")
        self.assertEqual(8, parallel.parallelism)
        self.assertEqual("coalesced-parallel", parallel.name)

        named = resolve_transport_profile("coalesced-parallel-3")
        self.assertEqual(3, named.parallelism)
        self.assertEqual("coalesced-parallel-3", named.name)

    def test_overrides_are_recorded(self):
        profile = resolve_transport_profile(
            "coalesced-parallel-4",
            gap_bytes=1024,
            max_bytes=2048,
            parallelism=2,
        )
        self.assertEqual(1024, profile.gap_bytes)
        self.assertEqual(2048, profile.max_bytes)
        self.assertEqual(2, profile.parallelism)

    def test_invalid_profiles_and_overrides_fail(self):
        with self.assertRaises(ValueError):
            resolve_transport_profile("unknown")
        with self.assertRaises(ValueError):
            resolve_transport_profile("coalesced-parallel-0")
        with self.assertRaises(ValueError):
            resolve_transport_profile("coalesced", gap_bytes=-1)
        with self.assertRaises(ValueError):
            resolve_transport_profile("coalesced", max_bytes=0)
        with self.assertRaises(ValueError):
            resolve_transport_profile("coalesced-parallel-2", parallelism=0)
        with self.assertRaises(ValueError):
            resolve_transport_profile("single-sequential", gap_bytes=1)
        with self.assertRaises(ValueError):
            resolve_transport_profile("single-sequential", max_bytes=1)
        with self.assertRaises(ValueError):
            resolve_transport_profile("single-sequential", parallelism=2)


if __name__ == "__main__":
    unittest.main()
