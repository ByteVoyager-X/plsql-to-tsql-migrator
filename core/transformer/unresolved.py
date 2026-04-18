"""
Unresolved node tracking and tagging system.

Any Oracle construct the rule engine cannot deterministically convert is
wrapped in an UnresolvedNode with a structured reason code and severity.
These nodes are the inputs to the LLM layer (Stage 5) and the manual review
queue (Stage 7 report).
"""
from __future__ import annotations

from core.parser.ast_nodes import UnresolvedNode, UnresolvedSeverity

# ── Reason codes ───────────────────────────────────────────────────────────────

class RC:
    """Structured reason codes for unresolved nodes."""
    # Parse failures
    PARSE_FAILURE = "PARSE_FAILURE"

    # No direct T-SQL equivalent
    AUTONOMOUS_TRANSACTION = "AUTONOMOUS_TRANSACTION"       # PRAGMA AUTONOMOUS_TRANSACTION
    DATABASE_LINK = "DATABASE_LINK"                         # @dblink
    UTL_FILE = "UTL_FILE"                                   # UTL_FILE package
    UTL_HTTP = "UTL_HTTP"
    DBMS_SCHEDULER = "DBMS_SCHEDULER"
    DBMS_JOB = "DBMS_JOB"
    NESTED_TABLE_TYPE = "NESTED_TABLE_TYPE"
    VARRAY_TYPE = "VARRAY_TYPE"
    OBJECT_TYPE = "OBJECT_TYPE"
    INTERVAL_TYPE = "INTERVAL_TYPE"

    # Needs manual structural rewrite
    CONNECT_BY_OUTER_JOIN = "CONNECT_BY_OUTER_JOIN"         # O2SS0268
    CURRVAL_IDENTITY_MODE = "CURRVAL_IDENTITY_MODE"         # O2SS0217
    PIVOT_OPERATOR = "PIVOT_OPERATOR"                       # O2SS0561
    TABLE_FUNCTION = "TABLE_FUNCTION"                       # TABLE() expression
    ROWID_PSEUDOCOLUMN = "ROWID_PSEUDOCOLUMN"

    # Dynamic SQL with runtime identifiers
    DYNAMIC_SCHEMA_UNRESOLVABLE = "DYNAMIC_SCHEMA_UNRESOLVABLE"
    DYNAMIC_SQL_COMPLEX = "DYNAMIC_SQL_COMPLEX"

    # Regex-only functions (need CLR or workaround)
    REGEXP_FUNCTION = "REGEXP_FUNCTION"

    # Partially converted
    PARTIAL_CONVERSION = "PARTIAL_CONVERSION"

    # Unknown / generic
    UNKNOWN = "UNKNOWN"


# ── Severity mapping per reason code ──────────────────────────────────────────

_SEVERITY_MAP: dict[str, UnresolvedSeverity] = {
    RC.PARSE_FAILURE:                UnresolvedSeverity.CRITICAL,
    RC.AUTONOMOUS_TRANSACTION:       UnresolvedSeverity.CRITICAL,
    RC.DATABASE_LINK:                UnresolvedSeverity.CRITICAL,
    RC.UTL_FILE:                     UnresolvedSeverity.CRITICAL,
    RC.UTL_HTTP:                     UnresolvedSeverity.CRITICAL,
    RC.DBMS_SCHEDULER:               UnresolvedSeverity.HIGH,
    RC.DBMS_JOB:                     UnresolvedSeverity.HIGH,
    RC.NESTED_TABLE_TYPE:            UnresolvedSeverity.HIGH,
    RC.VARRAY_TYPE:                  UnresolvedSeverity.HIGH,
    RC.OBJECT_TYPE:                  UnresolvedSeverity.HIGH,
    RC.INTERVAL_TYPE:                UnresolvedSeverity.HIGH,
    RC.CONNECT_BY_OUTER_JOIN:        UnresolvedSeverity.HIGH,
    RC.CURRVAL_IDENTITY_MODE:        UnresolvedSeverity.HIGH,
    RC.PIVOT_OPERATOR:               UnresolvedSeverity.MEDIUM,
    RC.TABLE_FUNCTION:               UnresolvedSeverity.MEDIUM,
    RC.ROWID_PSEUDOCOLUMN:           UnresolvedSeverity.MEDIUM,
    RC.DYNAMIC_SCHEMA_UNRESOLVABLE:  UnresolvedSeverity.HIGH,
    RC.DYNAMIC_SQL_COMPLEX:          UnresolvedSeverity.MEDIUM,
    RC.REGEXP_FUNCTION:              UnresolvedSeverity.MEDIUM,
    RC.PARTIAL_CONVERSION:           UnresolvedSeverity.LOW,
    RC.UNKNOWN:                      UnresolvedSeverity.MEDIUM,
}


def make_unresolved(
    node_type: str,
    original_text: str,
    reason_code: str,
    partial_tsql: str = "",
) -> UnresolvedNode:
    severity = _SEVERITY_MAP.get(reason_code, UnresolvedSeverity.MEDIUM)
    return UnresolvedNode(
        node_type=node_type,
        original_text=original_text,
        reason_code=reason_code,
        severity=severity,
        partial_tsql=partial_tsql,
    )


def format_unresolved_comment(node: UnresolvedNode) -> str:
    """Render an unresolved node as a T-SQL inline comment block."""
    lines = [
        f"/* [UNRESOLVED:{node.reason_code}] severity={node.severity.value}",
        f"   Oracle: {node.original_text[:200]}",
    ]
    if node.partial_tsql:
        lines.append(f"   Partial T-SQL: {node.partial_tsql[:200]}")
    lines.append("   ACTION: Manual DBA review required */")
    return "\n".join(lines)
