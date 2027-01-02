"""Add level_progress.level_hash and archived_solves table for #19 Option A.

Revision ID: 0004_level_hash_and_archived_solves
Revises: 0003_passkeys
Create Date: 2027-01-02
"""

from __future__ import annotations

from alembic import op

revision: str = "0004_level_hash_and_archived_solves"
down_revision: str | None = "0003_passkeys"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE level_progress ADD COLUMN IF NOT EXISTS level_hash TEXT")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS archived_solves (
            player_id    BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
            pack_id      TEXT NOT NULL,
            level_hash   TEXT NOT NULL,
            best_moves   INT NOT NULL,
            best_strokes INT,
            is_perfect   BOOLEAN NOT NULL DEFAULT FALSE,
            solved_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (player_id, pack_id, level_hash)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_archived_solves_player ON archived_solves(player_id)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS archived_solves")
    op.execute("ALTER TABLE level_progress DROP COLUMN IF EXISTS level_hash")
