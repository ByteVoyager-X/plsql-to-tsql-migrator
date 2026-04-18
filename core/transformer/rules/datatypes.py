"""
Data type conversion rules: Oracle → SQL Server.

Each rule is a pure function (no side effects) that takes an oracle type
string + optional precision/scale and returns a T-SQL type string.
"""
from __future__ import annotations

import re
from core.parser.ast_nodes import DataTypeNode
from core.transformer.unresolved import make_unresolved, RC


def convert_datatype(node: DataTypeNode, ctx=None) -> tuple[str, DataTypeNode]:
    """
    Convert an Oracle DataTypeNode to its T-SQL equivalent.

    Returns (tsql_type_str, updated_node_with_tsql_type).
    If no mapping exists, returns an UnresolvedNode embedded in the DataTypeNode.
    """
    oracle = node.oracle_type.upper().strip()
    p = node.precision
    s = node.scale

    tsql = _map_type(oracle, p, s, ctx)

    if tsql is None:
        unresolved = make_unresolved(
            node_type="DataTypeNode",
            original_text=f"{oracle}({p},{s})" if p else oracle,
            reason_code=RC.INTERVAL_TYPE if "INTERVAL" in oracle else RC.UNKNOWN,
        )
        return (
            f"/* UNRESOLVED TYPE: {oracle} */ SQL_VARIANT",
            DataTypeNode(
                oracle_type=oracle,
                precision=p,
                scale=s,
                tsql_type="SQL_VARIANT",
                unresolved=unresolved,
            ),
        )

    return tsql, DataTypeNode(oracle_type=oracle, precision=p, scale=s, tsql_type=tsql)


def _map_type(oracle: str, p, s, ctx) -> str | None:
    # ── String types ──────────────────────────────────────────────────────────
    if oracle in ("VARCHAR2", "VARCHAR"):
        n = p or 255
        return f"VARCHAR({n})" if n <= 8000 else "VARCHAR(MAX)"

    if oracle == "NVARCHAR2":
        n = p or 255
        return f"NVARCHAR({n})" if n <= 4000 else "NVARCHAR(MAX)"

    if oracle == "CHAR":
        return f"CHAR({p or 1})"

    if oracle == "NCHAR":
        return f"NCHAR({p or 1})"

    if oracle in ("CLOB", "LONG"):
        return "VARCHAR(MAX)"

    if oracle == "NCLOB":
        return "NVARCHAR(MAX)"

    # ── Binary types ──────────────────────────────────────────────────────────
    if oracle == "BLOB":
        return "VARBINARY(MAX)"

    if oracle == "RAW":
        n = p or 16
        return f"VARBINARY({n})"

    if oracle == "LONG RAW":
        return "VARBINARY(MAX)"

    # ── Numeric types ─────────────────────────────────────────────────────────
    if oracle in ("NUMBER", "NUMERIC", "DECIMAL"):
        if p is None:
            return "FLOAT"   # NUMBER without precision → floating point
        if s is None or s == 0:
            if p <= 4:
                return "SMALLINT"
            elif p <= 9:
                return "INT"
            elif p <= 18:
                return "BIGINT"
            else:
                return f"DECIMAL({p})"
        return f"DECIMAL({p},{s})"

    if oracle in ("INTEGER", "INT"):
        return "INT"

    if oracle == "SMALLINT":
        return "SMALLINT"

    if oracle in ("FLOAT", "DOUBLE PRECISION"):
        return "FLOAT"

    if oracle == "REAL":
        return "REAL"

    if oracle == "BINARY_FLOAT":
        return "REAL"

    if oracle == "BINARY_DOUBLE":
        return "FLOAT"

    if oracle in ("BINARY_INTEGER", "PLS_INTEGER", "SIMPLE_INTEGER"):
        return "INT"

    if oracle == "NATURAL":
        return "INT"

    if oracle == "POSITIVE":
        return "INT"

    # ── Date / time types ─────────────────────────────────────────────────────
    if oracle == "DATE":
        # CRITICAL: Oracle DATE stores both date AND time. Use DATETIME2.
        return "DATETIME2"  # /* SEMANTIC_NOTE: Oracle DATE includes time component */

    if oracle.startswith("TIMESTAMP"):
        # TIMESTAMP(6) → DATETIME2(6), default DATETIME2(7)
        frac = p if p is not None else 7
        frac = min(frac, 7)  # SQL Server max is 7
        return f"DATETIME2({frac})"

    if oracle.startswith("TIMESTAMP WITH"):
        # WITH TIME ZONE / WITH LOCAL TIME ZONE → DATETIMEOFFSET
        frac = p if p is not None else 7
        return f"DATETIMEOFFSET({min(frac, 7)})"

    if oracle == "INTERVAL YEAR TO MONTH":
        return None  # O2SS0086 — unresolvable directly

    if oracle == "INTERVAL DAY TO SECOND":
        return None  # O2SS0086 — unresolvable directly

    # ── Boolean ───────────────────────────────────────────────────────────────
    if oracle == "BOOLEAN":
        return "BIT"

    # ── ROWID ─────────────────────────────────────────────────────────────────
    if oracle in ("ROWID", "UROWID"):
        # No SQL Server equivalent; use CHAR(18) as storage workaround
        return "CHAR(18) /* UNRESOLVED: ROWID has no SQL Server equivalent */"

    # ── XMLType ───────────────────────────────────────────────────────────────
    if oracle == "XMLTYPE":
        return "XML"

    return None


# ── Token-level regex substitution (for raw SQL strings) ──────────────────────

_TYPE_PATTERNS: list[tuple[re.Pattern, str]] = [
    # Order matters — more specific patterns first
    (re.compile(r"\bVARCHAR2\s*\((\d+)\s*BYTE\)", re.I), r"VARCHAR(\1)"),
    (re.compile(r"\bVARCHAR2\s*\((\d+)\s*CHAR\)", re.I), r"NVARCHAR(\1)"),
    (re.compile(r"\bVARCHAR2\s*\((\d+)\)", re.I), r"VARCHAR(\1)"),
    (re.compile(r"\bVARCHAR2\b", re.I), "VARCHAR(255)"),
    (re.compile(r"\bNVARCHAR2\s*\((\d+)\)", re.I), r"NVARCHAR(\1)"),
    (re.compile(r"\bNVARCHAR2\b", re.I), "NVARCHAR(255)"),
    (re.compile(r"\bNUMBER\s*\((\d+)\s*,\s*(\d+)\)", re.I), r"DECIMAL(\1,\2)"),
    (re.compile(r"\bNUMBER\s*\((\d+)\)", re.I), r"DECIMAL(\1)"),
    (re.compile(r"\bNUMBER\b", re.I), "FLOAT"),
    (re.compile(r"\bBINARY_INTEGER\b|\bPLS_INTEGER\b", re.I), "INT"),
    (re.compile(r"\bBOOLEAN\b", re.I), "BIT"),
    (re.compile(r"\bCLOB\b", re.I), "VARCHAR(MAX)"),
    (re.compile(r"\bNCLOB\b", re.I), "NVARCHAR(MAX)"),
    (re.compile(r"\bBLOB\b", re.I), "VARBINARY(MAX)"),
    (re.compile(r"\bRAW\s*\((\d+)\)", re.I), r"VARBINARY(\1)"),
    (re.compile(r"\bLONG\s+RAW\b", re.I), "VARBINARY(MAX)"),
    (re.compile(r"\bLONG\b", re.I), "VARCHAR(MAX)"),
    (re.compile(r"\bTIMESTAMP\s*\((\d+)\)\s+WITH\s+TIME\s+ZONE", re.I), r"DATETIMEOFFSET(\1)"),
    (re.compile(r"\bTIMESTAMP\s+WITH\s+TIME\s+ZONE\b", re.I), "DATETIMEOFFSET"),
    (re.compile(r"\bTIMESTAMP\s*\((\d+)\)", re.I), r"DATETIME2(\1)"),
    (re.compile(r"\bTIMESTAMP\b", re.I), "DATETIME2"),
    (re.compile(r"\bDATE\b", re.I), "DATETIME2 /* Oracle DATE includes time */"),
    (re.compile(r"\bXMLTYPE\b", re.I), "XML"),
    (re.compile(r"\bBINARY_FLOAT\b", re.I), "REAL"),
    (re.compile(r"\bBINARY_DOUBLE\b", re.I), "FLOAT"),
    (re.compile(r"\bINTEGER\b", re.I), "INT"),
]


def apply_type_regex(sql_text: str) -> str:
    """Apply all data type substitutions to a raw SQL string."""
    for pattern, replacement in _TYPE_PATTERNS:
        sql_text = pattern.sub(replacement, sql_text)
    return sql_text
