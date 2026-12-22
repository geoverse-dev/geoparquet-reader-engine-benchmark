# OpenPlanetData OSM reader benchmark

This extension benchmarks geographically bounded reads of the public optimized
OpenPlanetData OSM planet without S3 credentials or a full-planet download. It is
a reader benchmark, not a GeoServer benchmark. The existing Overture commands,
`bbox-v1` contract, and historical `results/` content are unchanged.

The companion
[OpenPlanetData GeoParquet optimization record](https://github.com/geoverse-dev/openplanetdata-geoparquet-optimization)
preserves historical reports, selected sanitized run packages, producer
provenance and subsequent Parquetry/GeoServer Cloud investigations. This
repository remains canonical for executable benchmark code.

The dataset complements the regional Overture layouts with a single, roughly
187 GB, globally distributed OSM GeoParquet. It is useful for measuring practical
remote-read latency, spatial pruning and read amplification, cache reuse across
nearby and distant windows, thematic MAP filtering, and the cost of consuming
complete features from a planet-scale object. It does not by itself isolate the
reader implementation from network, cache, object layout or runtime effects.

## Current implementation status

The implemented v1 foundation includes deterministic workloads, a separate
`osm-bbox-v1` DOUBLE/composite-identity contract, canonical Python validation,
an OSM-like multi-row-group fixture, strict conditional HTTP Range access,
bounded footer/pruning diagnostics, DuckDB row and Arrow adapters, safe run
directories and manifests, offline Markdown/HTML reporting, bounded packaging,
and a parquet-java `InputFile`/`SeekableInputStream` for objects larger than 2
GiB. Offline tests cover ignored Range responses, truncation, validator changes,
budget aborts, invalid bboxes, maps, large signed IDs, and Overture regressions.

All three readers are executable remotely: DuckDB/httpfs, Parquetry with a
controlled Tileverse `RangeReader`, and parquet-java with a controlled
`InputFile`/`SeekableInputStream`. DuckDB Arrow remains a fourth configuration,
not a separate reader. The Java transports require HTTP 206, verify
`Content-Range`, use strong ETags with `If-Match`, stream bodies so an ignored
Range is rejected before materialization, and enforce the configured byte
budget. Every multi-reader run writes `validation.csv` and fails on count or
canonical-hash disagreement.

Remaining compatibility gaps are explicit:

- Cache/memory/concurrency/version targets expose the required safety interface,
  but controlled cache counters, resource sampling, real concurrent execution,
  and isolated version builds are not yet implemented. They fail or remain
  sequential rather than emitting misleading metrics. `osm-versions` validates
  the version matrix and exits nonzero with the gap stated.

These gaps apply to the extended cache, memory, concurrency and version modes.
They must be resolved before those modes are described as complete. The core
spatial and thematic workloads are executable across the three readers, with
DuckDB Arrow reported as an additional DuckDB materialization configuration.

## Safe local commands

All offline validation (including the original test suite):

```bash
make osm-test
make osm-build
```

The following commands access the public object. They never download it in full;
the HTTP guard rejects a `200` response to a Range request before reading its
body. `osm-check` transfers only a tiny probe. Metadata defaults to a 128 MiB
hard Range-client budget.

```bash
make osm-check
RUN_DIR=results/osm/my-metadata make osm-metadata
RUN_DIR=results/osm/my-smoke make osm-smoke
RUN_DIR=results/osm/my-quick REPEATS=3 MAX_TRANSFER_GIB=20 make osm-quick
RUN_DIR=results/osm/my-themes REPEATS=3 make osm-thematic
RUN_DIR=results/osm/my-smoke make osm-report
RUN_DIR=results/osm/my-smoke make osm-package
RUN_DIR=results/osm/my-suite make osm-suite
```

The default reader set is `duckdb,parquetry,parquet-java`. Supported overrides are `OSM_URL`, `READERS`, `WORKLOAD`, `OPERATIONS`,
`REPEATS`, `WARMUPS`, `THREADS`, `MEMORY`, `MAX_TRANSFER_GIB`, `QUERY_TIMEOUT`,
`RUN_DIR`, `JAVA25_HOME`, `JAVA17_HOME`, and `ALLOW_LARGE_RUN`. The orchestrator prints the resolved plan and
refuses to overwrite a non-empty run directory. Extended spatial, memory,
concurrency, and version work requires `ALLOW_LARGE_RUN=1`. DuckDB/httpfs does
not expose a reliable hard wire-byte counter here, so its transfer budget is
recorded as estimated/not enforced and paired with a process timeout; it must
not be reported as measured network traffic.

Parquetry cache behavior is explicit: `CACHE_BYTES` defaults to 2 GiB and
`CACHE_MAX_READ_BYTES` to 512 MiB. The latter determines which individual reads
are eligible for caching instead of bypassing it. Per-query cache hits, misses,
bypass calls/bytes and physical HTTP bytes are recorded. Use
`config/osm/workload-cache-probe.csv` for a bounded one-location repeat before
raising any transfer budget.

`planet-latest` is mutable. Each run probes HEAD and a bounded Range before and
after execution, records resolved URL, length, ETag, Last-Modified, UTC times,
repository state, workload hash and runtime, and rejects changed validators.
Multipart ETags are treated only as validators, never content hashes. Results
from different snapshots must not be combined.

## Query semantics

`osm-bbox-v1` uses inclusive physical bbox overlap with DOUBLE parameters. It
excludes null, non-finite and inverted bboxes. Identity is `(osm_type, osm_id)`.
The operation consumes the requested columns; `features` and `thematic` consume
IDs, WKB, bbox, and the complete tags map. No `LIMIT` or count shortcut is used.
Thematic MAP filtering is residual unless the reader proves otherwise. Windows
crossing the antimeridian are rejected in v1, and bbox overlap is not exact
geometry intersection.

Workload widths are longitude/latitude degrees and therefore do not represent
equal physical areas. Zurich and Sydney are proposed centers, not claimed as
exact replications of prior PR measurements. No benchmark result is committed
or claimed by this implementation.

See also the [static implementation audit](OPENPLANETDATA_OSM_IMPLEMENTATION_AUDIT.md),
which records implemented behavior and compatibility limitations without
performing a remote run.
