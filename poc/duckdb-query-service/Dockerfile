# syntax=docker/dockerfile:1
# Multi-stage build from source (needs internet: Maven Central + extensions.duckdb.org).
# For air-gapped builds use Dockerfile.prebuilt (see README).
FROM maven:3.9-eclipse-temurin-25 AS build
WORKDIR /src
COPY pom.xml .
RUN mvn -B -q dependency:go-offline
COPY src ./src
COPY docker ./docker
RUN mvn -B -q -DskipTests package \
 && mkdir -p /x && cd /x && jar xf /src/target/duckdb-query-service-0.1.0.jar BOOT-INF/lib \
 && java --enable-native-access=ALL-UNNAMED -cp "$(ls /x/BOOT-INF/lib/duckdb_jdbc-*.jar)" \
      /src/docker/InstallExtensions.java /opt/duckdb/extensions httpfs mysql postgres aws

FROM eclipse-temurin:25-jre AS runtime
# glibc-based image: the DuckDB JDBC native library is not published for musl/Alpine.
RUN groupadd -r app && useradd -r -g app -d /app app && mkdir -p /app /tmp/duckdb-spill && chown -R app:app /app /tmp/duckdb-spill
WORKDIR /app
COPY --from=build /opt/duckdb/extensions /opt/duckdb/extensions
COPY --from=build /src/target/duckdb-query-service-0.1.0.jar /app/app.jar
USER app
ENV DUCKDB_EXTENSION_DIR=/opt/duckdb/extensions \
    DUCKDB_ALLOW_EXTENSION_INSTALL=false \
    DUCKDB_TEMP_DIR=/tmp/duckdb-spill \
    JAVA_OPTS="-XX:MaxRAMPercentage=25 -XX:+UseG1GC -XX:+ExitOnOutOfMemoryError"
EXPOSE 8080
# --enable-native-access: DuckDB loads its native library via JNI; JDK 24+ warns (JEP 472) without it
# and a future JDK will deny it.
ENTRYPOINT ["sh", "-c", "exec java --enable-native-access=ALL-UNNAMED $JAVA_OPTS -jar /app/app.jar"]
