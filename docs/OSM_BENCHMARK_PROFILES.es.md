# Perfiles y medición controlada del benchmark OSM

[English](OSM_BENCHMARK_PROFILES.md) ·
[Guía operativa](OPENPLANETDATA_OSM_BENCHMARK.es.md)

Contrato A0/A6, esquema de perfiles versión 1, para `osm-bbox-v1`.
Overture conserva su metodología histórica.

## Dimensiones de una comparación

| Dimensión | Valores y alcance |
|---|---|
| Engine | DuckDB, Parquetry, parquet-java. DuckDB Arrow es otra materialización del mismo engine. |
| Caché | `cache-off`, `cache-on`, `native-default`. |
| Brazo | `matched-profile` para off/on; `native-default` compara configuraciones predeterminadas. |
| Transporte Parquetry | `single-sequential`, `coalesced`, `coalesced-parallel`, `coalesced-parallel-N`. |
| Transporte DuckDB | `duckdb-httpfs-native`; no recibe los ajustes de Parquetry. |
| Transporte parquet-java | `parquet-java-single-range`, sin coalescencia en el adaptador. |
| Fase | `cold-first-pass`, `repeat-cache-off`, `warm-first-measured`, `warm-repeat`. |
| Red | Servidor localhost local o proxy, con latencia y ancho de banda explícitos. |

Las filas separan `transport_requested` de `transport_effective`. Las fases
frías y calientes no se agregan juntas. `cold-first-pass` es repeat 0 sin
warmups; `repeat-cache-off` son repeticiones posteriores con caché desactivada;
`warm-first-measured` tiene warmups previos y `warm-repeat` corresponde a
repeticiones posteriores con caché activada o predeterminada.

## Configuración de caché

En DuckDB, `cache-off` desactiva `enable_external_file_cache`,
`enable_http_metadata_cache` y `parquet_metadata_cache`, usa
`validate_external_file_cache='VALIDATE_ALL'` y mantiene
`httpfs_connection_caching=true`. `cache-on` activa las tres cachés y usa
`NO_VALIDATION` para el objeto inmutable fijado. `native-default` no envía
sentencias `SET` de caché.

Parquetry usa caché off o `CachingRangeReader` acotado. En `cache-on` y
`native-default` el adaptador resuelve por defecto 2 GiB de capacidad y 512 MiB
por lectura cacheable; registra los valores efectivos. Esos dos brazos no son
configuraciones de caché distintas para Parquetry. parquet-java no implementa
una caché de engine en esta matriz; las etiquetas off/on no implican una
capacidad que no existe. DuckDB no expone contadores de hits/misses por
consulta; el tráfico HTTP medido sigue siendo el observable común.

## Servidor, presupuestos y condiciones limpias

El servidor atiende archivos locales o actúa como proxy del objeto remoto
fijado. Mide requests, bytes solicitados y transferidos, y tráfico upstream.
Puede aplicar 30 ms / 500 Mbps por job. Desactivarlo registra una limitación
y excluye afirmaciones de límites duros de tráfico para DuckDB remoto directo.

El proxy reutiliza conexiones upstream y una LRU acotada en memoria o disco:
bloques de 2 MiB y rangos exactos hasta 64 KiB. También reutiliza bloques ya
cargados para rangos pequeños que queden contenidos en ellos. La caché upstream
predeterminada es de 2 GiB en memoria, o 32 GiB compartidos en disco cuando se
indica `OSM_UPSTREAM_CACHE_DIR`; `OSM_UPSTREAM_CACHE_BYTES=0` la desactiva.
La matriz tiene sus propios valores: caché compartida temporal de 64 GiB,
acotada al espacio disponible. Esta caché no es la del lector: los requests
del cliente siguen midiéndose y limitándose siempre.

`/__control/mark` y `/__control/accounting?mark=N` permiten atribuir tráfico
por consulta; las llamadas de control quedan fuera del intervalo medido.
Las filas registran `server_http_requests`, `server_requested_bytes`,
`server_transferred_bytes`, `server_upstream_requests`,
`server_upstream_bytes`, `server_upstream_cache_hits`,
`server_upstream_cache_misses` y `server_upstream_cache_waits`. Sin medición,
los campos quedan vacíos. `cache_waits` cuenta esperas por una carga al origen
que otro request ya tenía en curso.

Una fila está limpia de accesos al origen sólo si requests, bytes, misses y
waits upstream son cero. Puede tener hits positivos. Se mide lector frío con
caché upstream caliente, no red/CDN globalmente fría. El manifiesto registra
`upstream_cache_fairness`, filas contaminadas, sin contabilidad y totales.
Las corridas directas conservan filas afectadas con advertencias; la matriz
con caché compartida exige limpieza antes de agregarlas.

`MAX_TRANSFER_GIB` se aplica acumulativamente por corrida de lector e incluye
setup/footer. El servidor y los adaptadores Java rechazan rangos que excedan
el límite. La matriz usa 512 GiB por job por defecto; no confundirlo con los
2 GiB predeterminados de un smoke.

## Contrato y procedencia

Todos usan solapamiento bbox físico inclusivo DOUBLE, rechazo de bounds nulos,
no finitos o invertidos, identidad `(osm_type, osm_id)` y consumo completo de
WKB, bbox y tags para `features` y `thematic`. `validation.csv` registra conteos
y hashes canónicos; cualquier diferencia provoca error. Filtrar bbox no es
intersección geométrica exacta; el filtrado temático MAP es residual salvo
prueba en contrario.

Se registran URL, tamaño, ETag/Last-Modified, origen local/remoto, URL del
engine, commit y estado Git, hash del workload, operación, repeticiones,
warmups, threads, memoria, presupuesto, caché, transporte y lifecycle.
`server-metering.csv` es autoritativo para totales, porque las lecturas de
apertura/footer pueden quedar fuera de los contadores por consulta.

La matriz fija un `snapshot.json` con ETag fuerte y sondeos `If-Match` antes y
después. Cada job usa esa identidad; un cambio de validators falla la corrida.
La validación entre snapshots se rechaza como `snapshot_mismatch`.

## Workloads y ejecución

`config/osm/workloads.json` enumera `smoke`, `spatial`, `thematic`, `jumps`,
`cache-probe`, `tiles-500` y `tiles-250`. Las operaciones son `ids`, `geometry`,
`tags`, `features` y `thematic`. Columnas CSV:
`name,minx,miny,maxx,maxy,region,density,scale,theme`.

Los tiles aproximan cuadrados de 500 m o 250 m en WGS84 usando 111.320 m por
grado de latitud y corrección `cos(latitude)` para longitud. Cada ubicación
incluye bbox y, donde corresponde, temas sobre el mismo bbox. Se generan con
`scripts/generate_osm_tile_workloads.py`; las ventanas que cruzan el
antimeridiano se rechazan.

Smoke local con archivo propio y adaptadores compilados:

```bash
uv run --frozen python scripts/run-osm.py smoke \
  --url /ruta/local.osm.parquet \
  --readers duckdb,duckdb-arrow,parquetry,parquet-java \
  --cache-profile cache-off --transport single-sequential \
  --controlled-server local --repeats 2 --run-dir /tmp/osm-smoke
```

Smoke remoto con proxy automático:

```bash
RUN_DIR=results/osm/smoke-controlled make osm-smoke
```

Matriz pesada de tiles, en directorio nuevo:

```bash
ALLOW_LARGE_RUN=1 RUN_DIR=/tmp/osm-tiles-matrix \
  CACHE_PROFILES=cache-off,cache-on,native-default \
  TRANSPORT_PROFILES=single-sequential,coalesced,coalesced-parallel-8 \
  WORKLOADS_MATRIX=tiles-500,tiles-250 make osm-matrix
```

La [guía operativa](OPENPLANETDATA_OSM_BENCHMARK.es.md) muestra la matriz
completa. El script imprime el plan sin ejecutar salvo `--execute`.
`--only-labels` o `ONLY_LABELS` selecciona etiquetas exactas: conserva índices
y registra `partial: true`, `selected_jobs`, `total_planned_jobs` y
`only_labels`. Etiquetas desconocidas o duplicadas se rechazan. Una selección
parcial no debe describirse como matriz completa.

Cada job genera resumen, ventanas, validación y reporte. La matriz compara
conteos y hashes por workload, operación, ventana y repetición en
`matrix-validation.csv`. No reemplaza `make osm-test` ni `osm-suite`.

## Reintentos, exenciones y ejecución paralela

Con caché upstream compartida, los intentos contaminados o sin contabilidad
se archivan en `attempts/cache-contaminated/<job>-attempt<N>/`, se registran
y se reintentan con cachés de lector nuevas. `OSM_CACHE_RETRIES` /
`--cache-retries` limita los reintentos a 2 por defecto. Sólo el intento final
limpio entra en los agregados. La contaminación persistente falla el job y
la matriz. Se registran intentos, reintentos, fairness y logs por job.

Sin caché compartida se registra `upstream_cache_policy.enforcement =
"not_enforced"` y el motivo de la exención. Se marcan filas contaminadas y
`unclean_upstream_cache_comparisons`, pero no se reintenta ni falla sólo por
misses inevitables. La validación de contenido y snapshot sigue vigente.
No son mediciones con origen limpio controlado.

El timeout predeterminado es 1.800 segundos por consulta, no por job completo.
Las filas completadas se persisten individualmente para conservar parciales.
La matriz completa tiene 252 jobs y ejecuta 3 a la vez (`MATRIX_JOBS=3`), cada
uno con proceso, servidor, presupuesto y límites 30 ms / 500 Mbps propios.
Usa afinidades de CPU disjuntas si el host lo permite. `MATRIX_JOBS=1` fuerza
secuencia; `UPSTREAM_CACHE_GIB=0` desactiva la caché compartida. Esa caché
temporal se elimina al terminar o fallar; los intentos archivados se conservan.
La corrida de referencia del 27–28 de diciembre duró 10 h 10 min; prever espacio
para caché y mantener el equipo activo durante toda la corrida.
