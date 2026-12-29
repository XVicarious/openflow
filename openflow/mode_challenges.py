"""Challenge modes (TLV 0x89): One-Stroke single-chain challenge generator, verifier, and solver."""

from __future__ import annotations

import gzip
import random
import struct
from pathlib import Path

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
    normalize_pack_id,
)
from openflow.generators import generate_partition_links_single_line
from openflow.geometry import (
    Coord,
    build_grid_neighbors,
    canonical_endpoint_signature,
    endpoints_to_grid,
    normalize_blocked,
    normalize_links,
    normalize_walls,
    normalize_warps,
    verify_solution_paths,
    walls_to_json,
)
from openflow.pack import TLV_MODE, compute_fun_score, encode_pack_v2
from openflow.solvers import solve_puzzle

MODE_ONE_STROKE = 6
MODE_BLIND = 7
MODE_ZEN = 8
CHALLENGE_MODE_IDS: dict[str, int] = {
    "one_stroke": MODE_ONE_STROKE,
    "blind": MODE_BLIND,
    "zen": MODE_ZEN,
}


def encode_mode_tlv(mode_id: int) -> bytes:
    """Encode TLV_MODE (0x89) as a single unsigned byte."""
    if isinstance(mode_id, bool) or not (0 <= mode_id <= 255):
        raise ValueError(f"Invalid mode_id: {mode_id!r}")
    return bytes((int(mode_id),))


def decode_mode_tlv(payload: bytes) -> int:
    """Decode TLV_MODE (0x89) payload to its uint8 mode ID."""
    if len(payload) != 1:
        raise ValueError(f"Invalid TLV_MODE payload length: {len(payload)}")
    (mode_id,) = struct.unpack("<B", payload)
    return int(mode_id)


def _validate_link_chain(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    links: object,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[bool, str, dict[int, int], list[int]]:
    """Validate that endpoints + links form 1 connected chain across all colors.

    Returns (ok, reason, link_partner_map, outer_endpoints).
    """
    num_colors = len(endpoints)
    if num_colors < 1:
        return False, "no_colors", {}, []

    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    nbrs_sets = tuple(frozenset(ns) for ns in nbrs)

    ep_to_color: dict[int, int] = {}
    color_eps: dict[int, tuple[int, int]] = {}
    for col, ((r1, c1), (r2, c2)) in endpoints.items():
        u1 = r1 * cols + c1
        u2 = r2 * cols + c2
        if u1 in blocked_set or u2 in blocked_set:
            return False, f"endpoint_blocked_color_{col}", {}, []
        ep_to_color[u1] = col
        ep_to_color[u2] = col
        color_eps[col] = (u1, u2)

    link_list = normalize_links(links, rows, cols)
    expected_links = num_colors - 1
    if len(link_list) != expected_links:
        return False, f"bad_link_count:{len(link_list)}!=expected_{expected_links}", {}, []

    link_partner: dict[int, int] = {}
    color_adj: dict[int, list[int]] = {c: [] for c in endpoints}
    for u, v in link_list:
        cu = ep_to_color.get(u)
        cv = ep_to_color.get(v)
        if cu is None or cv is None or cu == cv:
            return False, f"invalid_link_endpoints@{u}-{v}", {}, []
        if v not in nbrs_sets[u]:
            return False, f"link_not_adjacent@{u}-{v}", {}, []
        if u in link_partner or v in link_partner:
            return False, f"endpoint_multiple_links@{u}-{v}", {}, []
        link_partner[u] = v
        link_partner[v] = u
        color_adj[cu].append(cv)
        color_adj[cv].append(cu)

    # Color link graph must be a single simple path (1 connected component, deg <= 2).
    if any(len(adj) > 2 for adj in color_adj.values()):
        return False, "color_link_branching", {}, []

    outer_eps = sorted(ep for ep in ep_to_color if ep not in link_partner)
    if len(outer_eps) != 2:
        return False, f"bad_outer_endpoint_count:{len(outer_eps)}", {}, []

    # Verify full color-chain connectivity starting from outer_eps[0]'s color.
    start_color = ep_to_color[outer_eps[0]]
    seen_colors = {start_color}
    stack = [start_color]
    while stack:
        cur = stack.pop()
        for nxt in color_adj[cur]:
            if nxt not in seen_colors:
                seen_colors.add(nxt)
                stack.append(nxt)
    if len(seen_colors) != num_colors:
        return False, "disconnected_color_chain", {}, []

    return True, "ok", link_partner, outer_eps


def _find_color_hamiltonian_path(
    c_adj: dict[int, list[int]],
    start: int,
    end: int,
    forbid_self_touch: bool,
) -> list[int] | None:
    """Find a Hamiltonian path from start to end covering all cells in c_adj."""
    n = len(c_adj)
    if start not in c_adj or end not in c_adj:
        return None
    if start == end:
        return [start] if n == 1 else None

    # Fast exact walk when degrees are strictly path-like (always true if forbid_self_touch).
    is_simple = (
        len(c_adj[start]) == 1
        and len(c_adj[end]) == 1
        and all(len(adj_u) == 2 for u, adj_u in c_adj.items() if u != start and u != end)
    )
    if is_simple:
        prev = -1
        curr = start
        seg = [curr]
        seen = {curr}
        while curr != end:
            nxts = [v for v in c_adj[curr] if v != prev]
            if len(nxts) != 1:
                return None
            nxt = nxts[0]
            if nxt in seen:
                return None
            seen.add(nxt)
            seg.append(nxt)
            prev, curr = curr, nxt
        return seg if len(seg) == n else None

    if forbid_self_touch:
        return None

    # Fallback bounded DFS for self-touching paths (forbid_self_touch=False).
    path = [start]
    seen = {start}

    def dfs(u: int) -> bool:
        if len(path) == n:
            return u == end
        for v in c_adj[u]:
            if v in seen:
                continue
            if v == end and len(path) + 1 != n:
                continue
            seen.add(v)
            path.append(v)
            if dfs(v):
                return True
            path.pop()
            seen.remove(v)
        return False

    return path if dfs(start) else None


def trace_one_stroke_path(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    links: object,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> list[int] | None:
    """Trace the single continuous stroke from one outer endpoint to the other.

    Returns the ordered flat cell list if valid, or None if no single continuous stroke exists.
    """
    if len(sol) != rows or len(puzzle) != rows:
        return None
    if any(len(row) != cols for row in sol) or any(len(row) != cols for row in puzzle):
        return None

    ep_lists: dict[int, list[Coord]] = {}
    for r in range(rows):
        for c in range(cols):
            v = puzzle[r][c]
            if v >= 0:
                ep_lists.setdefault(v, []).append((r, c))
    if any(len(pts) != 2 for pts in ep_lists.values()):
        return None
    endpoints: dict[int, tuple[Coord, Coord]] = {
        col: (pts[0], pts[1]) for col, pts in ep_lists.items()
    }

    ok, _reason, link_partner, outer_eps = _validate_link_chain(
        rows, cols, endpoints, links, walls=walls, warps=warps, blocked=blocked
    )
    if not ok:
        return None

    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)

    # Precompute cells per color.
    color_cells: dict[int, set[int]] = {}
    for r in range(rows):
        for c in range(cols):
            v = sol[r][c]
            if v >= 0:
                color_cells.setdefault(v, set()).add(r * cols + c)

    stroke: list[int] = []
    visited_cells: set[int] = set()
    visited_colors: set[int] = set()

    cur_start = outer_eps[0]
    while True:
        r0, c0 = divmod(cur_start, cols)
        col = puzzle[r0][c0]
        if col < 0 or col in visited_colors or sol[r0][c0] != col:
            return None
        visited_colors.add(col)

        c_set = color_cells.get(col)
        if not c_set:
            return None
        (er1, ec1), (er2, ec2) = endpoints[col]
        e1, e2 = er1 * cols + ec1, er2 * cols + ec2
        target_end = e2 if cur_start == e1 else e1

        c_adj = {u: [v for v in nbrs[u] if v in c_set] for u in c_set}
        seg = _find_color_hamiltonian_path(c_adj, cur_start, target_end, forbid_self_touch)
        if seg is None:
            return None
        for cell in seg:
            if cell in visited_cells:
                return None
            visited_cells.add(cell)
            stroke.append(cell)

        nxt_start = link_partner.get(target_end)
        if nxt_start is None:
            if target_end != outer_eps[1]:
                return None
            break
        cur_start = nxt_start

    if len(visited_colors) != len(endpoints):
        return None
    return stroke


def verify_one_stroke_solution(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    links: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[bool, str]:
    """Verify that a solution satisfies Flow rules AND forms 1 continuous linked stroke."""
    ok, reason = verify_solution_paths(
        sol,
        puzzle,
        rows,
        cols,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        walls=walls,
        warps=warps,
        links=links,
        blocked=blocked,
    )
    if not ok:
        return False, reason

    ep_lists: dict[int, list[Coord]] = {}
    for r in range(rows):
        for c in range(cols):
            v = puzzle[r][c]
            if v >= 0:
                ep_lists.setdefault(v, []).append((r, c))
    endpoints: dict[int, tuple[Coord, Coord]] = {
        col: (pts[0], pts[1]) for col, pts in ep_lists.items()
    }

    chain_ok, chain_reason, _partners, _outers = _validate_link_chain(
        rows, cols, endpoints, links, walls=walls, warps=warps, blocked=blocked
    )
    if not chain_ok:
        return False, chain_reason

    stroke = trace_one_stroke_path(
        sol,
        puzzle,
        rows,
        cols,
        links,
        forbid_self_touch=forbid_self_touch,
        walls=walls,
        warps=warps,
        blocked=blocked,
    )
    if stroke is None:
        return False, "not_single_continuous_stroke"

    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    occupied = sum(1 for row in sol for v in row if v >= 0)
    if len(stroke) != occupied:
        return False, f"stroke_length_mismatch:{len(stroke)}!={occupied}"
    if fill_all and len(stroke) != rows * cols - len(blocked_set):
        return False, "stroke_does_not_fill_board"

    return True, "ok"


def solve_one_stroke_puzzle(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    links: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve a One-Stroke Challenge puzzle and verify every solution is a single continuous stroke."""
    chain_ok, _reason, _partners, _outers = _validate_link_chain(
        rows, cols, endpoints, links, walls=walls, warps=warps, blocked=blocked
    )
    if not chain_ok:
        return [], 0, False

    sols, nodes, hit_limit = solve_puzzle(
        rows,
        cols,
        endpoints,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        max_solutions=max_solutions,
        max_nodes=max_nodes,
        walls=walls,
        warps=warps,
        blocked=blocked,
    )
    puzzle = endpoints_to_grid(rows, cols, endpoints)
    valid: list[list[list[int]]] = []
    for sol in sols:
        ok, _r = verify_one_stroke_solution(
            sol,
            puzzle,
            rows,
            cols,
            links,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            walls=walls,
            warps=warps,
            blocked=blocked,
        )
        if ok:
            valid.append(sol)
    return valid, nodes, hit_limit


def generate_one_stroke_puzzle(
    rows: int,
    cols: int,
    num_colors: int,
    rng: random.Random,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    min_path_len: int = 3,
    max_path_len: int | None = None,
    rounds: int | None = None,
    require_unique_without_walls: bool = True,
    max_attempts: int = 200,
    cache: CacheSession | None = None,
) -> dict | None:
    """Generate a strictly unique One-Stroke Challenge level built on generate_partition_links_single_line."""
    bkey = (
        grid_board_key(
            rows,
            cols,
            fill_all=fill_all,
            mode="one_stroke",
            extra=f"nw={int(require_unique_without_walls)}",
        )
        if cache is not None
        else b""
    )
    for _ in range(max_attempts):
        part, sl_walls, sl_links, _steps, _capped = generate_partition_links_single_line(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            rounds=rounds,
        )
        if part is None or len(sl_links) != num_colors - 1:
            continue
        sol, endpoints = part
        puzzle = endpoints_to_grid(rows, cols, endpoints)

        ok, _reason = verify_one_stroke_solution(
            sol,
            puzzle,
            rows,
            cols,
            sl_links,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            walls=sl_walls,
        )
        if not ok:
            continue

        psig = (
            canonical_grid_puzzle_sig(
                rows, cols, endpoints, walls=sl_walls, links=sl_links
            )
            if cache is not None
            else b""
        )
        need_solve = True
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=True,
                strict_unique=True,
                max_solver_nodes=60000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols_strict, _n1, h1 = solve_one_stroke_puzzle(
                rows,
                cols,
                endpoints,
                sl_links,
                fill_all=fill_all,
                forbid_self_touch=True,
                max_solutions=2,
                max_nodes=60000,
                walls=sl_walls,
            )
            if h1 or len(sols_strict) != 1 or sols_strict[0] != sol:
                if cache is not None:
                    cache.record_solve(
                        bkey,
                        psig,
                        solutions_strict=len(sols_strict),
                        strict_capped=bool(h1),
                        max_nodes=60000,
                    )
                continue

            sols_loose, _n2, h2 = solve_one_stroke_puzzle(
                rows,
                cols,
                endpoints,
                sl_links,
                fill_all=fill_all,
                forbid_self_touch=False,
                max_solutions=2,
                max_nodes=60000,
                walls=sl_walls,
            )
            if h2 or len(sols_loose) != 1:
                if cache is not None:
                    cache.record_solve(
                        bkey,
                        psig,
                        solutions_strict=1,
                        solutions_loose=len(sols_loose),
                        loose_capped=bool(h2),
                        max_nodes=60000,
                    )
                continue

            if require_unique_without_walls:
                sols_nowalls, _n3, h3 = solve_one_stroke_puzzle(
                    rows,
                    cols,
                    endpoints,
                    sl_links,
                    fill_all=fill_all,
                    forbid_self_touch=True,
                    max_solutions=2,
                    max_nodes=60000,
                    walls=None,
                )
                if h3 or len(sols_nowalls) != 1:
                    if cache is not None:
                        cache.record_solve(
                            bkey,
                            psig,
                            solutions_strict=2 if len(sols_nowalls) > 1 else 0,
                            strict_capped=bool(h3),
                            max_nodes=60000,
                        )
                    continue

            if cache is not None:
                cache.record_solve(
                    bkey,
                    psig,
                    solutions_strict=1,
                    solutions_loose=1,
                    max_nodes=60000,
                )

        lvl: dict = {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": fill_all,
            "forbid_self_touch": forbid_self_touch,
            "puzzle": puzzle,
            "solutions": [sol],
            "endpoints": {
                str(c): [[p1[0], p1[1]], [p2[0], p2[1]]] for c, (p1, p2) in endpoints.items()
            },
            "links": walls_to_json(sl_links, cols),
            "extra_tlvs": [(TLV_MODE, encode_mode_tlv(MODE_ONE_STROKE))],
        }
        if sl_walls:
            lvl["walls"] = walls_to_json(sl_walls, cols)
        return lvl
    return None


def generate_one_stroke_pack(
    output_path: Path,
    count: int = 15,
    rows: int = 6,
    cols: int = 6,
    seed: int = 20260403,
    title: str = "One-Stroke Challenge",
    cache: CacheSession | None = None,
) -> list[dict]:
    """Generate and write a verified FLPK v2 One-Stroke Challenge pack."""
    rng = random.Random(seed)
    levels: list[dict] = []
    seen_sigs: set[bytes | str] = set()
    color_cycle = [4, 5, 6, 5, 6]
    owns_cache = cache is None
    session = (
        cache
        if cache is not None
        else CacheSession(pack_id=normalize_pack_id(output_path), replace_pack=True)
    )
    try:
        attempts = 0
        max_attempts = count * 80
        while len(levels) < count and attempts < max_attempts:
            num_colors = color_cycle[attempts % len(color_cycle)]
            attempts += 1
            lvl = generate_one_stroke_puzzle(
                rows=rows,
                cols=cols,
                num_colors=num_colors,
                rng=rng,
                fill_all=True,
                forbid_self_touch=True,
                min_path_len=3,
                require_unique_without_walls=True,
                max_attempts=40,
                cache=session,
            )
            if lvl is None:
                continue
            eps: dict[int, tuple[Coord, Coord]] = {
                int(k): ((int(v[0][0]), int(v[0][1])), (int(v[1][0]), int(v[1][1])))
                for k, v in lvl["endpoints"].items()
            }
            sig = canonical_endpoint_signature(rows, cols, eps)
            ckey = canonical_corpus_dedupe_key(lvl)
            if sig in seen_sigs or session.has_emitted(ckey):
                continue
            seen_sigs.add(sig)
            session.record_emitted(ckey)
            levels.append(lvl)

        if len(levels) < count:
            raise RuntimeError(f"Only generated {len(levels)}/{count} One-Stroke Challenge levels")
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    levels.sort(key=compute_fun_score)
    raw = encode_pack_v2(levels, title=title, fill_all=True, forbid_self_touch=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(output_path, "wb", compresslevel=9) as f:
        f.write(raw)
    return levels
