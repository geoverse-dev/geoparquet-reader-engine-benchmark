import http.server
import socketserver
import threading
import unittest

from python.osm_http import BudgetExceeded, RangeClient, RangeError

DATA = bytes(range(256)) * 8


class Handler(http.server.BaseHTTPRequestHandler):
    mode = "range"
    etag = '"fixture-v1"'
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(DATA)))
        self.send_header("ETag", self.etag)
        self.end_headers()

    def do_GET(self):
        if self.headers.get("If-Match") != self.etag:
            self.send_response(412)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.mode == "ignore":
            self.send_response(200)
            self.send_header("Content-Length", str(len(DATA)))
            self.end_headers()
            self.wfile.write(DATA)
            return
        start, end = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
        body = DATA[start : end + 1]
        if self.mode == "truncate":
            body = body[:-1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(DATA)}")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class HttpRangeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = socketserver.TCPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/fixture.parquet"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Handler.mode = "range"
        Handler.etag = '"fixture-v1"'

    def test_probe_range_and_budget(self):
        client = RangeClient(self.url, budget_bytes=20)
        client.probe()
        self.assertEqual(DATA[:4], client.read(0, 4))
        with self.assertRaises(BudgetExceeded):
            client.read(0, 1)

    def test_rejects_ignored_range_without_body(self):
        Handler.mode = "ignore"
        client = RangeClient(self.url)
        client.head()
        with self.assertRaises(RangeError):
            client.read(0, 4)

    def test_rejects_truncation(self):
        Handler.mode = "truncate"
        client = RangeClient(self.url)
        client.head()
        with self.assertRaises(RangeError):
            client.read(0, 4)

    def test_snapshot_change(self):
        client = RangeClient(self.url)
        client.head()
        Handler.etag = '"fixture-v2"'
        with self.assertRaises(RangeError):
            client.head()
