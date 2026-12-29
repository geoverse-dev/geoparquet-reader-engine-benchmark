# OpenPlanetData OSM reader benchmark

[Leer en español](OPENPLANETDATA_OSM_BENCHMARK.es.md)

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
The Track A layer adds a controlled localhost HTTP Range server that meters all
readers under the same request/byte accounting, explicit versioned cache
profiles (`cache-off`, `cache-on`, `native-default`), explicit Parquetry
transport profiles, per-row provenance fields, and a fresh-directory matrix
runner (`scripts/run-osm-matrix.py`). See
[OSM benchmark profiles](OSM_BENCHMARK_PROFILES.md) for the profile and reporting
contract; canonical definitions live in `config/osm/profiles.json` and
`config/osm/workloads.json`.

All three readers are executable remotely: DuckDB/httpfs, Parquetry with a
controlled Tileverse `RangeReader`, and parquet-java with a controlled
`InputFile`/`SeekableInputStream`. DuckDB Arrow remains a fourth configuration,
not a separate reader. The Java transports require HTTP 206, verify
`Content-Range`, use strong ETags with `If-Match`, stream bodies so an ignored
Range is rejected before materialization, and enforce the configured byte
budget. Every multi-reader run writes `validation.csv` and fails on count or
canonical-hash disagreement.

Remaining compatibility gaps are explicit:

- Cache profiles and shared transport metering are implemented for the OSM
  extension. Memory/concurrency/version targets still expose the required safety
  interface without complete controlled resource sampling, real concurrent
  execution, or isolated version builds. They fail or remain sequential rather
  than emitting misleading metrics. `osm-versions` validates the version matrix
  and exits nonzero with the gap stated.

These remaining gaps apply to the extended memory, concurrency and version
modes; they must be resolved before those modes are described as complete. The
core spatial, thematic, jump, cache-probe, and 500 m/250 m tile workloads are
executable across the three readers, with DuckDB Arrow reported as an additional
DuckDB materialization configuration.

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
`RUN_DIR`, `CACHE_PROFILE`, `OSM_TRANSPORT`, `CONTROLLED_SERVER`,
`SERVER_LATENCY_MS`, `SERVER_MBPS`, `OSM_UPSTREAM_CACHE_DIR`,
`OSM_UPSTREAM_CACHE_BYTES`, `JAVA25_HOME`, `JAVA17_HOME`, and
`ALLOW_LARGE_RUN`. `QUERY_TIMEOUT` (default 1800 s) is enforced per query by each
adapter, and trial rows are flushed as they complete; a timeout fails only the
affected job while preserving partial rows for diagnosis. The orchestrator
prints the resolved plan, records it in `plan.json`/`manifest.json`, and refuses
to overwrite a non-empty run directory. Extended spatial, memory, concurrency,
and version work requires `ALLOW_LARGE_RUN=1`.

For remote URLs the default `CONTROLLED_SERVER=auto` starts a localhost HTTP
Range proxy; for local files it serves a local snapshot. Every reader connects
to that same localhost URL, so `server-metering.csv` records authoritative GET
requests, requested/transferred/upstream bytes, upstream requests, upstream
cache hits/misses/waits, and reconciliation against per-row engine counters.
Adapters bracket each measured query using the server's `/__control/mark` and
`/__control/accounting?mark=N` endpoints (outside the measured interval) and
write those per-row `server_*` upstream fields; a row is upstream-cache clean
only with zero origin requests, bytes, misses and coalesced waits. The
proxy reuses persistent upstream HTTPS connections and keeps a bounded upstream
block cache in memory or in `OSM_UPSTREAM_CACHE_DIR`; this changes origin
traffic only, while every client request keeps the same requested/transferred
accounting and 30 ms / 500 Mbps controlled-server semantics. `MAX_TRANSFER_GIB`
is enforced cumulatively per reader run, including setup/footer traffic, by
both Java adapters and the controlled server; Direct remote DuckDB without a
controlled server has no hard budget enforcement and is recorded as a
limitation. `CACHE_PROFILE` defaults explicitly to `native-default`
(engine defaults; Parquetry bounded cache recorded); use `cache-off` or
`cache-on` for the matched-profile arms, and `OSM_TRANSPORT` for Parquetry's
generic `single-sequential`, `coalesced` or `coalesced-parallel-8` policy.
Disabling the server with `--controlled-server off` records a limitation and is
not used for hard network claims. Cold-first-pass (`repeat 0`) and warm repeats
are reported separately.

Parquetry cache behavior is explicit: `CACHE_BYTES` defaults to 2 GiB and
`CACHE_MAX_READ_BYTES` to 512 MiB. The latter determines which individual reads
are eligible for caching instead of bypassing it. Per-query cache hits, misses,
bypass calls/bytes and physical HTTP bytes are recorded. Use
`config/osm/workload-cache-probe.csv` for a bounded one-location repeat before
raising any transfer budget.

`planet-latest` is mutable. Each run probes HEAD and a bounded Range before and
after execution, records resolved URL, length, ETag, Last-Modified, UTC times,
repository state, workload hash and runtime, and rejects changed validators.
Multipart ETags are treated only as validators, never content hashes. The
matrix probes one pinned snapshot before launching jobs, writes it to
`snapshot.json`, passes it to every job (which refuses to run or finish against
changed validators), records snapshot identity per run and per validation
comparison, and rejects cross-snapshot comparisons as `snapshot_mismatch`.
Results from different snapshots must never be combined.

## Authorized controlled matrix

`make osm-matrix` runs the resolved profile matrix in a fresh `RUN_DIR`. It is
deliberately gated: it requires `ALLOW_LARGE_RUN=1` and an explicit fresh
directory, and it is not part of tests or `osm-suite`. Preview the resolved plan
without executing with:

```bash
uv run --frozen python scripts/run-osm-matrix.py --out /tmp/osm-matrix-plan
```

Authorized execution (heavy, not run by default):

```bash
ALLOW_LARGE_RUN=1 RUN_DIR=/tmp/osm-controlled-matrix \
  CACHE_PROFILES=cache-off,cache-on,native-default \
  TRANSPORT_PROFILES=single-sequential,coalesced,coalesced-parallel-8 \
  WORKLOADS_MATRIX=smoke,spatial,thematic,jumps,cache-probe,tiles-500,tiles-250 \
  SERVER_LATENCY_MS=30 SERVER_MBPS=500 make osm-matrix
```

Each run child directory contains `trials.csv`, `server-metering.csv`,
`summary.csv`, `windows.csv`, `validation.csv`, `manifest.json`, `plan.json`
and `report.md`/`report.html`; per-job console logs are under `logs/`. The
default matrix expands to 252 jobs over the seven workloads, including
`tiles-500` and `tiles-250`. It executes three independent jobs at once
by default (`MATRIX_JOBS=3`, each with its own controlled server/reader process
and disjoint CPU affinity set when supported) to preserve per-job 30 ms / 500
Mbps conditions while reducing wall time. Each job gets an explicit cumulative
transfer budget (`MAX_TRANSFER_GIB=512` default) sized for planet-scale
features windows, and all valid jobs must match the matrix-pinned snapshot. Jobs
share a temporary upstream block cache (`UPSTREAM_CACHE_GIB=64` default, keyed
by snapshot validators) that
affects only origin fetches; set `UPSTREAM_CACHE_GIB=0` to disable it,
`OSM_UPSTREAM_CACHE_DIR=/path` to reuse a persistent cache directory, or
`MATRIX_JOBS=1` for strictly one job at a time.

With the shared cache enabled, matrix normalization requires every pooled
measured row to be upstream-cache clean (zero origin requests/bytes/misses or
coalesced waits). Contaminated attempts are preserved under
`attempts/cache-contaminated/<job>-attempt<N>/`, recorded in the matrix report
and retried from fresh engine caches after cache warmup up to
`OSM_CACHE_RETRIES=2`; persistent contamination fails the job/matrix. Matrix
validation also rejects unequal origin-fetch conditions as
`upstream_cache_mismatch`. Setting `UPSTREAM_CACHE_GIB=0` (or otherwise
disabling the shared proxy cache) is an explicit documented exemption:
`upstream_cache_policy.enforcement` is `not_enforced`, per-row contamination
and `unclean_upstream_cache_comparisons` are still recorded and flagged, and no
retry/fail occurs solely for unavoidable misses; such results are not clean
origin-controlled comparisons. With a healthy cache and three
concurrent jobs the full default matrix is expected to complete in roughly 4-6
hours as an initial estimate on the reference host; the completed 27–28 December
matrix actually took about 10 h 10 min. Runtime depends on available space, origin speed
and cache hit rate. The explicit environment assignments in the example are the
same as the Makefile defaults, and matrices need enough free space under
`TMPDIR` (or the configured cache directory) for the shared cache. Historical
OSM result directories are never relabelled or mixed with controlled-server
runs.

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
