package com.example.duckdbpoc;

import com.example.duckdbpoc.config.DirectDatabaseProperties;
import com.example.duckdbpoc.config.DuckDbProperties;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.autoconfigure.jdbc.DataSourceAutoConfiguration;
import org.springframework.boot.context.properties.EnableConfigurationProperties;

/**
 * DuckDB query service POC.
 *
 * <p>DataSource auto-configuration is disabled on purpose: DuckDB is managed by
 * {@link com.example.duckdbpoc.engine.DuckDbEngine} (one embedded instance per JVM), and the
 * MySQL/PostgreSQL pools used for "direct" comparison queries are built explicitly.
 */
@SpringBootApplication(exclude = DataSourceAutoConfiguration.class)
@EnableConfigurationProperties({DuckDbProperties.class, DirectDatabaseProperties.class})
public class DuckDbQueryServiceApplication {

    public static void main(String[] args) {
        SpringApplication.run(DuckDbQueryServiceApplication.class, args);
    }
}
