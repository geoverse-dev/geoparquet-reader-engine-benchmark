package dev.geoverse.bench;

import io.tileverse.storage.BatchReadResult;
import io.tileverse.storage.RangeReader;
import io.tileverse.storage.RangeRequest;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.OptionalLong;
import java.util.concurrent.CancellationException;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Conditional, bounded HTTP RangeReader for the controlled OSM benchmark.
 *
 * <p>Transport behavior is selected explicitly with {@link OsmTransportProfile}.
 * The reader never accepts a non-206 response or a full-object body, always
 * validates Content-Range and body length, uses strong ETags with If-Match and
 * enforces a cumulative byte budget on the coalesced wire spans it requests.
 * Query counter resets do not reset the cumulative budget.
 */
final class OsmHttpRangeReader implements RangeReader {
    private final URI uri;
    private final HttpClient client;
    private final Duration timeout;
    private final long size;
    private final String etag;
    private final long budget;
    private final OsmTransportProfile profile;
    private final ExecutorService pool;
    private final AtomicLong httpRequests = new AtomicLong();
    private final AtomicLong wireBytes = new AtomicLong();
    private final AtomicLong coalescedRequests = new AtomicLong();
    private final AtomicLong overfetchBytes = new AtomicLong();
    /** Cumulative across the reader lifetime; never reset per benchmark query. */
    private final AtomicLong reservedBudgetBytes = new AtomicLong();

    OsmHttpRangeReader(URI uri, Duration timeout, long budget) {
        this(uri, timeout, budget, OsmTransportProfile.parse("single-sequential", null, null, null));
    }

    OsmHttpRangeReader(URI uri, Duration timeout, long budget, OsmTransportProfile profile) {
        this.uri = uri;
        this.timeout = timeout;
        this.budget = budget;
        this.profile = profile;
        this.client = HttpClient.newBuilder().connectTimeout(timeout)
                .followRedirects(HttpClient.Redirect.NORMAL).build();
        this.pool = profile.parallelism() > 1
                ? Executors.newFixedThreadPool(profile.parallelism(), runnable -> {
                    Thread thread = new Thread(runnable, "osm-http-range-worker");
                    thread.setDaemon(true);
                    return thread;
                })
                : null;
        HttpResponse<Void> response = send(base().method("HEAD", HttpRequest.BodyPublishers.noBody()).build(),
                HttpResponse.BodyHandlers.discarding());
        if (response.statusCode() / 100 != 2) {
            throw new IllegalStateException("HEAD returned HTTP " + response.statusCode());
        }
        this.size = response.headers().firstValueAsLong("Content-Length")
                .orElseThrow(() -> new IllegalStateException("missing Content-Length"));
        this.etag = response.headers().firstValue("ETag")
                .filter(value -> !value.startsWith("W/")).orElse(null);
    }

    @Override
    public ByteBuffer readRange(long offset, int length) {
        ByteBuffer target = ByteBuffer.allocate(length);
        readRange(offset, length, target);
        target.flip();
        return target;
    }

    @Override
    public int readRange(long offset, int length, ByteBuffer target) {
        if (offset < 0 || length < 0 || offset > size || length > size - offset) {
            throw new IllegalArgumentException("range outside object");
        }
        if (target == null) throw new IllegalArgumentException("target buffer cannot be null");
        if (target.remaining() < length) {
            throw new IllegalArgumentException("target buffer does not have enough remaining space");
        }
        if (length == 0) return 0;
        return readRanges(List.of(RangeRequest.of(offset, length, target))).bytesRead(0);
    }

    @Override
    public BatchReadResult readRanges(List<RangeRequest> requests) {
        RangeRequest.validate(requests);
        if (requests.isEmpty()) return BatchReadResult.EMPTY;
        long requestedBytes = 0;
        for (RangeRequest request : requests) {
            long offset = request.range().offset();
            int length = request.range().length();
            if (offset > size || length > size - offset) {
                throw new IllegalArgumentException("range outside object");
            }
            requestedBytes += length;
        }
        long fetchBefore = httpRequests.get();
        long wireBefore = wireBytes.get();
        int[] bytesRead = new int[requests.size()];
        List<FetchGroup> groups = profile.coalesce()
                ? planCoalesced(requests) : planSingle(requests);
        execute(groups, bytesRead);
        return BatchReadResult.of(requests, bytesRead,
                httpRequests.get() - fetchBefore, wireBytes.get() - wireBefore, 0L);
    }

    private List<FetchGroup> planSingle(List<RangeRequest> requests) {
        List<FetchGroup> groups = new ArrayList<>();
        for (int index = 0; index < requests.size(); index++) {
            RangeRequest request = requests.get(index);
            int length = request.range().length();
            if (length == 0) continue;
            FetchEntry entry = new FetchEntry(index, request);
            groups.add(new FetchGroup(entry.offset(), entry.end(), List.of(entry)));
        }
        return groups;
    }

    private List<FetchGroup> planCoalesced(List<RangeRequest> requests) {
        List<FetchEntry> entries = new ArrayList<>();
        for (int index = 0; index < requests.size(); index++) {
            RangeRequest request = requests.get(index);
            if (request.range().length() > 0) entries.add(new FetchEntry(index, request));
        }
        entries.sort(Comparator.comparingLong(FetchEntry::offset).thenComparingInt(FetchEntry::length));
        List<FetchGroup> groups = new ArrayList<>();
        if (entries.isEmpty()) return groups;
        long groupStart = entries.getFirst().offset();
        long groupEnd = entries.getFirst().end();
        List<FetchEntry> groupEntries = new ArrayList<>();
        groupEntries.add(entries.getFirst());
        for (int index = 1; index < entries.size(); index++) {
            FetchEntry entry = entries.get(index);
            long candidateEnd = Math.max(groupEnd, entry.end());
            long gap = entry.offset() >= groupEnd ? entry.offset() - groupEnd : 0;
            boolean gapAllowed = gap <= profile.gapBytes();
            boolean spanAllowed = candidateEnd - groupStart <= profile.maxBytes();
            if (gapAllowed && spanAllowed) {
                groupEntries.add(entry);
                groupEnd = candidateEnd;
            } else {
                groups.add(new FetchGroup(groupStart, groupEnd, groupEntries));
                groupStart = entry.offset();
                groupEnd = entry.end();
                groupEntries = new ArrayList<>();
                groupEntries.add(entry);
            }
        }
        groups.add(new FetchGroup(groupStart, groupEnd, groupEntries));
        return groups;
    }

    private void execute(List<FetchGroup> groups, int[] bytesRead) {
        if (groups.isEmpty()) return;
        if (pool == null || groups.size() == 1) {
            for (FetchGroup group : groups) fetchAndApply(group, bytesRead);
            return;
        }
        List<Future<?>> futures = new ArrayList<>(groups.size());
        for (FetchGroup group : groups) {
            futures.add(pool.submit(() -> {
                fetchAndApply(group, bytesRead);
                return null;
            }));
        }
        RuntimeException failure = null;
        boolean interrupted = false;
        for (Future<?> future : futures) {
            try {
                future.get();
            } catch (InterruptedException failureInterrupt) {
                interrupted = true;
                if (failure == null) {
                    failure = new IllegalStateException("HTTP range batch interrupted", failureInterrupt);
                }
                for (Future<?> other : futures) other.cancel(true);
            } catch (ExecutionException failureExecution) {
                if (failure == null) failure = unwrap(failureExecution.getCause());
            } catch (CancellationException ignored) {
                // A failed/interrupted sibling cancels queued work; the first failure wins.
            }
        }
        if (interrupted) Thread.currentThread().interrupt();
        if (failure != null) throw failure;
    }

    private static RuntimeException unwrap(Throwable failure) {
        if (failure instanceof RuntimeException runtime) return runtime;
        if (failure instanceof Error error) throw error;
        return new IllegalStateException(failure);
    }

    private void fetchAndApply(FetchGroup group, int[] bytesRead) {
        byte[] body = fetchSpan(group.start(), group.length());
        for (FetchEntry entry : group.entries()) {
            int relative = Math.toIntExact(entry.offset() - group.start());
            entry.target().put(ByteBuffer.wrap(body, relative, entry.length()));
            bytesRead[entry.index()] = entry.length();
        }
        if (group.entries().size() > 1) coalescedRequests.incrementAndGet();
        if (group.overfetchBytes() > 0) overfetchBytes.addAndGet(group.overfetchBytes());
    }

    private byte[] fetchSpan(long start, int length) {
        long end = start + length - 1;
        reserveBudget(length);
        httpRequests.incrementAndGet();
        HttpRequest.Builder builder = base().header("Range", "bytes=" + start + "-" + end);
        if (etag != null) builder.header("If-Match", etag);
        HttpResponse<InputStream> response = send(builder.GET().build(),
                HttpResponse.BodyHandlers.ofInputStream());
        if (response.statusCode() == 412) {
            closeQuietly(response.body());
            throw new IllegalStateException("snapshot changed (HTTP 412)");
        }
        if (response.statusCode() != 206) {
            closeQuietly(response.body());
            throw new IllegalStateException("Range returned HTTP " + response.statusCode());
        }
        String expected = "bytes " + start + "-" + end + "/" + size;
        if (!expected.equals(response.headers().firstValue("Content-Range").orElse(""))) {
            closeQuietly(response.body());
            throw new IllegalStateException("invalid Content-Range");
        }
        byte[] body;
        try (InputStream stream = response.body()) {
            body = stream.readNBytes(length + 1);
        } catch (IOException failure) {
            throw new UncheckedIOException(failure);
        }
        wireBytes.addAndGet(body.length);
        if (body.length != length) throw new IllegalStateException("truncated/oversized Range body");
        return body;
    }

    private void reserveBudget(int length) {
        while (true) {
            long current = reservedBudgetBytes.get();
            if (length > budget - current) throw new IllegalStateException("transfer budget exceeded");
            long next = current + length;
            if (reservedBudgetBytes.compareAndSet(current, next)) return;
        }
    }

    private static void closeQuietly(InputStream stream) {
        if (stream == null) return;
        try {
            stream.close();
        } catch (IOException ignored) {
            // Closing an already-failed response must not mask the transport error.
        }
    }

    @Override
    public OptionalLong size() {
        return OptionalLong.of(size);
    }

    @Override
    public String getSourceIdentifier() {
        return uri.toString();
    }

    @Override
    public void close() throws IOException {
        if (pool != null) pool.shutdownNow();
    }

    long httpRequests() { return httpRequests.get(); }
    long wireBytes() { return wireBytes.get(); }
    long coalescedRequests() { return coalescedRequests.get(); }
    long overfetchBytes() { return overfetchBytes.get(); }

    void reset() {
        httpRequests.set(0);
        wireBytes.set(0);
        coalescedRequests.set(0);
        overfetchBytes.set(0);
    }

    private HttpRequest.Builder base() {
        return HttpRequest.newBuilder(uri).timeout(timeout)
                .header("Accept-Encoding", "identity")
                .header("User-Agent", "geoverse-geoparquet-reader-benchmark/1.0");
    }

    private <T> HttpResponse<T> send(HttpRequest request, HttpResponse.BodyHandler<T> handler) {
        try {
            return client.send(request, handler);
        } catch (InterruptedException failure) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(failure);
        } catch (IOException failure) {
            throw new UncheckedIOException(failure);
        }
    }

    private record FetchEntry(int index, RangeRequest request) {
        long offset() { return request.range().offset(); }
        int length() { return request.range().length(); }
        long end() { return offset() + length(); }
        ByteBuffer target() { return request.target(); }
    }

    private static final class FetchGroup {
        private final long start;
        private final int length;
        private final List<FetchEntry> entries;
        private final long overfetchBytes;

        FetchGroup(long start, long end, List<FetchEntry> entries) {
            this.start = start;
            this.length = Math.toIntExact(end - start);
            this.entries = List.copyOf(entries);
            long unionEnd = -1;
            long unionBytes = 0;
            for (FetchEntry entry : entries) {
                if (entry.offset() >= unionEnd) {
                    unionBytes += entry.length();
                    unionEnd = entry.end();
                } else if (entry.end() > unionEnd) {
                    unionBytes += entry.end() - unionEnd;
                    unionEnd = entry.end();
                }
            }
            this.overfetchBytes = length - unionBytes;
        }

        long start() { return start; }
        int length() { return length; }
        List<FetchEntry> entries() { return entries; }
        long overfetchBytes() { return overfetchBytes; }
    }
}
