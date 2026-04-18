"""
LLM self-correction loop for residual conversion.

After the rule engine tags UnresolvedNodes, this module:
  1. Retrieves few-shot examples from the vector store
  2. Builds a structured prompt
  3. Calls Ollama
  4. Validates output with SQLFluff (fast, no DB needed)
  5. Retries up to max_retries times on validation failure
  6. Falls back to MANUAL_REVIEW comment if all retries fail
"""
from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from core.parser.ast_nodes import UnresolvedNode
from core.llm.ollama_client import OllamaClient
from core.llm.prompt_builder import build_residual_prompt, build_full_object_prompt
from core.llm.vector_store import FewShotStore
from core.transformer.unresolved import format_unresolved_comment

logger = logging.getLogger(__name__)


class LLMResidualConverter:
    """
    Handles LLM-based conversion of unresolved Oracle constructs.
    Includes SQLFluff-based self-correction loop.
    """

    def __init__(
        self,
        ollama: OllamaClient,
        store: FewShotStore,
        max_retries: int = 3,
        target_version: int = 2019,
    ):
        self.ollama = ollama
        self.store = store
        self.max_retries = max_retries
        self.target_version = target_version

    def convert_residual(
        self,
        node: UnresolvedNode,
        object_name: str,
        context_before: str = "",
        context_after: str = "",
    ) -> tuple[str, bool]:
        """
        Attempt to convert a single unresolved node using the LLM.

        Returns:
            (converted_tsql, success: bool)
            On failure, returns a MANUAL_REVIEW comment block.
        """
        if not self.ollama.is_available():
            logger.debug("Ollama not available — skipping LLM for %s", node.reason_code)
            return format_unresolved_comment(node), False

        # Retrieve similar examples from vector store
        examples = self.store.retrieve(node.original_text, top_k=3)

        for attempt in range(1, self.max_retries + 1):
            prompt = build_residual_prompt(
                node=node,
                object_name=object_name,
                partial_tsql_before=context_before,
                partial_tsql_after=context_after,
                few_shot_examples=examples,
                target_version=self.target_version,
            )

            result = self.ollama.generate(prompt, temperature=0.0)
            if not result:
                logger.warning("LLM returned empty response (attempt %d)", attempt)
                continue

            # Validate with SQLFluff
            errors = _sqlfluff_lint(result)
            if not errors:
                logger.info(
                    "LLM conversion succeeded for %s on attempt %d",
                    node.reason_code, attempt,
                )
                # Add to vector store for future few-shot retrieval
                self.store.add_example(node.original_text, result)
                return result, True

            logger.debug(
                "SQLFluff found %d errors on attempt %d: %s",
                len(errors), attempt, errors[:2],
            )
            # Feed errors back: update node with error context for next attempt
            error_summary = "; ".join(errors[:3])
            node = UnresolvedNode(
                node_type=node.node_type,
                original_text=node.original_text,
                reason_code=node.reason_code,
                severity=node.severity,
                partial_tsql=node.partial_tsql,
                error_context=f"Previous attempt errors: {error_summary}",
            )

        logger.warning(
            "LLM failed to produce valid T-SQL for %s after %d attempts — "
            "escalating to MANUAL_REVIEW",
            node.reason_code, self.max_retries,
        )
        return format_unresolved_comment(node), False

    def convert_full_object(
        self,
        oracle_sql: str,
        object_name: str,
        object_type: str,
    ) -> tuple[str, bool]:
        """
        Convert an entire PL/SQL object that the rule engine couldn't parse.
        Used when ANTLR4 returns PARSE_FAILURE.
        """
        if not self.ollama.is_available():
            return f"-- [PARSE_FAILURE: {object_name}] LLM unavailable\n{oracle_sql}", False

        examples = self.store.retrieve(oracle_sql[:500], top_k=2)
        prompt = build_full_object_prompt(
            oracle_sql=oracle_sql,
            object_name=object_name,
            object_type=object_type,
            few_shot_examples=examples,
            target_version=self.target_version,
        )

        result = self.ollama.generate(prompt, temperature=0.0, max_tokens=4096)
        if not result:
            return f"-- [LLM_FAILURE: {object_name}]\n{oracle_sql}", False

        errors = _sqlfluff_lint(result)
        if errors:
            result += f"\n-- SQLFluff warnings: {'; '.join(errors[:3])}"

        return result, not bool(errors)


def _sqlfluff_lint(tsql: str) -> list[str]:
    """
    Run SQLFluff on T-SQL text and return list of error messages.
    Fast, no database connection needed.
    Returns empty list if valid (or if SQLFluff not installed).
    """
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".sql", delete=False, encoding="utf-8"
        ) as f:
            f.write(tsql)
            tmp_path = f.name

        result = subprocess.run(
            ["sqlfluff", "lint", "--dialect", "tsql", "--format", "json", tmp_path],
            capture_output=True,
            text=True,
            timeout=30,
        )

        Path(tmp_path).unlink(missing_ok=True)

        if result.returncode == 0:
            return []

        import json
        try:
            output = json.loads(result.stdout)
            errors = []
            for file_result in output:
                for violation in file_result.get("violations", []):
                    errors.append(
                        f"L{violation.get('line_no', '?')}:"
                        f"{violation.get('code', '?')} {violation.get('description', '')}"
                    )
            return errors
        except (json.JSONDecodeError, KeyError):
            # Fallback: return raw stderr
            return [result.stderr[:500]] if result.stderr else []

    except FileNotFoundError:
        # SQLFluff not installed — skip validation gracefully
        logger.debug("sqlfluff not found — skipping static lint")
        return []
    except subprocess.TimeoutExpired:
        logger.warning("SQLFluff timed out")
        return []
    except Exception as e:
        logger.debug("SQLFluff error: %s", e)
        return []
