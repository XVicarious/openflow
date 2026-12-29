"""Database pool, stdlib scrypt auth helpers, and PostgreSQL repository."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from openflow_server.achievements import VALID_CODES, evaluate_achievements

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SESSION_COOKIE = "openflow_session"
_SCRYPT_N = 1 << 14
_SCRYPT_R = 8
_SCRYPT_P = 1


def hash_password(password: str) -> str:
    """Hash a password with stdlib scrypt (salted)."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    try:
        algo, n_s, r_s, p_s, salt_hex, dk_hex = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
        )
        return hmac.compare_digest(dk, bytes.fromhex(dk_hex))
    except Exception:
        return False


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_session_token() -> tuple[str, str]:
    """Return (raw_cookie_token, sha256_db_hash)."""
    raw = secrets.token_urlsafe(32)
    return raw, hash_session_token(raw)


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


class PostgresStore:
    """Thin synchronous psycopg3 connection-pool repository."""

    def __init__(self, database_url: str | None = None) -> None:
        from psycopg_pool import ConnectionPool

        url = database_url or os.environ.get("DATABASE_URL", "")
        if not url:
            raise RuntimeError("DATABASE_URL environment variable is required")
        self.pool = ConnectionPool(url, min_size=1, max_size=10, open=True)
        self._metrics_lock = threading.Lock()
        self._metrics_buf: dict[tuple[str, str], int] = {}
        self._metrics_pending = 0
        self._metrics_last_flush = time.monotonic()

    def close(self) -> None:
        self.flush_metrics()
        self.pool.close()

    def init_schema(self) -> None:
        sql_bytes = SCHEMA_PATH.read_bytes()
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(sql_bytes)
            conn.commit()

    def register_player(self, username: str, password: str, display_name: str | None = None) -> dict[str, Any]:
        uname = username.strip().lower()
        dname = (display_name or username).strip()[:40]
        pw_hash = hash_password(password)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO players (username, display_name, password_hash)
                    VALUES (%s, %s, %s)
                    RETURNING id, username, display_name, is_admin
                    """,
                    (uname, dname, pw_hash),
                )
                row = cur.fetchone()
            conn.commit()
        assert row is not None
        return {"id": row[0], "username": row[1], "display_name": row[2], "is_admin": bool(row[3])}

    def authenticate_player(self, username: str, password: str) -> dict[str, Any] | None:
        uname = username.strip().lower()
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, username, display_name, password_hash, is_admin FROM players WHERE username = %s",
                    (uname,),
                )
                row = cur.fetchone()
        if row is None or not verify_password(password, row[3]):
            return None
        return {"id": row[0], "username": row[1], "display_name": row[2], "is_admin": bool(row[4])}

    def create_session(self, player_id: int, days: int = 30) -> str:
        raw, token_hash = new_session_token()
        expires = datetime.now(timezone.utc) + timedelta(days=days)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO sessions (token_hash, player_id, expires_at) VALUES (%s, %s, %s)",
                    (token_hash, player_id, expires),
                )
            conn.commit()
        return raw

    def get_player_by_session(self, raw_token: str | None) -> dict[str, Any] | None:
        if not raw_token:
            return None
        token_hash = hash_session_token(raw_token)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT p.id, p.username, p.display_name, p.is_admin
                    FROM sessions s
                    JOIN players p ON p.id = s.player_id
                    WHERE s.token_hash = %s AND s.expires_at > NOW()
                    """,
                    (token_hash,),
                )
                row = cur.fetchone()
        if row is None:
            return None
        return {"id": row[0], "username": row[1], "display_name": row[2], "is_admin": bool(row[3])}

    def delete_session(self, raw_token: str | None) -> None:
        if not raw_token:
            return
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM sessions WHERE token_hash = %s", (hash_session_token(raw_token),))
            conn.commit()

    def _recompute_achievements(self, cur: Any, player_id: int) -> list[str]:
        cur.execute(
            """
            SELECT
                COUNT(*),
                COUNT(DISTINCT pack_id),
                COUNT(*) FILTER (WHERE is_perfect),
                COUNT(DISTINCT pack_id) FILTER (WHERE pack_id LIKE '%%-sample'),
                COUNT(*) FILTER (WHERE pack_id LIKE 'courtyard-%%' OR pack_id LIKE 'combined-walls-%%' OR pack_id LIKE 'partial-%%'),
                COUNT(*) FILTER (WHERE pack_id LIKE 'warps-%%' OR pack_id LIKE 'combined-walls-warps-%%'),
                COUNT(*) FILTER (WHERE pack_id LIKE 'links-%%' OR pack_id LIKE 'one-stroke-%%'),
                COUNT(*) FILTER (WHERE pack_id LIKE 'bridges-%%' OR pack_id LIKE '%%knot%%' OR pack_id LIKE '%%overpass%%'),
                COUNT(*) FILTER (WHERE pack_id ~ '(15x15|16x16|14x16)')
            FROM level_progress WHERE player_id = %s
            """,
            (player_id,),
        )
        (
            total_solved,
            packs_touched,
            perfect_count,
            sample_packs_touched,
            walls_solved,
            warps_solved,
            links_solved,
            bridges_solved,
            giant_solved,
        ) = cur.fetchone()
        cur.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE s.cnt >= p.level_count),
                COUNT(*) FILTER (WHERE s.perf_cnt >= p.level_count)
            FROM (
                SELECT pack_id, COUNT(*) AS cnt, COUNT(*) FILTER (WHERE is_perfect) AS perf_cnt
                FROM level_progress
                WHERE player_id = %s
                GROUP BY pack_id
            ) s
            JOIN packs p ON p.pack_id = s.pack_id
            WHERE p.level_count > 0 AND p.pack_id NOT LIKE '%%-sample'
            """,
            (player_id,),
        )
        prow = cur.fetchone()
        packs_cleared, packs_perfected = (prow[0] or 0, prow[1] or 0) if prow else (0, 0)
        cur.execute("SELECT COALESCE(best_streak, 0) FROM daily_state WHERE player_id = %s", (player_id,))
        row = cur.fetchone()
        best_streak = row[0] if row else 0
        cur.execute("SELECT COUNT(*) FROM weekly_completions WHERE player_id = %s", (player_id,))
        weekly_count = cur.fetchone()[0]
        cur.execute("SELECT COALESCE(MAX(score), 0) FROM time_trial_runs WHERE player_id = %s", (player_id,))
        best_trial = cur.fetchone()[0]

        codes = evaluate_achievements(
            total_solved=total_solved,
            packs_touched=packs_touched,
            perfect_count=perfect_count,
            best_streak=best_streak,
            weekly_count=weekly_count,
            best_trial_score=best_trial,
            packs_cleared=packs_cleared,
            packs_perfected=packs_perfected,
            sample_packs_touched=sample_packs_touched,
            walls_solved=walls_solved,
            warps_solved=warps_solved,
            links_solved=links_solved,
            bridges_solved=bridges_solved,
            giant_solved=giant_solved,
        )
        for code in codes:
            cur.execute(
                "INSERT INTO achievements (player_id, code) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (player_id, code),
            )
        cur.execute("SELECT code FROM achievements WHERE player_id = %s ORDER BY code", (player_id,))
        ach_list = [r[0] for r in cur.fetchall()]
        cur.execute(
            """
            INSERT INTO player_stats (player_id, total_solved, packs_touched, perfect_count, ach_count)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (player_id) DO UPDATE SET
                total_solved = EXCLUDED.total_solved,
                packs_touched = EXCLUDED.packs_touched,
                perfect_count = EXCLUDED.perfect_count,
                ach_count = EXCLUDED.ach_count
            WHERE (player_stats.total_solved, player_stats.packs_touched, player_stats.perfect_count, player_stats.ach_count)
                IS DISTINCT FROM (EXCLUDED.total_solved, EXCLUDED.packs_touched, EXCLUDED.perfect_count, EXCLUDED.ach_count)
            """,
            (player_id, total_solved, packs_touched, perfect_count, len(ach_list)),
        )
        return ach_list

    def upsert_progress(
        self,
        player_id: int,
        pack_id: str,
        level_idx: int,
        moves: int,
        strokes: int | None = None,
        is_perfect: bool = False,
    ) -> list[str]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO level_progress (player_id, pack_id, level_idx, best_moves, best_strokes, is_perfect)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (player_id, pack_id, level_idx) DO UPDATE SET
                        best_moves = LEAST(level_progress.best_moves, EXCLUDED.best_moves),
                        best_strokes = CASE
                            WHEN level_progress.best_strokes IS NULL THEN EXCLUDED.best_strokes
                            WHEN EXCLUDED.best_strokes IS NULL THEN level_progress.best_strokes
                            ELSE LEAST(level_progress.best_strokes, EXCLUDED.best_strokes)
                        END,
                        is_perfect = level_progress.is_perfect OR EXCLUDED.is_perfect
                    WHERE
                        EXCLUDED.best_moves < level_progress.best_moves
                        OR (EXCLUDED.best_strokes IS NOT NULL AND (level_progress.best_strokes IS NULL OR EXCLUDED.best_strokes < level_progress.best_strokes))
                        OR (EXCLUDED.is_perfect AND NOT level_progress.is_perfect)
                    """,
                    (player_id, pack_id, level_idx, moves, strokes, is_perfect),
                )
                achs = self._recompute_achievements(cur, player_id)
            conn.commit()
        return achs

    def record_daily_solve(self, player_id: int, date_key: str) -> dict[str, Any]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT streak, best_streak, last_date FROM daily_state WHERE player_id = %s", (player_id,))
                row = cur.fetchone()
                streak, best_streak, last_date = row if row else (0, 0, None)
                updated_daily = False
                if last_date != date_key and (last_date is None or date_key > last_date):
                    try:
                        yest = (datetime.strptime(date_key, "%Y-%m-%d").date() - timedelta(days=1)).isoformat()
                    except ValueError:
                        yest = ""
                    streak = (streak + 1) if last_date == yest else 1
                    best_streak = max(best_streak, streak)
                    last_date = date_key
                    updated_daily = True
                    cur.execute(
                        """
                        INSERT INTO daily_state (player_id, streak, best_streak, last_date)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (player_id) DO UPDATE SET
                            streak = EXCLUDED.streak,
                            best_streak = EXCLUDED.best_streak,
                            last_date = EXCLUDED.last_date
                        """,
                        (player_id, streak, best_streak, last_date),
                    )
                if updated_daily:
                    achs = self._recompute_achievements(cur, player_id)
                else:
                    cur.execute("SELECT code FROM achievements WHERE player_id = %s ORDER BY code", (player_id,))
                    achs = [r[0] for r in cur.fetchall()]
            conn.commit()
        return {"streak": streak, "best_streak": best_streak, "last_date": last_date, "achievements": achs}

    def record_weekly_solve(self, player_id: int, week_key: str) -> list[str]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO weekly_completions (player_id, week_key) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                    (player_id, week_key),
                )
                achs = self._recompute_achievements(cur, player_id)
            conn.commit()
        return achs

    def record_time_trial(self, player_id: int, pack_id: str, score: int, duration_s: int) -> dict[str, Any]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO time_trial_runs (player_id, pack_id, score, duration_s) VALUES (%s, %s, %s, %s)",
                    (player_id, pack_id, score, duration_s),
                )
                cur.execute("SELECT COALESCE(MAX(score), 0) FROM time_trial_runs WHERE player_id = %s", (player_id,))
                row = cur.fetchone()
                best = row[0] if row else 0
                achs = self._recompute_achievements(cur, player_id)
            conn.commit()
        return {"trial_best": best, "achievements": achs}

    def save_settings(self, player_id: int, settings: dict[str, Any]) -> None:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO player_settings (player_id, settings_json, updated_at)
                    VALUES (%s, %s::jsonb, NOW())
                    ON CONFLICT (player_id) DO UPDATE SET
                        settings_json = EXCLUDED.settings_json,
                        updated_at = NOW()
                    """,
                    (player_id, json.dumps(settings)),
                )
            conn.commit()

    def get_sync_snapshot(self, player_id: int) -> dict[str, Any]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT pack_id, level_idx, best_moves, best_strokes, is_perfect FROM level_progress WHERE player_id = %s",
                    (player_id,),
                )
                progress: dict[str, dict[str, Any]] = {}
                for pack_id, level_idx, best_moves, best_strokes, is_perfect in cur.fetchall():
                    progress.setdefault(pack_id, {})[str(level_idx)] = {
                        "solved": True,
                        "moves": best_moves,
                        "strokes": best_strokes,
                        "perfect": bool(is_perfect),
                    }
                cur.execute("SELECT streak, best_streak, last_date FROM daily_state WHERE player_id = %s", (player_id,))
                dr = cur.fetchone()
                daily = (
                    {"streak": dr[0], "bestStreak": dr[1], "lastDate": dr[2]}
                    if dr
                    else {"streak": 0, "bestStreak": 0, "lastDate": None}
                )
                cur.execute("SELECT week_key FROM weekly_completions WHERE player_id = %s ORDER BY week_key", (player_id,))
                weekly = [r[0] for r in cur.fetchall()]
                cur.execute("SELECT COALESCE(MAX(score), 0) FROM time_trial_runs WHERE player_id = %s", (player_id,))
                trow = cur.fetchone()
                trial_best = trow[0] if trow else 0
                cur.execute("SELECT settings_json FROM player_settings WHERE player_id = %s", (player_id,))
                sr = cur.fetchone()
                settings = sr[0] if sr and isinstance(sr[0], dict) else {}
                cur.execute("SELECT code FROM achievements WHERE player_id = %s ORDER BY code", (player_id,))
                achs = [r[0] for r in cur.fetchall()]
        return {
            "progress": progress,
            "daily": daily,
            "weekly": weekly,
            "trial_best": trial_best,
            "settings": settings,
            "achievements": achs,
        }

    def merge_sync_import(self, player_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Merge a full client localStorage dump into Postgres using keep-best rules."""
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                raw_prog = payload.get("progress") or {}
                prog_rows: list[tuple[int, str, int, int, int | None, bool]] = []
                for pack_id, levels in raw_prog.items():
                    if not isinstance(levels, dict):
                        continue
                    pk_str = str(pack_id)[:120]
                    for idx_s, rec in levels.items():
                        if not isinstance(rec, dict) or not rec.get("solved"):
                            continue
                        if isinstance(idx_s, bool):
                            continue
                        try:
                            li = int(idx_s)
                            mv_raw = rec.get("moves", 1)
                            if isinstance(mv_raw, bool):
                                continue
                            mv = max(1, int(mv_raw))
                        except (TypeError, ValueError):
                            continue
                        if li < 0 or li > 10000:
                            continue
                        st_raw = rec.get("strokes")
                        st = int(st_raw) if isinstance(st_raw, (int, float)) and not isinstance(st_raw, bool) and st_raw >= 0 else None
                        perf = bool(rec.get("perfect", False))
                        prog_rows.append((player_id, pk_str, li, mv, st, perf))
                if prog_rows:
                    cur.executemany(
                        """
                        INSERT INTO level_progress (player_id, pack_id, level_idx, best_moves, best_strokes, is_perfect)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (player_id, pack_id, level_idx) DO UPDATE SET
                            best_moves = LEAST(level_progress.best_moves, EXCLUDED.best_moves),
                            best_strokes = CASE
                                WHEN level_progress.best_strokes IS NULL THEN EXCLUDED.best_strokes
                                WHEN EXCLUDED.best_strokes IS NULL THEN level_progress.best_strokes
                                ELSE LEAST(level_progress.best_strokes, EXCLUDED.best_strokes)
                            END,
                            is_perfect = level_progress.is_perfect OR EXCLUDED.is_perfect
                        WHERE
                            EXCLUDED.best_moves < level_progress.best_moves
                            OR (EXCLUDED.best_strokes IS NOT NULL AND (level_progress.best_strokes IS NULL OR EXCLUDED.best_strokes < level_progress.best_strokes))
                            OR (EXCLUDED.is_perfect AND NOT level_progress.is_perfect)
                        """,
                        prog_rows,
                    )
                raw_daily = payload.get("daily") or {}
                raw_last_date = str(raw_daily.get("lastDate") or "") if isinstance(raw_daily, dict) else ""
                if isinstance(raw_daily, dict) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_last_date):
                    raw_s = raw_daily.get("streak", 0)
                    raw_b = raw_daily.get("bestStreak", 0)
                    s_val = 0 if isinstance(raw_s, bool) else max(0, min(100000, int(raw_s)))
                    b_val = 0 if isinstance(raw_b, bool) else max(0, min(100000, int(raw_b)))
                    cur.execute(
                        """
                        INSERT INTO daily_state (player_id, streak, best_streak, last_date)
                        VALUES (%s, %s, %s, %s)
                        ON CONFLICT (player_id) DO UPDATE SET
                            streak = GREATEST(daily_state.streak, EXCLUDED.streak),
                            best_streak = GREATEST(daily_state.best_streak, EXCLUDED.best_streak),
                            last_date = COALESCE(GREATEST(daily_state.last_date, EXCLUDED.last_date), daily_state.last_date)
                        """,
                        (player_id, s_val, b_val, raw_last_date),
                    )
                weekly_rows = [
                    (player_id, wk)
                    for wk in (payload.get("weekly") or [])
                    if isinstance(wk, str) and re.fullmatch(r"\d{4}-W\d{2}", wk)
                ]
                if weekly_rows:
                    cur.executemany(
                        "INSERT INTO weekly_completions (player_id, week_key) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        weekly_rows,
                    )
                raw_settings = payload.get("settings")
                if isinstance(raw_settings, dict) and raw_settings:
                    cur.execute(
                        """
                        INSERT INTO player_settings (player_id, settings_json, updated_at)
                        VALUES (%s, %s::jsonb, NOW())
                        ON CONFLICT (player_id) DO UPDATE SET
                            settings_json = EXCLUDED.settings_json,
                            updated_at = NOW()
                        """,
                        (player_id, json.dumps(raw_settings)),
                    )
                raw_achs = payload.get("achievements")
                client_codes: list[str] = []
                if isinstance(raw_achs, dict):
                    client_codes = [c for c in raw_achs.keys() if isinstance(c, str) and c in VALID_CODES]
                elif isinstance(raw_achs, list):
                    client_codes = [c for c in raw_achs if isinstance(c, str) and c in VALID_CODES]
                if client_codes:
                    cur.executemany(
                        "INSERT INTO achievements (player_id, code) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        [(player_id, c) for c in client_codes],
                    )
                self._recompute_achievements(cur, player_id)
            conn.commit()
        return self.get_sync_snapshot(player_id)

    def leaderboard_timetrial(self, pack_id: str | None, signed_in: bool, limit: int, me_id: int | None) -> dict[str, Any]:
        cap = min(max(1, limit), 50 if signed_in else 10)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                if pack_id:
                    cur.execute(
                        """
                        SELECT p.id, p.display_name, t.score, t.pack_id, t.duration_s, t.played_at
                        FROM time_trial_runs t
                        JOIN players p ON p.id = t.player_id
                        WHERE t.pack_id = %s
                        ORDER BY t.score DESC, t.played_at ASC
                        LIMIT %s
                        """,
                        (pack_id, cap),
                    )
                else:
                    cur.execute(
                        """
                        SELECT p.id, p.display_name, t.score, t.pack_id, t.duration_s, t.played_at
                        FROM time_trial_runs t
                        JOIN players p ON p.id = t.player_id
                        ORDER BY t.score DESC, t.played_at ASC
                        LIMIT %s
                        """,
                        (cap,),
                    )
                rows = cur.fetchall()
                entries = []
                me_rank = None
                for rank, (pid, dname, score, p_id, dur, played_at) in enumerate(rows, 1):
                    item: dict[str, Any] = {"rank": rank, "display_name": dname, "score": score}
                    if signed_in:
                        item.update({"pack_id": p_id, "duration_s": dur, "played_at": _iso(played_at)})
                    if me_id is not None and pid == me_id and me_rank is None:
                        me_rank = rank
                    entries.append(item)
                if signed_in and me_id is not None and me_rank is None:
                    if pack_id:
                        cur.execute(
                            """
                            SELECT score, played_at FROM time_trial_runs
                            WHERE player_id = %s AND pack_id = %s
                            ORDER BY score DESC, played_at ASC LIMIT 1
                            """,
                            (me_id, pack_id),
                        )
                        best_row = cur.fetchone()
                        if best_row is not None:
                            b_score, b_at = best_row
                            cur.execute(
                                """
                                SELECT COUNT(*) + 1 FROM time_trial_runs
                                WHERE pack_id = %s AND (score > %s OR (score = %s AND played_at < %s))
                                """,
                                (pack_id, b_score, b_score, b_at),
                            )
                            rrow = cur.fetchone()
                            if rrow and rrow[0] is not None:
                                me_rank = int(rrow[0])
                    else:
                        cur.execute(
                            """
                            SELECT score, played_at FROM time_trial_runs
                            WHERE player_id = %s
                            ORDER BY score DESC, played_at ASC LIMIT 1
                            """,
                            (me_id,),
                        )
                        best_row = cur.fetchone()
                        if best_row is not None:
                            b_score, b_at = best_row
                            cur.execute(
                                """
                                SELECT COUNT(*) + 1 FROM time_trial_runs
                                WHERE score > %s OR (score = %s AND played_at < %s)
                                """,
                                (b_score, b_score, b_at),
                            )
                            rrow = cur.fetchone()
                            if rrow and rrow[0] is not None:
                                me_rank = int(rrow[0])
        return {"entries": entries, "me_rank": me_rank if signed_in else None, "detailed": signed_in}

    def leaderboard_solved(self, signed_in: bool, limit: int, me_id: int | None) -> dict[str, Any]:
        cap = min(max(1, limit), 50 if signed_in else 10)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT p.id, p.display_name, ps.total_solved,
                           ps.packs_touched, ps.perfect_count, ps.ach_count
                    FROM player_stats ps
                    JOIN players p ON p.id = ps.player_id
                    WHERE ps.total_solved > 0
                    ORDER BY ps.total_solved DESC, ps.perfect_count DESC, ps.player_id ASC
                    LIMIT %s
                    """,
                    (cap,),
                )
                rows = cur.fetchall()
                entries = []
                me_rank = None
                for rank, (pid, dname, total, packs, perf, ach_cnt) in enumerate(rows, 1):
                    item: dict[str, Any] = {"rank": rank, "display_name": dname, "total_solved": total}
                    if signed_in:
                        item.update({"packs_touched": packs, "perfect_count": perf, "achievements_count": ach_cnt})
                    if me_id is not None and pid == me_id and me_rank is None:
                        me_rank = rank
                    entries.append(item)
                if signed_in and me_id is not None and me_rank is None:
                    cur.execute(
                        "SELECT total_solved, perfect_count FROM player_stats WHERE player_id = %s AND total_solved > 0",
                        (me_id,),
                    )
                    me_row = cur.fetchone()
                    if me_row is not None:
                        m_total, m_perf = me_row
                        cur.execute(
                            """
                            SELECT COUNT(*) + 1 FROM player_stats
                            WHERE total_solved > %s
                               OR (total_solved = %s AND perfect_count > %s)
                               OR (total_solved = %s AND perfect_count = %s AND player_id < %s)
                            """,
                            (m_total, m_total, m_perf, m_total, m_perf, me_id),
                        )
                        rrow = cur.fetchone()
                        if rrow and rrow[0] is not None:
                            me_rank = int(rrow[0])
        return {"entries": entries, "me_rank": me_rank if signed_in else None, "detailed": signed_in}

    def leaderboard_streaks(self, signed_in: bool, limit: int, me_id: int | None) -> dict[str, Any]:
        cap = min(max(1, limit), 50 if signed_in else 10)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT p.id, p.display_name, d.best_streak, d.streak, d.last_date
                    FROM daily_state d
                    JOIN players p ON p.id = d.player_id
                    WHERE d.best_streak > 0
                    ORDER BY d.best_streak DESC, d.streak DESC, p.id ASC
                    LIMIT %s
                    """,
                    (cap,),
                )
                rows = cur.fetchall()
                entries = []
                me_rank = None
                for rank, (pid, dname, best_streak, streak, last_date) in enumerate(rows, 1):
                    item: dict[str, Any] = {"rank": rank, "display_name": dname, "best_streak": best_streak}
                    if signed_in:
                        item.update({"streak": streak, "last_date": last_date})
                    if me_id is not None and pid == me_id and me_rank is None:
                        me_rank = rank
                    entries.append(item)
                if signed_in and me_id is not None and me_rank is None:
                    cur.execute(
                        """
                        WITH ranked AS (
                            SELECT d.player_id,
                                   ROW_NUMBER() OVER (ORDER BY d.best_streak DESC, d.streak DESC, d.player_id ASC) AS rn
                            FROM daily_state d
                            WHERE d.best_streak > 0
                        )
                        SELECT rn FROM ranked WHERE player_id = %s
                        """,
                        (me_id,),
                    )
                    rrow = cur.fetchone()
                    if rrow and rrow[0] is not None:
                        me_rank = int(rrow[0])
        return {"entries": entries, "me_rank": me_rank if signed_in else None, "detailed": signed_in}

    def list_players(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT p.id, p.username, p.display_name, p.is_admin, p.created_at,
                           COALESCE(ps.total_solved, 0) AS solved_cnt
                    FROM players p
                    LEFT JOIN player_stats ps ON ps.player_id = p.id
                    ORDER BY p.id ASC LIMIT %s
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "username": r[1],
                "display_name": r[2],
                "is_admin": bool(r[3]),
                "created_at": _iso(r[4]),
                "solved_count": r[5],
            }
            for r in rows
        ]

    def upsert_pack_record(self, pack_id: str, sha256: str, channel: str, level_count: int, pack_version: int = 1) -> None:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO packs (pack_id, pack_version, sha256, channel, level_count, published_at)
                    VALUES (%s, %s, %s, %s, %s, NOW())
                    ON CONFLICT (pack_id) DO UPDATE SET
                        pack_version = EXCLUDED.pack_version,
                        sha256 = EXCLUDED.sha256,
                        channel = EXCLUDED.channel,
                        level_count = EXCLUDED.level_count,
                        published_at = NOW()
                    """,
                    (pack_id, pack_version, sha256, channel, level_count),
                )
            conn.commit()

    def list_recent_trials(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT t.id, p.username, p.display_name, t.pack_id, t.score, t.duration_s, t.played_at
                    FROM time_trial_runs t JOIN players p ON p.id = t.player_id
                    ORDER BY t.played_at DESC LIMIT %s
                    """,
                    (limit,),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "username": r[1],
                "display_name": r[2],
                "pack_id": r[3],
                "score": r[4],
                "duration_s": r[5],
                "played_at": _iso(r[6]),
            }
            for r in rows
        ]

    def delete_trial_run(self, run_id: int) -> bool:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM time_trial_runs WHERE id = %s", (run_id,))
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def flush_metrics(self) -> None:
        lock = getattr(self, "_metrics_lock", None)
        if lock is None:
            return
        with lock:
            if not self._metrics_buf:
                return
            batch = self._metrics_buf
            self._metrics_buf = {}
            self._metrics_pending = 0
            self._metrics_last_flush = time.monotonic()
        from psycopg import sql

        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                for (day, col), delta in batch.items():
                    stmt = sql.SQL(
                        """
                        INSERT INTO site_metrics_daily (day, {col})
                        VALUES (%s, %s)
                        ON CONFLICT (day) DO UPDATE SET {col} = site_metrics_daily.{col} + EXCLUDED.{col}
                        """
                    ).format(col=sql.Identifier(col))
                    cur.execute(stmt, (day, delta))
            conn.commit()

    def bump_metric(self, event: str, is_guest: bool) -> None:
        col_map = {
            ("visit", True): "guest_visits",
            ("visit", False): "user_visits",
            ("solve", True): "guest_solves",
            ("solve", False): "user_solves",
            ("trial", True): "guest_trials",
            ("trial", False): "user_trials",
        }
        col = col_map.get((event, is_guest))
        if col is None:
            return
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        should_flush = False
        with self._metrics_lock:
            self._metrics_buf[(day, col)] = self._metrics_buf.get((day, col), 0) + 1
            self._metrics_pending += 1
            if self._metrics_pending >= 50 or (time.monotonic() - self._metrics_last_flush) >= 2.0:
                should_flush = True
        if should_flush:
            self.flush_metrics()

    def get_metrics_summary(self, days: int = 14) -> dict[str, Any]:
        self.flush_metrics()
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT COALESCE(SUM(guest_visits), 0), COALESCE(SUM(user_visits), 0),
                           COALESCE(SUM(guest_solves), 0), COALESCE(SUM(user_solves), 0),
                           COALESCE(SUM(guest_trials), 0), COALESCE(SUM(user_trials), 0)
                    FROM site_metrics_daily
                    """
                )
                totals_row = cur.fetchone() or (0, 0, 0, 0, 0, 0)
                cur.execute(
                    """
                    SELECT day, guest_visits, user_visits, guest_solves, user_solves, guest_trials, user_trials
                    FROM site_metrics_daily ORDER BY day DESC LIMIT %s
                    """,
                    (days,),
                )
                rows = cur.fetchall()
        return {
            "totals": {
                "guest_visits": totals_row[0],
                "user_visits": totals_row[1],
                "guest_solves": totals_row[2],
                "user_solves": totals_row[3],
                "guest_trials": totals_row[4],
                "user_trials": totals_row[5],
            },
            "days": [
                {
                    "day": r[0],
                    "guest_visits": r[1],
                    "user_visits": r[2],
                    "guest_solves": r[3],
                    "user_solves": r[4],
                    "guest_trials": r[5],
                    "user_trials": r[6],
                }
                for r in rows
            ],
        }

    def set_player_admin(self, player_id: int, is_admin: bool) -> bool:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE players SET is_admin = %s WHERE id = %s", (is_admin, player_id))
                updated = cur.rowcount > 0
            conn.commit()
        return updated

    def reset_player_password(self, player_id: int, new_password: str) -> bool:
        pw_hash = hash_password(new_password)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE players SET password_hash = %s WHERE id = %s", (pw_hash, player_id))
                updated = cur.rowcount > 0
                if updated:
                    cur.execute("DELETE FROM sessions WHERE player_id = %s", (player_id,))
            conn.commit()
        return updated

    def delete_player(self, player_id: int) -> bool:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM players WHERE id = %s", (player_id,))
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted

    def save_webauthn_challenge(
        self,
        challenge_id: str,
        challenge: bytes,
        kind: str,
        player_id: int | None = None,
        ttl_s: int = 300,
    ) -> None:
        expires = datetime.now(timezone.utc) + timedelta(seconds=ttl_s)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM webauthn_challenges WHERE expires_at <= NOW()")
                cur.execute(
                    """
                    INSERT INTO webauthn_challenges (challenge_id, player_id, kind, challenge, expires_at)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (challenge_id, player_id, kind, challenge, expires),
                )
            conn.commit()

    def consume_webauthn_challenge(self, challenge_id: str, kind: str) -> tuple[bytes, int | None] | None:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    DELETE FROM webauthn_challenges
                    WHERE challenge_id = %s AND kind = %s AND expires_at > NOW()
                    RETURNING challenge, player_id
                    """,
                    (challenge_id, kind),
                )
                row = cur.fetchone()
            conn.commit()
        if row is None:
            return None
        return bytes(row[0]), row[1]

    def add_passkey_credential(
        self,
        player_id: int,
        credential_id: str,
        public_key: bytes,
        sign_count: int,
        transports: list[str] | None = None,
        nickname: str = "Passkey",
    ) -> None:
        clean_name = (nickname or "Passkey").strip()[:40] or "Passkey"
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO passkey_credentials (credential_id, player_id, public_key, sign_count, transports, nickname)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (credential_id, player_id, public_key, int(sign_count), list(transports or []), clean_name),
                )
            conn.commit()

    def list_passkey_credentials(self, player_id: int) -> list[dict[str, Any]]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT credential_id, nickname, transports, sign_count, created_at, last_used_at
                    FROM passkey_credentials
                    WHERE player_id = %s
                    ORDER BY created_at DESC
                    """,
                    (player_id,),
                )
                rows = cur.fetchall()
        return [
            {
                "credential_id": r[0],
                "nickname": r[1],
                "transports": list(r[2] or []),
                "sign_count": r[3],
                "created_at": _iso(r[4]),
                "last_used_at": _iso(r[5]),
            }
            for r in rows
        ]

    def list_passkey_ids_for_username(self, username: str) -> list[tuple[str, list[str]]]:
        uname = username.strip().lower()
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT pc.credential_id, pc.transports
                    FROM passkey_credentials pc
                    JOIN players p ON p.id = pc.player_id
                    WHERE p.username = %s
                    """,
                    (uname,),
                )
                return [(r[0], list(r[1] or [])) for r in cur.fetchall()]

    def get_passkey_with_player(self, credential_id: str) -> dict[str, Any] | None:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT pc.credential_id, pc.public_key, pc.sign_count,
                           p.id, p.username, p.display_name, p.is_admin
                    FROM passkey_credentials pc
                    JOIN players p ON p.id = pc.player_id
                    WHERE pc.credential_id = %s
                    """,
                    (credential_id,),
                )
                row = cur.fetchone()
        if row is None:
            return None
        return {
            "credential_id": row[0],
            "public_key": bytes(row[1]),
            "sign_count": int(row[2]),
            "player": {"id": row[3], "username": row[4], "display_name": row[5], "is_admin": bool(row[6])},
        }

    def touch_passkey_sign_count(self, credential_id: str, new_sign_count: int) -> None:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE passkey_credentials
                    SET sign_count = %s, last_used_at = NOW()
                    WHERE credential_id = %s
                    """,
                    (int(new_sign_count), credential_id),
                )
            conn.commit()

    def delete_passkey_credential(self, player_id: int, credential_id: str) -> bool:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM passkey_credentials WHERE player_id = %s AND credential_id = %s",
                    (player_id, credential_id),
                )
                deleted = cur.rowcount > 0
            conn.commit()
        return deleted
