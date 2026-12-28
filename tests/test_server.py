"""Unit tests for openflow_server (core logic runs without [server] extra)."""

from __future__ import annotations

import pytest

from openflow_server.achievements import CATALOG, evaluate_achievements
from openflow_server.db import hash_password, hash_session_token, new_session_token, verify_password


def test_password_scrypt_and_session_tokens() -> None:
    hashed = hash_password("correct-horse-battery-staple")
    assert hashed.startswith("scrypt$")
    assert verify_password("correct-horse-battery-staple", hashed) is True
    assert verify_password("wrong-password", hashed) is False
    assert verify_password("anything", "corrupt") is False

    raw, digest = new_session_token()
    assert raw != digest
    assert hash_session_token(raw) == digest


def test_evaluate_achievements() -> None:
    assert evaluate_achievements(
        total_solved=0,
        packs_touched=0,
        perfect_count=0,
        best_streak=0,
        weekly_count=0,
        best_trial_score=0,
    ) == []

    unlocked = set(
        evaluate_achievements(
            total_solved=55,
            packs_touched=6,
            perfect_count=12,
            best_streak=7,
            weekly_count=1,
            best_trial_score=10,
        )
    )
    valid_codes = {a.code for a in CATALOG}
    assert unlocked.issubset(valid_codes)
    assert {
        "first_flow",
        "solved_10",
        "solved_50",
        "explorer_5",
        "perfect_10",
        "streak_3",
        "streak_7",
        "weekly_1",
        "sprinter_5",
        "sprinter_10",
    }.issubset(unlocked)
    assert "solved_100" not in unlocked
    assert "streak_30" not in unlocked


class _FakeStore:
    def __init__(self) -> None:
        self.players: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.progress: dict[tuple[int, str, int], dict] = {}
        self._next_id = 1

    def register_player(self, username: str, password: str, display_name: str | None = None) -> dict:
        uname = username.lower()
        if uname in self.players:
            raise ValueError("duplicate key value violates unique constraint")
        p = {"id": self._next_id, "username": uname, "display_name": display_name or username, "is_admin": False}
        self._next_id += 1
        self.players[uname] = {**p, "pw": hash_password(password)}
        return p

    def authenticate_player(self, username: str, password: str) -> dict | None:
        rec = self.players.get(username.lower())
        if not rec or not verify_password(password, rec["pw"]):
            return None
        return {k: rec[k] for k in ("id", "username", "display_name", "is_admin")}

    def create_session(self, player_id: int, days: int = 30) -> str:
        raw, digest = new_session_token()
        p = next(v for v in self.players.values() if v["id"] == player_id)
        self.sessions[digest] = {k: p[k] for k in ("id", "username", "display_name", "is_admin")}
        return raw

    def get_player_by_session(self, raw_token: str | None) -> dict | None:
        if not raw_token:
            return None
        return self.sessions.get(hash_session_token(raw_token))

    def delete_session(self, raw_token: str | None) -> None:
        if raw_token:
            self.sessions.pop(hash_session_token(raw_token), None)

    def upsert_progress(self, player_id: int, pack_id: str, level_idx: int, moves: int, strokes: int | None = None, is_perfect: bool = False) -> list[str]:
        self.progress[(player_id, pack_id, level_idx)] = {"moves": moves, "strokes": strokes, "perfect": is_perfect}
        return ["first_flow"]

    def get_sync_snapshot(self, player_id: int) -> dict:
        return {"progress": {}, "daily": {"streak": 0, "bestStreak": 0, "lastDate": None}, "weekly": [], "trial_best": 0, "settings": {}, "achievements": ["first_flow"]}

    def merge_sync_import(self, player_id: int, payload: dict) -> dict:
        return self.get_sync_snapshot(player_id)

    def leaderboard_solved(self, signed_in: bool, limit: int, me_id: int | None) -> dict:
        entry = {"rank": 1, "display_name": "Alice", "total_solved": 1}
        if signed_in:
            entry["packs_touched"] = 1
        return {"entries": [entry], "me_rank": 1 if signed_in else None, "detailed": signed_in}

    def leaderboard_timetrial(self, pack_id: str | None, signed_in: bool, limit: int, me_id: int | None) -> dict:
        return {"entries": [], "me_rank": None, "detailed": signed_in}

    def leaderboard_streaks(self, signed_in: bool, limit: int, me_id: int | None) -> dict:
        return {"entries": [], "me_rank": None, "detailed": signed_in}


def test_server_api_auth_sync_and_leaderboard_visibility() -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from openflow_server.app import create_app

    store = _FakeStore()
    client = TestClient(create_app(store=store))

    assert client.get("/api/health").json()["ok"] is True
    # Anonymous leaderboard gets limited view
    anon = client.get("/api/leaderboards/solved").json()
    assert anon["detailed"] is False
    assert "packs_touched" not in anon["entries"][0]

    # Register & verify cookie auth
    r = client.post("/api/auth/register", json={"username": "alice", "password": "secretpassword"})
    assert r.status_code == 200
    assert client.get("/api/auth/me").json()["player"]["username"] == "alice"

    # Signed-in leaderboard gets detailed view
    authed = client.get("/api/leaderboards/solved").json()
    assert authed["detailed"] is True
    assert authed["entries"][0]["packs_touched"] == 1

    # Save progress
    pr = client.post("/api/progress", json={"pack_id": "kids-4x4", "level_idx": 0, "moves": 3, "is_perfect": True})
    assert pr.status_code == 200
    assert "first_flow" in pr.json()["achievements"]


def test_server_hardening_helpers_and_metrics_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from openflow_server.app import (
        _pack_id_from_filename,
        _parse_job_progress,
        _prune_jobs,
        _SlidingWindowRateLimiter,
        create_app,
    )

    # Case-insensitive pack filename suffix stripping
    assert _pack_id_from_filename("Standard-6x6.FLP.GZ") == "Standard-6x6"
    assert _pack_id_from_filename("custom.Flp") == "custom"
    assert _pack_id_from_filename("standard-6x6.flp.gz") == "standard-6x6"

    # Tight progress regex ignores unrelated fractions and wrong totals
    assert _parse_job_progress("2026-12-27 ratio 3/10 in log path /a/1/10", 10) is None
    assert _parse_job_progress("[████░░░░]    4/10 ( 40%) | 2.0/s", 10) == 4
    assert _parse_job_progress("[████░░░░]    4/20 ( 20%) | 2.0/s", 10) is None
    assert _parse_job_progress("Generated 10/10 level(s) in 1.2s", 10) == 10

    # Job history cap preserves running jobs while pruning oldest finished jobs
    jobs = [{"id": f"j{i}", "status": "running" if i == 0 else "done"} for i in range(10)]
    _prune_jobs(jobs, max_history=4)
    assert len(jobs) == 4
    assert jobs[0]["id"] == "j0" and jobs[0]["status"] == "running"
    assert [j["id"] for j in jobs[1:]] == ["j7", "j8", "j9"]

    # Rate limiter window expiry
    rl = _SlidingWindowRateLimiter(max_requests=2, window_s=10.0)
    assert rl.allow("1.2.3.4", now=100.0) is True
    assert rl.allow("1.2.3.4", now=101.0) is True
    assert rl.allow("1.2.3.4", now=102.0) is False
    assert rl.allow("1.2.3.4", now=110.5) is True

    # Endpoint enforces METRICS_RATE_LIMIT with HTTP 429
    monkeypatch.setenv("METRICS_RATE_LIMIT", "3")
    store = _FakeStore()
    bumps: list[tuple[str, bool]] = []
    store.bump_metric = lambda event, is_guest: bumps.append((event, is_guest))  # type: ignore[attr-defined]
    client = TestClient(create_app(store=store))
    for _ in range(3):
        assert client.post("/api/metrics/event", json={"event": "visit"}).status_code == 200
    r429 = client.post("/api/metrics/event", json={"event": "visit"})
    assert r429.status_code == 429
    assert r429.headers.get("retry-after") == "60"
    assert len(bumps) == 3


def test_db_leaderboard_me_rank_fallback_outside_limit() -> None:
    from contextlib import contextmanager

    from openflow_server.db import PostgresStore

    queries: list[tuple[str, tuple]] = []

    class _FakeCursor:
        def __init__(self, responses: list[tuple[list, tuple | None]]) -> None:
            self._responses = list(responses)
            self._cur: tuple[list, tuple | None] = ([], None)

        def __enter__(self) -> _FakeCursor:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def execute(self, sql: str, params: tuple = ()) -> None:
            queries.append((sql, params))
            self._cur = self._responses.pop(0)

        def fetchall(self) -> list:
            return self._cur[0]

        def fetchone(self) -> tuple | None:
            return self._cur[1]

    class _FakePool:
        def __init__(self, responses: list[tuple[list, tuple | None]]) -> None:
            self._responses = responses

        @contextmanager
        def connection(self):
            class _Conn:
                def __init__(self, resps: list) -> None:
                    self._resps = resps

                def cursor(self) -> _FakeCursor:
                    return _FakeCursor(self._resps)

            yield _Conn(self._responses)

    store = PostgresStore.__new__(PostgresStore)
    # Solved leaderboard: top 1 doesn't contain player 99 -> lookup player_stats + COUNT(*) + 1 returns rank 77
    store.pool = _FakePool([([(1, "Top", 100, 5, 50, 4)], None), ([], (20, 5)), ([], (77,))])  # type: ignore[assignment]
    res = store.leaderboard_solved(signed_in=True, limit=1, me_id=99)
    assert res["me_rank"] == 77
    assert "COUNT(*) + 1" in queries[-1][0]

    # Streaks leaderboard: top 1 doesn't contain player 99 -> fallback CTE returns rank 62
    store.pool = _FakePool([([(1, "Top", 30, 30, "2026-12-27")], None), ([], (62,))])  # type: ignore[assignment]
    res = store.leaderboard_streaks(signed_in=True, limit=1, me_id=99)
    assert res["me_rank"] == 62

    # Time trial leaderboard with pack_id: lookup best run + COUNT(*) + 1 returns rank 55
    store.pool = _FakePool([([(1, "Top", 25, "kids-4x4", 90, None)], None), ([], (12, "2026-12-27T00:00:00+00:00")), ([], (55,))])  # type: ignore[assignment]
    res = store.leaderboard_timetrial("kids-4x4", signed_in=True, limit=1, me_id=99)
    assert res["me_rank"] == 55
    assert "COUNT(*) + 1" in queries[-1][0]


def test_server_uses_orjson_response_when_installed() -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("orjson")

    from openflow_server.app import _default_json_response_class, _OrjsonResponse, create_app

    assert _default_json_response_class() is _OrjsonResponse
    app = create_app(store=_FakeStore())
    assert app.router.default_response_class is _OrjsonResponse
    assert _OrjsonResponse(content={"a": 1, 2: "b"}).body == b'{"a":1,"2":"b"}'


def test_server_serves_pwa_assets(tmp_path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from openflow_server.app import create_app

    (tmp_path / "flow_player.html").write_text("<html>player</html>", encoding="utf-8")
    (tmp_path / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (tmp_path / "service-worker.js").write_text('"use strict";', encoding="utf-8")
    icons_dir = tmp_path / "icons"
    icons_dir.mkdir()
    (icons_dir / "icon-192.png").write_bytes(b"png")

    client = TestClient(create_app(store=_FakeStore(), static_dir=tmp_path))
    assert client.get("/").status_code == 200
    assert client.get("/flow_player.html").status_code == 200
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    worker = client.get("/service-worker.js")
    assert worker.status_code == 200
    assert worker.headers["cache-control"] == "no-cache"
    assert client.get("/icons/icon-192.png").content == b"png"


def test_alembic_migrations_offline_sql_and_heads() -> None:
    pytest.importorskip("alembic")
    import io
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    root = Path(__file__).resolve().parent.parent
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "openflow_server" / "migrations"))

    script = ScriptDirectory.from_config(cfg)
    assert script.get_heads() == ["0002_indexes_and_player_stats"]

    up_buf = io.StringIO()
    cfg.output_buffer = up_buf
    command.upgrade(cfg, "head", sql=True)
    up_sql = up_buf.getvalue()
    for table in (
        "players",
        "sessions",
        "packs",
        "level_progress",
        "daily_state",
        "weekly_completions",
        "time_trial_runs",
        "achievements",
        "player_settings",
        "site_metrics_daily",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in up_sql

    down_buf = io.StringIO()
    cfg.output_buffer = down_buf
    command.downgrade(cfg, "0001_initial_schema:base", sql=True)
    down_sql = down_buf.getvalue()
    assert "DROP TABLE IF EXISTS players CASCADE" in down_sql
