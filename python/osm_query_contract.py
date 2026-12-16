"""Canonical OSM query/validation contract, deliberately separate from bbox-v1."""

import hashlib
import math
import struct

CONTRACT_VERSION = "osm-bbox-v1"
BBOX_SQL_PREDICATE = (
    "bbox.xmin <= CAST(? AS DOUBLE) AND bbox.xmax >= CAST(? AS DOUBLE) "
    "AND bbox.ymin <= CAST(? AS DOUBLE) AND bbox.ymax >= CAST(? AS DOUBLE) "
    "AND isfinite(bbox.xmin) AND isfinite(bbox.ymin) "
    "AND isfinite(bbox.xmax) AND isfinite(bbox.ymax) "
    "AND bbox.xmin <= bbox.xmax AND bbox.ymin <= bbox.ymax"
)


def _nullable(payload):
    return (
        b"\x00"
        if payload is None
        else b"\x01" + struct.pack(">Q", len(payload)) + payload
    )


def _text(value):
    return _nullable(None if value is None else str(value).encode("utf-8"))


def encode_identity(osm_type, osm_id):
    if osm_id is not None and not -(1 << 63) <= int(osm_id) < (1 << 63):
        raise ValueError("osm_id is outside signed int64")
    return _text(osm_type) + (
        b"\x00" if osm_id is None else b"\x01" + struct.pack(">q", int(osm_id))
    )


def _double(value):
    if value is None:
        return b"\x00"
    value = float(value)
    if math.isnan(value):
        bits = 0x7FF8000000000000
    else:
        if value == 0.0:
            value = 0.0
        bits = struct.unpack(">Q", struct.pack(">d", value))[0]
    return b"\x01" + struct.pack(">Q", bits)


def _tags(tags):
    if tags is None:
        return b"\x00"
    items = list(tags.items()) if hasattr(tags, "items") else list(tags)
    encoded = [
        (
            b"" if key is None else str(key).encode("utf-8"),
            _text(key),
            _text(value),
        )
        for key, value in items
    ]
    encoded.sort(key=lambda item: item[0])
    if any(encoded[i][0] == encoded[i - 1][0] for i in range(1, len(encoded))):
        raise ValueError("duplicate tag key")
    return (
        b"\x01"
        + struct.pack(">Q", len(encoded))
        + b"".join(key + value for _, key, value in encoded)
    )


def encode_row(osm_type, osm_id, geometry=None, bbox=None, tags=None):
    out = bytearray(b"OSM1" + encode_identity(osm_type, osm_id))
    out.extend(_nullable(geometry))
    if bbox is None:
        out.extend(b"\x00")
    else:
        out.extend(b"\x01")
        out.extend(
            b"".join(_double(bbox.get(k)) for k in ("xmin", "ymin", "xmax", "ymax"))
        )
    out.extend(_tags(tags))
    return bytes(out)


def multiset_hash(encoded_rows):
    digest = hashlib.sha256()
    for row in sorted(encoded_rows):
        digest.update(struct.pack(">Q", len(row)))
        digest.update(row)
    return digest.hexdigest()


def identity_multiset_hash(rows):
    return multiset_hash(encode_identity(*row) for row in rows)


def content_multiset_hash(rows):
    return multiset_hash(encode_row(*row) for row in rows)


def validate_window(minx, miny, maxx, maxy):
    values = tuple(map(float, (minx, miny, maxx, maxy)))
    if (
        not all(map(math.isfinite, values))
        or values[0] > values[2]
        or values[1] > values[3]
    ):
        raise ValueError("bbox must be finite and non-inverted")
    if values[0] < -180 or values[2] > 180 or values[1] < -90 or values[3] > 90:
        raise ValueError("bbox is outside WGS84 longitude/latitude bounds")
    if values[0] > values[2]:
        raise ValueError("antimeridian windows are not supported by osm-bbox-v1")
    return values
