"""Add WebAuthn passkey_credentials and webauthn_challenges tables.

Revision ID: 0003_passkeys
Revises: 0002_indexes_and_player_stats
Create Date: 2026-12-28
"""

from __future__ import annotations

from alembic import op

revision: str = "0003_passkeys"
down_revision: str | None = "0002_indexes_and_player_stats"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS passkey_credentials (
            credential_id TEXT PRIMARY KEY,
            player_id     BIGINT NOT NULL REFERENCES players(id) ON DELETE CASCADE,
            public_key    BYTEA NOT NULL,
            sign_count    INT NOT NULL DEFAULT 0,
            transports    TEXT[] NOT NULL DEFAULT '{}',
            nickname      TEXT NOT NULL DEFAULT 'Passkey',
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            last_used_at  TIMESTAMPTZ
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_passkeys_player ON passkey_credentials(player_id)")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS webauthn_challenges (
            challenge_id TEXT PRIMARY KEY,
            player_id    BIGINT REFERENCES players(id) ON DELETE CASCADE,
            kind         TEXT NOT NULL,
            challenge    BYTEA NOT NULL,
            expires_at   TIMESTAMPTZ NOT NULL
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS idx_webauthn_challenges_expires ON webauthn_challenges(expires_at)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS webauthn_challenges")
    op.execute("DROP TABLE IF EXISTS passkey_credentials")
