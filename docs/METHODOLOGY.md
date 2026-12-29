# Experimental methodology and provenance

The implementation baseline and known equivalence gaps for the three readers are
documented in [Three-engine benchmark audit](THREE_ENGINE_AUDIT.md). That audit is
the starting point for the versioned query contract, validation command, and
equivalent `scan`/`materialize` operations. Current historical results predate
those quality gates.

## Source archive and scope

The repository contains Java and Python reader benchmarks, workload definitions, execution scripts, and result aggregation.

**Original Parquetry commit recorded during the study:** `876687bc865fb3fc0526bd3c7d69d030db6a7d44` (main at that time). To try this exact version:

```bash
make setup
git -C vendor/parquetry checkout 876687bc865fb3fc0526bd3c7d69d030db6a7d44
make build
```

Because Parquetry's upstream build and dependency graph may evolve, the historical commit may require adjustments. The default setup fetches the upstream repository and checks out the latest `origin/main` commit. Set `PARQUETRY_REF` to a branch, tag, or commit for a reproducible run. Always record the resolved commit printed by setup with published benchmark results. The benchmark source and Maven coordinates are from the provided archive.

## Overture dataset

Overture Maps buildings / Argentina. Original ~26,765,980 features, file size ~2,455,532,869 bytes. Optimized files are ~2.46 GB each, ZSTD compressed and Hilbert ordered. The optimization script uses `gpio sort hilbert` with `--row-group-size 50000`; 1.1 includes explicit `--add-bbox`, 2.0 uses native geometry metadata.

Input/output SHA256 checksums from the study are preserved in `results/reference/artifacts.json`. The input was originally a local NFS file, not bundled in the ZIP.

## OpenPlanetData OSM dataset

The independent OSM benchmark targets the public optimized OpenPlanetData planet
GeoParquet over HTTPS. It exists to exercise reader behavior at a scale and
feature diversity that the regional Overture buildings study does not provide:
footer access, row-group pruning, remote byte amplification, cache behavior,
widely separated spatial windows, complete WKB/MAP consumption and bounded tag
filters.

The `osm-bbox-v1` contract uses inclusive overlap against physical DOUBLE bbox
columns, rejects null/non-finite/inverted bboxes and identifies records by
`(osm_type, osm_id)`. Multi-reader runs compare row counts and canonical hashes;
features and thematic operations consume IDs, WKB, bbox values and the complete
tags map. Bbox overlap is not exact geometry intersection.

The planet URL is mutable. Each run guards the object with metadata and bounded
Range probes before and after execution and records the resolved identity in its
manifest. Cache state, warmups, reader configuration and snapshot identity are
part of the result and must accompany any latency claim. Overture and OSM results
must not be combined into one ranking. Full details and commands are in
[`OPENPLANETDATA_OSM_BENCHMARK.md`](OPENPLANETDATA_OSM_BENCHMARK.md), with the
profile and controlled-metering contract in
[`OSM_BENCHMARK_PROFILES.md`](OSM_BENCHMARK_PROFILES.md).

For OSM profile runs, all readers are served through one controlled localhost
HTTP Range server that meters requests and bytes (and may apply generic latency
or throughput controls); DuckDB, Parquetry and parquet-java results therefore
share a common accounting boundary. Each result declares snapshot, reader
version, `cache_profile` (`cache-off`, `cache-on`, `native-default`),
`configuration_arm`, requested/effective transport, threads, memory,
warmups/repeats and lifecycle. Cache-off/cache-on are distinct matched-profile
arms; `native-default` is a configuration arm. Cold-first-pass and warm-repeat
results are never mixed, and legacy runs remain in separate directories. A
threshold or winner is not inferred from a single profile; the OSM matrix is
only executed with explicit authorization into a fresh output directory.

## Main benchmark: `make bench`

- Files: raw, optimized 1.1, optimized 2.0.
- Readers: DuckDB `read_parquet` with unchanged `httpfs` defaults, Parquetry with a Tileverse `CachingRangeReader`, and parquet-java with Hadoop S3A defaults.
- Same 150 named BBOX windows from `config/workload-persistent.csv` (50 small, 50 medium, 50 large).
- Persistent process and reader for a full workload per layout; `WARMUPS` full warmup passes, then measured pass. The same Parquetry cache and `ParquetSource` survive both phases.
- All three request `id`, `geometry`, and `bbox`, but their current consumption differs: DuckDB uses `fetchall()`, Parquetry counts its stream, and parquet-java iterates projected records. These results are not yet equivalent `materialize` measurements.
- CSV records configuration labels, row count and elapsed time per BBOX. Parquetry also reports delegate range calls and bytes below the cache. Summary reports median/mean/p95/p99 and row-count validation.
- Important limitation: DuckDB uses `bbox` column intersection while Parquetry uses geometry bbox predicate. The outputs are not guaranteed row-identical.

`PARQUETRY_CACHE=off make bench` is an explicitly labeled no-cache diagnostic and writes `r2-comparable-nocache-*` outputs by default. It is not merged into the primary cache-aligned result. `WARMUPS=0` means no deliberate session prewarming, not a guarantee that external caches are empty. This benchmark compares two reader configurations as systems; it does not claim identical cache implementations or isolate intrinsic decoder performance.

## Diagnostics

## Cache and I/O metric taxonomy

Benchmark metadata distinguishes logical reader requests, reads reaching a storage
delegate, actual HTTP requests, and transferred network bytes. The current
Parquetry counters are explicitly labeled `delegate_*`; they are not HTTP request
counters. Metrics that DuckDB/httpfs or Hadoop S3A do not expose reliably are
written as `not_available`, never inferred. Cache implementation and configuration
remain part of the compared system.

`DUCKDB_PROFILE=default` applies no additional settings. The opt-in `tuned` profile
enables connection and metadata caches and disables external-file-cache validation
by default, assuming immutable benchmark objects; each setting can be overridden
with its corresponding `DUCKDB_<SETTING>` environment variable. The resolved
profile is recorded with every row and must not be aggregated with `default`.

- `make io-diagnostics`: first small window; DuckDB HTTP/FileSystem logs vs Parquetry logical ranges.
- `make duckdb-cache`: measure DuckDB I/O at selected query positions.
- `make geographic-jumps`: six separated Argentine regions and a Tandil repeat.
- `make cache`: compare Tileverse `CachingRangeReader` and uncached source, two rounds.
- `make memory`: per-query process RSS, JVM heap and cache metrics.

The Tileverse cache is a byte-range cache **below** the reader, not GeoWebCache tile caching. In the study, optimized data with cached ranges gave repeat BBOX queries in tens of milliseconds, while DuckDB's first remote query incurred significant startup I/O. Subsequent DuckDB queries benefit from internal state and previously accessed data.

## Provenance and reproducibility caveats

Each main sequential, concurrent, or memory execution writes
`results/run-metadata.json` and an immutable timestamped copy under
`results/manifests/`. The manifest includes full benchmark and Parquetry Git SHAs,
reader/runtime versions, workload SHA-256, operation/scenario counts, cache
configuration, and available R2 object size/ETag/version/checksum metadata. ETags
are explicitly not treated as content hashes. Failed object metadata lookup is
recorded as `not_available`; credentials and environment secrets are never copied.

Concurrent engine processes are retried up to `RUN_RETRIES=3` when a process
fails, for example because a remote range response is truncated. A retry restarts
the complete engine/concurrency measurement in a fresh process; partial output and
timings from failed attempts are discarded. The successful attempt number is
recorded as `execution_attempt`. Exhausting the limit still fails the run.

- `results/reference` contains outputs from the original uploaded archive; these are **historical data**, not results from this repackaging.
- No Cloudflare R2 credentials are included.
- The R2 API endpoint requires valid credentials; the public r2.dev links are for downloading and can be throttled.
- `INSTALL httpfs` can require network access on first run; DuckDB version comes from `uv.lock`.
- Some scripts log remote I/O through different layers, so logical Parquetry range calls are not directly equivalent to DuckDB physical GETs.
- Cache, network and process startup must be separated in any claims of speedup.
- Linux-specific RSS `/proc` instrumentation may not work on macOS; Linux is recommended for memory comparisons.

Resource reports use bytes consistently. `peak_rss_bytes` is Linux process
high-water RSS and includes heap, native allocations, mapped buffers and runtime
overhead. Java rows separately expose heap used/committed, non-heap, direct-buffer
usage and cumulative GC count/pause time; these are not presented as substitutes
for RSS. DuckDB records its resolved memory limit. Per-query memory uses the OS
high-water mark (`sampling_interval_ms=not_applicable`); concurrent RSS sampling is
25 ms and may miss shorter-lived spikes.

## Experimental concurrent workload

`make bench-concurrent` is a separate concurrent workload. Its measurements are **not** historical paper results. It uses shared reader state and per-worker queries, with `cold`, `warm`, and `mixed` scenarios. Parquetry uses a shared Tileverse `CachingRangeReader`; parquet-java uses independent `ParquetReader` instances over one persistent Hadoop S3A filesystem. `cold` skips explicit warmup but is not guaranteed to have a cold OS/network cache. Each concurrency level runs in a fresh process. Results include throughput, latency distribution and sampled RSS. Compare row counts before drawing performance conclusions.

All three concurrent runners use the same ordered, closed-loop query sequence and
the same `OPERATION=scan|materialize` contract as the sequential runner. Engine and
dataset initialization, cache construction, and explicit warmup finish before the
wall-clock measurement starts. Per-query latency starts inside the worker, after
executor dispatch, so it excludes queue wait; wall time includes submission,
queueing, execution, and complete result consumption. A query completes only after
all matching records have been traversed and, for `materialize`, every selected
value has contributed to the checksum. Cleanup occurs after timing.

## Repeated concurrency runs

`make bench-concurrent-warm`, `make bench-concurrent-mixed`, and `make bench-concurrent-cold` each run the same three readers at the configured concurrency levels three times by default. Each reader/level is a separate process. The output CSVs retain individual run metrics; `<scenario>-summary.csv` records the median of each metric across repetitions. These medians must not be interpreted as pooled request-level p95/p99 values.

The Parquetry path is `ParquetSource` → `ByteRangeSource` → `CachingRangeReader` → S3 `RangeReader`. DuckDB uses `httpfs` and its own cache behavior. parquet-java uses its conventional `HadoopInputFile` → Hadoop S3A path with S3A defaults; it does not use Tileverse or download the object in advance. Because Hadoop S3A is not compatible with Java 25, this reader runs in a separate Java 17 process while preserving the same workload. Cache and transport configuration are essential parts of the benchmark definition. `warm` repeats the first six spatial windows after explicit warmup; `mixed` queries the full workload; `cold` omits warmup only. Memory is peak sampled process RSS, not isolated engine heap.
