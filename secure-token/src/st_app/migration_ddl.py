"""Idempotent raw-DDL execution for Alembic revisions.

Early databases were built by a base revision that ran ``Base.metadata.create_all`` over the whole ORM, so
tables, columns and constraints added by later revisions may already exist. Revisions that issue raw DDL route
it through :func:`execute`, which rewrites each statement into a form PostgreSQL treats as a no-op when the
object is already present. On a fresh database the result is identical to the original DDL.
"""
from __future__ import annotations

import re

from alembic import op

_IF_NOT_EXISTS = (
    (re.compile(r"\bCREATE (TABLE|SEQUENCE) (?!IF NOT EXISTS)", re.IGNORECASE), r"CREATE \1 IF NOT EXISTS "),
    (re.compile(r"\bCREATE (UNIQUE )?INDEX (?!IF NOT EXISTS)", re.IGNORECASE), r"CREATE \1INDEX IF NOT EXISTS "),
    (re.compile(r"\bADD COLUMN (?!IF NOT EXISTS)", re.IGNORECASE), "ADD COLUMN IF NOT EXISTS "),
)
_OR_REPLACE = re.compile(r"^\s*CREATE (FUNCTION|TRIGGER)\b", re.IGNORECASE)
_GUARDED = re.compile(r"\bADD CONSTRAINT\b|^\s*CREATE POLICY\b", re.IGNORECASE)


def idempotent_sql(statement: str) -> str:
    """Return ``statement`` rewritten so that re-running it against an existing object succeeds."""
    sql = statement
    for pattern, replacement in _IF_NOT_EXISTS:
        sql = pattern.sub(replacement, sql)
    sql = _OR_REPLACE.sub(lambda match: f"CREATE OR REPLACE {match.group(1).upper()}", sql, count=1)
    if _GUARDED.search(sql) and "$$" not in sql:
        sql = (
            "DO $st_ddl$ BEGIN "
            f"{sql}; "
            "EXCEPTION WHEN duplicate_object OR duplicate_table THEN NULL; "
            "END $st_ddl$"
        )
    return sql


def execute(statement: str) -> None:
    """Run one raw DDL statement idempotently."""
    op.execute(idempotent_sql(statement))
