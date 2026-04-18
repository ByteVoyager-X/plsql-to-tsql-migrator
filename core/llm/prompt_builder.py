"""
Structured prompt builder for LLM-based residual conversion.

Follows the Horizon (VLDB 2025) approach:
  - Pass original Oracle + partial T-SQL + reason codes + few-shot examples
  - Include inline SQL Server documentation for the target construct
  - temperature=0 for deterministic output
"""
from __future__ import annotations

from core.parser.ast_nodes import UnresolvedNode

# SQL Server documentation snippets for common unresolved constructs
_DOC_SNIPPETS = {
    "AUTONOMOUS_TRANSACTION": """
SQL Server has no PRAGMA AUTONOMOUS_TRANSACTION.
Options:
1. Linked Server loopback: CREATE LINKED SERVER [LS_SELF] WITH RPC=ON, then EXEC [LS_SELF].db..proc
2. Application-layer audit logging (recommended)
3. SERVICE BROKER for async execution
""",
    "CONNECT_BY_OUTER_JOIN": """
SQL Server recursive CTEs (WITH ... UNION ALL) cannot combine with OUTER JOIN directly.
Rewrite: perform the join inside the CTE recursion, or apply OUTER JOIN after the CTE.
""",
    "REGEXP_FUNCTION": """
SQL Server has no built-in REGEXP functions.
Options:
1. CLR assembly (.NET Regex) — requires EXTERNAL_ACCESS permission
2. LIKE with wildcards for simple patterns
3. STRING_SPLIT + custom logic
""",
    "INTERVAL_TYPE": """
SQL Server has no INTERVAL data type.
Use DATEDIFF/DATEADD to compute intervals:
  INTERVAL '3' MONTH → DATEADD(MONTH, 3, date_col)
  INTERVAL '5' DAY   → DATEADD(DAY, 5, date_col)
""",
    "CURRVAL_IDENTITY_MODE": """
SQL Server SEQUENCE has no CURRVAL equivalent.
Workaround: store the NEXT VALUE FOR result in a local variable:
  DECLARE @next_id INT = NEXT VALUE FOR dbo.my_seq;
  -- use @next_id where CURRVAL was used
""",
    "DATABASE_LINK": """
Oracle @dblink has no direct SQL Server equivalent.
Replace with Linked Server syntax:
  Oracle:      SELECT * FROM table@remote_db
  SQL Server:  SELECT * FROM [linked_server_name].[database].[schema].[table]
Or use OPENQUERY: SELECT * FROM OPENQUERY([linked_server], 'SELECT ...')
""",
}

# Key semantic rules always included in every prompt
_SEMANTIC_RULES = """
CRITICAL CONVERSION RULES (apply every time):
1. INSTR(str, sub, pos) → CHARINDEX(sub, str, pos)  [parameter order REVERSED]
2. Oracle DATE includes time component → use DATETIME2 in SQL Server
3. No column aliases in WHERE clauses (SQL Server restriction)
4. SEQUENCE.NEXTVAL → NEXT VALUE FOR dbo.seq_name
5. MOD(a,b) → a % b  [WARNING: differ for non-integer operands]
6. No FROM DUAL → omit the FROM clause entirely (SELECT 1+1)
7. := assignment → SET @var = value  [variables need @ prefix]
8. Implicit NULLs: Oracle and SQL Server handle NULL propagation similarly — check edge cases
9. All local variables need DECLARE @varname TYPE; before use
10. EXCEPTION block → wrapped in TRY...CATCH
"""


def build_residual_prompt(
    node: UnresolvedNode,
    object_name: str,
    partial_tsql_before: str,
    partial_tsql_after: str,
    few_shot_examples: list[dict],
    target_version: int = 2019,
) -> str:
    """
    Build a structured prompt for converting an unresolved Oracle construct.

    Args:
        node:                  The unresolved node to convert
        object_name:           Parent object (e.g. "hr.process_salary")
        partial_tsql_before:   Converted T-SQL context before the unresolved block
        partial_tsql_after:    Converted T-SQL context after the unresolved block
        few_shot_examples:     List of {"oracle": ..., "tsql": ..., "note": ...}
        target_version:        SQL Server target version (2016, 2019, 2022)

    Returns:
        Complete prompt string ready for LLM input.
    """
    parts = []

    # System instruction
    parts.append(
        "You are an expert Oracle PL/SQL to Microsoft SQL Server T-SQL converter.\n"
        "Convert ONLY the [UNRESOLVED] block below.\n"
        "Return ONLY the T-SQL replacement code — no explanations, no markdown fences.\n"
        "If you cannot convert it, output: -- [MANUAL_REVIEW_REQUIRED] followed by a brief reason.\n"
    )

    # Context header
    parts.append(f"--- OBJECT: {object_name}")
    parts.append(f"--- REASON NOT AUTO-CONVERTED: {node.reason_code}")
    parts.append(f"--- SQL SERVER VERSION: {target_version}")

    # Documentation snippet for this specific issue
    doc = _DOC_SNIPPETS.get(node.reason_code, "")
    if doc:
        parts.append(f"\n--- SQL SERVER DOCUMENTATION ---\n{doc.strip()}")

    # Semantic rules
    parts.append(f"\n--- CONVERSION RULES ---\n{_SEMANTIC_RULES.strip()}")

    # Few-shot examples
    if few_shot_examples:
        parts.append("\n--- SIMILAR CONVERTED EXAMPLES ---")
        for i, ex in enumerate(few_shot_examples[:3], 1):
            parts.append(f"\nExample {i}:")
            parts.append(f"Oracle:\n{ex['oracle']}")
            parts.append(f"T-SQL:\n{ex['tsql']}")
            if ex.get("note"):
                parts.append(f"Note: {ex['note']}")

    # Surrounding context
    if partial_tsql_before.strip():
        parts.append(
            f"\n--- ALREADY CONVERTED (before the unresolved block) ---\n"
            f"{partial_tsql_before[-500:]}"  # last 500 chars for context
        )

    # The unresolved block
    parts.append(f"\n--- [UNRESOLVED] ORACLE BLOCK ---\n{node.original_text}")

    if partial_tsql_after.strip():
        parts.append(
            f"\n--- ALREADY CONVERTED (after the unresolved block) ---\n"
            f"{partial_tsql_after[:300]}"  # first 300 chars for context
        )

    parts.append("\n--- YOUR T-SQL CONVERSION (code only): ---\n")

    return "\n".join(parts)


def build_full_object_prompt(
    oracle_sql: str,
    object_name: str,
    object_type: str,
    few_shot_examples: list[dict],
    target_version: int = 2019,
) -> str:
    """
    Build a prompt for full-object conversion (used when rule engine
    completely fails to parse the object).
    """
    few_shot_section = ""
    if few_shot_examples:
        examples = []
        for i, ex in enumerate(few_shot_examples[:2], 1):
            examples.append(f"Example {i} Oracle:\n{ex['oracle']}\n\nExample {i} T-SQL:\n{ex['tsql']}")
        few_shot_section = "\n--- EXAMPLES ---\n" + "\n\n".join(examples)

    return (
        f"You are an expert Oracle PL/SQL to SQL Server T-SQL converter.\n"
        f"Convert this Oracle {object_type} to T-SQL. Return ONLY the T-SQL code.\n\n"
        f"{_SEMANTIC_RULES}\n"
        f"{few_shot_section}\n\n"
        f"--- ORACLE {object_type}: {object_name} ---\n"
        f"{oracle_sql}\n\n"
        f"--- T-SQL CONVERSION (SQL Server {target_version}) ---\n"
    )
