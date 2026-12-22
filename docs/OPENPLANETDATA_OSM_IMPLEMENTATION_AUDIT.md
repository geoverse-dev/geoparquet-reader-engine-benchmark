# OpenPlanetData OSM implementation audit

This is a static documentation audit of the merged OSM extension. It records the
observable repository contract; it is not a benchmark result and no remote run
was performed for this audit.

## Dataset and workloads

`config/osm/dataset.json` defines the mutable public HTTPS planet. Workloads are
separate CSVs for smoke, spatial, thematic, geographic-jump and cache-probe use.
The orchestrator hashes the selected workload and records the dataset URL, size,
ETag, Last-Modified, plan, repository state and runtime metadata in a unique run
directory. Snapshot validators are checked before and after execution. A changed
validator invalidates the run; multipart ETags are never content hashes.

## Reader configurations

- `duckdb` uses DuckDB/httpfs and consumes Python rows.
- `duckdb-arrow` uses the same DuckDB query with Arrow materialization and is a
  configuration, not an independent reader engine.
- `parquetry` uses the Java adapter and controlled Tileverse range/cache layer.
- `parquet-java` uses its Java adapter with a controlled remote `InputFile`.

Java adapters require HTTP 206, validate `Content-Range`, use a strong ETag with
conditional requests and enforce their configured transfer budget. DuckDB's
native HTTP traffic is not hard-metered by the harness; its budget is a preflight
estimate plus timeout and must not be reported as measured network bytes.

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
`osm-report` and `osm-package` operate on an existing run. Every result-producing
target should receive an explicit, fresh `RUN_DIR`.

## Known gaps and interpretation limits

- Extended memory and concurrency modes do not yet provide controlled resource
  sampling/true concurrent execution sufficient for headline claims.
- `osm-versions` validates the matrix but does not produce isolated version
  builds; it exits nonzero rather than claiming completion.
- Cache semantics and exposed counters differ by backend. Reader timings compare
  complete configurations, not isolated Parquet decoders.
- `planet-latest` changes, network/CDN/OS caches are not fully controllable, and
  `WARMUPS=0` does not prove a globally cold read.
- Overture historical results and OSM results answer different questions and
  must remain separate.

The research record and historical evidence are maintained in
[openplanetdata-geoparquet-optimization](https://github.com/geoverse-dev/openplanetdata-geoparquet-optimization).
