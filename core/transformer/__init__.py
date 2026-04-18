"""
Main transformation engine.

Orchestrates the full Oracle PL/SQL → T-SQL conversion pipeline:
  1. Schema mapping injection (TableRef/ColumnRef substitution)
  2. Data type conversion
  3. Function mapping
  4. Procedural conversion
  5. DML conversion
  6. Package flattening

All transformations operate on raw SQL text (post-ANTLR4 extraction).
The AST-based visitor handles the structure; rule modules handle token content.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Optional

from core.mapping import MappingRegistry
from core.parser.ast_nodes import MappingStatus, UnresolvedNode
from core.transformer.rules.datatypes import apply_type_regex
from core.transformer.rules.functions import apply_all_function_rules
from core.transformer.rules.procedural import apply_all_procedural_rules
from core.transformer.rules.dml import apply_all_dml_rules
from core.transformer.unresolved import format_unresolved_comment, RC, make_unresolved

logger = logging.getLogger(__name__)


@dataclass
class TransformResult:
    object_name: str
    object_type: str            # PROCEDURE, FUNCTION, TRIGGER, PACKAGE
    original_oracle: str
    converted_tsql: str
    unresolved_nodes: list[UnresolvedNode]
    schema: Optional[str]
    confidence: str             # HIGH, MEDIUM, LOW, MANUAL, BLOCKED
    rule_log: list[str]


class PlSqlTransformer:
    """
    Main transformer class. Accepts raw Oracle PL/SQL text and returns
    converted T-SQL with confidence score and unresolved node list.
    """

    def __init__(self, mapping: MappingRegistry, target_version: int = 2019):
        self.mapping = mapping
        self.target_version = target_version

    def transform(
        self,
        oracle_sql: str,
        object_name: str = "unknown",
        object_type: str = "PROCEDURE",
        schema: Optional[str] = None,
    ) -> TransformResult:
        """
        Run the full transformation pipeline on a single PL/SQL object.
        """
        unresolved: list[UnresolvedNode] = []
        rule_log: list[str] = []
        sql = oracle_sql

        # ── Step 1: Schema mapping substitution ───────────────────────────────
        sql, mapping_unresolved = self._apply_schema_mapping(sql, schema)
        unresolved.extend(mapping_unresolved)
        rule_log.append(f"schema_mapping: {len(mapping_unresolved)} unmapped identifiers")

        # ── Step 2: Data type conversion ──────────────────────────────────────
        sql = apply_type_regex(sql)
        rule_log.append("datatypes: applied")

        # ── Step 3: Function mapping ──────────────────────────────────────────
        sql, func_unresolved = apply_all_function_rules(sql)
        unresolved.extend(func_unresolved)
        rule_log.append(f"functions: {len(func_unresolved)} unresolved")

        # ── Step 4: Procedural conversion ─────────────────────────────────────
        sql, proc_unresolved = apply_all_procedural_rules(sql)
        unresolved.extend(proc_unresolved)
        rule_log.append(f"procedural: {len(proc_unresolved)} unresolved")

        # ── Step 5: DML conversion ─────────────────────────────────────────────
        sql, dml_unresolved = apply_all_dml_rules(sql)
        unresolved.extend(dml_unresolved)
        rule_log.append(f"dml: {len(dml_unresolved)} unresolved")

        # ── Step 6: Structural Oracle → T-SQL rewrites ────────────────────────
        sql = self._convert_procedure_structure(sql, object_name, object_type)
        rule_log.append("structure: applied")

        # ── Step 7: Clean up Oracle-only syntax ───────────────────────────────
        sql = self._cleanup_oracle_syntax(sql)
        rule_log.append("cleanup: applied")

        # ── Step 8: Embed unresolved comments ─────────────────────────────────
        # Critical unresolved nodes get inline comments in the output
        for node in unresolved:
            if node.severity.value in ("CRITICAL", "HIGH"):
                comment = format_unresolved_comment(node)
                sql = sql + f"\n\n{comment}"

        # ── Confidence scoring ─────────────────────────────────────────────────
        confidence = self._score_confidence(unresolved)

        return TransformResult(
            object_name=object_name,
            object_type=object_type,
            original_oracle=oracle_sql,
            converted_tsql=sql,
            unresolved_nodes=unresolved,
            schema=schema,
            confidence=confidence,
            rule_log=rule_log,
        )

    def _apply_schema_mapping(self, sql: str, schema: Optional[str]) -> tuple[str, list]:
        """
        Apply schema mapping to all table and column references in raw SQL.
        Uses regex to find identifiers; AST-based visitor is more accurate
        but this text-level pass handles the majority of cases.
        """
        unresolved = []

        # Find all table references: FROM table, JOIN table, INSERT INTO table, UPDATE table
        table_pattern = re.compile(
            r'\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)?)',
            re.I,
        )

        for m in table_pattern.finditer(sql):
            ref = m.group(1)
            parts = ref.split(".")
            if len(parts) == 2:
                tbl_schema, tbl_name = parts
            else:
                tbl_schema, tbl_name = schema, parts[0]

            result = self.mapping.resolve_table(tbl_schema, tbl_name)
            if result.status == MappingStatus.MAPPED:
                new_name = f"[{result.target_schema}].[{result.target_table}]"
                sql = sql.replace(ref, new_name)
            elif result.status == MappingStatus.UNMAPPED:
                unresolved.append(
                    make_unresolved(
                        node_type="TableRef",
                        original_text=ref,
                        reason_code="UNMAPPED_TABLE",
                    )
                )
                # Leave with annotation comment
                sql = sql.replace(
                    ref,
                    f"{ref} /* [UNMAPPED_TABLE: add to mapping CSV] */",
                    1,
                )

        return sql, unresolved

    def _convert_procedure_structure(
        self, sql: str, name: str, obj_type: str
    ) -> str:
        """Convert Oracle procedure/function header to T-SQL equivalent."""

        # Oracle: CREATE OR REPLACE PROCEDURE schema.name (...) IS/AS
        # T-SQL:  CREATE OR ALTER PROCEDURE [schema].[name] (...)
        sql = re.sub(
            r'\bCREATE\s+OR\s+REPLACE\s+PROCEDURE\b',
            'CREATE OR ALTER PROCEDURE',
            sql, flags=re.I,
        )
        sql = re.sub(
            r'\bCREATE\s+OR\s+REPLACE\s+FUNCTION\b',
            'CREATE OR ALTER FUNCTION',
            sql, flags=re.I,
        )
        sql = re.sub(
            r'\bCREATE\s+OR\s+REPLACE\s+TRIGGER\b',
            'CREATE OR ALTER TRIGGER',
            sql, flags=re.I,
        )
        sql = re.sub(
            r'\bCREATE\s+OR\s+REPLACE\s+PACKAGE\s+BODY\b',
            '-- PACKAGE BODY flattened; see individual procedures below\n--',
            sql, flags=re.I,
        )

        # Oracle: IS/AS [declarations] BEGIN ... EXCEPTION ... END name;
        # T-SQL:  AS BEGIN ... END
        # Move variable declarations from before BEGIN to after BEGIN
        sql = self._reorder_declarations(sql)

        # Oracle: ) RETURN type IS → T-SQL: ) RETURNS type AS
        sql = re.sub(r'\)\s*RETURN\s+', ') RETURNS ', sql, flags=re.I)

        # Replace IS with AS in procedure/function header context
        sql = re.sub(
            r'(\bPROCEDURE\b.+?)\bIS\b',
            r'\1AS',
            sql, flags=re.I | re.S,
        )

        # Oracle: END procedure_name; → T-SQL: END;
        sql = re.sub(
            rf'\bEND\s+{re.escape(name)}\s*;',
            'END;',
            sql, flags=re.I,
        )

        # Add GO statement after object definition
        if not sql.rstrip().endswith("GO"):
            sql = sql.rstrip() + "\nGO"

        return sql

    def _reorder_declarations(self, sql: str) -> str:
        """
        Oracle declarations come before BEGIN.
        T-SQL DECLARE statements go after BEGIN.

        This is a simplified heuristic for the regex-based path.
        The ANTLR4 AST-based path handles this more precisely.
        """
        # Pattern: ... IS/AS \n <decls> \n BEGIN \n <body>
        pattern = re.compile(
            r'(?s)((?:IS|AS)\s*\n)(.*?)(\nBEGIN\b)',
            re.I,
        )

        def _move_decls(m):
            decl_section = m.group(2)
            begin_keyword = m.group(3)

            # Extract variable declarations (lines with :, TYPE, CONSTANT, %TYPE etc.)
            decl_lines = []
            non_decl_lines = []
            for line in decl_section.split('\n'):
                stripped = line.strip()
                if (stripped and not stripped.startswith('--') and
                        re.match(r'\w+\s+(?:VARCHAR|NUMBER|INT|DATE|BOOLEAN|%TYPE|%ROWTYPE|CONSTANT|CURSOR)',
                                 stripped, re.I)):
                    # Convert to DECLARE
                    decl_line = re.sub(r'^(\w+)\s+', r'DECLARE @\1 ', stripped, count=1)
                    decl_line = re.sub(r':=', '=', decl_line)
                    if not decl_line.rstrip().endswith(';'):
                        decl_line += ';'
                    decl_lines.append(decl_line)
                else:
                    non_decl_lines.append(line)

            decls_sql = '\n'.join(decl_lines)
            return f"AS{begin_keyword}\n{decls_sql}\n"

        return pattern.sub(_move_decls, sql)

    def _cleanup_oracle_syntax(self, sql: str) -> str:
        """Remove or comment out Oracle-specific syntax with no T-SQL equivalent."""

        # Oracle: / (used to end PL/SQL blocks in SQL*Plus)
        sql = re.sub(r'^\s*/\s*$', 'GO', sql, flags=re.M)

        # Oracle: AUTHID CURRENT_USER / AUTHID DEFINER
        sql = re.sub(r'\bAUTHID\s+(?:CURRENT_USER|DEFINER)\b', '', sql, flags=re.I)

        # Oracle: -- This is a comment (same in T-SQL, keep)
        # Oracle: /* ... */ (same in T-SQL, keep)

        # Remove DUAL references: FROM DUAL → (no FROM clause needed in T-SQL)
        sql = re.sub(r'\bFROM\s+DUAL\b', '', sql, flags=re.I)
        sql = re.sub(r'\bSELECT\s+(.+?)\s+FROM\s+DUAL\b',
                     lambda m: f"SELECT {m.group(1)}", sql, flags=re.I)

        # Remove Oracle-specific hints: /*+ ... */
        sql = re.sub(r'/\*\+[^*]*\*/', '', sql)

        # Oracle: NOAUDIT / AUDIT statements → comment out
        sql = re.sub(r'\b(?:NO)?AUDIT\s+.+?;', r'-- REMOVED: \g<0>', sql, flags=re.I)

        return sql

    @staticmethod
    def _score_confidence(unresolved: list[UnresolvedNode]) -> str:
        """
        Assign a confidence level based on unresolved node severity.

        HIGH:   Zero unresolved nodes
        MEDIUM: Only LOW/MEDIUM severity unresolved
        LOW:    Any HIGH severity unresolved
        MANUAL: Any CRITICAL unresolved (AUTONOMOUS_TRANSACTION, etc.)
        """
        if not unresolved:
            return "HIGH"
        severities = {n.severity.value for n in unresolved}
        if "CRITICAL" in severities:
            return "MANUAL"
        if "HIGH" in severities:
            return "LOW"
        if "MEDIUM" in severities:
            return "MEDIUM"
        return "HIGH"
