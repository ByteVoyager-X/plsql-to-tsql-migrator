"""
Oracle Package → SQL Server flattening.

Strategy: Clean flattening (Option A — temp table state)
  - Package spec → SQL Server schema
  - Each procedure/function → prefixed stored procedure
  - Package-level variables → session temp table (#pkg_name_state)
  - initialize() procedure sets up the temp state table

This avoids the SSMA ssma_oracle schema pollution approach.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class FlattenedPackage:
    schema_name: str           # SQL Server schema for the package
    initialize_sql: str        # CREATE PROCEDURE pkg_initialize
    procedures: list[str]      # CREATE PROCEDURE statements
    functions: list[str]       # CREATE FUNCTION statements
    schema_ddl: str            # CREATE SCHEMA IF NOT EXISTS


def flatten_package(
    package_name: str,
    package_schema: str,
    package_vars: list[dict],      # [{"name": "g_max", "type": "INT", "default": "50000"}]
    procedures: list[dict],        # [{"name": "get_emp", "params": "...", "body": "..."}]
    functions: list[dict],         # [{"name": "calc", "params": "...", "return": "INT", "body": "..."}]
    private_procs: list[dict] = None,
) -> FlattenedPackage:
    """
    Flatten an Oracle package into a set of SQL Server stored procedures.

    Args:
        package_name:   Oracle package name (e.g. HR_UTILS)
        package_schema: Oracle schema (e.g. HR)
        package_vars:   Package-level variable declarations
        procedures:     Public procedures
        functions:      Public functions
        private_procs:  Private procedures/functions

    Returns:
        FlattenedPackage with all generated T-SQL DDL
    """
    sql_schema = package_name.lower()
    prefix = f"{sql_schema}_"

    # ── Schema DDL ────────────────────────────────────────────────────────────
    schema_ddl = f"""IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = '{sql_schema}')
    EXEC('CREATE SCHEMA [{sql_schema}]');
GO"""

    # ── Package-level variable state table ───────────────────────────────────
    initialize_body = _build_initialize_proc(package_name, sql_schema, package_vars)

    # ── Procedures ───────────────────────────────────────────────────────────
    proc_sqls = []
    for proc in (procedures or []):
        proc_sql = _build_procedure(
            proc_name=f"{prefix}{proc['name']}".lower(),
            schema=sql_schema,
            params=proc.get("params", ""),
            body=_rewrite_internal_calls(proc.get("body", ""), prefix, package_vars),
            package_name=package_name,
        )
        proc_sqls.append(proc_sql)

    # Private procedures (prefixed but not exposed as public API)
    for proc in (private_procs or []):
        proc_sql = _build_procedure(
            proc_name=f"{prefix}_private_{proc['name']}".lower(),
            schema=sql_schema,
            params=proc.get("params", ""),
            body=_rewrite_internal_calls(proc.get("body", ""), prefix, package_vars),
            package_name=package_name,
        )
        proc_sqls.append(proc_sql)

    # ── Functions ─────────────────────────────────────────────────────────────
    func_sqls = []
    for func in (functions or []):
        func_sql = _build_function(
            func_name=f"{prefix}{func['name']}".lower(),
            schema=sql_schema,
            params=func.get("params", ""),
            return_type=func.get("return_type", "NVARCHAR(MAX)"),
            body=_rewrite_internal_calls(func.get("body", ""), prefix, package_vars),
        )
        func_sqls.append(func_sql)

    return FlattenedPackage(
        schema_name=sql_schema,
        initialize_sql=initialize_body,
        procedures=proc_sqls,
        functions=func_sqls,
        schema_ddl=schema_ddl,
    )


def _build_initialize_proc(
    package_name: str,
    schema: str,
    package_vars: list[dict],
) -> str:
    """
    Generate the initialize() stored procedure that sets up the temp state table.

    The temp table #pkg_<name>_state holds package-level variable values
    for the current session. Must be called before using any package procedure.
    """
    table_name = f"#{schema}_state"
    inserts = []
    for var in (package_vars or []):
        var_name = var["name"].upper()
        var_type = var.get("type", "NVARCHAR(MAX)")
        default = var.get("default", "NULL")
        inserts.append(
            f"    INSERT INTO {table_name} (var_name, var_type, str_value)\n"
            f"    VALUES ('{var_name}', '{var_type}', {_cast_default(default, var_type)});"
        )

    inserts_sql = "\n".join(inserts) or "    -- No package-level variables"

    return f"""CREATE OR ALTER PROCEDURE [{schema}].[initialize]
AS
BEGIN
    SET NOCOUNT ON;
    -- Create session-scoped temp table for package-level variables
    -- Drop and recreate to support re-initialization
    IF OBJECT_ID('tempdb.dbo.{table_name}') IS NOT NULL
        DROP TABLE {table_name};

    CREATE TABLE {table_name} (
        var_name   NVARCHAR(100) NOT NULL PRIMARY KEY,
        var_type   NVARCHAR(50)  NOT NULL,
        str_value  NVARCHAR(MAX) NULL,
        int_value  BIGINT        NULL,
        dec_value  DECIMAL(38,10) NULL,
        dt_value   DATETIME2     NULL,
        bit_value  BIT           NULL
    );

    -- Initialize variables with package defaults
{inserts_sql}
END;
GO

-- Helper: get a package variable value
CREATE OR ALTER FUNCTION [{schema}].[get_var] (@var_name NVARCHAR(100))
RETURNS NVARCHAR(MAX)
AS
BEGIN
    DECLARE @val NVARCHAR(MAX);
    SELECT @val = str_value FROM {table_name} WHERE var_name = @var_name;
    RETURN @val;
END;
GO

-- Helper: set a package variable value
CREATE OR ALTER PROCEDURE [{schema}].[set_var]
    @var_name  NVARCHAR(100),
    @str_value NVARCHAR(MAX) = NULL
AS
BEGIN
    UPDATE {table_name} SET str_value = @str_value WHERE var_name = @var_name;
    IF @@ROWCOUNT = 0
        INSERT INTO {table_name} (var_name, var_type, str_value) VALUES (@var_name, 'NVARCHAR', @str_value);
END;
GO"""


def _build_procedure(
    proc_name: str,
    schema: str,
    params: str,
    body: str,
    package_name: str = "",
) -> str:
    param_section = f"\n    {params}" if params.strip() else ""
    comment = f"-- Flattened from Oracle package: {package_name}" if package_name else ""
    return f"""CREATE OR ALTER PROCEDURE [{schema}].[{proc_name}]{param_section}
AS
BEGIN
    {comment}
    SET NOCOUNT ON;
{_indent(body, 4)}
END;
GO"""


def _build_function(
    func_name: str,
    schema: str,
    params: str,
    return_type: str,
    body: str,
) -> str:
    param_section = f"({params})" if params.strip() else "()"
    return f"""CREATE OR ALTER FUNCTION [{schema}].[{func_name}] {param_section}
RETURNS {return_type}
AS
BEGIN
{_indent(body, 4)}
END;
GO"""


def _rewrite_internal_calls(
    body: str,
    prefix: str,
    package_vars: list[dict],
) -> str:
    """
    Rewrite internal package calls to use the flattened naming.
    Also rewrite package variable references to use the state table.
    """
    # Rewrite package variable reads: g_max_bonus → [schema].get_var('G_MAX_BONUS')
    # This is a simplified heuristic; full rewrite requires knowing all declared vars
    for var in (package_vars or []):
        var_name = var["name"]
        # Assignment to package var: g_max := value → EXEC schema.set_var 'G_MAX', value
        body = re.sub(
            rf'\b{re.escape(var_name)}\s*:=\s*(.+?);',
            rf"EXEC set_var '{var_name.upper()}', \1;",
            body, flags=re.I
        )
        # Read of package var: use g_max → [schema].get_var('G_MAX')
        body = re.sub(
            rf'\b{re.escape(var_name)}\b(?!\s*:=)',
            rf"[schema].get_var('{var_name.upper()}')",
            body, flags=re.I
        )

    return body


def _indent(text: str, spaces: int) -> str:
    pad = " " * spaces
    return "\n".join(pad + line if line.strip() else line for line in text.split("\n"))


def _cast_default(default: str, var_type: str) -> str:
    """Cast a default value expression to NVARCHAR for storage in the state table."""
    if default.upper() in ("NULL", ""):
        return "NULL"
    if any(t in var_type.upper() for t in ("INT", "BIGINT", "SMALLINT")):
        return f"CAST({default} AS NVARCHAR)"
    if any(t in var_type.upper() for t in ("DECIMAL", "FLOAT", "NUMERIC")):
        return f"CAST({default} AS NVARCHAR)"
    if "DATE" in var_type.upper() or "TIME" in var_type.upper():
        return f"CAST({default} AS NVARCHAR)"
    return default  # String default — keep as-is
