package com.example.duckdbpoc.engine;

/** Query failed inside the engine (HTTP 422 for SQL errors). */
public class QueryExecutionException extends RuntimeException {
    public QueryExecutionException(String message) {
        super(message);
    }

    public QueryExecutionException(String message, Throwable cause) {
        super(message, cause);
    }
}
