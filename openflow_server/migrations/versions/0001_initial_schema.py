"""Initial OpenFlow PostgreSQL schema.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-27
"""

from __future__ import annotations

from pathlib import Path

from alembic import op

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None

_SCHEMA_PATH = Path(__file__).resolve().parents[2] / "schema.sql"


def upgrade() -> None:
    raw_sql = _SCHEMA_PATH.read_text(encoding="utf-8")
    for stmt in raw_sql.split(";"):
        cleaned = "\n".join(
            line for line in stmt.splitlines() if not line.strip().startswith("--")
        ).strip()
        if cleaned:
            op.execute(cleaned)


def downgrade() -> None:
    for table in (
        "site_metrics_daily",
        "player_settings",
        "achievements",
        "time_trial_runs",
        "weekly_completions",
        "daily_state",
        "level_progress",
        "packs",
        "sessions",
        "players",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table} CASCADE")
