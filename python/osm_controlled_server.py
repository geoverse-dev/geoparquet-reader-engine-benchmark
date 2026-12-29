"""Controlled localhost HTTP Range server with hard request/byte metering.

The server either serves a local Parquet snapshot or proxies a fixed upstream
object. Engines connect to the localhost URL, so every reader is metered by the
same process. Optional latency and throughput limits are generic transport
controls, not candidate-specific tuning.

In proxy mode the server keeps persistent upstream HTTPS connections and a
bounded upstream block cache. Caching affects only origin traffic; every
client request still receives the requested bytes and is metered and throttled
identically at the controlled localhost boundary.

An optional cumulative client-transfer budget is enforced before serving any
range that would exceed it, independently of reader engine.
"""

from __future__ import annotations

import collections
import concurrent.futures
import hashlib
import http.client
import http.server
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None

RANGE_PATTERN = re.compile(r"bytes=(\d*)-(\d*)")

UPSTREAM_CACHE_BLOCK_BYTES = 2 * 1024 * 1024
UPSTREAM_CACHE_SMALL_MAX_BYTES = 64 * 1024
UPSTREAM_CACHE_WORKERS = 8
UPSTREAM_FETCH_PREFETCH = 8
UPSTREAM_CACHE_SCAN_EVERY_WRITES = 512


class ControlledServerError(RuntimeError):
    pass


class _Immediate:
    """Result-compatible holder for an in-memory/cache hit."""

    __slots__ = ("value",)

    def __init__(self, value: tuple[bytes, int, int, bool]) -> None:
        self.value = value

    def result(self) -> tuple[bytes, int, int, bool]:
        return self.value


class UpstreamBlockCache:
    """Bounded in-memory or shared on-disk cache for upstream ranges/blocks."""

    def __init__(
        self,
        *,
        cache_bytes: int,
        cache_dir: Path | None,
        block_bytes: int,
        small_max_bytes: int,
        object_key: str,
        object_size: int,
        fetch_range,
        workers: int,
    ) -> None:
        self.cache_bytes = cache_bytes
        self.cache_dir = cache_dir.resolve() if cache_dir is not None else None
        self.block_bytes = block_bytes
        self.small_max_bytes = small_max_bytes
        self.object_key = object_key
        self.object_size = object_size
        self.fetch_range = fetch_range
        self.workers = max(1, workers)
        self.executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=self.workers,
            thread_name_prefix="osm-upstream-fetch",
        )
        self.memory: collections.OrderedDict[tuple[str, int, int], bytes] = (
            collections.OrderedDict()
        )
        self.memory_bytes = 0
        self.memory_lock = threading.Lock()
        self.inflight: dict[tuple[str, int, int], concurrent.futures.Future] = {}
        self.inflight_lock = threading.Lock()
        self.disk_writes = 0
        self.eviction_lock_path = None
        if self.cache_dir is not None:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self.eviction_lock_path = self.cache_dir / ".eviction.lock"
            self._enforce_global_limit()
        self.closed = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.executor.shutdown(wait=True, cancel_futures=False)

    def _small_key(self, low: int, high: int) -> tuple[tuple[str, int, int], str, int]:
        key = ("range", low, high)
        filename = f"{self.object_key}-r{low:x}-{high:x}.bin"
        return key, filename, high - low + 1

    def _block_key(self, index: int) -> tuple[tuple[str, int, int], str, int, int]:
        start = index * self.block_bytes
        end = min(self.object_size, start + self.block_bytes)
        key = ("block", index, 0)
        filename = f"{self.object_key}-b{index:012x}.bin"
        return key, filename, start, end - 1

    def _disk_path(self, filename: str) -> Path:
        assert self.cache_dir is not None
        bucket = hashlib.sha256(filename.encode("utf-8")).hexdigest()[:2]
        return self.cache_dir / bucket / filename

    def _read_memory(self, key: tuple[str, int, int]) -> bytes | None:
        with self.memory_lock:
            value = self.memory.get(key)
            if value is not None:
                self.memory.move_to_end(key)
                return value
        return None

    def _write_memory(self, key: tuple[str, int, int], data: bytes) -> None:
        if len(data) > self.cache_bytes:
            return
        with self.memory_lock:
            previous = self.memory.pop(key, None)
            if previous is not None:
                self.memory_bytes -= len(previous)
            self.memory[key] = data
            self.memory_bytes += len(data)
            while self.memory_bytes > self.cache_bytes and self.memory:
                _, evicted = self.memory.popitem(last=False)
                self.memory_bytes -= len(evicted)

    def _read_disk(self, filename: str, expected_length: int) -> bytes | None:
        if self.cache_dir is None:
            return None
        path = self._disk_path(filename)
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError:
            return None
        if len(data) != expected_length:
            try:
                path.unlink()
            except OSError:
                pass
            return None
        # Keep recently used entries alive across global eviction scans.
        try:
            os.utime(path, None)
        except OSError:
            pass
        return data

    def _write_disk(self, filename: str, data: bytes) -> None:
        if self.cache_dir is None:
            return
        path = self._disk_path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(
            f"{path.name}.tmp.{os.getpid()}.{threading.get_ident()}"
        )
        try:
            temporary.write_bytes(data)
            os.replace(temporary, path)
        finally:
            try:
                if temporary.exists():
                    temporary.unlink()
            except OSError:
                pass
        self.disk_writes += 1
        if (
            self.disk_writes % UPSTREAM_CACHE_SCAN_EVERY_WRITES == 0
            or self.disk_writes == 1
        ):
            self._enforce_global_limit()

    def _cache_file_size(self, path: Path) -> int:
        try:
            return path.stat().st_size
        except OSError:
            return 0

    def _enforce_global_limit(self) -> None:
        """Approximate shared cache bound; safe under concurrent servers."""
        if self.cache_dir is None:
            return
        lock_handle = None
        try:
            if self.eviction_lock_path is not None:
                lock_handle = self.eviction_lock_path.open("a+b")
                if fcntl is not None:
                    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            files: list[tuple[float, int, Path]] = []
            total = 0
            for directory, _subdirs, names in os.walk(self.cache_dir):
                for name in names:
                    if not name.endswith(".bin"):
                        continue
                    path = Path(directory) / name
                    try:
                        stat = path.stat()
                    except OSError:
                        continue
                    files.append((stat.st_mtime, stat.st_size, path))
                    total += stat.st_size
            if total <= self.cache_bytes:
                return
            target = int(self.cache_bytes * 0.95)
            files.sort(key=lambda item: item[0])
            for _mtime, size, path in files:
                if total <= target:
                    break
                try:
                    path.unlink()
                    total -= size
                except OSError:
                    pass
        finally:
            if lock_handle is not None:
                if fcntl is not None:
                    try:
                        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass
                lock_handle.close()

    def _read_entry(
        self, key: tuple[str, int, int], filename: str, expected_length: int
    ) -> bytes | None:
        if self.cache_dir is None:
            return self._read_memory(key)
        return self._read_disk(filename, expected_length)

    def _load(
        self,
        key: tuple[str, int, int],
        filename: str,
        low: int,
        high: int,
        expected_length: int,
    ) -> tuple[bytes, int, int, bool]:
        """Load a cache entry.

        The fourth result flag is true when this request waited for another
        loader (in-process or another server sharing the disk cache) instead of
        being an immediate cache hit or the origin fetch owner.
        """
        cached = self._read_entry(key, filename, expected_length)
        if cached is not None:
            return cached, 0, 0, True
        if self.cache_dir is None:
            data, origin_requests = self.fetch_range(low, high)
            if len(data) != expected_length:
                raise ControlledServerError("upstream returned wrong range length")
            self._write_memory(key, data)
            return data, len(data), origin_requests, False
        path = self._disk_path(filename)
        cached = self._read_disk(filename, expected_length)
        if cached is not None:
            return cached, 0, 0, True
        path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = path.with_suffix(path.suffix + ".lock")
        with lock_path.open("a+b") as lock_handle:
            if fcntl is not None:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX)
            try:
                cached = self._read_disk(filename, expected_length)
                if cached is not None:
                    return cached, 0, 0, True
                data, origin_requests = self.fetch_range(low, high)
                if len(data) != expected_length:
                    raise ControlledServerError("upstream returned wrong range length")
                self._write_disk(filename, data)
                return data, len(data), origin_requests, False
            finally:
                if fcntl is not None:
                    try:
                        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
                    except OSError:
                        pass

    def _run_load(
        self,
        key: tuple[str, int, int],
        filename: str,
        low: int,
        high: int,
        expected_length: int,
        future: concurrent.futures.Future,
    ) -> None:
        try:
            result = self._load(key, filename, low, high, expected_length)
        except BaseException as exc:  # propagate to all waiters
            with self.inflight_lock:
                self.inflight.pop(key, None)
            future.set_exception(exc)
            return
        with self.inflight_lock:
            self.inflight.pop(key, None)
        future.set_result(result)

    def _schedule(
        self,
        key: tuple[str, int, int],
        filename: str,
        low: int,
        high: int,
        expected_length: int,
    ):
        cached = self._read_entry(key, filename, expected_length)
        if cached is not None:
            return _Immediate((cached, 0, 0, False)), False
        with self.inflight_lock:
            cached = self._read_entry(key, filename, expected_length)
            if cached is not None:
                return _Immediate((cached, 0, 0, False)), False
            future = self.inflight.get(key)
            if future is not None:
                return future, False
            future = concurrent.futures.Future()
            self.inflight[key] = future
        try:
            self.executor.submit(
                self._run_load,
                key,
                filename,
                low,
                high,
                expected_length,
                future,
            )
        except BaseException:
            with self.inflight_lock:
                self.inflight.pop(key, None)
            future.set_exception(ControlledServerError("upstream cache executor closed"))
            raise
        return future, True

    def schedule_small(self, low: int, high: int):
        key, filename, expected_length = self._small_key(low, high)
        return self._schedule(key, filename, low, high, expected_length)

    def schedule_block(self, index: int):
        key, filename, low, high = self._block_key(index)
        return self._schedule(
            key, filename, low, high, high - low + 1
        )

    def read_cached_small(self, low: int, high: int) -> bytes | None:
        """Return a cached small range without triggering an origin fetch.

        Small metadata reads often vary by a few bytes between reader sessions
        (for example because coalescing boundaries change). Reusing already
        cached 2 MiB blocks for these requests prevents otherwise identical
        warm-cache attempts from contacting the origin for a handful of tiny
        ranges whose bytes are already cached.
        """
        key, filename, expected_length = self._small_key(low, high)
        cached = self._read_entry(key, filename, expected_length)
        if cached is not None:
            return cached
        first_block = low // self.block_bytes
        last_block = high // self.block_bytes
        pieces = []
        for index in range(first_block, last_block + 1):
            block_key, block_filename, start, end = self._block_key(index)
            block = self._read_entry(
                block_key, block_filename, end - start + 1
            )
            if block is None:
                return None
            segment_start = max(low, start)
            segment_end = min(high, start + len(block) - 1)
            pieces.append(
                block[segment_start - start:segment_end - start + 1]
            )
        return b"".join(pieces)


class _UpstreamFetcher:
    def __init__(self, server: "ControlledRangeServer") -> None:
        self.server = server
        self.local = threading.local()
        self.connections: list[http.client.HTTPConnection] = []
        self.connections_lock = threading.Lock()

    def _connection(self) -> http.client.HTTPConnection:
        connection = getattr(self.local, "connection", None)
        if connection is not None:
            return connection
        snapshot = self.server.remote_snapshot()
        parsed = urlsplit(str(snapshot.get("resolved_url") or self.server.upstream_url))
        host = parsed.hostname
        if not host:
            raise ControlledServerError("upstream URL lacks host")
        port = parsed.port
        if parsed.scheme == "https":
            connection = http.client.HTTPSConnection(
                host,
                port,
                timeout=self.server.timeout,
                context=ssl.create_default_context(),
            )
        elif parsed.scheme == "http":
            connection = http.client.HTTPConnection(
                host, port, timeout=self.server.timeout
            )
        else:
            raise ControlledServerError(f"unsupported upstream scheme: {parsed.scheme}")
        self.local.connection = connection
        self.local.resolved = snapshot.get("resolved_url")
        with self.connections_lock:
            self.connections.append(connection)
        return connection

    def _drop_connection(self) -> None:
        connection = getattr(self.local, "connection", None)
        self.local.connection = None
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass

    def close(self) -> None:
        with self.connections_lock:
            connections = list(self.connections)
            self.connections.clear()
        for connection in connections:
            try:
                connection.close()
            except OSError:
                pass

    def fetch(self, low: int, high: int, etag: str | None) -> tuple[bytes, int]:
        snapshot = self.server.remote_snapshot()
        expected_length = high - low + 1
        last_error: Exception | None = None
        for _attempt in range(3):
            connection = self._connection()
            parsed = urlsplit(
                str(snapshot.get("resolved_url") or self.server.upstream_url)
            )
            target = parsed.path or "/"
            if parsed.query:
                target += "?" + parsed.query
            headers = {
                "Accept-Encoding": "identity",
                "User-Agent": "osm-controlled-server/1",
                "Range": f"bytes={low}-{high}",
            }
            if etag and not etag.startswith("W/"):
                headers["If-Match"] = etag
            response = None
            try:
                connection.request("GET", target, headers=headers)
                response = connection.getresponse()
                if response.status != 206:
                    status = response.status
                    response.read(4096)
                    response.close()
                    self._drop_connection()
                    if status in (412, 416):
                        raise ControlledServerError(
                            f"upstream rejected Range (HTTP {status})"
                        )
                    raise ControlledServerError(
                        f"upstream ignored/failed Range (HTTP {status})"
                    )
                content_range = response.getheader("Content-Range", "")
                expected = f"bytes {low}-{high}/{snapshot['size']}"
                if content_range != expected:
                    response.close()
                    self._drop_connection()
                    raise ControlledServerError(
                        f"upstream Content-Range mismatch: {content_range!r}"
                    )
                content_length = response.getheader("Content-Length")
                if content_length is not None and int(content_length) != expected_length:
                    response.close()
                    self._drop_connection()
                    raise ControlledServerError(
                        "upstream Content-Length mismatch for Range"
                    )
                body = response.read(expected_length)
                response.close()
                if len(body) != expected_length:
                    self._drop_connection()
                    raise ControlledServerError(
                        "upstream truncated/oversized Range body"
                    )
                return body, 1
            except ControlledServerError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                last_error = exc
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
                self._drop_connection()
        raise ControlledServerError(f"upstream Range failed: {last_error}")


class ControlledRangeServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(
        self,
        *,
        root: Path | None = None,
        upstream_url: str | None = None,
        latency_ms: float = 0.0,
        mbps: float = 0.0,
        etag: str | None = None,
        timeout: float = 60.0,
        upstream_cache_bytes: int = 0,
        upstream_cache_dir: Path | None = None,
        upstream_cache_block_bytes: int = UPSTREAM_CACHE_BLOCK_BYTES,
        upstream_cache_small_max_bytes: int = UPSTREAM_CACHE_SMALL_MAX_BYTES,
        upstream_workers: int = UPSTREAM_CACHE_WORKERS,
        max_transfer_bytes: int | None = None,
    ) -> None:
        if (root is None) == (upstream_url is None):
            raise ValueError("provide exactly one of root or upstream_url")
        if upstream_cache_bytes < 0:
            raise ValueError("upstream_cache_bytes must be >= 0")
        if upstream_cache_block_bytes < 1 or upstream_cache_small_max_bytes < 0:
            raise ValueError("invalid upstream cache block/small thresholds")
        if max_transfer_bytes is not None and max_transfer_bytes < 0:
            raise ValueError("max_transfer_bytes must be >= 0 or None")
        self.root = root.resolve() if root is not None else None
        self.upstream_url = upstream_url
        self.latency_seconds = max(0.0, latency_ms) / 1000.0
        self.bytes_per_second = max(0.0, mbps) * 1_000_000.0 / 8.0
        self.timeout = timeout
        self.upstream_snapshot: dict[str, object] | None = None
        self.upstream_lock = threading.Lock()
        self.upstream_cache_bytes = int(upstream_cache_bytes)
        self.upstream_cache_dir = (
            upstream_cache_dir.resolve() if upstream_cache_dir is not None else None
        )
        self.upstream_cache_block_bytes = int(upstream_cache_block_bytes)
        self.upstream_cache_small_max_bytes = int(upstream_cache_small_max_bytes)
        self.upstream_workers = max(1, int(upstream_workers))
        self.max_transfer_bytes = (
            int(max_transfer_bytes) if max_transfer_bytes else None
        )
        self.transferred_total = 0
        self.transfer_lock = threading.Lock()
        self._fetcher: _UpstreamFetcher | None = None
        self._cache: UpstreamBlockCache | None = None
        self._cache_lock = threading.Lock()
        self.events: list[dict[str, object]] = []
        self.events_lock = threading.Lock()
        self.rate_lock = threading.Lock()
        self.next_send = 0.0
        self.local_etag = etag
        self.activity = threading.Condition()
        self.active_requests = 0
        super().__init__(("127.0.0.1", 0), ControlledRangeHandler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def url(self, name: str) -> str:
        return f"http://127.0.0.1:{self.port}/{name.lstrip('/')}"

    @property
    def control_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/__control"

    @property
    def upstream_cache_enabled(self) -> bool:
        return (
            self.upstream_url is not None
            and self.upstream_cache_bytes > 0
        )

    def start(self) -> "ControlledRangeServer":
        self._thread = threading.Thread(
            target=self.serve_forever, name="osm-controlled-range", daemon=True
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()
        self.wait_idle()
        cache = self._cache
        if cache is not None:
            cache.close()
        fetcher = self._fetcher
        if fetcher is not None:
            fetcher.close()

    def __enter__(self) -> "ControlledRangeServer":
        return self.start()

    def __exit__(self, *_args: object) -> None:
        self.stop()

    def begin_request(self) -> None:
        with self.activity:
            self.active_requests += 1

    def end_request(self) -> None:
        with self.activity:
            self.active_requests -= 1
            self.activity.notify_all()

    def wait_idle(self, timeout: float = 10.0) -> None:
        with self.activity:
            self.activity.wait_for(lambda: self.active_requests == 0, timeout)

    def mark(self) -> int:
        self.wait_idle()
        with self.events_lock:
            return len(self.events)

    def events_since(self, mark: int = 0) -> list[dict[str, object]]:
        self.wait_idle()
        with self.events_lock:
            return [dict(event) for event in self.events[mark:]]

    def reset(self) -> None:
        with self.events_lock:
            self.events.clear()
        with self.transfer_lock:
            self.transferred_total = 0

    def reserve_transfer(self, length: int) -> bool:
        """Reserve client-transfer bytes before serving a range."""
        with self.transfer_lock:
            if self.max_transfer_bytes is not None:
                if self.transferred_total + length > self.max_transfer_bytes:
                    return False
            self.transferred_total += length
            return True

    def record(self, event: dict[str, object]) -> None:
        with self.events_lock:
            self.events.append(event)

    def throttle(self, length: int) -> None:
        if self.latency_seconds:
            time.sleep(self.latency_seconds)
        if not self.bytes_per_second:
            return
        with self.rate_lock:
            now = time.monotonic()
            finish = max(now, self.next_send) + length / self.bytes_per_second
            self.next_send = finish
        time.sleep(max(0.0, finish - time.monotonic()))

    def local_snapshot(self, name: str) -> tuple[Path, int, str]:
        if self.root is None:
            raise ControlledServerError("no local root")
        clean = name.lstrip("/")
        if not clean or "/" in clean or "\\" in clean or clean in {".", ".."}:
            raise ControlledServerError("invalid object name")
        path = (self.root / clean).resolve()
        if path.parent != self.root or not path.is_file():
            raise ControlledServerError("object not found")
        size = path.stat().st_size
        etag = self.local_etag or f'"local-{size}-{path.stat().st_mtime_ns}"'
        return path, size, etag

    def remote_snapshot(self) -> dict[str, object]:
        with self.upstream_lock:
            if self.upstream_snapshot is not None:
                return dict(self.upstream_snapshot)
            request = urllib.request.Request(
                str(self.upstream_url),
                method="HEAD",
                headers={"Accept-Encoding": "identity", "User-Agent": "osm-controlled-server/1"},
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    length = response.headers.get("Content-Length")
                    if length is None:
                        raise ControlledServerError("upstream HEAD lacks Content-Length")
                    snapshot = {
                        "size": int(length),
                        "etag": response.headers.get("ETag"),
                        "last_modified": response.headers.get("Last-Modified"),
                        "resolved_url": response.geturl(),
                    }
            except (OSError, urllib.error.URLError) as exc:
                raise ControlledServerError(f"upstream HEAD failed: {exc}") from exc
            self.upstream_snapshot = snapshot
            return dict(snapshot)

    def _upstream_fetcher(self) -> _UpstreamFetcher:
        with self._cache_lock:
            if self._fetcher is None:
                self._fetcher = _UpstreamFetcher(self)
            return self._fetcher

    def _upstream_cache(self) -> UpstreamBlockCache | None:
        if not self.upstream_cache_enabled:
            return None
        snapshot = self.remote_snapshot()
        with self._cache_lock:
            if self._cache is None:
                identity = "|".join(
                    str(value or "")
                    for value in (
                        snapshot.get("resolved_url") or self.upstream_url,
                        snapshot.get("size"),
                        snapshot.get("etag"),
                        snapshot.get("last_modified"),
                    )
                )
                object_key = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
                self._cache = UpstreamBlockCache(
                    cache_bytes=self.upstream_cache_bytes,
                    cache_dir=self.upstream_cache_dir,
                    block_bytes=self.upstream_cache_block_bytes,
                    small_max_bytes=self.upstream_cache_small_max_bytes,
                    object_key=object_key,
                    object_size=int(snapshot["size"]),
                    fetch_range=lambda low, high: self._upstream_fetcher().fetch(
                        low, high, snapshot.get("etag")  # type: ignore[arg-type]
                    ),
                    workers=self.upstream_workers,
                )
            return self._cache

    def fetch_upstream(self, low: int, high: int, etag: str | None) -> bytes:
        body, _ = self._upstream_fetcher().fetch(low, high, etag)
        return body

    def wait_if_needed(self, length: int) -> None:
        self.throttle(length)


class ControlledRangeHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self) -> None:
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def log_message(self, *_args: object) -> None:
        pass

    def do_HEAD(self) -> None:
        self._handle(send_body=False)

    def do_GET(self) -> None:
        self._handle(send_body=True)

    def _json_response(self, payload: object, status: int = 200) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _control(self) -> bool:
        parsed = urlsplit(self.path)
        if not parsed.path.startswith("/__control"):
            return False
        server: ControlledRangeServer = self.server  # type: ignore[assignment]
        if parsed.path == "/__control/mark":
            self._json_response({"mark": server.mark()})
            return True
        if parsed.path == "/__control/events":
            values = parse_qs(parsed.query)
            try:
                mark = int(values.get("mark", ["0"])[0])
            except ValueError:
                self._json_response({"error": "invalid mark"}, 400)
                return True
            self._json_response({"events": server.events_since(mark)})
            return True
        if parsed.path == "/__control/accounting":
            values = parse_qs(parsed.query)
            try:
                mark = int(values.get("mark", ["0"])[0])
            except ValueError:
                self._json_response({"error": "invalid mark"}, 400)
                return True
            self._json_response(server_accounting(server, mark))
            return True
        if parsed.path == "/__control/stats":
            self._json_response(server_stats(server))
            return True
        if parsed.path == "/__control/reset":
            server.reset()
            self._json_response({"ok": True})
            return True
        self._json_response({"error": "unknown control endpoint"}, 404)
        return True

    def _send_empty(self, status: int, headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def _write_body(self, view: memoryview) -> int:
        sent = 0
        try:
            while sent < len(view):
                chunk = view[sent:sent + 64 * 1024]
                self.wfile.write(chunk)
                sent += len(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        return sent

    def _handle(self, send_body: bool) -> None:
        if self._control():
            return
        server: ControlledRangeServer = self.server  # type: ignore[assignment]
        server.begin_request()
        started = time.monotonic_ns()
        parsed = urlsplit(self.path)
        range_header = self.headers.get("Range", "")
        event: dict[str, object] = {
            "method": self.command,
            "path": parsed.path,
            "range": range_header,
            "status": 0,
            "offset": 0,
            "length": 0,
            "requested_bytes": 0,
            "transferred_bytes": 0,
            "upstream_bytes": 0,
            "upstream_requests": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "cache_waits": 0,
            "seconds": 0.0,
        }
        response_started = False
        try:
            if server.root is not None:
                path, size, etag = server.local_snapshot(parsed.path)
                last_modified = time.strftime(
                    "%a, %d %b %Y %H:%M:%S GMT",
                    time.gmtime(path.stat().st_mtime),
                )
            else:
                snapshot = server.remote_snapshot()
                path = None
                size = int(snapshot["size"])
                etag = snapshot.get("etag")
                last_modified = snapshot.get("last_modified")
            if not send_body:
                server.throttle(0)
                if self.headers.get("If-Match") and etag and self.headers["If-Match"] != etag:
                    event["status"] = 412
                    self._send_empty(412)
                    return
                event["status"] = 200
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", "application/vnd.apache.parquet")
                self.send_header("Content-Length", str(size))
                if etag:
                    self.send_header("ETag", str(etag))
                if last_modified:
                    self.send_header("Last-Modified", str(last_modified))
                self.end_headers()
                return
            if not range_header:
                event["status"] = 416
                self._send_empty(416)
                return
            match = RANGE_PATTERN.fullmatch(range_header.strip())
            if not match or not any(match.groups()):
                event["status"] = 416
                self._send_empty(416)
                return
            first, last = match.groups()
            if first:
                low = int(first)
                high = min(size - 1, int(last)) if last else size - 1
            else:
                suffix = int(last)
                if suffix <= 0:
                    event["status"] = 416
                    self._send_empty(416)
                    return
                low = max(0, size - suffix)
                high = size - 1
            if low < 0 or low >= size or low > high:
                event["status"] = 416
                self._send_empty(416)
                return
            length = high - low + 1
            event.update(offset=low, length=length, requested_bytes=length)
            if self.headers.get("If-Match") and etag and self.headers["If-Match"] != etag:
                event["status"] = 412
                self._send_empty(412)
                return
            if not server.reserve_transfer(length):
                event["status"] = 416
                event["budget_exceeded"] = True
                event["error"] = "transfer budget exceeded"
                self._send_empty(416)
                return
            if path is not None:
                with path.open("rb") as stream:
                    stream.seek(low)
                    body = stream.read(length)
                if len(body) != length:
                    raise ControlledServerError("short read while serving Range")
                server.throttle(length)
                response_started = True
                self._send_range_headers(low, high, size, length, etag, last_modified)
                sent = 0
                view = memoryview(body)
                while sent < len(view):
                    chunk = view[sent:sent + 64 * 1024]
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        break
                    sent += len(chunk)
                event["transferred_bytes"] = sent
                event["status"] = 206
                return
            cache = server._upstream_cache()
            if cache is None:
                body = server.fetch_upstream(low, high, etag)
                event["upstream_bytes"] = len(body)
                event["upstream_requests"] = 1
                event["cache_misses"] = 1
                if len(body) != length:
                    raise ControlledServerError("short read while serving Range")
                server.throttle(length)
                response_started = True
                self._send_range_headers(low, high, size, length, etag, last_modified)
                sent = self._write_body(memoryview(body))
                event["transferred_bytes"] = sent
                event["status"] = 206
                return
            if length <= cache.small_max_bytes:
                data = cache.read_cached_small(low, high)
                if data is not None:
                    event["cache_hits"] = 1
                else:
                    pending, owner = cache.schedule_small(low, high)
                    data, fetched, origin_requests, waited = pending.result()
                    if owner and fetched:
                        event["cache_misses"] = 1
                        event["upstream_bytes"] = fetched
                        event["upstream_requests"] = int(origin_requests)
                    elif fetched or waited:
                        event["cache_waits"] = 1
                    else:
                        event["cache_hits"] = 1
                if len(data) != length:
                    raise ControlledServerError("short read while serving Range")
                server.throttle(length)
                response_started = True
                self._send_range_headers(low, high, size, length, etag, last_modified)
                sent = self._write_body(memoryview(data))
                event["transferred_bytes"] = sent
                event["status"] = 206
                return
            # Large ranges use fixed upstream blocks with bounded prefetch.
            block_bytes = cache.block_bytes
            first_block = low // block_bytes
            last_block = high // block_bytes
            pending_blocks: collections.deque[tuple[int, object, bool]] = (
                collections.deque()
            )
            next_block = first_block

            def submit_next() -> None:
                nonlocal next_block
                if next_block <= last_block:
                    pending, owner = cache.schedule_block(next_block)
                    pending_blocks.append((next_block, pending, owner))
                    next_block += 1

            for _ in range(min(UPSTREAM_FETCH_PREFETCH, last_block - first_block + 1)):
                submit_next()
            def account_block(owner: bool, result: tuple[bytes, int, int, bool]) -> None:
                _data, fetched, origin_requests, waited = result
                if owner and fetched:
                    event["cache_misses"] = int(event["cache_misses"]) + 1
                    event["upstream_bytes"] = int(event["upstream_bytes"]) + fetched
                    event["upstream_requests"] = int(event["upstream_requests"]) + int(
                        origin_requests
                    )
                elif fetched or waited:
                    event["cache_waits"] = int(event["cache_waits"]) + 1
                else:
                    event["cache_hits"] = int(event["cache_hits"]) + 1

            first_index, first_pending, first_owner = pending_blocks.popleft()
            first_data, first_fetched, first_origin_requests, first_waited = (
                first_pending.result()
            )
            account_block(
                first_owner,
                (first_data, first_fetched, first_origin_requests, first_waited),
            )
            submit_next()
            server.throttle(length)
            response_started = True
            self._send_range_headers(low, high, size, length, etag, last_modified)
            sent = 0
            current_index = first_index
            current_data = first_data
            while True:
                block_start = current_index * block_bytes
                segment_start = max(low, block_start)
                segment_end = min(high, block_start + len(current_data) - 1)
                piece = memoryview(current_data)[
                    segment_start - block_start:segment_end - block_start + 1
                ]
                written = self._write_body(piece)
                sent += written
                if written < len(piece) or current_index >= last_block:
                    break
                _index, pending, owner = pending_blocks.popleft()
                data, fetched, origin_requests, waited = pending.result()
                account_block(owner, (data, fetched, origin_requests, waited))
                submit_next()
                current_index += 1
                current_data = data
            event["transferred_bytes"] = sent
            event["status"] = 206
        except ControlledServerError as exc:
            event["error"] = str(exc)
            if response_started:
                event["status"] = 500
                self.close_connection = True
            else:
                event["status"] = 500
                try:
                    self._send_empty(500)
                except OSError:
                    pass
        finally:
            event["seconds"] = (time.monotonic_ns() - started) / 1e9
            server.record(event)
            server.end_request()

    def _send_range_headers(
        self,
        low: int,
        high: int,
        size: int,
        length: int,
        etag: object,
        last_modified: object,
    ) -> None:
        self.send_response(206)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", "application/vnd.apache.parquet")
        self.send_header("Content-Length", str(length))
        self.send_header("Content-Range", f"bytes {low}-{high}/{size}")
        if etag:
            self.send_header("ETag", str(etag))
        if last_modified:
            self.send_header("Last-Modified", str(last_modified))
        self.end_headers()


def server_stats(server: ControlledRangeServer, mark: int = 0) -> dict[str, object]:
    events = server.events_since(mark)
    gets = [event for event in events if event.get("method") == "GET"]
    heads = [event for event in events if event.get("method") == "HEAD"]
    return {
        "requests": len(events) - len(heads),
        "head_requests": len(heads),
        "total_http_requests": len(events),
        "successful_gets": sum(1 for event in gets if event.get("status") == 206),
        "budget_exceeded_requests": sum(
            1 for event in gets if event.get("budget_exceeded")
        ),
        "requested_bytes": sum(int(event.get("requested_bytes", 0)) for event in gets),
        "transferred_bytes": sum(int(event.get("transferred_bytes", 0)) for event in gets),
        "upstream_bytes": sum(int(event.get("upstream_bytes", 0)) for event in gets),
        "upstream_requests": sum(
            int(event.get("upstream_requests", 0)) for event in gets
        ),
        "cache_hits": sum(int(event.get("cache_hits", 0)) for event in gets),
        "cache_misses": sum(int(event.get("cache_misses", 0)) for event in gets),
        "cache_waits": sum(int(event.get("cache_waits", 0)) for event in gets),
        "events": events,
    }


def server_accounting(server: ControlledRangeServer, mark: int = 0) -> dict[str, int]:
    stats = server_stats(server, mark)
    return {
        "http_requests": stats["requests"],
        "requested_bytes": stats["requested_bytes"],
        "transferred_bytes": stats["transferred_bytes"],
        "upstream_bytes": stats["upstream_bytes"],
        "upstream_requests": stats["upstream_requests"],
        "cache_hits": stats["cache_hits"],
        "cache_misses": stats["cache_misses"],
        "cache_waits": stats["cache_waits"],
    }
