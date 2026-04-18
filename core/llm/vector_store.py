"""
ChromaDB vector store for few-shot example retrieval.

Stores Oracle→T-SQL example pairs, embedded with sentence-transformers
(all-MiniLM-L6-v2, ~80MB, fully local, no internet needed at query time).

Used by the LLM layer to retrieve the most similar already-converted
examples as few-shot context, dramatically reducing hallucination.
"""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Default path for persisting the ChromaDB on disk
_DEFAULT_DB_PATH = Path(__file__).parent.parent.parent / "data" / "chroma_store"

# Seed examples — pre-loaded into the store on first use
# These cover the most common Oracle constructs
SEED_EXAMPLES = [
    {
        "oracle": "SELECT NVL(salary, 0), NVL(commission_pct, 0.05) FROM employees;",
        "tsql": "SELECT ISNULL(salary, 0), ISNULL(commission_pct, 0.05) FROM employees;",
        "note": "NVL → ISNULL",
    },
    {
        "oracle": "WHERE ROWNUM <= 10 ORDER BY salary DESC",
        "tsql": "TOP 10 ... ORDER BY salary DESC -- Move TOP after SELECT keyword",
        "note": "ROWNUM → TOP N",
    },
    {
        "oracle": "TO_DATE('2024-01-15', 'YYYY-MM-DD')",
        "tsql": "CONVERT(DATETIME2, '2024-01-15', 126)",
        "note": "TO_DATE with ISO format → CONVERT style 126",
    },
    {
        "oracle": "INSTR(last_name, 'a', 1)",
        "tsql": "CHARINDEX('a', last_name, 1)",
        "note": "INSTR parameter order reversed in CHARINDEX",
    },
    {
        "oracle": "ADD_MONTHS(hire_date, 6)",
        "tsql": "DATEADD(MONTH, 6, hire_date)",
        "note": "ADD_MONTHS → DATEADD(MONTH, n, date)",
    },
    {
        "oracle": "SYSDATE - 30",
        "tsql": "DATEADD(DAY, -30, GETDATE())",
        "note": "Oracle date arithmetic → DATEADD",
    },
    {
        "oracle": "FOR emp_rec IN (SELECT * FROM employees WHERE dept_id = p_dept) LOOP\n  v_count := v_count + 1;\nEND LOOP;",
        "tsql": "DECLARE @emp_id INT, @salary DECIMAL;\nDECLARE emp_cursor CURSOR FOR SELECT employee_id, salary FROM employees WHERE dept_id = @p_dept;\nOPEN emp_cursor;\nFETCH NEXT FROM emp_cursor INTO @emp_id, @salary;\nWHILE @@FETCH_STATUS = 0\nBEGIN\n  SET @v_count = @v_count + 1;\n  FETCH NEXT FROM emp_cursor INTO @emp_id, @salary;\nEND\nCLOSE emp_cursor;\nDEALLOCATE emp_cursor;",
        "note": "Cursor FOR loop → explicit DECLARE/OPEN/FETCH/CLOSE cursor",
    },
    {
        "oracle": "EXCEPTION\n  WHEN NO_DATA_FOUND THEN\n    v_result := 'NOT FOUND';\n  WHEN OTHERS THEN\n    RAISE;",
        "tsql": "END TRY\nBEGIN CATCH\n  IF ERROR_NUMBER() = 0  -- NO_DATA_FOUND check\n  BEGIN\n    SET @v_result = 'NOT FOUND';\n  END\n  ELSE\n  BEGIN\n    THROW;\n  END\nEND CATCH",
        "note": "EXCEPTION block → TRY...CATCH",
    },
    {
        "oracle": "seq_employee_id.NEXTVAL",
        "tsql": "NEXT VALUE FOR dbo.seq_employee_id",
        "note": "Sequence NEXTVAL → NEXT VALUE FOR",
    },
    {
        "oracle": "EXECUTE IMMEDIATE 'DELETE FROM ' || v_table || ' WHERE id = :1' USING p_id;",
        "tsql": "DECLARE @sql NVARCHAR(MAX) = N'DELETE FROM ' + @v_table + N' WHERE id = @p_id';\nEXEC sp_executesql @sql, N'@p_id INT', @p_id = @p_id;",
        "note": "EXECUTE IMMEDIATE with USING → sp_executesql",
    },
    {
        "oracle": "SELECT employee_id, LEVEL, manager_id\nFROM employees\nSTART WITH manager_id IS NULL\nCONNECT BY PRIOR employee_id = manager_id",
        "tsql": "WITH emp_hierarchy AS (\n    SELECT employee_id, manager_id, 0 AS depth\n    FROM employees\n    WHERE manager_id IS NULL\n    UNION ALL\n    SELECT e.employee_id, e.manager_id, h.depth + 1\n    FROM employees e\n    INNER JOIN emp_hierarchy h ON e.manager_id = h.employee_id\n)\nSELECT employee_id, depth AS [LEVEL], manager_id\nFROM emp_hierarchy",
        "note": "CONNECT BY → recursive CTE with depth counter for LEVEL",
    },
    {
        "oracle": "RAISE_APPLICATION_ERROR(-20001, 'Invalid employee ID: ' || TO_CHAR(p_id));",
        "tsql": "THROW 50000, N'Invalid employee ID: ' + CAST(@p_id AS NVARCHAR), 1;",
        "note": "RAISE_APPLICATION_ERROR → THROW",
    },
    {
        "oracle": "LPAD(employee_id, 8, '0')",
        "tsql": "RIGHT(REPLICATE('0', 8) + CAST(employee_id AS VARCHAR), 8)",
        "note": "LPAD with zero-padding pattern",
    },
]


class FewShotStore:
    """
    Vector store for Oracle→T-SQL few-shot examples.
    Uses ChromaDB (local, no server) with sentence-transformers embeddings.
    """

    def __init__(self, db_path: str = str(_DEFAULT_DB_PATH)):
        self.db_path = db_path
        self._collection = None
        self._embedder = None
        self._initialized = False

    def _lazy_init(self) -> bool:
        """Lazy initialization — only import heavy deps when first used."""
        if self._initialized:
            return True
        try:
            import chromadb
            from sentence_transformers import SentenceTransformer

            os.makedirs(self.db_path, exist_ok=True)
            client = chromadb.PersistentClient(path=self.db_path)
            self._collection = client.get_or_create_collection(
                name="plsql_examples",
                metadata={"hnsw:space": "cosine"},
            )
            self._embedder = SentenceTransformer("all-MiniLM-L6-v2")

            # Seed with built-in examples if collection is empty
            if self._collection.count() == 0:
                self._seed_examples()

            self._initialized = True
            return True
        except ImportError as e:
            logger.warning(
                "ChromaDB/sentence-transformers not available: %s. "
                "Few-shot retrieval disabled — install with: pip install chromadb sentence-transformers",
                e,
            )
            return False
        except Exception as e:
            logger.warning("Vector store init failed: %s. Few-shot retrieval disabled.", e)
            return False

    def _seed_examples(self) -> None:
        """Seed the store with built-in Oracle→T-SQL examples."""
        ids, embeddings, documents, metadatas = [], [], [], []
        for ex in SEED_EXAMPLES:
            ex_id = hashlib.md5(ex["oracle"].encode()).hexdigest()
            emb = self._embedder.encode(ex["oracle"]).tolist()
            ids.append(ex_id)
            embeddings.append(emb)
            documents.append(ex["oracle"])
            metadatas.append({"tsql": ex["tsql"], "note": ex.get("note", "")})

        self._collection.add(ids=ids, embeddings=embeddings, documents=documents, metadatas=metadatas)
        logger.info("Seeded vector store with %d examples", len(SEED_EXAMPLES))

    def retrieve(self, oracle_code: str, top_k: int = 3) -> list[dict]:
        """
        Retrieve the top-k most similar Oracle→T-SQL examples for the given code.

        Returns list of {"oracle": ..., "tsql": ..., "note": ...}
        """
        if not self._lazy_init():
            return []
        try:
            query_emb = self._embedder.encode(oracle_code).tolist()
            results = self._collection.query(
                query_embeddings=[query_emb],
                n_results=min(top_k, self._collection.count()),
            )
            examples = []
            for doc, meta in zip(results["documents"][0], results["metadatas"][0]):
                examples.append({
                    "oracle": doc,
                    "tsql": meta["tsql"],
                    "note": meta.get("note", ""),
                })
            return examples
        except Exception as e:
            logger.warning("Vector store retrieval failed: %s", e)
            return []

    def add_example(self, oracle: str, tsql: str, note: str = "") -> None:
        """Add a new converted example to the store (grows the few-shot pool over time)."""
        if not self._lazy_init():
            return
        try:
            ex_id = hashlib.md5(oracle.encode()).hexdigest()
            emb = self._embedder.encode(oracle).tolist()
            self._collection.upsert(
                ids=[ex_id],
                embeddings=[emb],
                documents=[oracle],
                metadatas=[{"tsql": tsql, "note": note}],
            )
        except Exception as e:
            logger.warning("Failed to add example to vector store: %s", e)

    def add_bulk(self, examples: list[dict]) -> None:
        """Add multiple examples at once."""
        for ex in examples:
            self.add_example(ex["oracle"], ex["tsql"], ex.get("note", ""))
