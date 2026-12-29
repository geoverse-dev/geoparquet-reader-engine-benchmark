"""Shared snapshot identity helpers for single and matrix OSM runs."""

from __future__ import annotations

import dataclasses
import datetime as dt
from pathlib import Path
from urllib.parse import unquote, urlsplit

from python.osm_http import RangeClient, Snapshot


def source_kind(value):
    parsed = urlsplit(value)
    if parsed.scheme in {"http", "https"}:
        return "remote", None
    if parsed.scheme == "file":
        return "local", Path(unquote(parsed.path)).resolve()
    return "local", Path(value).resolve()


def local_snapshot(path):
    path = Path(path).resolve()
    stat = path.stat()
    return Snapshot(
        str(path),
        str(path),
        stat.st_size,
        None,
        dt.datetime.fromtimestamp(stat.st_mtime, dt.UTC).isoformat(),
    )


def probe_snapshot(url, *, timeout=60.0, budget_bytes=1 << 20):
    kind, path = source_kind(url)
    if kind == "local":
        if not path.is_file():
            raise FileNotFoundError(f"local dataset not found: {path}")
        return local_snapshot(path)
    return RangeClient(
        url,
        budget_bytes=max(16, int(budget_bytes)),
        timeout=timeout,
    ).probe()


def snapshot_identity(snapshot):
    if isinstance(snapshot, Snapshot):
        return dataclasses.asdict(snapshot)
    return {
        "url": snapshot.get("url"),
        "resolved_url": snapshot.get("resolved_url"),
        "size": int(snapshot["size"]),
        "etag": snapshot.get("etag"),
        "last_modified": snapshot.get("last_modified"),
    }


def snapshot_validators(snapshot):
    data = snapshot_identity(snapshot)
    return {
        "size": int(data["size"]),
        "etag": data.get("etag"),
        "last_modified": data.get("last_modified"),
    }


def snapshot_matches(snapshot, pinned):
    return snapshot_validators(snapshot) == snapshot_validators(pinned)
