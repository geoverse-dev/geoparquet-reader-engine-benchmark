"""Versioned profile definitions for the controlled OSM reader benchmark.

Cache profiles are generic engine policies. ``cache-off``/``cache-on`` are the
explicit matched-profile arms; ``native-default`` leaves DuckDB cache settings
untouched and uses the Parquetry adapter's default bounded cache.
"""

from __future__ import annotations

from dataclasses import dataclass

PROFILE_SCHEMA_VERSION = 1
CACHE_PROFILES = ("cache-off", "cache-on", "native-default")
CONFIGURATION_ARMS = ("matched-profile", "native-default")

DUCKDB_CACHE_SETTINGS = {
    "cache-off": {
        "enable_external_file_cache": "false",
        "enable_http_metadata_cache": "false",
        "parquet_metadata_cache": "false",
        "validate_external_file_cache": "VALIDATE_ALL",
        "httpfs_connection_caching": "true",
    },
    "cache-on": {
        "enable_external_file_cache": "true",
        "enable_http_metadata_cache": "true",
        "parquet_metadata_cache": "true",
        "validate_external_file_cache": "NO_VALIDATION",
        "httpfs_connection_caching": "true",
    },
    "native-default": {},
}


@dataclass(frozen=True)
class CacheProfile:
    name: str
    configuration_arm: str
    parquetry_cache_mode: str
    duckdb_settings: dict[str, str]


def normalize_cache_profile(name: str | None) -> str:
    value = (name or "native-default").strip().lower()
    aliases = {"off": "cache-off", "on": "cache-on", "default": "native-default"}
    value = aliases.get(value, value)
    if value not in CACHE_PROFILES:
        raise ValueError(
            f"unknown cache profile: {name!r}; expected one of {CACHE_PROFILES}"
        )
    return value


def resolve_cache_profile(name: str | None = None) -> CacheProfile:
    resolved = normalize_cache_profile(name)
    if resolved == "native-default":
        return CacheProfile(
            name=resolved,
            configuration_arm="native-default",
            parquetry_cache_mode="on",
            duckdb_settings={},
        )
    return CacheProfile(
        name=resolved,
        configuration_arm="matched-profile",
        parquetry_cache_mode="on" if resolved == "cache-on" else "off",
        duckdb_settings=dict(DUCKDB_CACHE_SETTINGS[resolved]),
    )


def cache_profile_metadata(profile: CacheProfile, *, cache_bytes: int,
                           cache_max_read_bytes: int) -> dict[str, object]:
    return {
        "name": profile.name,
        "configuration_arm": profile.configuration_arm,
        "parquetry_cache_mode": profile.parquetry_cache_mode,
        "parquetry_cache_bytes": cache_bytes,
        "parquetry_cache_max_read_bytes": cache_max_read_bytes,
        "duckdb_settings": profile.duckdb_settings,
        "duckdb_settings_scope": (
            "not_applied_native_default"
            if not profile.duckdb_settings
            else "explicit_session_settings"
        ),
    }
