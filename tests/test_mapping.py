"""Tests for the schema mapping engine."""
import pytest
from pathlib import Path
from core.mapping import MappingRegistry
from core.parser.ast_nodes import MappingStatus

FIXTURE_CSV = Path(__file__).parent / "fixtures" / "schema_mapping.csv"


@pytest.fixture
def registry():
    return MappingRegistry([str(FIXTURE_CSV)])


def test_exact_table_mapping(registry):
    result = registry.resolve_table("HR", "EMPLOYEES")
    assert result.status == MappingStatus.MAPPED
    assert result.target_table == "employees"
    assert result.target_schema == "dbo"


def test_case_insensitive_lookup(registry):
    result = registry.resolve_table("hr", "employees")
    assert result.status == MappingStatus.MAPPED


def test_column_mapping(registry):
    result = registry.resolve_column("HR", "EMPLOYEES", "EMPLOYEE_ID")
    assert result.status == MappingStatus.MAPPED
    assert result.target_column == "employee_id"
    assert result.target_type == "INT"


def test_unmapped_table_returns_unmapped(registry):
    result = registry.resolve_table("HR", "NONEXISTENT_TABLE")
    assert result.status == MappingStatus.UNMAPPED


def test_unmapped_column_returns_unmapped(registry):
    result = registry.resolve_column("HR", "EMPLOYEES", "NONEXISTENT_COL")
    assert result.status == MappingStatus.UNMAPPED


def test_conflict_resolution(tmp_path):
    """Later file should override earlier file on conflict."""
    csv1 = tmp_path / "map1.csv"
    csv2 = tmp_path / "map2.csv"
    csv1.write_text(
        "source_table,source_column,target_table,target_column\n"
        "ORDERS,ORDER_ID,orders,order_id\n"
    )
    csv2.write_text(
        "source_table,source_column,target_table,target_column\n"
        "ORDERS,ORDER_ID,new_orders,new_order_id\n"
    )
    registry = MappingRegistry([str(csv1), str(csv2)])
    result = registry.resolve_column(None, "ORDERS", "ORDER_ID")
    assert result.target_column == "new_order_id"
    # One CSV row creates 2 conflicts: table-level key + column-level key
    assert len(registry.stats.conflicts) >= 1


def test_strict_conflict_raises(tmp_path):
    csv1 = tmp_path / "map1.csv"
    csv2 = tmp_path / "map2.csv"
    csv1.write_text("source_table,source_column,target_table,target_column\nT,C,t,c\n")
    csv2.write_text("source_table,source_column,target_table,target_column\nT,C,t2,c2\n")
    with pytest.raises(ValueError, match="conflict"):
        MappingRegistry([str(csv1), str(csv2)], strict_conflicts=True)


def test_excluded_table(tmp_path):
    csv = tmp_path / "map.csv"
    csv.write_text(
        "source_table,source_column,target_table,target_column\n"
        "OLD_TABLE,,EXCLUDED,\n"
    )
    registry = MappingRegistry([str(csv)])
    result = registry.resolve_table(None, "OLD_TABLE")
    assert result.status == MappingStatus.EXCLUDED


def test_missing_required_column_raises(tmp_path):
    csv = tmp_path / "bad.csv"
    csv.write_text("wrong_col,another_col\nval1,val2\n")
    with pytest.raises(ValueError, match="missing columns"):
        MappingRegistry([str(csv)])


def test_excel_loading(tmp_path):
    import pandas as pd
    xlsx = tmp_path / "map.xlsx"
    df = pd.DataFrame({
        "source_table": ["ORDERS"],
        "source_column": ["ID"],
        "target_table": ["orders"],
        "target_column": ["id"],
    })
    df.to_excel(xlsx, index=False)
    registry = MappingRegistry([str(xlsx)])
    result = registry.resolve_column(None, "ORDERS", "ID")
    assert result.status == MappingStatus.MAPPED


def test_unmapped_report(registry):
    # Trigger some unmapped lookups
    registry.resolve_table("HR", "MYSTERY_TABLE")
    registry.resolve_column("HR", "EMPLOYEES", "GHOST_COLUMN")
    report = registry.get_unmapped_report()
    assert len(report) >= 2
    identifiers = [r["identifier"] for r in report]
    assert any("MYSTERY_TABLE" in i for i in identifiers)
