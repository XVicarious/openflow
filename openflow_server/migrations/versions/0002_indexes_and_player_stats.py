"""Add missing query indexes, drop redundant idx_progress_player, and add player_stats summary table.

Revision ID: 0002_indexes_and_player_stats
Revises: 0001_initial_schema
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision: str = "0002_indexes_and_player_stats"
down_revision: str | None = "0001_initial_schema"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_progress_player")
    op.execute("CREATE INDEX IF NOT EXISTS idx_sessions_player ON sessions(player_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_daily_best_streak "
        "ON daily_state(best_streak DESC, streak DESC, player_id ASC) WHERE best_streak > 0"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_trial_player_score "
        "ON time_trial_runs(player_id, score DESC, played_at ASC)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_trial_pack_score "
        "ON time_trial_runs(pack_id, score DESC, played_at ASC)"
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_trial_played_at ON time_trial_runs(played_at DESC)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS player_stats (
            player_id     BIGINT PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
            total_solved  INT NOT NULL DEFAULT 0,
            packs_touched INT NOT NULL DEFAULT 0,
            perfect_count INT NOT NULL DEFAULT 0,
            ach_count     INT NOT NULL DEFAULT 0
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_player_stats_rank "
        "ON player_stats(total_solved DESC, perfect_count DESC, player_id ASC)"
    )
    op.execute(
        """
        INSERT INTO player_stats (player_id, total_solved, packs_touched, perfect_count, ach_count)
        SELECT
            lp.player_id,
            COUNT(lp.level_idx),
            COUNT(DISTINCT lp.pack_id),
            COUNT(*) FILTER (WHERE lp.is_perfect),
            COALESCE((SELECT COUNT(*) FROM achievements a WHERE a.player_id = lp.player_id), 0)
        FROM level_progress lp
        GROUP BY lp.player_id
        ON CONFLICT (player_id) DO UPDATE SET
            total_solved = EXCLUDED.total_solved,
            packs_touched = EXCLUDED.packs_touched,
            perfect_count = EXCLUDED.perfect_count,
            ach_count = EXCLUDED.ach_count
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS player_stats")
    op.execute("DROP INDEX IF EXISTS idx_trial_played_at")
    op.execute("DROP INDEX IF EXISTS idx_trial_pack_score")
    op.execute("DROP INDEX IF EXISTS idx_trial_player_score")
    op.execute("DROP INDEX IF EXISTS idx_daily_best_streak")
    op.execute("DROP INDEX IF EXISTS idx_sessions_player")
    op.execute("CREATE INDEX IF NOT EXISTS idx_progress_player ON level_progress(player_id)")
