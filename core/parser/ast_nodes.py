"""
Typed AST node dataclasses for the PL/SQL → T-SQL migration pipeline.

Every node is IMMUTABLE (frozen=True) to prevent hidden side-effects during
transformation — new nodes are created rather than mutating existing ones.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


# ── Mapping result ─────────────────────────────────────────────────────────────

class MappingStatus(str, Enum):
    MAPPED = "MAPPED"
    EXCLUDED = "EXCLUDED"
    UNMAPPED = "UNMAPPED"


@dataclass(frozen=True)
class MappingResult:
    status: MappingStatus
    target_schema: Optional[str] = None
    target_table: Optional[str] = None
    target_column: Optional[str] = None
    target_type: Optional[str] = None
    notes: str = ""


# ── Unresolved node (LLM / manual review escalation) ──────────────────────────

class UnresolvedSeverity(str, Enum):
    CRITICAL = "CRITICAL"   # Blocks compilation
    HIGH = "HIGH"           # Likely wrong behaviour
    MEDIUM = "MEDIUM"       # Emulation possible but imperfect
    LOW = "LOW"             # Style / minor difference


@dataclass(frozen=True)
class UnresolvedNode:
    """Wraps any Oracle construct the rule engine could not convert."""
    node_type: str
    original_text: str
    reason_code: str          # e.g. "NO_TSQL_EQUIVALENT", "PARSE_FAILURE"
    severity: UnresolvedSeverity
    partial_tsql: str = ""    # Whatever the rule engine managed before failing
    error_context: str = ""   # Filled in by self-correction loop on retry


# ── Identifiers ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TableRefNode:
    schema: Optional[str]
    name: str
    alias: Optional[str]
    mapping: Optional[MappingResult] = None   # Filled by SchemaMapVisitor

    @property
    def qualified_name(self) -> str:
        if self.schema:
            return f"{self.schema}.{self.name}"
        return self.name

    @property
    def resolved_name(self) -> str:
        """Returns mapped target name, or original if unmapped."""
        if self.mapping and self.mapping.status == MappingStatus.MAPPED:
            parts = []
            if self.mapping.target_schema:
                parts.append(self.mapping.target_schema)
            parts.append(self.mapping.target_table or self.name)
            return ".".join(parts)
        return self.qualified_name


@dataclass(frozen=True)
class ColumnRefNode:
    table_alias: Optional[str]
    name: str
    mapping: Optional[MappingResult] = None   # Filled by SchemaMapVisitor

    @property
    def resolved_name(self) -> str:
        if self.mapping and self.mapping.status == MappingStatus.MAPPED:
            return self.mapping.target_column or self.name
        return self.name


# ── Data types ─────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DataTypeNode:
    oracle_type: str
    precision: Optional[int] = None
    scale: Optional[int] = None
    tsql_type: Optional[str] = None     # Filled by DataTypeRules visitor
    unresolved: Optional[UnresolvedNode] = None


# ── Parameters ────────────────────────────────────────────────────────────────

class ParamMode(str, Enum):
    IN = "IN"
    OUT = "OUT"
    IN_OUT = "IN OUT"


@dataclass(frozen=True)
class ParameterNode:
    name: str
    mode: ParamMode
    data_type: DataTypeNode
    default_value: Optional[str] = None


# ── Procedure / Function / Trigger ────────────────────────────────────────────

@dataclass(frozen=True)
class ProcedureNode:
    schema: Optional[str]
    name: str
    parameters: tuple[ParameterNode, ...]
    declarations: tuple                        # Variable declarations
    body: tuple                                # Statements
    exception_handlers: tuple = ()
    source_file: str = ""
    line_number: int = 0


@dataclass(frozen=True)
class FunctionNode:
    schema: Optional[str]
    name: str
    parameters: tuple[ParameterNode, ...]
    return_type: DataTypeNode
    declarations: tuple
    body: tuple
    exception_handlers: tuple = ()
    source_file: str = ""
    line_number: int = 0


@dataclass(frozen=True)
class TriggerNode:
    schema: Optional[str]
    name: str
    timing: str          # BEFORE / AFTER / INSTEAD OF
    events: tuple[str, ...]   # INSERT, UPDATE, DELETE
    table_ref: TableRefNode
    body: tuple
    for_each_row: bool = True
    source_file: str = ""


# ── Oracle Packages ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class PackageVarNode:
    name: str
    data_type: DataTypeNode
    default_value: Optional[str] = None
    is_constant: bool = False


@dataclass(frozen=True)
class PackageSpecNode:
    schema: Optional[str]
    name: str
    public_procedures: tuple[ProcedureNode, ...]
    public_functions: tuple[FunctionNode, ...]
    public_types: tuple = ()
    public_cursors: tuple = ()
    source_file: str = ""


@dataclass(frozen=True)
class PackageBodyNode:
    schema: Optional[str]
    name: str
    package_vars: tuple[PackageVarNode, ...]
    procedures: tuple[ProcedureNode, ...]
    functions: tuple[FunctionNode, ...]
    private_procedures: tuple[ProcedureNode, ...] = ()
    private_functions: tuple[FunctionNode, ...] = ()
    source_file: str = ""


# ── Variable declarations ─────────────────────────────────────────────────────

@dataclass(frozen=True)
class VariableDeclarationNode:
    name: str
    data_type: DataTypeNode
    default_value: Optional[str] = None
    is_constant: bool = False
    not_null: bool = False


# ── Cursors ───────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class CursorDeclarationNode:
    name: str
    query: str         # Raw SQL query string
    parameters: tuple = ()


@dataclass(frozen=True)
class CursorForLoopNode:
    record_var: str
    cursor_name: Optional[str]     # Named cursor or inline SELECT
    inline_query: Optional[str]
    body: tuple


@dataclass(frozen=True)
class CursorFetchNode:
    cursor_name: str
    into_vars: tuple[str, ...]


# ── Exception handling ────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ExceptionHandlerNode:
    exception_name: str     # NO_DATA_FOUND, DUP_VAL_ON_INDEX, OTHERS, etc.
    handler_body: tuple


@dataclass(frozen=True)
class RaiseApplicationErrorNode:
    error_code: str
    message: str


# ── Dynamic SQL ───────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DynamicSqlNode:
    statement_expr: str     # The string expression (may be a literal or variable)
    using_clause: tuple = ()     # USING param1, param2...
    into_clause: tuple = ()      # INTO var1, var2...
    has_runtime_identifiers: bool = False   # True when table/column names are runtime strings


# ── Control flow ──────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class IfNode:
    condition: str
    then_body: tuple
    elsif_clauses: tuple = ()   # Each: (condition_str, body_tuple)
    else_body: Optional[tuple] = None


@dataclass(frozen=True)
class WhileLoopNode:
    condition: str
    body: tuple


@dataclass(frozen=True)
class ForLoopNumericNode:
    variable: str
    lower_bound: str
    upper_bound: str
    reverse: bool
    body: tuple


@dataclass(frozen=True)
class BasicLoopNode:
    body: tuple


@dataclass(frozen=True)
class ExitWhenNode:
    condition: str


# ── DML constructs ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class SelectStatementNode:
    raw_sql: str
    table_refs: tuple[TableRefNode, ...]
    column_refs: tuple[ColumnRefNode, ...]
    has_rownum: bool = False
    has_connect_by: bool = False
    has_bulk_collect: bool = False
    into_vars: tuple = ()


@dataclass(frozen=True)
class InsertStatementNode:
    table_ref: TableRefNode
    columns: tuple[ColumnRefNode, ...]
    values_or_select: str


@dataclass(frozen=True)
class UpdateStatementNode:
    table_ref: TableRefNode
    set_clauses: tuple
    where_clause: Optional[str]


@dataclass(frozen=True)
class DeleteStatementNode:
    table_ref: TableRefNode
    where_clause: Optional[str]


@dataclass(frozen=True)
class MergeStatementNode:
    target_ref: TableRefNode
    source_expr: str
    on_condition: str
    when_clauses: tuple


# ── Sequence / Transaction ────────────────────────────────────────────────────

@dataclass(frozen=True)
class SequenceRefNode:
    schema: Optional[str]
    name: str
    operation: str    # NEXTVAL or CURRVAL


@dataclass(frozen=True)
class TransactionNode:
    operation: str    # COMMIT, ROLLBACK, SAVEPOINT
    savepoint_name: Optional[str] = None


@dataclass(frozen=True)
class AutonomousTransactionNode:
    """PRAGMA AUTONOMOUS_TRANSACTION — no direct T-SQL equivalent."""
    context: str = ""


# ── Raw / fallback ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class RawStatementNode:
    """Catch-all for statements the parser extracts verbatim."""
    text: str
