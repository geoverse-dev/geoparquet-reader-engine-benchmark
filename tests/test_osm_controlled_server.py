import concurrent.futures
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from python.osm_controlled_server import (
    ControlledRangeServer,
    UpstreamBlockCache,
    server_stats,
)


def read_range(url, **headers):
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=headers)
    ).read()


class ControlledServerTest(unittest.TestCase):
    def test_local_range_metering_and_conditionals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = bytes(range(256)) * 8
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(root=root, etag='"fixture-v1"') as server:
                url = server.url("fixture.parquet")
                head = urllib.request.urlopen(
                    urllib.request.Request(url, method="HEAD")
                )
                self.assertEqual(str(len(payload)), head.headers["Content-Length"])
                self.assertEqual('"fixture-v1"', head.headers["ETag"])
                request = urllib.request.Request(
                    url,
                    headers={"Range": "bytes=10-19", "If-Match": '"fixture-v1"'},
                )
                with urllib.request.urlopen(request) as response:
                    body = response.read()
                self.assertEqual(206, response.status)
                self.assertEqual(payload[10:20], body)
                self.assertEqual(
                    "bytes 10-19/2048", response.headers["Content-Range"]
                )
                mark = server.mark()
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(
                        urllib.request.Request(
                            url,
                            headers={"Range": "bytes=0-3", "If-Match": '"other"'},
                        )
                    )
                self.assertEqual(412, error.exception.code)
                stats = server_stats(server, mark)
                self.assertEqual(1, stats["requests"])
                self.assertEqual(4, stats["requested_bytes"])
                self.assertEqual(0, stats["transferred_bytes"])
                server.reset()
                urllib.request.urlopen(
                    urllib.request.Request(url, headers={"Range": "bytes=0-3"})
                ).read()
                stats = server_stats(server)
                self.assertEqual(1, stats["requests"])
                self.assertEqual(4, stats["transferred_bytes"])

    def test_control_accounting_endpoint_reports_since_mark(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = bytes(range(256)) * 4
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(root=root, etag='"acct-v1"') as server:
                url = server.url("fixture.parquet")
                mark = server.mark()
                read_range(url, Range="bytes=0-7")
                read_range(url, Range="bytes=8-15")
                with urllib.request.urlopen(
                    server.control_url + f"/accounting?mark={mark}"
                ) as response:
                    accounting = json.loads(response.read().decode("utf-8"))
                self.assertEqual(2, accounting["http_requests"])
                self.assertEqual(16, accounting["requested_bytes"])
                self.assertEqual(16, accounting["transferred_bytes"])
                self.assertEqual(0, accounting["upstream_requests"])
                self.assertEqual(0, accounting["upstream_bytes"])
                self.assertEqual(0, accounting["cache_hits"])
                self.assertEqual(0, accounting["cache_misses"])
                self.assertEqual(0, accounting["cache_waits"])
                with urllib.request.urlopen(
                    server.control_url + f"/accounting?mark={server.mark()}"
                ) as response:
                    empty = json.loads(response.read().decode("utf-8"))
                self.assertEqual(0, empty["http_requests"])
                self.assertEqual(0, empty["transferred_bytes"])
                with self.assertRaises(urllib.error.HTTPError) as error:
                    urllib.request.urlopen(
                        server.control_url + "/accounting?mark=invalid"
                    )
                self.assertEqual(400, error.exception.code)

    def test_proxy_accounts_waits_for_concurrent_coalesced_small_range(self):
        payload = bytes(range(64)) * 4
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(root=root, etag='"wait-v1"') as upstream:
                with ControlledRangeServer(
                    upstream_url=upstream.url("fixture.parquet"),
                    upstream_cache_bytes=1 << 20,
                    upstream_cache_small_max_bytes=1024,
                ) as proxy:
                    proxy_url = proxy.url("object.parquet")
                    fetcher = proxy._upstream_fetcher()
                    original_fetch = fetcher.fetch
                    started = threading.Event()
                    release = threading.Event()

                    def slow_fetch(low, high, etag):
                        started.set()
                        if not release.wait(5):
                            raise RuntimeError("test release timeout")
                        return original_fetch(low, high, etag)

                    fetcher.fetch = slow_fetch
                    mark = proxy.mark()
                    with concurrent.futures.ThreadPoolExecutor(2) as executor:
                        first = executor.submit(
                            read_range, proxy_url, Range="bytes=10-19"
                        )
                        self.assertTrue(started.wait(5))
                        second = executor.submit(
                            read_range, proxy_url, Range="bytes=10-19"
                        )
                        for _ in range(100):
                            if proxy.active_requests >= 2:
                                break
                            time.sleep(0.05)
                        self.assertEqual(2, proxy.active_requests)
                        time.sleep(0.2)
                        release.set()
                        self.assertEqual(payload[10:20], first.result(timeout=5))
                        self.assertEqual(payload[10:20], second.result(timeout=5))
                    stats = server_stats(proxy, mark)
                    self.assertEqual(2, stats["requests"])
                    self.assertEqual(1, stats["cache_misses"])
                    self.assertEqual(1, stats["cache_waits"])
                    self.assertEqual(0, stats["cache_hits"])
                    self.assertEqual(1, stats["upstream_requests"])
                    self.assertEqual(10, stats["upstream_bytes"])
                    self.assertEqual(20, stats["transferred_bytes"])

    def test_transfer_budget_is_cumulative_and_resettable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = bytes(range(256)) * 8
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(
                root=root, etag='"fixture-v1"', max_transfer_bytes=10
            ) as server:
                url = server.url("fixture.parquet")
                head = urllib.request.urlopen(
                    urllib.request.Request(url, method="HEAD")
                )
                self.assertEqual(str(len(payload)), head.headers["Content-Length"])
                first = read_range(url, Range="bytes=0-5")
                self.assertEqual(payload[:6], first)
                with self.assertRaises(urllib.error.HTTPError) as error:
                    read_range(url, Range="bytes=6-11")
                self.assertEqual(416, error.exception.code)
                stats = server_stats(server)
                self.assertEqual(12, stats["requested_bytes"])
                self.assertEqual(6, stats["transferred_bytes"])
                self.assertEqual(1, stats["budget_exceeded_requests"])
                remaining = read_range(url, Range="bytes=6-9")
                self.assertEqual(payload[6:10], remaining)
                stats = server_stats(server)
                self.assertEqual(10, stats["transferred_bytes"])
                self.assertEqual(1, stats["budget_exceeded_requests"])
                server.reset()
                after_reset = read_range(url, Range="bytes=0-3")
                self.assertEqual(payload[:4], after_reset)
                reset_stats = server_stats(server)
                self.assertEqual(4, reset_stats["transferred_bytes"])
                self.assertEqual(0, reset_stats["budget_exceeded_requests"])

    def test_proxy_forwards_ranges_and_meters_client(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = bytes(range(64)) * 4
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(root=root, etag='"upstream-v1"') as upstream:
                upstream_url = upstream.url("fixture.parquet")
                with ControlledRangeServer(
                    upstream_url=upstream_url, upstream_cache_bytes=1 << 20
                ) as proxy:
                    proxy_url = proxy.url("object.parquet")
                    request = urllib.request.Request(
                        proxy_url,
                        headers={"Range": "bytes=5-12", "If-Match": '"upstream-v1"'},
                    )
                    with urllib.request.urlopen(request) as response:
                        body = response.read()
                    self.assertEqual(payload[5:13], body)
                    stats = server_stats(proxy)
                    self.assertEqual(1, stats["requests"])
                    self.assertEqual(8, stats["transferred_bytes"])
                    self.assertEqual(8, stats["upstream_bytes"])
                    upstream_stats = server_stats(upstream)
                    self.assertGreaterEqual(upstream_stats["requests"], 1)
                    # Repeated small range is served from the upstream cache.
                    self.assertEqual(
                        payload[5:13], read_range(proxy_url, Range="bytes=5-12")
                    )
                    cached_stats = server_stats(proxy)
                    self.assertEqual(2, cached_stats["requests"])
                    self.assertEqual(16, cached_stats["transferred_bytes"])
                    self.assertEqual(8, cached_stats["upstream_bytes"])
                    self.assertEqual(1, cached_stats["upstream_requests"])
                    self.assertEqual(1, cached_stats["cache_hits"])
                    self.assertEqual(1, cached_stats["cache_misses"])
                    upstream_after = server_stats(upstream)
                    self.assertEqual(
                        upstream_stats["requests"], upstream_after["requests"]
                    )

    def test_proxy_block_cache_streams_large_ranges_and_reuses_overlap(self):
        payload = bytes((index * 31 + 7) % 256 for index in range(300_000))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(root=root, etag='"blocks-v1"') as upstream:
                with ControlledRangeServer(
                    upstream_url=upstream.url("fixture.parquet"),
                    upstream_cache_bytes=8 << 20,
                    upstream_cache_block_bytes=65536,
                    upstream_cache_small_max_bytes=1024,
                ) as proxy:
                    url = proxy.url("object.parquet")
                    first = read_range(url, Range="bytes=500-150000")
                    self.assertEqual(payload[500:150001], first)
                    mark = proxy.mark()
                    second = read_range(url, Range="bytes=1000-140000")
                    self.assertEqual(payload[1000:140001], second)
                    stats = server_stats(proxy, mark)
                    self.assertEqual(1, stats["requests"])
                    self.assertEqual(len(second), stats["transferred_bytes"])
                    self.assertEqual(0, stats["upstream_bytes"])
                    self.assertEqual(0, stats["upstream_requests"])
                    # Blocks covering 1000..140000 are 0, 1 and 2.
                    self.assertEqual(3, stats["cache_hits"])
                    self.assertEqual(0, stats["cache_misses"])

    def test_proxy_small_range_reuses_cached_blocks(self):
        payload = bytes((index * 13 + 5) % 256 for index in range(300_000))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.parquet").write_bytes(payload)
            with ControlledRangeServer(root=root, etag='"small-block-v1"') as upstream:
                with ControlledRangeServer(
                    upstream_url=upstream.url("fixture.parquet"),
                    upstream_cache_bytes=8 << 20,
                    upstream_cache_block_bytes=65536,
                    upstream_cache_small_max_bytes=1024,
                ) as proxy:
                    url = proxy.url("object.parquet")
                    first = read_range(url, Range="bytes=500-150000")
                    self.assertEqual(payload[500:150001], first)
                    mark = proxy.mark()
                    upstream_mark = upstream.mark()
                    # Small ranges that were never fetched as exact ranges but
                    # whose bytes are already present in cached 2 MiB-class
                    # blocks must not contact the origin.
                    small = read_range(url, Range="bytes=70000-70443")
                    self.assertEqual(payload[70000:70444], small)
                    crossing = read_range(url, Range="bytes=65500-65599")
                    self.assertEqual(payload[65500:65600], crossing)
                    stats = server_stats(proxy, mark)
                    self.assertEqual(2, stats["requests"])
                    self.assertEqual(
                        len(small) + len(crossing), stats["transferred_bytes"]
                    )
                    self.assertEqual(0, stats["upstream_bytes"])
                    self.assertEqual(0, stats["upstream_requests"])
                    self.assertEqual(0, stats["cache_misses"])
                    self.assertEqual(2, stats["cache_hits"])
                    self.assertEqual([], upstream.events_since(upstream_mark))

    def test_proxy_disk_block_cache_serves_small_range_after_restart(self):
        payload = bytes((index * 19 + 9) % 256 for index in range(300_000))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.parquet").write_bytes(payload)
            cache_dir = root / "shared-cache"
            with ControlledRangeServer(root=root, etag='"disk-small-v1"') as upstream:
                upstream_url = upstream.url("fixture.parquet")
                with ControlledRangeServer(
                    upstream_url=upstream_url,
                    upstream_cache_bytes=8 << 20,
                    upstream_cache_dir=cache_dir,
                    upstream_cache_block_bytes=65536,
                    upstream_cache_small_max_bytes=1024,
                ) as first_proxy:
                    self.assertEqual(
                        payload[500:150001],
                        read_range(
                            first_proxy.url("object.parquet"),
                            Range="bytes=500-150000",
                        ),
                    )
                mark = upstream.mark()
                with ControlledRangeServer(
                    upstream_url=upstream_url,
                    upstream_cache_bytes=8 << 20,
                    upstream_cache_dir=cache_dir,
                    upstream_cache_block_bytes=65536,
                    upstream_cache_small_max_bytes=1024,
                ) as second_proxy:
                    small = read_range(
                        second_proxy.url("object.parquet"),
                        Range="bytes=70000-70443",
                    )
                    self.assertEqual(payload[70000:70444], small)
                    stats = server_stats(second_proxy)
                    self.assertEqual(0, stats["upstream_bytes"])
                    self.assertEqual(0, stats["upstream_requests"])
                    self.assertEqual(1, stats["cache_hits"])
                    self.assertEqual(0, stats["cache_misses"])
                    self.assertEqual(
                        0, server_stats(upstream, mark)["requests"]
                    )

    def test_proxy_disk_cache_persists_across_server_instances(self):
        payload = bytes((index * 17 + 3) % 256 for index in range(300_000))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.parquet").write_bytes(payload)
            cache_dir = root / "shared-cache"
            with ControlledRangeServer(root=root, etag='"disk-v1"') as upstream:
                upstream_url = upstream.url("fixture.parquet")
                with ControlledRangeServer(
                    upstream_url=upstream_url,
                    upstream_cache_bytes=8 << 20,
                    upstream_cache_dir=cache_dir,
                    upstream_cache_block_bytes=65536,
                    upstream_cache_small_max_bytes=1024,
                ) as first_proxy:
                    self.assertEqual(
                        payload[1000:140001],
                        read_range(first_proxy.url("object.parquet"), Range="bytes=1000-140000"),
                    )
                    first_stats = server_stats(first_proxy)
                    self.assertGreater(first_stats["upstream_bytes"], 0)
                    self.assertEqual(3, first_stats["cache_misses"])
                upstream_mark = upstream.mark()
                with ControlledRangeServer(
                    upstream_url=upstream_url,
                    upstream_cache_bytes=8 << 20,
                    upstream_cache_dir=cache_dir,
                    upstream_cache_block_bytes=65536,
                    upstream_cache_small_max_bytes=1024,
                ) as second_proxy:
                    second = read_range(
                        second_proxy.url("object.parquet"), Range="bytes=1000-140000"
                    )
                    self.assertEqual(payload[1000:140001], second)
                    second_stats = server_stats(second_proxy)
                    self.assertEqual(0, second_stats["upstream_bytes"])
                    self.assertEqual(0, second_stats["upstream_requests"])
                    self.assertEqual(3, second_stats["cache_hits"])
                    self.assertEqual(
                        0, server_stats(upstream, upstream_mark)["requests"]
                    )

    def test_disk_cache_reads_refresh_eviction_recency(self):
        with tempfile.TemporaryDirectory() as directory:
            cache = UpstreamBlockCache(
                cache_bytes=100,
                cache_dir=Path(directory),
                block_bytes=10,
                small_max_bytes=10,
                object_key="object",
                object_size=1000,
                fetch_range=lambda low, high: (b"x" * (high - low + 1), 1),
                workers=1,
            )
            try:
                cache._write_disk("recent.bin", b"r" * 40)
                time.sleep(0.02)
                cache._write_disk("stale.bin", b"s" * 40)
                time.sleep(0.02)
                self.assertEqual(b"r" * 40, cache._read_disk("recent.bin", 40))
                time.sleep(0.02)
                cache._write_disk("new.bin", b"n" * 35)
                cache._enforce_global_limit()
                self.assertEqual(b"r" * 40, cache._read_disk("recent.bin", 40))
                self.assertEqual(b"n" * 35, cache._read_disk("new.bin", 35))
                self.assertIsNone(cache._read_disk("stale.bin", 40))
            finally:
                cache.close()

    def test_two_proxies_share_disk_cache_without_duplicate_or_corrupt_reads(self):
        payload = bytes((index * 29 + 11) % 256 for index in range(400_000))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "fixture.parquet").write_bytes(payload)
            cache_dir = root / "shared-cache"
            with ControlledRangeServer(root=root, etag='"shared-v1"') as upstream:
                upstream_url = upstream.url("fixture.parquet")
                servers = [
                    ControlledRangeServer(
                        upstream_url=upstream_url,
                        upstream_cache_bytes=16 << 20,
                        upstream_cache_dir=cache_dir,
                        upstream_cache_block_bytes=65536,
                        upstream_cache_small_max_bytes=1024,
                    ).start()
                    for _ in range(2)
                ]
                try:
                    import concurrent.futures

                    def fetch(server):
                        return read_range(
                            server.url("object.parquet"), Range="bytes=1000-250000"
                        )

                    with concurrent.futures.ThreadPoolExecutor(2) as executor:
                        results = list(executor.map(fetch, servers))
                    self.assertEqual(payload[1000:250001], results[0])
                    self.assertEqual(results[0], results[1])
                    upstream_stats = server_stats(upstream)
                    # Four 64 KiB blocks cover the range and are fetched once.
                    self.assertEqual(4, upstream_stats["requests"])
                    total_upstream = sum(
                        server_stats(server)["upstream_bytes"] for server in servers
                    )
                    self.assertEqual(4 * 65536, total_upstream)
                finally:
                    for server in servers:
                        server.stop()


if __name__ == "__main__":
    unittest.main()
