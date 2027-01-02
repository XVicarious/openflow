"""Database pool, stdlib scrypt auth helpers, and PostgreSQL repository."""

from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from openflow.pack import pack_level_hashes
from openflow_server.achievements import VALID_CODES, evaluate_achievements

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
SESSION_COOKIE = "openflow_session"
_PACK_EXT_RE = re.compile(r"\.flp(\.gz)?$", re.IGNORECASE)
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


SolvePerf = tuple[int, int | None, bool, datetime]


def _clean_level_hash(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not (1 <= len(s) <= 128) or any(ord(ch) < 33 or ord(ch) > 126 for ch in s):
        return None
    return s


def _parse_solved_at(raw: Any) -> datetime | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not (val > 0.0 and val < 1e16):
            return None
        sec = val / 1000.0 if val >= 1e11 else val
        try:
            return datetime.fromtimestamp(sec, tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        if s.isdigit():
            return _parse_solved_at(int(s))
        try:
            dt = datetime.fromisoformat(s[:-1] + "+00:00" if s.endswith("Z") else s)
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return None
    return None


def _norm_dt(dt: datetime | None, fallback: datetime | None = None) -> datetime:
    if dt is not None:
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    if fallback is not None:
        return fallback if fallback.tzinfo is not None else fallback.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _is_better_solve(cand: SolvePerf, cur: SolvePerf) -> bool:
    """Return True if `cand` beats `cur` by lowest moves, then lowest strokes, then earliest solved_at."""
    if cand[0] != cur[0]:
        return cand[0] < cur[0]
    if cand[1] is not None and cur[1] is not None and cand[1] != cur[1]:
        return cand[1] < cur[1]
    return _norm_dt(cand[3]) < _norm_dt(cur[3])


def _merge_solve_perf(cur: SolvePerf, cand: SolvePerf) -> SolvePerf:
    win, lose = (cand, cur) if _is_better_solve(cand, cur) else (cur, cand)
    strokes = win[1] if win[1] is not None else lose[1]
    earliest = min(_norm_dt(cur[3]), _norm_dt(cand[3]))
    return (max(1, int(win[0])), strokes, bool(cur[2] or cand[2]), earliest)


def reconcile_pack_rows(
    active_rows: list[tuple[int, str | None, int, int | None, bool, datetime]],
    archived_rows: list[tuple[str, int, int | None, bool, datetime]],
    level_hashes: list[str],
    pack_id: str,
) -> tuple[dict[int, tuple[str | None, int, int | None, bool, datetime]], dict[str, SolvePerf]]:
    """Reconcile `(level_progress, archived_solves)` for one pack against `<pack>.meta.json` `level_hashes`.

    Rules (#19 Option A):
      1. `level_hash == level_hashes[idx]` -> keep at `idx`.
      2. `level_hash` found at `new_idx` -> silently re-point, resolving conflicts with `_merge_solve_perf`.
      3. `level_hash` absent from `level_hashes` -> move to `archived_solves`.
      4. Legacy `NULL`-hash entries -> grandfather in place (`level_hash=None`) if `0 <= idx < len(level_hashes)`
         and unoccupied; archive if displaced or out of range.
    """
    n = len(level_hashes)
    hash_to_indices: dict[str, list[int]] = {}
    for idx, h in enumerate(level_hashes):
        hash_to_indices.setdefault(h, []).append(idx)

    next_active: dict[int, tuple[str | None, int, int | None, bool, datetime]] = {}
    next_archived: dict[str, SolvePerf] = {}
    for arch_h, mv, st, perf, sat in archived_rows:
        perf_t: SolvePerf = (max(1, int(mv)), st, bool(perf), _norm_dt(sat))
        if arch_h in hash_to_indices:
            cands = hash_to_indices[arch_h]
            dst_idx = next((ci for ci in cands if ci not in next_active), cands[0])
            if dst_idx in next_active:
                _, emv, est, epf, esat = next_active[dst_idx]
                mmv, mst, mpf, msat = _merge_solve_perf((emv, est, epf, esat), perf_t)
                next_active[dst_idx] = (arch_h, mmv, mst, mpf, msat)
            else:
                next_active[dst_idx] = (arch_h, *perf_t)
        elif arch_h in next_archived:
            next_archived[arch_h] = _merge_solve_perf(next_archived[arch_h], perf_t)
        else:
            next_archived[arch_h] = perf_t

    # Pass 1: active rows with non-null level_hash
    for li, lhash, mv, st, perf, sat in active_rows:
        h = _clean_level_hash(lhash)
        if h is None:
            continue
        perf_t = (max(1, int(mv)), st, bool(perf), _norm_dt(sat))
        if 0 <= li < n and level_hashes[li] == h:
            dst_idx = li
        elif h in hash_to_indices:
            cands = hash_to_indices[h]
            dst_idx = next((ci for ci in cands if ci not in next_active), cands[0])
        else:
            next_archived[h] = _merge_solve_perf(next_archived[h], perf_t) if h in next_archived else perf_t
            continue

        if dst_idx in next_active:
            _, emv, est, epf, esat = next_active[dst_idx]
            mmv, mst, mpf, msat = _merge_solve_perf((emv, est, epf, esat), perf_t)
            next_active[dst_idx] = (h, mmv, mst, mpf, msat)
        else:
            next_active[dst_idx] = (h, *perf_t)

    # Pass 2: legacy NULL-hash rows (grandfather in place without backfilling hash)
    for li, lhash, mv, st, perf, sat in active_rows:
        if _clean_level_hash(lhash) is not None:
            continue
        perf_t = (max(1, int(mv)), st, bool(perf), _norm_dt(sat))
        if 0 <= li < n and li not in next_active:
            next_active[li] = (None, *perf_t)
        else:
            leg_h = f"legacy:{pack_id}:{li}"
            next_archived[leg_h] = (
                _merge_solve_perf(next_archived[leg_h], perf_t) if leg_h in next_archived else perf_t
            )

    return next_active, next_archived


def load_pack_level_hashes(
    packs_folder: Path,
    cache: dict[str, tuple[int, list[str]]] | None = None,
    lock: threading.Lock | None = None,
) -> dict[str, list[str]]:
    """Load ordered `level_hashes` per live pack from `<pack>.meta.json` with `.flp(.gz)` fallback."""
    if not packs_folder.is_dir():
        return {}
    out: dict[str, list[str]] = {}
    seen_keys: set[str] = set()
    cache_map = cache if cache is not None else {}
    guard = lock if lock is not None else nullcontext()
    with guard:
        for mf in sorted(packs_folder.glob("*.meta.json"), key=lambda p: p.name.lower()):
            if not mf.is_file():
                continue
            pack_id = mf.name[: -len(".meta.json")]
            if not pack_id:
                continue
            ckey = f"meta:{mf.name}"
            seen_keys.add(ckey)
            try:
                st_ns = mf.stat().st_mtime_ns
            except OSError:
                continue
            cached = cache_map.get(ckey)
            if cached is not None and cached[0] == st_ns:
                if cached[1]:
                    out[pack_id] = cached[1]
                continue
            hashes: list[str] = []
            try:
                raw_meta = json.loads(mf.read_text(encoding="utf-8"))
                raw_list = raw_meta.get("level_hashes") if isinstance(raw_meta, dict) else None
                if isinstance(raw_list, list) and raw_list and all(
                    isinstance(h, str) and bool(h.strip()) for h in raw_list
                ):
                    hashes = [h.strip() for h in raw_list]
            except Exception:
                hashes = []
            cache_map[ckey] = (st_ns, hashes)
            if hashes:
                out[pack_id] = hashes

        pack_files = sorted(
            (
                pf
                for pf in packs_folder.iterdir()
                if pf.is_file() and pf.name.lower().endswith((".flp", ".flp.gz"))
            ),
            key=lambda p: (not p.name.lower().endswith(".gz"), p.name.lower()),
        )
        for pf in pack_files:
            pack_id = _PACK_EXT_RE.sub("", pf.name)
            if not pack_id or pack_id in out:
                continue
            ckey = f"pack:{pf.name}"
            seen_keys.add(ckey)
            try:
                st_ns = pf.stat().st_mtime_ns
            except OSError:
                continue
            cached = cache_map.get(ckey)
            if cached is not None and cached[0] == st_ns:
                if cached[1]:
                    out[pack_id] = cached[1]
                continue
            hashes = []
            try:
                raw_bytes = pf.read_bytes()
                raw = gzip.decompress(raw_bytes) if pf.name.lower().endswith(".gz") else raw_bytes
                hashes = pack_level_hashes(raw)
            except Exception:
                hashes = []
            cache_map[ckey] = (st_ns, hashes)
            if hashes:
                out[pack_id] = hashes

        for stale_key in [k for k in cache_map if k not in seen_keys]:
            del cache_map[stale_key]
    return out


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

    def _reconcile_player_packs(
        self,
        cur: Any,
        player_id: int,
        pack_level_hashes: dict[str, list[str]] | None,
        only_packs: set[str] | None = None,
    ) -> bool:
        if not pack_level_hashes:
            return False
        target_packs = [
            pid
            for pid in pack_level_hashes
            if pid and (only_packs is None or pid in only_packs)
        ]
        if not target_packs:
            return False

        cur.execute(
            """
            SELECT pack_id, level_idx, level_hash, best_moves, best_strokes, is_perfect, solved_at
            FROM level_progress
            WHERE player_id = %s AND pack_id = ANY(%s)
            ORDER BY pack_id, level_idx
            """,
            (player_id, target_packs),
        )
        active_by_pack: dict[str, list[tuple[int, str | None, int, int | None, bool, datetime]]] = {}
        for pid, li, lh, mv, st, perf, sat in cur.fetchall():
            active_by_pack.setdefault(pid, []).append((int(li), lh, int(mv), st, bool(perf), _norm_dt(sat)))

        cur.execute(
            """
            SELECT pack_id, level_hash, best_moves, best_strokes, is_perfect, solved_at
            FROM archived_solves
            WHERE player_id = %s AND pack_id = ANY(%s)
            ORDER BY pack_id, level_hash
            """,
            (player_id, target_packs),
        )
        arch_by_pack: dict[str, list[tuple[str, int, int | None, bool, datetime]]] = {}
        for pid, lh, mv, st, perf, sat in cur.fetchall():
            arch_by_pack.setdefault(pid, []).append((str(lh), int(mv), st, bool(perf), _norm_dt(sat)))

        any_changed = False
        for pid in target_packs:
            act_rows = active_by_pack.get(pid)
            arc_rows = arch_by_pack.get(pid)
            if not act_rows and not arc_rows:
                continue
            hashes = pack_level_hashes.get(pid)
            if not hashes:
                continue
            next_active, next_archived = reconcile_pack_rows(
                act_rows or [],
                arc_rows or [],
                hashes,
                pid,
            )
            cur_active_map = {
                li: (_clean_level_hash(lh), mv, st, perf, sat)
                for li, lh, mv, st, perf, sat in (act_rows or [])
            }
            cur_arch_map = {lh: (mv, st, perf, sat) for lh, mv, st, perf, sat in (arc_rows or [])}
            if next_active == cur_active_map and next_archived == cur_arch_map:
                continue

            any_changed = True
            cur.execute(
                "DELETE FROM level_progress WHERE player_id = %s AND pack_id = %s",
                (player_id, pid),
            )
            if next_active:
                cur.executemany(
                    """
                    INSERT INTO level_progress
                        (player_id, pack_id, level_idx, level_hash, best_moves, best_strokes, is_perfect, solved_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (player_id, pid, li, lh, mv, st, perf, sat)
                        for li, (lh, mv, st, perf, sat) in sorted(next_active.items())
                    ],
                )
            cur.execute(
                "DELETE FROM archived_solves WHERE player_id = %s AND pack_id = %s",
                (player_id, pid),
            )
            if next_archived:
                cur.executemany(
                    """
                    INSERT INTO archived_solves
                        (player_id, pack_id, level_hash, best_moves, best_strokes, is_perfect, solved_at)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    [
                        (player_id, pid, lh, mv, st, perf, sat)
                        for lh, (mv, st, perf, sat) in sorted(next_archived.items())
                    ],
                )
        return any_changed

    def _upsert_archived_solve(
        self,
        cur: Any,
        player_id: int,
        pack_id: str,
        level_hash: str,
        moves: int,
        strokes: int | None,
        is_perfect: bool,
        solved_at: datetime,
    ) -> None:
        cur.execute(
            """
            INSERT INTO archived_solves
                (player_id, pack_id, level_hash, best_moves, best_strokes, is_perfect, solved_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (player_id, pack_id, level_hash) DO UPDATE SET
                best_moves = LEAST(archived_solves.best_moves, EXCLUDED.best_moves),
                best_strokes = CASE
                    WHEN archived_solves.best_strokes IS NULL THEN EXCLUDED.best_strokes
                    WHEN EXCLUDED.best_strokes IS NULL THEN archived_solves.best_strokes
                    WHEN EXCLUDED.best_moves < archived_solves.best_moves THEN EXCLUDED.best_strokes
                    WHEN EXCLUDED.best_moves > archived_solves.best_moves THEN archived_solves.best_strokes
                    ELSE LEAST(archived_solves.best_strokes, EXCLUDED.best_strokes)
                END,
                is_perfect = archived_solves.is_perfect OR EXCLUDED.is_perfect,
                solved_at = LEAST(archived_solves.solved_at, EXCLUDED.solved_at)
            """,
            (player_id, pack_id, level_hash, moves, strokes, is_perfect, solved_at),
        )

    def _upsert_single_progress_row(
        self,
        cur: Any,
        player_id: int,
        pack_id: str,
        level_idx: int,
        moves: int,
        strokes: int | None,
        is_perfect: bool,
        level_hash: str | None,
        solved_at: datetime,
    ) -> None:
        cur.execute(
            """
            SELECT level_hash, best_moves, best_strokes, is_perfect, solved_at
            FROM level_progress
            WHERE player_id = %s AND pack_id = %s AND level_idx = %s
            """,
            (player_id, pack_id, level_idx),
        )
        existing = cur.fetchone()
        if existing is not None:
            ex_hash = _clean_level_hash(existing[0])
            if ex_hash is not None and level_hash is not None and ex_hash != level_hash:
                # Existing slot held a different level_hash -> archive displaced record instead of clobbering it
                self._upsert_archived_solve(
                    cur,
                    player_id,
                    pack_id,
                    ex_hash,
                    int(existing[1]),
                    existing[2],
                    bool(existing[3]),
                    _norm_dt(existing[4]),
                )
                cur.execute(
                    """
                    UPDATE level_progress
                    SET level_hash = %s,
                        best_moves = %s,
                        best_strokes = %s,
                        is_perfect = %s,
                        solved_at = %s
                    WHERE player_id = %s AND pack_id = %s AND level_idx = %s
                    """,
                    (level_hash, moves, strokes, is_perfect, solved_at, player_id, pack_id, level_idx),
                )
                return

        cur.execute(
            """
            INSERT INTO level_progress
                (player_id, pack_id, level_idx, level_hash, best_moves, best_strokes, is_perfect, solved_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (player_id, pack_id, level_idx) DO UPDATE SET
                level_hash = COALESCE(EXCLUDED.level_hash, level_progress.level_hash),
                best_moves = LEAST(level_progress.best_moves, EXCLUDED.best_moves),
                best_strokes = CASE
                    WHEN level_progress.best_strokes IS NULL THEN EXCLUDED.best_strokes
                    WHEN EXCLUDED.best_strokes IS NULL THEN level_progress.best_strokes
                    WHEN EXCLUDED.best_moves < level_progress.best_moves THEN EXCLUDED.best_strokes
                    WHEN EXCLUDED.best_moves > level_progress.best_moves THEN level_progress.best_strokes
                    ELSE LEAST(level_progress.best_strokes, EXCLUDED.best_strokes)
                END,
                is_perfect = level_progress.is_perfect OR EXCLUDED.is_perfect,
                solved_at = LEAST(level_progress.solved_at, EXCLUDED.solved_at)
            """,
            (player_id, pack_id, level_idx, level_hash, moves, strokes, is_perfect, solved_at),
        )

    def _recompute_achievements(self, cur: Any, player_id: int) -> list[str]:
        cur.execute(
            """
            WITH combined AS (
                SELECT pack_id, is_perfect
                FROM level_progress
                WHERE player_id = %s
                UNION ALL
                SELECT a.pack_id, a.is_perfect
                FROM archived_solves a
                WHERE a.player_id = %s
                  AND NOT EXISTS (
                      SELECT 1 FROM level_progress lp
                      WHERE lp.player_id = a.player_id
                        AND lp.pack_id = a.pack_id
                        AND lp.level_hash = a.level_hash
                  )
            )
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
            FROM combined
            """,
            (player_id, player_id),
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
            FROM packs p
            JOIN (
                SELECT lp.pack_id,
                       COUNT(*) AS cnt,
                       COUNT(*) FILTER (WHERE lp.is_perfect) AS perf_cnt
                FROM level_progress lp
                JOIN packs p2 ON p2.pack_id = lp.pack_id
                WHERE lp.player_id = %s
                  AND lp.level_idx >= 0
                  AND lp.level_idx < p2.level_count
                GROUP BY lp.pack_id
            ) s ON s.pack_id = p.pack_id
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
        level_hash: str | None = None,
        solved_at: Any = None,
        pack_level_hashes: dict[str, list[str]] | None = None,
    ) -> list[str]:
        clean_hash = _clean_level_hash(level_hash)
        sat = _norm_dt(_parse_solved_at(solved_at))
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                if pack_level_hashes and pack_id in pack_level_hashes:
                    self._reconcile_player_packs(cur, player_id, pack_level_hashes, only_packs={pack_id})
                    hashes = pack_level_hashes[pack_id]
                    if clean_hash is not None:
                        if 0 <= level_idx < len(hashes) and hashes[level_idx] == clean_hash:
                            target_idx: int | None = level_idx
                        elif clean_hash in hashes:
                            target_idx = hashes.index(clean_hash)
                        else:
                            target_idx = None
                    else:
                        target_idx = level_idx if 0 <= level_idx < len(hashes) else None
                else:
                    target_idx = level_idx

                if target_idx is None:
                    arch_h = clean_hash or f"legacy:{pack_id}:{level_idx}"
                    self._upsert_archived_solve(cur, player_id, pack_id, arch_h, moves, strokes, is_perfect, sat)
                else:
                    self._upsert_single_progress_row(
                        cur,
                        player_id,
                        pack_id,
                        target_idx,
                        moves,
                        strokes,
                        is_perfect,
                        clean_hash,
                        sat,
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

    def get_sync_snapshot(
        self,
        player_id: int,
        pack_level_hashes: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                if pack_level_hashes and self._reconcile_player_packs(cur, player_id, pack_level_hashes):
                    self._recompute_achievements(cur, player_id)
                    conn.commit()
                cur.execute(
                    """
                    SELECT pack_id, level_idx, level_hash, best_moves, best_strokes, is_perfect, solved_at
                    FROM level_progress
                    WHERE player_id = %s
                    """,
                    (player_id,),
                )
                progress: dict[str, dict[str, Any]] = {}
                for pack_id, level_idx, level_hash, best_moves, best_strokes, is_perfect, solved_at in cur.fetchall():
                    entry: dict[str, Any] = {
                        "solved": True,
                        "moves": best_moves,
                        "strokes": best_strokes,
                        "perfect": bool(is_perfect),
                    }
                    if level_hash:
                        entry["hash"] = level_hash
                    if solved_at is not None:
                        entry["solvedAt"] = _iso(solved_at)
                    progress.setdefault(pack_id, {})[str(level_idx)] = entry
                cur.execute(
                    """
                    SELECT pack_id, level_hash, best_moves, best_strokes, is_perfect, solved_at
                    FROM archived_solves
                    WHERE player_id = %s
                    """,
                    (player_id,),
                )
                archived_solves: dict[str, dict[str, Any]] = {}
                for pack_id, level_hash, best_moves, best_strokes, is_perfect, solved_at in cur.fetchall():
                    arch_entry: dict[str, Any] = {
                        "solved": True,
                        "hash": level_hash,
                        "moves": best_moves,
                        "strokes": best_strokes,
                        "perfect": bool(is_perfect),
                    }
                    if solved_at is not None:
                        arch_entry["solvedAt"] = _iso(solved_at)
                    archived_solves.setdefault(pack_id, {})[level_hash] = arch_entry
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
            "archived_solves": archived_solves,
            "daily": daily,
            "weekly": weekly,
            "trial_best": trial_best,
            "settings": settings,
            "achievements": achs,
        }

    def merge_sync_import(
        self,
        player_id: int,
        payload: dict[str, Any],
        pack_level_hashes: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Merge a full client localStorage dump into Postgres using keep-best rules & hash reconciliation."""
        now_utc = datetime.now(timezone.utc)
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                if pack_level_hashes:
                    self._reconcile_player_packs(cur, player_id, pack_level_hashes)

                raw_arch = payload.get("archived_solves")
                if isinstance(raw_arch, dict):
                    for pack_id, by_hash in raw_arch.items():
                        if not isinstance(by_hash, dict):
                            continue
                        pk_str = str(pack_id)[:120]
                        if not pk_str or pk_str == "custom":
                            continue
                        for raw_h, rec in by_hash.items():
                            if not isinstance(rec, dict) or not rec.get("solved"):
                                continue
                            clean_h = _clean_level_hash(raw_h)
                            if clean_h is None:
                                continue
                            mv_raw = rec.get("moves", 1)
                            if isinstance(mv_raw, bool):
                                continue
                            try:
                                mv = max(1, int(mv_raw))
                            except (TypeError, ValueError):
                                continue
                            st_raw = rec.get("strokes")
                            st = (
                                int(st_raw)
                                if isinstance(st_raw, (int, float)) and not isinstance(st_raw, bool) and st_raw >= 0
                                else None
                            )
                            perf = bool(rec.get("perfect", False))
                            sat = _norm_dt(
                                _parse_solved_at(rec.get("solvedAt") if "solvedAt" in rec else rec.get("solved_at")),
                                fallback=now_utc,
                            )
                            self._upsert_archived_solve(cur, player_id, pk_str, clean_h, mv, st, perf, sat)

                raw_prog = payload.get("progress") or {}
                if isinstance(raw_prog, dict):
                    for pack_id, levels in raw_prog.items():
                        if not isinstance(levels, dict):
                            continue
                        pk_str = str(pack_id)[:120]
                        if not pk_str or pk_str == "custom":
                            continue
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
                            st = (
                                int(st_raw)
                                if isinstance(st_raw, (int, float)) and not isinstance(st_raw, bool) and st_raw >= 0
                                else None
                            )
                            perf = bool(rec.get("perfect", False))
                            clean_h = _clean_level_hash(
                                rec.get("hash") if "hash" in rec else rec.get("level_hash")
                            )
                            sat = _norm_dt(
                                _parse_solved_at(rec.get("solvedAt") if "solvedAt" in rec else rec.get("solved_at")),
                                fallback=now_utc,
                            )
                            self._upsert_single_progress_row(
                                cur, player_id, pk_str, li, mv, st, perf, clean_h, sat
                            )

                if pack_level_hashes:
                    self._reconcile_player_packs(cur, player_id, pack_level_hashes)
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
                           COALESCE(ps.total_solved, 0) AS solved_cnt,
                           COALESCE(arc.archived_cnt, 0) AS archived_cnt
                    FROM players p
                    LEFT JOIN player_stats ps ON ps.player_id = p.id
                    LEFT JOIN (
                        SELECT player_id, COUNT(*) AS archived_cnt
                        FROM archived_solves
                        GROUP BY player_id
                    ) arc ON arc.player_id = p.id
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
                "archived_count": r[6],
            }
            for r in rows
        ]

    def reconcile_solves(
        self,
        pack_level_hashes: dict[str, list[str]] | None,
        player_id: int | None = None,
    ) -> dict[str, int] | None:
        """Validate `level_progress.level_hash` against `pack_level_hashes` and archive orphaned solves."""
        hashes_map = pack_level_hashes or {}
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                if player_id is not None:
                    cur.execute("SELECT 1 FROM players WHERE id = %s", (player_id,))
                    if cur.fetchone() is None:
                        return None
                    changed = self._reconcile_player_packs(cur, player_id, hashes_map)
                    self._recompute_achievements(cur, player_id)
                    cur.execute("SELECT COUNT(*) FROM level_progress WHERE player_id = %s", (player_id,))
                    active_row = cur.fetchone()
                    cur.execute("SELECT COUNT(*) FROM archived_solves WHERE player_id = %s", (player_id,))
                    archived_row = cur.fetchone()
                    players_checked = 1
                    players_updated = 1 if changed else 0
                else:
                    cur.execute("SELECT COUNT(*) FROM players")
                    total_row = cur.fetchone()
                    players_checked = int(total_row[0]) if total_row else 0
                    cur.execute(
                        """
                        SELECT DISTINCT s.player_id
                        FROM (
                            SELECT player_id FROM level_progress
                            UNION
                            SELECT player_id FROM archived_solves
                            UNION
                            SELECT player_id FROM player_stats
                        ) s
                        JOIN players p ON p.id = s.player_id
                        ORDER BY s.player_id ASC
                        """
                    )
                    target_pids = [int(r[0]) for r in cur.fetchall()]
                    players_updated = 0
                    for pid in target_pids:
                        if self._reconcile_player_packs(cur, pid, hashes_map):
                            players_updated += 1
                        self._recompute_achievements(cur, pid)
                    cur.execute("SELECT COUNT(*) FROM level_progress")
                    active_row = cur.fetchone()
                    cur.execute("SELECT COUNT(*) FROM archived_solves")
                    archived_row = cur.fetchone()
            conn.commit()
        return {
            "players_checked": players_checked,
            "players_updated": players_updated,
            "packs_checked": len(hashes_map),
            "active_solves": int(active_row[0]) if active_row else 0,
            "archived_solves": int(archived_row[0]) if archived_row else 0,
        }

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
