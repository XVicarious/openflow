# ruff: noqa: B008
"""FastAPI application serving OpenFlow API + static player/packs."""

from __future__ import annotations

import gzip
import hashlib
import inspect
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from openflow.pack import decode_pack, write_manifest
from openflow_server.achievements import V1_CATALOG
from openflow_server.db import SESSION_COOKIE, PostgresStore


class RegisterReq(BaseModel):
    username: str = Field(min_length=2, max_length=32, pattern=r"^[a-zA-Z0-9_.-]+$")
    password: str = Field(min_length=6, max_length=128)
    display_name: str | None = Field(default=None, max_length=40)


class LoginReq(BaseModel):
    username: str
    password: str


class PasskeyRegisterVerifyReq(BaseModel):
    challenge_id: str = Field(min_length=8, max_length=128)
    credential: dict[str, Any]
    nickname: str = Field(default="Passkey", max_length=40)


class PasskeyLoginOptionsReq(BaseModel):
    username: str | None = Field(default=None, max_length=32)


class PasskeyLoginVerifyReq(BaseModel):
    challenge_id: str = Field(min_length=8, max_length=128)
    credential: dict[str, Any]


class ProgressReq(BaseModel):
    pack_id: str = Field(min_length=1, max_length=120)
    level_idx: int = Field(ge=0, le=10000)
    moves: int = Field(ge=1, le=100000)
    strokes: int | None = Field(default=None, ge=0, le=100000)
    is_perfect: bool = False
    level_hash: str | None = Field(default=None, min_length=1, max_length=128)
    solved_at: int | float | str | None = None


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


class MetricEventReq(BaseModel):
    event: str = Field(pattern=r"^(visit|solve|trial)$")


class PlayerAdminPatchReq(BaseModel):
    is_admin: bool


class PlayerPasswordReq(BaseModel):
    password: str = Field(min_length=6, max_length=128)


class AdminConfigReq(BaseModel):
    allow_registration: bool


class GenJobReq(BaseModel):
    rows: int = Field(default=6, ge=4, le=16)
    cols: int = Field(default=6, ge=4, le=16)
    colors: str = Field(default="5-6", pattern=r"^(auto|\d+(-\d+)?)$")
    num_levels: int = Field(default=10, ge=1, le=200)
    min_path_len: int = Field(default=3, ge=2, le=20)
    max_path_len: int | None = Field(default=None, ge=2, le=100)
    fill_all: bool = True
    forbid_self_touch: bool = True
    strict_unique: bool = True
    uniqueness: str = Field(default="unique", pattern=r"^(any|unique|multi)$")
    wall_mode: str = Field(default="none", pattern=r"^(none|random|courtyard)$")
    wall_count: int | None = Field(default=None, ge=0, le=200)
    warp_mode: str = Field(default="none", pattern=r"^(none|horizontal|vertical|torus|mobius|klein|edges|progressive)$")
    warp_count: int | None = Field(default=None, ge=0, le=200)
    link_mode: str = Field(default="none", pattern=r"^(none|pairs|chain|loop|multi_loop|single_line)$")
    link_count: int | None = Field(default=None, ge=0, le=200)
    solver: str = Field(default="auto", pattern=r"^(auto|backtrack|sat|cpsat)$")
    seed: int | None = None
    max_seconds: int = Field(default=180, ge=5, le=1800)
    output_name: str = Field(default="staging-job", pattern=r"^[a-zA-Z0-9_.-]+$")
    title: str | None = Field(default=None, max_length=80)
    pack_after: bool = True


_PACK_EXT_RE = re.compile(r"\.flp(\.gz)?$", re.IGNORECASE)
_PROGRESS_BAR_RE = re.compile(r"\[[█░]+\]\s*(\d+)\s*/\s*(\d+)")
_GENERATED_RE = re.compile(r"\bGenerated\s+(\d+)\s*/\s*(\d+)\s+level\(s\)")
_MAX_JOBS_HISTORY = 100


def _pack_id_from_filename(name: str) -> str:
    return _PACK_EXT_RE.sub("", name)


def _parse_job_progress(chunk: str, target: int) -> int | None:
    best: int | None = None
    for pat in (_PROGRESS_BAR_RE, _GENERATED_RE):
        for m in pat.finditer(chunk):
            found, total = int(m.group(1)), int(m.group(2))
            if total == target and 0 <= found <= target:
                best = found if best is None else max(best, found)
    return best


def _prune_jobs(jobs: list[dict[str, Any]], max_history: int = _MAX_JOBS_HISTORY) -> None:
    if len(jobs) <= max_history:
        return
    excess = len(jobs) - max_history
    pruned: list[dict[str, Any]] = []
    for j in jobs:
        if excess > 0 and j.get("status") != "running":
            excess -= 1
            continue
        pruned.append(j)
    jobs[:] = pruned


class _SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client IP."""

    def __init__(self, max_requests: int, window_s: float = 60.0, max_keys: int = 2048) -> None:
        self.max_requests = max(1, max_requests)
        self.window_s = max(1.0, window_s)
        self.max_keys = max(64, max_keys)
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        cutoff = t - self.window_s
        with self._lock:
            if len(self._buckets) >= self.max_keys and key not in self._buckets:
                stale = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
                for k in stale:
                    del self._buckets[k]
                if len(self._buckets) >= self.max_keys:
                    oldest = min(self._buckets, key=lambda k: self._buckets[k][-1] if self._buckets[k] else 0.0)
                    del self._buckets[oldest]
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.max_requests:
                return False
            dq.append(t)
            return True


class _OrjsonResponse(JSONResponse):
    """Fast orjson-backed JSONResponse without FastAPI's deprecated ORJSONResponse wrapper."""

    def render(self, content: Any) -> bytes:
        import orjson

        return orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS)


def _default_json_response_class() -> type[JSONResponse]:
    try:
        import orjson  # noqa: F401

        return _OrjsonResponse
    except Exception:
        return JSONResponse


def _normalize_base_path(raw: str | None) -> str:
    p = (raw or "").strip()
    if not p or p == "/":
        return ""
    return "/" + p.strip("/")


def _forwarded_proto(request: Request) -> str:
    raw = request.headers.get("x-forwarded-proto", "")
    first = raw.split(",")[0].strip().lower() if raw else ""
    return first or request.url.scheme or "http"


def _normalize_origin(raw: str) -> str:
    s = raw.strip().rstrip("/")
    if not s:
        return ""
    parsed = urlparse(s)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return s


def create_app(
    store: Any | None = None,
    static_dir: Path | None = None,
    base_path: str | None = None,
) -> FastAPI:
    allow_reg = os.environ.get("ALLOW_REGISTRATION", "true").lower() not in ("0", "false", "no")
    raw_cookie_secure = os.environ.get("COOKIE_SECURE", "false").strip().lower()
    cookie_secure_auto = raw_cookie_secure == "auto"
    cookie_secure_fixed = raw_cookie_secure in ("1", "true", "yes")
    cors_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
    raw_samesite = os.environ.get("COOKIE_SAMESITE", "").strip().lower()
    cookie_samesite = raw_samesite or ("none" if (cors_origins and (cookie_secure_fixed or cookie_secure_auto)) else "lax")
    session_days = max(1, int(os.environ.get("SESSION_DAYS", "30")))
    static_root = static_dir or Path(os.environ.get("OPENFLOW_STATIC_DIR", "."))
    norm_base_path = _normalize_base_path(os.environ.get("BASE_PATH", "/") if base_path is None else base_path)
    cookie_path = norm_base_path or "/"

    state: dict[str, Any] = {"store": store, "allow_reg": allow_reg}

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

    app = FastAPI(
        title="OpenFlow Server",
        version="0.1.0",
        lifespan=None if norm_base_path else lifespan,
        default_response_class=_default_json_response_class(),
    )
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

    def require_admin(player: dict[str, Any] = Depends(require_player)) -> dict[str, Any]:
        if not player.get("is_admin"):
            raise HTTPException(status_code=403, detail="Admin privileges required")
        return player

    jobs: list[dict[str, Any]] = []
    job_seq = 0
    jobs_lock = threading.Lock()
    metrics_rpm = max(1, int(os.environ.get("METRICS_RATE_LIMIT", "60")))
    metrics_limiter = _SlidingWindowRateLimiter(max_requests=metrics_rpm, window_s=60.0)
    meta_hashes_lock = threading.Lock()
    meta_hashes_cache: dict[str, tuple[int, list[str]]] = {}

    def _load_pack_level_hashes() -> dict[str, list[str]]:
        packs_folder = static_root / "packs"
        if not packs_folder.is_dir():
            return {}
        out: dict[str, list[str]] = {}
        seen_files: set[str] = set()
        with meta_hashes_lock:
            for mf in sorted(packs_folder.glob("*.meta.json"), key=lambda p: p.name.lower()):
                if not mf.is_file():
                    continue
                pack_id = mf.name[: -len(".meta.json")]
                if not pack_id:
                    continue
                seen_files.add(pack_id)
                try:
                    st_ns = mf.stat().st_mtime_ns
                except OSError:
                    continue
                cached = meta_hashes_cache.get(pack_id)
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
                meta_hashes_cache[pack_id] = (st_ns, hashes)
                if hashes:
                    out[pack_id] = hashes
            for stale_id in [pid for pid in meta_hashes_cache if pid not in seen_files]:
                del meta_hashes_cache[stale_id]
        return out

    def _supports_kwarg(fn: Any, name: str) -> bool:
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return False
        return name in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())

    def _scan_pack_dir(folder: Path, channel: str) -> list[dict[str, Any]]:
        if not folder.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for pf in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if not (pf.is_file() and pf.name.lower().endswith((".flp", ".flp.gz"))):
                continue
            raw_file = pf.read_bytes()
            sha = hashlib.sha256(raw_file).hexdigest()[:16]
            try:
                raw = gzip.decompress(raw_file) if pf.name.lower().endswith(".gz") else raw_file
                dec = decode_pack(raw)
                title = dec["title"]
                cnt = len(dec["levels"])
                ver = dec["version"]
            except Exception:
                title, cnt, ver = pf.name, 0, 0
            out.append(
                {
                    "id": _pack_id_from_filename(pf.name),
                    "file": pf.name,
                    "title": title,
                    "levels": cnt,
                    "version": ver,
                    "bytes": len(raw_file),
                    "sha256": sha,
                    "channel": channel,
                }
            )
        return out

    def _is_cookie_secure(request: Request) -> bool:
        if cookie_secure_auto:
            return _forwarded_proto(request) == "https"
        return cookie_secure_fixed

    def _set_session_cookie(response: Response, token: str, request: Request) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            token,
            httponly=True,
            samesite=cookie_samesite,  # type: ignore[arg-type]
            secure=_is_cookie_secure(request),
            max_age=session_days * 86400,
            path=cookie_path,
        )

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": 1, "registration": bool(state["allow_reg"])}

    @app.post("/api/auth/register")
    def register(
        req: RegisterReq,
        request: Request,
        response: Response,
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if not state["allow_reg"]:
            raise HTTPException(status_code=403, detail="Registration is disabled")
        try:
            player = db.register_player(req.username, req.password, req.display_name)
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise HTTPException(status_code=409, detail="Username already taken") from exc
            raise
        token = db.create_session(player["id"], days=session_days)
        _set_session_cookie(response, token, request)
        return {"player": player}

    @app.post("/api/auth/login")
    def login(
        req: LoginReq,
        request: Request,
        response: Response,
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        player = db.authenticate_player(req.username, req.password)
        if player is None:
            raise HTTPException(status_code=401, detail="Invalid username or password")
        token = db.create_session(player["id"], days=session_days)
        _set_session_cookie(response, token, request)
        return {"player": player}

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response, db: Any = Depends(get_store)) -> dict[str, Any]:
        db.delete_session(request.cookies.get(SESSION_COOKIE))
        response.delete_cookie(
            SESSION_COOKIE,
            path=cookie_path,
            httponly=True,
            samesite=cookie_samesite,  # type: ignore[arg-type]
            secure=_is_cookie_secure(request),
        )
        return {"ok": True}

    @app.get("/api/auth/me")
    def me(player: dict[str, Any] | None = Depends(current_player)) -> dict[str, Any]:
        return {"player": player}

    def _webauthn_rp(request: Request) -> tuple[str, str, list[str]]:
        rp_name = os.environ.get("WEBAUTHN_RP_NAME", "OpenFlow").strip() or "OpenFlow"
        origin_hdr = _normalize_origin(request.headers.get("origin", ""))
        fwd_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
        host_hdr = fwd_host or request.headers.get("host", "").strip()
        raw_origins = os.environ.get("WEBAUTHN_ORIGINS", "").strip()
        if raw_origins:
            origins = [_normalize_origin(o) for o in raw_origins.split(",") if _normalize_origin(o)]
        elif origin_hdr:
            origins = [origin_hdr]
        elif host_hdr:
            scheme = _forwarded_proto(request)
            origins = [_normalize_origin(f"{scheme}://{host_hdr}")]
        else:
            origins = ["http://localhost:8000"]
        rp_id = os.environ.get("WEBAUTHN_RP_ID", "").strip()
        if not rp_id:
            parsed = urlparse(origins[0])
            rp_id = parsed.hostname or "localhost"
        return rp_id, rp_name, origins

    @app.post("/api/auth/passkey/register/options")
    def passkey_register_options(
        request: Request,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        try:
            from webauthn import generate_registration_options, options_to_json
            from webauthn.helpers import base64url_to_bytes
            from webauthn.helpers.structs import (
                AuthenticatorSelectionCriteria,
                PublicKeyCredentialDescriptor,
                ResidentKeyRequirement,
                UserVerificationRequirement,
            )
        except ImportError as exc:
            raise HTTPException(status_code=501, detail="Passkey support requires the 'webauthn' package") from exc

        rp_id, rp_name, _origins = _webauthn_rp(request)
        existing = db.list_passkey_credentials(player["id"])
        exclude_creds = [
            PublicKeyCredentialDescriptor(id=base64url_to_bytes(c["credential_id"]))
            for c in existing
        ]
        opts = generate_registration_options(
            rp_id=rp_id,
            rp_name=rp_name,
            user_id=str(player["id"]).encode("utf-8"),
            user_name=player["username"],
            user_display_name=player["display_name"] or player["username"],
            exclude_credentials=exclude_creds,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.PREFERRED,
                user_verification=UserVerificationRequirement.PREFERRED,
            ),
        )
        challenge_id = secrets.token_urlsafe(24)
        db.save_webauthn_challenge(challenge_id, opts.challenge, "register", player_id=player["id"])
        return {"challenge_id": challenge_id, "options": json.loads(options_to_json(opts))}

    @app.post("/api/auth/passkey/register/verify")
    def passkey_register_verify(
        req: PasskeyRegisterVerifyReq,
        request: Request,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        try:
            from webauthn import verify_registration_response
            from webauthn.helpers import bytes_to_base64url
        except ImportError as exc:
            raise HTTPException(status_code=501, detail="Passkey support requires the 'webauthn' package") from exc

        rec = db.consume_webauthn_challenge(req.challenge_id, "register")
        if rec is None:
            raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge")
        challenge, ch_player_id = rec
        if ch_player_id != player["id"]:
            raise HTTPException(status_code=403, detail="Challenge does not match active user")

        rp_id, _rp_name, origins = _webauthn_rp(request)
        try:
            verified = verify_registration_response(
                credential=req.credential,
                expected_challenge=challenge,
                expected_rp_id=rp_id,
                expected_origin=origins,
                require_user_verification=False,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Passkey registration failed: {exc}") from exc

        cred_id = bytes_to_base64url(verified.credential_id)
        transports_raw = (req.credential.get("response") or {}).get("transports") or []
        transports = [str(t)[:24] for t in transports_raw if isinstance(t, str)][:8]
        try:
            db.add_passkey_credential(
                player["id"],
                cred_id,
                verified.credential_public_key,
                verified.sign_count,
                transports=transports,
                nickname=req.nickname,
            )
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise HTTPException(status_code=409, detail="Passkey already registered") from exc
            raise
        return {"ok": True, "credential_id": cred_id, "passkeys": db.list_passkey_credentials(player["id"])}

    @app.post("/api/auth/passkey/login/options")
    def passkey_login_options(
        request: Request,
        req: PasskeyLoginOptionsReq | None = None,
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        try:
            from webauthn import generate_authentication_options, options_to_json
            from webauthn.helpers import base64url_to_bytes
            from webauthn.helpers.structs import (
                PublicKeyCredentialDescriptor,
                UserVerificationRequirement,
            )
        except ImportError as exc:
            raise HTTPException(status_code=501, detail="Passkey support requires the 'webauthn' package") from exc

        rp_id, _rp_name, _origins = _webauthn_rp(request)
        allow_creds: list[PublicKeyCredentialDescriptor] | None = None
        if req and req.username and req.username.strip():
            found = db.list_passkey_ids_for_username(req.username)
            if not found:
                raise HTTPException(status_code=404, detail="No passkeys registered for that user")
            allow_creds = [
                PublicKeyCredentialDescriptor(id=base64url_to_bytes(cid))
                for cid, _transports in found
            ]
        opts = generate_authentication_options(
            rp_id=rp_id,
            allow_credentials=allow_creds,
            user_verification=UserVerificationRequirement.PREFERRED,
        )
        challenge_id = secrets.token_urlsafe(24)
        db.save_webauthn_challenge(challenge_id, opts.challenge, "authenticate", player_id=None)
        return {"challenge_id": challenge_id, "options": json.loads(options_to_json(opts))}

    @app.post("/api/auth/passkey/login/verify")
    def passkey_login_verify(
        req: PasskeyLoginVerifyReq,
        request: Request,
        response: Response,
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        try:
            from webauthn import verify_authentication_response
        except ImportError as exc:
            raise HTTPException(status_code=501, detail="Passkey support requires the 'webauthn' package") from exc

        rec = db.consume_webauthn_challenge(req.challenge_id, "authenticate")
        if rec is None:
            raise HTTPException(status_code=400, detail="Invalid or expired passkey challenge")
        challenge, _ = rec

        cred_id = str(req.credential.get("id") or "")
        if not cred_id:
            raise HTTPException(status_code=400, detail="Missing credential id")
        stored = db.get_passkey_with_player(cred_id)
        if stored is None:
            raise HTTPException(status_code=401, detail="Unknown passkey")

        rp_id, _rp_name, origins = _webauthn_rp(request)
        try:
            verified = verify_authentication_response(
                credential=req.credential,
                expected_challenge=challenge,
                expected_rp_id=rp_id,
                expected_origin=origins,
                credential_public_key=stored["public_key"],
                credential_current_sign_count=stored["sign_count"],
                require_user_verification=False,
            )
        except Exception as exc:
            raise HTTPException(status_code=401, detail=f"Passkey verification failed: {exc}") from exc

        db.touch_passkey_sign_count(cred_id, verified.new_sign_count)
        player = stored["player"]
        token = db.create_session(player["id"], days=session_days)
        _set_session_cookie(response, token, request)
        return {"player": player}

    @app.get("/api/auth/passkeys")
    def list_passkeys(
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return {"passkeys": db.list_passkey_credentials(player["id"])}

    @app.delete("/api/auth/passkeys/{credential_id}")
    def delete_passkey(
        credential_id: str,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if not db.delete_passkey_credential(player["id"], credential_id):
            raise HTTPException(status_code=404, detail="Passkey not found")
        return {"ok": True}

    @app.get("/api/sync")
    def get_sync(player: dict[str, Any] = Depends(require_player), db: Any = Depends(get_store)) -> dict[str, Any]:
        if _supports_kwarg(db.get_sync_snapshot, "pack_level_hashes"):
            return db.get_sync_snapshot(player["id"], pack_level_hashes=_load_pack_level_hashes())
        return db.get_sync_snapshot(player["id"])

    @app.post("/api/sync/import")
    def sync_import(
        payload: dict[str, Any],
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if _supports_kwarg(db.merge_sync_import, "pack_level_hashes"):
            return db.merge_sync_import(player["id"], payload, pack_level_hashes=_load_pack_level_hashes())
        return db.merge_sync_import(player["id"], payload)

    @app.post("/api/metrics/event")
    def post_metric_event(
        req: MetricEventReq,
        request: Request,
        player: dict[str, Any] | None = Depends(current_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        client_ip = request.client.host if request.client else "unknown"
        if not metrics_limiter.allow(client_ip):
            raise HTTPException(
                status_code=429,
                detail="Too many metric events; try again shortly",
                headers={"Retry-After": "60"},
            )
        db.bump_metric(req.event, is_guest=player is None)
        return {"ok": True}

    @app.post("/api/progress")
    def post_progress(
        req: ProgressReq,
        player: dict[str, Any] = Depends(require_player),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        extra_kw: dict[str, Any] = {}
        if _supports_kwarg(db.upsert_progress, "level_hash"):
            extra_kw["level_hash"] = req.level_hash
        if _supports_kwarg(db.upsert_progress, "solved_at"):
            extra_kw["solved_at"] = req.solved_at
        if _supports_kwarg(db.upsert_progress, "pack_level_hashes"):
            extra_kw["pack_level_hashes"] = _load_pack_level_hashes()
        achs = db.upsert_progress(
            player["id"], req.pack_id, req.level_idx, req.moves, req.strokes, req.is_perfect, **extra_kw
        )
        if hasattr(db, "bump_metric"):
            db.bump_metric("solve", is_guest=False)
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
        res = db.record_time_trial(player["id"], req.pack_id, req.score, req.duration_s)
        if hasattr(db, "bump_metric"):
            db.bump_metric("trial", is_guest=False)
        return res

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
                    "category": a.category,
                    "target": a.target,
                    "unlocked": a.code in unlocked,
                }
                for a in V1_CATALOG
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

    @app.get("/api/admin/overview")
    def admin_overview(
        _admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        live = _scan_pack_dir(static_root / "packs", "live")
        staging = _scan_pack_dir(static_root / "packs" / "staging", "staging")
        players = db.list_players(limit=500)
        with jobs_lock:
            running = sum(1 for j in jobs if j["status"] == "running")
        metrics = db.get_metrics_summary(days=14)
        return {
            "players": len(players),
            "live_packs": len(live),
            "staging_packs": len(staging),
            "running_jobs": running,
            "metrics": metrics,
        }

    @app.get("/api/admin/packs")
    def admin_packs(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        return {
            "live": _scan_pack_dir(static_root / "packs", "live"),
            "staging": _scan_pack_dir(static_root / "packs" / "staging", "staging"),
        }

    @app.post("/api/admin/packs/{pack_id}/promote")
    def admin_promote_pack(
        pack_id: str,
        _admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", pack_id) or pack_id in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid pack_id")
        staging_dir = (static_root / "packs" / "staging").resolve()
        live_dir = (static_root / "packs").resolve()
        src = None
        for ext in (".flp.gz", ".flp"):
            cand = (staging_dir / f"{pack_id}{ext}").resolve()
            if cand.parent != staging_dir:
                raise HTTPException(status_code=400, detail="Invalid pack_id path")
            if cand.is_file():
                src = cand
                break
        if src is None:
            raise HTTPException(status_code=404, detail="Staging pack not found")
        raw_file = src.read_bytes()
        sha = hashlib.sha256(raw_file).hexdigest()
        raw = gzip.decompress(raw_file) if src.name.lower().endswith(".gz") else raw_file
        dec = decode_pack(raw)
        dst = live_dir / src.name
        if dst.exists():
            raise HTTPException(status_code=409, detail="Live pack already exists; bump pack ID/version to keep saves immutable")
        shutil.move(str(src), str(dst))
        write_manifest(live_dir)
        db.upsert_pack_record(pack_id, sha, "live", len(dec["levels"]), dec["version"])
        return {"ok": True, "pack_id": pack_id, "sha256": sha[:16], "levels": len(dec["levels"])}

    @app.get("/api/admin/players")
    def admin_players(
        _admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return {"players": db.list_players(limit=200), "allow_registration": bool(state["allow_reg"])}

    @app.patch("/api/admin/config")
    def admin_patch_config(
        req: AdminConfigReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        state["allow_reg"] = bool(req.allow_registration)
        return {"ok": True, "allow_registration": bool(state["allow_reg"])}

    @app.patch("/api/admin/players/{player_id}")
    def admin_patch_player(
        player_id: int,
        req: PlayerAdminPatchReq,
        admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if player_id == admin["id"] and not req.is_admin:
            raise HTTPException(status_code=400, detail="Cannot remove your own admin privileges")
        if not db.set_player_admin(player_id, req.is_admin):
            raise HTTPException(status_code=404, detail="Player not found")
        return {"ok": True}

    @app.post("/api/admin/players/{player_id}/password")
    def admin_reset_password(
        player_id: int,
        req: PlayerPasswordReq,
        _admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if not db.reset_player_password(player_id, req.password):
            raise HTTPException(status_code=404, detail="Player not found")
        return {"ok": True}

    @app.delete("/api/admin/players/{player_id}")
    def admin_delete_player(
        player_id: int,
        admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if player_id == admin["id"]:
            raise HTTPException(status_code=400, detail="Cannot delete your own account")
        if not db.delete_player(player_id):
            raise HTTPException(status_code=404, detail="Player not found")
        return {"ok": True}

    @app.get("/api/admin/timetrials")
    def admin_trials(
        _admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        return {"runs": db.list_recent_trials(limit=50)}

    @app.delete("/api/admin/timetrials/{run_id}")
    def admin_delete_trial(
        run_id: int,
        _admin: dict[str, Any] = Depends(require_admin),
        db: Any = Depends(get_store),
    ) -> dict[str, Any]:
        if not db.delete_trial_run(run_id):
            raise HTTPException(status_code=404, detail="Run not found")
        return {"ok": True}

    @app.get("/api/admin/jobs")
    def admin_jobs(_admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        with jobs_lock:
            now = time.time()
            out = []
            for j in reversed(jobs[-20:]):
                copy = {k: v for k, v in j.items() if k != "_proc"}
                if copy["status"] == "running":
                    copy["elapsed_s"] = round(now - copy.get("_t0", now), 1)
                copy.pop("_t0", None)
                out.append(copy)
            return {"jobs": out}

    @app.delete("/api/admin/jobs/{job_id}")
    def admin_cancel_job(job_id: str, _admin: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
        with jobs_lock:
            for j in jobs:
                if j["id"] == job_id:
                    proc = j.get("_proc")
                    if proc is not None and j["status"] == "running":
                        proc.terminate()
                        j["status"] = "cancelled"
                    return {"ok": True, "status": j["status"]}
        raise HTTPException(status_code=404, detail="Job not found")

    @app.post("/api/admin/jobs/generate")
    def admin_start_gen_job(
        req: GenJobReq,
        _admin: dict[str, Any] = Depends(require_admin),
    ) -> dict[str, Any]:
        nonlocal job_seq
        if req.output_name in (".", ".."):
            raise HTTPException(status_code=400, detail="Invalid output_name")
        staging_dir = static_root / "packs" / "staging"
        staging_dir.mkdir(parents=True, exist_ok=True)
        out_jsonl = staging_dir / f"{req.output_name}.jsonl"
        out_flp = staging_dir / f"{req.output_name}.flp.gz"
        with jobs_lock:
            job_seq += 1
            job_id = f"job-{int(time.time())}-{job_seq}"
        tags = [f"{req.rows}x{req.cols}", f"c={req.colors}", f"n={req.num_levels}"]
        if req.wall_mode != "none":
            tags.append(f"walls={req.wall_mode}")
        if req.warp_mode != "none":
            tags.append(f"warps={req.warp_mode}")
        if req.link_mode != "none":
            tags.append(f"links={req.link_mode}")
        job: dict[str, Any] = {
            "id": job_id,
            "status": "running",
            "cmd": " ".join(tags),
            "target": req.num_levels,
            "found": 0,
            "elapsed_s": 0.0,
            "log": "",
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "_t0": time.time(),
            "_proc": None,
        }
        with jobs_lock:
            jobs.append(job)
            _prune_jobs(jobs)

        def append_log(chunk: str) -> None:
            with jobs_lock:
                job["log"] = (job["log"] + chunk)[-4000:]
                parsed = _parse_job_progress(chunk, job["target"])
                if parsed is not None:
                    job["found"] = parsed

        def runner() -> None:
            cache_path = Path(os.environ.get("OPENFLOW_CACHE_FILE", str(staging_dir / "cache.db")))
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                sys.executable,
                "-m",
                "openflow.cli",
                "grid",
                "--rows", str(req.rows),
                "--cols", str(req.cols),
                "--colors", req.colors,
                "-n", str(req.num_levels),
                "--min-path-len", str(req.min_path_len),
                "--uniqueness", req.uniqueness,
                "--wall-mode", req.wall_mode,
                "--warp-mode", req.warp_mode,
                "--link-mode", req.link_mode,
                "--solver", req.solver,
                "--max-seconds", str(req.max_seconds),
                "--cache-file", str(cache_path),
                "-o", str(out_jsonl),
                "--fill-all" if req.fill_all else "--no-fill-all",
                "--forbid-self-touch" if req.forbid_self_touch else "--no-forbid-self-touch",
                "--strict-unique" if req.strict_unique else "--no-strict-unique",
                "--allow-shortfall",
                "--no-debug",
            ]
            if req.max_path_len is not None:
                cmd.extend(["--max-path-len", str(req.max_path_len)])
            if req.wall_count is not None:
                cmd.extend(["--wall-count", str(req.wall_count)])
            if req.warp_count is not None:
                cmd.extend(["--warp-count", str(req.warp_count)])
            if req.link_count is not None:
                cmd.extend(["--link-count", str(req.link_count)])
            if req.seed is not None:
                cmd.extend(["--seed", str(req.seed)])
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                with jobs_lock:
                    job["_proc"] = proc
                assert proc.stdout is not None
                for line in proc.stdout:
                    append_log(line)
                rc = proc.wait(timeout=30)
                if rc == 0 and req.pack_after and out_jsonl.is_file():
                    pack_cmd = [
                        sys.executable,
                        "-m",
                        "openflow.pack",
                        str(out_jsonl),
                        str(out_flp),
                        "--title",
                        req.title or req.output_name,
                        "--sort-by-difficulty",
                        "--v2",
                    ]
                    append_log(f"\nPacking -> {out_flp.name}...\n")
                    p2 = subprocess.run(pack_cmd, capture_output=True, text=True, timeout=60)
                    append_log((p2.stdout + p2.stderr).strip() + "\n")
                    rc = p2.returncode
                with jobs_lock:
                    job["_proc"] = None
                    job["elapsed_s"] = round(time.time() - job["_t0"], 1)
                    if job["status"] != "cancelled":
                        job["status"] = "done" if rc == 0 else "failed"
                        if rc == 0:
                            job["found"] = job["target"]
            except Exception as exc:
                with jobs_lock:
                    job["_proc"] = None
                    job["elapsed_s"] = round(time.time() - job["_t0"], 1)
                    job["log"] = (job["log"] + f"\n{exc}")[-4000:]
                    if job["status"] != "cancelled":
                        job["status"] = "failed"

        threading.Thread(target=runner, daemon=True).start()
        return {"job": {k: v for k, v in job.items() if not k.startswith("_")}}

    admin_html = Path(__file__).with_name("static") / "admin.html"
    if admin_html.is_file():

        @app.get("/admin")
        def admin_page() -> FileResponse:
            return FileResponse(admin_html)

    packs_dir = static_root / "packs"
    if packs_dir.is_dir():
        app.mount("/packs", StaticFiles(directory=str(packs_dir)), name="packs")

    manifest_file = static_root / "manifest.webmanifest"
    if manifest_file.is_file():

        @app.get("/manifest.webmanifest")
        def pwa_manifest() -> FileResponse:
            return FileResponse(manifest_file, media_type="application/manifest+json")

    service_worker_file = static_root / "service-worker.js"
    if service_worker_file.is_file():

        @app.get("/service-worker.js")
        def service_worker() -> FileResponse:
            return FileResponse(
                service_worker_file,
                media_type="application/javascript",
                headers={"Cache-Control": "no-cache"},
            )

    version_file = static_root / "version.json"
    if version_file.is_file():

        @app.get("/version.json")
        def build_version() -> FileResponse:
            return FileResponse(
                version_file,
                media_type="application/json",
                headers={"Cache-Control": "no-cache"},
            )

    icons_dir = static_root / "icons"
    if icons_dir.is_dir():
        app.mount("/icons", StaticFiles(directory=str(icons_dir)), name="icons")

    fonts_dir = static_root / "fonts"
    if fonts_dir.is_dir():
        app.mount("/fonts", StaticFiles(directory=str(fonts_dir)), name="fonts")

    player_html = static_root / "flow_player.html"
    if player_html.is_file():

        @app.get("/flow_player.html")
        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(player_html)

    if norm_base_path:
        outer = FastAPI(
            title="OpenFlow Server",
            version="0.1.0",
            lifespan=lifespan,
            default_response_class=_default_json_response_class(),
            redirect_slashes=False,
        )

        @outer.get(norm_base_path, include_in_schema=False)
        def _redirect_base_path(request: Request) -> RedirectResponse:
            target = f"{norm_base_path}/"
            if request.url.query:
                target = f"{target}?{request.url.query}"
            return RedirectResponse(url=target, status_code=307)

        outer.mount(norm_base_path, app)
        return outer

    return app


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    main()
