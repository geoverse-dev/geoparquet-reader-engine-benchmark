#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
matrix="${MATRIX:-config/osm/reader-matrix.json}"
python3 - "$matrix" <<'PY'
import json, sys
data=json.load(open(sys.argv[1]))
required={"duckdb","parquetry","parquet-java"}
assert set(data)==required, f"matrix keys must be {sorted(required)}"
for reader, versions in data.items():
    assert versions and len(versions)==len(set(versions)), f"{reader}: empty or duplicate versions"
print(json.dumps(data, indent=2))
PY
if [[ "${ALLOW_LARGE_RUN:-}" != 1 ]]; then
  echo "Matrix validated. Set ALLOW_LARGE_RUN=1 to create isolated builds." >&2
  exit 2
fi
echo "Version isolation is intentionally not automatic yet; see documented compatibility gap." >&2
exit 2
