# Benchmark de lectores OpenPlanetData OSM

[English](OPENPLANETDATA_OSM_BENCHMARK.md) ·
[Perfiles y medición](OSM_BENCHMARK_PROFILES.es.md) ·
[Cierre de etapa](CHECKPOINT-2026-12-29.es.md)

La extensión mide lecturas geográficamente acotadas del planeta OpenPlanetData
OSM: un único GeoParquet de aproximadamente 187 GB, accesible por HTTPS Range
sin credenciales S3 ni descarga completa. Complementa el estudio regional de
Overture; sus tiempos no deben mezclarse. Evalúa lectores, no GeoServer.

El código ejecutable se mantiene aquí. El registro de investigación,
procedencia, reportes y evidencia sanitizada se conserva en
[`openplanetdata-geoparquet-optimization`](https://github.com/geoverse-dev/openplanetdata-geoparquet-optimization).

## Estado y alcance

DuckDB/httpfs, Parquetry y parquet-java ejecutan el contrato `osm-bbox-v1`.
DuckDB Arrow es una configuración adicional de materialización de DuckDB.
Hay workloads deterministas, fixture local con varios row groups, validación
canónica, diagnóstico acotado del footer y pruning, manifiestos, reportes
Markdown/HTML y empaquetado. El transporte Java exige HTTP 206, verifica
`Content-Range`, usa `If-Match` con ETags fuertes y rechaza respuestas completas
antes de materializar el cuerpo. Los tests cubren truncamientos, cambios de
validators, presupuesto, bboxes inválidos, mapas e IDs grandes.

Track A agrega un servidor/proxy localhost que mide requests y bytes para todos
los lectores, perfiles de caché y transporte versionados y un orquestador de
matrices. Las definiciones están en `config/osm/profiles.json` y
`config/osm/workloads.json`.

Los modos extendidos de memoria, concurrencia y matriz de versiones todavía
tienen brechas: no ofrecen muestreo completo de recursos, ejecución concurrente
real dentro de cada lector ni builds aislados para todas las versiones.
`osm-versions` valida la configuración y termina con error indicando la brecha.
No deben presentarse esos modos como completos.

## Comandos

Tests offline y compilación de los adaptadores Java:

```bash
make osm-test
make osm-build
```

La compilación puede resolver dependencias por red. Los comandos siguientes
acceden al objeto público mediante rangos acotados:

```bash
make osm-check
RUN_DIR=results/osm/metadata-01 make osm-metadata
RUN_DIR=results/osm/smoke-01 make osm-smoke
RUN_DIR=results/osm/quick-01 REPEATS=3 MAX_TRANSFER_GIB=20 make osm-quick
RUN_DIR=results/osm/thematic-01 REPEATS=3 make osm-thematic
RUN_DIR=results/osm/smoke-01 make osm-report
RUN_DIR=results/osm/smoke-01 make osm-package
RUN_DIR=results/osm/suite-01 make osm-suite
```

`osm-check` hace un sondeo mínimo; metadata usa un presupuesto predeterminado
de 128 MiB. Cada ejecución requiere un directorio nuevo y rechaza sobrescribir
uno no vacío. El plan resuelto se imprime y se guarda en `plan.json` y
`manifest.json`. `validation.csv` detecta diferencias de conteos o hashes y
provoca una salida con error.

Los lectores predeterminados son `duckdb,parquetry,parquet-java`. Se pueden
configurar `OSM_URL`, `READERS`, `WORKLOAD`, `OPERATIONS`, `REPEATS`, `WARMUPS`,
`THREADS`, `MEMORY`, `MAX_TRANSFER_GIB`, `QUERY_TIMEOUT`, `RUN_DIR`,
`CACHE_PROFILE`, `OSM_TRANSPORT`, `CONTROLLED_SERVER`, `SERVER_LATENCY_MS`,
`SERVER_MBPS`, `OSM_UPSTREAM_CACHE_DIR`, `OSM_UPSTREAM_CACHE_BYTES`,
`JAVA25_HOME`, `JAVA17_HOME` y `ALLOW_LARGE_RUN`. Los trabajos extendidos
requieren `ALLOW_LARGE_RUN=1`.

`QUERY_TIMEOUT` es por consulta (1.800 segundos por defecto). Las filas se
persisten al completarse; un timeout conserva los resultados parciales del job.
El presupuesto de transferencia es acumulativo por ejecución de lector,
incluido setup/footer, y lo aplican el servidor controlado y ambos adaptadores
Java. DuckDB remoto directo sin servidor no tiene ese límite duro.

## Red, caché y snapshot

`CONTROLLED_SERVER=auto` inicia un proxy localhost para URLs remotas y sirve
un snapshot cuando el origen es un archivo local. Todos los lectores usan la
misma URL controlada de cada ejecución. `server-metering.csv` contiene los
totales autoritativos; las llamadas de control que atribuyen tráfico por
consulta quedan fuera del intervalo medido.

El proxy reutiliza conexiones HTTPS y una caché upstream acotada de bloques.
Esa caché es distinta de la del engine: cada request del lector sigue contando
y recibiendo los límites sintéticos (30 ms / 500 Mbps por defecto). Una fila
medida está limpia de accesos al origen sólo si tiene cero requests, bytes,
misses y esperas upstream. Primera pasada fría significa cachés del lector
nuevas; no significa CDN u origen globalmente frío.

`CACHE_PROFILE=native-default` conserva los valores predeterminados del engine;
`cache-off` y `cache-on` forman los brazos de configuración explícita.
Parquetry tiene una caché predeterminada de 2 GiB y un máximo de 512 MiB por
lectura cacheable (`CACHE_BYTES`, `CACHE_MAX_READ_BYTES`). Se registran hits,
misses, bypass y bytes físicos. Conviene probar `workload-cache-probe.csv`
antes de aumentar presupuestos.

`planet-latest` es mutable. Se registran URL resuelta, tamaño, ETag,
Last-Modified, tiempos UTC, estado Git, hash de workload y runtime. Cada corrida
sondea antes y después y rechaza cambios de validators. Los ETags multipart
son validators, no hashes de contenido. La matriz fija un único `snapshot.json`
para todos los jobs y rechaza comparaciones entre snapshots distintos.

## Matriz controlada

Previsualización sin ejecutar:

```bash
uv run --frozen python scripts/run-osm-matrix.py --out /tmp/osm-matrix-plan
```

Ejecución completa, pesada y explícita; usar un directorio nuevo:

```bash
ALLOW_LARGE_RUN=1 RUN_DIR=/tmp/osm-controlled-matrix \
  CACHE_PROFILES=cache-off,cache-on,native-default \
  TRANSPORT_PROFILES=single-sequential,coalesced,coalesced-parallel-8 \
  WORKLOADS_MATRIX=smoke,spatial,thematic,jumps,cache-probe,tiles-500,tiles-250 \
  SERVER_LATENCY_MS=30 SERVER_MBPS=500 make osm-matrix
```

Son 252 jobs, con 3 jobs independientes simultáneos por defecto
(`MATRIX_JOBS=3`), cada uno con servidor, lector, presupuesto y afinidad de CPU
separados cuando es posible. `MATRIX_JOBS=1` fuerza ejecución secuencial.
El presupuesto predeterminado es 512 GiB por job y la caché upstream compartida
temporal es de 64 GiB (`UPSTREAM_CACHE_GIB`), acotada al espacio disponible.
La corrida completa del 27–28 de diciembre duró aproximadamente 10 h 10 min;
no debe asumirse una duración fija.

Con caché compartida, los intentos contaminados se archivan en
`attempts/cache-contaminated/` y se reintentan con cachés de engine nuevas hasta
`OSM_CACHE_RETRIES=2`. Sólo se agregan filas limpias. Contaminación persistente
falla el job; condiciones upstream desiguales se marcan como
`upstream_cache_mismatch`. `UPSTREAM_CACHE_GIB=0` desactiva esa exigencia con
una exención explícita `not_enforced`: se siguen mostrando las filas afectadas,
pero no se falla únicamente por misses inevitables. Esas corridas no son
comparaciones con origen limpio controlado.

Cada job conserva `trials.csv`, `server-metering.csv`, `summary.csv`,
`windows.csv`, `validation.csv`, manifiestos y reportes Markdown/HTML. Los logs
están en `logs/`. La matriz escribe `matrix-validation.csv`; los históricos no
se reetiquetan ni se mezclan con estas corridas. La matriz no forma parte de
los tests ni de `osm-suite`.

## Semántica y límites

El predicado usa solapamiento inclusivo sobre bbox físico DOUBLE, descarta
nulos, no finitos e invertidos y usa identidad `(osm_type, osm_id)`.
`features` y `thematic` consumen IDs, WKB, bbox y el mapa completo de tags, sin
`LIMIT` ni atajos de conteo. Los filtros temáticos son residuales salvo prueba
en contrario. Se rechazan ventanas que cruzan el antimeridiano; bbox no es
intersección geométrica exacta. Las ventanas en grados no tienen igual área
física. Los resultados comparan configuraciones completas de lector, red,
caché y layout; no aíslan únicamente el decoder.

El [inventario técnico en inglés](OPENPLANETDATA_OSM_IMPLEMENTATION_AUDIT.md)
detalla las brechas de compatibilidad y el estado de implementación.
