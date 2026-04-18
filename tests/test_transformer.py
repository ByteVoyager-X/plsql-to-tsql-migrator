"""Tests for rule-based transformation rules."""
import pytest
from core.transformer.rules.datatypes import apply_type_regex
from core.transformer.rules.functions import (
    convert_nvl, convert_sysdate, convert_instr, convert_substr,
    convert_length, convert_lpad, convert_mod, convert_add_months,
    convert_last_day, convert_sys_guid, convert_concat_operator,
)
from core.transformer.rules.procedural import (
    convert_dbms_output, convert_for_numeric_loop,
    convert_while_loop, convert_basic_loop,
    convert_raise_application_error, detect_autonomous_transaction,
)
from core.transformer.rules.dml import (
    convert_rownum_where, convert_sequence_nextval,
)


# ── Data type rules ───────────────────────────────────────────────────────────

class TestDatatypes:
    def test_varchar2_to_varchar(self):
        assert "VARCHAR(100)" in apply_type_regex("name VARCHAR2(100)")

    def test_clob_to_varchar_max(self):
        assert "VARCHAR(MAX)" in apply_type_regex("body CLOB")

    def test_number_with_precision(self):
        assert "DECIMAL(10,2)" in apply_type_regex("sal NUMBER(10,2)")

    def test_number_without_precision(self):
        assert "FLOAT" in apply_type_regex("ratio NUMBER")

    def test_date_to_datetime2(self):
        result = apply_type_regex("hire_date DATE")
        assert "DATETIME2" in result

    def test_boolean_to_bit(self):
        assert "BIT" in apply_type_regex("is_active BOOLEAN")

    def test_integer_maps(self):
        assert "INT" in apply_type_regex("count BINARY_INTEGER")
        assert "INT" in apply_type_regex("cnt PLS_INTEGER")

    def test_blob_to_varbinary(self):
        assert "VARBINARY(MAX)" in apply_type_regex("data BLOB")

    def test_timestamp_to_datetime2(self):
        assert "DATETIME2" in apply_type_regex("ts TIMESTAMP(6)")

    def test_xmltype_to_xml(self):
        assert "XML" in apply_type_regex("payload XMLTYPE")


# ── Function rules ────────────────────────────────────────────────────────────

class TestFunctions:
    def test_nvl(self):
        assert "ISNULL(salary, 0)" in convert_nvl("NVL(salary, 0)")

    def test_nvl_case_insensitive(self):
        assert "ISNULL" in convert_nvl("nvl(x, 'default')")

    def test_sysdate(self):
        assert "GETDATE()" in convert_sysdate("WHERE created > SYSDATE - 7")

    def test_instr_param_swap(self):
        """CRITICAL: INSTR param order is reversed in CHARINDEX."""
        result = convert_instr("INSTR(last_name, 'a', 1)")
        assert "CHARINDEX('a', last_name, 1)" in result

    def test_instr_two_args(self):
        result = convert_instr("INSTR(str, 'x')")
        assert "CHARINDEX('x', str)" in result

    def test_substr_to_substring(self):
        assert "SUBSTRING(" in convert_substr("SUBSTR(name, 1, 5)")

    def test_length_to_len(self):
        assert "LEN(" in convert_length("LENGTH(description)")

    def test_lpad_zero_padding(self):
        result = convert_lpad("LPAD(id, 8, '0')")
        assert "REPLICATE" in result
        assert "RIGHT" in result

    def test_mod_semantic_warning(self):
        result = convert_mod("MOD(salary, 2)")
        assert "%" in result
        assert "SEMANTIC_WARNING" in result

    def test_add_months_param_order(self):
        result = convert_add_months("ADD_MONTHS(hire_date, 6)")
        assert "DATEADD(MONTH, 6, hire_date)" in result

    def test_last_day_to_eomonth(self):
        assert "EOMONTH(" in convert_last_day("LAST_DAY(date_col)")

    def test_sys_guid(self):
        assert "NEWID()" in convert_sys_guid("SYS_GUID()")

    def test_concat_operator(self):
        result = convert_concat_operator("'Hello' || ' ' || 'World'")
        assert "+" in result
        assert "||" not in result

    def test_concat_preserves_string_literals(self):
        """|| inside a string literal must NOT be replaced."""
        sql = "SELECT '||' FROM dual"
        result = convert_concat_operator(sql)
        assert "'||'" in result  # Literal preserved


# ── Procedural rules ──────────────────────────────────────────────────────────

class TestProcedural:
    def test_dbms_output(self):
        result = convert_dbms_output("DBMS_OUTPUT.PUT_LINE('Hello');")
        assert "PRINT 'Hello'" in result

    def test_raise_application_error(self):
        result = convert_raise_application_error(
            "RAISE_APPLICATION_ERROR(-20001, 'Error message');"
        )
        assert "THROW 50000" in result
        assert "'Error message'" in result

    def test_detect_autonomous_transaction(self):
        assert detect_autonomous_transaction("PRAGMA AUTONOMOUS_TRANSACTION;")
        assert not detect_autonomous_transaction("SELECT 1 FROM dual;")

    def test_for_numeric_loop(self):
        oracle = "FOR i IN 1..10 LOOP\n  v_count := v_count + 1;\nEND LOOP;"
        result = convert_for_numeric_loop(oracle)
        assert "DECLARE @i" in result
        assert "WHILE @i <= 10" in result
        assert "SET @i = @i + 1" in result

    def test_while_loop(self):
        result = convert_while_loop("WHILE v_count > 0 LOOP\n  v_count := v_count - 1;\nEND LOOP;")
        assert "WHILE v_count > 0" in result
        assert "BEGIN" in result

    def test_basic_loop_exit_when(self):
        oracle = "LOOP\n  EXIT WHEN v_done = 1;\nEND LOOP;"
        result = convert_basic_loop(oracle)
        assert "WHILE 1=1" in result
        assert "IF v_done = 1 BREAK" in result


# ── DML rules ────────────────────────────────────────────────────────────────

class TestDML:
    def test_rownum_to_top(self):
        sql = "SELECT col1, col2 FROM my_table WHERE ROWNUM <= 10"
        result = convert_rownum_where(sql)
        assert "TOP 10" in result
        assert "ROWNUM" not in result

    def test_sequence_nextval(self):
        result = convert_sequence_nextval("seq_emp_id.NEXTVAL")
        assert "NEXT VALUE FOR" in result
        assert "NEXTVAL" not in result

    def test_sequence_schema_nextval(self):
        result = convert_sequence_nextval("HR.seq_emp_id.NEXTVAL")
        assert "NEXT VALUE FOR HR.seq_emp_id" in result
