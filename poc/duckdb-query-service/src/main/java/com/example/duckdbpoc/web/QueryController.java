package com.example.duckdbpoc.web;

import com.example.duckdbpoc.direct.DirectDatabaseService;
import com.example.duckdbpoc.engine.QueryExecutionService;
import com.example.duckdbpoc.engine.QueryModels.QueryRequest;
import com.example.duckdbpoc.engine.QueryModels.QueryResult;
import com.example.duckdbpoc.engine.QueryModels.RunningQuery;
import com.example.duckdbpoc.scenario.ScenarioCatalog;
import com.example.duckdbpoc.scenario.ScenarioCatalog.Scenario;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import jakarta.validation.Valid;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/v1")
public class QueryController {

    private final QueryExecutionService queries;
    private final ScenarioCatalog catalog;
    private final DirectDatabaseService direct;

    public QueryController(QueryExecutionService queries, ScenarioCatalog catalog, DirectDatabaseService direct) {
        this.queries = queries;
        this.catalog = catalog;
        this.direct = direct;
    }

    @Tag(name = "Query")
    @Operation(summary = "Run an ad-hoc read-only SQL query (DuckDB dialect) over S3, files and attached databases")
    @PostMapping("/query")
    public QueryResult query(@Valid @RequestBody QueryRequest req) {
        return queries.execute(req.sql(), req.maxRows(), req.timeoutSeconds());
    }

    @Tag(name = "Query")
    @Operation(summary = "EXPLAIN ANALYZE a query: shows pushed-down filters/projections, file/partition pruning and operator timings")
    @PostMapping("/query/explain")
    public QueryResult explain(@Valid @RequestBody QueryRequest req) {
        return queries.execute(req.sql(), 1000, req.timeoutSeconds(), true);
    }

    @Tag(name = "Query")
    @Operation(summary = "List queries currently executing")
    @GetMapping("/queries")
    public Collection<RunningQuery> running() {
        return queries.runningQueries();
    }

    @Tag(name = "Query")
    @Operation(summary = "Cancel a running query")
    @DeleteMapping("/queries/{queryId}")
    public ResponseEntity<Void> cancel(@PathVariable String queryId) {
        return queries.cancel(queryId) ? ResponseEntity.accepted().build() : ResponseEntity.notFound().build();
    }

    @Tag(name = "Scenarios")
    @Operation(summary = "List the POC scenarios (A: S3, B: local files, C: MySQL/PostgreSQL)")
    @GetMapping("/scenarios")
    public List<Scenario> scenarios() {
        return catalog.all();
    }

    @Tag(name = "Scenarios")
    @Operation(summary = "Run a scenario on DuckDB. Query parameters fill ${placeholders} (e.g. sf=sf1, src=s3)")
    @PostMapping("/scenarios/{id}/run")
    public QueryResult runScenario(@PathVariable String id, @RequestParam Map<String, String> params) {
        Scenario s = catalog.find(id).orElseThrow(() -> new IllegalArgumentException("Unknown scenario " + id));
        Integer maxRows = parseInt(params.remove("maxRows"));
        Integer timeout = parseInt(params.remove("timeoutSeconds"));
        boolean explain = Boolean.parseBoolean(params.remove("explain"));
        return queries.execute(catalog.render(s.sql(), params), maxRows, timeout, explain);
    }

    @Tag(name = "Scenarios")
    @Operation(summary = "Run the scenario's equivalent native SQL directly on MySQL/PostgreSQL (baseline, no DuckDB)")
    @PostMapping("/scenarios/{id}/direct")
    public QueryResult runScenarioDirect(@PathVariable String id, @RequestParam Map<String, String> params) {
        Scenario s = catalog.find(id).orElseThrow(() -> new IllegalArgumentException("Unknown scenario " + id));
        if (s.directSql() == null) {
            throw new IllegalArgumentException("Scenario " + id + " has no direct-database equivalent");
        }
        Integer maxRows = parseInt(params.remove("maxRows"));
        return direct.execute(s.directTarget(), catalog.render(s.directSql(), params), maxRows);
    }

    @Tag(name = "Direct")
    @Operation(summary = "Run native SQL directly on a configured database (mysql | postgres) for comparison")
    @PostMapping("/direct/{target}")
    public QueryResult direct(@PathVariable String target, @Valid @RequestBody QueryRequest req) {
        return direct.execute(target, req.sql(), req.maxRows());
    }

    @Tag(name = "Direct")
    @GetMapping("/direct")
    public Set<String> directTargets() {
        return direct.targets();
    }

    private static Integer parseInt(String s) {
        return s == null ? null : Integer.valueOf(s);
    }
}
