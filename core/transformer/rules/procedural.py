"""
Procedural PL/SQL → T-SQL conversion rules.

Handles: variable declarations, assignments, cursors, loops, exception
handlers, RAISE, DBMS_OUTPUT, and PRAGMA directives.
"""
from __future__ import annotations

import re
from core.transformer.unresolved import make_unresolved, RC


# ── Variable declarations ─────────────────────────────────────────────────────

# Oracle declares variables BEFORE BEGIN; T-SQL declares AFTER AS/BEGIN
# This regex captures a DECLARE block
_DECLARE_BLOCK = re.compile(
    r'(?s)(?:IS|AS)\s*\n(.*?)BEGIN',
    re.I,
)

def convert_assignment(sql: str) -> str:
    """
    Oracle: var := value;
    T-SQL:  SET @var = value;
    """
    # Variable assignment: name := value
    # Must not match => (used in arrow expressions)
    sql = re.sub(
        r'\b([a-zA-Z_][a-zA-Z0-9_]*)\s*:=\s*',
        lambda m: f"SET @{m.group(1)} = ",
        sql,
        flags=re.I,
    )
    return sql


def convert_variable_ref(sql: str) -> str:
    """
    In T-SQL, local variables must be prefixed with @.
    This is a best-effort heuristic — the parser-based visitor is more accurate.
    """
    # NOTE: Full variable prefixing requires knowing the declared variable names.
    # This stub is a placeholder; the AST visitor handles it properly.
    return sql


# ── PRAGMA directives ─────────────────────────────────────────────────────────

def detect_autonomous_transaction(sql: str) -> bool:
    """Returns True if the code contains PRAGMA AUTONOMOUS_TRANSACTION."""
    return bool(re.search(r'\bPRAGMA\s+AUTONOMOUS_TRANSACTION\b', sql, re.I))


def remove_pragma_directives(sql: str) -> tuple[str, list]:
    """
    Remove Oracle PRAGMA directives and return list of unresolved nodes
    for directives that need manual handling.
    """
    unresolved = []
    if detect_autonomous_transaction(sql):
        unresolved.append(
            make_unresolved(
                node_type="PragmaDirective",
                original_text="PRAGMA AUTONOMOUS_TRANSACTION",
                reason_code=RC.AUTONOMOUS_TRANSACTION,
                partial_tsql=(
                    "/* MANUAL REQUIRED: PRAGMA AUTONOMOUS_TRANSACTION\n"
                    "   Options: (1) Linked Server loopback with RPC=ON\n"
                    "            (2) Move to application-layer audit logging\n"
                    "            (3) Use SERVICE BROKER for async execution */"
                ),
            )
        )
    # Remove all PRAGMA lines from output (they are Oracle-only)
    sql = re.sub(r'\bPRAGMA\s+\w+[^;]*;', '', sql, flags=re.I)
    return sql, unresolved


# ── Exception handling ────────────────────────────────────────────────────────

# Map Oracle exception names → SQL Server error numbers / patterns
_EXCEPTION_MAP = {
    "NO_DATA_FOUND":          ("IF @@ROWCOUNT = 0", None),
    "DUP_VAL_ON_INDEX":       (None, "ERROR_NUMBER() = 2627"),
    "VALUE_ERROR":            (None, "ERROR_NUMBER() IN (245, 8115)"),
    "INVALID_NUMBER":         (None, "ERROR_NUMBER() IN (245, 8115)"),
    "ZERO_DIVIDE":            (None, "ERROR_NUMBER() = 8134"),
    "PROGRAM_ERROR":          (None, "ERROR_NUMBER() = 0"),
    "STORAGE_ERROR":          (None, "ERROR_NUMBER() = 701"),
    "TOO_MANY_ROWS":          (None, None),  # No direct equivalent
    "CURSOR_ALREADY_OPEN":    (None, None),
    "INVALID_CURSOR":         (None, None),
    "NOT_LOGGED_ON":          (None, None),
    "LOGIN_DENIED":           (None, None),
    "ACCESS_INTO_NULL":       (None, None),
    "COLLECTION_IS_NULL":     (None, None),
    "SUBSCRIPT_BEYOND_COUNT": (None, None),
    "SUBSCRIPT_OUTSIDE_LIMIT":(None, None),
    "SYS_INVALID_ROWID":      (None, None),
    "TIMEOUT_ON_RESOURCE":    (None, "ERROR_NUMBER() = 1222"),
    "OTHERS":                 (None, None),  # Catch-all
}


def convert_exception_block(oracle_exception_text: str) -> str:
    """
    Convert an Oracle EXCEPTION block to a T-SQL TRY...CATCH block.

    Input:  The body of the EXCEPTION block (after the EXCEPTION keyword).
    Output: T-SQL CATCH block content.
    """
    lines = []
    current_handler = []
    result_parts = []

    for line in oracle_exception_text.split('\n'):
        stripped = line.strip()
        if re.match(r'^WHEN\s+', stripped, re.I):
            if current_handler:
                result_parts.append('\n'.join(current_handler))
                current_handler = []
            # Parse WHEN <exception> THEN
            m = re.match(r'^WHEN\s+(\w+(?:\s+OR\s+\w+)*)\s+THEN\s*(.*)', stripped, re.I)
            if m:
                exc_name = m.group(1).strip().upper()
                after_then = m.group(2).strip()
                tsql_condition = _build_catch_condition(exc_name)
                if tsql_condition:
                    current_handler.append(f"IF {tsql_condition}")
                    current_handler.append("BEGIN")
                    if after_then:
                        current_handler.append(f"    {_convert_exception_body_line(after_then)}")
                else:
                    current_handler.append("-- WHEN " + exc_name)
                    if after_then:
                        current_handler.append(f"    {_convert_exception_body_line(after_then)}")
        else:
            if current_handler is not None:
                current_handler.append(f"    {_convert_exception_body_line(stripped)}" if stripped else "")

    if current_handler:
        result_parts.append('\n'.join(current_handler))

    return '\n'.join(result_parts)


def _build_catch_condition(exc_name: str) -> str | None:
    """Build a T-SQL IF condition inside a CATCH block for an Oracle exception."""
    if exc_name == "OTHERS":
        return None  # No condition needed — catch all
    info = _EXCEPTION_MAP.get(exc_name)
    if info:
        _, err_filter = info
        if err_filter:
            return err_filter
    return f"ERROR_NUMBER() = 0 /* Oracle: {exc_name} — no direct mapping */"


def _convert_exception_body_line(line: str) -> str:
    """Convert common patterns inside exception handler bodies."""
    # RAISE → THROW (re-raise current exception)
    line = re.sub(r'\bRAISE\s*;', 'THROW;', line, flags=re.I)
    # RAISE_APPLICATION_ERROR
    line = re.sub(
        r'\bRAISE_APPLICATION_ERROR\s*\(\s*(-?\d+)\s*,\s*(.+)\)',
        lambda m: f"THROW 50000, {m.group(2)}, 1",
        line, flags=re.I
    )
    return line


def convert_raise_application_error(sql: str) -> str:
    """RAISE_APPLICATION_ERROR(code, msg) → THROW 50000, msg, 1"""
    return re.sub(
        r'\bRAISE_APPLICATION_ERROR\s*\(\s*-?\d+\s*,\s*(.+?)\s*\)\s*;',
        lambda m: f"THROW 50000, {m.group(1)}, 1;",
        sql, flags=re.I
    )


# ── Cursor patterns ───────────────────────────────────────────────────────────

def convert_cursor_for_loop(cursor_name: str, body: str, query: str = "") -> str:
    """
    Oracle: FOR rec IN cursor_name LOOP ... END LOOP;
    T-SQL:  DECLARE @col1 type, @col2 type;
            DECLARE cur CURSOR FOR <query>;
            OPEN cur;
            FETCH NEXT FROM cur INTO @col1, @col2;
            WHILE @@FETCH_STATUS = 0
            BEGIN
                ...
                FETCH NEXT FROM cur INTO @col1, @col2;
            END
            CLOSE cur;
            DEALLOCATE cur;
    """
    safe_name = f"cur_{cursor_name.lower()}"
    template = f"""DECLARE {safe_name} CURSOR FOR
    {query or '/* [INSERT SELECT QUERY HERE] */'}
OPEN {safe_name};
FETCH NEXT FROM {safe_name} INTO /* [INTO variables] */;
WHILE @@FETCH_STATUS = 0
BEGIN
{body}
    FETCH NEXT FROM {safe_name} INTO /* [INTO variables] */;
END
CLOSE {safe_name};
DEALLOCATE {safe_name};"""
    return template


# ── Loop conversions ──────────────────────────────────────────────────────────

def convert_basic_loop(sql: str) -> str:
    """
    Oracle: LOOP ... EXIT WHEN cond; ... END LOOP;
    T-SQL:  WHILE 1=1 BEGIN ... IF cond BREAK; ... END
    """
    # Replace LOOP with WHILE 1=1 BEGIN and END LOOP; with END
    sql = re.sub(r'\bLOOP\b', 'WHILE 1=1\nBEGIN', sql, flags=re.I)
    sql = re.sub(r'\bEND\s+LOOP\s*;', 'END', sql, flags=re.I)
    sql = re.sub(r'\bEXIT\s+WHEN\s+(.+?);', r'IF \1 BREAK;', sql, flags=re.I)
    sql = re.sub(r'\bEXIT\s*;', 'BREAK;', sql, flags=re.I)
    return sql


def convert_while_loop(sql: str) -> str:
    """
    Oracle: WHILE cond LOOP ... END LOOP;
    T-SQL:  WHILE cond BEGIN ... END
    """
    sql = re.sub(r'\bWHILE\s+(.+?)\s+LOOP\b', r'WHILE \1\nBEGIN', sql, flags=re.I | re.S)
    sql = re.sub(r'\bEND\s+LOOP\s*;', 'END', sql, flags=re.I)
    return sql


def convert_for_numeric_loop(sql: str) -> str:
    """
    Oracle: FOR i IN 1..10 LOOP ... END LOOP;
    T-SQL:  DECLARE @i INT = 1; WHILE @i <= 10 BEGIN ... SET @i = @i + 1; END
    """
    def _replace(m):
        var = m.group(1).strip()
        reverse = bool(m.group(2))
        lower = m.group(3).strip()
        upper = m.group(4).strip()
        body = m.group(5)

        if reverse:
            return (
                f"DECLARE @{var} INT = {upper};\n"
                f"WHILE @{var} >= {lower}\nBEGIN\n"
                f"{body}\n"
                f"    SET @{var} = @{var} - 1;\nEND"
            )
        return (
            f"DECLARE @{var} INT = {lower};\n"
            f"WHILE @{var} <= {upper}\nBEGIN\n"
            f"{body}\n"
            f"    SET @{var} = @{var} + 1;\nEND"
        )

    pattern = re.compile(
        r'\bFOR\s+(\w+)\s+IN\s+(REVERSE\s+)?(\w+)\s*\.\.\s*(\w+)\s+LOOP(.*?)END\s+LOOP\s*;',
        re.I | re.S,
    )
    return pattern.sub(_replace, sql)


# ── DBMS_OUTPUT ───────────────────────────────────────────────────────────────

def convert_dbms_output(sql: str) -> str:
    """DBMS_OUTPUT.PUT_LINE(msg) → PRINT msg"""
    sql = re.sub(
        r'\bDBMS_OUTPUT\s*\.\s*PUT_LINE\s*\((.+?)\)\s*;',
        lambda m: f"PRINT {m.group(1)};",
        sql, flags=re.I | re.S
    )
    sql = re.sub(r'\bDBMS_OUTPUT\s*\.\s*PUT\s*\(', 'PRINT(', sql, flags=re.I)
    return sql


# ── NULL / IS NULL conversions ────────────────────────────────────────────────

def convert_is_null_patterns(sql: str) -> str:
    """These are identical in Oracle and SQL Server, but ensure Oracle-specific patterns are clean."""
    return sql


# ── Apply all procedural rules ────────────────────────────────────────────────

def apply_all_procedural_rules(sql: str) -> tuple[str, list]:
    """Apply all procedural conversion rules. Returns (sql, unresolved_list)."""
    sql, unresolved = remove_pragma_directives(sql)
    sql = convert_dbms_output(sql)
    sql = convert_raise_application_error(sql)
    sql = convert_for_numeric_loop(sql)
    sql = convert_while_loop(sql)
    sql = convert_basic_loop(sql)
    sql = convert_assignment(sql)
    return sql, unresolved
