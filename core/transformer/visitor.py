"""
Base transformation visitor and context.

The TransformContext carries shared state (mapping registry, config) across
all rule visitors. Each rule module registers itself as a visitor that
transforms specific AST node types.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

from core.mapping import MappingRegistry
from core.parser.ast_nodes import UnresolvedNode

logger = logging.getLogger(__name__)


@dataclass
class ConversionLogEntry:
    object_name: str
    node_type: str
    rule_applied: str
    from_text: str
    to_text: str
    is_unresolved: bool = False
    reason_code: str = ""


@dataclass
class TransformContext:
    """Shared state passed through all transformation visitors."""
    mapping: MappingRegistry
    target_sql_server_version: int = 2019
    package_name: Optional[str] = None      # Set when processing a package body
    current_object: str = ""
    log: list[ConversionLogEntry] = field(default_factory=list)
    unresolved_nodes: list[UnresolvedNode] = field(default_factory=list)

    def record(
        self,
        node_type: str,
        rule: str,
        from_text: str,
        to_text: str,
    ) -> None:
        self.log.append(
            ConversionLogEntry(
                object_name=self.current_object,
                node_type=node_type,
                rule_applied=rule,
                from_text=from_text,
                to_text=to_text,
            )
        )

    def flag_unresolved(self, node: UnresolvedNode) -> None:
        self.unresolved_nodes.append(node)
        self.log.append(
            ConversionLogEntry(
                object_name=self.current_object,
                node_type=node.node_type,
                rule_applied="UNRESOLVED",
                from_text=node.original_text,
                to_text="",
                is_unresolved=True,
                reason_code=node.reason_code,
            )
        )

    @property
    def supports_datetrunc(self) -> bool:
        """DATETRUNC was added in SQL Server 2022."""
        return self.target_sql_server_version >= 2022

    @property
    def supports_sequences(self) -> bool:
        """Sequences were added in SQL Server 2012."""
        return self.target_sql_server_version >= 2012
