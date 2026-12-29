import unittest

from python.osm_profiles import (
    cache_profile_metadata,
    normalize_cache_profile,
    resolve_cache_profile,
)


class OsmProfilesTest(unittest.TestCase):
    def test_matched_cache_profiles_are_explicit(self):
        off = resolve_cache_profile("cache-off")
        on = resolve_cache_profile("cache-on")
        self.assertEqual("matched-profile", off.configuration_arm)
        self.assertEqual("matched-profile", on.configuration_arm)
        self.assertEqual("off", off.parquetry_cache_mode)
        self.assertEqual("on", on.parquetry_cache_mode)
        self.assertEqual("false", off.duckdb_settings["enable_external_file_cache"])
        self.assertEqual("true", on.duckdb_settings["enable_external_file_cache"])
        self.assertNotEqual(off.duckdb_settings, on.duckdb_settings)

    def test_native_default_does_not_apply_duckdb_cache_settings(self):
        default = resolve_cache_profile("native-default")
        self.assertEqual("native-default", default.configuration_arm)
        self.assertEqual({}, default.duckdb_settings)
        self.assertEqual("on", default.parquetry_cache_mode)
        metadata = cache_profile_metadata(
            default, cache_bytes=100, cache_max_read_bytes=50
        )
        self.assertEqual("not_applied_native_default", metadata["duckdb_settings_scope"])

    def test_aliases_and_invalid_names(self):
        self.assertEqual("cache-off", normalize_cache_profile("off"))
        self.assertEqual("cache-on", normalize_cache_profile("on"))
        self.assertEqual("native-default", normalize_cache_profile("default"))
        with self.assertRaises(ValueError):
            resolve_cache_profile("sometimes")


if __name__ == "__main__":
    unittest.main()
