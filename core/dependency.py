"""
Dependency graph builder and topological sorter.

Builds a DAG of Oracle objects by parsing CALL/EXEC references within
procedure bodies, then applies Kahn's algorithm for topological sort.
This determines the order in which objects must be converted and compiled
(dependencies before dependents).
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


@dataclass
class DependencyGraph:
    nodes: set[str] = field(default_factory=set)
    edges: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))  # A → B: A depends on B
    cycles: list[list[str]] = field(default_factory=list)

    def add_dependency(self, dependent: str, dependency: str) -> None:
        """Register that `dependent` depends on `dependency`."""
        self.nodes.add(dependent)
        self.nodes.add(dependency)
        self.edges[dependent].add(dependency)

    def topological_batches(self) -> list[list[str]]:
        """
        Kahn's algorithm — returns objects in compilation order as batches.
        Objects in the same batch have no dependencies on each other and
        can be converted in parallel.

        Returns:
            List of batches. Each batch is a list of object names.
            Objects within a batch are independent (safe to parallelize).
        """
        # Build in-degree map
        in_degree: dict[str, int] = {node: 0 for node in self.nodes}
        # Reverse edges: dependency → dependents
        reverse: dict[str, set[str]] = defaultdict(set)
        for dependent, dependencies in self.edges.items():
            for dep in dependencies:
                in_degree[dependent] += 1
                reverse[dep].add(dependent)

        # Start with nodes that have no dependencies
        queue = deque(node for node, deg in in_degree.items() if deg == 0)
        batches = []
        visited = 0

        while queue:
            batch = []
            batch_size = len(queue)
            for _ in range(batch_size):
                node = queue.popleft()
                batch.append(node)
                visited += 1
                # Reduce in-degree for all dependents
                for dependent in reverse[node]:
                    in_degree[dependent] -= 1
                    if in_degree[dependent] == 0:
                        queue.append(dependent)
            batches.append(batch)

        # If not all nodes were visited, there are cycles
        if visited < len(self.nodes):
            remaining = {n for n, d in in_degree.items() if d > 0}
            self.cycles = [list(remaining)]
            logger.warning(
                "Circular dependencies detected among %d objects: %s. "
                "These will need manual architectural review.",
                len(remaining),
                list(remaining)[:10],
            )
            # Add cyclic nodes as a final batch for best-effort conversion
            batches.append(list(remaining))

        return batches


# ── Reference extraction ──────────────────────────────────────────────────────

# Patterns for detecting calls to other procedures/functions
_CALL_PATTERNS = [
    # EXEC/EXECUTE procedure_name
    re.compile(r'\b(?:EXEC(?:UTE)?)\s+(?:(\w+)\.)?(\w+)\s*(?:\(|;|\s)', re.I),
    # Direct function call: schema.func(
    re.compile(r'\b(\w+)\.(\w+)\s*\(', re.I),
    # Package.procedure notation: pkg.proc(
    re.compile(r'\b(\w+)\.(\w+)\b', re.I),
]

# Patterns for table/view references
_TABLE_PATTERNS = [
    re.compile(r'\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+(?:(\w+)\.)?(\w+)\b', re.I),
]


def build_dependency_graph(objects: list) -> DependencyGraph:
    """
    Build a dependency graph from a list of SqlObject instances.

    For each object, parse its body for:
    - EXEC/CALL references to other procedures
    - Table/view references (via FROM, JOIN, INTO, UPDATE)

    Args:
        objects: List of SqlObject instances from ingest.classify_files()

    Returns:
        DependencyGraph with edges representing "A depends on B"
    """
    graph = DependencyGraph()

    # Build lookup: name → canonical key
    known_objects: dict[str, str] = {}
    for obj in objects:
        key = _obj_key(obj.schema, obj.name)
        known_objects[obj.name.upper()] = key
        if obj.schema:
            known_objects[f"{obj.schema.upper()}.{obj.name.upper()}"] = key
        graph.nodes.add(key)

    # Parse each object for references to other known objects
    for obj in objects:
        dependent_key = _obj_key(obj.schema, obj.name)
        refs = _extract_references(obj.raw_content)

        for ref_schema, ref_name in refs:
            ref_upper = ref_name.upper()
            full_ref = f"{ref_schema.upper()}.{ref_upper}" if ref_schema else None

            # Resolve to known object
            dep_key = (
                known_objects.get(full_ref)
                or known_objects.get(ref_upper)
            )

            if dep_key and dep_key != dependent_key:
                graph.add_dependency(dependent_key, dep_key)
                logger.debug("Dependency: %s → %s", dependent_key, dep_key)

    logger.info(
        "Dependency graph: %d nodes, %d edges",
        len(graph.nodes),
        sum(len(v) for v in graph.edges.values()),
    )
    return graph


def _extract_references(sql: str) -> list[tuple[Optional[str], str]]:
    """Extract all object references from SQL text."""
    refs = []
    for pattern in _CALL_PATTERNS + _TABLE_PATTERNS:
        for m in pattern.finditer(sql):
            schema = m.group(1) if m.lastindex >= 1 else None
            name = m.group(2) if m.lastindex >= 2 else m.group(1)
            if name and not _is_keyword(name):
                refs.append((schema, name))
    return refs


def _obj_key(schema: Optional[str], name: str) -> str:
    if schema:
        return f"{schema.upper()}.{name.upper()}"
    return name.upper()


_SQL_KEYWORDS = {
    "SELECT", "FROM", "WHERE", "JOIN", "INNER", "OUTER", "LEFT", "RIGHT",
    "ON", "AND", "OR", "NOT", "IN", "IS", "NULL", "TRUE", "FALSE",
    "INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER", "TABLE",
    "VIEW", "INDEX", "BEGIN", "END", "IF", "ELSE", "THEN", "LOOP",
    "CURSOR", "DECLARE", "RETURN", "COMMIT", "ROLLBACK",
}


def _is_keyword(name: str) -> bool:
    return name.upper() in _SQL_KEYWORDS
