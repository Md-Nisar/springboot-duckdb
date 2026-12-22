package com.example.duckdbpoc.engine;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.example.duckdbpoc.config.DuckDbProperties;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.util.HashSet;
import java.util.Iterator;
import java.util.Locale;
import java.util.Set;
import java.util.stream.Collectors;
import org.springframework.stereotype.Component;

/**
 * Validates user-supplied SQL before execution, using DuckDB's own parser.
 *
 * <p>{@code json_serialize_sql()} only serialises SELECT statements, so anything else (DDL, DML,
 * SET, ATTACH, COPY, INSTALL, PRAGMA, CALL ...) is rejected without hand-written regexes. The serialised
 * AST is then walked to reject denied functions (e.g. {@code postgres_execute} which would run arbitrary
 * SQL on the source database, or {@code query()} which would evaluate an unchecked SQL string).
 *
 * <p>This is one layer of defence. The others are: the DuckDB sandbox (file access limited to allowed
 * directories, configuration locked), READ_ONLY attachments, and read-only database users.
 */
@Component
public class SqlGuard {

    static final int MAX_SQL_LENGTH = 100_000;

    private final ObjectMapper mapper = new ObjectMapper();
    private final Set<String> denied;

    public SqlGuard(DuckDbProperties props) {
        this.denied = props.deniedFunctions().stream()
                .map(s -> s.toLowerCase(Locale.ROOT)).collect(Collectors.toUnmodifiableSet());
    }

    public void validate(Connection connection, String sql) {
        if (sql == null || sql.isBlank()) {
            throw new SqlNotAllowedException("SQL must not be empty");
        }
        if (sql.length() > MAX_SQL_LENGTH) {
            throw new SqlNotAllowedException("SQL exceeds " + MAX_SQL_LENGTH + " characters");
        }
        JsonNode tree;
        try (PreparedStatement ps = connection.prepareStatement("SELECT json_serialize_sql(?::VARCHAR)")) {
            ps.setString(1, sql);
            try (ResultSet rs = ps.executeQuery()) {
                rs.next();
                tree = mapper.readTree(rs.getString(1));
            }
        } catch (SQLException e) {
            throw new SqlNotAllowedException("SQL could not be parsed: " + e.getMessage());
        } catch (Exception e) {
            throw new SqlNotAllowedException("SQL could not be validated: " + e.getMessage());
        }
        if (tree.path("error").asBoolean(false)) {
            String msg = tree.path("error_message").asText();
            if (msg.contains("Only SELECT statements")) {
                throw new SqlNotAllowedException("Only read-only SELECT queries are allowed");
            }
            throw new SqlNotAllowedException("SQL could not be parsed: " + msg);
        }
        JsonNode statements = tree.path("statements");
        if (statements.size() != 1) {
            throw new SqlNotAllowedException("Exactly one statement is allowed, got " + statements.size());
        }
        Set<String> functions = new HashSet<>();
        collectFunctionNames(statements, functions);
        for (String fn : functions) {
            if (denied.contains(fn)) {
                throw new SqlNotAllowedException("Function '" + fn + "' is not allowed");
            }
        }
    }

    private static void collectFunctionNames(JsonNode node, Set<String> out) {
        if (node.isObject()) {
            JsonNode fn = node.get("function_name");
            if (fn != null && fn.isTextual()) {
                out.add(fn.asText().toLowerCase(Locale.ROOT));
            }
            // table functions (FROM postgres_execute(...)) are serialised as TABLE_FUNCTION with a nested
            // FUNCTION expression, so a recursive walk covers both scalar and table functions.
            Iterator<JsonNode> it = node.elements();
            while (it.hasNext()) {
                collectFunctionNames(it.next(), out);
            }
        } else if (node.isArray()) {
            for (JsonNode child : node) {
                collectFunctionNames(child, out);
            }
        }
    }
}
