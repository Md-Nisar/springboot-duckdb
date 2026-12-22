package com.example.duckdbpoc.direct;

import com.example.duckdbpoc.config.DirectDatabaseProperties;
import com.example.duckdbpoc.engine.QueryExecutionException;
import com.example.duckdbpoc.engine.QueryModels.Column;
import com.example.duckdbpoc.engine.QueryModels.QueryResult;
import com.example.duckdbpoc.engine.QueryModels.Timings;
import com.example.duckdbpoc.engine.QueryTimeoutException;
import com.example.duckdbpoc.engine.ValueConverter;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import jakarta.annotation.PreDestroy;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.ResultSetMetaData;
import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import org.springframework.stereotype.Service;

/**
 * Runs native SQL directly against MySQL / PostgreSQL (no DuckDB), as the baseline for Scenario C.
 *
 * <p>Connections are opened read-only and should use a database user with SELECT-only grants.
 */
@Service
public class DirectDatabaseService {

    private final Map<String, HikariDataSource> pools = new ConcurrentHashMap<>();
    private final DirectDatabaseProperties props;

    public DirectDatabaseService(DirectDatabaseProperties props) {
        this.props = props;
        props.targets().forEach((name, t) -> {
            HikariConfig cfg = new HikariConfig();
            cfg.setPoolName("direct-" + name);
            cfg.setJdbcUrl(t.jdbcUrl());
            cfg.setUsername(t.username());
            cfg.setPassword(t.password());
            cfg.setMaximumPoolSize(t.poolSize());
            cfg.setReadOnly(true);
            cfg.setInitializationFailTimeout(-1); // start even if the database is not up yet
            pools.put(name, new HikariDataSource(cfg));
        });
    }

    public Set<String> targets() {
        return pools.keySet();
    }

    public QueryResult execute(String target, String sql, Integer maxRows) {
        HikariDataSource ds = pools.get(target);
        if (ds == null) {
            throw new IllegalArgumentException("Unknown direct target '" + target + "', known: " + pools.keySet());
        }
        int limit = maxRows == null || maxRows <= 0 ? props.maxRows() : Math.min(maxRows, props.maxRows());
        long t0 = System.nanoTime();
        try (Connection c = ds.getConnection(); Statement st = c.createStatement()) {
            long acquired = System.nanoTime();
            st.setQueryTimeout((int) props.timeout().toSeconds());
            st.setMaxRows(limit + 1);
            try (ResultSet rs = st.executeQuery(sql)) {
                long executed = System.nanoTime();
                ResultSetMetaData md = rs.getMetaData();
                int cols = md.getColumnCount();
                List<Column> columns = new ArrayList<>();
                for (int i = 1; i <= cols; i++) {
                    columns.add(new Column(md.getColumnLabel(i), md.getColumnTypeName(i)));
                }
                List<List<Object>> rows = new ArrayList<>();
                boolean truncated = false;
                while (rs.next()) {
                    if (rows.size() == limit) {
                        truncated = true;
                        break;
                    }
                    List<Object> row = new ArrayList<>(cols);
                    for (int i = 1; i <= cols; i++) {
                        row.add(ValueConverter.toJson(rs.getObject(i)));
                    }
                    rows.add(row);
                }
                long end = System.nanoTime();
                return new QueryResult(UUID.randomUUID().toString(), "direct-" + target, columns, rows, rows.size(),
                        truncated, new Timings((acquired - t0) / 1_000_000, (executed - acquired) / 1_000_000,
                        (end - executed) / 1_000_000, (end - t0) / 1_000_000));
            }
        } catch (SQLTimeoutException e) {
            throw new QueryTimeoutException("Direct query timed out: " + e.getMessage());
        } catch (SQLException e) {
            throw new QueryExecutionException(e.getMessage(), e);
        }
    }

    @PreDestroy
    void close() {
        pools.values().forEach(HikariDataSource::close);
    }
}
