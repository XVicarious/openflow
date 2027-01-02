"""Declarative generator & catalog preset registry for `flow-gen`, `/admin`, and GUI tools."""

from __future__ import annotations

import gzip
import random
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import flow_generator as fg
from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
    normalize_pack_id,
    save_levels_file,
)
from openflow.generators import (
    generate_partition_bridges,
    generate_partition_shape,
)
from openflow.geometry import (
    Coord,
    blocked_to_json,
    bridges_to_json,
    endpoints_to_grid,
    generate_amoeba_mask,
    generate_shape_mask,
    normalize_blocked,
    normalize_walls,
    normalize_warps,
    parse_color_range,
    verify_bridge_solution,
    verify_solution_paths,
)
from openflow.graph_shapes import (
    GRAPH_BOARD_BUILDERS,
    GraphBoard,
    canon_hex_d6,
    generate_unique_graph_puzzle,
)
from openflow.knots import (
    build_celtic_knot_board,
    build_figure8_crossing_board,
    generate_graph_bridge_puzzle,
    solve_graph_puzzle_dfs,
)
from openflow.large_boards import (
    build_cube3d_4x4_pack,
    build_extreme_14x16_pack,
    build_hex_r5_pack,
    graph_level_to_pack_dict,
)
from openflow.mobius3d import generate_mobius_puzzle
from openflow.mode_challenges import (
    MODE_ONE_STROKE,
    encode_mode_tlv,
    generate_one_stroke_puzzle,
)
from openflow.mode_directed import encode_directed_edges_tlv, generate_directed_puzzle
from openflow.mode_mirror import (
    MIRROR_AXIS_ROT180,
    VALID_MIRROR_AXES,
    encode_mirror_axis_tlv,
    generate_partition_mirror,
    solve_puzzle_mirror,
    verify_mirror_solution,
)
from openflow.mode_numbered import encode_length_hints_tlv, generate_numbered_puzzle
from openflow.mode_prism import encode_prism_nodes_tlv, generate_prism_puzzle
from openflow.mode_voxel import canon_voxel_puzzle, generate_voxel_puzzle
from openflow.pack import (
    TLV_MODE,
    TLV_PRISM_NODES,
    _compute_v2_level_fun_score,
    compute_fun_score,
    decode_pack,
    encode_pack_v2,
)
from openflow.partial_fill import generate_partition_partial_unique
from openflow.silhouettes import (
    SILHOUETTE_PRESETS,
    generate_silhouette_puzzle,
    parse_silhouette_mask,
)
from openflow.solvers import (
    sat_available,
    solve_bridge_puzzle_sat,
    solve_puzzle,
    solve_puzzle_sat,
)

GRID_MASK_SHAPES: tuple[str, ...] = ("corners", "donut", "cross", "diamond", "lshape", "amoeba")
ALL_SHAPE_NAMES: tuple[str, ...] = (*GRID_MASK_SHAPES, *SILHOUETTE_PRESETS)

GRAPH_2D_BOARDS: tuple[str, ...] = (
    "hex-r2",
    "hex-r3",
    "hex-r4",
    "hex-r5",
    "ring-3x8",
    "oval-2x12",
    "tri-s5",
    "star-6",
    "rhombic-4x4",
    "figure8-8",
    "capsule-3-12",
    "trihex-13",
    "quatrefoil-overpass",
)

KNOT_BOARDS: tuple[str, ...] = (
    "celtic-knot",
    "figure8-crossing-8",
    "weave-overpass",
    "both",
)

MESH_3D_BOARDS: tuple[str, ...] = (
    "cube-3",
    "triple-cube-2",
    "cube-stacks",
    "cubic-amoeba",
    "cube6-2",
    "cube6-3",
    "cube6-4",
    "tetra-s1",
    "octa-s1",
    "dodecahedron",
    "torus3d-8x5",
    "mobius3d-10x3",
)

MODE_VARIANTS: tuple[str, ...] = (
    "directed",
    "numbered",
    "mirror",
    "prism",
    "one-stroke",
    "partial",
)

LARGE_BOARDS: tuple[str, ...] = (
    "extreme-14x16",
    "hex-r5",
    "cube3d-4x4",
    "rainbow-progression",
)


@dataclass(frozen=True)
class OptionSpec:
    """Introspectable option metadata reusable by CLI, server admin UI, and Python GUI."""

    name: str
    flags: tuple[str, ...]
    type_name: str = "str"
    default: Any = None
    choices: tuple[str, ...] | None = None
    help: str = ""


@dataclass(frozen=True)
class GeneratorSpec:
    """Declarative entry for a `flow-gen` generator family."""

    name: str
    category: str
    description: str
    options: tuple[OptionSpec, ...]
    runner: Callable[[Mapping[str, Any]], list[dict[str, Any]]]


@dataclass(frozen=True)
class PresetSpec:
    """Named catalog pack recipe for `flow-gen preset <name>` and `build_v1_packs.py`."""

    id: str
    title: str
    tier: str  # "A" | "B" | "C" | "sample"
    default_count: int
    category: str
    tags: tuple[str, ...]
    generator: str
    params: dict[str, Any] = field(default_factory=dict)

    @property
    def v1_pack_id(self) -> str:
        """Target filename stem for v1.0.0 (`-sample` appended for deferred Tier C packs)."""
        if self.tier == "C" and not self.id.endswith("-sample"):
            return f"{self.id}-sample"
        return self.id

    @property
    def v1_title(self) -> str:
        if self.tier == "C" and "(Sample)" not in self.title:
            return f"{self.title} (Sample)"
        return self.title


# =============================================================================
# OUTPUT AUTO-DETECTION & FLPK V2 PACKING
# =============================================================================


def is_flpk_output_path(path: str | Path) -> bool:
    name = Path(path).name.lower()
    return name.endswith(".flp") or name.endswith(".flp.gz")


def _prepare_levels_for_v2_encode(levels: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure mode-specific fields are attached as FLPK v2 TLVs without mutating callers."""
    prepared: list[dict[str, Any]] = []
    for raw_lvl in levels:
        lvl = dict(raw_lvl)
        tlvs = list(lvl.get("extra_tlvs") or [])
        existing_tags = {int(tag) for tag, _ in tlvs}
        if "prism_nodes" in lvl:
            pnodes = lvl.pop("prism_nodes")
            if pnodes and TLV_PRISM_NODES not in existing_tags:
                tlvs.append((TLV_PRISM_NODES, encode_prism_nodes_tlv(pnodes)))
        if "mirror_axis" in lvl:
            axis = int(lvl.pop("mirror_axis"))
            from openflow.pack import TLV_MIRROR_AXIS

            if TLV_MIRROR_AXIS not in existing_tags:
                tlvs.append((TLV_MIRROR_AXIS, encode_mirror_axis_tlv(axis)))
        if lvl.get("mode") == "one_stroke" and TLV_MODE not in existing_tags:
            tlvs.append((TLV_MODE, encode_mode_tlv(MODE_ONE_STROKE)))
        if tlvs:
            lvl["extra_tlvs"] = tlvs
        prepared.append(lvl)
    return prepared


def sort_levels_by_difficulty(
    levels: list[dict[str, Any]],
    *,
    title: str = "Pack",
    fill_all: bool = True,
    forbid_self_touch: bool = True,
) -> list[dict[str, Any]]:
    """Sort mixed grid or graph/3D levels easiest -> hardest using the FLPK v2 fun scorer."""
    if len(levels) <= 1:
        return list(levels)
    has_topology = any("polygons" in lvl or "edges" in lvl for lvl in levels)
    if has_topology:
        prepped = _prepare_levels_for_v2_encode(levels)
        raw = encode_pack_v2(
            prepped, title=title, fill_all=fill_all, forbid_self_touch=forbid_self_touch
        )
        dec = decode_pack(raw)
        order = sorted(
            range(len(levels)),
            key=lambda i: _compute_v2_level_fun_score(dec["levels"][i], dec["topologies"]),
        )
        return [levels[i] for i in order]
    warp_counts = {len(lvl.get("warps") or []) for lvl in levels}
    if len(warp_counts) > 1:
        return sorted(levels, key=lambda lvl: (len(lvl.get("warps") or []), compute_fun_score(lvl)))
    return sorted(levels, key=compute_fun_score)


def write_generated_output(
    levels: list[dict[str, Any]],
    output_path: str | Path,
    *,
    title: str | None = None,
    fill_all: bool | None = None,
    forbid_self_touch: bool | None = None,
    category: str | None = None,
    tags: Sequence[str] | None = None,
    sort_by_difficulty: bool = True,
) -> Path:
    """Write levels to `.flp.gz` / `.flp` (FLPK v2) or `.jsonl(.gz)` / `.json(.gz)`."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not is_flpk_output_path(out):
        for idx, item in enumerate(levels, 1):
            if isinstance(item, dict):
                item["level"] = idx
        save_levels_file(out, levels)
        return out

    if not levels:
        raise ValueError("Cannot encode an empty FLPK v2 pack (0 levels generated).")

    first = levels[0]
    eff_fill = bool(first.get("fill_all", True)) if fill_all is None else bool(fill_all)
    eff_nst = (
        bool(first.get("forbid_self_touch", True))
        if forbid_self_touch is None
        else bool(forbid_self_touch)
    )
    eff_title = title or normalize_pack_id(out).replace("-", " ").title()

    ordered = (
        sort_levels_by_difficulty(
            levels, title=eff_title, fill_all=eff_fill, forbid_self_touch=eff_nst
        )
        if sort_by_difficulty
        else list(levels)
    )
    prepped = _prepare_levels_for_v2_encode(ordered)
    raw = encode_pack_v2(
        prepped,
        title=eff_title,
        fill_all=eff_fill,
        forbid_self_touch=eff_nst,
        category=category,
        tags=list(tags) if tags else None,
    )
    # Round-trip integrity verification before atomic rename.
    _ = decode_pack(raw)

    tmp = out.with_name(f"{out.name}.tmp")
    if out.name.lower().endswith(".gz"):
        with gzip.open(tmp, "wb", compresslevel=9) as f:
            f.write(raw)
    else:
        tmp.write_bytes(raw)
    tmp.replace(out)
    return out


# =============================================================================
# SHARED RUNNER HELPERS
# =============================================================================


def _open_runner_session(opts: Mapping[str, Any], default_pack_id: str) -> tuple[CacheSession, bool]:
    existing = opts.get("cache_session")
    if isinstance(existing, CacheSession):
        return existing, False
    out_file = opts.get("output") or opts.get("output_file")
    pid = normalize_pack_id(str(out_file)) if out_file else default_pack_id
    use_cache = bool(opts.get("use_cache", True))
    cfile = opts.get("cache_file", "auto")
    if cfile is None:
        use_cache = False
    session = CacheSession(
        pack_id=pid,
        cache_path=cfile if cfile is not None else "auto",
        enabled=use_cache,
        ignore_emitted=bool(opts.get("ignore_cache_accepted", False)),
        replace_pack=bool(opts.get("replace_pack", False)),
    )
    return session, True


def _pick_graph_color_range(n_cells: int, raw_colors: Any, min_path_len: int = 3) -> tuple[int, int]:
    if raw_colors is not None and str(raw_colors).strip().lower() not in ("", "auto", "infer"):
        s = str(raw_colors).strip()
        if "-" in s:
            a, b = s.split("-", 1)
            return max(1, int(a)), max(1, int(b))
        v = max(1, int(s))
        return v, v
    max_cap = max(1, n_cells // max(2, min_path_len))
    lo = min(max_cap, max(2, round(n_cells / (3.6 + 0.06 * n_cells))))
    hi = min(max_cap, max(lo, lo + 1))
    return lo, hi


def _solve_bridge_grid_stdlib_or_sat(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    bridges: list[int],
    *,
    fill_all: bool,
    forbid_self_touch: bool,
    solver_backend: str,
    max_nodes: int = 150000,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[int, bool]:
    """Return `(solution_count_up_to_2, capped)` for a 2D grid with perpendicular bridges."""
    use_sat = solver_backend == "sat" or (solver_backend == "auto" and sat_available())
    if use_sat:
        sols, _nodes, capped = solve_bridge_puzzle_sat(
            rows,
            cols,
            endpoints,
            bridges,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=2,
            max_nodes=max_nodes,
            walls=walls,
            warps=warps,
            blocked=blocked,
        )
        return len(sols), bool(capped)

    # Pure-stdlib expanded GraphBoard fallback when python-sat is not installed.
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    b_set = set(bridges)
    if b_set & blocked_set:
        return 0, False
    total = rows * cols
    h_node: dict[int, int] = {}
    v_node: dict[int, int] = {}
    cell_node: dict[int, int] = {}
    n_nodes = 0
    for idx in range(total):
        if idx in blocked_set:
            continue
        if idx in b_set:
            h_node[idx] = n_nodes
            v_node[idx] = n_nodes + 1
            n_nodes += 2
        else:
            cell_node[idx] = n_nodes
            n_nodes += 1
    edges_set: set[tuple[int, int]] = set()
    adj: list[list[int]] = [[] for _ in range(n_nodes)]

    def add_edge_expanded(un: int, vn: int) -> None:
        e = (un, vn) if un < vn else (vn, un)
        if e in edges_set:
            return
        edges_set.add(e)
        adj[un].append(vn)
        adj[vn].append(un)

    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                continue
            if c + 1 < cols:
                v = u + 1
                if v not in blocked_set and (u, v) not in wall_set:
                    un = h_node[u] if u in b_set else cell_node[u]
                    vn = h_node[v] if v in b_set else cell_node[v]
                    add_edge_expanded(un, vn)
            if r + 1 < rows:
                v = u + cols
                if v not in blocked_set and (u, v) not in wall_set:
                    un = v_node[u] if u in b_set else cell_node[u]
                    vn = v_node[v] if v in b_set else cell_node[v]
                    add_edge_expanded(un, vn)
    for u, v in sorted(warp_set):
        if u in blocked_set or v in blocked_set:
            continue
        us = (h_node[u], v_node[u]) if u in b_set else (cell_node[u],)
        vs = (h_node[v], v_node[v]) if v in b_set else (cell_node[v],)
        for un in us:
            for vn in vs:
                add_edge_expanded(un, vn)
    for (sr, sc), (er, ec) in endpoints.values():
        si, ei = sr * cols + sc, er * cols + ec
        if si in blocked_set or ei in blocked_set or ei in b_set or si in b_set:
            return 0, False
    exp_board = GraphBoard(
        name=f"bridge-grid-{rows}x{cols}",
        polygons=tuple(((0.0, 0.0),) for _ in range(n_nodes)),
        centers=tuple((0.0, 0.0) for _ in range(n_nodes)),
        edges=tuple(sorted(edges_set)),
        adj=tuple(tuple(ns) for ns in adj),
        viewbox=(float(cols), float(rows)),
    )
    eps_exp = {
        cid: (cell_node[s[0] * cols + s[1]], cell_node[e[0] * cols + e[1]])
        for cid, (s, e) in endpoints.items()
    }
    g_sols, _nodes, capped = solve_graph_puzzle_dfs(
        exp_board,
        eps_exp,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        max_solutions=2,
        max_nodes=max_nodes,
    )
    return len(g_sols), bool(capped)


def _run_bridges_grid(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    rows = int(opts.get("rows", 6))
    cols = int(opts.get("cols", 6))
    count = int(opts.get("count", opts.get("num_levels", 10)))
    bridge_count = max(1, int(opts.get("bridges") or 1))
    fill_all = bool(opts.get("fill_all", True))
    forbid_self_touch = bool(opts.get("forbid_self_touch", True))
    strict_unique = fg.resolve_grid_strict_unique(
        rows, cols, str(opts.get("warp_mode", "none")), opts.get("strict_unique")
    )
    solver_backend = str(opts.get("solver", "auto")).lower()
    min_pl = int(opts.get("min_path_len", 3))
    cmin, cmax = parse_color_range(opts.get("num_colors", "auto"), rows, cols, fill_all, min_pl)
    cmin = max(cmin, 2 * bridge_count + 1)
    cmax = max(cmin, cmax)

    session, owns = _open_runner_session(opts, f"bridges-{rows}x{cols}")
    try:
        seed = opts.get("seed")
        if seed is not None and bool(opts.get("rotate_seed", True)):
            seed = int(seed) + session.bump_run_count(f"bridges:{rows}x{cols}:b{bridge_count}")
        rng = random.Random(seed)
        bkey = grid_board_key(rows, cols, fill_all=fill_all, mode=f"bridges_{bridge_count}")
        levels: list[dict[str, Any]] = []
        seen_ckeys: set[str] = set()
        max_tries = max(200, count * 120)
        tries = 0
        while len(levels) < count and tries < max_tries:
            tries += 1
            nc = cmin + (tries % (cmax - cmin + 1))
            eps, b_cells, sol_pair = generate_partition_bridges(
                rows,
                cols,
                nc,
                bridge_count,
                fill_all,
                forbid_self_touch,
                rng,
            )
            if eps is None or sol_pair is None or not b_cells:
                continue
            sol_2d, bridge_colors = sol_pair
            ok, _ = verify_bridge_solution(
                sol_2d,
                bridge_colors,
                eps,
                rows,
                cols,
                b_cells,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
            )
            if not ok:
                continue
            psig = canonical_grid_puzzle_sig(rows, cols, eps, bridges=b_cells)
            verdict, _, _ = session.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=strict_unique,
                max_solver_nodes=150000,
            )
            if verdict == "skip":
                continue
            if verdict != "eligible":
                s_strict, c_strict = _solve_bridge_grid_stdlib_or_sat(
                    rows,
                    cols,
                    eps,
                    b_cells,
                    fill_all=fill_all,
                    forbid_self_touch=forbid_self_touch,
                    solver_backend=solver_backend,
                )
                s_loose = -1
                c_loose = False
                if not c_strict and s_strict == 1 and strict_unique and forbid_self_touch:
                    s_loose, c_loose = _solve_bridge_grid_stdlib_or_sat(
                        rows,
                        cols,
                        eps,
                        b_cells,
                        fill_all=fill_all,
                        forbid_self_touch=False,
                        solver_backend=solver_backend,
                    )
                session.record_solve(
                    bkey,
                    psig,
                    solutions_strict=s_strict if forbid_self_touch else -1,
                    solutions_loose=s_loose if forbid_self_touch else s_strict,
                    strict_capped=c_strict if forbid_self_touch else False,
                    loose_capped=c_loose if forbid_self_touch else c_strict,
                    max_nodes=150000,
                )
                if c_strict or s_strict != 1:
                    continue
                if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
                    continue

            puz = endpoints_to_grid(rows, cols, eps)
            lvl: dict[str, Any] = {
                "rows": rows,
                "cols": cols,
                "num_colors": len(eps),
                "fill_all": fill_all,
                "forbid_self_touch": forbid_self_touch,
                "puzzle": puz,
                "solutions": [sol_2d],
                "bridges": bridges_to_json(b_cells, cols),
                "bridge_colors": bridge_colors,
            }
            ckey = canonical_corpus_dedupe_key(lvl)
            if ckey in seen_ckeys or session.has_emitted(ckey):
                continue
            seen_ckeys.add(ckey)
            session.record_emitted(ckey)
            levels.append(lvl)
        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, seen_ckeys)
        return levels
    finally:
        if owns:
            session.close()


# =============================================================================
# SUBCOMMAND RUNNERS
# =============================================================================


def run_grid(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run classic 2D grid generation (+ walls, warps, links, bridges, partial)."""
    if int(opts.get("bridges") or 0) > 0:
        return _run_bridges_grid(opts)

    fill_all = bool(opts.get("fill_all", True))
    # Use CEGAR partial-fill generator when fill_all=False and SAT is available, unless walls/warps/links set.
    if (
        not fill_all
        and sat_available()
        and str(opts.get("wall_mode", "none")).lower() == "none"
        and str(opts.get("warp_mode", "none")).lower() == "none"
        and str(opts.get("link_mode", "none")).lower() == "none"
        and str(opts.get("solver", "auto")).lower() not in ("dfs", "backtrack", "cpsat")
        and bool(opts.get("cegar_partial", False))
    ):
        return run_mode({**opts, "variant": "partial"})

    cfg: dict[str, Any] = dict(opts.get("base_config") or {})
    key_map = {
        "rows": ("rows", 5),
        "cols": ("cols", 5),
        "num_colors": ("num_colors", "auto"),
        "color_sampling": ("color_sampling", "cycle"),
        "fill_all": ("fill_all", True),
        "forbid_self_touch": ("forbid_self_touch", True),
        "uniqueness": ("uniqueness", "unique"),
        "strict_unique": ("strict_unique", None),
        "min_path_len": ("min_path_len", 3),
        "max_path_len": ("max_path_len", None),
        "wall_mode": ("wall_mode", "none"),
        "wall_count": ("wall_count", None),
        "warp_mode": ("warp_mode", "none"),
        "warp_count": ("warp_count", None),
        "warp_step": ("warp_step", 30),
        "link_mode": ("link_mode", "none"),
        "link_count": ("link_count", None),
        "max_solutions_to_find": ("max_solutions_to_find", 2),
        "max_gen_attempts": ("max_gen_attempts", 50000000),
        "max_total_rolls": ("max_total_rolls", None),
        "max_seconds": ("max_seconds", None),
        "max_gen_nodes": ("max_gen_nodes", 200000),
        "max_solver_nodes": ("max_solver_nodes", 300000),
        "scale_node_budgets": ("scale_node_budgets", True),
        "flood_prune": ("flood_prune", True),
        "solver": ("solver", "auto"),
        "use_cache": ("use_cache", True),
        "cache_file": ("cache_file", "auto"),
        "stats_json": ("stats_json", None),
        "max_cache_streak": ("max_cache_streak", 20000),
        "workers": ("workers", None),
        "seed": ("seed", None),
        "rotate_seed": ("rotate_seed", True),
        "max_seed_rotations": ("max_seed_rotations", 8),
        "debug": ("debug", False),
    }
    for opt_k, (cfg_k, fallback) in key_map.items():
        if opt_k in opts and opts[opt_k] is not None:
            cfg[cfg_k] = opts[opt_k]
        elif opt_k in ("max_path_len", "wall_count", "warp_count", "link_count", "max_total_rolls", "max_seconds", "workers", "seed", "cache_file", "strict_unique", "stats_json") and opt_k in opts:
            cfg[cfg_k] = None
        else:
            cfg.setdefault(cfg_k, fallback)

    count_val = opts.get("count", opts.get("num_levels"))
    if count_val is not None:
        cfg["num_levels"] = int(count_val)
    else:
        cfg.setdefault("num_levels", 10)

    out_file = opts.get("output", opts.get("output_file"))
    if out_file is not None:
        cfg["output_file"] = str(out_file)

    session, owns = _open_runner_session(opts, f"grid-{cfg['rows']}x{cfg['cols']}")
    try:
        raw_stats_out = opts.get("stats_out")
        stats_out_arg = raw_stats_out if isinstance(raw_stats_out, dict) else None
        lvls = fg.generate_levels(
            cfg,
            existing_keys=opts.get("existing_keys"),
            ignore_cache_accepted=bool(opts.get("ignore_cache_accepted", False)),
            cache_session=session,
            stats_out=stats_out_arg,
        )
        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(
                session.pack_id, [canonical_corpus_dedupe_key(x) for x in lvls]
            )
        return lvls
    finally:
        if owns:
            session.close()


def _solve_masked_puzzle(
    rows: int,
    cols: int,
    eps: dict[int, tuple[Coord, Coord]],
    blocked: Sequence[int],
    *,
    fill_all: bool,
    forbid_self_touch: bool,
    solver_backend: str,
) -> tuple[list[list[list[int]]], int, bool]:
    use_sat = solver_backend == "sat" or (
        solver_backend == "auto" and sat_available() and rows * cols >= 36
    )
    if use_sat:
        return solve_puzzle_sat(
            rows,
            cols,
            eps,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=2,
            blocked=blocked,
        )
    return solve_puzzle(
        rows,
        cols,
        eps,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        max_solutions=2,
        max_nodes=120000,
        blocked=blocked,
    )


def run_shape(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run masked 2D grid shape or silhouette generation."""
    shape_raw = str(opts.get("shape", "donut")).strip().lower()
    mask_file = opts.get("mask_file")
    count = int(opts.get("count", 10))
    forbid_self_touch = bool(opts.get("forbid_self_touch", True))
    strict_unique = bool(opts.get("strict_unique", True))
    solver_backend = str(opts.get("solver", "auto")).lower()
    min_pl = int(opts.get("min_path_len", 3))

    session, owns = _open_runner_session(opts, f"shapes-{shape_raw}")
    try:
        seed = opts.get("seed")
        if seed is not None and bool(opts.get("rotate_seed", True)):
            seed = int(seed) + session.bump_run_count(f"shape:{shape_raw}")
        rng = random.Random(seed)
        levels: list[dict[str, Any]] = []
        seen_ckeys: set[str] = set()

        # Multi-preset party animals mode (`shape == "party-animals"` or comma-separated silhouettes).
        shape_names = (
            list(SILHOUETTE_PRESETS)
            if shape_raw in ("party-animals", "silhouettes", "all-silhouettes")
            else [s.strip() for s in shape_raw.split(",") if s.strip()]
        )

        if not mask_file and all(s in SILHOUETTE_PRESETS for s in shape_names):
            rows_opt = opts.get("rows")
            cols_opt = opts.get("cols")
            tries = 0
            max_tries = max(200, count * 60)
            while len(levels) < count and tries < max_tries:
                preset = shape_names[len(levels) % len(shape_names)]
                tries += 1
                rows = int(rows_opt) if rows_opt else (7 if tries % 3 == 1 else 8)
                cols = int(cols_opt) if cols_opt else rows
                cmin, cmax = _pick_graph_color_range(int(rows * cols * 0.72), opts.get("num_colors"), min_pl)
                nc = cmin + (tries % (cmax - cmin + 1))
                lvl = generate_silhouette_puzzle(
                    rows,
                    cols,
                    preset,
                    num_colors=nc,
                    rng=rng,
                    min_path_len=min_pl,
                    forbid_self_touch=forbid_self_touch,
                    max_attempts=60,
                    strict_unique=strict_unique,
                    cache=session,
                )
                if lvl is None:
                    continue
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                lvl["name"] = f"{preset.replace('_', ' ').title()} #{len(levels) + 1}"
                levels.append(lvl)
        else:
            rows = int(opts.get("rows") or (7 if shape_raw == "amoeba" else 6))
            cols = int(opts.get("cols") or rows)
            custom_blocked: list[int] | None = None
            if mask_file:
                text = Path(str(mask_file)).read_text(encoding="utf-8")
                custom_blocked = parse_silhouette_mask(text, rows, cols)

            bkey = grid_board_key(rows, cols, fill_all=True, mode="standard")
            tries = 0
            max_tries = max(250, count * 100)
            while len(levels) < count and tries < max_tries:
                tries += 1
                shape_name = shape_names[len(levels) % len(shape_names)]
                if custom_blocked is not None:
                    blocked = custom_blocked
                elif shape_name == "amoeba":
                    blocked = generate_amoeba_mask(rows, cols, rng=rng)
                elif shape_name in GRID_MASK_SHAPES:
                    blocked = generate_shape_mask(rows, cols, shape_name)
                else:
                    raise ValueError(f"Unknown shape preset: {shape_name!r}")

                active_n = rows * cols - len(blocked)
                cmin, cmax = _pick_graph_color_range(active_n, opts.get("num_colors"), min_pl)
                nc = cmin + (tries % (cmax - cmin + 1))
                part, _gn, _gc = generate_partition_shape(
                    rows,
                    cols,
                    nc,
                    blocked,
                    True,
                    forbid_self_touch,
                    rng,
                    min_path_len=min_pl,
                )
                if part is None:
                    continue
                sol, eps = part
                puz = endpoints_to_grid(rows, cols, eps)
                ok, _ = verify_solution_paths(
                    sol, puz, rows, cols, True, forbid_self_touch, blocked=blocked
                )
                if not ok:
                    continue
                psig = canonical_grid_puzzle_sig(rows, cols, eps, blocked=blocked)
                verdict, _, _ = session.evaluate_solve(
                    bkey,
                    psig,
                    uniqueness="unique",
                    forbid_self_touch=forbid_self_touch,
                    strict_unique=strict_unique,
                    max_solver_nodes=120000,
                )
                if verdict == "skip":
                    continue
                if verdict != "eligible":
                    sols, snodes, scapped = _solve_masked_puzzle(
                        rows,
                        cols,
                        eps,
                        blocked,
                        fill_all=True,
                        forbid_self_touch=forbid_self_touch,
                        solver_backend=solver_backend,
                    )
                    s_loose = -1
                    c_loose = False
                    if not scapped and len(sols) == 1 and strict_unique and forbid_self_touch:
                        lsols, lnodes, lcapped = _solve_masked_puzzle(
                            rows,
                            cols,
                            eps,
                            blocked,
                            fill_all=True,
                            forbid_self_touch=False,
                            solver_backend=solver_backend,
                        )
                        snodes += lnodes
                        s_loose = len(lsols)
                        c_loose = bool(lcapped)
                    session.record_solve(
                        bkey,
                        psig,
                        solutions_strict=len(sols) if forbid_self_touch else -1,
                        solutions_loose=s_loose if forbid_self_touch else len(sols),
                        strict_capped=bool(scapped) if forbid_self_touch else False,
                        loose_capped=c_loose if forbid_self_touch else bool(scapped),
                        max_nodes=max(120000, snodes),
                    )
                    if scapped or len(sols) != 1:
                        continue
                    if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
                        continue

                lvl = {
                    "rows": rows,
                    "cols": cols,
                    "num_colors": len(eps),
                    "fill_all": True,
                    "forbid_self_touch": forbid_self_touch,
                    "puzzle": puz,
                    "solutions": [sol],
                    "blocked": blocked_to_json(blocked, rows, cols),
                }
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                levels.append(lvl)

        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, seen_ckeys)
        return levels
    finally:
        if owns:
            session.close()


def _run_graph_boards(
    board_names: Sequence[str],
    opts: Mapping[str, Any],
    default_pack_id: str,
) -> list[dict[str, Any]]:
    count = int(opts.get("count", 10))
    fill_all = bool(opts.get("fill_all", True))
    forbid_self_touch = bool(opts.get("forbid_self_touch", True))
    strict_unique = bool(opts.get("strict_unique", False))
    min_pl = int(opts.get("min_path_len", 3))
    prefer_sat = str(opts.get("solver", "auto")).lower() != "dfs"

    for bname in board_names:
        if bname not in GRAPH_BOARD_BUILDERS:
            raise ValueError(f"Unknown graph/3D board {bname!r}. Run `flow-gen list` to inspect names.")

    session, owns = _open_runner_session(opts, default_pack_id)
    try:
        seed = opts.get("seed")
        if seed is not None and bool(opts.get("rotate_seed", True)):
            seed = int(seed) + session.bump_run_count(f"graph:{','.join(board_names)}")
        rng = random.Random(seed)
        boards = [GRAPH_BOARD_BUILDERS[bname]() for bname in board_names]
        levels: list[dict[str, Any]] = []
        seen_ckeys: set[str] = set()
        seen_hex: set[tuple[str, tuple[int, ...]]] = set()
        tries = 0
        max_tries = max(200, count * 80)

        while len(levels) < count and tries < max_tries:
            board = boards[len(levels) % len(boards)]
            tries += 1
            cmin, cmax = _pick_graph_color_range(board.num_cells, opts.get("num_colors"), min_pl)
            nc = cmin + (tries % (cmax - cmin + 1))

            if board.name.startswith("mobius3d"):
                res = generate_mobius_puzzle(
                    board,
                    num_colors=nc,
                    rng=rng,
                    fill_all=fill_all,
                    forbid_self_touch=forbid_self_touch,
                    min_path_len=min_pl,
                    max_attempts=60,
                    prefer_sat=prefer_sat,
                    cache=session,
                )
            elif (
                board.num_cells >= 50
                and fill_all
                and not board.required_edges
                and sat_available()
                and prefer_sat
            ):
                from openflow.large_boards import generate_unique_graph_puzzle_scramble

                res = generate_unique_graph_puzzle_scramble(
                    board,
                    nc,
                    rng,
                    forbid_self_touch=forbid_self_touch,
                    strict_unique=strict_unique,
                    min_path_len=min_pl,
                    steps=board.num_cells * 45,
                    cache=session,
                )
            else:
                res = generate_unique_graph_puzzle(
                    board,
                    nc,
                    rng,
                    fill_all=fill_all,
                    forbid_self_touch=forbid_self_touch,
                    strict_unique=strict_unique,
                    min_path_len=min_pl,
                    max_attempts=60,
                    prefer_sat=prefer_sat,
                    cache=session,
                )
            if res is None:
                continue
            sol, eps = res
            if board.name.startswith("hex-r"):
                rad = int(board.name.split("-r", 1)[1])
                ep_arr = [-1] * board.num_cells
                for c_id, (s, e) in eps.items():
                    ep_arr[s] = c_id
                    ep_arr[e] = c_id
                hkey = (board.name, canon_hex_d6(ep_arr, rad))
                if hkey in seen_hex:
                    continue
                seen_hex.add(hkey)

            lvl_dict = graph_level_to_pack_dict(
                board, sol, eps, fill_all=fill_all, forbid_self_touch=forbid_self_touch
            )
            ckey = canonical_corpus_dedupe_key(lvl_dict)
            if ckey in seen_ckeys or session.has_emitted(ckey):
                continue
            seen_ckeys.add(ckey)
            session.record_emitted(ckey)
            levels.append(lvl_dict)

        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, seen_ckeys)
        return levels
    finally:
        if owns:
            session.close()


def run_graph(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = str(opts.get("board", "hex-r3"))
    names = [s.strip() for s in raw.split(",") if s.strip()]
    return _run_graph_boards(names, opts, f"graph-{names[0]}")


def run_3d(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw = str(opts.get("mesh", "cube6-3"))
    names = [s.strip() for s in raw.split(",") if s.strip()]
    return _run_graph_boards(names, opts, f"3d-{names[0]}")


def run_knot(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run crossing knot generation (`celtic-knot`, `figure8-crossing-8`, `weave-overpass`, `both`)."""
    board_opt = str(opts.get("board", "both")).strip().lower()
    if board_opt == "weave-overpass":
        return _run_graph_boards(["weave-overpass"], opts, "weave-overpass")

    count = int(opts.get("count", 16))
    forbid_self_touch = bool(opts.get("forbid_self_touch", True))
    strict_unique = bool(opts.get("strict_unique", True))
    min_pl = int(opts.get("min_path_len", 3))

    specs: list[tuple[GraphBoard, list[tuple[int, int, int, int, int]], str]] = []
    if board_opt in ("celtic-knot", "both"):
        cb, cbr = build_celtic_knot_board()
        specs.append((cb, cbr, "Celtic Knot"))
    if board_opt in ("figure8-crossing-8", "figure8-crossing", "both"):
        fb, fbr = build_figure8_crossing_board(8)
        specs.append((fb, fbr, "Infinity Crossing"))
    if not specs:
        raise ValueError(f"Unknown knot board: {board_opt!r}")

    session, owns = _open_runner_session(opts, "celtic-knots")
    try:
        seed = opts.get("seed")
        if seed is not None and bool(opts.get("rotate_seed", True)):
            seed = int(seed) + session.bump_run_count(f"knot:{board_opt}")
        rng = random.Random(seed)
        levels: list[dict[str, Any]] = []
        seen_ckeys: set[str] = set()
        tries = 0
        max_tries = max(200, count * 60)
        while len(levels) < count and tries < max_tries:
            board, bridges, label = specs[len(levels) % len(specs)]
            tries += 1
            cmin, cmax = _pick_graph_color_range(board.num_cells, opts.get("num_colors") or "5-7", min_pl)
            nc = cmin + (tries % (cmax - cmin + 1))
            lvl = generate_graph_bridge_puzzle(
                board,
                bridges,
                num_colors=nc,
                rng=rng,
                min_path_len=min_pl,
                forbid_self_touch=forbid_self_touch,
                max_attempts=60,
                require_unique=True,
                strict_unique=strict_unique,
                require_distinct_crossing_colors=True,
                cache=session,
            )
            if lvl is None:
                continue
            ckey = canonical_corpus_dedupe_key(lvl)
            if ckey in seen_ckeys or session.has_emitted(ckey):
                continue
            seen_ckeys.add(ckey)
            session.record_emitted(ckey)
            lvl["name"] = f"{label} #{len(levels) + 1}"
            levels.append(lvl)

        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, seen_ckeys)
        return levels
    finally:
        if owns:
            session.close()


def run_voxel(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run multi-layer 3D voxel generation (`3x3x3`, `4x4x4`, or custom `LxHxW[,...]`)."""
    dims_raw = str(opts.get("dims", "3x3x3")).strip().lower()
    dim_specs: list[tuple[int, int, int]] = []
    for token in dims_raw.split(","):
        tok = token.strip()
        if not tok:
            continue
        parts = tok.split("x")
        if len(parts) != 3:
            raise ValueError(f"Voxel --dims must be LxHxW (e.g. 3x3x3), got {tok!r}")
        dim_specs.append((int(parts[0]), int(parts[1]), int(parts[2])))
    if not dim_specs:
        raise ValueError("At least one voxel dimension LxHxW is required")

    count = int(opts.get("count", 12))
    fill_all = bool(opts.get("fill_all", True))
    forbid_self_touch = bool(opts.get("forbid_self_touch", True))
    min_pl = int(opts.get("min_path_len", 3))
    prefer_sat = str(opts.get("solver", "auto")).lower() != "dfs"
    min_inter_opt = opts.get("min_interlayer")

    session, owns = _open_runner_session(opts, f"voxel-{dims_raw.replace(',', '_')}")
    try:
        seed = opts.get("seed")
        if seed is not None and bool(opts.get("rotate_seed", True)):
            seed = int(seed) + session.bump_run_count(f"voxel:{dims_raw}")
        rng = random.Random(seed)
        levels: list[dict[str, Any]] = []
        seen_ckeys: set[str] = set()
        seen_canon: set[tuple[int, int, int, tuple[int, ...]]] = set()
        tries = 0
        max_tries = max(200, count * 120)

        while len(levels) < count and tries < max_tries:
            layers, height, width = dim_specs[len(levels) % len(dim_specs)]
            tries += 1
            vol = layers * height * width
            default_colors = "11-14" if vol >= 60 else None
            cmin, cmax = _pick_graph_color_range(
                vol, opts.get("num_colors") or default_colors, min_pl
            )
            nc = cmin + (tries % (cmax - cmin + 1))
            min_inter = (
                int(min_inter_opt)
                if min_inter_opt is not None
                else (2 if vol <= 30 else min(5, nc))
            )
            lvl = generate_voxel_puzzle(
                layers=layers,
                height=height,
                width=width,
                num_colors=nc,
                rng=rng,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                min_path_len=min_pl,
                max_attempts=100,
                min_interlayer_colors=min_inter,
                prefer_sat=prefer_sat,
                cache=session,
            )
            if lvl is None:
                continue
            eps_flat = {
                int(c): (p[0][0] * width + p[0][1], p[1][0] * width + p[1][1])
                for c, p in lvl["endpoints"].items()
            }
            vkey = (layers, height, width, canon_voxel_puzzle(eps_flat, layers, height, width))
            ckey = canonical_corpus_dedupe_key(lvl)
            if vkey in seen_canon or ckey in seen_ckeys or session.has_emitted(ckey):
                continue
            seen_canon.add(vkey)
            seen_ckeys.add(ckey)
            session.record_emitted(ckey)
            levels.append(lvl)

        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, seen_ckeys)
        return levels
    finally:
        if owns:
            session.close()


def run_mode(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run rule-twist mode generation (`directed`, `numbered`, `mirror`, `prism`, `one-stroke`, `partial`)."""
    variant = str(opts.get("variant", "directed")).strip().lower().replace("_", "-")
    rows = int(opts.get("rows", 6))
    cols = int(opts.get("cols", 6))
    count = int(opts.get("count", 15))
    forbid_self_touch = bool(opts.get("forbid_self_touch", True))
    strict_unique = bool(opts.get("strict_unique", True))
    min_pl = int(opts.get("min_path_len", 3))

    session, owns = _open_runner_session(opts, f"{variant}-{rows}x{cols}")
    try:
        seed = opts.get("seed")
        if seed is not None and bool(opts.get("rotate_seed", True)):
            seed = int(seed) + session.bump_run_count(f"mode:{variant}:{rows}x{cols}")
        rng = random.Random(seed)
        levels: list[dict[str, Any]] = []
        seen_ckeys: set[str] = set()
        tries = 0
        max_tries = max(250, count * 120)

        if variant == "directed":
            cmin, cmax = parse_color_range(
                opts.get("num_colors") or "4-6", rows, cols, True, min_pl
            )
            min_arrows_opt = opts.get("min_arrows")
            max_arrows = int(opts.get("max_arrows") or 7)
            while len(levels) < count and tries < max_tries:
                tries += 1
                nc = cmin + (len(levels) % (cmax - cmin + 1))
                min_arrows = (
                    int(min_arrows_opt) if min_arrows_opt is not None else (3 + (len(levels) % 3))
                )
                lvl = generate_directed_puzzle(
                    rows,
                    cols,
                    nc,
                    rng=rng,
                    fill_all=True,
                    forbid_self_touch=forbid_self_touch,
                    min_path_len=min_pl,
                    min_arrows=min_arrows,
                    max_arrows=max_arrows,
                    require_arrows_for_uniqueness=True,
                    strict_unique=strict_unique,
                    max_attempts=40,
                    cache=session,
                )
                if lvl is None:
                    continue
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                tlv = encode_directed_edges_tlv(lvl["directed_edges"], rows, cols)
                lvl["extra_tlvs"] = [tlv]
                levels.append(lvl)

        elif variant == "numbered":
            cmin, cmax = parse_color_range(
                opts.get("num_colors") or "4-6", rows, cols, True, min_pl
            )
            mix_partial = opts.get("fill_all") is None
            while len(levels) < count and tries < max_tries:
                tries += 1
                use_fill = (
                    (len(levels) < (count + 1) // 2)
                    if mix_partial
                    else bool(opts.get("fill_all", True))
                )
                nc = cmin + (len(levels) % (cmax - cmin + 1))
                lvl = generate_numbered_puzzle(
                    rows,
                    cols,
                    nc,
                    rng=rng,
                    fill_all=use_fill,
                    forbid_self_touch=forbid_self_touch,
                    min_path_len=min_pl,
                    max_path_len=None if use_fill else 8,
                    require_hints_for_uniqueness=True,
                    strict_unique=strict_unique,
                    max_attempts=60,
                    cache=session,
                )
                if lvl is None:
                    continue
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                lvl["extra_tlvs"] = [encode_length_hints_tlv(lvl["length_hints"])]
                levels.append(lvl)

        elif variant == "mirror":
            axis_opt = opts.get("axis")
            axes = (int(axis_opt),) if axis_opt else VALID_MIRROR_AXES
            max_tries = max(400, count * 600)
            while len(levels) < count and tries < max_tries:
                axis = axes[len(levels) % len(axes)]
                tries += 1
                nc = 6 if (tries % 3 != 0) else 8
                if opts.get("num_colors") and str(opts["num_colors"]).lower() != "auto":
                    lo, _ = parse_color_range(opts["num_colors"], rows, cols, True, min_pl)
                    nc = lo if lo % 2 == 0 else lo + 1
                part = generate_partition_mirror(
                    rows=rows,
                    cols=cols,
                    num_colors=nc,
                    axis=axis,
                    fill_all=True,
                    forbid_self_touch=forbid_self_touch,
                    min_path_len=min_pl,
                    rng=rng,
                    max_nodes=8000,
                    require_midline_crossing=(axis == MIRROR_AXIS_ROT180),
                )
                if part is None:
                    continue
                sol, endpoints = part
                puz = endpoints_to_grid(rows, cols, endpoints)
                ok, _ = verify_mirror_solution(sol, puz, rows, cols, axis)
                if not ok:
                    continue
                bkey = grid_board_key(rows, cols, fill_all=True, mode=f"mirror_{axis}")
                psig = canonical_grid_puzzle_sig(rows, cols, endpoints, mirror_axis=axis)
                verdict, _, _ = session.evaluate_solve(
                    bkey,
                    psig,
                    uniqueness="unique",
                    forbid_self_touch=True,
                    strict_unique=strict_unique,
                    max_solver_nodes=50000,
                )
                if verdict == "skip":
                    continue
                if verdict != "eligible":
                    s1, _n1, h1 = solve_puzzle_mirror(
                        rows, cols, endpoints, axis=axis, fill_all=True, forbid_self_touch=True, max_solutions=2, max_nodes=50000
                    )
                    if h1 or len(s1) != 1:
                        session.record_solve(bkey, psig, solutions_strict=len(s1), strict_capped=bool(h1), max_nodes=50000)
                        continue
                    s_loose = -1
                    h2 = False
                    if strict_unique:
                        s2, _n2, h2 = solve_puzzle_mirror(
                            rows, cols, endpoints, axis=axis, fill_all=True, forbid_self_touch=False, max_solutions=2, max_nodes=50000
                        )
                        s_loose = len(s2)
                    session.record_solve(bkey, psig, solutions_strict=1, solutions_loose=s_loose, loose_capped=bool(h2), max_nodes=50000)
                    if strict_unique and (h2 or s_loose != 1):
                        continue
                from openflow.pack import TLV_MIRROR_AXIS

                lvl = {
                    "rows": rows,
                    "cols": cols,
                    "num_colors": nc,
                    "fill_all": True,
                    "forbid_self_touch": True,
                    "puzzle": puz,
                    "solutions": [sol],
                    "mirror_axis": axis,
                    "extra_tlvs": [(TLV_MIRROR_AXIS, encode_mirror_axis_tlv(axis))],
                }
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                levels.append(lvl)

        elif variant == "prism":
            cmin, cmax = parse_color_range(
                opts.get("num_colors") or "4-6", rows, cols, True, min_pl
            )
            min_prisms = int(opts.get("min_prisms") or 1)
            max_prisms = int(opts.get("max_prisms") or 3)
            while len(levels) < count and tries < max_tries:
                tries += 1
                nc = cmin + (tries % (cmax - cmin + 1))
                lvl = generate_prism_puzzle(
                    rows=rows,
                    cols=cols,
                    num_colors=nc,
                    rng=rng,
                    min_prisms=min_prisms,
                    max_prisms=max_prisms,
                    min_path_len=min_pl,
                    require_prism_disambiguation=True,
                    max_attempts=40,
                    cache=session,
                )
                if lvl is None:
                    continue
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                levels.append(lvl)

        elif variant == "one-stroke":
            cmin, cmax = parse_color_range(
                opts.get("num_colors") or "4-6", rows, cols, True, min_pl
            )
            while len(levels) < count and tries < max_tries:
                tries += 1
                nc = cmin + (tries % (cmax - cmin + 1))
                lvl = generate_one_stroke_puzzle(
                    rows=rows,
                    cols=cols,
                    num_colors=nc,
                    rng=rng,
                    fill_all=True,
                    forbid_self_touch=forbid_self_touch,
                    min_path_len=min_pl,
                    require_unique_without_walls=True,
                    max_attempts=40,
                    cache=session,
                )
                if lvl is None:
                    continue
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                levels.append(lvl)

        elif variant == "partial":
            if not sat_available():
                return run_grid({**opts, "fill_all": False, "cegar_partial": False})
            default_c = "4-5" if rows <= 6 else "6-8"
            cmin, cmax = parse_color_range(
                opts.get("num_colors") or default_c, rows, cols, False, min_pl
            )
            max_walls = int(opts.get("wall_count") or (8 if rows <= 6 else 12))
            while len(levels) < count and tries < max_tries:
                tries += 1
                nc = cmin + (tries % (cmax - cmin + 1))
                lvl = generate_partition_partial_unique(
                    rows,
                    cols,
                    nc,
                    rng,
                    min_occupancy=0.72,
                    max_occupancy=0.85,
                    max_walls=max_walls,
                    strict_unique=strict_unique,
                    cache=session,
                )
                if lvl is None:
                    continue
                ckey = canonical_corpus_dedupe_key(lvl)
                if ckey in seen_ckeys or session.has_emitted(ckey):
                    continue
                seen_ckeys.add(ckey)
                session.record_emitted(ckey)
                levels.append(lvl)
        else:
            raise ValueError(f"Unknown mode variant {variant!r} (expected one of {MODE_VARIANTS})")

        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, seen_ckeys)
        return levels
    finally:
        if owns:
            session.close()


def run_large(opts: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Run MCMC scramble large-board generators (`extreme-14x16`, `hex-r5`, `cube3d-4x4`, `rainbow-progression`)."""
    board_name = str(opts.get("board", "extreme-14x16")).strip().lower()
    count = int(opts.get("count", 12))
    seed = int(opts["seed"]) if opts.get("seed") is not None else 20260501

    session, owns = _open_runner_session(opts, board_name)
    try:
        if board_name == "hex-r5":
            if sat_available() and str(opts.get("solver", "auto")).lower() != "dfs":
                _, lvls = build_hex_r5_pack(count=count, seed=seed, cache=session)
            else:
                lvls = _run_graph_boards(["hex-r5"], {**opts, "cache_session": session}, "shapes-hex-r5")
        elif board_name == "cube3d-4x4":
            if sat_available() and str(opts.get("solver", "auto")).lower() != "dfs":
                _, lvls = build_cube3d_4x4_pack(count=count, seed=seed, cache=session)
            else:
                lvls = _run_graph_boards(["cube6-4"], {**opts, "cache_session": session}, "cube3d-4x4")
        elif board_name == "extreme-14x16":
            if sat_available() and str(opts.get("solver", "auto")).lower() != "dfs":
                per = max(1, (count + 2) // 3)
                _, all_lvls = build_extreme_14x16_pack(
                    per_size=per,
                    candidate_pool=max(per + 2, per * 2),
                    seed=seed,
                    cache=session,
                )
                lvls = all_lvls[:count]
            else:
                lvls = []
                sizes = ((14, 14), (15, 15), (16, 16))
                for idx, (r, c) in enumerate(sizes):
                    rem = count - len(lvls)
                    if rem <= 0:
                        break
                    share = rem if idx == len(sizes) - 1 else max(1, count // len(sizes))
                    lvls.extend(
                        run_grid(
                            {
                                **opts,
                                "rows": r,
                                "cols": c,
                                "count": share,
                                "seed": seed + idx,
                                "cache_session": session,
                            }
                        )
                    )
        elif board_name == "rainbow-progression":
            sizes = ((5, 5), (6, 6), (7, 7), (8, 8), (9, 9))
            lvls = []
            for idx, (r, c) in enumerate(sizes):
                rem = count - len(lvls)
                if rem <= 0:
                    break
                share = rem if idx == len(sizes) - 1 else max(1, (count + len(sizes) - 1 - idx) // (len(sizes) - idx))
                lvls.extend(
                    run_grid(
                        {
                            **opts,
                            "rows": r,
                            "cols": c,
                            "count": min(rem, share),
                            "seed": seed + idx * 100,
                            "cache_session": session,
                        }
                    )
                )
        else:
            raise ValueError(f"Unknown large board {board_name!r} (expected one of {LARGE_BOARDS})")

        if owns and session.replace_pack and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(
                session.pack_id, [canonical_corpus_dedupe_key(x) for x in lvls]
            )
        return lvls
    finally:
        if owns:
            session.close()


# =============================================================================
# DECLARATIVE GENERATOR REGISTRY
# =============================================================================


GENERATORS: dict[str, GeneratorSpec] = {
    "grid": GeneratorSpec(
        name="grid",
        category="grid",
        description="Classic 2D grids with optional walls, warps, links, bridges, or partial fill.",
        options=(
            OptionSpec("rows", ("--rows",), "int", 5, help="Grid row count."),
            OptionSpec("cols", ("--cols",), "int", 5, help="Grid column count."),
            OptionSpec("num_colors", ("--colors", "--num-colors"), "str", "auto", help="Color count or MIN-MAX."),
            OptionSpec("wall_mode", ("--wall-mode",), "str", "none", ("none", "random", "courtyard"), "Interior wall style."),
            OptionSpec("warp_mode", ("--warp-mode",), "str", "none", ("none", "horizontal", "vertical", "torus", "mobius", "klein", "edges", "progressive"), "Border warp topology."),
            OptionSpec("link_mode", ("--link-mode",), "str", "none", ("none", "pairs", "chain", "loop", "multi_loop", "single_line"), "Color-handoff link topology."),
            OptionSpec("bridges", ("--bridges",), "int", 0, help="Perpendicular crossing bridge count."),
        ),
        runner=run_grid,
    ),
    "shape": GeneratorSpec(
        name="shape",
        category="shape",
        description="Masked 2D grids (corners, donut, cross, diamond, lshape, amoeba, and silhouettes).",
        options=(
            OptionSpec("shape", ("--shape",), "str", "donut", (*ALL_SHAPE_NAMES, "party-animals"), "Shape or silhouette preset."),
            OptionSpec("rows", ("--rows",), "int", None, help="Grid row count."),
            OptionSpec("cols", ("--cols",), "int", None, help="Grid column count."),
            OptionSpec("mask_file", ("--mask-file",), "str", None, help="Custom ASCII or SVG mask file."),
        ),
        runner=run_shape,
    ),
    "graph": GeneratorSpec(
        name="graph",
        category="graph",
        description="2D polygonal graph boards (hex, ring, oval, tri, star, rhombic, figure8, capsule, trihex, quatrefoil).",
        options=(
            OptionSpec("board", ("--board",), "str", "hex-r3", GRAPH_2D_BOARDS, "Graph board name (or comma-separated list)."),
        ),
        runner=run_graph,
    ),
    "knot": GeneratorSpec(
        name="knot",
        category="knot",
        description="Over/under crossing knot boards (celtic-knot, figure8-crossing-8, weave-overpass).",
        options=(
            OptionSpec("board", ("--board",), "str", "both", KNOT_BOARDS, "Knot topology name."),
        ),
        runner=run_knot,
    ),
    "3d": GeneratorSpec(
        name="3d",
        category="3d",
        description="Rotatable 3D surface meshes (cubes, polyhedra, 3D torus, 3D Möbius strip).",
        options=(
            OptionSpec("mesh", ("--mesh",), "str", "cube6-3", MESH_3D_BOARDS, "3D mesh name (or comma-separated list)."),
        ),
        runner=run_3d,
    ),
    "voxel": GeneratorSpec(
        name="voxel",
        category="voxel",
        description="Multi-layer 3D interior voxel grids (3x3x3, 4x4x4, or custom LxHxW).",
        options=(
            OptionSpec("dims", ("--dims",), "str", "3x3x3", help="Voxel dimensions LxHxW (comma-separated allowed)."),
            OptionSpec("min_interlayer", ("--min-interlayer",), "int", None, help="Minimum colors spanning multiple Z layers."),
        ),
        runner=run_voxel,
    ),
    "mode": GeneratorSpec(
        name="mode",
        category="mode",
        description="Rule-twist modes (directed, numbered, mirror, prism, one-stroke, partial).",
        options=(
            OptionSpec("variant", ("variant",), "str", "directed", MODE_VARIANTS, "Rule-twist mode variant."),
            OptionSpec("rows", ("--rows",), "int", 6, help="Grid row count."),
            OptionSpec("cols", ("--cols",), "int", 6, help="Grid column count."),
        ),
        runner=run_mode,
    ),
    "large": GeneratorSpec(
        name="large",
        category="large",
        description="MCMC scramble large boards (extreme-14x16, hex-r5, cube3d-4x4, rainbow-progression).",
        options=(
            OptionSpec("board", ("--board",), "str", "extreme-14x16", LARGE_BOARDS, "Large board preset."),
        ),
        runner=run_large,
    ),
}


# =============================================================================
# FULL V1.0.0 + POST-1.0 CATALOG PRESET REGISTRY
# =============================================================================


def _build_presets() -> dict[str, PresetSpec]:
    specs: list[PresetSpec] = []

    # --- Tier A: 42 full v1.0.0 D4-verified grid packs (150 levels each) ---
    for n in (5, 6, 8, 10, 12, 15, 16):
        specs.append(
            PresetSpec(
                f"standard-{n}x{n}",
                f"Standard {n}x{n}",
                "A",
                150,
                "standard",
                ("standard", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n},
            )
        )
        specs.append(
            PresetSpec(
                f"courtyard-{n}x{n}",
                f"Courtyard {n}x{n}",
                "A",
                150,
                "walls",
                ("walls", "courtyard", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "wall_mode": "courtyard"},
            )
        )
        specs.append(
            PresetSpec(
                f"warps-h-{n}x{n}",
                f"Warps {n}x{n}",
                "A",
                150,
                "warps",
                ("warps", "progressive", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "warp_mode": "progressive"},
            )
        )

    for n in (5, 6, 8, 10, 12):
        specs.append(
            PresetSpec(
                f"warps-torus-{n}x{n}",
                f"Warps Torus {n}x{n}",
                "A",
                150,
                "warps",
                ("warps", "torus", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "warp_mode": "torus"},
            )
        )
        specs.append(
            PresetSpec(
                f"links-chain-{n}x{n}",
                f"Links Chain {n}x{n}",
                "A",
                150,
                "links",
                ("links", "chain", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "link_mode": "chain"},
            )
        )

    for n in (6, 8, 10, 12, 16):
        specs.append(
            PresetSpec(
                f"links-loop-{n}x{n}",
                f"Links Loop {n}x{n}",
                "A",
                150,
                "links",
                ("links", "loop", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "link_mode": "loop"},
            )
        )

    for n in (6, 8):
        specs.append(
            PresetSpec(
                f"links-2loop-{n}x{n}",
                f"Links 2-Loop {n}x{n}",
                "A",
                150,
                "links",
                ("links", "multi-loop", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "link_mode": "multi_loop"},
            )
        )
        specs.append(
            PresetSpec(
                f"links-line-{n}x{n}",
                f"Single Line {n}x{n}",
                "A",
                150,
                "links",
                ("links", "single-line", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "link_mode": "single_line"},
            )
        )
        specs.append(
            PresetSpec(
                f"bridges-{n}x{n}",
                f"Bridges {n}x{n}",
                "A",
                150,
                "bridges",
                ("bridges", f"{n}x{n}"),
                "grid",
                {"rows": n, "cols": n, "bridges": 1 if n == 6 else 2},
            )
        )

    # --- Tier B: 5 D4/grid shoe-ins expanded to >= 120 for v1.0.0 ---
    specs.extend(
        [
            PresetSpec(
                "warps-torus-16x16",
                "Warps Torus 16x16",
                "B",
                120,
                "warps",
                ("warps", "torus", "16x16"),
                "grid",
                {"rows": 16, "cols": 16, "warp_mode": "torus"},
            ),
            PresetSpec(
                "combined-walls-warps-6x6",
                "Courtyard + Warps (6x6)",
                "B",
                120,
                "walls",
                ("walls", "warps", "6x6"),
                "grid",
                {"rows": 6, "cols": 6, "wall_mode": "courtyard", "warp_mode": "progressive"},
            ),
            PresetSpec(
                "interval-5x8",
                "Interval (5x8)",
                "B",
                120,
                "standard",
                ("standard", "rectangular", "5x8"),
                "grid",
                {"rows": 5, "cols": 8},
            ),
            PresetSpec(
                "tower-9x4",
                "Tower (9x4)",
                "B",
                120,
                "standard",
                ("standard", "rectangular", "9x4"),
                "grid",
                {"rows": 9, "cols": 4},
            ),
            PresetSpec(
                "kids-4x4",
                "Kids Pack (4x4)",
                "B",
                120,
                "standard",
                ("kids", "4x4"),
                "grid",
                {"rows": 4, "cols": 4, "num_colors": "3-4", "min_path_len": 2, "max_cache_streak": 2500},
            ),
        ]
    )

    # --- Tier C: 16 novel/large teaser packs (emitted as *-sample in v1.0.0, promoted in 1.1+) ---
    specs.extend(
        [
            PresetSpec("celtic-knots", "Celtic & Infinity Knots", "C", 16, "bridges", ("celtic", "knots", "bridges"), "knot", {"board": "both"}),
            PresetSpec("cube3d-4x4", "3D Cube 4x4", "C", 12, "3d", ("cube3d", "rotatable", "large"), "large", {"board": "cube3d-4x4"}),
            PresetSpec("directed-6x6", "One-Way Arrows", "C", 20, "novel", ("directed", "arrows", "6x6"), "mode", {"variant": "directed", "rows": 6, "cols": 6}),
            PresetSpec("extreme-14x16", "Extreme 14x14-16x16", "C", 15, "standard", ("extreme", "large"), "large", {"board": "extreme-14x16"}),
            PresetSpec("mirror-6x6", "Mirror Symmetry", "C", 18, "novel", ("mirror", "symmetry", "6x6"), "mode", {"variant": "mirror", "rows": 6, "cols": 6}),
            PresetSpec("numbered-6x6", "Numbered Endpoints", "C", 20, "novel", ("numbered", "length-hints", "6x6"), "mode", {"variant": "numbered", "rows": 6, "cols": 6}),
            PresetSpec("one-stroke-6x6", "One-Stroke Challenge", "C", 15, "novel", ("one-stroke", "links", "6x6"), "mode", {"variant": "one-stroke", "rows": 6, "cols": 6}),
            PresetSpec("partial-6x6", "Partial Fill 6x6", "C", 15, "partial", ("partial", "6x6"), "mode", {"variant": "partial", "rows": 6, "cols": 6}),
            PresetSpec("partial-8x8", "Partial Fill 8x8", "C", 15, "partial", ("partial", "8x8"), "mode", {"variant": "partial", "rows": 8, "cols": 8}),
            PresetSpec("prism-6x6", "Color Prisms", "C", 15, "novel", ("prism", "6x6"), "mode", {"variant": "prism", "rows": 6, "cols": 6}),
            PresetSpec("rainbow-progression", "Rainbow Progression (5x5-9x9)", "C", 10, "standard", ("rainbow", "progression"), "large", {"board": "rainbow-progression"}),
            PresetSpec("shapes-amoeba-7x7", "Inkblot Amoeba (7x7)", "C", 10, "shapes", ("shapes", "amoeba", "7x7"), "shape", {"shape": "amoeba", "rows": 7, "cols": 7}),
            PresetSpec("shapes-hex-r3", "Hexes (Radius 3)", "C", 10, "shapes", ("hex", "shapes"), "graph", {"board": "hex-r3", "num_colors": "4-5"}),
            PresetSpec("shapes-hex-r4", "Hexes (Radius 4)", "C", 5, "shapes", ("hex", "shapes"), "graph", {"board": "hex-r4", "num_colors": "6-7"}),
            PresetSpec("shapes-hex-r5", "Hexes r=5", "C", 12, "shapes", ("hex", "large", "shapes"), "large", {"board": "hex-r5"}),
            PresetSpec("shapes-party-animals", "Party & Animal Shapes", "C", 21, "shapes", ("shapes", "silhouettes"), "shape", {"shape": "party-animals"}),
        ]
    )

    # --- Existing 17 `-sample` packs ---
    for sh in ("corners", "cross", "diamond", "donut", "lshape"):
        specs.append(
            PresetSpec(
                f"shapes-{sh}-6x6-sample",
                f"Shape {sh.title()} 6x6 (Sample)",
                "sample",
                5,
                "shapes",
                ("shapes", sh, "sample"),
                "shape",
                {"shape": sh, "rows": 6, "cols": 6},
            )
        )
    specs.extend(
        [
            PresetSpec("warps-klein-6x6-sample", "Klein 6x6 (Sample)", "sample", 5, "warps", ("warps", "klein", "sample"), "grid", {"rows": 6, "cols": 6, "warp_mode": "klein"}),
            PresetSpec("warps-mobius-6x6-sample", "Mobius 6x6 (Sample)", "sample", 5, "warps", ("warps", "mobius", "sample"), "grid", {"rows": 6, "cols": 6, "warp_mode": "mobius"}),
            PresetSpec("cube3d-sample", "3D Cube (Rotatable)", "sample", 5, "3d", ("3d", "cube3d", "sample"), "3d", {"mesh": "cube6-2"}),
            PresetSpec("cubes-sample", "3D Cubes (Sample)", "sample", 12, "3d", ("3d", "cubes", "sample"), "3d", {"mesh": "cube-3,cube-stacks,cubic-amoeba,triple-cube-2"}),
            PresetSpec("mobius3d-sample", "3D Möbius Strip", "sample", 15, "3d", ("3d", "mobius", "sample"), "3d", {"mesh": "mobius3d-10x3", "num_colors": "5-7"}),
            PresetSpec("shapes-extra-sample", "Shapes Extra (Sample)", "sample", 9, "shapes", ("shapes", "graph", "sample"), "graph", {"board": "oval-2x12,rhombic-4x4,star-6"}),
            PresetSpec("shapes-graph-sample", "Graph Shapes (Sample)", "sample", 12, "shapes", ("shapes", "graph", "sample"), "graph", {"board": "figure8-8,hex-r2,ring-3x8,tri-s5"}),
            PresetSpec("shapes-new-sample", "Capsule, Trihex & Quatrefoil", "sample", 9, "shapes", ("shapes", "graph", "sample"), "graph", {"board": "capsule-3-12,quatrefoil-overpass,trihex-13"}),
            PresetSpec("solids3d-sample", "3D Solids (Sample)", "sample", 12, "3d", ("3d", "polyhedra", "sample"), "3d", {"mesh": "cube6-3,dodecahedron,octa-s1,tetra-s1"}),
            PresetSpec("torus3d-sample", "3D Torus Donut (Sample)", "sample", 5, "3d", ("3d", "torus", "sample"), "3d", {"mesh": "torus3d-8x5", "num_colors": "5-6"}),
            PresetSpec("voxel3d-sample", "3D Voxel Layers", "sample", 12, "3d", ("3d", "voxel", "sample"), "voxel", {"dims": "3x3x3,4x4x4"}),
            PresetSpec("weave-overpass-sample", "Overpass Weave (Sample)", "sample", 5, "bridges", ("knots", "weave", "sample"), "knot", {"board": "weave-overpass"}),
        ]
    )

    return {spec.id: spec for spec in specs}


PRESETS: dict[str, PresetSpec] = _build_presets()


def resolve_preset(name: str) -> PresetSpec:
    """Resolve a preset by exact ID or `<tier_c_id>-sample` alias."""
    norm = normalize_pack_id(name)
    if norm in PRESETS:
        return PRESETS[norm]
    if norm.endswith("-sample"):
        stem = norm[: -len("-sample")]
        if stem in PRESETS:
            return PRESETS[stem]
    raise KeyError(f"Unknown preset {name!r}. Run `flow-gen list --category preset` to see all presets.")


def run_preset(name: str, overrides: Mapping[str, Any] | None = None) -> tuple[PresetSpec, list[dict[str, Any]]]:
    """Execute a named catalog preset with optional CLI overrides."""
    spec = resolve_preset(name)
    gen_spec = GENERATORS[spec.generator]
    merged: dict[str, Any] = {
        "count": spec.default_count,
        "replace_pack": True,
        **spec.params,
    }
    if overrides:
        for k, v in overrides.items():
            if v is not None:
                merged[k] = v
    return spec, gen_spec.runner(merged)
