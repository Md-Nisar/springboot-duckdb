package com.example.duckdbpoc.config;

import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.NotBlank;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.bind.DefaultValue;
import org.springframework.validation.annotation.Validated;

/**
 * All DuckDB engine settings. See {@code application.yml} for documented defaults.
 *
 * @param url                  JDBC URL. {@code jdbc:duckdb:} = private in-memory instance owned by this service.
 * @param threads              DuckDB worker threads (intra-query parallelism, shared by all concurrent queries).
 * @param memoryLimit          DuckDB buffer-manager limit (native memory, OUTSIDE the JVM heap).
 * @param tempDirectory        spill directory for larger-than-memory joins/aggregations/sorts.
 * @param maxTempDirectorySize cap for spill files.
 * @param extensionDirectory   where pre-installed extensions live (offline/air-gapped images).
 * @param allowExtensionInstall whether INSTALL / auto-install from extensions.duckdb.org is allowed at runtime.
 * @param extensions           extensions to LOAD at bootstrap.
 * @param sandbox              lock down file-system access + configuration after bootstrap.
 * @param allowedDirectories   path prefixes (local or s3://) readable when sandboxed.
 * @param deniedFunctions      functions rejected by the SQL guard (e.g. pass-through write functions).
 * @param maxConcurrentQueries admission control: queries executing at the same time.
 * @param queueCapacity        admission control: queries waiting; beyond this requests get HTTP 429.
 * @param defaultTimeout       default end-to-end timeout (queue wait + execution).
 * @param maxTimeout           upper bound a client may request.
 * @param defaultMaxRows       default rows returned to clients.
 * @param hardMaxRows          upper bound a client may request.
 * @param settings             extra global {@code SET key = value} applied at bootstrap.
 * @param s3                   S3 secrets (MinIO, AWS, ...), each optionally scoped to a bucket prefix.
 * @param attach               external databases attached at bootstrap (MySQL/PostgreSQL/...).
 * @param bootstrapSql         extra SQL executed at bootstrap (e.g. CREATE VIEW).
 * @param variables            template variables usable as ${name} in scenario SQL.
 */
@Validated
@ConfigurationProperties(prefix = "duckdb")
public record DuckDbProperties(
        @DefaultValue("jdbc:duckdb:") @NotBlank String url,
        @DefaultValue("4") @Min(1) int threads,
        @DefaultValue("4GB") @NotBlank String memoryLimit,
        @DefaultValue("/tmp/duckdb-spill") String tempDirectory,
        @DefaultValue("20GB") String maxTempDirectorySize,
        @DefaultValue("") String extensionDirectory,
        @DefaultValue("false") boolean allowExtensionInstall,
        @DefaultValue({"httpfs", "mysql", "postgres", "json", "parquet"}) List<String> extensions,
        @DefaultValue("true") boolean sandbox,
        @DefaultValue({}) List<String> allowedDirectories,
        @DefaultValue({"postgres_execute", "mysql_execute", "getenv", "duckdb_secrets", "which_secret",
                "read_blob", "read_text", "query", "query_table", "duckdb_settings", "current_setting",
                // duckdb_databases().path holds ATTACH connection strings, including passwords; the others
                // would show other callers' files, queries or resources in a shared instance
                "duckdb_databases", "duckdb_external_file_cache", "duckdb_logs", "duckdb_external_resources"})
        List<String> deniedFunctions,
        @DefaultValue("8") @Min(1) int maxConcurrentQueries,
        @DefaultValue("64") @Min(0) int queueCapacity,
        @DefaultValue("120s") Duration defaultTimeout,
        @DefaultValue("600s") Duration maxTimeout,
        @DefaultValue("10000") @Min(1) int defaultMaxRows,
        @DefaultValue("100000") @Min(1) int hardMaxRows,
        @DefaultValue({}) Map<String, String> settings,
        @DefaultValue({}) List<S3Secret> s3,
        @DefaultValue({}) List<AttachedDatabase> attach,
        @DefaultValue({}) List<String> bootstrapSql,
        @DefaultValue({}) Map<String, String> variables) {

    /**
     * An S3 (or S3-compatible) credential.
     *
     * @param provider {@code config} (explicit keys / anonymous when keys are blank) or
     *                 {@code credential_chain} (AWS SDK chain: env, profile, IMDS/instance role, IRSA).
     */
    public record S3Secret(
            @NotBlank String name,
            @DefaultValue("true") boolean enabled,
            @DefaultValue("config") String provider,
            String keyId,
            String secret,
            String sessionToken,
            @DefaultValue("us-east-1") String region,
            String endpoint,
            String urlStyle,
            Boolean useSsl,
            String scope) {
    }

    /**
     * An external database ATTACHed into DuckDB's catalog.
     *
     * @param type       {@code mysql}, {@code postgres}, {@code sqlite}, ...
     * @param connection libpq / MySQL key=value connection string. Never logged.
     */
    public record AttachedDatabase(
            @NotBlank String name,
            @DefaultValue("true") boolean enabled,
            @NotBlank String type,
            @NotBlank String connection,
            @DefaultValue("true") boolean readOnly) {
    }
}
