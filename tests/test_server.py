"""Unit tests for openflow_server (core logic runs without [server] extra)."""

from __future__ import annotations

import pytest

from openflow_server.achievements import CATALOG, V1_CATALOG, evaluate_achievements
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
        "perfect_1",
        "perfect_10",
        "streak_3",
        "streak_7",
        "weekly_1",
        "sprinter_5",
        "sprinter_10",
    }.issubset(unlocked)
    assert "solved_100" not in unlocked
    assert "streak_30" not in unlocked

    v1_unlocked = set(
        evaluate_achievements(
            total_solved=2500,
            packs_touched=30,
            perfect_count=150,
            best_trial_score=15,
            min_line_count=25,
            packs_cleared=5,
            packs_perfected=1,
            sample_packs_touched=5,
            walls_solved=25,
            warps_solved=25,
            links_solved=25,
            bridges_solved=25,
            giant_solved=25,
        )
    )
    assert v1_unlocked == {a.code for a in V1_CATALOG}


class _FakeStore:
    def __init__(self) -> None:
        self.players: dict[str, dict] = {}
        self.sessions: dict[str, dict] = {}
        self.progress: dict[tuple[int, str, int], dict] = {}
        self.passkeys: dict[str, dict] = {}
        self.challenges: dict[str, tuple[bytes, str, int | None]] = {}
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

    def save_webauthn_challenge(self, challenge_id: str, challenge: bytes, kind: str, player_id: int | None = None, ttl_s: int = 300) -> None:
        self.challenges[challenge_id] = (challenge, kind, player_id)

    def consume_webauthn_challenge(self, challenge_id: str, kind: str) -> tuple[bytes, int | None] | None:
        rec = self.challenges.pop(challenge_id, None)
        if rec is None or rec[1] != kind:
            return None
        return rec[0], rec[2]

    def add_passkey_credential(self, player_id: int, credential_id: str, public_key: bytes, sign_count: int, transports: list[str] | None = None, nickname: str = "Passkey") -> None:
        self.passkeys[credential_id] = {
            "credential_id": credential_id,
            "player_id": player_id,
            "public_key": public_key,
            "sign_count": sign_count,
            "transports": list(transports or []),
            "nickname": nickname,
            "created_at": "2026-12-28T00:00:00+00:00",
            "last_used_at": None,
        }

    def list_passkey_credentials(self, player_id: int) -> list[dict]:
        return [
            {k: v for k, v in rec.items() if k not in ("public_key", "player_id")}
            for rec in self.passkeys.values()
            if rec["player_id"] == player_id
        ]

    def list_passkey_ids_for_username(self, username: str) -> list[tuple[str, list[str]]]:
        p = self.players.get(username.lower())
        if not p:
            return []
        return [(cid, rec["transports"]) for cid, rec in self.passkeys.items() if rec["player_id"] == p["id"]]

    def get_passkey_with_player(self, credential_id: str) -> dict | None:
        rec = self.passkeys.get(credential_id)
        if not rec:
            return None
        p = next(v for v in self.players.values() if v["id"] == rec["player_id"])
        return {
            "credential_id": rec["credential_id"],
            "public_key": rec["public_key"],
            "sign_count": rec["sign_count"],
            "player": {k: p[k] for k in ("id", "username", "display_name", "is_admin")},
        }

    def touch_passkey_sign_count(self, credential_id: str, new_sign_count: int) -> None:
        self.passkeys[credential_id]["sign_count"] = new_sign_count

    def delete_passkey_credential(self, player_id: int, credential_id: str) -> bool:
        rec = self.passkeys.get(credential_id)
        if not rec or rec["player_id"] != player_id:
            return False
        del self.passkeys[credential_id]
        return True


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

    # Save progress & inspect active v1.0 achievement catalog endpoint
    pr = client.post("/api/progress", json={"pack_id": "kids-4x4", "level_idx": 0, "moves": 3, "is_perfect": True})
    assert pr.status_code == 200
    assert "first_flow" in pr.json()["achievements"]

    ach_res = client.get("/api/achievements")
    assert ach_res.status_code == 200
    ach_items = ach_res.json()["achievements"]
    assert [item["code"] for item in ach_items] == [a.code for a in V1_CATALOG]
    assert all(not item["code"].startswith(("streak_", "weekly_")) for item in ach_items)
    assert next(item for item in ach_items if item["code"] == "first_flow")["unlocked"] is True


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


def test_server_falls_back_to_stdlib_json_response_without_orjson(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    pytest.importorskip("fastapi")
    from fastapi.responses import JSONResponse

    from openflow_server.app import _default_json_response_class, create_app

    monkeypatch.setitem(sys.modules, "orjson", None)
    assert _default_json_response_class() is JSONResponse
    app = create_app(store=_FakeStore())
    assert app.router.default_response_class is JSONResponse


def test_server_serves_pwa_assets(tmp_path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from openflow_server.app import create_app

    (tmp_path / "flow_player.html").write_text("<html>player</html>", encoding="utf-8")
    (tmp_path / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (tmp_path / "service-worker.js").write_text('"use strict";', encoding="utf-8")
    (tmp_path / "version.json").write_text(
        '{"commit":"abc1234","app_commit":"abc1234","packs_commit":"def5678","tag":"v1.0.0-rc.1"}\n',
        encoding="utf-8",
    )
    icons_dir = tmp_path / "icons"
    icons_dir.mkdir()
    (icons_dir / "icon-192.png").write_bytes(b"png")
    fonts_dir = tmp_path / "fonts"
    fonts_dir.mkdir()
    (fonts_dir / "inter-latin.woff2").write_bytes(b"wOF2")

    client = TestClient(create_app(store=_FakeStore(), static_dir=tmp_path))
    assert client.get("/").status_code == 200
    assert client.get("/flow_player.html").status_code == 200
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.headers["content-type"].startswith("application/manifest+json")
    worker = client.get("/service-worker.js")
    assert worker.status_code == 200
    assert worker.headers["cache-control"] == "no-cache"
    ver = client.get("/version.json")
    assert ver.status_code == 200
    assert ver.headers["content-type"].startswith("application/json")
    assert ver.headers["cache-control"] == "no-cache"
    assert ver.json() == {
        "commit": "abc1234",
        "app_commit": "abc1234",
        "packs_commit": "def5678",
        "tag": "v1.0.0-rc.1",
    }
    assert client.get("/icons/icon-192.png").content == b"png"
    assert client.get("/fonts/inter-latin.woff2").content == b"wOF2"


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
    assert script.get_heads() == ["0003_passkeys"]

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
        "passkey_credentials",
        "webauthn_challenges",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in up_sql

    down_buf = io.StringIO()
    cfg.output_buffer = down_buf
    command.downgrade(cfg, "0001_initial_schema:base", sql=True)
    down_sql = down_buf.getvalue()
    assert "DROP TABLE IF EXISTS players CASCADE" in down_sql


def test_server_passkey_endpoints_and_challenge_lifecycle(monkeypatch) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("webauthn")
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from openflow_server.app import create_app

    store = _FakeStore()
    client = TestClient(create_app(store=store))

    # Registration options require auth
    assert client.post("/api/auth/passkey/register/options").status_code == 401

    assert client.post("/api/auth/register", json={"username": "alice", "password": "secretpassword"}).status_code == 200
    reg_opts = client.post("/api/auth/passkey/register/options", headers={"Origin": "http://localhost:8000"})
    assert reg_opts.status_code == 200
    data = reg_opts.json()
    assert data["options"]["rp"]["id"] == "localhost"
    ch_id = data["challenge_id"]

    monkeypatch.setattr(
        "webauthn.verify_registration_response",
        lambda **kwargs: SimpleNamespace(credential_id=b"cred-1234", credential_public_key=b"pk-bytes", sign_count=1),
    )
    verify = client.post(
        "/api/auth/passkey/register/verify",
        headers={"Origin": "http://localhost:8000"},
        json={"challenge_id": ch_id, "nickname": "Laptop", "credential": {"id": "Y3JlZC0xMjM0", "response": {"transports": ["internal"]}}},
    )
    assert verify.status_code == 200
    cred_id = verify.json()["credential_id"]
    assert len(verify.json()["passkeys"]) == 1

    # Challenge cannot be replayed
    replay = client.post(
        "/api/auth/passkey/register/verify",
        headers={"Origin": "http://localhost:8000"},
        json={"challenge_id": ch_id, "nickname": "Laptop", "credential": {"id": cred_id, "response": {}}},
    )
    assert replay.status_code == 400

    # Logout and sign in with passkey (username-scoped + unknown user rejected)
    client.post("/api/auth/logout")
    assert client.post("/api/auth/passkey/login/options", json={"username": "nobody"}).status_code == 404
    login_opts = client.post("/api/auth/passkey/login/options", json={"username": "alice"})
    assert login_opts.status_code == 200
    assert len(login_opts.json()["options"]["allowCredentials"]) == 1
    lch_id = login_opts.json()["challenge_id"]

    monkeypatch.setattr(
        "webauthn.verify_authentication_response",
        lambda **kwargs: SimpleNamespace(new_sign_count=2),
    )
    login_verify = client.post(
        "/api/auth/passkey/login/verify",
        headers={"Origin": "http://localhost:8000"},
        json={"challenge_id": lch_id, "credential": {"id": cred_id, "response": {}}},
    )
    assert login_verify.status_code == 200
    assert login_verify.json()["player"]["username"] == "alice"
    assert store.passkeys[cred_id]["sign_count"] == 2

    # List & delete passkey
    assert len(client.get("/api/auth/passkeys").json()["passkeys"]) == 1
    assert client.delete(f"/api/auth/passkeys/{cred_id}").status_code == 200
    assert client.get("/api/auth/passkeys").json()["passkeys"] == []
    assert client.delete(f"/api/auth/passkeys/{cred_id}").status_code == 404


def test_server_base_path_mounting(tmp_path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from openflow_server.app import _normalize_base_path, create_app

    assert _normalize_base_path(None) == ""
    assert _normalize_base_path("/") == ""
    assert _normalize_base_path("openflow") == "/openflow"
    assert _normalize_base_path("/openflow/") == "/openflow"

    (tmp_path / "flow_player.html").write_text("<html>player</html>", encoding="utf-8")
    (tmp_path / "version.json").write_text('{"commit":"abc1234"}\n', encoding="utf-8")

    # Default root path serves at /
    root_client = TestClient(create_app(store=_FakeStore(), static_dir=tmp_path))
    assert root_client.get("/api/health").status_code == 200
    assert root_client.get("/").status_code == 200
    assert root_client.get("/version.json").status_code == 200

    # Custom base_path mounts everything under /openflow
    sub_client = TestClient(create_app(store=_FakeStore(), static_dir=tmp_path, base_path="/openflow"))
    assert sub_client.get("/api/health").status_code == 404
    assert sub_client.get("/openflow/api/health").status_code == 200
    assert sub_client.get("/openflow/").status_code == 200
    assert sub_client.get("/openflow/version.json").status_code == 200
    reg = sub_client.post("/openflow/api/auth/register", json={"username": "bob", "password": "secretpassword"})
    assert reg.status_code == 200
    assert "path=/openflow" in reg.headers.get("set-cookie", "").lower()


def test_server_subpath_proxy_webauthn_cookies_and_admin(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("webauthn")
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from openflow_server.app import create_app

    (tmp_path / "flow_player.html").write_text("<html>player</html>", encoding="utf-8")
    monkeypatch.setenv("COOKIE_SECURE", "auto")
    monkeypatch.delenv("WEBAUTHN_ORIGINS", raising=False)
    monkeypatch.delenv("WEBAUTHN_RP_ID", raising=False)

    store = _FakeStore()
    client = TestClient(create_app(store=store, static_dir=tmp_path, base_path="/openflow"))

    # Bare /openflow redirects with a scheme-agnostic relative Location (never http:// downgrade)
    redir = client.get(
        "/openflow?pack=kids-4x4",
        headers={"Host": "josedr88.com", "X-Forwarded-Proto": "https"},
        follow_redirects=False,
    )
    assert redir.status_code == 307
    assert redir.headers["location"] == "/openflow/?pack=kids-4x4"

    # Admin page uses relative ./ links and BASE_PATH-aware routing
    admin_resp = client.get("/openflow/admin")
    assert admin_resp.status_code == 200
    assert 'href="./"' in admin_resp.text
    assert 'href="/"' not in admin_resp.text
    assert 'href="/?pack=' not in admin_resp.text
    assert "BASE_PATH" in admin_resp.text

    # COOKIE_SECURE=auto omits Secure on plain HTTP and sets Secure under X-Forwarded-Proto: https
    reg = client.post("/openflow/api/auth/register", json={"username": "proxyuser", "password": "secretpassword"})
    assert reg.status_code == 200
    sc_http = reg.headers.get("set-cookie", "").lower()
    assert "path=/openflow" in sc_http
    assert "secure" not in sc_http

    login = client.post(
        "/openflow/api/auth/login",
        headers={"Host": "internal:8000", "X-Forwarded-Host": "josedr88.com", "X-Forwarded-Proto": "https, http"},
        json={"username": "proxyuser", "password": "secretpassword"},
    )
    assert login.status_code == 200
    sc_https = login.headers.get("set-cookie", "").lower()
    assert "path=/openflow" in sc_https
    assert "secure" in sc_https
    # TestClient uses http:// backend URL (like a reverse proxy); forward the Secure cookie via Cookie header
    cookie_hdr = "; ".join(f"{k}={v}" for k, v in login.cookies.items())

    # WebAuthn derives rp_id and expected_origin from X-Forwarded-Host + first X-Forwarded-Proto hop
    captured: dict[str, object] = {}

    def _fake_verify(**kwargs):
        captured["expected_rp_id"] = kwargs["expected_rp_id"]
        captured["expected_origin"] = kwargs["expected_origin"]
        return SimpleNamespace(credential_id=b"cred-sub", credential_public_key=b"pk-sub", sign_count=1)

    monkeypatch.setattr("webauthn.verify_registration_response", _fake_verify)
    proxy_hdrs = {
        "Cookie": cookie_hdr,
        "Host": "internal:8000",
        "X-Forwarded-Host": "josedr88.com",
        "X-Forwarded-Proto": "https, http",
    }
    opts = client.post("/openflow/api/auth/passkey/register/options", headers=proxy_hdrs)
    assert opts.status_code == 200
    assert opts.json()["options"]["rp"]["id"] == "josedr88.com"
    ver = client.post(
        "/openflow/api/auth/passkey/register/verify",
        headers=proxy_hdrs,
        json={"challenge_id": opts.json()["challenge_id"], "credential": {"id": "Y3JlZC1zdWI", "response": {}}},
    )
    assert ver.status_code == 200
    assert captured == {"expected_rp_id": "josedr88.com", "expected_origin": ["https://josedr88.com"]}

    # WEBAUTHN_ORIGINS configured with a subpath normalizes to RFC 6454 origin (scheme://host)
    monkeypatch.setenv("WEBAUTHN_ORIGINS", "https://josedr88.com/openflow")
    opts2 = client.post("/openflow/api/auth/passkey/register/options", headers={"Cookie": cookie_hdr})
    assert opts2.status_code == 200
    assert opts2.json()["options"]["rp"]["id"] == "josedr88.com"
    ver2 = client.post(
        "/openflow/api/auth/passkey/register/verify",
        headers={"Cookie": cookie_hdr},
        json={"challenge_id": opts2.json()["challenge_id"], "credential": {"id": "Y3JlZC1zdWIy", "response": {}}},
    )
    assert ver2.status_code == 200
    assert captured == {"expected_rp_id": "josedr88.com", "expected_origin": ["https://josedr88.com"]}

    # Logout clears cookie with matching Path=/openflow and Secure flag
    out = client.post("/openflow/api/auth/logout", headers={"Cookie": cookie_hdr, "X-Forwarded-Proto": "https"})
    assert out.status_code == 200
    sc_out = out.headers.get("set-cookie", "").lower()
    assert "path=/openflow" in sc_out
    assert "secure" in sc_out
