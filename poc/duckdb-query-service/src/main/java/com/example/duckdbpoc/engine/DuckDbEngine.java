package com.example.duckdbpoc.engine;

import com.example.duckdbpoc.config.DuckDbProperties;
import com.example.duckdbpoc.config.DuckDbProperties.AttachedDatabase;
import com.example.duckdbpoc.config.DuckDbProperties.S3Secret;
import jakarta.annotation.PreDestroy;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Collectors;
import org.duckdb.DuckDBConnection;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

/**
 * Owns the single embedded DuckDB database instance of this JVM.
 *
 * <p>Lifecycle:
 * <ol>
 *   <li>Open a <em>root</em> connection to a private in-memory instance ({@code jdbc:duckdb:}), with
 *       threads / memory_limit / temp_directory fixed at open time.</li>
 *   <li>Bootstrap: LOAD extensions, CREATE SECRETs for S3 endpoints, ATTACH external databases
 *       read-only, run optional bootstrap SQL.</li>
 *   <li>Sandbox: restrict file access to {@code allowed-directories}, disable external access and
 *       extension installation, then {@code lock_configuration} so that user SQL cannot undo it.</li>
 *   <li>Every query gets its own connection via {@link DuckDBConnection#duplicate()}: connections share
 *       the instance (thread pool, buffer manager, caches, secrets, attached catalogs) but each has its
 *       own transaction/statement state, so concurrent requests do not share a JDBC object.</li>
 * </ol>
 * The root connection is kept open for the lifetime of the service so the instance (and its warm caches)
 * survive between queries.
 */
@Component
public class DuckDbEngine {

    private static final Logger log = LoggerFactory.getLogger(DuckDbEngine.class);

    private final DuckDbProperties props;
    private final DuckDBConnection root;
    private final long startupMillis;
    private final Map<String, String> attachStatus = new ConcurrentHashMap<>();
    private final List<String> loadedExtensions = new ArrayList<>();

    public DuckDbEngine(DuckDbProperties props) throws Exception {
        this.props = props;
        long t0 = System.nanoTime();
        if (props.tempDirectory() != null && !props.tempDirectory().isBlank()) {
            Files.createDirectories(Path.of(props.tempDirectory()));
        }
        Properties p = new Properties();
        p.setProperty("threads", String.valueOf(props.threads()));
        p.setProperty("memory_limit", props.memoryLimit());
        if (props.tempDirectory() != null && !props.tempDirectory().isBlank()) {
            p.setProperty("temp_directory", props.tempDirectory());
            p.setProperty("max_temp_directory_size", props.maxTempDirectorySize());
        }
        if (!props.extensionDirectory().isBlank()) {
            p.setProperty("extension_directory", props.extensionDirectory());
        }
        p.setProperty("autoinstall_known_extensions", String.valueOf(props.allowExtensionInstall()));
        p.setProperty("autoload_known_extensions", "true");
        // Stream results from DuckDB instead of materialising the full result in native memory:
        // we stop reading after maxRows, so large results never need to be fully buffered.
        p.setProperty("jdbc_stream_results", "true");

        this.root = (DuckDBConnection) DriverManager.getConnection(props.url(), p);
        bootstrap();
        this.startupMillis = (System.nanoTime() - t0) / 1_000_000;
        log.info("DuckDB engine ready in {} ms (version={}, threads={}, memory_limit={}, sandbox={})",
                startupMillis, version(), props.threads(), props.memoryLimit(), props.sandbox());
    }

    private void bootstrap() throws SQLException {
        try (Statement st = root.createStatement()) {
            for (String ext : props.extensions()) {
                if (props.allowExtensionInstall()) {
                    st.execute("INSTALL " + identifier(ext));
                }
                st.execute("LOAD " + identifier(ext));
                loadedExtensions.add(ext);
            }
            for (Map.Entry<String, String> s : props.settings().entrySet()) {
                st.execute("SET " + identifier(s.getKey()) + " = " + literalOrBoolean(s.getValue()));
            }
            for (S3Secret s : props.s3()) {
                if (s.enabled()) {
                    st.execute(createSecretSql(s));
                    log.info("S3 secret '{}' registered (provider={}, endpoint={}, scope={})",
                            s.name(), s.provider(), s.endpoint() == null ? "aws-default" : s.endpoint(), s.scope());
                }
            }
            for (AttachedDatabase db : props.attach()) {
                if (db.enabled()) {
                    attach(st, db);
                }
            }
            for (String sql : props.bootstrapSql()) {
                st.execute(sql);
            }
            if (props.sandbox()) {
                if (!props.allowedDirectories().isEmpty()) {
                    String list = props.allowedDirectories().stream().map(DuckDbEngine::literal)
                            .collect(Collectors.joining(", ", "[", "]"));
                    st.execute("SET allowed_directories = " + list);
                }
                st.execute("SET enable_external_access = false");
                st.execute("SET autoinstall_known_extensions = false");
                st.execute("SET allow_community_extensions = false");
                st.execute("SET lock_configuration = true");
            }
        }
    }

    private void attach(Statement st, AttachedDatabase db) {
        String sql = "ATTACH " + literal(db.connection()) + " AS " + identifier(db.name())
                + " (TYPE " + identifier(db.type()) + (db.readOnly() ? ", READ_ONLY" : "") + ")";
        int attempts = 10;
        for (int i = 1; i <= attempts; i++) {
            try {
                st.execute(sql);
                attachStatus.put(db.name(), "ATTACHED");
                log.info("Attached {} database '{}' (read-only={})", db.type(), db.name(), db.readOnly());
                return;
            } catch (SQLException e) {
                // Never log the connection string: it contains credentials.
                attachStatus.put(db.name(), "FAILED: " + e.getMessage());
                log.warn("ATTACH of '{}' failed (attempt {}/{}): {}", db.name(), i, attempts, e.getMessage());
                sleep(3000);
            }
        }
    }

    static String createSecretSql(S3Secret s) {
        Map<String, String> opts = new LinkedHashMap<>();
        opts.put("TYPE", "s3");
        opts.put("PROVIDER", s.provider());
        if ("config".equalsIgnoreCase(s.provider())) {
            if (notBlank(s.keyId())) opts.put("KEY_ID", literal(s.keyId()));
            if (notBlank(s.secret())) opts.put("SECRET", literal(s.secret()));
            if (notBlank(s.sessionToken())) opts.put("SESSION_TOKEN", literal(s.sessionToken()));
        }
        if (notBlank(s.region())) opts.put("REGION", literal(s.region()));
        if (notBlank(s.endpoint())) opts.put("ENDPOINT", literal(s.endpoint()));
        if (notBlank(s.urlStyle())) opts.put("URL_STYLE", literal(s.urlStyle()));
        if (s.useSsl() != null) opts.put("USE_SSL", String.valueOf(s.useSsl()));
        if (notBlank(s.scope())) opts.put("SCOPE", literal(s.scope()));
        return "CREATE OR REPLACE SECRET " + identifier(s.name()) + " ("
                + opts.entrySet().stream().map(e -> e.getKey() + " " + e.getValue()).collect(Collectors.joining(", "))
                + ")";
    }

    /** A new connection on the shared instance. Caller must close it. */
    public Connection newConnection() throws SQLException {
        return root.duplicate();
    }

    public String version() {
        try (Statement st = root.createStatement(); ResultSet rs = st.executeQuery("SELECT version()")) {
            rs.next();
            return rs.getString(1);
        } catch (SQLException e) {
            return "unknown";
        }
    }

    /** Basic liveness check executed on a fresh connection. */
    public boolean ping() {
        try (Connection c = newConnection(); Statement st = c.createStatement();
             ResultSet rs = st.executeQuery("SELECT 1")) {
            return rs.next();
        } catch (SQLException e) {
            return false;
        }
    }

    /** Native memory currently held by DuckDB's buffer manager, by tag. */
    public Map<String, Long> memoryUsage() {
        Map<String, Long> out = new LinkedHashMap<>();
        try (Connection c = newConnection(); Statement st = c.createStatement();
             ResultSet rs = st.executeQuery(
                     "SELECT tag, memory_usage_bytes, temporary_storage_bytes FROM duckdb_memory() ORDER BY tag")) {
            long total = 0;
            long temp = 0;
            while (rs.next()) {
                out.put(rs.getString(1), rs.getLong(2));
                total += rs.getLong(2);
                temp += rs.getLong(3);
            }
            out.put("TOTAL", total);
            out.put("TEMPORARY_STORAGE", temp);
        } catch (SQLException e) {
            out.put("ERROR", -1L);
        }
        return out;
    }

    public long startupMillis() {
        return startupMillis;
    }

    public Map<String, String> attachStatus() {
        return Map.copyOf(attachStatus);
    }

    public List<String> loadedExtensions() {
        return List.copyOf(loadedExtensions);
    }

    public DuckDbProperties properties() {
        return props;
    }

    @PreDestroy
    public void close() throws SQLException {
        log.info("Closing DuckDB engine");
        root.close();
    }

    // ---- SQL literal helpers (bootstrap SQL is built from trusted configuration, still escape it) ----

    static String literal(String v) {
        return "'" + v.replace("'", "''") + "'";
    }

    static String identifier(String v) {
        if (!v.matches("[A-Za-z_][A-Za-z0-9_]*")) {
            throw new IllegalArgumentException("Invalid identifier in configuration: " + v);
        }
        return v;
    }

    private static String literalOrBoolean(String v) {
        if (v.equalsIgnoreCase("true") || v.equalsIgnoreCase("false") || v.matches("-?\\d+")) {
            return v;
        }
        return literal(v);
    }

    private static boolean notBlank(String s) {
        return s != null && !s.isBlank();
    }

    private static void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
