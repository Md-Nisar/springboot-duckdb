package com.example.duckdbpoc.web;

import com.example.duckdbpoc.engine.DuckDbEngine;
import com.example.duckdbpoc.engine.QueryExecutionService;
import io.swagger.v3.oas.annotations.Operation;
import io.swagger.v3.oas.annotations.tags.Tag;
import java.lang.management.ManagementFactory;
import java.util.LinkedHashMap;
import java.util.Map;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@Tag(name = "Engine")
@RestController
@RequestMapping("/api/v1/engine")
public class EngineController {

    private final DuckDbEngine engine;
    private final QueryExecutionService queries;

    public EngineController(DuckDbEngine engine, QueryExecutionService queries) {
        this.engine = engine;
        this.queries = queries;
    }

    @Operation(summary = "Engine status: version, startup time, attachments, admission-control and memory statistics")
    @GetMapping("/status")
    public Map<String, Object> status() {
        var p = engine.properties();
        Runtime rt = Runtime.getRuntime();
        Map<String, Object> out = new LinkedHashMap<>();
        out.put("duckdbVersion", engine.version());
        out.put("javaVersion", Runtime.version().toString());
        out.put("engineStartupMs", engine.startupMillis());
        out.put("jvmUptimeMs", ManagementFactory.getRuntimeMXBean().getUptime());
        out.put("threads", p.threads());
        out.put("memoryLimit", p.memoryLimit());
        out.put("sandbox", p.sandbox());
        out.put("extensions", engine.loadedExtensions());
        out.put("attachments", engine.attachStatus());
        out.put("admission", queries.poolStats());
        out.put("duckdbMemoryBytes", engine.memoryUsage());
        out.put("jvmHeap", Map.of("usedBytes", rt.totalMemory() - rt.freeMemory(), "maxBytes", rt.maxMemory()));
        return out;
    }
}
