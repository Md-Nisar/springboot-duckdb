package com.example.duckdbpoc.engine;

import java.util.Map;
import org.springframework.boot.actuate.health.Health;
import org.springframework.boot.actuate.health.HealthIndicator;
import org.springframework.stereotype.Component;

/** Readiness: DuckDB answers and every configured ATTACH succeeded. */
@Component("duckdb")
public class DuckDbHealthIndicator implements HealthIndicator {

    private final DuckDbEngine engine;

    public DuckDbHealthIndicator(DuckDbEngine engine) {
        this.engine = engine;
    }

    @Override
    public Health health() {
        Map<String, String> attachments = engine.attachStatus();
        boolean attachOk = attachments.values().stream().allMatch("ATTACHED"::equals);
        Health.Builder b = engine.ping() ? (attachOk ? Health.up() : Health.status("DEGRADED")) : Health.down();
        return b.withDetail("attachments", attachments).withDetail("startupMs", engine.startupMillis()).build();
    }
}
