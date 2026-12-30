"""Unified static SQLite generation cache, canonical digests, and level file I/O.

Two-layer ``WITHOUT ROWID`` schema:
- ``solve_cache``: immutable mathematical solver outcomes keyed by 16-byte
  ``BLAKE2b`` symmetry-orbit ``(board_key, puzzle_sig)`` digests. Stores both
  ``solutions_strict`` (``forbid_self_touch=True``) and ``solutions_loose``
  (``forbid_self_touch=False``, ``-1`` when untested) so runs never fragment by
  sampling ranges (color bands, wall counts, seeds, or worker counts).
- ``emitted_corpus``: cross-pack deduplication table tracking shipped canonical
  level digests and owning ``pack_id``.
- ``generator_runs``: per-preset run counter supporting deterministic seed
  rotation across consecutive batch invocations.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import os
import sqlite3
import tempfile
import time
import zlib
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openflow.geometry import (
    Coord,
    WallEdge,
    _transform_coord,
    level_dedupe_key,
    normalize_blocked,
    normalize_bridges,
    normalize_links,
    normalize_walls,
    normalize_warps,
    verify_solution_paths,
)

logger = logging.getLogger(__name__)

# Base solve outcome codes stored in (status & 0x0F).
SOLVE_UNSOLVABLE = 0
SOLVE_UNIQUE_STRICT = 1
SOLVE_UNIQUE_NST_ONLY = 2
SOLVE_UNIQUE_UNCHECKED_LOOSE = 3
SOLVE_MULTI = 4
SOLVE_UNIQUE_LOOSE_ONLY = 5

# Bitflags stored in upper bits of status.
SOLVE_FLAG_STRICT_CAPPED = 0x10
SOLVE_FLAG_LOOSE_CAPPED = 0x20
_SOLVE_FLAG_LEGACY_EMITTED = 0x40
_SOLVE_FLAG_LEGACY_NOT_MULTI = 0x80

_BATCH_QUERY_CHUNK = 256
_DEFAULT_FLUSH_BATCH = 128
_MEMO_LIMIT = 16384
_ARTIFACT_SCHEMA_VERSION = 1
_ARTIFACT_HASH_SIZE = 64


def blake2b_16(payload: bytes | str) -> bytes:
    """Return a 16-byte (128-bit) BLAKE2b digest."""
    raw = payload.encode("utf-8") if isinstance(payload, str) else payload
    return hashlib.blake2b(raw, digest_size=16).digest()


def find_repo_root(start: Path | None = None) -> Path | None:
    """Locate the repository root containing ``.git`` or ``pyproject.toml``."""
    anchor = (start or Path(__file__)).resolve()
    candidates = [anchor, *anchor.parents] if anchor.is_dir() else list(anchor.parents)
    for parent in candidates:
        if (parent / ".git").exists() or (
            (parent / "pyproject.toml").is_file() and (parent / "openflow").is_dir()
        ):
            return parent
    return None


def default_static_cache_path() -> Path:
    """Return ``<repo_root>/.cache/openflow_cache.db`` or XDG fallback."""
    root = find_repo_root()
    if root is not None:
        return root / ".cache" / "openflow_cache.db"
    xdg_data = os.environ.get("XDG_DATA_HOME", "").strip()
    base = Path(xdg_data).expanduser() if xdg_data else (Path.home() / ".local" / "share")
    return base / "openflow" / "cache.db"


def _protected_static_cache_paths() -> set[Path]:
    protected = {
        default_static_cache_path().resolve(),
        (Path.home() / ".local" / "share" / "openflow" / "cache.db").resolve(),
    }
    root = find_repo_root()
    if root is not None:
        protected.add((root / ".cache" / "openflow_cache.db").resolve())
        protected.add((root / "cache.db").resolve())
    return protected


def resolve_cache_path(explicit_path: str | Path | None = None) -> Path | str:
    """Resolve ``--cache-file`` -> ``OPENFLOW_CACHE_FILE`` -> static cache DB path.

    Bare ``"cache.db"``, ``"auto"``, ``"default"``, and ``""`` resolve to the
    deterministic static cache path instead of scattering files by CWD.
    """
    if explicit_path is not None:
        raw = str(explicit_path).strip()
        if raw == ":memory:":
            return ":memory:"
        if raw and raw.lower() not in ("auto", "default", "cache.db"):
            return Path(raw).expanduser()

    env_raw = os.environ.get("OPENFLOW_CACHE_FILE", "").strip()
    if env_raw == ":memory:":
        return ":memory:"
    if env_raw and env_raw.lower() not in ("auto", "default", "none", "null"):
        return Path(env_raw).expanduser()

    return default_static_cache_path()


def _assert_not_static_cache_in_tests(target: Path | str) -> None:
    """Raise ``RuntimeError`` if pytest/test-mode resolves to the static cache DB."""
    if target == ":memory:":
        return
    in_test = bool(os.environ.get("PYTEST_CURRENT_TEST")) or (
        os.environ.get("OPENFLOW_TEST_MODE", "").strip() == "1"
    )
    if not in_test:
        return
    resolved = Path(target).expanduser().resolve()
    if resolved in _protected_static_cache_paths():
        raise RuntimeError(
            f"Refusing to open static generation cache {resolved} under pytest/test mode. "
            "Set OPENFLOW_CACHE_FILE to a temporary path or ':memory:'."
        )


def normalize_pack_id(raw_pack_id: str | Path) -> str:
    """Normalize a pack filename or path (e.g. ``packs/foo.flp.gz``) to ``foo``."""
    name = Path(str(raw_pack_id)).name
    lower = name.lower()
    for suffix in (".flp.gz", ".flp.zstd", ".flp", ".jsonl.gz", ".json.gz", ".jsonl", ".json"):
        if lower.endswith(suffix):
            name = name[: len(name) - len(suffix)]
            break
    return name or "default"


# =============================================================================
# CANONICAL 16-BYTE BLAKE2B SYMMETRY-ORBIT DIGESTS
# =============================================================================


def grid_board_key(
    rows: int,
    cols: int,
    *,
    fill_all: bool = True,
    mode: str = "standard",
    extra: str = "",
) -> bytes:
    """16-byte BLAKE2b domain digest for a 2D grid rule family (sampling-range invariant)."""
    spec = f"grid:v1:{int(rows)}x{int(cols)}:fill={int(bool(fill_all))}:mode={mode}:{extra}"
    return blake2b_16(spec)


def _coerce_coord_pair(pair: object, cols: int) -> tuple[Coord, Coord]:
    p0, p1 = pair  # type: ignore[misc]
    c0 = (int(p0[0]), int(p0[1])) if isinstance(p0, (list, tuple)) else divmod(int(p0), cols)
    c1 = (int(p1[0]), int(p1[1])) if isinstance(p1, (list, tuple)) else divmod(int(p1), cols)
    return (c0, c1) if c0 <= c1 else (c1, c0)


def canonical_grid_puzzle_sig(
    rows: int,
    cols: int,
    endpoints: Mapping[Any, Any],
    *,
    walls: object = None,
    warps: object = None,
    links: object = None,
    blocked: object = None,
    bridges: object = None,
    directed_edges: Sequence[tuple[int, int]] | None = None,
    length_hints: Mapping[Any, int] | None = None,
    prism_nodes: Sequence[tuple[Any, int, int]] | None = None,
    mirror_axis: int | None = None,
) -> bytes:
    """16-byte BLAKE2b D4 + color-permutation canonical signature for any 2D grid puzzle."""
    norm_eps: dict[int, tuple[Coord, Coord]] = {
        int(k): _coerce_coord_pair(v, cols) for k, v in endpoints.items()
    }
    norm_walls = normalize_walls(walls, rows, cols) if walls else []
    norm_warps = normalize_warps(warps, rows, cols) if warps else []
    norm_links = normalize_links(links, rows, cols) if links else []
    norm_blocked = normalize_blocked(blocked, rows, cols) if blocked else []
    norm_bridges = normalize_bridges(rows, cols, bridges) if bridges else []
    norm_hints = {int(k): int(v) for k, v in length_hints.items()} if length_hints else {}

    prisms_by_color: dict[int, list[int]] = {}
    if prism_nodes:
        for cell_raw, ca_raw, _cb_raw in prism_nodes:
            if isinstance(cell_raw, (list, tuple)):
                ci = int(cell_raw[0]) * cols + int(cell_raw[1])
            else:
                ci = int(cell_raw)
            prisms_by_color.setdefault(int(ca_raw), []).append(ci)

    norm_dir: list[tuple[int, int]] = []
    if directed_edges:
        for u, v in directed_edges:
            norm_dir.append((int(u), int(v)))

    if mirror_axis in (1, 2):
        transforms: Iterable[int] = (0, 2, 4, 5)
    elif rows == cols:
        transforms = range(8)
    else:
        transforms = (0, 2, 4, 5)

    def _tx_edges(edges_in: list[WallEdge], tf: int) -> tuple[tuple[int, int], ...]:
        if not edges_in:
            return ()
        out: list[tuple[int, int]] = []
        for u, v in edges_in:
            a = _transform_coord(u // cols, u % cols, rows, cols, tf)
            b = _transform_coord(v // cols, v % cols, rows, cols, tf)
            ua = a[0] * cols + a[1]
            ub = b[0] * cols + b[1]
            out.append((ua, ub) if ua < ub else (ub, ua))
        out.sort()
        return tuple(out)

    def _tx_cells(cells_in: list[int], tf: int) -> tuple[int, ...]:
        if not cells_in:
            return ()
        out = [
            a[0] * cols + a[1]
            for ci in cells_in
            for a in (_transform_coord(ci // cols, ci % cols, rows, cols, tf),)
        ]
        out.sort()
        return tuple(out)

    best_obj: tuple[object, ...] | None = None
    for t in transforms:
        ep_items: list[tuple[object, ...]] = []
        for cid, (s, e) in norm_eps.items():
            ts = _transform_coord(s[0], s[1], rows, cols, t)
            te = _transform_coord(e[0], e[1], rows, cols, t)
            p_pair = (ts, te) if ts <= te else (te, ts)
            hint_val = norm_hints.get(cid, 0)
            p_cells = prisms_by_color.get(cid)
            if p_cells:
                tp = tuple(
                    sorted(
                        _transform_coord(ci // cols, ci % cols, rows, cols, t) for ci in p_cells
                    )
                )
                ep_items.append((p_pair, hint_val, tp))
            elif hint_val:
                ep_items.append((p_pair, hint_val))
            else:
                ep_items.append((p_pair,))
        ep_items.sort()

        tx_dir: tuple[tuple[int, int], ...] = ()
        if norm_dir:
            d_list: list[tuple[int, int]] = []
            for u, v in norm_dir:
                a = _transform_coord(u // cols, u % cols, rows, cols, t)
                b = _transform_coord(v // cols, v % cols, rows, cols, t)
                d_list.append((a[0] * cols + a[1], b[0] * cols + b[1]))
            d_list.sort()
            tx_dir = tuple(d_list)

        cand: tuple[object, ...] = (
            tuple(ep_items),
            _tx_edges(norm_walls, t),
            _tx_edges(norm_warps, t),
            _tx_edges(norm_links, t),
            _tx_cells(norm_blocked, t),
            _tx_cells(norm_bridges, t),
            tx_dir,
            int(mirror_axis or 0),
        )
        if best_obj is None or cand < best_obj:
            best_obj = cand

    assert best_obj is not None
    return blake2b_16(repr(best_obj))


def graph_board_key(
    shape_name: str,
    num_cells: int,
    edges: Sequence[Sequence[int] | tuple[int, int]],
    *,
    fill_all: bool = True,
    mode: str = "graph",
    required_edges: Sequence[int] | None = None,
    bridges: Sequence[Any] | None = None,
) -> bytes:
    """16-byte BLAKE2b topology digest for an arbitrary graph/3D/knot/voxel board."""
    norm_edges = sorted((min(int(u), int(v)), max(int(u), int(v))) for u, v in edges)
    req = tuple(sorted(int(i) for i in required_edges)) if required_edges else ()
    br = tuple(tuple(int(x) for x in item[:5]) for item in bridges) if bridges else ()
    payload = repr((shape_name, int(num_cells), int(bool(fill_all)), mode, norm_edges, req, br))
    return blake2b_16(payload)


def canonical_graph_puzzle_sig(
    num_cells: int,
    endpoints: Mapping[Any, Any],
    *,
    symmetry_key: object | None = None,
) -> bytes:
    """16-byte BLAKE2b canonical puzzle signature for a graph/3D/voxel board."""
    if symmetry_key is not None:
        return blake2b_16(repr((int(num_cells), symmetry_key)))
    pairs = sorted(
        (min(int(pair[0]), int(pair[1])), max(int(pair[0]), int(pair[1])))
        for pair in endpoints.values()
    )
    return blake2b_16(repr((int(num_cells), pairs)))


def _extract_grid_endpoints(puzzle: Sequence[Sequence[int]]) -> dict[int, tuple[Coord, Coord]]:
    by_c: dict[int, list[Coord]] = {}
    for r, row in enumerate(puzzle):
        for c, val in enumerate(row):
            v = int(val)
            if v >= 0:
                by_c.setdefault(v, []).append((r, c))
    return {cid: (pts[0], pts[-1]) for cid, pts in by_c.items() if len(pts) >= 2}


def canonical_corpus_dedupe_key(lvl: Mapping[str, Any]) -> str:
    """Return a uniform 32-char BLAKE2b-128 hex key for ``emitted_corpus``.

    Produces the exact same digest for both in-memory generator level dicts and
    decoded FLPK v1/v2 ``_decode_pack_to_dicts`` records.
    """
    fill_all = bool(lvl.get("fill_all", True))
    nst = bool(lvl.get("forbid_self_touch", True))

    # 1. Graph / topology levels (in-memory or decoded FLPK v2 topology).
    is_topo = lvl.get("board_kind") == "topology" or "edges" in lvl or "polygons" in lvl
    if is_topo:
        raw_edges = lvl.get("edges") or []
        norm_edges = sorted((min(int(u), int(v)), max(int(u), int(v))) for u, v in raw_edges)
        if "puzzle" in lvl and isinstance(lvl["puzzle"], list):
            puz0 = lvl["puzzle"][0] if lvl["puzzle"] else []
            n_cells = len(puz0)
            by_c: dict[int, list[int]] = {}
            for idx, val in enumerate(puz0):
                v = int(val)
                if v >= 0:
                    by_c.setdefault(v, []).append(idx)
            pairs = sorted((min(pts[0], pts[-1]), max(pts[0], pts[-1])) for pts in by_c.values() if len(pts) >= 2)
        else:
            centers = lvl.get("centers") or lvl.get("polygons") or []
            n_cells = len(centers)
            eps_raw = lvl.get("endpoints") or {}
            pairs = sorted(
                (min(int(v[0]), int(v[1])), max(int(v[0]), int(v[1])))
                for v in eps_raw.values()
            )
        gb_raw = lvl.get("graph_bridges") or []
        gb_geo = sorted(tuple(int(x) for x in item[:5]) for item in gb_raw)
        payload = repr(("topo", int(fill_all), int(nst), n_cells, norm_edges, gb_geo, pairs))
        return blake2b_16(payload).hex()

    rows = int(lvl["rows"])
    cols = int(lvl["cols"])

    # 2. 3D Voxel levels (stacked layers * height x width).
    layers = int(lvl.get("layer_count") or lvl.get("layers") or 0)
    if layers >= 2 and rows % layers == 0:
        from openflow.mode_voxel import canon_voxel_puzzle

        height = rows // layers
        width = cols
        puzzle = lvl["puzzle"]
        by_flat: dict[int, list[int]] = {}
        for r in range(rows):
            for c in range(cols):
                v = int(puzzle[r][c])
                if v >= 0:
                    by_flat.setdefault(v, []).append(r * cols + c)
        eps_flat = {cid: (pts[0], pts[-1]) for cid, pts in by_flat.items() if len(pts) >= 2}
        vkey = canon_voxel_puzzle(eps_flat, layers, height, width)
        return blake2b_16(repr(("voxel", int(fill_all), int(nst), layers, height, width, vkey))).hex()

    # 3. Plain classic grids (walls / warps / links only): hash level_dedupe_key
    # so existing level_dedupe_key semantics (puzzle + first solution orbit) stay aligned,
    # while puzzles with blocked/bridges/mode constraints use full D4 constraint sigs.
    has_special = any(
        bool(lvl.get(k))
        for k in (
            "blocked",
            "bridges",
            "directed_edges",
            "length_hints",
            "prism_nodes",
            "mirror_axis",
            "mode",
            "extra_tlvs",
        )
    )
    if not has_special and "puzzle" in lvl:
        return blake2b_16(level_dedupe_key(dict(lvl))).hex()

    puzzle = lvl["puzzle"]
    eps = _extract_grid_endpoints(puzzle)
    dir_raw = lvl.get("directed_edges")
    dir_norm: list[tuple[int, int]] | None = None
    if dir_raw:
        from openflow.mode_directed import normalize_directed_edges

        dir_norm = normalize_directed_edges(dir_raw, rows, cols)

    sig = canonical_grid_puzzle_sig(
        rows,
        cols,
        eps,
        walls=lvl.get("walls") or lvl.get("edge_walls"),
        warps=lvl.get("warps"),
        links=lvl.get("links"),
        blocked=lvl.get("blocked"),
        bridges=lvl.get("bridges"),
        directed_edges=dir_norm,
        length_hints=lvl.get("length_hints"),
        prism_nodes=lvl.get("prism_nodes"),
        mirror_axis=lvl.get("mirror_axis"),
    )
    mode_tag = str(lvl.get("mode") or "")
    return blake2b_16(
        b"grid-ext:"
        + f"{rows}x{cols}:f{int(fill_all)}n{int(nst)}:m={mode_tag}:".encode()
        + sig
    ).hex()


# =============================================================================
# SOLVE RECORD & DECISION ENGINE
# =============================================================================


@dataclass(frozen=True, slots=True)
class SolveRecord:
    """Immutable mathematical solve result for ``(board_key, puzzle_sig)``."""

    status: int
    solutions_strict: int
    solutions_loose: int
    max_nodes: int
    fun_score_x100: int = 0

    @property
    def strict_capped(self) -> bool:
        return bool(self.status & SOLVE_FLAG_STRICT_CAPPED)

    @property
    def loose_capped(self) -> bool:
        return bool(self.status & SOLVE_FLAG_LOOSE_CAPPED)


def encode_solve_status(
    *,
    solutions_strict: int,
    solutions_loose: int = -1,
    strict_capped: bool = False,
    loose_capped: bool = False,
) -> int:
    """Compute integer ``status`` code + capped bitflags from strict/loose counts."""
    flags = 0
    if strict_capped:
        flags |= SOLVE_FLAG_STRICT_CAPPED
    if loose_capped:
        flags |= SOLVE_FLAG_LOOSE_CAPPED

    if solutions_strict == 0 or (solutions_strict < 0 and solutions_loose == 0):
        base = SOLVE_UNSOLVABLE
    elif solutions_strict >= 2 or (solutions_strict < 0 and solutions_loose >= 2):
        base = SOLVE_MULTI
    elif solutions_strict == 1:
        if solutions_loose == 1:
            base = SOLVE_UNIQUE_STRICT
        elif solutions_loose >= 2:
            base = SOLVE_UNIQUE_NST_ONLY
        elif solutions_loose == 0:
            base = SOLVE_UNSOLVABLE
        else:
            base = SOLVE_UNIQUE_UNCHECKED_LOOSE
    elif solutions_loose == 1:
        base = SOLVE_UNIQUE_LOOSE_ONLY
    else:
        base = SOLVE_UNSOLVABLE
    return base | flags


def merge_solve_records(existing: SolveRecord | None, incoming: SolveRecord) -> SolveRecord:
    """Merge two ``SolveRecord`` observations without losing strict or loose facts."""
    if existing is None:
        return incoming

    if incoming.solutions_strict >= 0:
        s_strict = incoming.solutions_strict
        c_strict = incoming.strict_capped
        if (
            existing.solutions_strict >= 0
            and incoming.strict_capped
            and not existing.strict_capped
        ):
            s_strict = existing.solutions_strict
            c_strict = False
    else:
        s_strict = existing.solutions_strict
        c_strict = existing.strict_capped

    if incoming.solutions_loose >= 0:
        s_loose = incoming.solutions_loose
        c_loose = incoming.loose_capped
        if (
            existing.solutions_loose >= 0
            and incoming.loose_capped
            and not existing.loose_capped
        ):
            s_loose = existing.solutions_loose
            c_loose = False
    else:
        s_loose = existing.solutions_loose
        c_loose = existing.loose_capped

    status = encode_solve_status(
        solutions_strict=s_strict,
        solutions_loose=s_loose,
        strict_capped=c_strict,
        loose_capped=c_loose,
    )
    return SolveRecord(
        status=status,
        solutions_strict=s_strict,
        solutions_loose=s_loose,
        max_nodes=max(existing.max_nodes, incoming.max_nodes),
        fun_score_x100=incoming.fun_score_x100 or existing.fun_score_x100,
    )


def evaluate_cached_solve(
    rec: SolveRecord,
    *,
    uniqueness: str = "unique",
    forbid_self_touch: bool = True,
    strict_unique: bool = True,
    max_solver_nodes: int = 0,
) -> tuple[str, str]:
    """Classify a cached ``SolveRecord`` as ``('skip' | 'eligible' | 'retry', reason)``."""
    uniq = uniqueness.lower()
    strict_capped = rec.strict_capped
    loose_capped = rec.loose_capped

    if forbid_self_touch:
        if rec.solutions_strict < 0:
            if rec.solutions_loose == 0 and not loose_capped:
                return "skip", "cached_unsolvable"
            return "retry", "retry_strict_untested"
        if rec.solutions_strict == 0:
            if strict_capped and max_solver_nodes > rec.max_nodes:
                return "retry", "retry_higher_node_budget"
            return "skip", "cached_unsolvable"
        if uniq == "unique":
            if rec.solutions_strict >= 2:
                return "skip", "cached_non_unique"
            if strict_capped:
                if max_solver_nodes > rec.max_nodes:
                    return "retry", "retry_higher_node_budget"
                return "skip", "cached_strict_capped"
            if not strict_unique:
                return "eligible", "cached_unique"
            if rec.solutions_loose < 0:
                return "retry", "retry_loose_untested"
            if rec.solutions_loose >= 2:
                return "skip", "cached_loose_non_unique"
            if loose_capped:
                if max_solver_nodes > rec.max_nodes:
                    return "retry", "retry_higher_node_budget"
                return "skip", "cached_loose_capped"
            if rec.solutions_loose == 1:
                return "eligible", "cached_unique_strict"
            return "retry", "retry_loose_untested"
        if uniq == "multi":
            if rec.solutions_strict >= 2:
                return "eligible", "cached_multi"
            if strict_capped and max_solver_nodes > rec.max_nodes:
                return "retry", "retry_higher_node_budget"
            return "skip", "cached_not_multi"
        return "eligible", "cached_solvable"

    # forbid_self_touch == False
    if rec.solutions_loose < 0:
        if uniq == "multi" and rec.solutions_strict >= 2:
            return "eligible", "cached_multi"
        if uniq == "any" and rec.solutions_strict >= 1:
            return "eligible", "cached_solvable"
        return "retry", "retry_loose_untested"
    if rec.solutions_loose == 0:
        if loose_capped and max_solver_nodes > rec.max_nodes:
            return "retry", "retry_higher_node_budget"
        return "skip", "cached_unsolvable"
    if uniq == "unique":
        if rec.solutions_loose >= 2:
            return "skip", "cached_non_unique"
        if loose_capped:
            if max_solver_nodes > rec.max_nodes:
                return "retry", "retry_higher_node_budget"
            return "skip", "cached_loose_capped"
        return "eligible", "cached_unique_loose"
    if uniq == "multi":
        if rec.solutions_loose >= 2:
            return "eligible", "cached_multi"
        if loose_capped and max_solver_nodes > rec.max_nodes:
            return "retry", "retry_higher_node_budget"
        return "skip", "cached_not_multi"
    return "eligible", "cached_solvable"


# =============================================================================
# UNIFIED TWO-LAYER STATIC SQLITE CACHE DB & UNIVERSAL SESSION
# =============================================================================


class StaticCacheDB:
    """SQLite generation cache with batched solve lookups and artifact metadata."""

    def __init__(
        self,
        db_path: str | Path | None = None,
        *,
        artifact_dir: str | Path | None = None,
    ) -> None:
        resolved = resolve_cache_path(db_path)
        _assert_not_static_cache_in_tests(resolved)
        self.is_memory = resolved == ":memory:"
        if self.is_memory:
            self.path = Path(":memory:")
            connect_target = ":memory:"
            self.artifact_dir = Path(artifact_dir).expanduser().resolve() if artifact_dir else None
        else:
            p = Path(resolved)
            p.parent.mkdir(parents=True, exist_ok=True)
            self.path = p
            connect_target = str(p)
            self.artifact_dir = (
                Path(artifact_dir).expanduser().resolve()
                if artifact_dir is not None
                else p.with_suffix("").with_name(f"{p.stem}_artifacts").resolve()
            )

        self.conn = sqlite3.connect(connect_target, timeout=30.0)
        self._configure_pragmas()
        self._init_schema()

    def _configure_pragmas(self) -> None:
        self.conn.execute("PRAGMA busy_timeout=30000;")
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA temp_store=MEMORY;")
        self.conn.execute("PRAGMA cache_size=-65536;")
        self.conn.execute("PRAGMA mmap_size=268435456;")
        self.conn.execute("PRAGMA journal_size_limit=67108864;")

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS solve_cache (
                board_key BLOB NOT NULL,
                puzzle_sig BLOB NOT NULL,
                status INT NOT NULL,
                solutions_strict INT NOT NULL,
                solutions_loose INT NOT NULL,
                max_nodes INT NOT NULL,
                fun_score_x100 INT NOT NULL,
                PRIMARY KEY (board_key, puzzle_sig)
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS emitted_corpus (
                dedupe_key TEXT PRIMARY KEY,
                pack_id TEXT NOT NULL,
                added_at INT NOT NULL
            ) WITHOUT ROWID;

            CREATE INDEX IF NOT EXISTS idx_emitted_corpus_pack_id
                ON emitted_corpus (pack_id);

            CREATE TABLE IF NOT EXISTS generator_runs (
                preset_key TEXT PRIMARY KEY,
                run_count INT NOT NULL DEFAULT 0
            ) WITHOUT ROWID;

            CREATE TABLE IF NOT EXISTS artifacts (
                artifact_hash TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                schema_version INT NOT NULL,
                generator_version TEXT NOT NULL,
                payload_path TEXT NOT NULL,
                payload_bytes INT NOT NULL,
                raw_bytes INT NOT NULL,
                rows INT NOT NULL,
                cols INT NOT NULL,
                mode TEXT NOT NULL,
                topology_key BLOB NOT NULL,
                rules_key BLOB NOT NULL,
                validation_status TEXT NOT NULL,
                proof_status TEXT NOT NULL,
                quality_json TEXT NOT NULL,
                created_at INT NOT NULL,
                last_used_at INT NOT NULL,
                use_count INT NOT NULL DEFAULT 0
            ) WITHOUT ROWID;

            CREATE INDEX IF NOT EXISTS idx_artifacts_compatibility
                ON artifacts (mode, rows, cols, topology_key, rules_key, validation_status);

            CREATE TABLE IF NOT EXISTS artifact_sources (
                artifact_hash TEXT NOT NULL,
                source_id TEXT NOT NULL,
                added_at INT NOT NULL,
                PRIMARY KEY (artifact_hash, source_id),
                FOREIGN KEY (artifact_hash) REFERENCES artifacts (artifact_hash) ON DELETE CASCADE
            ) WITHOUT ROWID;

            CREATE INDEX IF NOT EXISTS idx_artifact_sources_source_id
                ON artifact_sources (source_id);
            """
        )
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.conn.commit()

    @staticmethod
    def _artifact_metadata(level: Mapping[str, Any]) -> dict[str, Any]:
        rows = int(level["rows"])
        cols = int(level["cols"])
        if rows < 1 or cols < 1:
            raise ValueError("Artifact dimensions must be positive")

        payload_keys = {"puzzle", "solutions", "metrics", "level", "title", "sig", "attempt", "seed"}
        rule_data = {
            str(key): value
            for key, value in level.items()
            if key not in payload_keys and key not in {"rows", "cols", "mode"}
        }
        topology_fields = (
            "board_kind",
            "edges",
            "polygons",
            "blocked",
            "walls",
            "edge_walls",
            "warps",
            "links",
            "bridges",
        )
        topology_data = {
            key: level[key]
            for key in topology_fields
            if key in level
        }
        mode = str(level.get("mode") or "standard")
        return {
            "rows": rows,
            "cols": cols,
            "mode": mode,
            "topology_key": blake2b_16(
                json.dumps(
                    {"rows": rows, "cols": cols, **topology_data},
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                    allow_nan=False,
                )
            ),
            "rules_key": blake2b_16(
                json.dumps(
                    rule_data,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                    allow_nan=False,
                )
            ),
        }

    @classmethod
    def artifact_compatibility_keys(
        cls, level: Mapping[str, Any]
    ) -> tuple[int, int, str, bytes, bytes]:
        """Return dimensions, mode, topology key, and rule key for seed lookup."""
        metadata = cls._artifact_metadata(level)
        return (
            metadata["rows"],
            metadata["cols"],
            metadata["mode"],
            metadata["topology_key"],
            metadata["rules_key"],
        )

    @staticmethod
    def _validate_artifact_witness(level: Mapping[str, Any]) -> str:
        solutions = level.get("solutions")
        if not isinstance(solutions, list) or not solutions:
            raise ValueError("Artifact must include at least one solution witness")
        puzzle = level.get("puzzle")
        solution = solutions[0]
        if not isinstance(puzzle, list) or not isinstance(solution, list):
            raise ValueError("Artifact puzzle and solution witness must be grids")

        mode = str(level.get("mode") or "standard")
        supported_grid_fields = {
            "rows",
            "cols",
            "num_colors",
            "fill_all",
            "forbid_self_touch",
            "puzzle",
            "solutions",
            "metrics",
            "level",
            "title",
            "sig",
            "attempt",
            "seed",
            "mode",
            "walls",
            "warps",
            "links",
            "blocked",
        }
        if (
            level.get("board_kind") == "topology"
            or "edges" in level
            or level.get("bridges")
            or mode not in ("", "standard", "grid")
            or set(level) - supported_grid_fields
        ):
            return "unverified"

        rows, cols = int(level["rows"]), int(level["cols"])
        ok, reason = verify_solution_paths(
            solution,
            puzzle,
            rows,
            cols,
            bool(level.get("fill_all", True)),
            bool(level.get("forbid_self_touch", True)),
            walls=level.get("walls"),
            warps=level.get("warps"),
            links=level.get("links"),
            blocked=level.get("blocked"),
        )
        if not ok:
            raise ValueError(f"Invalid artifact solution witness: {reason}")
        return "verified"

    def _artifact_file(self, payload_path: str) -> Path:
        if self.artifact_dir is None:
            raise RuntimeError(
                "Artifact storage requires a persistent cache database or an explicit artifact_dir"
            )
        relative = Path(payload_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise RuntimeError("Invalid artifact payload path in cache metadata")
        root = self.artifact_dir.resolve()
        target = (root / relative).resolve()
        if root not in target.parents:
            raise RuntimeError("Artifact payload path escapes the configured artifact directory")
        return target

    def add_artifact(
        self,
        level: Mapping[str, Any],
        *,
        source_id: str = "manual",
        kind: str = "puzzle",
        generator_version: str = "unknown",
        quality: Mapping[str, Any] | None = None,
        proof_status: str = "unknown",
        commit: bool = True,
    ) -> str:
        """Store a puzzle candidate as a compressed content-addressed JSON artifact.

        ``proof_status`` is provenance supplied by the caller; a stored witness is
        not itself evidence of uniqueness or a complete solution count.
        """
        if kind != "puzzle":
            raise ValueError("Only complete puzzle artifacts are supported currently")
        if not proof_status:
            raise ValueError("proof_status must be a non-empty label")
        metadata = self._artifact_metadata(level)
        validation_status = self._validate_artifact_witness(level)
        raw = json.dumps(
            dict(level),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("utf-8")
        artifact_hash = hashlib.sha256(raw).hexdigest()
        compressed = gzip.compress(raw, mtime=0)
        payload_path = f"sha256/{artifact_hash[:2]}/{artifact_hash}.json.gz"
        target = self._artifact_file(payload_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        existing_valid = False
        if target.is_file():
            try:
                existing_valid = (
                    hashlib.sha256(gzip.decompress(target.read_bytes())).hexdigest() == artifact_hash
                )
            except (OSError, EOFError, zlib.error):
                existing_valid = False
        if not existing_valid:
            fd, temp_name = tempfile.mkstemp(prefix=f".{artifact_hash}.", dir=target.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(compressed)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, target)
            finally:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)

        now = int(time.time())
        quality_json = json.dumps(
            dict(quality or {}),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        self.conn.execute(
            """
            INSERT INTO artifacts (
                artifact_hash, kind, schema_version, payload_path, payload_bytes, raw_bytes,
                generator_version, rows, cols, mode, topology_key, rules_key, validation_status,
                proof_status, quality_json, created_at, last_used_at, use_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            ON CONFLICT(artifact_hash) DO UPDATE SET
                last_used_at = artifacts.last_used_at
            """,
            (
                artifact_hash,
                kind,
                _ARTIFACT_SCHEMA_VERSION,
                payload_path,
                len(compressed),
                len(raw),
                str(generator_version),
                metadata["rows"],
                metadata["cols"],
                metadata["mode"],
                sqlite3.Binary(metadata["topology_key"]),
                sqlite3.Binary(metadata["rules_key"]),
                validation_status,
                proof_status,
                quality_json,
                now,
                now,
            ),
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO artifact_sources (artifact_hash, source_id, added_at) VALUES (?, ?, ?)",
            (artifact_hash, str(source_id), now),
        )
        if commit:
            self.conn.commit()
        return artifact_hash

    def get_artifact(self, artifact_hash: str) -> dict[str, Any] | None:
        """Load and hash-verify an artifact payload, updating its reuse metadata."""
        if (
            len(artifact_hash) != _ARTIFACT_HASH_SIZE
            or any(ch not in "0123456789abcdef" for ch in artifact_hash)
        ):
            raise ValueError("artifact_hash must be a lowercase SHA-256 hex digest")
        row = self.conn.execute(
            "SELECT payload_path FROM artifacts WHERE artifact_hash = ?",
            (artifact_hash,),
        ).fetchone()
        if row is None:
            return None
        path = self._artifact_file(str(row[0]))
        try:
            raw = gzip.decompress(path.read_bytes())
        except (OSError, EOFError, zlib.error) as exc:
            raise RuntimeError(f"Unable to read cached artifact {artifact_hash}: {exc}") from exc
        if hashlib.sha256(raw).hexdigest() != artifact_hash:
            raise RuntimeError(f"Cached artifact {artifact_hash} failed its content hash check")
        try:
            level = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Cached artifact {artifact_hash} contains invalid JSON") from exc
        if not isinstance(level, dict):
            raise RuntimeError(f"Cached artifact {artifact_hash} is not a level object")
        self.conn.execute(
            "UPDATE artifacts SET last_used_at = ?, use_count = use_count + 1 WHERE artifact_hash = ?",
            (int(time.time()), artifact_hash),
        )
        self.conn.commit()
        return level

    def find_artifacts(
        self,
        *,
        mode: str | None = None,
        rows: int | None = None,
        cols: int | None = None,
        topology_key: bytes | None = None,
        rules_key: bytes | None = None,
        smaller_than: tuple[int, int] | None = None,
        verified_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Find compatible artifact metadata without loading payloads."""
        if limit < 1:
            raise ValueError("limit must be >= 1")
        if smaller_than is not None:
            target_rows, target_cols = smaller_than
            if target_rows < 1 or target_cols < 1:
                raise ValueError("smaller_than dimensions must be positive")
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("mode", mode),
            ("rows", rows),
            ("cols", cols),
            ("topology_key", topology_key),
            ("rules_key", rules_key),
        ):
            if value is not None:
                clauses.append(f"{column} = ?")
                if column.endswith("_key"):
                    if not isinstance(value, bytes):
                        raise TypeError(f"{column} must be bytes")
                    params.append(sqlite3.Binary(value))
                else:
                    params.append(value)
        if smaller_than is not None:
            clauses.append("(rows <= ? AND cols <= ? AND (rows < ? OR cols < ?))")
            params.extend((target_rows, target_cols, target_rows, target_cols))
        if verified_only:
            clauses.append("validation_status = 'verified'")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows_out = self.conn.execute(
            f"""
            SELECT artifact_hash, kind, generator_version, rows, cols, mode, topology_key, rules_key,
                   validation_status, proof_status, quality_json, payload_bytes,
                   created_at, last_used_at, use_count
            FROM artifacts
            {where_sql}
            ORDER BY use_count DESC, created_at DESC
            LIMIT ?
            """,
            (*params, int(limit)),
        )
        return [
            {
                "artifact_hash": str(row[0]),
                "kind": str(row[1]),
                "generator_version": str(row[2]),
                "rows": int(row[3]),
                "cols": int(row[4]),
                "mode": str(row[5]),
                "topology_key": bytes(row[6]).hex(),
                "rules_key": bytes(row[7]).hex(),
                "validation_status": str(row[8]),
                "proof_status": str(row[9]),
                "quality": json.loads(str(row[10])),
                "payload_bytes": int(row[11]),
                "created_at": int(row[12]),
                "last_used_at": int(row[13]),
                "use_count": int(row[14]),
            }
            for row in rows_out
        ]

    def seed_artifacts_from_packs(
        self,
        packs_dir: str | Path = "packs",
        *,
        replace: bool = False,
    ) -> dict[str, int]:
        """Import pack levels with solution witnesses into the artifact catalog."""
        from openflow.pack import _decode_pack_to_dicts, decode_pack

        pdir = Path(packs_dir)
        if not pdir.is_dir():
            raise FileNotFoundError(f"Packs directory not found: {pdir.resolve()}")
        pack_files = sorted(
            path
            for path in pdir.iterdir()
            if path.is_file() and (path.name.endswith(".flp.gz") or path.name.endswith(".flp"))
        )
        imported: dict[str, int] = {}
        from openflow.pack import compute_fun_score

        for pack_file in pack_files:
            pack_id = normalize_pack_id(pack_file.name)
            raw_pack = gzip.decompress(pack_file.read_bytes()) if pack_file.name.endswith(".gz") else pack_file.read_bytes()
            levels = _decode_pack_to_dicts(decode_pack(raw_pack))
            if replace:
                self.remove_artifacts(source_id=pack_id)
            count = 0
            for level in levels:
                quality: dict[str, Any] = {}
                metrics = level.get("metrics")
                if isinstance(metrics, Mapping):
                    quality.update(metrics)
                try:
                    quality.setdefault("fun_score", compute_fun_score(level))
                    self.add_artifact(level, source_id=pack_id, quality=quality, commit=False)
                except ValueError as exc:
                    logger.warning("Skipping invalid artifact in %s: %s", pack_file.name, exc)
                    continue
                count += 1
            self.conn.commit()
            imported[pack_id] = count
        return imported

    def remove_artifacts(
        self,
        *,
        source_id: str | None = None,
        artifact_hash: str | None = None,
    ) -> int:
        """Remove artifact catalog rows (and unreferenced payloads) by source or hash."""
        if (source_id is None) == (artifact_hash is None):
            raise ValueError("Specify exactly one of source_id or artifact_hash")
        if artifact_hash is not None and (
            len(artifact_hash) != _ARTIFACT_HASH_SIZE
            or any(ch not in "0123456789abcdef" for ch in artifact_hash)
        ):
            raise ValueError("artifact_hash must be a lowercase SHA-256 hex digest")
        if source_id is not None:
            hashes = [
                str(row[0])
                for row in self.conn.execute(
                    "SELECT artifact_hash FROM artifact_sources WHERE source_id = ?",
                    (source_id,),
                )
            ]
            self.conn.execute("DELETE FROM artifact_sources WHERE source_id = ?", (source_id,))
            for digest in hashes:
                remaining = self.conn.execute(
                    "SELECT 1 FROM artifact_sources WHERE artifact_hash = ? LIMIT 1", (digest,)
                ).fetchone()
                if remaining is None:
                    self.conn.execute("DELETE FROM artifacts WHERE artifact_hash = ?", (digest,))
        else:
            hashes = [str(artifact_hash)]
            self.conn.execute("DELETE FROM artifact_sources WHERE artifact_hash = ?", (artifact_hash,))
            self.conn.execute("DELETE FROM artifacts WHERE artifact_hash = ?", (artifact_hash,))
        self.conn.commit()
        removed = 0
        for digest in hashes:
            if self.conn.execute(
                "SELECT 1 FROM artifacts WHERE artifact_hash = ?", (digest,)
            ).fetchone() is not None:
                continue
            payload_path = f"sha256/{digest[:2]}/{digest}.json.gz"
            try:
                self._artifact_file(payload_path).unlink()
            except FileNotFoundError:
                pass
            removed += 1
        return removed

    def get_and_bump_run_count(self, preset_key: str) -> int:
        row = self.conn.execute(
            "SELECT run_count FROM generator_runs WHERE preset_key = ?",
            (preset_key,),
        ).fetchone()
        prev = int(row[0]) if row else 0
        self.conn.execute(
            """
            INSERT INTO generator_runs (preset_key, run_count)
            VALUES (?, ?)
            ON CONFLICT(preset_key) DO UPDATE SET run_count = excluded.run_count
            """,
            (preset_key, prev + 1),
        )
        self.conn.commit()
        return prev

    def get_solve(self, board_key: bytes, puzzle_sig: bytes) -> SolveRecord | None:
        row = self.conn.execute(
            """
            SELECT status, solutions_strict, solutions_loose, max_nodes, fun_score_x100
            FROM solve_cache
            WHERE board_key = ? AND puzzle_sig = ?
            """,
            (sqlite3.Binary(board_key), sqlite3.Binary(puzzle_sig)),
        ).fetchone()
        if row is None:
            return None
        return SolveRecord(int(row[0]), int(row[1]), int(row[2]), int(row[3]), int(row[4]))

    def get_solve_batch(
        self,
        board_key: bytes,
        puzzle_sigs: Sequence[bytes],
    ) -> dict[bytes, SolveRecord]:
        if not puzzle_sigs:
            return {}
        unique_sigs = list(dict.fromkeys(puzzle_sigs))
        out: dict[bytes, SolveRecord] = {}
        bk_param = sqlite3.Binary(board_key)
        for i in range(0, len(unique_sigs), _BATCH_QUERY_CHUNK):
            chunk = unique_sigs[i : i + _BATCH_QUERY_CHUNK]
            placeholders = ",".join("?" for _ in chunk)
            params: list[Any] = [bk_param, *(sqlite3.Binary(s) for s in chunk)]
            rows = self.conn.execute(
                f"""
                SELECT puzzle_sig, status, solutions_strict, solutions_loose, max_nodes, fun_score_x100
                FROM solve_cache
                WHERE board_key = ? AND puzzle_sig IN ({placeholders})
                """,
                params,
            )
            for psig, st, s_strict, s_loose, mnodes, fscore in rows:
                out[bytes(psig)] = SolveRecord(
                    int(st), int(s_strict), int(s_loose), int(mnodes), int(fscore)
                )
        return out

    def upsert_solve_batch(
        self,
        rows: Sequence[tuple[bytes, bytes, SolveRecord]],
        *,
        commit: bool = False,
    ) -> None:
        if not rows:
            return
        by_pk: dict[tuple[bytes, bytes], SolveRecord] = {}
        for bk, psig, rec in rows:
            pk = (bk, psig)
            by_pk[pk] = merge_solve_records(by_pk.get(pk), rec)

        by_board: dict[bytes, list[bytes]] = {}
        for bk, psig in by_pk:
            by_board.setdefault(bk, []).append(psig)
        existing_map: dict[tuple[bytes, bytes], SolveRecord] = {}
        for bk, sigs in by_board.items():
            for psig, old_rec in self.get_solve_batch(bk, sigs).items():
                existing_map[(bk, psig)] = old_rec

        params: list[tuple[Any, ...]] = []
        for pk, rec in by_pk.items():
            merged = merge_solve_records(existing_map.get(pk), rec)
            params.append(
                (
                    sqlite3.Binary(pk[0]),
                    sqlite3.Binary(pk[1]),
                    int(merged.status),
                    int(merged.solutions_strict),
                    int(merged.solutions_loose),
                    int(merged.max_nodes),
                    int(merged.fun_score_x100),
                )
            )

        self.conn.executemany(
            """
            INSERT INTO solve_cache (
                board_key, puzzle_sig, status, solutions_strict, solutions_loose, max_nodes, fun_score_x100
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(board_key, puzzle_sig) DO UPDATE SET
                status = excluded.status,
                solutions_strict = excluded.solutions_strict,
                solutions_loose = excluded.solutions_loose,
                max_nodes = excluded.max_nodes,
                fun_score_x100 = excluded.fun_score_x100
            """,
            params,
        )
        if commit:
            self.conn.commit()

    def has_emitted_batch(
        self,
        dedupe_keys: Sequence[str],
        *,
        exclude_pack_id: str | None = None,
    ) -> set[str]:
        if not dedupe_keys:
            return set()
        unique_keys = list(dict.fromkeys(dedupe_keys))
        found: set[str] = set()
        excl = normalize_pack_id(exclude_pack_id) if exclude_pack_id else None
        for i in range(0, len(unique_keys), _BATCH_QUERY_CHUNK):
            chunk = unique_keys[i : i + _BATCH_QUERY_CHUNK]
            placeholders = ",".join("?" for _ in chunk)
            if excl is not None:
                rows = self.conn.execute(
                    f"SELECT dedupe_key FROM emitted_corpus WHERE pack_id != ? AND dedupe_key IN ({placeholders})",
                    [excl, *chunk],
                )
            else:
                rows = self.conn.execute(
                    f"SELECT dedupe_key FROM emitted_corpus WHERE dedupe_key IN ({placeholders})",
                    chunk,
                )
            for (dk,) in rows:
                found.add(str(dk))
        return found

    def add_emitted_batch(
        self,
        dedupe_keys: Iterable[str],
        pack_id: str,
        *,
        added_at: int | None = None,
        replace_owner: bool = False,
        commit: bool = False,
    ) -> int:
        norm_pack = normalize_pack_id(pack_id)
        ts = int(time.time()) if added_at is None else int(added_at)
        rows = [(str(k), norm_pack, ts) for k in dict.fromkeys(dedupe_keys) if k]
        if not rows:
            return 0
        verb = "INSERT OR REPLACE" if replace_owner else "INSERT OR IGNORE"
        cur = self.conn.executemany(
            f"{verb} INTO emitted_corpus (dedupe_key, pack_id, added_at) VALUES (?, ?, ?)",
            rows,
        )
        if commit:
            self.conn.commit()
        return max(0, cur.rowcount)

    def replace_pack_corpus(self, pack_id: str, dedupe_keys: Iterable[str]) -> int:
        """Atomically replace all ``emitted_corpus`` rows owned by ``pack_id``."""
        norm_pack = normalize_pack_id(pack_id)
        ts = int(time.time())
        rows = [(str(k), norm_pack, ts) for k in dict.fromkeys(dedupe_keys) if k]
        self.conn.execute("DELETE FROM emitted_corpus WHERE pack_id = ?", (norm_pack,))
        if rows:
            self.conn.executemany(
                "INSERT OR IGNORE INTO emitted_corpus (dedupe_key, pack_id, added_at) VALUES (?, ?, ?)",
                rows,
            )
        self.conn.commit()
        return len(rows)

    def clear_pack(self, pack_id: str) -> int:
        """Delete all ``emitted_corpus`` entries for ``pack_id`` (leaving ``solve_cache`` intact)."""
        norm_pack = normalize_pack_id(pack_id)
        cur = self.conn.execute("DELETE FROM emitted_corpus WHERE pack_id = ?", (norm_pack,))
        self.conn.commit()
        return max(0, cur.rowcount)

    def seed_packs(self, packs_dir: str | Path = "packs", *, replace: bool = False) -> dict[str, int]:
        """Decode all ``.flp(.gz)`` packs in ``packs_dir`` and seed ``emitted_corpus``."""
        from openflow.pack import _decode_pack_to_dicts, decode_pack

        pdir = Path(packs_dir)
        if not pdir.is_dir():
            raise FileNotFoundError(f"Packs directory not found: {pdir.resolve()}")

        pack_files = sorted(
            p
            for p in pdir.iterdir()
            if p.is_file() and (p.name.endswith(".flp.gz") or p.name.endswith(".flp"))
        )
        seeded: dict[str, int] = {}
        now_ts = int(time.time())
        for pf in pack_files:
            pid = normalize_pack_id(pf.name)
            if pf.name.endswith(".gz"):
                with gzip.open(pf, "rb") as f:
                    raw = f.read()
            else:
                raw = pf.read_bytes()
            dec = decode_pack(raw)
            lvl_dicts = _decode_pack_to_dicts(dec)
            keys = [canonical_corpus_dedupe_key(lvl) for lvl in lvl_dicts]
            if replace:
                self.conn.execute("DELETE FROM emitted_corpus WHERE pack_id = ?", (pid,))
            before = int(
                self.conn.execute(
                    "SELECT COUNT(*) FROM emitted_corpus WHERE pack_id = ?", (pid,)
                ).fetchone()[0]
            )
            if keys:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO emitted_corpus (dedupe_key, pack_id, added_at) VALUES (?, ?, ?)",
                    [(k, pid, now_ts) for k in dict.fromkeys(keys)],
                )
            after = int(
                self.conn.execute(
                    "SELECT COUNT(*) FROM emitted_corpus WHERE pack_id = ?", (pid,)
                ).fetchone()[0]
            )
            seeded[pid] = after if replace else max(0, after - before)
        self.conn.commit()
        return seeded

    def stats(self) -> dict[str, Any]:
        """Return summary statistics across solve, emitted, and reusable artifact caches."""
        self.conn.commit()
        size_bytes = 0
        if not self.is_memory and self.path.exists():
            size_bytes = self.path.stat().st_size
            wal_path = self.path.with_name(f"{self.path.name}-wal")
            if wal_path.exists():
                size_bytes += wal_path.stat().st_size

        solve_total = int(self.conn.execute("SELECT COUNT(*) FROM solve_cache").fetchone()[0])
        distinct_boards = int(
            self.conn.execute("SELECT COUNT(DISTINCT board_key) FROM solve_cache").fetchone()[0]
        )
        status_names = {
            SOLVE_UNSOLVABLE: "unsolvable",
            SOLVE_UNIQUE_STRICT: "unique_strict",
            SOLVE_UNIQUE_NST_ONLY: "unique_nst_only",
            SOLVE_UNIQUE_UNCHECKED_LOOSE: "unique_unchecked_loose",
            SOLVE_MULTI: "multi",
            SOLVE_UNIQUE_LOOSE_ONLY: "unique_loose_only",
        }
        by_status: dict[str, int] = {name: 0 for name in status_names.values()}
        capped_count = 0
        for st_val, cnt in self.conn.execute(
            "SELECT status, COUNT(*) FROM solve_cache GROUP BY status"
        ):
            st_int = int(st_val)
            bname = status_names.get(st_int & 0x0F, "other")
            by_status[bname] = by_status.get(bname, 0) + int(cnt)
            if st_int & (SOLVE_FLAG_STRICT_CAPPED | SOLVE_FLAG_LOOSE_CAPPED):
                capped_count += int(cnt)

        emitted_total = int(self.conn.execute("SELECT COUNT(*) FROM emitted_corpus").fetchone()[0])
        emitted_by_pack = {
            str(pid): int(cnt)
            for pid, cnt in self.conn.execute(
                "SELECT pack_id, COUNT(*) FROM emitted_corpus GROUP BY pack_id ORDER BY pack_id"
            )
        }
        run_presets, run_sum = self.conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(run_count), 0) FROM generator_runs"
        ).fetchone()
        artifact_total, verified_artifacts, artifact_payload_bytes = self.conn.execute(
            """
            SELECT COUNT(*),
                   COALESCE(SUM(validation_status = 'verified'), 0),
                   COALESCE(SUM(payload_bytes), 0)
            FROM artifacts
            """
        ).fetchone()
        return {
            "path": ":memory:" if self.is_memory else str(self.path.resolve()),
            "size_bytes": size_bytes,
            "solve_cache_total": solve_total,
            "distinct_boards": distinct_boards,
            "solve_cache_by_status": by_status,
            "solve_cache_capped": capped_count,
            "emitted_total": emitted_total,
            "emitted_packs": len(emitted_by_pack),
            "emitted_by_pack": emitted_by_pack,
            "generator_presets": int(run_presets),
            "generator_runs_total": int(run_sum),
            "artifact_total": int(artifact_total),
            "artifact_verified": int(verified_artifacts),
            "artifact_payload_bytes": int(artifact_payload_bytes),
            "artifact_dir": str(self.artifact_dir.resolve()) if self.artifact_dir else None,
        }

    def optimize(self) -> dict[str, int]:
        """Run ``PRAGMA optimize``, ``wal_checkpoint(TRUNCATE)``, and ``VACUUM``."""
        self.conn.commit()
        before = self.path.stat().st_size if (not self.is_memory and self.path.exists()) else 0
        self.conn.execute("PRAGMA optimize;")
        if not self.is_memory:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        self.conn.execute("VACUUM;")
        if not self.is_memory:
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        after = self.path.stat().st_size if (not self.is_memory and self.path.exists()) else 0
        return {"before_bytes": before, "after_bytes": after}

    def flush(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
            if not self.is_memory:
                self.conn.execute("PRAGMA optimize;")
                self.conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
        finally:
            self.conn.close()


class CacheSession:
    """Buffered, batched generation cache session usable by every generator module."""

    def __init__(
        self,
        pack_id: str = "default",
        cache_path: str | Path | None = None,
        *,
        enabled: bool = True,
        ignore_emitted: bool = False,
        replace_pack: bool = False,
        batch_size: int = _DEFAULT_FLUSH_BATCH,
        db: StaticCacheDB | None = None,
    ) -> None:
        self.pack_id = normalize_pack_id(pack_id)
        self.enabled = bool(enabled)
        self.ignore_emitted = bool(ignore_emitted)
        self.replace_pack = bool(replace_pack)
        self.batch_size = max(1, int(batch_size))
        self._owns_db = db is None and self.enabled
        self.db: StaticCacheDB | None = (
            db if db is not None else (StaticCacheDB(cache_path) if self.enabled else None)
        )
        self._solve_memo: OrderedDict[tuple[bytes, bytes], SolveRecord] = OrderedDict()
        self._pending_solves: dict[tuple[bytes, bytes], SolveRecord] = {}
        self._pending_emitted: list[str] = []
        self._session_emitted: set[str] = set()
        self._known_other_emitted: set[str] = set()
        self._known_not_emitted: set[str] = set()

    def __enter__(self) -> CacheSession:
        return self

    def __exit__(self, exc_type: object, _exc: object, _tb: object) -> None:
        if exc_type is None and self.replace_pack and self.db is not None:
            self.flush()
            self.db.replace_pack_corpus(self.pack_id, self._session_emitted)
        self.close()

    @property
    def path(self) -> Path | None:
        return self.db.path if self.db is not None else None

    def _memo_put(self, pk: tuple[bytes, bytes], rec: SolveRecord) -> None:
        if pk in self._solve_memo:
            self._solve_memo.move_to_end(pk)
        self._solve_memo[pk] = rec
        if len(self._solve_memo) > _MEMO_LIMIT:
            self._solve_memo.popitem(last=False)

    def bump_run_count(self, preset_key: str) -> int:
        if self.db is None:
            return 0
        return self.db.get_and_bump_run_count(preset_key)

    def get_solve_batch(
        self,
        board_key: bytes,
        puzzle_sigs: Sequence[bytes],
    ) -> dict[bytes, SolveRecord]:
        if self.db is None or not puzzle_sigs:
            return {}
        out: dict[bytes, SolveRecord] = {}
        missing: list[bytes] = []
        for psig in dict.fromkeys(puzzle_sigs):
            pk = (board_key, psig)
            if pk in self._pending_solves:
                out[psig] = self._pending_solves[pk]
            elif pk in self._solve_memo:
                self._solve_memo.move_to_end(pk)
                out[psig] = self._solve_memo[pk]
            else:
                missing.append(psig)
        if missing:
            fetched = self.db.get_solve_batch(board_key, missing)
            for psig, rec in fetched.items():
                self._memo_put((board_key, psig), rec)
                out[psig] = rec
        return out

    def get_solve(self, board_key: bytes, puzzle_sig: bytes) -> SolveRecord | None:
        return self.get_solve_batch(board_key, (puzzle_sig,)).get(puzzle_sig)

    def evaluate_solve(
        self,
        board_key: bytes,
        puzzle_sig: bytes,
        *,
        uniqueness: str = "unique",
        forbid_self_touch: bool = True,
        strict_unique: bool = True,
        max_solver_nodes: int = 0,
    ) -> tuple[str, str, SolveRecord | None]:
        """Return ``('miss' | 'skip' | 'eligible' | 'retry', reason, record)``."""
        rec = self.get_solve(board_key, puzzle_sig)
        if rec is None:
            return "miss", "cache_miss", None
        verdict, reason = evaluate_cached_solve(
            rec,
            uniqueness=uniqueness,
            forbid_self_touch=forbid_self_touch,
            strict_unique=strict_unique,
            max_solver_nodes=max_solver_nodes,
        )
        return verdict, reason, rec

    def record_solve(
        self,
        board_key: bytes,
        puzzle_sig: bytes,
        *,
        solutions_strict: int,
        solutions_loose: int = -1,
        strict_capped: bool = False,
        loose_capped: bool = False,
        max_nodes: int = 0,
        fun_score: float = 0.0,
    ) -> SolveRecord:
        status = encode_solve_status(
            solutions_strict=solutions_strict,
            solutions_loose=solutions_loose,
            strict_capped=strict_capped,
            loose_capped=loose_capped,
        )
        f_x100 = max(0, int(round(float(fun_score) * 100.0)))
        incoming = SolveRecord(
            status=status,
            solutions_strict=int(solutions_strict),
            solutions_loose=int(solutions_loose),
            max_nodes=max(0, int(max_nodes)),
            fun_score_x100=f_x100,
        )
        if self.db is None:
            return incoming
        pk = (board_key, puzzle_sig)
        prev = self._pending_solves.get(pk) or self._solve_memo.get(pk)
        merged = merge_solve_records(prev, incoming)
        self._pending_solves[pk] = merged
        self._memo_put(pk, merged)
        self._maybe_flush()
        return merged

    def filter_emitted_batch(self, dedupe_keys: Sequence[str]) -> set[str]:
        """Return the subset of ``dedupe_keys`` already emitted in the corpus/session."""
        if not dedupe_keys:
            return set()
        hits: set[str] = set()
        unknown: list[str] = []
        for dk in dict.fromkeys(dedupe_keys):
            if dk in self._session_emitted:
                hits.add(dk)
            elif self.ignore_emitted:
                continue
            elif dk in self._known_other_emitted:
                hits.add(dk)
            elif dk in self._known_not_emitted:
                continue
            else:
                unknown.append(dk)

        if unknown and self.db is not None and not self.ignore_emitted:
            excl = self.pack_id if self.replace_pack else None
            db_hits = self.db.has_emitted_batch(unknown, exclude_pack_id=excl)
            for dk in unknown:
                if dk in db_hits:
                    self._known_other_emitted.add(dk)
                    hits.add(dk)
                else:
                    self._known_not_emitted.add(dk)
        return hits

    def has_emitted(self, dedupe_key: str) -> bool:
        return dedupe_key in self.filter_emitted_batch((dedupe_key,))

    def record_emitted(self, dedupe_key: str) -> None:
        if not dedupe_key:
            return
        self._session_emitted.add(dedupe_key)
        self._known_not_emitted.discard(dedupe_key)
        if self.db is not None and not self.replace_pack:
            self._pending_emitted.append(dedupe_key)
            self._maybe_flush()

    def seed_emitted(self, dedupe_keys: Iterable[str]) -> int:
        keys = [k for k in dict.fromkeys(dedupe_keys) if k]
        for k in keys:
            self._session_emitted.add(k)
            self._known_not_emitted.discard(k)
        if self.db is None:
            return 0
        return self.db.add_emitted_batch(keys, self.pack_id, commit=True)

    def find_artifact_seeds(self, **filters: Any) -> list[dict[str, Any]]:
        """Return compatible artifact metadata for an opt-in generator seed path."""
        if self.db is None:
            return []
        return self.db.find_artifacts(**filters)

    def find_artifact_seeds_for(
        self,
        level: Mapping[str, Any],
        *,
        verified_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Find seed candidates matching a level's dimensions, topology, and rules."""
        if self.db is None:
            return []
        rows, cols, mode, topology_key, rules_key = self.db.artifact_compatibility_keys(level)
        return self.db.find_artifacts(
            mode=mode,
            rows=rows,
            cols=cols,
            topology_key=topology_key,
            rules_key=rules_key,
            verified_only=verified_only,
            limit=limit,
        )

    def find_smaller_artifact_seeds_for(
        self,
        level: Mapping[str, Any],
        *,
        verified_only: bool = True,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Find verified seeds with matching rules that fit inside a larger grid."""
        if self.db is None:
            return []
        rows, cols, mode, _topology_key, rules_key = self.db.artifact_compatibility_keys(level)
        return self.db.find_artifacts(
            mode=mode,
            rules_key=rules_key,
            smaller_than=(rows, cols),
            verified_only=verified_only,
            limit=limit,
        )

    def get_artifact_seed(self, artifact_hash: str) -> dict[str, Any] | None:
        """Load a verified-by-hash artifact payload for generator-side revalidation."""
        if self.db is None:
            return None
        return self.db.get_artifact(artifact_hash)

    def _maybe_flush(self) -> None:
        if len(self._pending_solves) + len(self._pending_emitted) >= self.batch_size:
            self.flush()

    def flush(self) -> None:
        if self.db is None:
            self._pending_solves.clear()
            self._pending_emitted.clear()
            return
        did_write = False
        if self._pending_solves:
            rows = [(bk, psig, rec) for (bk, psig), rec in self._pending_solves.items()]
            self.db.upsert_solve_batch(rows, commit=False)
            self._pending_solves.clear()
            did_write = True
        if self._pending_emitted:
            self.db.add_emitted_batch(self._pending_emitted, self.pack_id, commit=False)
            self._pending_emitted.clear()
            did_write = True
        if did_write:
            self.db.flush()

    def close(self) -> None:
        try:
            self.flush()
        finally:
            if self._owns_db and self.db is not None:
                self.db.close()
                self.db = None


# =============================================================================
# LEVEL FILE I/O & AUDIT HELPERS
# =============================================================================


def _is_jsonl_path(p: Path) -> bool:
    name = p.name.lower()
    return name.endswith(".jsonl") or name.endswith(".jsonl.gz")


def _is_gzip_path(p: Path) -> bool:
    return p.name.lower().endswith(".gz")


def load_levels_file(path: str | Path) -> list[dict]:
    p = Path(path)
    opener = gzip.open if _is_gzip_path(p) else open
    if _is_jsonl_path(p):
        items: list[dict] = []
        with opener(p, "rt", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSON on line {line_no} of {p}: {exc}") from exc
                if not isinstance(obj, dict):
                    raise ValueError(f"Expected JSON object on line {line_no} of {p}")
                items.append(obj)
        return items
    with opener(p, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {p.resolve()}")
    return data


def save_levels_file(path: str | Path, levels: list[dict]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.tmp")
    is_gz = _is_gzip_path(p)
    is_jsonl = _is_jsonl_path(p)

    if is_jsonl:
        if is_gz:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                for item in levels:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
        else:
            with tmp.open("w", encoding="utf-8") as f:
                for item in levels:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
    else:
        payload = json.dumps(levels, indent=2)
        if is_gz:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(payload)
        else:
            tmp.write_text(payload, encoding="utf-8")

    tmp.replace(p)


def check_levels_file(path: str, forbid_self_touch_override: bool | None = None) -> int:
    p = Path(path)
    if not p.is_file():
        logger.error("Levels file not found: %s", p.resolve())
        return 1
    try:
        data = load_levels_file(p)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.error("Failed to read %s: %s", p.resolve(), exc)
        return 1

    seen_exact: dict[str, int] = {}
    seen_canon: dict[str, int] = {}
    seen_sigs: dict[str, int] = {}
    issues = 0

    for idx, item in enumerate(data, 1):
        lvl_id = item.get("level", idx)
        rows = int(item["rows"])
        cols = int(item["cols"])
        fill_all = bool(item.get("fill_all", True))
        nst = (
            bool(item.get("forbid_self_touch", True))
            if forbid_self_touch_override is None
            else forbid_self_touch_override
        )
        puzzle = item["puzzle"]
        sols = item.get("solutions") or []

        if not sols:
            logger.warning("Level %s: missing solutions", lvl_id)
            issues += 1
        else:
            ok, reason = verify_solution_paths(
                sols[0],
                puzzle,
                rows,
                cols,
                fill_all,
                nst,
                walls=item.get("walls"),
                warps=item.get("warps"),
                links=item.get("links"),
            )
            if not ok:
                logger.warning("Level %s: invalid solution (%s)", lvl_id, reason)
                issues += 1

        exact_key = json.dumps(puzzle, separators=(",", ":"))
        if exact_key in seen_exact:
            logger.warning("Level %s: exact puzzle duplicate of level %s", lvl_id, seen_exact[exact_key])
            issues += 1
        else:
            seen_exact[exact_key] = lvl_id

        ckey = level_dedupe_key(item)
        if ckey in seen_canon:
            logger.info("Level %s: D4+color-orbit duplicate of level %s", lvl_id, seen_canon[ckey])
        else:
            seen_canon[ckey] = lvl_id

        sig = item.get("sig")
        if sig:
            if sig in seen_sigs:
                logger.debug("Level %s: sig collision with level %s", lvl_id, seen_sigs[sig])
            else:
                seen_sigs[sig] = lvl_id

    logger.info(
        "Audit complete: %d levels, %d unique exact puzzles, %d unique D4+color orbits, %d unique sigs, %d issues.",
        len(data),
        len(seen_exact),
        len(seen_canon),
        len(seen_sigs),
        issues,
    )
    return 1 if issues else 0


# =============================================================================
# BACKWARD-COMPATIBLE SQLITECACHE ADAPTER (BACKED BY 2-LAYER SCHEMA)
# =============================================================================


def _encode_legacy_entry(
    status: str,
    solutions_found: int,
    capped: bool,
    emitted: bool,
) -> tuple[int, int]:
    flags = 0
    if capped:
        flags |= SOLVE_FLAG_STRICT_CAPPED
    if emitted:
        flags |= _SOLVE_FLAG_LEGACY_EMITTED
    if status == "unsolvable":
        base = SOLVE_UNSOLVABLE
    elif status == "rejected_not_unique":
        base = SOLVE_MULTI
    elif status == "rejected_not_multi":
        base = SOLVE_UNIQUE_UNCHECKED_LOOSE
        flags |= _SOLVE_FLAG_LEGACY_NOT_MULTI
    else:
        base = SOLVE_UNIQUE_STRICT if solutions_found == 1 else SOLVE_MULTI
    return base | flags, int(solutions_found)


def _decode_legacy_entry(status_int: int, sols_strict: int, max_nodes: int) -> dict[str, Any]:
    capped = bool(status_int & SOLVE_FLAG_STRICT_CAPPED)
    emitted = bool(status_int & _SOLVE_FLAG_LEGACY_EMITTED)
    base = status_int & 0x0F
    if status_int & _SOLVE_FLAG_LEGACY_NOT_MULTI:
        status_str = "rejected_not_multi"
    elif base == SOLVE_UNSOLVABLE and sols_strict == 0:
        status_str = "unsolvable"
    elif base == SOLVE_MULTI and not emitted and sols_strict >= 2:
        status_str = "rejected_not_unique"
    else:
        status_str = "accepted"
    return {
        "status": status_str,
        "solutions_found": int(sols_strict),
        "capped": capped,
        "max_solver_nodes": int(max_nodes),
        "emitted": emitted,
    }


class SQLiteCache:
    """Compatibility wrapper mapping legacy ``SQLiteCache`` calls onto ``StaticCacheDB``."""

    def __init__(self, db_path: str) -> None:
        self._db = StaticCacheDB(db_path)
        self.path = self._db.path
        self.conn = self._db.conn

    @staticmethod
    def _bkey(rkey: str) -> bytes:
        return blake2b_16(f"legacy:{rkey}")

    def get_and_bump_run_count(self, rkey: str) -> int:
        return self._db.get_and_bump_run_count(rkey)

    def count_entries(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM solve_cache WHERE board_key = ?",
            (sqlite3.Binary(self._bkey(rkey)),),
        ).fetchone()
        return int(row[0]) if row else 0

    def load_skippable_sigs(
        self,
        rkey: str,
        uniqueness: str,
        max_solver_nodes: int,
        ignore_accepted: bool = False,
    ) -> set[bytes]:
        skippable: set[bytes] = set()
        rows = self.conn.execute(
            """
            SELECT puzzle_sig, status, solutions_strict, max_nodes
            FROM solve_cache
            WHERE board_key = ?
            """,
            (sqlite3.Binary(self._bkey(rkey)),),
        )
        for sig, st_int, sols_strict, prev_nodes in rows:
            entry = _decode_legacy_entry(int(st_int), int(sols_strict), int(prev_nodes))
            skip, _ = should_skip_cached(
                entry, uniqueness, max_solver_nodes, ignore_accepted=ignore_accepted
            )
            if skip:
                skippable.add(bytes(sig))
        return skippable

    def get_entry(self, rkey: str, sig: bytes) -> dict | None:
        row = self.conn.execute(
            """
            SELECT status, solutions_strict, max_nodes
            FROM solve_cache
            WHERE board_key = ? AND puzzle_sig = ?
            """,
            (sqlite3.Binary(self._bkey(rkey)), sqlite3.Binary(sig)),
        ).fetchone()
        if row is None:
            return None
        return _decode_legacy_entry(int(row[0]), int(row[1]), int(row[2]))

    def upsert_entry(
        self,
        rkey: str,
        sig: bytes,
        status: str,
        solutions_found: int,
        capped: bool,
        max_solver_nodes: int,
        emitted: bool,
    ) -> None:
        st_int, sols_int = _encode_legacy_entry(status, solutions_found, capped, emitted)
        self.conn.execute(
            """
            INSERT INTO solve_cache (
                board_key, puzzle_sig, status, solutions_strict, solutions_loose, max_nodes, fun_score_x100
            ) VALUES (?, ?, ?, ?, -1, ?, 0)
            ON CONFLICT(board_key, puzzle_sig) DO UPDATE SET
                status = excluded.status,
                solutions_strict = excluded.solutions_strict,
                max_nodes = excluded.max_nodes
            """,
            (
                sqlite3.Binary(self._bkey(rkey)),
                sqlite3.Binary(sig),
                st_int,
                sols_int,
                int(max_solver_nodes),
            ),
        )

    def count_emitted_keys(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM emitted_corpus WHERE pack_id = ?",
            (rkey,),
        ).fetchone()
        return int(row[0]) if row else 0

    def has_emitted_key(self, rkey: str, dedupe_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM emitted_corpus WHERE pack_id = ? AND dedupe_key = ?",
            (rkey, dedupe_key),
        ).fetchone()
        return row is not None

    def add_emitted_key(self, rkey: str, dedupe_key: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO emitted_corpus (dedupe_key, pack_id, added_at) VALUES (?, ?, ?)",
            (dedupe_key, rkey, int(time.time())),
        )

    def seed_emitted_keys(self, rkey: str, keys: set[str]) -> int:
        if not keys:
            return 0
        before = self.count_emitted_keys(rkey)
        ts = int(time.time())
        self.conn.executemany(
            "INSERT OR IGNORE INTO emitted_corpus (dedupe_key, pack_id, added_at) VALUES (?, ?, ?)",
            [(k, rkey, ts) for k in keys],
        )
        self.conn.commit()
        return self.count_emitted_keys(rkey) - before

    def flush(self) -> None:
        self._db.flush()

    def close(self) -> None:
        self._db.close()


def should_skip_cached(
    entry: dict,
    uniqueness: str,
    max_solver_nodes: int,
    ignore_accepted: bool = False,
) -> tuple[bool, str]:
    status = entry.get("status", "")
    if ignore_accepted and (entry.get("emitted", False) or status == "accepted"):
        return False, "retry_ignore_accepted"
    if entry.get("emitted", False):
        return True, "already_emitted"
    capped = bool(entry.get("capped", False))
    sols_found = int(entry.get("solutions_found", 0))
    prev_nodes = int(entry.get("max_solver_nodes", 0))
    if capped and max_solver_nodes > prev_nodes:
        return False, "retry_higher_node_budget"
    if status == "unsolvable":
        return True, "cached_unsolvable"
    if uniqueness == "unique":
        if sols_found >= 2:
            return True, "cached_non_unique"
        if status == "rejected_not_multi" and sols_found == 1 and not capped:
            return False, "retry_unique_eligible"
    if uniqueness == "multi":
        if status == "rejected_not_unique" and sols_found >= 2:
            return False, "retry_multi_eligible"
        if sols_found == 1 and not capped:
            return True, "cached_not_multi"
    if uniqueness == "any" and status in ("rejected_not_unique", "rejected_not_multi") and sols_found >= 1:
        return False, "retry_any_eligible"
    return True, f"cached_{status or 'seen'}"
