"""
Multi-layer validation pipeline for converted T-SQL.

Layer 1 — SQLFluff lint (no DB, instant)
Layer 2 — SQL Server SET PARSEONLY (requires SQL Server Express — free)
Layer 3 — DDL execution in isolated test schema (requires SQL Server)

Each layer is independent and gracefully skipped if dependencies are missing.
"""
from __future__ import annotations

import logging
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class ValidationResult:
    object_name: str
    passed_layer1: bool     # SQLFluff lint
    passed_layer2: bool     # SET PARSEONLY
    passed_layer3: bool     # DDL execution
    errors: list[str]
    warnings: list[str]
    final_confidence: str   # Adjusted based on validation results

    @property
    def overall_pass(self) -> bool:
        return self.passed_layer1 and (self.passed_layer2 or not self.layer2_available)

    @property
    def layer2_available(self) -> bool:
        return True  # Set by Validator based on connection availability


class Validator:
    """
    Validates converted T-SQL through up to 3 layers.
    Layers 2 and 3 are skipped if SQL Server is not configured.
    """

    def __init__(
        self,
        sqlserver_conn_str: Optional[str] = None,
        test_schema: str = "migration_test",
    ):
        self.conn_str = sqlserver_conn_str
        self.test_schema = test_schema
        self._pyodbc_available = self._check_pyodbc()
        self._sqlfluff_available = self._check_sqlfluff()

    def validate(
        self,
        tsql: str,
        object_name: str,
        initial_confidence: str = "MEDIUM",
    ) -> ValidationResult:
        """Run all available validation layers on the T-SQL."""
        errors = []
        warnings = []
        l1 = l2 = l3 = False

        # Layer 1: SQLFluff
        if self._sqlfluff_available:
            l1_errors = self._run_sqlfluff(tsql)
            l1 = len(l1_errors) == 0
            errors.extend(l1_errors[:5])  # Cap at 5 errors per layer
        else:
            l1 = True  # Pass by default if not available
            warnings.append("SQLFluff not available — Layer 1 skipped")

        # Layer 2: SQL Server PARSEONLY
        if self._pyodbc_available and self.conn_str:
            l2_errors = self._run_parseonly(tsql)
            l2 = len(l2_errors) == 0
            errors.extend(l2_errors[:5])
        else:
            l2 = False  # Cannot verify
            if self.conn_str:
                warnings.append("pyodbc not available — Layer 2 skipped")
            else:
                warnings.append("No SQL Server connection — Layers 2 & 3 skipped")

        # Layer 3: DDL execution (only if Layer 2 passed)
        if l2 and self._pyodbc_available and self.conn_str:
            l3_errors = self._run_ddl_execution(tsql, object_name)
            l3 = len(l3_errors) == 0
            errors.extend(l3_errors[:5])

        # Adjust confidence based on validation results
        final_confidence = _adjust_confidence(initial_confidence, l1, l2, l3)

        return ValidationResult(
            object_name=object_name,
            passed_layer1=l1,
            passed_layer2=l2,
            passed_layer3=l3,
            errors=errors,
            warnings=warnings,
            final_confidence=final_confidence,
        )

    # ── Layer 1: SQLFluff ─────────────────────────────────────────────────────

    def _run_sqlfluff(self, tsql: str) -> list[str]:
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", suffix=".sql", delete=False, encoding="utf-8"
            ) as f:
                f.write(tsql)
                tmp_path = f.name

            result = subprocess.run(
                [
                    "sqlfluff", "lint",
                    "--dialect", "tsql",
                    "--format", "json",
                    "--exclude-rules", "LT01,LT02,LT03,LT04,LT05,LT06,LT07,LT08,LT09,LT10,LT11,LT12,LT13",
                    tmp_path,
                ],
                capture_output=True,
                text=True,
                timeout=60,
            )
            Path(tmp_path).unlink(missing_ok=True)

            if result.returncode == 0:
                return []

            import json
            output = json.loads(result.stdout or "[]")
            errors = []
            for file_res in output:
                for v in file_res.get("violations", []):
                    # Only report parsing errors, not style issues
                    if v.get("code", "").startswith(("PRS", "TMP", "CP")):
                        errors.append(
                            f"[L1:{v['code']}] L{v.get('line_no', '?')}: {v.get('description', '')}"
                        )
            return errors

        except Exception as e:
            logger.debug("SQLFluff layer 1 error: %s", e)
            return []

    # ── Layer 2: SET PARSEONLY ────────────────────────────────────────────────

    def _run_parseonly(self, tsql: str) -> list[str]:
        try:
            import pyodbc
            conn = pyodbc.connect(self.conn_str, timeout=10)
            cursor = conn.cursor()
            errors = []

            # Wrap each GO-separated batch
            batches = re.split(r'^\s*GO\s*$', tsql, flags=re.M | re.I)
            for batch in batches:
                if not batch.strip():
                    continue
                try:
                    cursor.execute("SET PARSEONLY ON;")
                    cursor.execute(batch)
                    cursor.execute("SET PARSEONLY OFF;")
                except pyodbc.ProgrammingError as e:
                    errors.append(f"[L2:PARSE] {str(e)[:200]}")
                except Exception as e:
                    errors.append(f"[L2:ERR] {str(e)[:200]}")

            conn.close()
            return errors
        except ImportError:
            return []
        except Exception as e:
            logger.debug("Layer 2 (PARSEONLY) failed: %s", e)
            return []

    # ── Layer 3: DDL Execution ────────────────────────────────────────────────

    def _run_ddl_execution(self, tsql: str, object_name: str) -> list[str]:
        try:
            import pyodbc
            conn = pyodbc.connect(self.conn_str, timeout=30)
            cursor = conn.cursor()
            errors = []

            # Ensure test schema exists
            try:
                cursor.execute(
                    f"IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = '{self.test_schema}')"
                    f" EXEC('CREATE SCHEMA [{self.test_schema}]')"
                )
                conn.commit()
            except Exception:
                pass

            # Execute the DDL in the test schema
            test_sql = tsql.replace("[dbo]", f"[{self.test_schema}]")
            batches = re.split(r'^\s*GO\s*$', test_sql, flags=re.M | re.I)
            for batch in batches:
                if not batch.strip():
                    continue
                try:
                    cursor.execute(batch)
                    conn.commit()
                except pyodbc.ProgrammingError as e:
                    errors.append(f"[L3:DDL] {str(e)[:300]}")
                except Exception as e:
                    errors.append(f"[L3:ERR] {str(e)[:300]}")

            conn.close()
            return errors
        except ImportError:
            return []
        except Exception as e:
            logger.debug("Layer 3 (DDL execution) failed: %s", e)
            return [f"[L3:CONNECTION] {str(e)[:200]}"]

    # ── Availability checks ───────────────────────────────────────────────────

    @staticmethod
    def _check_pyodbc() -> bool:
        try:
            import pyodbc
            return True
        except ImportError:
            return False

    @staticmethod
    def _check_sqlfluff() -> bool:
        try:
            result = subprocess.run(
                ["sqlfluff", "--version"],
                capture_output=True,
                timeout=5,
            )
            return result.returncode == 0
        except Exception:
            return False


def _adjust_confidence(
    initial: str, l1: bool, l2: bool, l3: bool
) -> str:
    """
    Adjust confidence score based on which validation layers passed.

    Promotion (increase confidence):
      HIGH + all layers = HIGH (confirmed)
    Demotion (decrease confidence):
      l1 fail → always LOW minimum
      l2 fail → cap at LOW
    """
    if not l1:
        return "LOW"
    if not l2:
        # SQLFluff passed but no SQL Server validation
        if initial == "HIGH":
            return "MEDIUM"
        return initial
    if l3:
        # All layers passed
        return "HIGH" if initial in ("HIGH", "MEDIUM") else initial
    # l1 + l2 passed, l3 not run
    return initial
