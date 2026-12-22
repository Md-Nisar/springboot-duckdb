package com.example.duckdbpoc.config;

import java.time.Duration;
import java.util.Map;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.bind.DefaultValue;

/**
 * JDBC pools used to run the *same* query directly against MySQL/PostgreSQL, as a baseline for
 * DuckDB's federated scans (Scenario C "compare against direct database queries").
 */
@ConfigurationProperties(prefix = "direct")
public record DirectDatabaseProperties(
        @DefaultValue({}) Map<String, Target> targets,
        @DefaultValue("120s") Duration timeout,
        @DefaultValue("10000") int maxRows) {

    public record Target(String jdbcUrl, String username, String password,
                         @DefaultValue("8") int poolSize) {
    }
}
