import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.Statement;
import java.util.Arrays;
import org.duckdb.DuckDBConnection;

/**
 * Measures DuckDB JDBC connection lifecycle costs on the current JVM (Java 25).
 * Run (from repo root, stack up, extensions pre-installed):
 *   java --enable-native-access=ALL-UNNAMED -cp <duckdb_jdbc.jar>:<postgresql.jar>:<mysql.jar> \
 *        benchmarks/jdbc/ConnectionOverhead.java <extension_dir>
 */
public class ConnectionOverhead {

    static double ms(long ns) {
        return ns / 1e6;
    }

    static String stats(double[] v) {
        Arrays.sort(v);
        return String.format("median=%.3f ms p95=%.3f ms min=%.3f ms (n=%d)", v[v.length / 2], v[(int) (v.length * 0.95)], v[0], v.length);
    }

    public static void main(String[] args) throws Exception {
        String extDir = args.length > 0 ? args[0] : "";
        String ext = extDir.isEmpty() ? "" : ";extension_directory=" + extDir;
        long t0 = System.nanoTime();
        DuckDBConnection root = (DuckDBConnection) DriverManager.getConnection("jdbc:duckdb:" + ext);
        System.out.printf("first connection (native library load + instance create): %.1f ms%n", ms(System.nanoTime() - t0));

        int n = 200;
        double[] inst = new double[n];
        for (int i = 0; i < n; i++) {
            long s = System.nanoTime();
            try (Connection c = DriverManager.getConnection("jdbc:duckdb:" + ext)) {
                inst[i] = ms(System.nanoTime() - s);
            }
        }
        System.out.println("new private in-memory instance (open+close): " + stats(inst));

        double[] dup = new double[2000];
        for (int i = 0; i < dup.length; i++) {
            long s = System.nanoTime();
            try (Connection c = root.duplicate()) {
                dup[i] = ms(System.nanoTime() - s);
            }
        }
        System.out.println("duplicate() on shared instance (open+close): " + stats(dup));

        double[] q = new double[2000];
        for (int i = 0; i < q.length; i++) {
            long s = System.nanoTime();
            try (Connection c = root.duplicate(); Statement st = c.createStatement(); ResultSet rs = st.executeQuery("SELECT 1")) {
                rs.next();
                q[i] = ms(System.nanoTime() - s);
            }
        }
        System.out.println("duplicate() + SELECT 1 + close: " + stats(q));

        try (Statement st = root.createStatement()) {
            for (String e : new String[] {"httpfs", "postgres", "mysql"}) {
                long s = System.nanoTime();
                st.execute("LOAD " + e);
                System.out.printf("LOAD %-9s %.1f ms%n", e, ms(System.nanoTime() - s));
            }
            long s = System.nanoTime();
            st.execute("ATTACH 'host=localhost port=5432 dbname=tpch user=duck_reader password=duck_reader' AS pg (TYPE postgres, READ_ONLY)");
            System.out.printf("ATTACH postgres: %.1f ms%n", ms(System.nanoTime() - s));
            s = System.nanoTime();
            st.execute("ATTACH 'host=127.0.0.1 port=3306 user=duck_reader password=duck_reader' AS my (TYPE mysql, READ_ONLY)");
            System.out.printf("ATTACH mysql: %.1f ms%n", ms(System.nanoTime() - s));
        }
        double[] pg = new double[200];
        for (int i = 0; i < pg.length; i++) {
            long s = System.nanoTime();
            try (Connection c = root.duplicate(); Statement st = c.createStatement();
                 ResultSet rs = st.executeQuery("SELECT * FROM pg.sf1.orders WHERE o_orderkey = 4000001")) {
                rs.next();
                pg[i] = ms(System.nanoTime() - s);
            }
        }
        System.out.println("DuckDB -> PostgreSQL point lookup (pooled pg connections): " + stats(pg));
        double[] pgd = new double[200];
        for (int i = 0; i < pgd.length; i++) {
            long s = System.nanoTime();
            try (Connection c = DriverManager.getConnection("jdbc:postgresql://localhost:5432/tpch", "duck_reader", "duck_reader")) {
                pgd[i] = ms(System.nanoTime() - s);
            }
        }
        System.out.println("PostgreSQL JDBC new physical connection (reference): " + stats(pgd));
        double[] myd = new double[200];
        for (int i = 0; i < myd.length; i++) {
            long s = System.nanoTime();
            try (Connection c = DriverManager.getConnection("jdbc:mysql://127.0.0.1:3306/sf1", "duck_reader", "duck_reader")) {
                myd[i] = ms(System.nanoTime() - s);
            }
        }
        System.out.println("MySQL JDBC new physical connection (reference): " + stats(myd));
        root.close();
    }
}
