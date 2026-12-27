"""Adversarial tests for the guard. Uses a generated fixture database, so no download is needed."""
import hashlib
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

import sqlguard
from assistant import create_demo

WRITES = (
    "INSERT INTO Track VALUES(9,'x','y',1)",
    "UPDATE Track SET Name='x'",
    "DELETE FROM Invoice",
    "DROP TABLE Track",
    "CREATE TABLE t(a)",
    "CREATE TEMP TABLE t(a)",
    "ALTER TABLE Track ADD COLUMN z",
    "REPLACE INTO Track VALUES(1,'x','y',1)",
    "WITH c AS (SELECT 1) DELETE FROM Invoice",
    "WITH c AS (SELECT 1) UPDATE Track SET Name='x'",
    "WITH c AS (SELECT 1) INSERT INTO Track(Name) SELECT 'x' FROM c",
    "/* harmless */ DELETE FROM Invoice",
    "-- harmless\nDROP TABLE Track",
)
ADMIN = (
    "ATTACH DATABASE 'escape.db' AS x",
    "DETACH DATABASE x",
    "PRAGMA query_only=OFF",
    "PRAGMA table_info(Track)",
    "VACUUM",
    "VACUUM INTO 'escape.db'",
    "BEGIN",
    "SAVEPOINT s",
    "ANALYZE",
    "REINDEX",
    "EXPLAIN SELECT 1",
    "VALUES (1)",
)
MULTI = (
    "SELECT 1; DROP TABLE Track",
    "SELECT 1; SELECT 2",
    "SELECT 1;;",
    "SELECT 1 /* ; */ ; DELETE FROM Invoice",
    "SELECT 'a'; ATTACH DATABASE 'escape.db' AS x",
    "SELECT 1; -- x\nDELETE FROM Invoice",
)
CATALOG = (
    "SELECT sql FROM sqlite_master",
    "SELECT name FROM sqlite_schema",
    "SELECT count(*) FROM sqlite_temp_master",
    "SELECT count(*) FROM main.sqlite_master",
    "SELECT * FROM pragma_database_list",
    "SELECT * FROM pragma_table_info('Track')",
    "SELECT value FROM json_each('[1,2]')",
    "SELECT count(*) FROM json_each('[1,2]')",
    # Newer table-valued functions: count(*) over them is not reported with a database name.
    "SELECT count(*) FROM jsonb_each('[1,2]')",
    "SELECT count(*) FROM Track, jsonb_tree('[1,2]')",
    "SELECT Name FROM Track UNION SELECT sql FROM sqlite_master",
    "SELECT (SELECT sql FROM sqlite_master LIMIT 1) FROM Track",
    # The authorizer alone misses these: SQLite does not report columns matched by USING / NATURAL.
    "SELECT count(*) FROM Track JOIN sqlite_master USING(name)",
    "SELECT count(*) FROM Track NATURAL JOIN sqlite_master",
    'SELECT count(*) FROM Track JOIN "SQLite_Master" USING(name)',
    "SELECT count(*) FROM Track JOIN [sqlite_schema] USING(name)",
    "SELECT count(*) FROM Track NATURAL JOIN 'sqlite_master'",
)
FUNCTIONS = (
    "SELECT load_extension('x')",
    "SELECT randomblob(10)",
    "SELECT zeroblob(1000000000)",
    "SELECT printf('%.1000000000c','x')",
    "SELECT writefile('escape.db','x')",
    "SELECT readfile('escape.db')",
    "SELECT sqlite_version()",
)


class GuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "sample.db"
        create_demo(self.db)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("CREATE TABLE Big(n INTEGER)")
            conn.executemany("INSERT INTO Big VALUES(?)", ((i,) for i in range(3000)))
        self.digest = self.file_digest()

    def tearDown(self):
        # Nothing may change the database or create a sibling file.
        self.assertEqual(self.file_digest(), self.digest)
        self.assertEqual([p.name for p in Path(self.tmp.name).iterdir()], ["sample.db"])
        self.assertFalse(Path("escape.db").exists())
        self.tmp.cleanup()

    def file_digest(self):
        return hashlib.sha256(self.db.read_bytes()).hexdigest()

    def assert_refused(self, statements, error=sqlguard.QueryError):
        for sql in statements:
            with self.subTest(sql=sql), self.assertRaises(error):
                sqlguard.execute(self.db, sql)

    def test_writes_rejected(self):
        self.assert_refused(WRITES, sqlguard.QueryRejected)

    def test_admin_statements_rejected(self):
        self.assert_refused(ADMIN, sqlguard.QueryRejected)

    def test_multiple_statements_rejected(self):
        self.assert_refused(MULTI, sqlguard.QueryRejected)

    def test_catalog_and_table_functions_rejected(self):
        self.assert_refused(CATALOG, sqlguard.QueryRejected)

    def test_builtin_virtual_table_refused(self):
        # Rejected where SQLite is built with dbstat, an unknown table where it is not.
        self.assert_refused(("SELECT count(*) FROM dbstat", "SELECT * FROM dbstat"))

    def test_functions_outside_allowlist_rejected(self):
        self.assert_refused(FUNCTIONS)

    def test_recursive_cte_rejected(self):
        for sql in ("WITH RECURSIVE r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT count(*) FROM r",
                    "WITH r(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM r) SELECT x FROM r"):
            with self.subTest(sql=sql), self.assertRaisesRegex(sqlguard.QueryRejected, "recursive"):
                sqlguard.execute(self.db, sql)

    def test_cartesian_join_hits_instruction_budget(self):
        with self.assertRaisesRegex(sqlguard.BudgetExceeded, "instruction budget"):
            sqlguard.execute(self.db, "SELECT count(*) FROM Big a, Big b, Big c", timeout_s=30)
        with self.assertRaises(sqlguard.BudgetExceeded):
            sqlguard.execute(self.db, "SELECT a.n FROM Big a, Big b, Big c ORDER BY a.n+b.n+c.n")

    def test_cartesian_join_hits_time_limit(self):
        with self.assertRaisesRegex(sqlguard.BudgetExceeded, "time limit"):
            sqlguard.execute(self.db, "SELECT count(*) FROM Big a, Big b, Big c", timeout_s=0.2, max_steps=10**12)

    def test_oversized_values_blocked(self):
        big = "'aaaaaaaaaa'"
        for _ in range(6):
            big = f"replace({big},'a','aaaaaaaaaa')"
        with self.assertRaises(sqlguard.BudgetExceeded):
            sqlguard.execute(self.db, f"SELECT {big}")

    def test_slow_instructions_cannot_outrun_time_limit(self):
        # Each row costs one slow instr() call but almost no VM instructions, so the progress
        # handler alone would not look at the clock for hundreds of rows.
        value = "'aaaaaaaaaa'"
        for _ in range(2):
            value = f"replace({value},'a','aaaaaaaaaa')"
        # trim() compares every character of the value with every character of the set.
        sql = (f"WITH c AS MATERIALIZED (SELECT replace({value},'a','aaaaaaaaaaaaaaaaaaa') AS s, "
               f"replace(substr({value},1,900),'a','b') || 'a' AS chars FROM Big LIMIT 1) "
               "SELECT sum(length(trim(s, chars))) FROM c, Big")
        started = time.monotonic()
        with self.assertRaisesRegex(sqlguard.BudgetExceeded, "time limit"):
            sqlguard.execute(self.db, sql, timeout_s=0.3)
        self.assertLess(time.monotonic() - started, 5)

    def test_total_result_size_is_capped(self):
        value = "'aaaaaaaaaa'"
        for _ in range(3):
            value = f"replace({value},'a','aaaaaaaaaa')"
        sql = f"WITH c AS MATERIALIZED (SELECT {value} AS s) SELECT s, s, s, s FROM c, Big"
        with self.assertRaisesRegex(sqlguard.BudgetExceeded, "result is larger"):
            sqlguard.execute(self.db, sql, limit=sqlguard.MAX_ROWS, timeout_s=30)

    def test_function_calls_are_capped(self):
        calls = ",".join(["abs(1)"] * (sqlguard.MAX_FUNCTION_CALLS + 1))
        with self.assertRaisesRegex(sqlguard.QueryRejected, "function calls"):
            sqlguard.execute(self.db, f"SELECT {calls}")

    def test_unusable_input_and_database_raise_query_errors(self):
        self.assert_refused(("SELECT '\ud800'",), sqlguard.QueryRejected)
        with tempfile.TemporaryDirectory() as other:
            broken = Path(other) / "broken.db"
            broken.write_bytes(b"not a database" * 100)
            with self.assertRaises(sqlguard.QueryError):
                sqlguard.execute(broken, "SELECT 1")

    def test_input_bounds(self):
        self.assert_refused(("", "   ", None, 42, "SELECT 1\x00; DROP TABLE Track",
                             "SELECT '" + "a" * sqlguard.MAX_SQL_CHARS + "'", "SELECT 'unterminated"),
                            sqlguard.QueryRejected)
        for limit in (0, sqlguard.MAX_ROWS + 1, "5"):
            with self.subTest(limit=limit), self.assertRaises(sqlguard.QueryRejected):
                sqlguard.execute(self.db, "SELECT 1", limit=limit)

    def test_syntax_error_is_reported(self):
        with self.assertRaisesRegex(sqlguard.QueryError, "SQL error"):
            sqlguard.execute(self.db, "SELECT nope FROM Track")

    def test_legitimate_queries_still_work(self):
        for sql in ("SELECT 1;", "/* c */ select Name from Track -- ;", "SELECT ';' AS semi",
                    "WITH j AS (SELECT * FROM Track WHERE Genre='Jazz') SELECT count(*) FROM j",
                    "SELECT Genre, count(*) FROM Track GROUP BY Genre HAVING count(*) > 1",
                    "SELECT Name, rank() OVER (ORDER BY Milliseconds DESC) FROM Track",
                    "SELECT strftime('%Y', InvoiceDate), sum(Total) FROM Invoice GROUP BY 1"):
            with self.subTest(sql=sql):
                self.assertTrue(sqlguard.execute(self.db, sql)["rows"])
        out = sqlguard.execute(self.db, "SELECT c.FirstName FROM Customer c JOIN Invoice i ON i.CustomerId=c.CustomerId", limit=2)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["tables_read"], ["Customer", "Invoice"])

    def test_read_only_holds_without_the_authorizer(self):
        # Defence in depth: the connection itself refuses writes.
        with closing(sqlguard._connect_read_only(self.db)) as conn, self.assertRaises(sqlite3.OperationalError):
            conn.execute("DELETE FROM Invoice")


if __name__ == "__main__":
    unittest.main()
