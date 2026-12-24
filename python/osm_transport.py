"""Resolve explicit HTTP Range transport profiles for the OSM benchmark."""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_GAP_BYTES = 64 * 1024
DEFAULT_MAX_BYTES = 4 * 1024 * 1024
DEFAULT_PARALLELISM = 8


@dataclass(frozen=True)
class TransportProfile:
    name: str
    coalesce: bool
    gap_bytes: int
    max_bytes: int
    parallelism: int


def resolve_transport_profile(
    name: str | None = None,
    *,
    gap_bytes: int | None = None,
    max_bytes: int | None = None,
    parallelism: int | None = None,
) -> TransportProfile:
    profile = (name or "single-sequential").strip()
    if profile == "single-sequential":
        coalesce, gap, maximum, workers = False, 0, 0, 1
    elif profile == "coalesced":
        coalesce, gap, maximum, workers = True, DEFAULT_GAP_BYTES, DEFAULT_MAX_BYTES, 1
    elif profile == "coalesced-parallel":
        coalesce, gap, maximum, workers = (
            True,
            DEFAULT_GAP_BYTES,
            DEFAULT_MAX_BYTES,
            DEFAULT_PARALLELISM,
        )
    elif profile.startswith("coalesced-parallel-"):
        suffix = profile.removeprefix("coalesced-parallel-")
        try:
            parsed = int(suffix)
        except ValueError as failure:
            raise ValueError(f"invalid transport profile: {profile}") from failure
        if parsed < 1:
            raise ValueError("parallelism in transport profile must be >= 1")
        coalesce, gap, maximum, workers = (
            True,
            DEFAULT_GAP_BYTES,
            DEFAULT_MAX_BYTES,
            parsed,
        )
    else:
        raise ValueError(f"unknown transport profile: {profile}")
    if gap_bytes is not None:
        gap = gap_bytes
    if max_bytes is not None:
        maximum = max_bytes
    if parallelism is not None:
        workers = parallelism
    if not coalesce and (gap != 0 or maximum != 0 or workers != 1):
        raise ValueError(
            "single-sequential does not accept coalescing or parallelism overrides"
        )
    if gap < 0:
        raise ValueError("coalesce gap must be >= 0")
    if coalesce and maximum <= 0:
        raise ValueError("coalesce max bytes must be > 0")
    if workers < 1:
        raise ValueError("parallelism must be >= 1")
    return TransportProfile(profile, coalesce, gap, maximum, workers)
