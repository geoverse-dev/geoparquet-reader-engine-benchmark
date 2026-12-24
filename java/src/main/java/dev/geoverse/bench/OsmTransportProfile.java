package dev.geoverse.bench;

/**
 * Explicit transport profile for the controlled HTTP adapter.
 *
 * <p>The legacy profile preserves one HTTP Range request per caller range and
 * never parallelizes. The coalesced profiles merge nearby ranges under fixed
 * gap/span limits, optionally executing the merged requests with a bounded
 * thread pool. Profile parameters are reported with every result row.
 */
record OsmTransportProfile(String name, boolean coalesce, int gapBytes,
                           int maxBytes, int parallelism) {
    static final int DEFAULT_GAP_BYTES = 64 * 1024;
    static final int DEFAULT_MAX_BYTES = 4 * 1024 * 1024;
    static final int DEFAULT_PARALLELISM = 8;

    static OsmTransportProfile parse(String requested, Integer gapOverride,
                                     Integer maxOverride, Integer parallelismOverride) {
        String name = requested == null || requested.isBlank()
                ? "single-sequential" : requested.trim();
        boolean coalesce;
        int gap;
        int max;
        int parallelism;
        if ("single-sequential".equals(name)) {
            coalesce = false;
            gap = 0;
            max = 0;
            parallelism = 1;
        } else if ("coalesced".equals(name)) {
            coalesce = true;
            gap = DEFAULT_GAP_BYTES;
            max = DEFAULT_MAX_BYTES;
            parallelism = 1;
        } else if ("coalesced-parallel".equals(name)) {
            coalesce = true;
            gap = DEFAULT_GAP_BYTES;
            max = DEFAULT_MAX_BYTES;
            parallelism = DEFAULT_PARALLELISM;
        } else if (name.startsWith("coalesced-parallel-")) {
            coalesce = true;
            gap = DEFAULT_GAP_BYTES;
            max = DEFAULT_MAX_BYTES;
            parallelism = parsePositive(
                    name.substring("coalesced-parallel-".length()), "parallelism in profile name");
        } else {
            throw new IllegalArgumentException("unknown transport profile: " + name);
        }
        if (gapOverride != null) gap = gapOverride;
        if (maxOverride != null) max = maxOverride;
        if (parallelismOverride != null) parallelism = parallelismOverride;
        if (!coalesce && (gap != 0 || max != 0 || parallelism != 1)) {
            throw new IllegalArgumentException(
                    "single-sequential does not accept coalescing or parallelism overrides");
        }
        if (gap < 0) throw new IllegalArgumentException("coalesce gap must be >= 0");
        if (coalesce && max <= 0) throw new IllegalArgumentException("coalesce max bytes must be > 0");
        if (parallelism < 1) throw new IllegalArgumentException("parallelism must be >= 1");
        return new OsmTransportProfile(name, coalesce, gap, max, parallelism);
    }

    private static int parsePositive(String value, String label) {
        try {
            int parsed = Integer.parseInt(value);
            if (parsed < 1) throw new IllegalArgumentException(label + " must be >= 1");
            return parsed;
        } catch (NumberFormatException failure) {
            throw new IllegalArgumentException(label + " must be an integer: " + value, failure);
        }
    }
}
