package com.example.duckdbpoc.engine;

/** SQL rejected by the guard (HTTP 400). */
public class SqlNotAllowedException extends RuntimeException {
    public SqlNotAllowedException(String message) {
        super(message);
    }

    public SqlNotAllowedException(String message, Throwable cause) {
        super(message, cause);
    }
}
