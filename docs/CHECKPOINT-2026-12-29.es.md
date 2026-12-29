# Cierre del benchmark OSM controlado — 29 de diciembre de 2026

[English](CHECKPOINT-2026-12-29.md)

La implementación incluye medición HTTP Range controlada, perfiles explícitos
de lector, caché y transporte, snapshot fijado, fases frías y calientes
separadas, workloads de tiles, ejecución de matrices y reportes. Los comandos
de Overture siguen disponibles y su evidencia histórica recuperada está en
[`evidence/overture-202611`](../evidence/overture-202611/README.md).

La corrida global del 27–28 de diciembre completó 252 jobs sin fallos y con
9.894 comparaciones de validación coincidentes entre lectores. El reporte y
las tablas sanitizadas están en el repositorio
[`openplanetdata-geoparquet-optimization`](https://github.com/geoverse-dev/openplanetdata-geoparquet-optimization),
en `research/02-reader-benchmarks/reports/` y
`research/02-reader-benchmarks/evidence/runs/openplanetdata-osm-controlled-matrix-20261227/`.
Los árboles de ejecución completos y datasets pesados permanecen externos.

La corrida usó el commit base `de2ae82` con cambios sin commitear. Este cierre
preserva la implementación actual, pero no demuestra retrospectivamente una
huella exacta del código ejecutado. Los resultados corresponden al snapshot,
estado de caché y condiciones de red sintéticas registrados. Las políticas de
transporte del adaptador del benchmark no son cambios en Parquetry.

Adoptar una mejora del productor requiere la validación regional e independiente
del Track B y una decisión ADR-006. Este cierre no selecciona un nuevo layout.
