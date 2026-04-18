"""
Repository ingestion — clone a GitHub repo and classify all PL/SQL files.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# PL/SQL file extensions
_PLSQL_EXTENSIONS = {
    ".pks": "PACKAGE_SPEC",
    ".pkb": "PACKAGE_BODY",
    ".prc": "PROCEDURE",
    ".sp":  "PROCEDURE",
    ".fnc": "FUNCTION",
    ".func": "FUNCTION",
    ".trg": "TRIGGER",
    ".trig": "TRIGGER",
    ".sql": "UNKNOWN",  # Requires content inspection
    ".ddl": "UNKNOWN",
}

# Regex patterns to detect object type from SQL content
_CONTENT_PATTERNS = [
    (re.compile(r'\bCREATE\s+(?:OR\s+REPLACE\s+)?PACKAGE\s+BODY\b', re.I), "PACKAGE_BODY"),
    (re.compile(r'\bCREATE\s+(?:OR\s+REPLACE\s+)?PACKAGE\b', re.I),      "PACKAGE_SPEC"),
    (re.compile(r'\bCREATE\s+(?:OR\s+REPLACE\s+)?PROCEDURE\b', re.I),    "PROCEDURE"),
    (re.compile(r'\bCREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\b', re.I),     "FUNCTION"),
    (re.compile(r'\bCREATE\s+(?:OR\s+REPLACE\s+)?TRIGGER\b', re.I),      "TRIGGER"),
    (re.compile(r'\bCREATE\s+TABLE\b', re.I),                             "TABLE"),
    (re.compile(r'\bCREATE\s+(?:UNIQUE\s+)?INDEX\b', re.I),               "INDEX"),
    (re.compile(r'\bCREATE\s+(?:MATERIALIZED\s+)?VIEW\b', re.I),          "VIEW"),
    (re.compile(r'\bCREATE\s+SEQUENCE\b', re.I),                          "SEQUENCE"),
    (re.compile(r'\bCREATE\s+TYPE\b', re.I),                              "TYPE"),
]

# Regex to extract schema.object_name from CREATE statement
_NAME_PATTERN = re.compile(
    r'\bCREATE\s+(?:OR\s+REPLACE\s+)?(?:PACKAGE\s+(?:BODY\s+)?|PROCEDURE\s+|'
    r'FUNCTION\s+|TRIGGER\s+|TABLE\s+|VIEW\s+|SEQUENCE\s+|TYPE\s+)'
    r'(?:(\w+)\.)?(\w+)',
    re.I,
)


@dataclass
class SqlObject:
    path: str
    object_type: str      # PROCEDURE, FUNCTION, PACKAGE_BODY, etc.
    schema: Optional[str]
    name: str
    raw_content: str
    file_size: int

    def __str__(self):
        return f"{self.object_type}: {self.schema or ''}.{self.name} ({self.path})"


def classify_files(repo_path: str, include_types: Optional[set] = None) -> list[SqlObject]:
    """
    Walk a repository directory and classify all PL/SQL files.

    Args:
        repo_path:     Path to the cloned repository root
        include_types: Optional filter (e.g. {"PROCEDURE", "FUNCTION"})

    Returns:
        List of SqlObject instances, sorted by file size ascending
        (smaller objects first — usually fewer dependencies)
    """
    objects = []
    root = Path(repo_path)

    if not root.exists():
        raise FileNotFoundError(f"Repository path not found: {repo_path}")

    for file_path in root.rglob("*"):
        if not file_path.is_file():
            continue

        ext = file_path.suffix.lower()
        if ext not in _PLSQL_EXTENSIONS:
            continue

        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except Exception as e:
            logger.warning("Could not read %s: %s", file_path, e)
            continue

        # Skip empty files
        if not content.strip():
            continue

        # Determine object type
        obj_type = _PLSQL_EXTENSIONS[ext]
        if obj_type == "UNKNOWN":
            obj_type = _detect_type_from_content(content)

        if obj_type == "UNKNOWN":
            logger.debug("Skipping unrecognized file: %s", file_path)
            continue

        if include_types and obj_type not in include_types:
            continue

        # Extract schema and name
        schema, name = _extract_name(content, file_path.stem)

        objects.append(
            SqlObject(
                path=str(file_path),
                object_type=obj_type,
                schema=schema,
                name=name,
                raw_content=content,
                file_size=file_path.stat().st_size,
            )
        )

    logger.info(
        "Classified %d SQL objects in %s",
        len(objects),
        repo_path,
    )
    return sorted(objects, key=lambda o: o.file_size)


def clone_repository(url: str, dest: str, branch: Optional[str] = None) -> str:
    """
    Clone a GitHub repository to a local directory.

    Args:
        url:    GitHub repository URL (https or ssh)
        dest:   Local destination directory
        branch: Optional branch name

    Returns:
        Path to the cloned repository
    """
    try:
        from git import Repo, GitCommandError
    except ImportError:
        raise ImportError(
            "GitPython not installed. Run: pip install GitPython"
        )

    dest_path = Path(dest)
    if dest_path.exists() and any(dest_path.iterdir()):
        logger.info("Repository already cloned at %s — using existing", dest)
        return str(dest_path)

    dest_path.mkdir(parents=True, exist_ok=True)
    logger.info("Cloning %s → %s", url, dest)
    try:
        kwargs = {"depth": 1}  # Shallow clone for speed
        if branch:
            kwargs["branch"] = branch
        Repo.clone_from(url, dest_path, **kwargs)
        logger.info("Clone complete")
        return str(dest_path)
    except GitCommandError as e:
        raise RuntimeError(f"Git clone failed: {e}") from e


def _detect_type_from_content(content: str) -> str:
    """Detect Oracle object type from the first 2000 characters of content."""
    header = content[:2000]
    for pattern, obj_type in _CONTENT_PATTERNS:
        if pattern.search(header):
            return obj_type
    return "UNKNOWN"


def _extract_name(content: str, fallback_name: str) -> tuple[Optional[str], str]:
    """Extract schema and object name from a CREATE statement."""
    m = _NAME_PATTERN.search(content[:1000])
    if m:
        return m.group(1), m.group(2)
    return None, fallback_name
