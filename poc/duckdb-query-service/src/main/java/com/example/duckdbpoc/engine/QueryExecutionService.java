package com.example.duckdbpoc.engine;

import com.example.duckdbpoc.config.DuckDbProperties;
import com.example.duckdbpoc.engine.QueryModels.Column;
import com.example.duckdbpoc.engine.QueryModels.QueryResult;
import com.example.duckdbpoc.engine.QueryModels.RunningQuery;
import com.example.duckdbpoc.engine.QueryModels.Timings;
import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import io.micrometer.core.instrument.Timer;
import jakarta.annotation.PreDestroy;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.ResultSetMetaData;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.Future;
import java.util.concurrent.RejectedExecutionException;
import java.util.concurrent.SynchronousQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Service;

/**
 * Executes queries on the embedded DuckDB instance with admission control, timeouts and cancellation.
 *
 * <h2>Why a dedicated platform-thread pool?</h2>
 * DuckDB runs queries in native code reached through JNI. A virtual thread that blocks inside a JNI call
 * <em>pins</em> its carrier thread, so running DuckDB calls directly on (virtual) request threads would let
 * a handful of slow queries starve the whole web tier. Queries therefore run on a fixed pool of
 * {@code max-concurrent-queries} platform threads, behind a bounded queue:
 * <ul>
 *   <li>at most {@code max-concurrent-queries} queries execute at once (DuckDB parallelises each one across
 *       {@code threads} workers; running more at once only time-slices the same cores and multiplies
 *       peak memory),</li>
 *   <li>up to {@code queue-capacity} queries wait; beyond that the request fails fast with HTTP 429 instead
 *       of piling up and exhausting memory,</li>
 *   <li>the timeout covers queue wait + execution; on expiry the DuckDB statement is cancelled
 *       ({@link Statement#cancel()} interrupts the native query).</li>
 * </ul>
 */
@Service
public class QueryExecutionService {

    private static final Logger log = LoggerFactory.getLogger(QueryExecutionService.class);

    private final DuckDbEngine engine;
    private final SqlGuard guard;
    private final DuckDbProperties props;
    private final ThreadPoolExecutor pool;
    private final Map<String, Running> running = new ConcurrentHashMap<>();
    private final AtomicInteger queued = new AtomicInteger();
    private final MeterRegistry registry;
    private final Counter rejected;
    private final Counter timeouts;

    public QueryExecutionService(DuckDbEngine engine, SqlGuard guard, MeterRegistry registry) {
        this.engine = engine;
        this.guard = guard;
        this.props = engine.properties();
        this.registry = registry;
        BlockingQueue<Runnable> queue = props.queueCapacity() == 0
                ? new SynchronousQueue<>() : new ArrayBlockingQueue<>(props.queueCapacity());
        AtomicInteger n = new AtomicInteger();
        this.pool = new ThreadPoolExecutor(props.maxConcurrentQueries(), props.maxConcurrentQueries(),
                0L, TimeUnit.MILLISECONDS, queue, r -> {
                    Thread t = new Thread(r, "duckdb-query-" + n.incrementAndGet());
                    t.setDaemon(true);
                    return t;
                }, new ThreadPoolExecutor.AbortPolicy());
        this.pool.prestartAllCoreThreads();
        this.rejected = Counter.builder("duckdb.queries.rejected").register(registry);
        this.timeouts = Counter.builder("duckdb.queries.timeouts").register(registry);
        Gauge.builder("duckdb.queries.active", running, Map::size).register(registry);
        Gauge.builder("duckdb.queries.queued", queued, AtomicInteger::get).register(registry);
    }

    public QueryResult execute(String sql, Integer maxRows, Integer timeoutSeconds) {
        return execute(sql, maxRows, timeoutSeconds, false);
    }

    /**
     * @param explain when true runs {@code EXPLAIN ANALYZE} on the (validated) query and returns the plan.
     */
    public QueryResult execute(String sql, Integer maxRows, Integer timeoutSeconds, boolean explain) {
        int rows = clamp(maxRows, props.defaultMaxRows(), props.hardMaxRows());
        Duration timeout = timeoutSeconds == null ? props.defaultTimeout()
                : Duration.ofSeconds(Math.min(timeoutSeconds, props.maxTimeout().toSeconds()));
        String queryId = UUID.randomUUID().toString();
        long submittedAt = System.nanoTime();
        long deadline = submittedAt + timeout.toNanos();
        Running r = new Running(queryId, preview(sql));

        Future<QueryResult> future;
        try {
            queued.incrementAndGet();
            future = pool.submit(() -> {
                queued.decrementAndGet();
                return run(r, sql, rows, explain, submittedAt, deadline);
            });
        } catch (RejectedExecutionException e) {
            queued.decrementAndGet();
            rejected.increment();
            throw new QueryRejectedException("Too many concurrent queries: " + props.maxConcurrentQueries()
                    + " running and " + props.queueCapacity() + " queued. Retry later.");
        }
        try {
            QueryResult result = future.get(timeout.toMillis() + 2_000, TimeUnit.MILLISECONDS);
            record("success", submittedAt);
            return result;
        } catch (TimeoutException e) {
            r.cancel();
            future.cancel(true);
            timeouts.increment();
            record("timeout", submittedAt);
            throw new QueryTimeoutException("Query " + queryId + " exceeded timeout of " + timeout.toSeconds() + "s");
        } catch (ExecutionException e) {
            Throwable cause = e.getCause();
            record(cause instanceof QueryTimeoutException ? "timeout" : "error", submittedAt);
            if (cause instanceof RuntimeException re) {
                throw re;
            }
            throw new QueryExecutionException(cause.getMessage(), cause);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            r.cancel();
            throw new QueryExecutionException("Interrupted", e);
        }
    }

    private QueryResult run(Running r, String sql, int maxRows, boolean explain, long submittedAt, long deadline) {
        long startedAt = System.nanoTime();
        long remainingMs = (deadline - startedAt) / 1_000_000;
        if (remainingMs <= 0) {
            timeouts.increment();
            throw new QueryTimeoutException("Query " + r.queryId + " timed out while queued");
        }
        running.put(r.queryId, r);
        try (Connection c = engine.newConnection()) {
            guard.validate(c, sql);
            try (Statement st = c.createStatement()) {
                r.statement.set(st);
                st.setQueryTimeout((int) Math.max(1, Math.ceil(remainingMs / 1000.0)));
                st.setMaxRows(maxRows + 1);
                String toRun = explain ? "EXPLAIN ANALYZE " + sql : sql;
                long execStart = System.nanoTime();
                try (ResultSet rs = st.executeQuery(toRun)) {
                    long execEnd = System.nanoTime();
                    ResultSetMetaData md = rs.getMetaData();
                    int cols = md.getColumnCount();
                    List<Column> columns = new ArrayList<>(cols);
                    for (int i = 1; i <= cols; i++) {
                        columns.add(new Column(md.getColumnLabel(i), md.getColumnTypeName(i)));
                    }
                    List<List<Object>> data = new ArrayList<>();
                    boolean truncated = false;
                    while (rs.next()) {
                        if (data.size() == maxRows) {
                            truncated = true;
                            break;
                        }
                        List<Object> row = new ArrayList<>(cols);
                        for (int i = 1; i <= cols; i++) {
                            row.add(ValueConverter.toJson(rs.getObject(i)));
                        }
                        data.add(row);
                    }
                    long end = System.nanoTime();
                    return new QueryResult(r.queryId, "duckdb", columns, data, data.size(), truncated,
                            new Timings(ms(startedAt - submittedAt), ms(execEnd - execStart), ms(end - execEnd),
                                    ms(end - submittedAt)));
                }
            }
        } catch (SqlNotAllowedException e) {
            throw e;
        } catch (SQLException e) {
            if (r.cancelled || isInterrupt(e)) {
                throw new QueryTimeoutException("Query " + r.queryId + " was cancelled (timeout)");
            }
            throw new QueryExecutionException(e.getMessage(), e);
        } finally {
            running.remove(r.queryId);
        }
    }

    public Collection<RunningQuery> runningQueries() {
        return running.values().stream()
                .map(r -> new RunningQuery(r.queryId, r.sqlPreview, r.startedAt, r.cancelled ? "CANCELLING" : "RUNNING"))
                .toList();
    }

    public boolean cancel(String queryId) {
        Running r = running.get(queryId);
        if (r == null) {
            return false;
        }
        r.cancel();
        return true;
    }

    public Map<String, Object> poolStats() {
        return Map.of("maxConcurrent", props.maxConcurrentQueries(), "active", pool.getActiveCount(),
                "queued", pool.getQueue().size(), "queueCapacity", props.queueCapacity(),
                "completed", pool.getCompletedTaskCount(), "rejected", (long) rejected.count(),
                "timeouts", (long) timeouts.count());
    }

    @PreDestroy
    void shutdown() {
        running.values().forEach(Running::cancel);
        pool.shutdownNow();
    }

    private void record(String outcome, long submittedAt) {
        Timer.builder("duckdb.query").tag("outcome", outcome).publishPercentileHistogram()
                .register(registry).record(System.nanoTime() - submittedAt, TimeUnit.NANOSECONDS);
    }

    private static boolean isInterrupt(SQLException e) {
        String m = String.valueOf(e.getMessage()).toLowerCase();
        return m.contains("interrupt") || m.contains("cancel");
    }

    private static int clamp(Integer requested, int def, int max) {
        if (requested == null || requested <= 0) {
            return def;
        }
        return Math.min(requested, max);
    }

    private static long ms(long nanos) {
        return nanos / 1_000_000;
    }

    private static String preview(String sql) {
        String s = sql == null ? "" : sql.replaceAll("\\s+", " ").trim();
        return s.length() > 200 ? s.substring(0, 200) + "..." : s;
    }

    private static final class Running {
        final String queryId;
        final String sqlPreview;
        final long startedAt = System.currentTimeMillis();
        final AtomicReference<Statement> statement = new AtomicReference<>();
        volatile boolean cancelled;

        Running(String queryId, String sqlPreview) {
            this.queryId = queryId;
            this.sqlPreview = sqlPreview;
        }

        void cancel() {
            cancelled = true;
            Statement st = statement.get();
            if (st != null) {
                try {
                    st.cancel();
                } catch (SQLException e) {
                    log.debug("cancel failed for {}: {}", queryId, e.getMessage());
                }
            }
        }
    }
}
