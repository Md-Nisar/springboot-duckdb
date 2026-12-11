package com.example.duckdbpoc.scenario;

import com.example.duckdbpoc.config.DuckDbProperties;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.springframework.core.io.ClassPathResource;
import org.springframework.stereotype.Component;
import org.yaml.snakeyaml.LoaderOptions;
import org.yaml.snakeyaml.Yaml;
import org.yaml.snakeyaml.constructor.SafeConstructor;

/**
 * Named, parameterised POC queries (Scenarios A, B, C) loaded from {@code scenarios.yml}.
 * Placeholders {@code ${name}} are resolved from request parameters, then from
 * {@code duckdb.variables}. Parameter values are restricted to a safe character set because they are
 * substituted into SQL text (paths / identifiers), never user free text.
 */
@Component
public class ScenarioCatalog {

    private static final Pattern PLACEHOLDER = Pattern.compile("\\$\\{([a-zA-Z0-9_]+)}");
    private static final Pattern SAFE_VALUE = Pattern.compile("[A-Za-z0-9_./:\\-=*]+");

    public record Scenario(String id, String group, String title, String description, String sql,
                           String directTarget, String directSql) {
    }

    private final Map<String, Scenario> scenarios = new LinkedHashMap<>();
    private final Map<String, String> defaults;

    public ScenarioCatalog(DuckDbProperties props) throws IOException {
        this.defaults = props.variables();
        try (InputStream in = new ClassPathResource("scenarios.yml").getInputStream()) {
            Map<String, Object> root = new Yaml(new SafeConstructor(new LoaderOptions())).load(in);
            @SuppressWarnings("unchecked")
            List<Map<String, Object>> list = (List<Map<String, Object>>) root.get("scenarios");
            for (Map<String, Object> m : list) {
                Scenario s = new Scenario((String) m.get("id"), (String) m.get("group"), (String) m.get("title"),
                        (String) m.get("description"), (String) m.get("sql"), (String) m.get("directTarget"),
                        (String) m.get("directSql"));
                scenarios.put(s.id(), s);
            }
        }
    }

    public List<Scenario> all() {
        return new ArrayList<>(scenarios.values());
    }

    public Optional<Scenario> find(String id) {
        return Optional.ofNullable(scenarios.get(id));
    }

    public String render(String template, Map<String, String> params) {
        Matcher m = PLACEHOLDER.matcher(template);
        StringBuilder sb = new StringBuilder();
        while (m.find()) {
            String key = m.group(1);
            String value = params.getOrDefault(key, defaults.get(key));
            if (value == null) {
                throw new IllegalArgumentException("Missing parameter '" + key + "'");
            }
            if (!SAFE_VALUE.matcher(value).matches()) {
                throw new IllegalArgumentException("Parameter '" + key + "' contains illegal characters");
            }
            m.appendReplacement(sb, Matcher.quoteReplacement(value));
        }
        m.appendTail(sb);
        return sb.toString();
    }
}
