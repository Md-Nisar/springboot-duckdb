package com.example.duckdbpoc.engine;

/** Query exceeded its timeout and was cancelled (HTTP 504). */
public class QueryTimeoutException extends RuntimeException {
    public QueryTimeoutException(String message) {
        super(message);
    }

    public QueryTimeoutException(String message, Throwable cause) {
        super(message, cause);
    }
}
