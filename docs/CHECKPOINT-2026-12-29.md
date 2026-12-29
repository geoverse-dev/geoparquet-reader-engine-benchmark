# Controlled OSM benchmark checkpoint — 29 December 2026

[Leer en español](CHECKPOINT-2026-12-29.es.md)

This implementation includes controlled HTTP Range metering, explicit
reader/cache/transport profiles, snapshot pinning, separated cold and warm
phases, tile workloads, matrix orchestration and reporting. Overture commands
remain available; recovered historical evidence is archived under
[`evidence/overture-202611`](../evidence/overture-202611/README.md).

The global run of 27–28 December completed 252 jobs with zero failures and
9,894 matching cross-reader validation comparisons. Its derived report and
sanitized tables live in the companion `openplanetdata-geoparquet-optimization`
repository at `research/02-reader-benchmarks/reports/` and
`research/02-reader-benchmarks/evidence/runs/openplanetdata-osm-controlled-matrix-20261227/`.
Large raw run trees and datasets remain external.

The run used base commit `de2ae82` with uncommitted changes. This checkpoint
preserves the current implementation; it does not establish an exact source
fingerprint retrospectively for that run. Comparisons apply to the recorded
snapshot, cache state and synthetic network conditions. Transport policies in
the benchmark adapter must not be described as changes to Parquetry itself.

Producer adoption remains a separate Track B decision requiring regional and
independent validation before ADR-006. This checkpoint selects no new layout.
