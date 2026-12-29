package dev.geoverse.bench;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Optional per-query accounting from the controlled localhost server.
 *
 * <p>When {@code OSM_METERING_URL} points at the controlled server's
 * {@code /__control} endpoint, each query brackets its work with a marker and
 * an accounting snapshot. The control calls are outside the measured query
 * interval. Without the environment variable all fields are omitted.
 */
final class OsmServerAccounting {
    record Accounting(long httpRequests, long requestedBytes, long transferredBytes,
            long upstreamRequests, long upstreamBytes, long cacheHits,
            long cacheMisses, long cacheWaits) {}

    private final String controlUrl;
    private final HttpClient client = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(10)).build();

    OsmServerAccounting(String controlUrl) {
        String trimmed = controlUrl.trim();
        while (trimmed.endsWith("/")) trimmed = trimmed.substring(0, trimmed.length() - 1);
        this.controlUrl = trimmed;
    }

    static OsmServerAccounting fromEnvironment() {
        String value = System.getenv("OSM_METERING_URL");
        if (value == null || value.trim().isEmpty()) return null;
        return new OsmServerAccounting(value);
    }

    long mark() throws Exception {
        String body = get("/mark");
        Matcher matcher = Pattern.compile("\"mark\"\\s*:\\s*(\\d+)").matcher(body);
        if (!matcher.find()) throw new IllegalStateException("control mark missing from response");
        return Long.parseLong(matcher.group(1));
    }

    Accounting accounting(long mark) throws Exception {
        String body = get("/accounting?mark=" + mark);
        return new Accounting(
                number(body, "http_requests"),
                number(body, "requested_bytes"),
                number(body, "transferred_bytes"),
                number(body, "upstream_requests"),
                number(body, "upstream_bytes"),
                number(body, "cache_hits"),
                number(body, "cache_misses"),
                number(body, "cache_waits"));
    }

    static String csvSuffix(Accounting accounting) {
        if (accounting == null) return ",,,,,,,,";
        return "," + accounting.httpRequests() + "," + accounting.requestedBytes() + ","
                + accounting.transferredBytes() + "," + accounting.upstreamRequests() + ","
                + accounting.upstreamBytes() + "," + accounting.cacheHits() + ","
                + accounting.cacheMisses() + "," + accounting.cacheWaits();
    }

    private String get(String suffix) throws Exception {
        HttpRequest request = HttpRequest.newBuilder(URI.create(controlUrl + suffix))
                .timeout(Duration.ofSeconds(10)).GET().build();
        HttpResponse<String> response = client.send(request, HttpResponse.BodyHandlers.ofString());
        if (response.statusCode() != 200) {
            throw new IllegalStateException("control endpoint returned HTTP " + response.statusCode());
        }
        return response.body();
    }

    private static long number(String body, String field) {
        Matcher matcher = Pattern.compile("\"" + Pattern.quote(field) + "\"\\s*:\\s*(\\d+)").matcher(body);
        if (!matcher.find()) {
            throw new IllegalStateException("control accounting field missing: " + field);
        }
        return Long.parseLong(matcher.group(1));
    }
}
