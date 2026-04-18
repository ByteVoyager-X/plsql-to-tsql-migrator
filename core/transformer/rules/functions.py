"""
Oracle built-in function → T-SQL equivalent mapping rules.

All rules operate on a raw SQL text string (post-parse).
Each function uses regex substitution with careful attention to:
  - Parameter order differences (INSTR vs CHARINDEX)
  - Semantic differences (MOD vs %, NVL vs ISNULL)
  - String concatenation (|| → +/CONCAT)
"""
from __future__ import annotations

import re
from core.transformer.unresolved import make_unresolved, RC


# ── NULL-handling functions ────────────────────────────────────────────────────

def convert_nvl(sql: str) -> str:
    """NVL(a,b) → ISNULL(a,b)"""
    return re.sub(r'\bNVL\s*\(', 'ISNULL(', sql, flags=re.I)


def convert_nvl2(sql: str) -> str:
    """NVL2(expr, not_null_val, null_val) → IIF(expr IS NOT NULL, not_null_val, null_val)"""
    pattern = re.compile(r'\bNVL2\s*\(', re.I)
    # We do a simple token replacement; complex nested calls handled by LLM
    return pattern.sub('NVL2_PLACEHOLDER(', sql)  # placeholder resolved post-parse


def convert_decode(sql: str) -> str:
    """
    DECODE(expr, search1, result1 [, search2, result2 ...] [, default])
    → CASE WHEN expr = search1 THEN result1 ... ELSE default END

    Note: Full nested DECODE requires the LLM layer for complex cases.
    This handles the common simple pattern.
    """
    # Simple DECODE(col, val1, res1, val2, res2, default)
    pattern = re.compile(r'\bDECODE\s*\(', re.I)
    return pattern.sub('DECODE_PLACEHOLDER(', sql)


def convert_coalesce(sql: str) -> str:
    """COALESCE is identical in Oracle and SQL Server."""
    return sql


# ── Date / time functions ─────────────────────────────────────────────────────

def convert_sysdate(sql: str) -> str:
    """SYSDATE → GETDATE()"""
    return re.sub(r'\bSYSDATE\b', 'GETDATE()', sql, flags=re.I)


def convert_systimestamp(sql: str) -> str:
    """SYSTIMESTAMP → SYSDATETIME()"""
    return re.sub(r'\bSYSTIMESTAMP\b', 'SYSDATETIME()', sql, flags=re.I)


def convert_add_months(sql: str) -> str:
    """ADD_MONTHS(date, n) → DATEADD(MONTH, n, date)"""
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) == 2:
            return f"DATEADD(MONTH, {parts[1].strip()}, {parts[0].strip()})"
        return m.group(0)  # fallback: unchanged
    return re.sub(r'\bADD_MONTHS\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_months_between(sql: str) -> str:
    """MONTHS_BETWEEN(d1, d2) → DATEDIFF(MONTH, d2, d1)"""
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) == 2:
            return f"DATEDIFF(MONTH, {parts[1].strip()}, {parts[0].strip()})"
        return m.group(0)
    return re.sub(r'\bMONTHS_BETWEEN\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_last_day(sql: str) -> str:
    """LAST_DAY(date) → EOMONTH(date)"""
    return re.sub(r'\bLAST_DAY\s*\(', 'EOMONTH(', sql, flags=re.I)


def convert_trunc_date(sql: str) -> str:
    """
    TRUNC(date) → CAST(date AS DATE)
    TRUNC(date, 'MM') → complex expression
    """
    # Simple TRUNC(date) with no format → CAST(... AS DATE)
    def _replace(m):
        inner = m.group(1).strip()
        # Check if there's a format string
        if ',' in inner:
            parts = _split_args(inner)
            if len(parts) == 2:
                fmt = parts[1].strip().strip("'\"").upper()
                expr = parts[0].strip()
                if fmt in ('YYYY', 'YEAR', 'YY'):
                    return f"DATETRUNC(year, {expr})"
                elif fmt in ('MM', 'MONTH', 'MON'):
                    return f"DATETRUNC(month, {expr})"
                elif fmt in ('DD', 'DDD', 'DAY'):
                    return f"CAST({expr} AS DATE)"
                elif fmt in ('HH', 'HH12', 'HH24'):
                    return f"DATETRUNC(hour, {expr})"
                elif fmt in ('MI',):
                    return f"DATETRUNC(minute, {expr})"
        return f"CAST({inner} AS DATE)"

    return re.sub(r'\bTRUNC\s*\(([^)]+)\)', _replace, sql, flags=re.I)


# ── String functions ──────────────────────────────────────────────────────────

def convert_instr(sql: str) -> str:
    """
    INSTR(string, substring) → CHARINDEX(substring, string)
    INSTR(string, substring, pos) → CHARINDEX(substring, string, pos)

    CRITICAL: Parameter order is REVERSED between Oracle and SQL Server.
    """
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) >= 2:
            string = parts[0].strip()
            substr = parts[1].strip()
            if len(parts) >= 3:
                pos = parts[2].strip()
                return f"CHARINDEX({substr}, {string}, {pos})"
            return f"CHARINDEX({substr}, {string})"
        return m.group(0)
    return re.sub(r'\bINSTR\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_substr(sql: str) -> str:
    """SUBSTR(string, pos, len) → SUBSTRING(string, pos, len)"""
    return re.sub(r'\bSUBSTR\s*\(', 'SUBSTRING(', sql, flags=re.I)


def convert_length(sql: str) -> str:
    """LENGTH(string) → LEN(string)"""
    return re.sub(r'\bLENGTH\s*\(', 'LEN(', sql, flags=re.I)


def convert_lpad(sql: str) -> str:
    """LPAD(string, n, padchar) → RIGHT(REPLICATE(padchar, n) + string, n)"""
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) == 3:
            s, n, p = parts[0].strip(), parts[1].strip(), parts[2].strip()
            return f"RIGHT(REPLICATE({p}, {n}) + {s}, {n})"
        elif len(parts) == 2:
            s, n = parts[0].strip(), parts[1].strip()
            return f"RIGHT(REPLICATE(' ', {n}) + {s}, {n})"
        return m.group(0)
    return re.sub(r'\bLPAD\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_rpad(sql: str) -> str:
    """RPAD(string, n, padchar) → LEFT(string + REPLICATE(padchar, n), n)"""
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) == 3:
            s, n, p = parts[0].strip(), parts[1].strip(), parts[2].strip()
            return f"LEFT({s} + REPLICATE({p}, {n}), {n})"
        elif len(parts) == 2:
            s, n = parts[0].strip(), parts[1].strip()
            return f"LEFT({s} + REPLICATE(' ', {n}), {n})"
        return m.group(0)
    return re.sub(r'\bRPAD\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_to_char(sql: str) -> str:
    """
    TO_CHAR(number) → CAST(number AS VARCHAR)
    TO_CHAR(date, fmt) → FORMAT(date, fmt)
    """
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) == 1:
            return f"CAST({parts[0].strip()} AS VARCHAR)"
        elif len(parts) >= 2:
            expr = parts[0].strip()
            fmt = parts[1].strip().strip("'\"")
            tsql_fmt = _oracle_to_tsql_format(fmt)
            return f"FORMAT({expr}, '{tsql_fmt}')"
        return m.group(0)
    return re.sub(r'\bTO_CHAR\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_to_date(sql: str) -> str:
    """TO_DATE(string, fmt) → CONVERT(DATETIME2, string, style_code)"""
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) >= 2:
            s = parts[0].strip()
            fmt = parts[1].strip().strip("'\"").upper()
            style = _oracle_date_fmt_to_style(fmt)
            if style:
                return f"CONVERT(DATETIME2, {s}, {style})"
            return f"TRY_CONVERT(DATETIME2, {s}) /* TO_DATE format: {fmt} */"
        return f"TRY_CONVERT(DATETIME2, {m.group(1)})"
    return re.sub(r'\bTO_DATE\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_to_number(sql: str) -> str:
    """TO_NUMBER(string) → CAST(string AS DECIMAL)"""
    return re.sub(
        r'\bTO_NUMBER\s*\(([^)]+)\)',
        lambda m: f"CAST({m.group(1)} AS DECIMAL)",
        sql, flags=re.I
    )


# ── Numeric functions ─────────────────────────────────────────────────────────

def convert_mod(sql: str) -> str:
    """
    MOD(a, b) → a % b
    SEMANTIC WARNING: Oracle MOD and SQL Server % differ for non-integer values.
    """
    def _replace(m):
        inner = m.group(1)
        parts = _split_args(inner)
        if len(parts) == 2:
            a, b = parts[0].strip(), parts[1].strip()
            return (
                f"({a} % {b})"
                f" /* SEMANTIC_WARNING: MOD vs %% may differ for non-integer operands */"
            )
        return m.group(0)
    return re.sub(r'\bMOD\s*\(([^)]+)\)', _replace, sql, flags=re.I)


def convert_ceil(sql: str) -> str:
    """CEIL(n) → CEILING(n)"""
    return re.sub(r'\bCEIL\s*\(', 'CEILING(', sql, flags=re.I)


def convert_power(sql: str) -> str:
    """POWER is identical."""
    return sql


# ── GUID / Identity ───────────────────────────────────────────────────────────

def convert_sys_guid(sql: str) -> str:
    """SYS_GUID() → NEWID()"""
    return re.sub(r'\bSYS_GUID\s*\(\s*\)', 'NEWID()', sql, flags=re.I)


# ── String concatenation ──────────────────────────────────────────────────────

def convert_concat_operator(sql: str) -> str:
    """
    Oracle || concatenation → SQL Server + concatenation.
    Handles quoted strings to avoid substituting inside literals.
    """
    # Simple pass: replace || outside of string literals
    # This is an approximation; complex cases with embedded || in strings
    # are handled by the LLM layer.
    result = []
    i = 0
    in_string = False
    string_char = None
    while i < len(sql):
        ch = sql[i]
        if not in_string and ch in ("'", '"'):
            in_string = True
            string_char = ch
            result.append(ch)
        elif in_string and ch == string_char:
            in_string = False
            string_char = None
            result.append(ch)
        elif not in_string and sql[i:i+2] == "||":
            result.append(" + ")
            i += 2
            continue
        else:
            result.append(ch)
        i += 1
    return "".join(result)


# ── REGEXP functions (unresolvable — flag for LLM) ───────────────────────────

def flag_regexp_functions(sql: str) -> list[str]:
    """Return list of REGEXP function calls found that need manual/LLM handling."""
    patterns = [
        r'\bREGEXP_LIKE\s*\(',
        r'\bREGEXP_REPLACE\s*\(',
        r'\bREGEXP_SUBSTR\s*\(',
        r'\bREGEXP_INSTR\s*\(',
        r'\bREGEXP_COUNT\s*\(',
    ]
    found = []
    for p in patterns:
        if re.search(p, sql, re.I):
            found.append(re.search(p, sql, re.I).group(0))
    return found


# ── Apply all function rules to a SQL string ──────────────────────────────────

def apply_all_function_rules(sql: str) -> tuple[str, list]:
    """
    Apply all deterministic function conversion rules in sequence.
    Returns (converted_sql, list_of_unresolved_items).
    """
    unresolved = []

    sql = convert_nvl(sql)
    sql = convert_sysdate(sql)
    sql = convert_systimestamp(sql)
    sql = convert_add_months(sql)
    sql = convert_months_between(sql)
    sql = convert_last_day(sql)
    sql = convert_trunc_date(sql)
    sql = convert_instr(sql)
    sql = convert_substr(sql)
    sql = convert_length(sql)
    sql = convert_lpad(sql)
    sql = convert_rpad(sql)
    sql = convert_to_char(sql)
    sql = convert_to_date(sql)
    sql = convert_to_number(sql)
    sql = convert_mod(sql)
    sql = convert_ceil(sql)
    sql = convert_sys_guid(sql)
    sql = convert_concat_operator(sql)

    # Flag unresolvable REGEXP functions
    regexp_hits = flag_regexp_functions(sql)
    for hit in regexp_hits:
        unresolved.append(
            make_unresolved("FunctionCall", hit, RC.REGEXP_FUNCTION)
        )

    return sql, unresolved


# ── Helpers ───────────────────────────────────────────────────────────────────

def _split_args(args_str: str) -> list[str]:
    """
    Split a comma-separated argument string respecting nested parentheses.
    e.g. "a, DECODE(b, 1, 'x'), c" → ["a", "DECODE(b, 1, 'x')", "c"]
    """
    parts = []
    depth = 0
    current = []
    for ch in args_str:
        if ch == '(':
            depth += 1
            current.append(ch)
        elif ch == ')':
            depth -= 1
            current.append(ch)
        elif ch == ',' and depth == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))
    return parts


def _oracle_to_tsql_format(fmt: str) -> str:
    """Translate Oracle TO_CHAR date format strings to .NET/T-SQL FORMAT strings."""
    mapping = {
        "YYYY": "yyyy", "YY": "yy", "MM": "MM", "DD": "dd",
        "HH24": "HH", "HH12": "hh", "HH": "HH",
        "MI": "mm", "SS": "ss", "FF": "fff", "FF3": "fff",
        "MON": "MMM", "MONTH": "MMMM", "DAY": "dddd",
    }
    result = fmt
    for oracle_fmt, tsql_fmt in sorted(mapping.items(), key=lambda x: -len(x[0])):
        result = result.replace(oracle_fmt, tsql_fmt)
    return result


def _oracle_date_fmt_to_style(fmt: str) -> str | None:
    """Map common Oracle TO_DATE format strings to SQL Server CONVERT style codes."""
    style_map = {
        "DD/MM/YYYY": "103",
        "MM/DD/YYYY": "101",
        "YYYY-MM-DD": "126",
        "DD-MON-YYYY": "106",
        "DD-MON-YY": "6",
        "MM-DD-YYYY": "110",
        "YYYY/MM/DD": "111",
        "YYYYMMDD": "112",
        "DD.MM.YYYY": "104",
    }
    return style_map.get(fmt.upper())
