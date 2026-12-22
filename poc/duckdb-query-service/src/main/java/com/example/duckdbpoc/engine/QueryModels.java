package com.example.duckdbpoc.engine;

import io.swagger.v3.oas.annotations.media.Schema;
import jakarta.validation.constraints.NotBlank;
import java.util.List;

/** Request/response DTOs of the query API. */
public final class QueryModels {

    private QueryModels() {
    }

    @Schema(description = "An ad-hoc read-only SQL query in DuckDB dialect")
    public record QueryRequest(
            @NotBlank @Schema(example = "SELECT l_returnflag, count(*) FROM read_parquet('s3://tpch/sf1/parquet/lineitem.parquet') GROUP BY 1")
            String sql,
            @Schema(description = "Max rows returned (default/upper bound configured server side)", example = "1000")
            Integer maxRows,
            @Schema(description = "End-to-end timeout in seconds, including queue wait", example = "60")
            Integer timeoutSeconds) {
    }

    public record Column(String name, String type) {
    }

    public record Timings(long queuedMs, long executionMs, long fetchMs, long totalMs) {
    }

    @Schema(description = "Query result. 'truncated' is true when more rows existed than maxRows")
    public record QueryResult(
            String queryId,
            String engine,
            List<Column> columns,
            List<List<Object>> rows,
            int rowCount,
            boolean truncated,
            Timings timings) {
    }

    public record RunningQuery(String queryId, String sqlPreview, long startedAtEpochMs, String state) {
    }
}
