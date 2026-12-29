package dev.geoverse.bench;

import java.io.EOFException;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.ByteBuffer;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicLong;
import org.apache.parquet.io.InputFile;
import org.apache.parquet.io.SeekableInputStream;

/** Seekable public-HTTPS InputFile. A server returning a full-object 200 is rejected. */
public final class HttpRangeInputFile implements InputFile {
    private final URI uri;
    private final HttpClient client;
    private final Duration timeout;
    private final long length;
    private final String etag;
    private final long budgetBytes;
    /** Cumulative across the InputFile lifetime; resetCounters() does not reset it. */
    private final AtomicLong budgetUsedBytes = new AtomicLong();
    private final AtomicLong transferredBytes = new AtomicLong();
    private final AtomicLong httpRequests = new AtomicLong();
    private final AtomicLong requestedBytes = new AtomicLong();

    public HttpRangeInputFile(URI uri, Duration timeout) throws IOException {
        this(uri, timeout, Long.MAX_VALUE);
    }

    public HttpRangeInputFile(URI uri, Duration timeout, long budgetBytes) throws IOException {
        this.uri = uri;
        this.timeout = timeout;
        this.budgetBytes = budgetBytes;
        this.client = HttpClient.newBuilder().connectTimeout(timeout).followRedirects(HttpClient.Redirect.NORMAL).build();
        HttpRequest request = HttpRequest.newBuilder(uri).timeout(timeout).header("Accept-Encoding", "identity").header("User-Agent", "geoverse-geoparquet-reader-benchmark/1.0").method("HEAD", HttpRequest.BodyPublishers.noBody()).build();
        HttpResponse<Void> response = send(request, HttpResponse.BodyHandlers.discarding());
        if (response.statusCode() / 100 != 2) throw new IOException("HEAD returned HTTP " + response.statusCode());
        this.length = response.headers().firstValueAsLong("Content-Length").orElseThrow(() -> new IOException("missing Content-Length"));
        this.etag = response.headers().firstValue("ETag").filter(value -> !value.startsWith("W/")).orElse(null);
    }

    @Override public long getLength() { return length; }
    @Override public SeekableInputStream newStream() { return new Stream(); }

    private <T> HttpResponse<T> send(HttpRequest request, HttpResponse.BodyHandler<T> handler) throws IOException {
        try { return client.send(request, handler); }
        catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); throw new IOException("HTTP interrupted", interrupted); }
    }

    private final class Stream extends SeekableInputStream {
        private long position;
        private boolean closed;
        @Override public long getPos() throws IOException { ensureOpen(); return position; }
        @Override public void seek(long newPos) throws IOException {
            ensureOpen(); if (newPos < 0 || newPos > length) throw new EOFException("seek outside object: " + newPos); position = newPos;
        }
        @Override public int read() throws IOException { byte[] one = new byte[1]; return read(one, 0, 1) < 0 ? -1 : one[0] & 0xff; }
        @Override public int read(byte[] target, int offset, int requested) throws IOException {
            ensureOpen(); java.util.Objects.checkFromIndexSize(offset, requested, target.length);
            if (requested == 0) return 0; if (position == length) return -1;
            int count = (int)Math.min((long)requested, length - position);
            reserveBudget(count);
            httpRequests.incrementAndGet();
            requestedBytes.addAndGet(count);
            long end = position + count - 1;
            HttpRequest.Builder builder = HttpRequest.newBuilder(uri).timeout(timeout)
                    .header("Accept-Encoding", "identity").header("User-Agent", "geoverse-geoparquet-reader-benchmark/1.0").header("Range", "bytes=" + position + "-" + end).GET();
            if (etag != null) builder.header("If-Match", etag);
            HttpResponse<java.io.InputStream> response = send(builder.build(), HttpResponse.BodyHandlers.ofInputStream());
            if (response.statusCode() == 412) { response.body().close(); throw new IOException("snapshot changed (HTTP 412)"); }
            if (response.statusCode() != 206) { response.body().close(); throw new IOException("Range GET returned HTTP " + response.statusCode()); }
            String expected = "bytes " + position + "-" + end + "/" + length;
            if (!expected.equals(response.headers().firstValue("Content-Range").orElse(""))) throw new IOException("invalid Content-Range");
            byte[] body; try (var stream = response.body()) { body = stream.readNBytes(count + 1); }
            if (body.length != count) throw new EOFException("truncated/oversized Range response");
            System.arraycopy(body, 0, target, offset, count); position += count; transferredBytes.addAndGet(count); return count;
        }
        @Override public int read(ByteBuffer target) throws IOException {
            if (!target.hasRemaining()) return 0;
            byte[] bytes = new byte[target.remaining()]; int count = read(bytes, 0, bytes.length);
            if (count > 0) target.put(bytes, 0, count); return count;
        }
        @Override public void readFully(ByteBuffer target) throws IOException {
            while (target.hasRemaining()) { int count = read(target); if (count < 0) throw new EOFException(); }
        }
        @Override public void readFully(byte[] bytes) throws IOException { readFully(bytes, 0, bytes.length); }
        @Override public void readFully(byte[] bytes, int offset, int count) throws IOException {
            int read = 0; while (read < count) { int value = read(bytes, offset + read, count - read); if (value < 0) throw new EOFException(); read += value; }
        }
        @Override public void close() { closed = true; }
        private void ensureOpen() throws IOException { if (closed) throw new IOException("stream closed"); }
    }
    private void reserveBudget(int count) throws IOException {
        while (true) {
            long current = budgetUsedBytes.get();
            if (count > budgetBytes - current) throw new IOException("transfer budget exceeded");
            if (budgetUsedBytes.compareAndSet(current, current + count)) return;
        }
    }
    long httpRequests() { return httpRequests.get(); }
    long transferredBytes() { return transferredBytes.get(); }
    long requestedBytes() { return requestedBytes.get(); }
    long budgetUsedBytes() { return budgetUsedBytes.get(); }
    void resetCounters() {
        transferredBytes.set(0);
        httpRequests.set(0);
        requestedBytes.set(0);
    }
}
