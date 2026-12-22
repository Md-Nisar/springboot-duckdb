#!/usr/bin/env bash
# Builds the jar and pre-installs DuckDB extensions on the host (JDK 25 + Maven required),
# then builds the image with Dockerfile.prebuilt. Use this when docker build has no internet access.
set -euo pipefail
cd "$(dirname "$0")"
mvn -B -q -DskipTests package
rm -rf target/x && mkdir -p target/x && (cd target/x && jar xf ../duckdb-query-service-0.1.0.jar BOOT-INF/lib)
java --enable-native-access=ALL-UNNAMED -cp "$(ls target/x/BOOT-INF/lib/duckdb_jdbc-*.jar)" \
  docker/InstallExtensions.java target/duckdb-extensions httpfs mysql postgres aws
docker build -f Dockerfile.prebuilt -t duckdb-query-service:0.1.0 .
