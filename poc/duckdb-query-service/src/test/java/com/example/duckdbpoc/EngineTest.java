package com.example.duckdbpoc;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.example.duckdbpoc.engine.QueryExecutionException;
import com.example.duckdbpoc.engine.QueryExecutionService;
import com.example.duckdbpoc.engine.QueryModels.QueryResult;
import com.example.duckdbpoc.engine.QueryRejectedException;
import com.example.duckdbpoc.engine.QueryTimeoutException;
import com.example.duckdbpoc.engine.SqlNotAllowedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

/**
 * Engine-level tests without external services: S3/MySQL/PostgreSQL are disabled, the sandbox is on and
 * only a temp directory with a small Parquet file is readable.
 */
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.NONE)
class EngineTest {

    static Path dataDir;

    @BeforeAll
    static void data() throws Exception {
        // created in @DynamicPropertySource below
    }

    @DynamicPropertySource
    static void props(DynamicPropertyRegistry r) throws Exception {
        dataDir = Files.createTempDirectory("duckdb-test-data");
        Path parquet = dataDir.resolve("t.parquet");
        try (var c = java.sql.DriverManager.getConnection("jdbc:duckdb:"); var st = c.createStatement()) {
            st.execute("COPY (SELECT range AS id, range % 7 AS k FROM range(100000)) TO '" + parquet + "' (FORMAT parquet)");
        }
        r.add("duckdb.allowed-directories[0]", () -> dataDir + "/");
        r.add("duckdb.allowed-directories[1]", () -> "s3://tpch/");
        r.add("duckdb.allowed-directories[2]", () -> "https://example.invalid/");
        r.add("duckdb.s3[0].enabled", () -> "false");
        r.add("duckdb.s3[1].enabled", () -> "false");
        r.add("duckdb.attach[0].enabled", () -> "false");
        r.add("duckdb.attach[1].enabled", () -> "false");
        r.add("duckdb.max-concurrent-queries", () -> "2");
        r.add("duckdb.queue-capacity", () -> "1");
        r.add("duckdb.threads", () -> "2");
        r.add("duckdb.memory-limit", () -> "1GB");
        r.add("direct.targets.postgres.jdbc-url", () -> "jdbc:postgresql://127.0.0.1:1/none");
        r.add("direct.targets.mysql.jdbc-url", () -> "jdbc:mysql://127.0.0.1:1/none");
    }

    @Autowired
    QueryExecutionService queries;

    @Test
    void readsParquetInAllowedDirectory() {
        QueryResult r = queries.execute("SELECT k, count(*) AS n FROM read_parquet('" + dataDir + "/t.parquet') GROUP BY k ORDER BY k",
                null, 30);
        assertThat(r.rowCount()).isEqualTo(7);
        assertThat(r.columns()).extracting("name").containsExactly("k", "n");
    }

    @Test
    void maxRowsTruncates() {
        QueryResult r = queries.execute("SELECT * FROM range(100)", 10, 30);
        assertThat(r.rowCount()).isEqualTo(10);
        assertThat(r.truncated()).isTrue();
    }

    @Test
    void rejectsNonSelectStatements() {
        for (String sql : List.of("DROP TABLE x", "CREATE TABLE x AS SELECT 1", "SET enable_external_access = true",
                "ATTACH 'x.duckdb'", "COPY (SELECT 1) TO '/tmp/x.csv'", "INSTALL spatial", "SELECT 1; SELECT 2",
                "PRAGMA version", "CALL dbgen(sf = 1)")) {
            assertThatThrownBy(() -> queries.execute(sql, null, 10)).as(sql).isInstanceOf(SqlNotAllowedException.class);
        }
    }

    @Test
    void rejectsDeniedFunctions() {
        for (String sql : List.of("SELECT * FROM postgres_execute('pg', 'DROP TABLE t')",
                "SELECT * FROM query('SELECT 42')", "SELECT getenv('HOME')", "SELECT * FROM duckdb_secrets()",
                "SELECT path FROM duckdb_databases()", "SELECT * FROM duckdb_external_file_cache()")) {
            assertThatThrownBy(() -> queries.execute(sql, null, 10)).as(sql).isInstanceOf(SqlNotAllowedException.class);
        }
    }

    @Test
    void sandboxBlocksFilesOutsideAllowedDirectories() {
        assertThatThrownBy(() -> queries.execute("SELECT * FROM read_csv('/etc/passwd')", null, 10))
                .isInstanceOf(QueryExecutionException.class).hasMessageContaining("disabled by configuration");
    }

    @Test
    void timeoutCancelsLongQuery() {
        long t0 = System.currentTimeMillis();
        assertThatThrownBy(() -> queries.execute(
                "SELECT count(*) FROM range(3000000000) a WHERE a.range % 7 = 3 AND hash(a.range) % 11 = 1", null, 2))
                .isInstanceOf(QueryTimeoutException.class);
        assertThat(System.currentTimeMillis() - t0).isLessThan(6000);
    }

    @Test
    void admissionControlRejectsWhenSaturated() throws Exception {
        // 2 running + 1 queued fit; further concurrent submissions must be rejected with QueryRejectedException.
        ExecutorService ex = Executors.newFixedThreadPool(6);
        List<Future<?>> fs = new ArrayList<>();
        for (int i = 0; i < 6; i++) {
            fs.add(ex.submit(() -> queries.execute("SELECT count(*) FROM range(2000000000) WHERE hash(range) % 13 = 1", null, 3)));
        }
        int rejected = 0;
        for (Future<?> f : fs) {
            try {
                f.get();
            } catch (java.util.concurrent.ExecutionException e) {
                if (e.getCause() instanceof QueryRejectedException) {
                    rejected++;
                }
            }
        }
        ex.shutdown();
        assertThat(rejected).isGreaterThanOrEqualTo(1);
    }
}
