"""Bounded, conditional HTTP Range access for the public OSM object."""

from __future__ import annotations

import dataclasses
import re
import time
import urllib.error
import urllib.request


class RangeError(RuntimeError):
    pass


class BudgetExceeded(RangeError):
    pass


@dataclasses.dataclass(frozen=True)
class Snapshot:
    url: str
    resolved_url: str
    size: int
    etag: str | None
    last_modified: str | None


class RangeClient:
    def __init__(self, url, *, budget_bytes=128 << 20, timeout=30, retries=2):
        self.url = url
        self.budget_bytes = budget_bytes
        self.timeout = timeout
        self.retries = retries
        self.bytes_transferred = 0
        self.requests = []
        self.snapshot = None

    @staticmethod
    def _headers(extra=None):
        headers = {
            "Accept-Encoding": "identity",
            "User-Agent": "geoverse-geoparquet-reader-benchmark/1.0",
        }
        headers.update(extra or {})
        return headers

    def _open(self, request):
        last = None
        for attempt in range(self.retries + 1):
            started = time.monotonic_ns()
            try:
                response = urllib.request.urlopen(request, timeout=self.timeout)
                self.requests.append(
                    (
                        request.method,
                        response.status,
                        attempt,
                        (time.monotonic_ns() - started) / 1e6,
                    )
                )
                return response
            except urllib.error.HTTPError as exc:
                self.requests.append(
                    (
                        request.method,
                        exc.code,
                        attempt,
                        (time.monotonic_ns() - started) / 1e6,
                    )
                )
                if exc.code in (412, 416):
                    raise RangeError(
                        f"HTTP {exc.code}: snapshot/range rejected"
                    ) from exc
                last = exc
            except (OSError, TimeoutError) as exc:
                last = exc
            if attempt < self.retries:
                time.sleep(min(0.1 * (2**attempt), 1.0))
        raise RangeError(
            f"HTTP request failed after {self.retries + 1} attempts: {last}"
        )

    def head(self):
        request = urllib.request.Request(
            self.url, method="HEAD", headers=self._headers()
        )
        with self._open(request) as response:
            try:
                size = int(response.headers["Content-Length"])
            except (KeyError, TypeError, ValueError) as exc:
                raise RangeError("HEAD lacks a valid Content-Length") from exc
            snapshot = Snapshot(
                self.url,
                response.geturl(),
                size,
                response.headers.get("ETag"),
                response.headers.get("Last-Modified"),
            )
        if self.snapshot is not None and snapshot != self.snapshot:
            raise RangeError("dataset snapshot changed")
        self.snapshot = snapshot
        return snapshot

    def read(self, offset, length):
        if self.snapshot is None:
            self.head()
        if offset < 0 or length < 0 or offset + length > self.snapshot.size:
            raise RangeError("range outside object")
        if self.bytes_transferred + length > self.budget_bytes:
            raise BudgetExceeded("transfer budget would be exceeded")
        headers = self._headers({"Range": f"bytes={offset}-{offset + length - 1}"})
        if self.snapshot.etag and not self.snapshot.etag.startswith("W/"):
            headers["If-Match"] = self.snapshot.etag
        request = urllib.request.Request(
            self.snapshot.resolved_url, method="GET", headers=headers
        )
        with self._open(request) as response:
            if response.status != 206:
                response.close()  # reject ignored Range before reading its body
                raise RangeError(f"server ignored Range (HTTP {response.status})")
            content_range = response.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
            expected_end = offset + length - 1
            if not match or tuple(map(int, match.groups())) != (
                offset,
                expected_end,
                self.snapshot.size,
            ):
                raise RangeError(f"invalid Content-Range: {content_range!r}")
            body = response.read(length + 1)
        if len(body) != length:
            raise RangeError(
                f"truncated/oversized range body: expected {length}, got {len(body)}"
            )
        self.bytes_transferred += len(body)
        return body

    def probe(self):
        snapshot = self.head()
        self.read(0, min(16, snapshot.size))
        self.head()
        return snapshot


class RangeFile:
    """Minimal seekable file used by PyArrow; never performs a full GET."""

    def __init__(self, client):
        self.client = client
        self.position = 0
        self.closed = False

    def readable(self):
        return True

    def seekable(self):
        return True

    def writable(self):
        return False

    def tell(self):
        return self.position

    def seek(self, offset, whence=0):
        size = self.client.snapshot.size
        position = (
            offset
            if whence == 0
            else self.position + offset
            if whence == 1
            else size + offset
        )
        if position < 0:
            raise ValueError("negative seek")
        self.position = position
        return position

    def read(self, size=-1):
        remaining = self.client.snapshot.size - self.position
        length = remaining if size is None or size < 0 else min(size, remaining)
        if length <= 0:
            return b""
        data = self.client.read(self.position, length)
        self.position += len(data)
        return data

    def close(self):
        self.closed = True
