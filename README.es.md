# Benchmark remoto de lectores GeoParquet: DuckDB vs. Parquetry vs. parquet-java

[Read in English](README.md)

[Cierre del 29 de diciembre](docs/CHECKPOINT-2026-12-29.es.md): estado del
benchmark OSM controlado, límites de la evidencia y resultados históricos de
Overture preservados.

Este repositorio contiene un benchmark reproducible que compara **DuckDB/httpfs**,
**Parquetry** y **Apache parquet-java** leyendo GeoParquet remoto desde almacenamiento
de objetos compatible con S3 (Cloudflare R2 en los experimentos originales). Evalúa
los **lectores subyacentes**, no GeoServer WMS/WFS ni implementaciones de DataStore.
Tampoco incluye los experimentos separados con la CLI de Portolan.
Parquetry usa Tileverse Storage; parquet-java usa su backend convencional Hadoop
S3A con valores predeterminados. Ninguno descarga previamente el archivo completo.

El estudio original usa edificios de **Overture Maps para Argentina** (unos 26,77
millones de registros) en tres layouts: `raw`, GeoParquet 1.1 Hilbert/ZSTD y
GeoParquet 2.0 Hilbert/ZSTD. El benchmark principal usa **150 consultas BBOX** y
compara DuckDB/httpfs predeterminado, Parquetry con Tileverse `CachingRangeReader`
y parquet-java con Hadoop S3A predeterminado. Mide latencia, cantidad de filas,
percentiles y las métricas de rango que expone cada backend; los diagnósticos
estudian el primer
acceso, reutilización de cache, saltos geográficos y memoria del proceso.

El repositorio también permite usar como segundo dataset el planeta público y
optimizado de **OpenPlanetData OpenStreetMap**. Su único objeto GeoParquet, de
aproximadamente 187 GB, permite evaluar a escala planetaria el acceso remoto a
metadata, pruning espacial, amplificación de lectura, reutilización de cache,
saltos geográficos, filtros temáticos y materialización completa de features. Se
lee directamente por HTTPS público mediante requests Range acotados: el harness
no descarga el planeta ni necesita credenciales S3. DuckDB rows, DuckDB Arrow,
Parquetry y parquet-java ejecutan el contrato común `osm-bbox-v1` y validan
resultados canónicos.

Los estudios de Overture y OpenPlanetData responden preguntas distintas y sus
tiempos no deben agregarse. Overture compara tres layouts de edificios de una
región; OpenPlanetData evalúa lectores sobre un único snapshot OSM global, grande
y mutable. Consulte la
[guía del benchmark OpenPlanetData OSM](docs/OPENPLANETDATA_OSM_BENCHMARK.es.md).
Los reportes históricos, paquetes sanitizados y el registro de ingeniería del
productor, Parquetry y GeoServer Cloud se mantienen por separado en
[openplanetdata-geoparquet-optimization](https://github.com/geoverse-dev/openplanetdata-geoparquet-optimization).

## Requisitos

Shell de Linux o macOS, `git`, `curl`, `make`, **Java 25** (incluyendo preview
features) para Parquetry, un runtime **Java 17** para parquet-java/Hadoop S3A,
Maven, Python 3.11+ y [uv](https://docs.astral.sh/uv/). Si Java 17 no está en la
ruta Linux habitual, configure `JAVA17_HOME` o `PARQUET_JAVA_BIN`. El runtime
separado es necesario porque Hadoop S3A no es compatible con Java 25 y no cambia
el workload. AWS CLI es
opcional si las credenciales de R2 se suministran mediante variables de entorno.
Descargar los datasets requiere unos 7 GiB libres; **los benchmarks remotos no
necesitan datos locales**. Se requiere conexión de red para dependencias y R2.

**Parquetry es una dependencia de fuentes** con artefactos snapshot. `make setup`
clona `https://github.com/tileverse-io/parquetry` en `vendor/parquetry`, actualiza
el remoto y compila por defecto el último commit de `origin/main`. El repositorio no
incluye esa biblioteca ni JAR precompilados. Para una corrida reproducible se puede
fijar una rama, tag o commit con `PARQUETRY_REF`, por ejemplo
`PARQUETRY_REF=876687bc865fb3fc0526bd3c7d69d030db6a7d44 make setup`. Setup imprime
el commit resuelto, que debe registrarse junto con los resultados publicados.

## Inicio rápido: comparación remota

```bash
make check
make setup
# Credenciales propias con permiso de sólo lectura:
export AWS_ACCESS_KEY_ID="..."
export AWS_SECRET_ACCESS_KEY="..."
make smoke
make bench
```

Si existe un perfil de AWS CLI llamado `r2-benchmark`, los scripts intentan obtener
de él las credenciales. En caso contrario deben exportarse. **Nunca se deben
versionar credenciales.**

El bucket y endpoint predeterminados corresponden al estudio original:

```text
R2_BUCKET=geoparquet-benchmarks
R2_ENDPOINT=https://3e5316dddf480d9077bcc2009d58aa10.r2.cloudflarestorage.com
R2_REGION=auto
```

Este es un endpoint de la API S3, **no una URL anónima**: requiere credenciales
válidas para el bucket. Para descargas públicas se registraron estas URLs:

- https://pub-f31f4e8d3c804f2bab542268b9915ad7.r2.dev/raw.parquet
- https://pub-f31f4e8d3c804f2bab542268b9915ad7.r2.dev/optimized-v1.1.parquet
- https://pub-f31f4e8d3c804f2bab542268b9915ad7.r2.dev/optimized-v2.0.parquet

Las URLs provienen de los experimentos originales y **no se revalidaron aquí**.
El endpoint público `r2.dev` puede limitar solicitudes y sirve principalmente para
descargas, no para mediciones controladas de latencia. Sin credenciales del R2
original, ejecute `make data`, suba los objetos a un bucket S3 propio y configure
`R2_BUCKET`, `R2_ENDPOINT` y las credenciales. Consulte `docs/DATA.md`.

### Inicio rápido con OpenPlanetData OSM

La ruta OSM no requiere credenciales y funciona en modo remoto. Primero valide
todo offline y luego use un directorio de salida explícito por corrida:

```bash
make osm-test
make osm-build
RUN_DIR=results/osm/smoke-01 make osm-smoke
RUN_DIR=results/osm/smoke-01 make osm-report
```

`osm-smoke`, `osm-quick` y `osm-thematic` usan lecturas HTTP Range y nunca
descargan el objeto completo. Por defecto el orquestador envía los lectores a un
proxy HTTP Range controlado en localhost que mide pedidos/bytes, reutiliza
conexiones HTTPS persistentes y cachea bloques upstream (solo tráfico al origen;
la metría del cliente no cambia), y puede aplicar límites genéricos de
latencia/throughput; `CACHE_PROFILE=cache-off|cache-on|native-default`
y `OSM_TRANSPORT=single-sequential|coalesced|coalesced-parallel-8` seleccionan
perfiles explícitos y registrados. Ver [perfiles del benchmark OSM](docs/OSM_BENCHMARK_PROFILES.es.md).
Como `planet-latest` cambia con el tiempo, cada corrida registra y verifica URL,
tamaño, ETag, Last-Modified, hash del workload y estado del repositorio. Use un
`RUN_DIR` nuevo para cada ejecución.

## Comandos

| Comando | Propósito | Salida principal |
|---|---|---|
| `make check` | Verificar herramientas y archivos locales | Consola |
| `make setup` | Instalar dependencias y compilar Parquetry y el benchmark | Artefactos Maven |
| `make build` | Recompilar el benchmark Java y el snapshot upstream | `java/target/` |
| `make smoke` | Primer BBOX, sin warmup, todos los readers/configuraciones y layouts | `results/smoke-*.csv` |
| `make bench` | DuckDB rows, DuckDB Arrow, Parquetry y parquet-java, 150 BBOX por layout | `results/r2-comparable-*.csv` |
| `make stress-500` | Suite explícita de carga sostenida; 500 ejecuciones BBOX por engine/layout | `results/stress/r2-stress-500-*.csv` |
| `make stress-1000` | Suite explícita de carga sostenida; 1000 ejecuciones BBOX por engine/layout | `results/stress/r2-stress-1000-*.csv` |
| `PARQUETRY_CACHE=off make bench` | Diagnóstico de Parquetry sin cache | `results/r2-comparable-nocache-*.csv` |
| `make report` | Regenerar el resumen de la corrida principal | `results/r2-comparable-summary.csv` |
| `make io-diagnostics` | I/O HTTP/filesystem vs. rangos lógicos en la primera consulta | Consola |
| `make duckdb-cache` | Cache de DuckDB en distintas posiciones | `results/r2-duckdb-cache-diag.csv` |
| `make geographic-jumps` | Tandil → BA → Córdoba → Mendoza → Bariloche → Salta → Tandil | CSV |
| `make cache` | Parquetry con y sin cache sobre regiones repetidas | CSV |
| `make memory` | Métricas RSS/heap/cache durante saltos geográficos | CSV |
| `make benchmark-suite` | Suite secuencial, geográfica, memoria y concurrente para los tres readers | `results/` |
| `make data` | Descargar los tres GeoParquet públicos | `data/` |
| `make optimize` | Recrear layouts desde `data/raw/raw.parquet` | `data/optimized/` |
| `make all` | Comparación principal y diagnósticos | `results/` |
| `make osm-test` | Ejecutar toda la suite offline, fixtures OSM y guardas de transporte | Consola |
| `make osm-build` | Compilar los adaptadores OSM de Parquetry y parquet-java | Artefactos Maven |
| `make osm-smoke` | Ejecutar un smoke OSM acotado sobre HTTPS público | `RUN_DIR` |
| `make osm-quick` | Ejecutar el workload espacial OSM global | `RUN_DIR` |
| `make osm-thematic` | Ejecutar filtros acotados sobre tags OSM | `RUN_DIR` |
| `make osm-report` | Generar resúmenes Markdown/HTML y CSV de una corrida OSM | `RUN_DIR` |
| `make osm-package` | Empaquetar una corrida OSM para revisión o archivo | `RUN_DIR.tar.gz` |
| `make osm-matrix` | Matriz explícita y autorizada de perfiles/workloads controlados (`ALLOW_LARGE_RUN=1`; `MATRIX_JOBS=3` por defecto) | `RUN_DIR/` |

El [inventario estático de la implementación](docs/OPENPLANETDATA_OSM_IMPLEMENTATION_AUDIT.md)
documenta targets, contratos y brechas conocidas sin ejecutar el benchmark.

Corrida rápida:

```bash
WARMUPS=0 LIMIT=3 make bench
```

Workload persistente completo:

```bash
WARMUPS=2 LIMIT=0 make bench
```

`LIMIT=0` usa las 150 filas. `WARMUPS` repite el workload completo antes de la
pasada medida. Se mantiene un proceso y lector persistente por motor y layout; no
son benchmarks que creen un proceso frío por consulta.

### Suites de stress BBOX sostenido

Las suites de 500 y 1000 consultas son opt-in: no forman parte de
`benchmark-suite`, `all` ni del target por defecto. Recorren y rotan de manera
determinística el workload validado de 150 consultas, conservando sus coordenadas
BBOX y la distribución de tamaños. Miden ejecución sostenida y comportamiento de
cache; no representan 500 o 1000 ventanas geográficas únicas. Por defecto usan
`WARMUPS=0` y `OPERATION=materialize`:

```bash
make stress-500
make stress-1000
```

`PARQUETRY_CACHE=on` es el valor predeterminado de Parquetry, que reutiliza un
`CachingRangeReader` y un `ParquetSource` por layout. parquet-java crea un
`ParquetReader` por consulta filtrada sobre un filesystem Hadoop S3A persistente y
conserva sus valores nativos de buffering, readahead y conexiones.
DuckDB conserva sus valores predeterminados de `httpfs`; el benchmark no modifica
su configuración de cache.

Con `WARMUPS=0`, la pasada medida se etiqueta `first_access_session`, pero esto no
garantiza que los caches del sistema operativo, red, CDN u otros caches compartidos
estén vacíos. Con uno o más warmups se etiqueta `persistent_warm_session`.

### Salidas e interpretación

DuckDB Arrow es una configuración adicional de materialización, no un cuarto
reader. Usa la misma consulta, perfil de cache, columnas proyectadas, validación
de filas y checksum canónico que DuckDB `fetchall()`. `read_materialize_ms`
registra ejecución y exportación Arrow, `validation_ms` registra el consumo para
el checksum y `elapsed_ms` incluye ambos. El caso Arrow se incluye automáticamente
en smoke, secuencial, stress, geografía, memoria y concurrencia.

`results/r2-comparable-runs.csv` registra configuración del lector, modo del
benchmark/cache, lifecycle, warmups, cantidad de filas y latencia. Las filas de
Parquetry incluyen llamadas y bytes del reader físico. parquet-java deja esos campos
vacíos porque S3A no expone contadores equivalentes por consulta desde parquet-java.

El resumen agrupa consultas pequeñas, medianas y grandes, calcula
mediana/media/p95/p99 y valida contra DuckDB las filas de cada reader adicional.
Las diferencias se advierten y etiquetan; no se ocultan. Los CSV
históricos sin metadata de cache se marcan `legacy_unspecified` y no sustentan
afirmaciones sobre una comparación alineada por cache.

El resultado principal compara configuraciones completas —DuckDB/httpfs,
Parquetry/Tileverse y parquet-java/Hadoop S3A—, no motores de decodificación
aislados ni implementaciones idénticas de cache. Los resultados originales en
`results/reference/` son históricos y no se regeneran con `make report`.

**Importante:** DuckDB y parquet-java usan las mismas comparaciones sobre `bbox`.
Parquetry usa `geometry.bboxIntersects`, por lo que puede diferir en entidades de
borde. parquet-java empuja el predicado numérico mediante `FilterCompat`, proyecta
`id`, `geometry` y `bbox`, y cuenta los registros materializados. Los contadores de
I/O de los tres backends nativos no se consideran equivalentes.

Consulte [Metodología](docs/METHODOLOGY.md) y
[Datos y credenciales](docs/DATA.md).

## Limitaciones

- No mide GeoServer de extremo a extremo; mide bibliotecas lectoras.
- Los resultados dependen de región R2, red, versiones, caches, JVM/Python y orden.
- El costo de la primera consulta debe separarse del comportamiento estable.
- GeoParquet-IO prepara los datos; la comparación secuencial incluye DuckDB, Parquetry y parquet-java.
- Parquetry requiere Java 25 con preview features; parquet-java/S3A corre por separado en Java 17.
- Ejecute `make smoke` antes de publicar mediciones nuevas.

## Solicitudes concurrentes (experimental)

`make bench-concurrent` ejecuta los tres readers: DuckDB comparte la base entre
cursores, Parquetry comparte un `ParquetSource` y parquet-java crea instancias
independientes de `ParquetReader` sobre el mismo filesystem Hadoop S3A persistente.
Informa
throughput (QPS), latencias p50/p95/p99, RSS máximo en Linux y filas totales. Es una
medición distinta del estudio secuencial. El runner de Parquetry usa un
`CachingRangeReader` compartido; el cache forma parte de la configuración medida.
Workloads, escenarios, warmups, niveles y métricas son iguales para los tres.

```bash
# Requiere las mismas credenciales S3 y make setup
SCENARIO=warm LEVELS="1 2 4 8 16" QUERIES=40 make bench-concurrent
SCENARIO=mixed LEVELS="1 2 4 8" QUERIES=40 make bench-concurrent
SCENARIO=cold LEVELS="1 2 4" QUERIES=20 make bench-concurrent
```

Cada invocación directa sobrescribe `results/r2-concurrent.csv`. `OBJECT` selecciona
el dataset (`optimized-v1.1.parquet` por defecto); también pueden configurarse
`WORKLOAD`, `WARMUP`, `OUT`, `LEVELS` y `QUERIES`.

**Interpretación:** `warm` precarga seis BBOX y los repite; `mixed` precarga seis y
recorre todo el workload; `cold` omite warmup, aunque caches externos pueden seguir
calientes. Cada nivel de concurrencia usa un proceso nuevo. Es una prueba *closed
loop* con cantidad fija de consultas, no un generador de tasa fija. La latencia
incluye la ejecución en el worker, no la espera en la cola. No compare estas cifras
directamente con resultados secuenciales sin describir workload y cache.

## Suite concurrente repetida

Cada escenario ejecuta **tres corridas independientes por defecto** y conserva un
CSV por corrida más un resumen de medianas. La suite completa produce nueve corridas.

```bash
make bench-concurrent-warm
make bench-concurrent-mixed
make bench-concurrent-cold
# Todos los escenarios y archivo comprimido:
make bench-concurrent-report
```

| Escenario | Workers predeterminados | Consultas por nivel | Patrón |
|---|---|---:|---|
| `warm` | 1, 2, 4, 8, 16 | 150 | Seis ventanas repetidas, con warmup explícito |
| `mixed` | 1, 2, 4, 8, 16 | 150 | Workload completo, primeras seis con warmup |
| `cold` | 1, 2, 4, 8 | 40 | Sin warmup explícito; no garantiza caches externos fríos |

Overrides disponibles: `RUNS=5`, `LEVELS="1 2 4"`, `QUERIES=100`,
`REPORT_DIR=results/custom` y `OBJECT=raw.parquet`. Cada corrida inicia procesos
nuevos por reader y nivel. Los CSV anteriores del escenario se reemplazan para no
contaminar resúmenes con datos viejos.

Las salidas están en `results/report-concurrency/`: `<scenario>-run-<N>.csv` y
`<scenario>-summary.csv`. `make bench-concurrent-report` también crea
`results/geoparquet-concurrency-report-data.tar.gz`. El resumen usa la mediana de
las métricas de cada corrida, incluidos p95/p99; no calcula percentiles agrupando
todas las solicitudes.

## GitHub Actions

`.github/workflows/benchmark.yml` verifica sintaxis shell/Python y pruebas de reporte
en pushes y pull requests. Los benchmarks remotos completos son manuales porque
requieren credenciales, red y tiempo considerable. Configure los secrets
`R2_ACCESS_KEY_ID` y `R2_SECRET_ACCESS_KEY`; las variables opcionales son
`R2_BUCKET`, `R2_ENDPOINT` y `R2_REGION`. El job instala Java 25, prepara las
dependencias, ejecuta smoke y los escenarios seleccionados, y publica los CSV como
artefacto.

Los runners hospedados por GitHub no garantizan hardware estable. Para cifras
comparables use una clase de runner constante o un runner dedicado autohospedado.
