package dev.geoverse.bench;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import io.tileverse.storage.BatchReadResult;
import io.tileverse.storage.RangeRequest;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Offline transport probe invoked by the Python test suite. It exercises the
 * real OsmHttpRangeReader against a local instrumented HTTP server without
 * changing its production behavior.
 */
public final class OsmHttpRangeReaderProbe {
    private static final int SIZE = 1024;
    private static final byte[] DATA = new byte[SIZE];

    static {
        for (int index = 0; index < DATA.length; index++) DATA[index] = (byte) (index * 31 + 7);
    }

    public static void main(String[] args) throws Exception {
        profileParsing();
        coalescingGapSpanOverlapAndOrder();
        adjacentRangesMergeAtZeroGap();
        singleSequentialPreservesOrderAndDoesNotCoalesce();
        parallelExecutionUsesMultipleConnections();
        rejectedAndTruncatedResponses();
        budgetAndValidation();
        System.out.println("OsmHttpRangeReaderProbe: ALL PASSED");
    }

    private enum Mode { NORMAL, IGNORE_RANGE, BAD_STATUS, TRUNCATE, OVERSIZE, BAD_CONTENT_RANGE }

    private static void profileParsing() {
        OsmTransportProfile legacy = profile("single-sequential", null, null, null);
        assertTrue(!legacy.coalesce() && legacy.gapBytes() == 0 && legacy.maxBytes() == 0
                && legacy.parallelism() == 1, "legacy profile defaults");
        OsmTransportProfile parallel = profile("coalesced-parallel", null, null, null);
        assertTrue(parallel.coalesce() && parallel.gapBytes() == 65536
                && parallel.maxBytes() == 4 * 1024 * 1024 && parallel.parallelism() == 8,
                "parallel profile defaults");
        OsmTransportProfile named = profile("coalesced-parallel-3", 1024, 2048, null);
        assertTrue(named.parallelism() == 3 && named.gapBytes() == 1024
                && named.maxBytes() == 2048 && named.name().equals("coalesced-parallel-3"),
                "named profile overrides");
        expectFailureClass(() -> profile("unknown", null, null, null),
                IllegalArgumentException.class, "unknown transport profile");
        expectFailureClass(() -> profile("single-sequential", 1, null, null),
                IllegalArgumentException.class, "single-sequential");
        expectFailureClass(() -> profile("coalesced-parallel-0", null, null, null),
                IllegalArgumentException.class, "parallelism");
    }

    private record Recorded(String range, String ifMatch) {}

    private static final class Fixture implements AutoCloseable {
        final HttpServer server;
        final URI uri;
        final List<Recorded> requests = new ArrayList<>();
        final AtomicInteger active = new AtomicInteger();
        final AtomicInteger maxActive = new AtomicInteger();
        volatile Mode mode = Mode.NORMAL;
        volatile boolean fail412;
        volatile long delayMs;
        final String etag = "\"probe-v1\"";

        Fixture() throws IOException {
            server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.createContext("/fixture.parquet", this::handle);
            server.setExecutor(Executors.newCachedThreadPool(runnable -> {
                Thread thread = new Thread(runnable, "osm-range-probe-server");
                thread.setDaemon(true);
                return thread;
            }));
            server.start();
            uri = URI.create("http://127.0.0.1:" + server.getAddress().getPort() + "/fixture.parquet");
        }

        private void handle(HttpExchange exchange) throws IOException {
            try (exchange) {
                if ("HEAD".equals(exchange.getRequestMethod())) {
                    exchange.getResponseHeaders().set("ETag", etag);
                    exchange.getResponseHeaders().set("Content-Length", Integer.toString(SIZE));
                    exchange.sendResponseHeaders(200, -1);
                    return;
                }
                String range = exchange.getRequestHeaders().getFirst("Range");
                String ifMatch = exchange.getRequestHeaders().getFirst("If-Match");
                synchronized (requests) {
                    requests.add(new Recorded(range, ifMatch));
                }
                int nowActive = active.incrementAndGet();
                maxActive.accumulateAndGet(nowActive, Math::max);
                try {
                    if (delayMs > 0) Thread.sleep(delayMs);
                    if (fail412) {
                        exchange.sendResponseHeaders(412, -1);
                        return;
                    }
                    if (mode == Mode.IGNORE_RANGE) {
                        exchange.sendResponseHeaders(200, DATA.length);
                        exchange.getResponseBody().write(DATA);
                        return;
                    }
                    if (mode == Mode.BAD_STATUS) {
                        exchange.sendResponseHeaders(416, -1);
                        return;
                    }
                    int[] bounds = parseRange(range);
                    int start = bounds[0];
                    int end = bounds[1];
                    int length = end - start + 1;
                    String contentRange = mode == Mode.BAD_CONTENT_RANGE
                            ? "bytes 0-0/" + SIZE
                            : "bytes " + start + "-" + end + "/" + SIZE;
                    byte[] body = Arrays.copyOfRange(DATA, start, end + 1);
                    if (mode == Mode.TRUNCATE) {
                        body = Arrays.copyOf(body, body.length - 1);
                    } else if (mode == Mode.OVERSIZE) {
                        body = Arrays.copyOf(body, body.length + 1);
                    }
                    exchange.getResponseHeaders().set("Content-Range", contentRange);
                    exchange.getResponseHeaders().set("Accept-Ranges", "bytes");
                    exchange.getResponseHeaders().set("Content-Length", Integer.toString(body.length));
                    exchange.sendResponseHeaders(206, body.length);
                    exchange.getResponseBody().write(body);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    exchange.sendResponseHeaders(500, -1);
                } catch (IOException clientClosedEarly) {
                    // Rejecting an ignored 200 body closes the connection before the server finishes.
                } finally {
                    active.decrementAndGet();
                }
            }
        }

        private static int[] parseRange(String header) {
            if (header == null || !header.startsWith("bytes=")) throw new IllegalArgumentException("bad Range: " + header);
            String[] parts = header.substring("bytes=".length()).split("-", -1);
            int start = Integer.parseInt(parts[0]);
            int end = Integer.parseInt(parts[1]);
            if (start < 0 || end < start || end >= SIZE) throw new IllegalArgumentException("bad Range: " + header);
            return new int[] {start, end};
        }

        OsmHttpRangeReader reader(long budget, OsmTransportProfile profile) {
            return new OsmHttpRangeReader(uri, Duration.ofSeconds(5), budget, profile);
        }

        List<String> recordedRanges() {
            synchronized (requests) {
                return requests.stream().map(Recorded::range).toList();
            }
        }

        @Override
        public void close() {
            server.stop(0);
        }
    }

    private static OsmTransportProfile profile(String name, Integer gap, Integer max, Integer parallel) {
        return OsmTransportProfile.parse(name, gap, max, parallel);
    }

    private static RangeRequest request(int index, long offset, int length) {
        return RangeRequest.of(offset, length, ByteBuffer.allocate(length));
    }

    private static void assertTrue(boolean condition, String message) {
        if (!condition) throw new AssertionError(message);
    }

    private static void assertEquals(long expected, long actual, String message) {
        if (expected != actual) throw new AssertionError(message + " expected=" + expected + " actual=" + actual);
    }

    private static void assertArrayEquals(byte[] expected, byte[] actual, String message) {
        if (!Arrays.equals(expected, actual)) throw new AssertionError(message);
    }

    private static void assertTarget(RangeRequest request, int offset, int length, String message) {
        ByteBuffer target = request.target();
        target.flip();
        byte[] actual = new byte[target.remaining()];
        target.get(actual);
        byte[] expected = Arrays.copyOfRange(DATA, offset, offset + length);
        assertArrayEquals(expected, actual, message);
    }

    private static void coalescingGapSpanOverlapAndOrder() throws Exception {
        try (Fixture fixture = new Fixture()) {
            OsmHttpRangeReader reader = fixture.reader(1 << 20, profile("coalesced", 16, 40, 1));
            List<RangeRequest> requests = List.of(
                    request(0, 10, 8),
                    request(1, 30, 8),
                    request(2, 35, 8),
                    request(3, 80, 8),
                    request(4, 90, 8),
                    request(5, 120, 10),
                    request(6, 200, 0),
                    request(7, 500, 8),
                    request(8, 512, 8),
                    request(9, 524, 8),
                    request(10, 536, 8),
                    request(11, 548, 8));
            BatchReadResult result = reader.readRanges(requests);
            assertEquals(12, result.requests(), "result count");
            int[] expectedRead = {8, 8, 8, 8, 8, 10, 0, 8, 8, 8, 8, 8};
            for (int index = 0; index < expectedRead.length; index++) {
                assertEquals(expectedRead[index], result.bytesRead(index), "bytesRead[" + index + "]");
                int length = expectedRead[index];
                if (length > 0) assertTarget(requests.get(index), (int) requests.get(index).range().offset(), length,
                        "target[" + index + "]");
            }
            assertEquals(90, result.bytesRequested(), "bytesRequested");
            assertEquals(5, result.fetches(), "fetches");
            assertEquals(113, result.bytesTransferred(), "bytesTransferred");
            assertEquals(5, reader.httpRequests(), "httpRequests");
            assertEquals(113, reader.wireBytes(), "wireBytes");
            assertEquals(4, reader.coalescedRequests(), "coalescedRequests");
            assertEquals(26, reader.overfetchBytes(), "overfetchBytes");
            List<String> expectedRanges = List.of(
                    "bytes=10-42",
                    "bytes=80-97",
                    "bytes=120-129",
                    "bytes=500-531",
                    "bytes=536-555");
            assertEquals(expectedRanges.size(), fixture.recordedRanges().size(), "recorded request count");
            for (int index = 0; index < expectedRanges.size(); index++) {
                assertEquals(0, expectedRanges.get(index).compareTo(fixture.recordedRanges().get(index)),
                        "range[" + index + "]");
            }
            fixture.requests.forEach(recorded -> assertEquals(
                    0, fixture.etag.compareTo(recorded.ifMatch()), "If-Match header"));
            reader.close();
        }
    }

    private static void adjacentRangesMergeAtZeroGap() throws Exception {
        try (Fixture fixture = new Fixture()) {
            OsmHttpRangeReader reader = fixture.reader(1 << 20, profile("coalesced", 0, 64, 1));
            List<RangeRequest> requests = List.of(request(0, 600, 8), request(1, 608, 8), request(2, 609, 2));
            BatchReadResult result = reader.readRanges(requests);
            assertEquals(1, result.fetches(), "fetches");
            assertEquals(18, result.bytesRequested(), "bytesRequested");
            assertEquals(16, result.bytesTransferred(), "bytesTransferred");
            assertEquals(1, reader.httpRequests(), "httpRequests");
            assertEquals(1, reader.coalescedRequests(), "coalescedRequests");
            assertEquals(0, reader.overfetchBytes(), "overfetchBytes");
            assertEquals(1, fixture.recordedRanges().size(), "recorded request count");
            assertTrue("bytes=600-615".equals(fixture.recordedRanges().getFirst()),
                    "merged range: " + fixture.recordedRanges());
            assertTarget(requests.get(0), 600, 8, "target[0]");
            assertTarget(requests.get(1), 608, 8, "target[1]");
            assertTarget(requests.get(2), 609, 2, "target[2]");
            reader.close();
        }
    }

    private static void singleSequentialPreservesOrderAndDoesNotCoalesce() throws Exception {
        try (Fixture fixture = new Fixture()) {
            OsmHttpRangeReader reader = fixture.reader(1 << 20, profile("single-sequential", null, null, null));
            List<RangeRequest> requests = List.of(request(0, 100, 8), request(1, 20, 8), request(2, 104, 8));
            BatchReadResult result = reader.readRanges(requests);
            assertEquals(3, result.fetches(), "fetches");
            assertEquals(3, reader.httpRequests(), "httpRequests");
            assertEquals(24, reader.wireBytes(), "wireBytes");
            assertEquals(0, reader.overfetchBytes(), "overfetchBytes");
            assertEquals(0, reader.coalescedRequests(), "coalescedRequests");
            assertTrue(List.of("bytes=100-107", "bytes=20-27", "bytes=104-111")
                            .equals(fixture.recordedRanges()),
                    "legacy order/ranges: " + fixture.recordedRanges());
            assertTarget(requests.get(0), 100, 8, "target[0]");
            assertTarget(requests.get(1), 20, 8, "target[1]");
            assertTarget(requests.get(2), 104, 8, "target[2]");
            reader.close();
        }
    }

    private static void parallelExecutionUsesMultipleConnections() throws Exception {
        try (Fixture fixture = new Fixture()) {
            fixture.delayMs = 150;
            OsmHttpRangeReader reader = fixture.reader(1 << 20, profile("coalesced-parallel-4", 0, 4096, 4));
            List<RangeRequest> requests = List.of(
                    request(0, 0, 8), request(1, 100, 8), request(2, 200, 8), request(3, 300, 8));
            long started = System.nanoTime();
            BatchReadResult result = reader.readRanges(requests);
            double elapsedMs = (System.nanoTime() - started) / 1_000_000.0;
            assertEquals(4, result.fetches(), "fetches");
            assertEquals(4, reader.httpRequests(), "httpRequests");
            assertTrue(fixture.maxActive.get() >= 2,
                    "expected concurrent HTTP ranges, maxActive=" + fixture.maxActive.get());
            assertTrue(elapsedMs < 450.0,
                    "parallel 4x150ms should not serialize; elapsedMs=" + elapsedMs);
            for (int index = 0; index < 4; index++) {
                assertTarget(requests.get(index), index * 100, 8, "target[" + index + "]");
            }
            reader.close();
        }
    }

    private static void rejectedAndTruncatedResponses() throws Exception {
        assertFailure(Mode.IGNORE_RANGE, "Range returned HTTP 200");
        assertFailure(Mode.BAD_STATUS, "Range returned HTTP 416");
        assertFailure(Mode.TRUNCATE, "truncated/oversized Range body");
        assertFailure(Mode.OVERSIZE, "truncated/oversized Range body");
        assertFailure(Mode.BAD_CONTENT_RANGE, "invalid Content-Range");
        try (Fixture fixture = new Fixture()) {
            OsmHttpRangeReader reader = fixture.reader(1 << 20, profile("single-sequential", null, null, null));
            fixture.fail412 = true;
            expectFailure(reader, "snapshot changed (HTTP 412)");
            reader.close();
        }
    }

    private static void assertFailure(Mode mode, String messagePart) throws Exception {
        try (Fixture fixture = new Fixture()) {
            OsmHttpRangeReader reader = fixture.reader(1 << 20, profile("single-sequential", null, null, null));
            fixture.mode = mode;
            expectFailure(reader, messagePart);
            assertTrue(fixture.recordedRanges().size() == 1, "one attempted HTTP request for " + mode);
            reader.close();
        }
    }

    private static void expectFailure(OsmHttpRangeReader reader, String messagePart) {
        try {
            reader.readRange(20, 8, ByteBuffer.allocate(8));
            throw new AssertionError("expected failure containing: " + messagePart);
        } catch (IllegalStateException failure) {
            if (failure.getMessage() == null || !failure.getMessage().contains(messagePart)) {
                throw new AssertionError("unexpected failure message: " + failure.getMessage(), failure);
            }
        }
    }

    private static void budgetAndValidation() throws Exception {
        try (Fixture fixture = new Fixture()) {
            OsmHttpRangeReader reader = fixture.reader(8, profile("single-sequential", null, null, null));
            ByteBuffer first = ByteBuffer.allocate(4);
            assertEquals(4, reader.readRange(0, 4, first), "single read bytes");
            first.flip();
            byte[] actual = new byte[4];
            first.get(actual);
            assertArrayEquals(Arrays.copyOfRange(DATA, 0, 4), actual, "single read content");
            expectFailureClass(() -> reader.readRange(4, 5, ByteBuffer.allocate(5)),
                    IllegalStateException.class, "transfer budget exceeded");
            assertEquals(1, reader.httpRequests(), "only first read reached HTTP");
            expectFailureClass(() -> reader.readRange(SIZE + 1, 1, ByteBuffer.allocate(1)),
                    IllegalArgumentException.class, "range outside object");
            expectFailureClass(() -> reader.readRange(0, 1, ByteBuffer.allocate(0)),
                    IllegalArgumentException.class, "remaining space");
            assertEquals(0, reader.readRange(SIZE, 0, ByteBuffer.allocate(0)), "zero length read");
            assertEquals(1, reader.httpRequests(), "zero-length or invalid reads must not issue HTTP");
            reader.close();
        }
    }

    private static void expectFailureClass(Runnable action, Class<? extends Throwable> type, String messagePart) {
        try {
            action.run();
            throw new AssertionError("expected " + type.getSimpleName() + " containing " + messagePart);
        } catch (Throwable failure) {
            if (!type.isInstance(failure)) {
                throw new AssertionError("expected " + type.getSimpleName() + " but got " + failure, failure);
            }
            if (messagePart != null && (failure.getMessage() == null
                    || !failure.getMessage().contains(messagePart))) {
                throw new AssertionError("unexpected message: " + failure.getMessage(), failure);
            }
        }
    }
}
