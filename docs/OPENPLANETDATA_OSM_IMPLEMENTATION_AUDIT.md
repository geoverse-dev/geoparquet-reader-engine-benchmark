# OpenPlanetData OSM implementation audit

This is a static documentation audit of the merged OSM extension. It records the
observable repository contract; it is not a benchmark result and no remote run
was performed for this audit.

## Dataset and workloads

`config/osm/dataset.json` defines the mutable public HTTPS planet. Workloads are
separate CSVs for smoke, spatial, thematic, geographic-jump, cache-probe and
500 m/250 m tile use.
The orchestrator hashes the selected workload and records the dataset URL, size,
ETag, Last-Modified, plan, repository state and runtime metadata in a unique run
directory. Snapshot validators are checked before and after execution. A changed
validator invalidates the run; multipart ETags are never content hashes.

## Reader configurations

- `duckdb` uses DuckDB/httpfs and consumes Python rows. Cache settings are
  explicit for `cache-off`/`cache-on`; `native-default` applies no cache `SET`
  statements. Per-query server requests/bytes/upstream metrics are captured
  through the controlled-server marker/accounting protocol.
- `duckdb-arrow` uses the same DuckDB query with Arrow materialization and is a
  configuration, not an independent reader engine.
- `parquetry` uses the Java adapter and controlled Tileverse range/cache layer,
  with explicit generic transport profiles (`single-sequential`, `coalesced`,
  `coalesced-parallel-N`) and cache off/on. It records per-query server
  accounting via `OSM_METERING_URL` outside the measured interval.
- `parquet-java` uses its Java adapter with a controlled remote `InputFile`,
  records HTTP request, requested-byte and transferred-byte counters, and
  records per-query server accounting via `OSM_METERING_URL` when configured.

Java adapters require HTTP 206, validate `Content-Range`, use a strong ETag with
conditional requests and enforce their configured cumulative transfer budget. All readers
can be routed through the same localhost controlled HTTP Range server
(`python/osm_controlled_server.py`), which meters GET/HEAD requests, requested,
transferred and upstream bytes, upstream requests and upstream cache hits/misses
and supports optional generic latency/throughput limits plus a cumulative
per-run client-transfer budget. In proxy mode it reuses
upstream HTTPS connections and a bounded upstream block cache (memory or shared
disk) without changing client-request metering. The control API exposes
`/__control/mark` and `/__control/accounting?mark=N` (aggregate GET/upstream/cache
metrics since a mark), so result rows carry `server_upstream_requests`,
`server_upstream_bytes`, `server_upstream_cache_hits`,
`server_upstream_cache_misses` and `server_upstream_cache_waits` in addition
to client request/byte fields. A measured row is clean only with zero origin
requests/bytes/misses/waits (`cache_waits` counts coalesced waits on another
request's in-flight origin load). Run manifests record
`upstream_cache_fairness` and warn when measured rows are contaminated or
unaccounted. `server-metering.csv` is authoritative for totals; a disabled
server is recorded as a limitation rather than treated as measured traffic.

## Profiles and provenance

Versioned profile definitions are in `config/osm/profiles.json` and workload
manifest in `config/osm/workloads.json`. Every result declares snapshot
identity, reader/version, cache profile/configuration arm, transport
requested/effective, warmups/repeats, threads, memory, lifecycle and
controlled-server mode. Cold-first-pass, repeat-cache-off, warm-first-measured
and warm-repeat rows are kept separate. `scripts/run-osm-matrix.py` prepares a
fresh-directory matrix and only executes with explicit `--execute` (the Make
`osm-matrix` target additionally requires `ALLOW_LARGE_RUN=1`). The matrix
defaults to three concurrent independent jobs on disjoint CPU affinity sets
with a temporary shared upstream block cache; per-job controlled-server limits
and client metering remain unchanged, and `MATRIX_JOBS=1` forces sequential
jobs. The matrix pins one snapshot in `snapshot.json`, passes it to every job,
records snapshot identity in cross-run validation rows and rejects cross-snapshot
comparisons as `snapshot_mismatch`.

When the shared upstream cache is enabled the matrix pools only clean measured
rows: completed jobs with contaminated or unaccounted rows are archived to
`attempts/cache-contaminated/` with their manifests/trials/report, recorded as
discarded attempts, and retried from fresh reader/engine caches after cache
warmup up to `OSM_CACHE_RETRIES=2`; persistent contamination fails the job and
matrix. Validation checks both snapshot identity and clean origin-fetch
conditions, reporting unequal/unclean pairs as `upstream_cache_mismatch`.
Setting `UPSTREAM_CACHE_GIB=0` disables the shared cache and records an explicit
`not_enforced` exemption with an `exemption` reason; per-row contamination and
`unclean_upstream_cache_comparisons` are still recorded and flagged in README
and reports, but unavoidable misses do not trigger retries or failures and
such runs are not clean origin-controlled comparisons.

## Query and validation contract

`osm-bbox-v1` applies inclusive overlap to physical DOUBLE bbox fields, rejects
null/non-finite/inverted boxes and antimeridian-crossing windows, and identifies
records by `(osm_type, osm_id)`. `ids`, `features` and `thematic` consume the
columns promised by their operation; full-feature operations consume WKB, bbox
and the complete tags map. Thematic filtering remains residual unless a reader
proves pushdown. Bbox overlap is not exact geometry intersection.

Per-reader trials are consolidated into `trials.csv`. Canonical count/hash
validation produces `validation.csv` and fails a multi-reader run on mismatch.
Reporting generates CSV, Markdown and HTML summaries. Packaging includes bounded
run artifacts rather than the remote dataset.

## Make targets

`osm-test` is offline. `osm-build` builds both Java adapters. `osm-check`,
`osm-metadata`, `osm-smoke`, `osm-quick`, `osm-spatial`, `osm-thematic`,
`osm-cache`, `osm-memory`, `osm-concurrent` and `osm-suite` are network-capable;
`osm-matrix` is the explicit authorized controlled-profile matrix; `osm-report`
and `osm-package` operate on an existing run. Every result-producing target
should receive an explicit, fresh `RUN_DIR`.

## Known gaps and interpretation limits

- Extended memory and concurrency modes do not yet provide controlled resource
  sampling/true concurrent execution sufficient for headline claims.
- `osm-versions` validates the matrix but does not produce isolated version
  builds; it exits nonzero rather than claiming completion.
- Cache semantics and exposed counters differ by backend. Reader timings compare
  complete configurations, not isolated Parquet decoders. The controlled server
  provides shared metering, but engine internal caches are not byte-identical
  implementations.
- `planet-latest` changes, network/CDN/OS caches are not fully controllable, and
  `WARMUPS=0` does not prove a globally cold read. Controlled localhost
  latency/throughput are synthetic generic controls, not public-Internet claims.
  Clean matrix rows mean a warm shared upstream-origin cache with zero origin
  fetches/waits in measured phases, not globally cold network conditions;
  cache-disabled matrices flag this explicitly.
- Memory/concurrency/version isolation remain incomplete as noted above.
- Overture historical results and OSM results answer different questions and
  must remain separate; historical OSM runs without controlled metering are not
  equivalent to new profile-tagged runs.

The research record and historical evidence are maintained in
[openplanetdata-geoparquet-optimization](https://github.com/geoverse-dev/openplanetdata-geoparquet-optimization).
