"""Run one untrusted SQL statement against a SQLite file without letting it change or escape anything.

Layers, each independent of the others:
1. Statement shape: a single statement that starts with SELECT or WITH.
2. Internal names (catalog tables, table-valued functions) are refused wherever they appear.
3. Connection: opened with mode=ro, PRAGMA query_only, no extensions, ATTACH limit of zero.
4. Authorizer: deny by default; only SELECT, reads of the database's own tables and listed functions.
5. Resource limits: wall-clock deadline, VM instruction budget, row, value-size, result-size,
   function-call and complexity limits.

A single SQLite instruction (one function call) cannot be interrupted, so the value-size and
function-call limits are what bound the work done between two checks of the deadline.
"""
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

MAX_SQL_CHARS = 10_000
MAX_ROWS = 1000
MAX_VALUE_BYTES = 100_000
MAX_RESULT_BYTES = 5_000_000
MAX_FUNCTION_CALLS = 40
DEFAULT_TIMEOUT_S = 2.0
DEFAULT_MAX_STEPS = 5_000_000
PROGRESS_EVERY = 1000
INTERNAL_NAMES = ("sqlite_", "pragma_", "json_each", "json_tree", "jsonb_each", "jsonb_tree")

ALLOWED_FUNCTIONS = frozenset({
    # aggregates
    "count", "sum", "avg", "min", "max", "total", "group_concat",
    # scalar
    "abs", "round", "coalesce", "ifnull", "nullif", "iif", "lower", "upper", "length",
    "substr", "substring", "instr", "trim", "ltrim", "rtrim", "replace", "like", "glob",
    # date and time
    "strftime", "date", "datetime", "julianday", "time",
    "current_date", "current_time", "current_timestamp",
    # window
    "row_number", "rank", "dense_rank", "lag", "lead", "ntile", "first_value", "last_value",
})

_SQLITE_LIMITS = (
    ("SQLITE_LIMIT_ATTACHED", 0),
    ("SQLITE_LIMIT_LENGTH", MAX_VALUE_BYTES),
    ("SQLITE_LIMIT_SQL_LENGTH", MAX_SQL_CHARS * 4),  # bytes; characters are checked separately
    ("SQLITE_LIMIT_COLUMN", 200),
    ("SQLITE_LIMIT_EXPR_DEPTH", 100),
    ("SQLITE_LIMIT_COMPOUND_SELECT", 20),
    ("SQLITE_LIMIT_FUNCTION_ARG", 32),
    ("SQLITE_LIMIT_LIKE_PATTERN_LENGTH", 200),
    ("SQLITE_LIMIT_TRIGGER_DEPTH", 0),
)


class QueryError(ValueError):
    """Base class. `kind` is a stable machine-readable category."""
    kind = "sql_error"


class QueryRejected(QueryError):
    """The statement is not allowed. It was not executed."""
    kind = "rejected"


class BudgetExceeded(QueryError):
    """The statement was aborted for using too much time, work or memory."""
    kind = "budget_exceeded"


def code_only(sql):
    """Return sql with comments and quoted text blanked, so structure can be checked safely."""
    out, i, n = [], 0, len(sql)
    closers = {"'": "'", '"': '"', "`": "`", "[": "]"}
    while i < n:
        ch = sql[i]
        if sql.startswith("--", i):
            end = sql.find("\n", i)
            i = n if end < 0 else end
            out.append(" ")
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
            out.append(" ")
        elif ch in closers:
            end = sql.find(closers[ch], i + 1)
            if end < 0:
                raise QueryRejected("Unterminated quoted text")
            i = end + 1
            out.append(" q ")
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def check_statement(sql):
    """Cheap structural checks before SQLite sees the text."""
    if not isinstance(sql, str) or not sql.strip():
        raise QueryRejected("Only SELECT queries accepted")
    if len(sql) > MAX_SQL_CHARS:
        raise QueryRejected("Query is too long")
    if "\x00" in sql:
        raise QueryRejected("Query contains a NUL character")
    try:
        sql.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise QueryRejected("Query is not valid Unicode text") from exc
    body = code_only(sql).strip()
    words = body.split(None, 1)
    first = words[0].split("(")[0].lower() if words else ""
    if first not in ("select", "with"):
        raise QueryRejected("Only SELECT queries accepted")
    if body.rstrip("; \t\r\n").count(";"):
        raise QueryRejected("Only one statement is allowed")
    # SQLite does not call the authorizer for columns matched by JOIN ... USING or NATURAL JOIN,
    # so catalog and table-valued-function names are also refused by name, quoted or not.
    lowered = sql.lower()
    for name in INTERNAL_NAMES:
        if name in lowered:
            raise QueryRejected(f"Not permitted: internal name '{name}'")


def _connect_read_only(path):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    return sqlite3.connect(uri, uri=True)


def readable_tables(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')").fetchall()
    return {name.lower() for (name,) in rows if not name.lower().startswith("sqlite_")}


def execute(path, sql, limit=100, timeout_s=DEFAULT_TIMEOUT_S, max_steps=DEFAULT_MAX_STEPS):
    """Validate and run sql. Returns columns, rows, truncated, tables_read and elapsed_ms."""
    check_statement(sql)
    if not isinstance(limit, int) or not 1 <= limit <= MAX_ROWS:
        raise QueryRejected(f"Row limit must be between 1 and {MAX_ROWS}")
    if not Path(path).is_file():
        raise QueryError("Database file not found")

    denied, tables_read, stop_reason = [], set(), []
    function_calls = 0
    with closing(_connect_read_only(path)) as conn:
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.enable_load_extension(False)
            allowed_tables = readable_tables(conn)
            # Built-in virtual tables (dbstat and the like) exist without appearing in the catalog.
            virtual_modules = {row[0].lower() for row in conn.execute("PRAGMA module_list")} - allowed_tables
        except sqlite3.Error as exc:
            raise QueryError(f"Cannot read database: {exc}") from exc
        for name, value in _SQLITE_LIMITS:
            conn.setlimit(getattr(sqlite3, name), value)

        deadline = time.monotonic() + timeout_s
        steps = 0

        def progress():
            nonlocal steps
            steps += PROGRESS_EVERY
            if steps > max_steps:
                stop_reason.append(f"instruction budget of {max_steps} exceeded")
                return 1
            if time.monotonic() > deadline:
                stop_reason.append(f"time limit of {timeout_s:g}s exceeded")
                return 1
            return 0

        def authorize(action, arg1, arg2, db_name, source):
            nonlocal function_calls
            if action == sqlite3.SQLITE_SELECT:
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_READ:
                table = (arg1 or "").lower()
                internal = table.startswith(INTERNAL_NAMES) or table in virtual_modules
                # SQLite reports count(*) over a table or CTE with no database name and no column.
                row_count_only = db_name is None and not arg2
                if not internal and db_name != "temp" and (row_count_only or table in allowed_tables):
                    if table in allowed_tables:
                        tables_read.add(arg1)
                    return sqlite3.SQLITE_OK
                denied.append(f"read of {arg1}")
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in ALLOWED_FUNCTIONS:
                function_calls += 1
                if function_calls <= MAX_FUNCTION_CALLS:
                    return sqlite3.SQLITE_OK
                denied.append(f"more than {MAX_FUNCTION_CALLS} function calls")
                return sqlite3.SQLITE_DENY
            if action == sqlite3.SQLITE_FUNCTION:
                denied.append(f"function {arg2}")
            elif action == getattr(sqlite3, "SQLITE_RECURSIVE", 33):
                denied.append("recursive query")
            else:
                denied.append(f"operation code {action}")
            return sqlite3.SQLITE_DENY

        def expire():
            stop_reason.append(f"time limit of {timeout_s:g}s exceeded")
            conn.interrupt()

        conn.set_progress_handler(progress, PROGRESS_EVERY)
        conn.set_authorizer(authorize)
        # The progress handler counts instructions, and a few slow instructions can run for minutes
        # before it is next called. The watchdog stops the statement at the next loop step instead.
        watchdog = threading.Timer(timeout_s, expire)
        watchdog.daemon = True
        started = time.perf_counter()
        watchdog.start()
        try:
            cursor = conn.execute(sql)
            if cursor.description is None:
                raise QueryRejected("Statement returns no result set")
            columns = [c[0] for c in cursor.description]
            rows, size = [], 0
            while len(rows) <= limit:
                row = cursor.fetchone()
                if row is None:
                    break
                size += sum(len(v) if isinstance(v, (str, bytes)) else 8 for v in row)
                if size > MAX_RESULT_BYTES:
                    raise BudgetExceeded(f"Query aborted: result is larger than {MAX_RESULT_BYTES} bytes")
                rows.append(row)
            if time.monotonic() > deadline:
                raise BudgetExceeded(f"Query aborted: time limit of {timeout_s:g}s exceeded")
        except (sqlite3.Error, sqlite3.Warning) as exc:
            message = str(exc)
            if stop_reason:
                raise BudgetExceeded(f"Query aborted: {stop_reason[0]}") from exc
            if denied:
                raise QueryRejected(f"Not permitted: {denied[0]}") from exc
            if "too big" in message or "too large" in message:
                raise BudgetExceeded(f"Query aborted: {message}") from exc
            if "one statement" in message or "not authorized" in message or "prohibited" in message:
                raise QueryRejected(f"Not permitted: {message}") from exc
            raise QueryError(f"SQL error: {message}") from exc
        except MemoryError as exc:
            raise BudgetExceeded("Query aborted: out of memory") from exc
        finally:
            watchdog.cancel()
            watchdog.join()
            conn.set_authorizer(None)
            conn.set_progress_handler(None, 0)

    rows = [tuple(f"<{len(v)} bytes>" if isinstance(v, bytes) else v for v in row) for row in rows]
    return {
        "columns": columns,
        "rows": rows[:limit],
        "truncated": len(rows) > limit,
        "tables_read": sorted(tables_read),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }
