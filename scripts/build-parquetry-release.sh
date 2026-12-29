#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="${PARQUETRY_RELEASE_VERSION:-1.0-RC7}"
SAFE_VERSION="${VERSION//[^A-Za-z0-9._-]/_}"
BUILD_DIR="$ROOT/java/target-parquetry-$SAFE_VERSION"
MAVEN_REPO="${PARQUETRY_RELEASE_M2:-$ROOT/.build/m2-parquetry-$SAFE_VERSION}"
DEFAULT_JAVA25="$HOME/.sdkman/candidates/java/25.0.2-tem"
if [[ -n "${JAVA25_HOME:-}" ]]; then
  export JAVA_HOME="$JAVA25_HOME"
elif [[ -x "$DEFAULT_JAVA25/bin/java" ]]; then
  export JAVA_HOME="$DEFAULT_JAVA25"
else
  export JAVA_HOME="${JAVA_HOME:-$DEFAULT_JAVA25}"
fi

if [[ ! -x "$JAVA_HOME/bin/java" ]]; then
  echo "JDK 25 not found at JAVA_HOME=$JAVA_HOME" >&2
  exit 2
fi

mkdir -p "$BUILD_DIR" "$MAVEN_REPO"

mvn -q -f "$ROOT/java/pom.xml" \
  -Dmaven.repo.local="$MAVEN_REPO" \
  -Dparquetry.version="$VERSION" \
  -Dbenchmark.build.directory="$BUILD_DIR" \
  -DskipTests package dependency:build-classpath \
  -Dmdep.outputFile="$BUILD_DIR/classpath.txt"

printf '%s\n' "$VERSION" >"$BUILD_DIR/parquetry-version.txt"
printf 'Parquetry release adapter: %s\n' "$VERSION"
printf 'Classes: %s\n' "$BUILD_DIR/classes"
printf 'Classpath: %s\n' "$BUILD_DIR/classpath.txt"
