"""
Applies the additional-table migration SQL files in database/migrations/
(sorted by filename) to the configured MySQL database.

Existing tables from cloud_guardian_mysql_setup.sql are never dropped or
altered - every migration uses CREATE TABLE IF NOT EXISTS / idempotent DDL.
"""
import os
import re

from sqlalchemy import text

from app.extensions import db

# Files applied in this order; applied-set is tracked in app_settings.
MIGRATION_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),  # project root
    "database",
    "migrations",
)

_MIGRATION_TRACKER_KEY = "applied_migrations"


def _already_applied() -> set:
    from app.models import AppSetting

    try:
        raw = AppSetting.get(_MIGRATION_TRACKER_KEY, "") or ""
        return {s for s in raw.split(",") if s}
    except Exception:
        # app_settings table does not exist yet (first migration run)
        return set()


def _mark_applied(filename: str) -> None:
    from app.models import AppSetting

    applied = _already_applied()
    applied.add(filename)
    AppSetting.set(_MIGRATION_TRACKER_KEY, ",".join(sorted(applied)))


def _split_statements(sql_text: str):
    """Very small SQL splitter good enough for our migration files
    (no stored procedures / DELIMITER blocks)."""
    for stmt in sql_text.split(";"):
        cleaned = "\n".join(
            line for line in stmt.splitlines() if not line.strip().startswith("--")
        ).strip()
        if cleaned:
            yield cleaned


def _adapt_for_dialect(sql: str, dialect: str) -> str:
    """Make the migration files runnable on both MySQL and SQLite (tests).
    MySQL-specific fragments are stripped only for SQLite."""
    if dialect != "sqlite":
        return sql
    import re

    sql = re.sub(r"(?im)^\s*USE\s+\w+\s*$", "", sql)
    sql = re.sub(r"\)\s*ENGINE=InnoDB\s*DEFAULT\s*CHARSET=\w+\s*;", ");", sql)
    sql = sql.replace("NOW()", "CURRENT_TIMESTAMP")
    sql = re.sub(r"(?im)^\s*KEY\s+.*$", "", sql)
    sql = re.sub(r"(?im)^\s*UNIQUE\s+KEY\s+.*$", "", sql)
    return sql


def apply_migrations(verbose: bool = False) -> int:
    applied = _already_applied()
    files = sorted(f for f in os.listdir(MIGRATION_DIR) if f.endswith(".sql"))
    count = 0
    for filename in files:
        if filename in applied:
            if verbose:
                print(f"  skip (already applied): {filename}")
            continue
        path = os.path.join(MIGRATION_DIR, filename)
        with open(path, "r", encoding="utf-8") as fh:
            sql = fh.read()
        if not re.search(r"\bCREATE\b", sql, re.IGNORECASE):
            continue  # nothing to apply on this engine (e.g. sqlite note file)
        dialect = db.engine.dialect.name
        for stmt in _split_statements(_adapt_for_dialect(sql, dialect)):
            db.session.execute(text(stmt))
        _mark_applied(filename)
        count += 1
        if verbose:
            print(f"  applied: {filename}")
    db.session.commit()
    return count
