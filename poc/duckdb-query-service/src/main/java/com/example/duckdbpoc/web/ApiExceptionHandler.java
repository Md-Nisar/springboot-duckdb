package com.example.duckdbpoc.web;

import com.example.duckdbpoc.engine.QueryExecutionException;
import com.example.duckdbpoc.engine.QueryRejectedException;
import com.example.duckdbpoc.engine.QueryTimeoutException;
import com.example.duckdbpoc.engine.SqlNotAllowedException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/** Maps engine failures to RFC 9457 problem details with meaningful HTTP status codes. */
@RestControllerAdvice
public class ApiExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(ApiExceptionHandler.class);

    @ExceptionHandler(SqlNotAllowedException.class)
    ProblemDetail notAllowed(SqlNotAllowedException e) {
        return problem(HttpStatus.BAD_REQUEST, "SQL rejected", e.getMessage());
    }

    @ExceptionHandler(IllegalArgumentException.class)
    ProblemDetail badRequest(IllegalArgumentException e) {
        return problem(HttpStatus.BAD_REQUEST, "Bad request", e.getMessage());
    }

    @ExceptionHandler(QueryRejectedException.class)
    ResponseEntity<ProblemDetail> rejected(QueryRejectedException e) {
        return ResponseEntity.status(HttpStatus.TOO_MANY_REQUESTS).header(HttpHeaders.RETRY_AFTER, "2")
                .body(problem(HttpStatus.TOO_MANY_REQUESTS, "Engine busy", e.getMessage()));
    }

    @ExceptionHandler(QueryTimeoutException.class)
    ProblemDetail timeout(QueryTimeoutException e) {
        return problem(HttpStatus.GATEWAY_TIMEOUT, "Query timeout", e.getMessage());
    }

    @ExceptionHandler(QueryExecutionException.class)
    ProblemDetail failed(QueryExecutionException e) {
        String msg = String.valueOf(e.getMessage());
        // Out-of-memory inside DuckDB is a capacity problem, not a client error.
        if (msg.contains("Out of Memory")) {
            log.warn("DuckDB out of memory: {}", msg);
            return problem(HttpStatus.SERVICE_UNAVAILABLE, "Engine out of memory", msg);
        }
        return problem(HttpStatus.UNPROCESSABLE_ENTITY, "Query failed", msg);
    }

    private static ProblemDetail problem(HttpStatus status, String title, String detail) {
        ProblemDetail pd = ProblemDetail.forStatusAndDetail(status, detail);
        pd.setTitle(title);
        return pd;
    }
}
