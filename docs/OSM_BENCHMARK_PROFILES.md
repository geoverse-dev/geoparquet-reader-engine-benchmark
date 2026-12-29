# OSM benchmark profiles and controlled metering

[Leer en español](OSM_BENCHMARK_PROFILES.es.md)

This document is the A0/A6 specification for comparable OpenPlanetData OSM
reader measurements. Profile schema version: **1**. It applies to the OSM
extension (`osm-bbox-v1`); the historical Overture benchmarks keep their own
methodology.

## Separation of dimensions

A result is only comparable when these independent dimensions are explicit:

1. **Reader engine**: DuckDB, Parquetry, parquet-java. DuckDB Arrow is an
   additional materialisation configuration, not a separate engine.
2. **Cache profile** (`cache_profile`):
   - `cache-off`: explicit matched-profile arm with engine caches disabled.
     DuckDB sets `enable_external_file_cache=false`,
     `enable_http_metadata_cache=false`, `parquet_metadata_cache=false`,
     `validate_external_file_cache='VALIDATE_ALL'` and
     `httpfs_connection_caching=true`. Parquetry uses `cache=off`.
   - `cache-on`: explicit matched-profile arm. DuckDB enables the external file,
     HTTP metadata and Parquet metadata caches and sets immutable-object
     validation to `NO_VALIDATION`; `httpfs_connection_caching=true`.
     Parquetry uses its bounded `CachingRangeReader`.
   - `native-default`: configuration-comparison arm. DuckDB receives no cache
     `SET` statements and uses engine defaults. Parquetry uses the adapter's
     default bounded cache (`on`, 2 GiB / 512 MiB read limit) and the resolved
     values are recorded. This is labelled `native-default`, not
     `matched-profile`.
3. **Configuration arm** (`configuration_arm`): `matched-profile` for
   `cache-off`/`cache-on`; `native-default` for `native-default`.
4. **Transport profile** (`transport_profile`):
   - Parquetry: `single-sequential`, `coalesced`, `coalesced-parallel`, or
     `coalesced-parallel-N`, with optional gap/span/parallelism overrides.
   - DuckDB: fixed `duckdb-httpfs-native`; transport-profile knobs do not apply.
   - parquet-java: fixed `parquet-java-single-range`; no coalescing is
     implemented in the adapter.
   Rows record `transport_requested` and `transport_effective` separately so a
   Parquetry policy is never attributed to another engine.
5. **Lifecycle / pass**: `cold-first-pass` (repeat 0, no warmups) is separate
   from `repeat-cache-off`, `warm-first-measured` (warmups > 0) and
   `warm-repeat` (repeats after first measured pass under cache-on or
   native-default). Cold and warm results are never pooled.
6. **Controlled network**: unless `--controlled-server off` is explicitly
   chosen, readers connect to the same localhost HTTP Range server. It either
   serves a local file snapshot (`local`) or proxies the pinned remote object
   (`proxy`) and can apply generic latency/throughput controls (for example
   30 ms / 500 Mbps). Requests, requested bytes, transferred bytes and upstream
   bytes are recorded by the server. A disabled server is recorded as a
   limitation and is not used for hard network claims.

In proxy mode the controlled server keeps persistent upstream connections and
caches upstream blocks (2 MiB blocks; exact ranges up to 64 KiB) in a bounded
memory or disk LRU. Small-range requests first consult the exact-range entry
and then reuse already cached upstream blocks whose bytes cover the request, so
warm retries with slightly different coalescing boundaries do not contact the
origin for bytes already cached. This server-side cache removes repeated origin TLS/range
fetches and is **not** an engine cache: every client request is still metered
and throttled at the localhost boundary with the same requested/transferred
bytes. `server-metering.csv` also records actual upstream bytes, upstream
requests and upstream cache hits/misses/waits; `cache_waits` counts client
requests that coalesced onto another request's in-flight origin load (within a
server or across servers sharing the disk cache). A single run uses a 2 GiB
in-memory upstream cache by default (`OSM_UPSTREAM_CACHE_BYTES`; `0` disables
it); when `OSM_UPSTREAM_CACHE_DIR` is set, the default is a 32 GiB shared disk
cache.

The controlled server also exposes `/__control/mark` and
`/__control/accounting?mark=N` so adapters can bracket each measured query
without listing events. Adapter control calls occur outside the measured query
interval. Every result row records `server_http_requests`,
`server_requested_bytes`, `server_transferred_bytes`,
`server_upstream_requests`, `server_upstream_bytes`,
`server_upstream_cache_hits`, `server_upstream_cache_misses` and
`server_upstream_cache_waits`. DuckDB uses the marker CLI option; both Java
adapters use `OSM_METERING_URL` set by the orchestrator. When server metering is
disabled these fields are empty rather than imputed.

### Clean-cache measurement contract

A measured row is **upstream-cache clean** only when
`server_upstream_requests == 0`, `server_upstream_bytes == 0`,
`server_upstream_cache_misses == 0` and `server_upstream_cache_waits == 0`;
upstream cache hits may be positive. Because measured intervals include origin
blocking, a cold-cache miss is not a clean comparison condition across readers
or jobs: it adds unrelated origin latency and bytes. When the shared upstream
cache is enabled, a cold-first-pass row intentionally uses fresh reader/engine
caches while the shared server-side cache is warm, so measured phases observe
zero origin fetches or coalesced origin waits. This is distinct from globally
cold network conditions (see the matrix's pinned snapshot and shared cache
controls).

Each run manifest records `upstream_cache_fairness`: measured row count,
contaminated rows (any upstream origin request/byte/miss/wait), contaminated
cold-first-pass rows, unaccounted rows and upstream totals. If any measured row
is contaminated or unaccounted, the run manifest adds a limitation and the
report displays the upstream columns and a fairness warning. Direct runs retain
the affected rows for diagnosis; the matrix enforces clean rows before pooling
them into summaries or validation.

Canonical profile definitions are in `config/osm/profiles.json`; workload
manifest is `config/osm/workloads.json`. Frozen snapshots use strong ETag /
If-Match probes before and after each run. `MAX_TRANSFER_GIB` is a cumulative
per-run client-transfer budget including setup/footer reads: the controlled
server rejects a Range that would exceed it, and both Java adapters enforce the
same cumulative budget themselves. The matrix passes an explicit budget
(512 GiB per job by default via `MAX_TRANSFER_GIB`) because planet-scale
`features`/`spatial` windows legitimately exceed the 2 GiB single-smoke default.
The matrix additionally probes and records one pinned snapshot in
`snapshot.json`; every job refuses to start if the origin validators differ,
and cross-run validation records ETag/size/Last-Modified per run and reports
cross-snapshot comparisons as `snapshot_mismatch` rather than content mismatch.

## Equation contract

All engines use `osm-bbox-v1`: inclusive overlap over physical DOUBLE bbox
fields, null/non-finite/inverted bbox rejection, `(osm_type, osm_id)`
identity, complete WKB/bbox/tags consumption for `features` and `thematic`.
Multi-reader runs write `validation.csv` and fail on any row-count or canonical
hash mismatch. Thematic MAP filtering is residual unless an engine proves
otherwise.

## Required provenance

Every run records dataset URL, resolved URL, size, ETag/Last-Modified, source
kind, engine URL, repository SHA/dirty state, workload path and SHA-256,
operation, repeats, warmups, threads, memory, cache settings, transfer budget,
transport settings, lifecycle, and controlled-server mode/limits including
upstream cache capacity/block settings. Each result row carries
reader/version, cache profile/arm, transport requested/effective, run shape,
and metering counters. Engine-reported per-query counters are kept for
Parquetry and parquet-java; DuckDB per-query counters come from the
controlled-server marker protocol. Because dataset-open/footer reads can occur
outside per-query counters, `server-metering.csv` is authoritative for totals
and records reconciliation status against attributed per-row sums.

## Available operations and workloads

Workloads are versioned CSV files listed in `config/osm/workloads.json`:
`smoke`, `spatial`, `thematic`, `jumps`, `cache-probe`, `tiles-500`, and
`tiles-250`. Operations are `ids`, `geometry`, `tags`, `features`, and
`thematic`. Workload columns are
`name,minx,miny,maxx,maxy,region,density,scale,theme`; windows crossing the
antimeridian are rejected.

`tiles-500` and `tiles-250` are bounded map-tile workloads. Each window is a
WGS84 bbox approximating a ground square of 500 m or 250 m on a side at the
window center (111,320 m per degree of latitude and a `cos(latitude)` scaling
for longitude); `scale` records the nominal latitude span in degrees. Each
location contributes a bbox-only query and, where applicable, tag-filtered
queries on the same bbox using the existing theme predicates (for example
`buildings`, `secondary_roads`, `schools`, `hospitals`, `railways`, `forests`,
and `administrative_boundaries`). The workloads are generated deterministically
by `scripts/generate_osm_tile_workloads.py`; they can be selected directly with
`scripts/run-osm.py tiles-500`/`tiles-250` or through the matrix with
`WORKLOADS_MATRIX=tiles-500,tiles-250`. Both tile workloads are included in the
default matrix workload list, alongside the five core workloads.

## Commands

Local controlled smoke (no remote execution; requires local fixture or file):

```bash
uv run --frozen python scripts/run-osm.py smoke \
  --url /path/to/local.osm.parquet \
  --readers duckdb,duckdb-arrow,parquetry,parquet-java \
  --cache-profile cache-off --transport single-sequential \
  --controlled-server local --repeats 2 --run-dir /tmp/osm-smoke
```

Legacy-compatible remote smoke (`auto` starts the controlled local proxy):

```bash
RUN_DIR=results/osm/smoke-controlled make osm-smoke
```

Explicit controlled matrix (heavy; requires `ALLOW_LARGE_RUN=1` and a fresh
`RUN_DIR`; not run as part of tests):

```bash
ALLOW_LARGE_RUN=1 RUN_DIR=/tmp/osm-matrix \
  CACHE_PROFILES=cache-off,cache-on,native-default \
  TRANSPORT_PROFILES=single-sequential,coalesced,coalesced-parallel-8 \
  WORKLOADS_MATRIX=smoke,spatial,thematic,jumps,cache-probe,tiles-500,tiles-250 \
  make osm-matrix
```

To evaluate only the 500 m and 250 m tile workloads (for example with the
controlled 30 ms / 500 Mbps profile), set:

```bash
ALLOW_LARGE_RUN=1 RUN_DIR=/tmp/osm-tiles-matrix \
  CACHE_PROFILES=cache-off,cache-on,native-default \
  TRANSPORT_PROFILES=single-sequential,coalesced,coalesced-parallel-8 \
  WORKLOADS_MATRIX=tiles-500,tiles-250 \
  make osm-matrix
```

`scripts/run-osm-matrix.py` prints the resolved plan without executing unless
`--execute` is passed. To execute only specific jobs from the full expanded
matrix, pass their exact labels with `--only-labels` (or `ONLY_LABELS` when
using `make osm-matrix`). Labels retain their original matrix indices and the
plan records `partial: true`, `selected_jobs`, `total_planned_jobs` and
`only_labels`; the resulting directory is a partial matrix and must not be
described as a full matrix. Duplicate or unknown labels are rejected. Each job
runs one reader/profile/transport/workload combination via `run-osm.py`, then
`report-osm.py` writes that run's `summary.csv`, `windows.csv` and
Markdown/HTML reports. Across jobs the matrix
compares rows and canonical hashes for each workload/operation/window/repeat,
writes `matrix-validation.csv` and fails on any mismatch. The matrix probes one
pinned snapshot before launching jobs, stores it in `snapshot.json`, passes it
to every job and includes snapshot identity in each validation comparison; a
changed origin fails the job and cross-snapshot comparisons are rejected as
`snapshot_mismatch`. When shared upstream-cache enforcement is active, the
matrix also checks each comparison's measured rows for clean origin-fetch
conditions and reports unequal/unclean conditions as `upstream_cache_mismatch`.
The matrix does not replace the separate local unit/contract suite
(`make osm-test`) or the `osm-suite` sequence; full execution is heavy and
should be authorized explicitly. Historical result directories are never
relabelled or mixed with new controlled-server runs.

### Matrix upstream-cache normalization and cache-disabled exemption

When the shared upstream cache is enabled, any completed job whose manifest has
contaminated or unaccounted measured rows is not pooled. The matrix preserves
that attempt under `attempts/cache-contaminated/<job>-attempt<N>/` (including
its `manifest.json`, `trials.csv`, `report.md` and logs reference), records the
discarded attempt metadata, and retries the same job from fresh reader/engine
caches after the shared cache has been warmed by the prior attempt. Retries are
bounded by `--cache-retries` / `OSM_CACHE_RETRIES` (default `2`); a job that
remains contaminated after the limit fails and fails the matrix. Only the final
clean attempt contributes to `matrix-summary.csv`,
`matrix-validation.csv` and report aggregates. Each run entry records
`cache_attempts`, `cache_retries`, its discarded attempt list and final
`upstream_cache_fairness`; the matrix plan records the archive index under
`cache_contaminated_attempts`. Per-attempt logs are appended to
`logs/<job>.log`.

A cache-disabled matrix (`UPSTREAM_CACHE_GIB=0`, or a controlled-server mode
where the shared proxy cache cannot apply) is an explicit exemption because
origin misses are unavoidable on every job. The matrix records
`upstream_cache_policy.enforcement = "not_enforced"` and an `exemption`
reason, still records per-row upstream/contamination fields and
`unclean_upstream_cache_comparisons`, flags affected rows in reports, and adds a
README limitation; it does not retry or fail solely for cache misses, and
content/snapshot validation still applies. Such runs must not be described as
controlled clean-origin comparisons.

`QUERY_TIMEOUT` (default 1800 seconds, `--timeout`) is a **per-query** limit
enforced independently by each adapter; a single slow query exits that job with
timeout status instead of killing an entire multi-query job on an aggregate
budget. Completed trial rows are flushed one by one, so a failed/timed-out job
retains its partial CSV for diagnosis. The default matrix has 252 jobs over the
seven workloads, including `tiles-500` and `tiles-250`. It uses a temporary
shared upstream cache (64 GiB default via
`UPSTREAM_CACHE_GIB`, capped to available space) keyed by snapshot validators,
and executes three independent jobs at once by default (`MATRIX_JOBS=3`). Each
job keeps its own controlled server, reader process, cumulative transfer budget
(`MAX_TRANSFER_GIB=512` per job by default) and per-job 30 ms / 500 Mbps limits;
concurrent jobs receive disjoint CPU affinity sets when the host supports
`taskset`/CPU sets. The shared cache only changes origin traffic, not
client-metered requests/bytes. With a healthy cache and three jobs the full
default matrix is expected to finish in several hours (roughly 4-6 hours on the
reference host as an initial estimate; the completed 27–28 December run took
about 10 h 10 min); `MATRIX_JOBS=1` forces one job at a time and
`UPSTREAM_CACHE_GIB=0` disables the shared upstream cache (the explicit
cache-disabled exemption above). Use a fresh `RUN_DIR` and keep the machine
awake for the full run; the temporary cache is removed when the matrix ends or
fails, while archived contaminated attempts remain in the matrix directory.
