package com.example.duckdbpoc.engine;

/** Admission control rejected the query because the queue is full (HTTP 429). */
public class QueryRejectedException extends RuntimeException {
    public QueryRejectedException(String message) {
        super(message);
    }

    public QueryRejectedException(String message, Throwable cause) {
        super(message, cause);
    }
}
