import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.Statement;
import java.util.Properties;

/**
 * Pre-installs DuckDB extensions into a directory so the runtime image works offline / air-gapped
 * (DuckDB otherwise downloads extensions from extensions.duckdb.org on first use).
 * Usage: java -cp duckdb_jdbc.jar InstallExtensions.java <extension_dir> ext1 ext2 ...
 */
public class InstallExtensions {
    public static void main(String[] args) throws Exception {
        Properties p = new Properties();
        p.setProperty("extension_directory", args[0]);
        try (Connection c = DriverManager.getConnection("jdbc:duckdb:", p); Statement st = c.createStatement()) {
            for (int i = 1; i < args.length; i++) {
                st.execute("INSTALL " + args[i]);
            }
            try (ResultSet rs = st.executeQuery(
                    "SELECT extension_name, extension_version, install_path FROM duckdb_extensions() WHERE installed")) {
                while (rs.next()) {
                    System.out.printf("%-16s %-12s %s%n", rs.getString(1), rs.getString(2), rs.getString(3));
                }
            }
        }
    }
}
