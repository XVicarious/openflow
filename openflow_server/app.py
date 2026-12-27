# ruff: noqa: B008
"""FastAPI application serving OpenFlow API + static player/packs."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from openflow_server.achievements import CATALOG
from openflow_server.db import SESSION_COOKIE, PostgresStore


class RegisterReq(BaseModel):
    username: str = Field(min_length=2, max_length=32, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=6, max_length=128)
    display_name: str | None = Field(default=None, max_length=40)


class LoginReq(BaseModel):
    username: str
    password: str


class ProgressReq(BaseModel):
    pack_id: str = Field(min_length=1, max_length=120)
    level_idx: int = Field(ge=0, le=10000)
    moves: int = Field(ge=1, le=100000)
    strokes: int | None = Field(default=None, ge=0, le=100000)
    is_perfect: bool = False


class DailyReq(BaseModel):
    date_key: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class WeeklyReq(BaseModel):
    week_key: str = Field(pattern=r"^\d{4}-W\d{2}$")


class TimeTrialReq(BaseModel):
    pack_id: str = Field(min_length=1, max_length=120)
    score: int = Field(ge=0, le=200)
    duration_s: int = Field(ge=30, le=600)


class SettingsReq(BaseModel):
    settings: dict[str, Any]


def create_app(store: Any | None = None, static_dir: Path | None = None) -> FastAPI:
    allow_reg = os.environ.get("ALLOW_REGISTRATION", "true").lower() not in ("0", "false", "no")
    cookie_secure = os.environ.get("COOKIE_SECURE", "false").lower() in ("1", "true", "yes")
    cors_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
    raw_samesite = os.environ.get("COOKIE_SAMESITE", "").strip().lower()
    cookie_samesite = raw_samesite or ("none" if (cors_origins and cookie_secure) else "lax")
    session_days = max(1, int(os.environ.get("SESSION_DAYS", "30")))
    static_root = static_dir or Path(os.environ.get("OPENFLOW_STATIC_DIR", "."))

    state: dict[str, Any] = {"store": store}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if state["store"] is None:
            pg = PostgresStore()
            pg.init_schema()
            state["store"] = pg
            try:
                yield
            finally:
                pg.close()
        else:
            yield

    app = FastAPI(title="OpenFlow Server", version="0.1.0", lifespan=lifespan)
    if cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=cors_origins,
            allow_credentials=True,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    def get_store() -> Any:
        return state["store"]

    def current_player(request: Request, db: Any = Depends(get_store)) -> dict[str, Any] | None:
        return db.get_player_by_session(request.cookies.get(SESSION_COOKIE))

    def require_player(player: dict[str, Any] | None = Depends(current_player)) -> dict[str, Any]:
        if player is None:
            raise HTTPException(status_code=401, detail="Not signed in")
        return player

    def _set_session_cookie(response: Response, token: str) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite=cookie_samesite,  # type: ignore[arg-type]
            secure=cookie_secure,
            max_age=session_days * 86400,
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": 1, "registration": allow_reg}

    @app.post("/api/auth/register")
    def register(req: RegisterReq, response: Response, db: Any = Depends(get_store)) -> dict[str, Any]:
        if not allow_reg:
            raise HTTPException(status_code=403, detail="Registration is disabled")
        try:
            player = db.register_player(req.username, req.password, req.display_name)
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise HTTPException(status_code=409, detail="Username already taken") from exc
            raise
        token = db.create_session(player["id"], days=session_days)
        _set_session_cookie(response, token)
        return {"player": player}

    @app.post("/api/auth/login")
    def login(req: LoginReq, response: Response, db: Any = Depends(get_store)) -> dict[str, Any]:
        player = db.authenticate_player(req.username, req.password)
        if player is None:
            raise HTTPException(status_code=401, detail="Invalid username or password")
        token = db.create_session(player["id"], days=session_days)
        _set_session_cookie(response, token)
        return {"player": player}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, db: Any = Depends(get_store)) -> dict[str, Any]:
        db.delete_session(request.cookies.get(SESSION_COOKIE))
        response.delete_cookie(SESSION_COOKIE)
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(player: dict[str, Any] | None = Depends(current_player)) -> dict[str, Any]:
        return {"player": player}

    @app.get("/api/sync")
    def get_sync(player: dict[str, Any] = Depends(require_player), db: Any = Depends(get_store)) -> dict[str, Any]:
        return db.get_sync_snapshot(player["id"])

    @app.post("/api/sync/import")
    def sync_import(
        payload: dict[str, Any],
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return db.merge_sync_import(player["id"], payload)

    @app.post("/api/progress")
    def post_progress(
        req: ProgressReq,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        achs = db.upsert_progress(
            player["id"], req.pack_id, req.level_idx, req.moves, req.strokes, req.is_perfect
        )
        return {"ok": True, "achievements": achs}

    @app.put("/api/settings")
    def put_settings(
        req: SettingsReq,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        db.save_settings(player["id"], req.settings)
        return {"ok": True}

    @app.post("/api/daily/solve")
    def daily_solve(
        req: DailyReq,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return db.record_daily_solve(player["id"], req.date_key)

    @app.post("/api/weekly/solve")
    def weekly_solve(
        req: WeeklyReq,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        achs = db.record_weekly_solve(player["id"], req.week_key)
        return {"ok": True, "achievements": achs}

    @app.post("/api/timetrial")
    def post_timetrial(
        req: TimeTrialReq,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return db.record_time_trial(player["id"], req.pack_id, req.score, req.duration_s)

    @app.get("/api/achievements")
    def get_achievements(
        player: dict[str, Any] | None = Depends(current_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        unlocked = set(db.get_sync_snapshot(player["id"])["achievements"]) if player else set()
        return {
            "achievements": [
                {
                    "code": a.code,
                    "title": a.title,
                    "description": a.description,
                    "unlocked": a.code in unlocked,
                }
                for a in CATALOG
            ]
        }

    @app.get("/api/leaderboards/timetrial")
    def lb_timetrial(
        pack_id: str | None = Query(default=None),
        limit: int = Query(default=25, ge=1, le=50),
        player: dict[str, Any] | None = Depends(current_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return db.leaderboard_timetrial(pack_id, player is not None, limit, player["id"] if player else None)

    @app.get("/api/leaderboards/solved")
    def lb_solved(
        limit: int = Query(default=25, ge=1, le=50),
        player: dict[str, Any] | None = Depends(current_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return db.leaderboard_solved(player is not None, limit, player["id"] if player else None)

    @app.get("/api/leaderboards/streaks")
    def lb_streaks(
        limit: int = Query(default=25, ge=1, le=50),
        player: dict[str, Any] | None = Depends(current_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return db.leaderboard_streaks(player is not None, limit, player["id"] if player else None)

    packs_dir = static_root / "packs"
    if packs_dir.is_dir():
        app.mount("/packs", StaticFiles(directory=str(packs_dir)), name="packs")

    player_html = static_root / "flow_player.html"
    if player_html.is_file():

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(player_html)

    return app


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
