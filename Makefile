.DEFAULT_GOAL := help
SHELL := /bin/bash
.PHONY: help check setup build test-contract-engines validate data optimize smoke bench stress stress-500 stress-1000 report cache io-diagnostics duckdb-cache geographic-jumps memory bench-concurrent bench-concurrent-warm bench-concurrent-mixed bench-concurrent-cold bench-concurrent-report benchmark-suite all osm-check osm-build osm-build-parquetry-release osm-test osm-metadata osm-smoke osm-quick osm-spatial osm-thematic osm-tiles-500 osm-tiles-250 osm-cache osm-memory osm-concurrent osm-versions osm-report osm-suite osm-package osm-matrix
help:
	@echo "GeoParquet reader benchmark (DuckDB vs Parquetry vs parquet-java)"
	@echo "  make check              Check requirements"
	@echo "  make setup              Install Python deps, clone/build Parquetry + Java"
	@echo "  make build              Rebuild Parquetry + Java benchmark"
	@echo "  make test-contract-engines  Local bbox-v1 check across all readers"
	@echo "  make validate           Validate IDs for all layouts and readers"
	@echo "  make smoke              1 remote query per layout/reader"
	@echo "  make bench              Compare 3 readers + DuckDB Arrow (150 BBOX/layout)"
	@echo "  make stress-500         Explicit 500-query sustained BBOX stress suite"
	@echo "  make stress-1000        Explicit 1000-query sustained BBOX stress suite"
	@echo "  PARQUETRY_CACHE=off make bench  Uncached Parquetry diagnostic"
	@echo "  make report             Summarize existing benchmark CSV"
	@echo "  make cache              Tileverse cache vs no-cache"
	@echo "  make io-diagnostics     Remote I/O comparison"
	@echo "  make duckdb-cache       Inspect DuckDB remote cache reuse"
	@echo "  make geographic-jumps   Query across six regions"
	@echo "  make memory             Process memory comparison"
	@echo "  make bench-concurrent   Single shared-reader concurrent workload"
	@echo "  make bench-concurrent-warm  3 warm repetitions and summary"
	@echo "  make bench-concurrent-mixed 3 mixed repetitions and summary"
	@echo "  make bench-concurrent-cold  3 cold repetitions and summary"
	@echo "  make bench-concurrent-report All 3 scenarios (9 runs)"
	@echo "  make benchmark-suite    Full 3-reader sequential/concurrent suite"
	@echo "  make data               Download public datasets (about 7 GiB total)"
	@echo "  make optimize           Generate optimized layouts from local raw"
	@echo "  make all                Run main benchmark and diagnostics"
	@echo "  make osm-test           Offline OSM fixture/contract/transport tests"
	@echo "  make osm-check          Public HTTP Range/snapshot capability probe"
	@echo "  make osm-build          Build OSM reader adapters"
	@echo "  make osm-metadata       Bounded footer and pruning diagnostics"
	@echo "  make osm-smoke          Tiny public-HTTP correctness run"
	@echo "  make osm-quick          Bounded sequential comparison"
	@echo "  make osm-thematic       Bounded thematic workload"
	@echo "  make osm-tiles-500      500 m ground-square tile workload (bbox and tag-filtered)"
	@echo "  make osm-tiles-250      250 m ground-square tile workload (bbox and tag-filtered)"
	@echo "  make osm-report         Offline report from RUN_DIR"
	@echo "  make osm-matrix         Explicit authorized controlled profile matrix (MATRIX_JOBS=3 default)"
check:
	@bash scripts/check.sh
setup:
	@bash scripts/setup.sh
build:
	@bash scripts/build-java.sh
test-contract-engines:
	@bash scripts/test-query-contract-engines.sh
validate:
	@bash scripts/run-validation.sh
data:
	@bash scripts/download-data.sh
optimize:
	@bash scripts/optimize.sh
smoke:
	@WARMUPS=0 LIMIT=1 OUT=results/smoke-runs.csv SUMMARY=results/smoke-summary.csv bash scripts/run-r2-comparable.sh
bench:
	@bash scripts/run-r2-comparable.sh
stress:
	@bash scripts/run-r2-stress.sh
stress-500:
	@STRESS_BBOX_COUNT=500 bash scripts/run-r2-stress.sh
stress-1000:
	@STRESS_BBOX_COUNT=1000 bash scripts/run-r2-stress.sh
report:
	@uv run --frozen python scripts/report-r2-comparable.py results/r2-comparable-runs.csv results/r2-comparable-summary.csv
cache:
	@bash scripts/run-r2-parquetry-tileverse-cache.sh
io-diagnostics:
	@bash scripts/run-r2-io-diag.sh
duckdb-cache:
	@bash scripts/run-r2-duckdb-cache-diag.sh
geographic-jumps:
	@bash scripts/run-r2-geographic-jumps.sh
memory:
	@bash scripts/run-r2-memory-comparison.sh
bench-concurrent:
	@bash scripts/run-r2-concurrent.sh
all: bench cache geographic-jumps memory

bench-concurrent-warm:
	@bash scripts/bench-concurrent-warm.sh
bench-concurrent-mixed:
	@bash scripts/bench-concurrent-mixed.sh
bench-concurrent-cold:
	@bash scripts/bench-concurrent-cold.sh
bench-concurrent-report: bench-concurrent-warm bench-concurrent-mixed bench-concurrent-cold
	@tar -czf results/geoparquet-concurrency-report-data.tar.gz -C results report-concurrency
	@echo "Archive: results/geoparquet-concurrency-report-data.tar.gz"
benchmark-suite: bench geographic-jumps memory bench-concurrent-report

OSM_URL ?= https://download.openplanetdata.com/osm/planet/geoparquet/v1/planet-latest.osm.parquet
READERS ?= duckdb,parquetry,parquet-java
PARQUETRY_RELEASE_VERSION ?= 1.0-RC7
RUN_DIR ?=
MATRIX_JOBS ?= 3
MAX_TRANSFER_GIB ?= 512
UPSTREAM_CACHE_GIB ?= 64
OSM_CACHE_RETRIES ?= 2
CACHE_PROFILE ?= native-default
OSM_TRANSPORT ?= single-sequential
CONTROLLED_SERVER ?= auto
SERVER_LATENCY_MS ?= 0
SERVER_MBPS ?= 0
OSM_RUN_DIR_ARG = $(if $(RUN_DIR),--run-dir "$(RUN_DIR)",)
OSM_PROFILE_ARGS = --cache-profile "$(CACHE_PROFILE)" --transport "$(OSM_TRANSPORT)" --controlled-server "$(CONTROLLED_SERVER)" --server-latency-ms "$(SERVER_LATENCY_MS)" --server-mbps "$(SERVER_MBPS)"

osm-check:
	@uv run --frozen python -c 'from python.osm_http import RangeClient; import json; s=RangeClient("$(OSM_URL)",budget_bytes=1048576).probe(); print(json.dumps(s.__dict__,indent=2))'
osm-build:
	@JAVA_HOME="$${JAVA25_HOME:-$${HOME}/.sdkman/candidates/java/25.0.2-tem}" mvn -q -f java/pom.xml -DskipTests package dependency:build-classpath -Dmdep.outputFile=target/classpath.txt
	@JAVA_HOME="$${JAVA17_HOME:-/usr/lib/jvm/java-17-openjdk-amd64}" mvn -q -f java-parquet/pom.xml -DskipTests package dependency:build-classpath -Dmdep.outputFile=target/classpath.txt

osm-build-parquetry-release:
	@PARQUETRY_RELEASE_VERSION="$(PARQUETRY_RELEASE_VERSION)" bash scripts/build-parquetry-release.sh
osm-test:
	@uv run --frozen python -m unittest discover -s tests -p 'test_*.py'
osm-metadata:
	@test -n "$(RUN_DIR)" || { echo 'RUN_DIR is required' >&2; exit 2; }
	@mkdir -p "$(RUN_DIR)"
	@uv run --frozen python python/osm_metadata.py --url "$(OSM_URL)" --workload "$${WORKLOAD:-config/osm/workload-spatial.csv}" --output "$(RUN_DIR)" --budget-bytes "$${METADATA_BUDGET_BYTES:-134217728}"
osm-smoke:
	@uv run --frozen python scripts/run-osm.py smoke --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-quick:
	@uv run --frozen python scripts/run-osm.py quick --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-spatial:
	@uv run --frozen python scripts/run-osm.py spatial --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-thematic:
	@OPERATIONS=thematic uv run --frozen python scripts/run-osm.py thematic --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-tiles-500:
	@uv run --frozen python scripts/run-osm.py tiles-500 --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-tiles-250:
	@uv run --frozen python scripts/run-osm.py tiles-250 --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-cache:
	@uv run --frozen python scripts/run-osm.py cache --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-memory:
	@uv run --frozen python scripts/run-osm.py memory --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_PROFILE_ARGS) $(OSM_RUN_DIR_ARG)
osm-concurrent:
	@uv run --frozen python scripts/run-osm.py concurrent --url "$(OSM_URL)" --readers "$(READERS)" $(OSM_RUN_DIR_ARG)
osm-versions:
	@MATRIX="$${MATRIX:-config/osm/reader-matrix.json}" bash scripts/build-osm-matrix.sh
osm-report:
	@test -n "$(RUN_DIR)" || { echo 'RUN_DIR is required' >&2; exit 2; }
	@uv run --frozen python scripts/report-osm.py "$(RUN_DIR)"
osm-package:
	@test -n "$(RUN_DIR)" || { echo 'RUN_DIR is required' >&2; exit 2; }
	@uv run --frozen python scripts/package-osm.py "$(RUN_DIR)"
osm-suite:
	@test -n "$(RUN_DIR)" || { echo 'RUN_DIR is required for suite output' >&2; exit 2; }
	@bash scripts/run-osm-suite.sh "$(RUN_DIR)"

osm-matrix:
	@test "$${ALLOW_LARGE_RUN:-}" = 1 || { echo 'osm-matrix requires explicit ALLOW_LARGE_RUN=1 and RUN_DIR' >&2; exit 2; }
	@test -n "$(RUN_DIR)" || { echo 'RUN_DIR is required for matrix output' >&2; exit 2; }
	@uv run --frozen python scripts/run-osm-matrix.py --out "$(RUN_DIR)" --execute \
		--readers "$${READERS:-duckdb,duckdb-arrow,parquetry,parquet-java}" \
		--cache-profiles "$${CACHE_PROFILES:-cache-off,cache-on,native-default}" \
		--transports "$${TRANSPORT_PROFILES:-single-sequential,coalesced,coalesced-parallel-8}" \
		--workloads "$${WORKLOADS_MATRIX:-smoke,spatial,thematic,jumps,cache-probe,tiles-500,tiles-250}" \
		--operations "$${OPERATIONS_MATRIX:-ids,features}" \
		--repeats "$${REPEATS:-3}" --warmups "$${WARMUPS:-0}" \
		--server-latency-ms "$${SERVER_LATENCY_MS:-30}" \
		--server-mbps "$${SERVER_MBPS:-500}" \
		--max-transfer-gib "$(MAX_TRANSFER_GIB)" \
		--timeout "$${QUERY_TIMEOUT:-1800}" \
		--jobs "$(MATRIX_JOBS)" \
		--upstream-cache-gib "$(UPSTREAM_CACHE_GIB)" \
		--cache-retries "$(OSM_CACHE_RETRIES)" \
		--only-labels "$${ONLY_LABELS:-}" \
		--controlled-server "$${CONTROLLED_SERVER:-auto}" \
		--url "$${URL:-https://download.openplanetdata.com/osm/planet/geoparquet/v1/planet-latest.osm.parquet}"
