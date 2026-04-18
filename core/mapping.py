"""
Schema Mapping Engine — Phase 1

Loads one or more CSV/Excel mapping files and resolves Oracle table/column
names to their SQL Server equivalents.

Three mapping states:
  MAPPED    — explicit entry with a non-empty target
  EXCLUDED  — explicit entry with empty target or 'EXCLUDED' flag
  UNMAPPED  — not present in any mapping file
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

from core.parser.ast_nodes import MappingResult, MappingStatus

logger = logging.getLogger(__name__)

# Normalise names: strip whitespace, upper-case for case-insensitive matching
_norm = lambda s: s.strip().upper() if isinstance(s, str) else ""


@dataclass
class MappingConflict:
    key: str
    first_row: dict
    second_row: dict
    source_file: str


@dataclass
class MappingStats:
    total_rows: int = 0
    mapped: int = 0
    excluded: int = 0
    conflicts: list[MappingConflict] = field(default_factory=list)


class MappingRegistry:
    """
    Central registry for schema/table/column name remapping.

    Usage:
        registry = MappingRegistry(["schema_mapping.csv", "extra_map.xlsx"])
        result = registry.resolve_table("HR", "EMPLOYEES")
        col    = registry.resolve_column("HR", "EMPLOYEES", "EMPLOYEE_ID")
    """

    # Required CSV columns
    REQUIRED_COLS = {"source_table", "source_column", "target_table", "target_column"}

    def __init__(self, csv_paths: list[str], strict_conflicts: bool = False):
        """
        Args:
            csv_paths: Paths to CSV or Excel mapping files. All files are
                       merged; later files override earlier ones on conflict.
            strict_conflicts: If True, raise ValueError on any mapping conflict
                              instead of logging a warning and continuing.
        """
        self._table_map: dict[str, dict] = {}      # norm(schema.table) → row
        self._column_map: dict[str, dict] = {}     # norm(schema.table.col) → row
        self._excluded_tables: set[str] = set()
        self._excluded_columns: set[str] = set()
        self._referenced: set[str] = set()         # Every identifier the code resolves
        self.stats = MappingStats()
        self.strict_conflicts = strict_conflicts

        for path in csv_paths:
            self._load(path)

        logger.info(
            "Mapping registry loaded: %d table mappings, %d column mappings, "
            "%d conflicts",
            len(self._table_map),
            len(self._column_map),
            len(self.stats.conflicts),
        )

    # ── Loading ───────────────────────────────────────────────────────────────

    def _load(self, path: str) -> None:
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Mapping file not found: {path}")

        if p.suffix.lower() in {".xlsx", ".xls"}:
            df = pd.read_excel(p, dtype=str)
        else:
            df = pd.read_csv(p, dtype=str)

        # Normalise column names
        df.columns = [c.strip().lower().replace(" ", "_") for c in df.columns]

        # Validate required columns
        missing = self.REQUIRED_COLS - set(df.columns)
        if missing:
            raise ValueError(
                f"Mapping file '{path}' is missing columns: {missing}. "
                f"Required: {self.REQUIRED_COLS}"
            )

        # Optional columns
        source_schema_col = "source_schema" if "source_schema" in df.columns else None
        target_schema_col = "target_schema" if "target_schema" in df.columns else None
        target_type_col = "target_type" if "target_type" in df.columns else None
        notes_col = "notes" if "notes" in df.columns else None

        for _, row in df.iterrows():
            self.stats.total_rows += 1
            src_schema = _norm(row.get(source_schema_col, "")) if source_schema_col else ""
            src_table = _norm(row["source_table"])
            src_col = _norm(row["source_column"])
            # Target values preserve original case (only source keys are normalised)
            tgt_schema = str(row.get(target_schema_col, "") or "").strip() if target_schema_col else "dbo"
            tgt_table = str(row["target_table"] or "").strip()
            tgt_col = str(row["target_column"] or "").strip()
            tgt_type = str(row.get(target_type_col, "") or "").strip() if target_type_col else ""
            notes = str(row.get(notes_col, "")).strip() if notes_col else ""

            is_excluded = (
                not tgt_table
                or tgt_table.upper() in {"EXCLUDED", "REMOVE", "DROP", "N/A"}
            )

            entry = {
                "source_schema": src_schema,
                "source_table": src_table,
                "source_column": src_col,
                "target_schema": tgt_schema or "dbo",
                "target_table": tgt_table,
                "target_column": tgt_col,
                "target_type": tgt_type,
                "notes": notes,
                "excluded": is_excluded,
                "source_file": path,
            }

            # Register table mapping (only once per table, column may be empty)
            table_key = self._table_key(src_schema, src_table)
            self._register(self._table_map, table_key, entry)

            # Register column mapping (only if column specified)
            if src_col:
                col_key = self._col_key(src_schema, src_table, src_col)
                self._register(self._column_map, col_key, entry)

            if is_excluded:
                self._excluded_tables.add(table_key)
                if src_col:
                    self._excluded_columns.add(
                        self._col_key(src_schema, src_table, src_col)
                    )
                self.stats.excluded += 1
            else:
                self.stats.mapped += 1

    def _register(self, store: dict, key: str, entry: dict) -> None:
        if key in store:
            conflict = MappingConflict(
                key=key,
                first_row=store[key],
                second_row=entry,
                source_file=entry["source_file"],
            )
            self.stats.conflicts.append(conflict)
            logger.warning(
                "Mapping conflict for '%s': overriding with entry from '%s'",
                key,
                entry["source_file"],
            )
            if self.strict_conflicts:
                raise ValueError(f"Mapping conflict for key '{key}'")
        store[key] = entry  # last-write-wins

    # ── Resolution ────────────────────────────────────────────────────────────

    def resolve_table(
        self, schema: Optional[str], table: str
    ) -> MappingResult:
        """
        Resolve an Oracle table reference.

        Tries:
          1. Exact match (schema + table)
          2. Schema-wildcard (any schema + table)
          3. UNMAPPED
        """
        norm_table = _norm(table)
        norm_schema = _norm(schema) if schema else ""
        key = self._table_key(norm_schema, norm_table)
        self._referenced.add(key)

        entry = self._table_map.get(key)
        # Fallback: try without schema
        if not entry and norm_schema:
            key_no_schema = self._table_key("", norm_table)
            entry = self._table_map.get(key_no_schema)

        if not entry:
            return MappingResult(status=MappingStatus.UNMAPPED)

        if entry["excluded"]:
            return MappingResult(
                status=MappingStatus.EXCLUDED,
                notes=entry["notes"],
            )

        return MappingResult(
            status=MappingStatus.MAPPED,
            target_schema=entry["target_schema"] or "dbo",
            target_table=entry["target_table"] or table,
            target_type=entry["target_type"] or None,
            notes=entry["notes"],
        )

    def resolve_column(
        self, schema: Optional[str], table: str, column: str
    ) -> MappingResult:
        """
        Resolve an Oracle column reference.

        Tries:
          1. Exact match (schema + table + column)
          2. Table-wildcard (any schema + table + column)
          3. UNMAPPED
        """
        norm_col = _norm(column)
        norm_table = _norm(table)
        norm_schema = _norm(schema) if schema else ""
        key = self._col_key(norm_schema, norm_table, norm_col)
        self._referenced.add(key)

        entry = self._column_map.get(key)
        if not entry and norm_schema:
            key_no_schema = self._col_key("", norm_table, norm_col)
            entry = self._column_map.get(key_no_schema)

        if not entry:
            # Check if the table itself is excluded
            table_result = self.resolve_table(schema, table)
            if table_result.status == MappingStatus.EXCLUDED:
                return MappingResult(status=MappingStatus.EXCLUDED)
            return MappingResult(status=MappingStatus.UNMAPPED)

        if entry["excluded"]:
            return MappingResult(
                status=MappingStatus.EXCLUDED,
                notes=entry["notes"],
            )

        return MappingResult(
            status=MappingStatus.MAPPED,
            target_schema=entry["target_schema"] or "dbo",
            target_table=entry["target_table"] or table,
            target_column=entry["target_column"] or column,
            target_type=entry["target_type"] or None,
            notes=entry["notes"],
        )

    # ── Reports ───────────────────────────────────────────────────────────────

    def get_unmapped_report(self) -> list[dict]:
        """Return all identifiers that were referenced but not found in mapping."""
        unmapped = []
        for key in self._referenced:
            parts = key.split(".", 2)
            if len(parts) == 2:
                schema, table = parts
                result = self.resolve_table(schema, table)
            elif len(parts) == 3:
                schema, table, col = parts
                result = self.resolve_column(schema, table, col)
            else:
                continue

            if result.status == MappingStatus.UNMAPPED:
                unmapped.append({"identifier": key, "status": "UNMAPPED"})

        return unmapped

    def get_conflicts_report(self) -> list[dict]:
        return [
            {
                "key": c.key,
                "first_file": c.first_row["source_file"],
                "second_file": c.second_row["source_file"],
                "resolution": "second_file_wins",
            }
            for c in self.stats.conflicts
        ]

    # ── Helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _table_key(schema: str, table: str) -> str:
        return f"{schema}.{table}" if schema else table

    @staticmethod
    def _col_key(schema: str, table: str, column: str) -> str:
        if schema:
            return f"{schema}.{table}.{column}"
        return f"{table}.{column}"
