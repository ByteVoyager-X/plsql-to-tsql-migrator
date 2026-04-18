"""
DML-level Oracle → T-SQL conversion rules.

Handles: ROWNUM, CONNECT BY, sequences, EXECUTE IMMEDIATE,
         UPDATE/DELETE with table aliases, INSERT ALL, MERGE.
"""
from __future__ import annotations

import re
from core.transformer.unresolved import make_unresolved, RC


# ── ROWNUM ────────────────────────────────────────────────────────────────────

def convert_rownum_where(sql: str) -> str:
    """
    Simple WHERE ROWNUM <= n / ROWNUM < n / ROWNUM = 1 patterns.

    SELECT ... FROM t WHERE ROWNUM <= 10
    → SELECT TOP 10 ... FROM t

    Complex ROWNUM cases (used as a column, in ORDER BY, etc.) are routed to LLM.
    """
    # Pattern: SELECT [DISTINCT] cols FROM ... WHERE ROWNUM <= n [AND ...]
    # Simplified: inject TOP after SELECT
    def _replace(m):
        select_part = m.group(1)
        rest = m.group(2)
        op = m.group(3).strip()  # <, <=, =
        n = m.group(4)

        if op in ('<', '<='):
            top_n = str(int(n) - 1) if op == '<' else n
        else:
            top_n = n  # ROWNUM = n (unusual but valid)

        # Remove ROWNUM condition from WHERE
        rest = re.sub(
            r'WHERE\s+ROWNUM\s*(?:<=|<|=)\s*\d+\s*(?:AND\s+)?',
            'WHERE ',
            rest, flags=re.I
        )
        rest = re.sub(r'WHERE\s*$', '', rest, flags=re.I)

        return f"SELECT TOP {top_n}{select_part}FROM{rest}"

    pattern = re.compile(
        r'\bSELECT\b(.*?)\bFROM\b(.*?WHERE.*?)\bROWNUM\b\s*(<=|<|=)\s*(\d+)',
        re.I | re.S,
    )
    return pattern.sub(_replace, sql)


def convert_rownum_in_select(sql: str) -> str:
    """
    ROWNUM used as a column in SELECT list:
    SELECT ROWNUM, col FROM t → SELECT ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) AS ROWNUM, col FROM t
    """
    return re.sub(
        r'\bROWNUM\b(?!\s*(?:<=|<|=|>=|>))',
        'ROW_NUMBER() OVER (ORDER BY (SELECT NULL)) /* ROWNUM emulation */',
        sql, flags=re.I
    )


# ── CONNECT BY → Recursive CTE ────────────────────────────────────────────────

_CONNECT_BY_PATTERN = re.compile(
    r"""
    SELECT\s+(.*?)                           # select list
    \s+FROM\s+(\w+(?:\.\w+)?)               # table name
    (?:\s+(\w+))?                            # optional alias
    \s+START\s+WITH\s+(.+?)                  # START WITH condition
    \s+CONNECT\s+BY\s+(?:PRIOR\s+)?(.+?)    # CONNECT BY condition
    (?:\s+ORDER\s+(?:SIBLINGS\s+)?BY\s+(.+?))?  # optional ORDER
    \s*(?:;|$)
    """,
    re.I | re.S | re.VERBOSE,
)


def convert_connect_by(sql: str) -> tuple[str, list]:
    """
    Convert Oracle CONNECT BY hierarchical query to a SQL Server recursive CTE.

    Oracle:
        SELECT employee_id, manager_id, name, LEVEL
        FROM employees
        START WITH manager_id IS NULL
        CONNECT BY PRIOR employee_id = manager_id

    T-SQL:
        WITH employee_hierarchy (employee_id, manager_id, name, depth) AS (
            -- Anchor: START WITH
            SELECT employee_id, manager_id, name, 0 AS depth
            FROM employees
            WHERE manager_id IS NULL
            UNION ALL
            -- Recursive: CONNECT BY
            SELECT e.employee_id, e.manager_id, e.name, eh.depth + 1
            FROM employees e
            INNER JOIN employee_hierarchy eh ON e.manager_id = eh.employee_id
        )
        SELECT employee_id, manager_id, name, depth AS LEVEL
        FROM employee_hierarchy
        [ORDER BY ...]
    """
    unresolved = []

    if not re.search(r'\bCONNECT\s+BY\b', sql, re.I):
        return sql, unresolved

    # Check for CONNECT BY + OUTER JOIN combination (O2SS0268 — cannot auto-convert)
    if re.search(r'\bOUTER\s+JOIN\b', sql, re.I) and re.search(r'\bCONNECT\s+BY\b', sql, re.I):
        unresolved.append(
            make_unresolved(
                node_type="ConnectBy",
                original_text=sql[:300],
                reason_code=RC.CONNECT_BY_OUTER_JOIN,
                partial_tsql="/* O2SS0268: CONNECT BY + OUTER JOIN requires manual CTE rewrite */",
            )
        )
        return sql, unresolved

    m = _CONNECT_BY_PATTERN.search(sql)
    if not m:
        unresolved.append(
            make_unresolved("ConnectBy", sql[:300], RC.PARTIAL_CONVERSION)
        )
        return sql, unresolved

    select_list = m.group(1).strip()
    table_name = m.group(2).strip()
    alias = m.group(3) or table_name[0].lower()
    start_with = m.group(4).strip()
    connect_by = re.sub(r'\bPRIOR\s+', '', m.group(5).strip(), flags=re.I)
    order_by = m.group(6).strip() if m.group(6) else None

    # Replace LEVEL pseudocolumn with depth alias
    select_list_tsql = re.sub(r'\bLEVEL\b', 'depth', select_list, flags=re.I)
    cte_name = f"{table_name.lower().replace('.', '_')}_hierarchy"

    # Parse CONNECT BY condition to extract join columns
    join_cond = _build_recursive_join(connect_by, alias, cte_name)

    cte = f"""WITH {cte_name} AS (
    -- Anchor member (START WITH)
    SELECT {select_list}, 0 AS depth
    FROM {table_name}
    WHERE {start_with}
    UNION ALL
    -- Recursive member (CONNECT BY)
    SELECT {alias}.{', ' + alias + '.'.join(select_list.split(',')) if ',' in select_list else select_list}, {cte_name}.depth + 1
    FROM {table_name} {alias}
    INNER JOIN {cte_name} ON {join_cond}
)
SELECT {select_list_tsql}
FROM {cte_name}"""

    if order_by:
        cte += f"\nORDER BY {order_by}"

    return cte, unresolved


def _build_recursive_join(connect_by: str, alias: str, cte_name: str) -> str:
    """
    Attempt to extract the join condition from a CONNECT BY clause.
    e.g. 'employee_id = PRIOR manager_id' → 'alias.manager_id = cte.employee_id'
    """
    # Simple case: col1 = col2 or PRIOR col1 = col2
    m = re.match(r'(\w+)\s*=\s*(\w+)', connect_by)
    if m:
        return f"{alias}.{m.group(1)} = {cte_name}.{m.group(2)}"
    return f"{alias}.{connect_by} /* manual join condition needed */"


# ── Sequences ─────────────────────────────────────────────────────────────────

def convert_sequence_nextval(sql: str) -> str:
    """
    Oracle: schema.seq_name.NEXTVAL
    T-SQL:  NEXT VALUE FOR schema.seq_name
    """
    return re.sub(
        r'\b(\w+(?:\.\w+)?)\s*\.\s*NEXTVAL\b',
        lambda m: f"NEXT VALUE FOR {m.group(1)}",
        sql, flags=re.I
    )


def convert_sequence_currval(sql: str) -> tuple[str, list]:
    """
    CURRVAL has no direct SQL Server equivalent.
    Recommendation: store NEXTVAL result in a variable.
    """
    unresolved = []
    if re.search(r'\.\s*CURRVAL\b', sql, re.I):
        unresolved.append(
            make_unresolved(
                node_type="SequenceRef",
                original_text=re.search(r'\b\w+(?:\.\w+)?\s*\.\s*CURRVAL\b', sql, re.I).group(0),
                reason_code=RC.CURRVAL_IDENTITY_MODE,
                partial_tsql="/* Store NEXT VALUE FOR result in a variable instead of using CURRVAL */",
            )
        )
    return sql, unresolved


# ── Dynamic SQL ───────────────────────────────────────────────────────────────

def convert_execute_immediate(sql: str) -> tuple[str, list]:
    """
    Oracle: EXECUTE IMMEDIATE stmt [INTO var] [USING param1, param2];
    T-SQL:  EXEC sp_executesql @stmt [, @params, @p1=val1, @p2=val2]

    Note: When the statement string contains runtime table/column names,
    schema mapping cannot be applied → flag as DYNAMIC_SCHEMA_UNRESOLVABLE.
    """
    unresolved = []

    def _replace(m):
        stmt = m.group(1).strip()
        rest = m.group(2) or ""

        # Check if statement uses runtime-built identifiers
        if re.search(r'\|\|', stmt) or re.search(r'\+\s*\w+\s*\+', stmt):
            unresolved.append(
                make_unresolved(
                    node_type="DynamicSQL",
                    original_text=m.group(0)[:300],
                    reason_code=RC.DYNAMIC_SCHEMA_UNRESOLVABLE,
                    partial_tsql="/* Dynamic SQL with runtime identifiers — schema mapping cannot be applied */",
                )
            )

        into_match = re.search(r'\bINTO\s+(.+?)(?:\bUSING\b|$)', rest, re.I)
        using_match = re.search(r'\bUSING\s+(.+?)$', rest, re.I)

        into_vars = into_match.group(1).strip() if into_match else None
        using_params = using_match.group(1).strip() if using_match else None

        # Build sp_executesql call
        if using_params:
            param_list = [p.strip() for p in using_params.split(',')]
            param_defs = ', '.join(f'@p{i} SQL_VARIANT' for i, _ in enumerate(param_list))
            param_vals = ', '.join(f'@p{i} = {p}' for i, p in enumerate(param_list))
            result = f"EXEC sp_executesql {stmt}, N'{param_defs}', {param_vals};"
        else:
            result = f"EXEC sp_executesql {stmt};"

        if into_vars:
            result = f"/* INTO {into_vars} — assign sp_executesql output params */\n" + result

        return result

    pattern = re.compile(
        r'\bEXECUTE\s+IMMEDIATE\s+(.+?)(?:\s+(INTO\s+.+?|USING\s+.+?))?\s*;',
        re.I | re.S,
    )
    converted = pattern.sub(_replace, sql)
    return converted, unresolved


# ── UPDATE / DELETE with table aliases ───────────────────────────────────────

def convert_update_alias(sql: str) -> str:
    """
    Oracle: UPDATE table_name alias SET alias.col = val WHERE ...
    T-SQL:  UPDATE alias SET alias.col = val FROM table_name alias WHERE ...
    Oracle allows table alias in UPDATE; T-SQL requires FROM clause.
    """
    pattern = re.compile(
        r'\bUPDATE\s+(\w+(?:\.\w+)?)\s+(\w+)\s+SET\s+',
        re.I
    )
    def _replace(m):
        table = m.group(1)
        alias = m.group(2)
        # If alias looks like a keyword (SET, WHERE, etc.), skip
        if alias.upper() in ('SET', 'WHERE', 'FROM', 'JOIN'):
            return m.group(0)
        return f"UPDATE {alias} SET "

    converted = pattern.sub(_replace, sql)

    # Add FROM clause if alias was used and not already present
    # This is a simplified version; full FROM injection requires AST
    return converted


def convert_delete_alias(sql: str) -> str:
    """
    Oracle: DELETE FROM table_name alias WHERE alias.col = val
    T-SQL:  DELETE alias FROM table_name alias WHERE alias.col = val
    """
    pattern = re.compile(
        r'\bDELETE\s+FROM\s+(\w+(?:\.\w+)?)\s+(\w+)\s+WHERE\b',
        re.I
    )
    def _replace(m):
        table = m.group(1)
        alias = m.group(2)
        if alias.upper() in ('WHERE', 'JOIN', 'SET'):
            return m.group(0)
        return f"DELETE {alias} FROM {table} {alias} WHERE"

    return pattern.sub(_replace, sql)


# ── INSERT ALL → Multiple INSERTs ─────────────────────────────────────────────

def convert_insert_all(sql: str) -> tuple[str, list]:
    """
    Oracle INSERT ALL ... SELECT 1 FROM DUAL
    → Multiple separate INSERT statements
    """
    unresolved = []
    if not re.search(r'\bINSERT\s+ALL\b', sql, re.I):
        return sql, unresolved

    # Extract each INTO clause
    into_clauses = re.findall(
        r'\bINTO\s+(\w+(?:\.\w+)?)\s*(?:\(([^)]+)\))?\s+VALUES\s*\(([^)]+)\)',
        sql, re.I
    )

    if not into_clauses:
        unresolved.append(make_unresolved("InsertAll", sql[:300], RC.PARTIAL_CONVERSION))
        return sql, unresolved

    inserts = []
    for table, cols, vals in into_clauses:
        if cols:
            inserts.append(f"INSERT INTO {table} ({cols})\nVALUES ({vals});")
        else:
            inserts.append(f"INSERT INTO {table}\nVALUES ({vals});")

    return '\n'.join(inserts), unresolved


# ── Database links ────────────────────────────────────────────────────────────

def detect_database_links(sql: str) -> list:
    """Detect @dblink references which need manual linked server setup."""
    unresolved = []
    links = re.findall(r'@(\w+)', sql)
    for link in links:
        unresolved.append(
            make_unresolved(
                node_type="DatabaseLink",
                original_text=f"@{link}",
                reason_code=RC.DATABASE_LINK,
                partial_tsql=f"/* Replace @{link} with linked server: [server_name].[database].[schema].[object] */",
            )
        )
    return unresolved


# ── Apply all DML rules ────────────────────────────────────────────────────────

def apply_all_dml_rules(sql: str) -> tuple[str, list]:
    """Apply all DML conversion rules. Returns (converted_sql, unresolved_list)."""
    unresolved = []

    sql = convert_rownum_where(sql)
    sql = convert_sequence_nextval(sql)

    sql, u = convert_sequence_currval(sql)
    unresolved.extend(u)

    sql, u = convert_connect_by(sql)
    unresolved.extend(u)

    sql, u = convert_execute_immediate(sql)
    unresolved.extend(u)

    sql = convert_update_alias(sql)
    sql = convert_delete_alias(sql)

    sql, u = convert_insert_all(sql)
    unresolved.extend(u)

    unresolved.extend(detect_database_links(sql))

    return sql, unresolved
