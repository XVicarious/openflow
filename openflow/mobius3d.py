"""Rotatable 3D Möbius strip board builder, solver, generator, and FLPK v2 packer.

Runtime is pure stdlib; optional `python-sat` is used automatically when installed.
"""

from __future__ import annotations

import gzip
import math
import random
from pathlib import Path

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_graph_puzzle_sig,
    graph_board_key,
)
from openflow.graph_shapes import (
    GraphBoard,
    Point,
    export_graph_pack,
    generate_graph_puzzle,
    solve_graph_puzzle_sat,
    verify_graph_solution,
)
from openflow.pack import _compute_v2_level_fun_score, decode_pack, encode_pack_v2
from openflow.solvers import sat_available


def _r4(val: float) -> float:
    r = round(val, 4)
    return 0.0 if r == 0.0 else r


def _r5(val: float) -> float:
    r = round(val, 5)
    return 0.0 if r == 0.0 else r


def _mobius_point(
    u_idx: int,
    v_idx: int,
    u_segs: int,
    v_segs: int,
    R: float,
    half_w: float,
) -> tuple[float, float, float]:
    """Return a 3D point on the Möbius strip rounded to 4 decimals.

    At the half-twist seam `u_idx == u_segs`, uses `theta = 0.0` and
    `half_theta = math.pi` so that `pt(u_segs, v) == pt(0, v_segs - v)`
    to exact 4-decimal equality.
    """
    if u_idx == u_segs:
        theta = 0.0
        half_theta = math.pi
    else:
        theta = 2.0 * math.pi * u_idx / u_segs
        half_theta = 0.5 * theta
    # Symmetric parameterization around v_segs / 2 guarantees t(v_segs - v) == -t(v).
    t = half_w * ((2 * v_idx - v_segs) / v_segs)
    rr = R + t * math.cos(half_theta)
    x = rr * math.cos(theta)
    y = t * math.sin(half_theta)
    z = rr * math.sin(theta)
    return (_r4(x), _r4(y), _r4(z))


def build_mobius3d_board(
    u_segs: int = 10,
    v_segs: int = 3,
    R: float = 1.12,
    half_w: float = 0.42,
) -> GraphBoard:
    """Build a rotatable 3D Möbius strip `GraphBoard` of `u_segs * v_segs` quad cells.

    - Half-twist seam: `(u_segs - 1, v) <-> (0, v_segs - 1 - v)` along `u` with exact
      4-decimal vertex matching (`pt(u_segs, v) == pt(0, v_segs - v)`).
    - Open single boundary across `v` (`0 <= v < v_segs`).
    - Sets `mesh3d = {"polys3d": polys3d, "normals3d": normals3d, "doubleSided": True}`.
    """
    if u_segs < 3:
        raise ValueError(f"u_segs must be >= 3, got {u_segs}")
    if v_segs < 1:
        raise ValueError(f"v_segs must be >= 1, got {v_segs}")
    if R <= 0.0 or half_w <= 0.0:
        raise ValueError(f"R and half_w must be positive, got R={R}, half_w={half_w}")

    polys3d: list[list[list[float]]] = []
    normals3d: list[list[float]] = []
    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    face_ids: list[int] = []
    edges: set[tuple[int, int]] = set()
    edge_kinds_map: dict[tuple[int, int], int] = {}

    for u in range(u_segs):
        for v in range(v_segs):
            idx = u * v_segs + v
            p0 = _mobius_point(u, v, u_segs, v_segs, R, half_w)
            p1 = _mobius_point(u + 1, v, u_segs, v_segs, R, half_w)
            p2 = _mobius_point(u + 1, v + 1, u_segs, v_segs, R, half_w)
            p3 = _mobius_point(u, v + 1, u_segs, v_segs, R, half_w)
            verts = [p0, p1, p2, p3]

            # Area-weighted quad normal via diagonal cross product (p2 - p0) x (p3 - p1).
            d1x, d1y, d1z = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            d2x, d2y, d2z = p3[0] - p1[0], p3[1] - p1[1], p3[2] - p1[2]
            nx = d1y * d2z - d1z * d2y
            ny = d1z * d2x - d1x * d2z
            nz = d1x * d2y - d1y * d2x
            nlen = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nx, ny, nz = nx / nlen, ny / nlen, nz / nlen

            polys3d.append([[p[0], p[1], p[2]] for p in verts])
            normals3d.append([_r5(nx), _r5(ny), _r5(nz)])
            face_ids.append(u % 3)

            # Mild 2D placeholder projection centered inside the 600x600 viewbox.
            pts2 = [
                (
                    round(300.0 + p[0] * 140.0, 2),
                    round(300.0 - (p[1] * 0.85 + p[2] * 0.35) * 140.0, 2),
                )
                for p in verts
            ]
            raw_polys.append(pts2)
            raw_centers.append(
                (
                    round(sum(pt[0] for pt in pts2) / 4.0, 2),
                    round(sum(pt[1] for pt in pts2) / 4.0, 2),
                )
            )

            # Adjacency along u with half-twist seam at u == u_segs - 1.
            if u + 1 < u_segs:
                u_next = (u + 1) * v_segs + v
            else:
                u_next = v_segs - 1 - v
            eu = (min(idx, u_next), max(idx, u_next))
            edges.add(eu)
            edge_kinds_map[eu] = 2

            # Adjacency across v (open boundary 0 <= v < v_segs, no wrap).
            if v + 1 < v_segs:
                v_next = u * v_segs + (v + 1)
                ev = (min(idx, v_next), max(idx, v_next))
                edges.add(ev)
                edge_kinds_map[ev] = 2

    sorted_edges = tuple(sorted(edges))
    n = len(polys3d)
    adj_lists: list[list[int]] = [[] for _ in range(n)]
    for a, b in sorted_edges:
        adj_lists[a].append(b)
        adj_lists[b].append(a)

    return GraphBoard(
        name=f"mobius3d-{u_segs}x{v_segs}",
        polygons=tuple(tuple(p) for p in raw_polys),
        centers=tuple(raw_centers),
        edges=sorted_edges,
        adj=tuple(tuple(sorted(ns)) for ns in adj_lists),
        viewbox=(600.0, 600.0),
        face_ids=tuple(face_ids),
        edge_kinds=tuple(edge_kinds_map.get(e, 2) for e in sorted_edges),
        mesh3d={"polys3d": polys3d, "normals3d": normals3d, "doubleSided": True},
    )


def mobius_seam_edges(u_segs: int = 10, v_segs: int = 3) -> list[tuple[int, int]]:
    """Return sorted undirected edge pairs crossing the Möbius half-twist seam."""
    out: list[tuple[int, int]] = []
    for v in range(v_segs):
        a = (u_segs - 1) * v_segs + v
        b = v_segs - 1 - v
        out.append((min(a, b), max(a, b)))
    return sorted(out)


def canon_mobius_puzzle(
    endpoints: dict[int, tuple[int, int]],
    u_segs: int = 10,
    v_segs: int = 3,
) -> tuple[int, ...]:
    """Canonicalize a Möbius puzzle under all `4 * u_segs` strip symmetries + color relabeling."""
    n = u_segs * v_segs
    base = [-1] * n
    for c, (s, e) in endpoints.items():
        base[s] = c
        base[e] = c

    best: list[int] | None = None
    for rev in (False, True):
        for shift in range(2 * u_segs):
            remap: dict[int, int] = {}
            nxt = 0
            cand: list[int] = []
            for u in range(u_segs):
                for v in range(v_segs):
                    u_src = (u_segs - 1 - u) if rev else u
                    tot = u_src + shift
                    wraps, u_map = divmod(tot, u_segs)
                    v_map = (v_segs - 1 - v) if (wraps % 2 == 1) else v
                    val = base[u_map * v_segs + v_map]
                    if val < 0:
                        cand.append(-1)
                    else:
                        rv = remap.get(val)
                        if rv is None:
                            rv = nxt
                            remap[val] = nxt
                            nxt += 1
                        cand.append(rv)
            if best is None or cand < best:
                best = cand
    assert best is not None
    return tuple(best)


def solve_mobius_puzzle_dfs(
    board: GraphBoard,
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 200000,
) -> tuple[list[list[int]], int, bool]:
    """Pure-stdlib DFS solver for any `GraphBoard` (used when `pysat` is unavailable)."""
    n = board.num_cells
    adj = board.adj
    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    if num_colors == 0:
        return ([[-1] * n] if not fill_all else []), 0, False

    grid = [-1] * n
    heads = [0] * num_colors
    goals = [0] * num_colors
    done = [False] * num_colors
    for ci, orig_c in enumerate(orig_colors):
        s, e = endpoints[orig_c]
        grid[s] = ci
        grid[e] = ci
        heads[ci] = s
        goals[ci] = e

    rem = n - 2 * num_colors
    active_count = num_colors
    visited = [0] * n
    stamp = 0
    solutions: list[list[int]] = []
    seen: set[tuple[int, ...]] = set()
    nodes = 0
    hit_limit = False

    def has_dead_end(last_placed: int) -> bool:
        nonlocal stamp
        if not fill_all:
            return False
        for i in range(n):
            if grid[i] != -1:
                continue
            deg = 0
            for ni in adj[i]:
                val = grid[ni]
                if val == -1:
                    deg += 1
                elif val >= 0 and not done[val] and (ni == heads[val] or ni == goals[val]):
                    deg += 1
            if deg < 2:
                return True
        if rem == 0:
            return False
        if last_placed >= 0:
            occ = 0
            for ni in adj[last_placed]:
                if grid[ni] != -1:
                    occ += 1
            if occ < 2 and len(adj[last_placed]) >= 4:
                return False
        stamp += 1
        cur_stamp = stamp
        for i in range(n):
            if grid[i] != -1 or visited[i] == cur_stamp:
                continue
            touches_active = False
            stack = [i]
            visited[i] = cur_stamp
            while stack:
                cur = stack.pop()
                for ni in adj[cur]:
                    val = grid[ni]
                    if val == -1:
                        if visited[ni] != cur_stamp:
                            visited[ni] = cur_stamp
                            stack.append(ni)
                    elif val >= 0 and not done[val] and (ni == heads[val] or ni == goals[val]):
                        touches_active = True
            if not touches_active:
                return True
        return False

    def dfs(last_placed: int) -> None:
        nonlocal nodes, hit_limit, rem, active_count
        if len(solutions) >= max_solutions or hit_limit:
            return
        nodes += 1
        if nodes > max_nodes:
            hit_limit = True
            return
        if active_count == 0:
            if fill_all and rem != 0:
                return
            sig = tuple(grid)
            if sig not in seen:
                seen.add(sig)
                solutions.append([-1 if v == -1 else orig_colors[v] for v in grid])
            return

        best_c = -1
        best_moves: list[int] = []
        best_len = 999
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            mv: list[int] = []
            for ni in adj[h]:
                if ni == g or grid[ni] == -1:
                    if forbid_self_touch:
                        bad = False
                        for ai in adj[ni]:
                            if ai != h and ai != g and grid[ai] == c:
                                bad = True
                                break
                        if bad:
                            continue
                    mv.append(ni)
            if not mv:
                return
            if len(mv) < best_len:
                best_len = len(mv)
                best_c = c
                best_moves = mv

        if has_dead_end(last_placed):
            return

        prev_head = heads[best_c]
        goal = goals[best_c]
        for ni in best_moves:
            if ni == goal:
                done[best_c] = True
                active_count -= 1
                heads[best_c] = goal
                dfs(-2)
                heads[best_c] = prev_head
                active_count += 1
                done[best_c] = False
            else:
                grid[ni] = best_c
                rem -= 1
                heads[best_c] = ni
                dfs(ni)
                heads[best_c] = prev_head
                rem += 1
                grid[ni] = -1
            if len(solutions) >= max_solutions or hit_limit:
                return

    dfs(-1)
    return solutions, nodes, hit_limit


def solve_mobius_puzzle(
    board: GraphBoard,
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    prefer_sat: bool = True,
    max_nodes: int = 200000,
) -> tuple[list[list[int]], bool]:
    """Solve a Möbius `GraphBoard` puzzle via `python-sat` (if available) or pure-stdlib DFS."""
    if prefer_sat and sat_available():
        return solve_graph_puzzle_sat(
            board,
            endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
        )
    sols, _nodes, hit_limit = solve_mobius_puzzle_dfs(
        board,
        endpoints,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        max_solutions=max_solutions,
        max_nodes=max_nodes,
    )
    return sols, hit_limit


def generate_mobius_puzzle(
    board: GraphBoard,
    num_colors: int,
    rng: random.Random,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    min_path_len: int = 3,
    max_attempts: int = 300,
    u_segs: int = 10,
    v_segs: int = 3,
    require_seam_crossing: bool = True,
    prefer_sat: bool = True,
    cache: CacheSession | None = None,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Generate a verified, uniquely-solvable puzzle on a Möbius `GraphBoard`."""
    seam = mobius_seam_edges(u_segs, v_segs) if require_seam_crossing and board.num_cells == u_segs * v_segs else []
    bkey = (
        graph_board_key(board.name, board.num_cells, board.edges, fill_all=fill_all, mode="mobius3d")
        if cache is not None
        else b""
    )
    for _ in range(max_attempts):
        res = generate_graph_puzzle(
            board,
            num_colors=num_colors,
            forbid_self_touch=forbid_self_touch,
            rng=rng,
            min_path_len=min_path_len,
        )
        if res is None:
            continue
        sol, eps = res
        if seam and not any(sol[a] >= 0 and sol[a] == sol[b] for a, b in seam):
            continue
        ok, _msg = verify_graph_solution(
            board,
            sol,
            eps,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
        )
        if not ok:
            continue
        psig = (
            canonical_graph_puzzle_sig(
                board.num_cells,
                eps,
                symmetry_key=canon_mobius_puzzle(eps, u_segs=u_segs, v_segs=v_segs)
                if board.num_cells == u_segs * v_segs
                else None,
            )
            if cache is not None
            else b""
        )
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=False,
                max_solver_nodes=200000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                return sol, eps
        sols, hit_limit = solve_mobius_puzzle(
            board,
            eps,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=2,
            prefer_sat=prefer_sat,
        )
        if cache is not None:
            cache.record_solve(
                bkey,
                psig,
                solutions_strict=len(sols) if forbid_self_touch else -1,
                solutions_loose=-1 if forbid_self_touch else len(sols),
                strict_capped=bool(hit_limit) if forbid_self_touch else False,
                loose_capped=False if forbid_self_touch else bool(hit_limit),
                max_nodes=200000,
            )
        if not hit_limit and len(sols) == 1:
            return sol, eps
    return None


def generate_mobius_pack(
    count: int = 15,
    seed: int = 20260401,
    u_segs: int = 10,
    v_segs: int = 3,
    R: float = 1.12,
    half_w: float = 0.42,
    title: str = "3D Möbius Strip",
    color_counts: tuple[int, ...] = (5, 6, 7),
    prefer_sat: bool = True,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[tuple[GraphBoard, list[int], dict[int, tuple[int, int]]]]]:
    """Generate `count` unique, symmetry-distinct Möbius strip levels and encode FLPK v2."""
    board = build_mobius3d_board(u_segs=u_segs, v_segs=v_segs, R=R, half_w=half_w)
    rng = random.Random(seed)
    seen_canon: set[tuple[int, ...]] = set()
    levels: list[tuple[GraphBoard, list[int], dict[int, tuple[int, int]]]] = []
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id="mobius3d-sample", replace_pack=True)
    try:
        attempt_budget = count * 80
        attempts = 0
        while len(levels) < count and attempts < attempt_budget:
            attempts += 1
            nc = color_counts[len(levels) % len(color_counts)]
            res = generate_mobius_puzzle(
                board,
                num_colors=nc,
                rng=rng,
                fill_all=True,
                forbid_self_touch=True,
                min_path_len=3,
                max_attempts=60,
                u_segs=u_segs,
                v_segs=v_segs,
                require_seam_crossing=True,
                prefer_sat=prefer_sat,
                cache=session,
            )
            if res is None:
                continue
            sol, eps = res
            key = canon_mobius_puzzle(eps, u_segs=u_segs, v_segs=v_segs)
            ckey = canonical_corpus_dedupe_key(
                {
                    "edges": board.edges,
                    "centers": board.centers,
                    "endpoints": {str(c): [s, e] for c, (s, e) in eps.items()},
                    "fill_all": True,
                    "forbid_self_touch": True,
                }
            )
            if key in seen_canon or session.has_emitted(ckey):
                continue
            seen_canon.add(key)
            session.record_emitted(ckey)
            levels.append((board, sol, eps))

        if len(levels) < count:
            raise RuntimeError(f"Generated only {len(levels)}/{count} unique Möbius levels")
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    # Encode once to score and sort easiest -> hardest.
    exported = export_graph_pack(title=title, levels=levels, fill_all=True, forbid_self_touch=True)
    raw_unsorted = encode_pack_v2(exported["levels"], title=title, fill_all=True, forbid_self_touch=True)
    dec = decode_pack(raw_unsorted)
    scored_idx = sorted(
        range(len(levels)),
        key=lambda i: (
            len(levels[i][2]),
            _compute_v2_level_fun_score(dec["levels"][i], dec["topologies"]),
        ),
    )
    sorted_levels = [levels[i] for i in scored_idx]
    sorted_exported = export_graph_pack(
        title=title,
        levels=sorted_levels,
        fill_all=True,
        forbid_self_touch=True,
    )
    raw = encode_pack_v2(
        sorted_exported["levels"],
        title=title,
        fill_all=True,
        forbid_self_touch=True,
        category="3d",
        tags=["3d", "mobius", "mesh3d", "non-orientable"],
    )
    return raw, sorted_levels


def write_mobius_sample_pack(output_path: Path | str = "packs/mobius3d-sample.flp.gz") -> Path:
    """Generate and write `packs/mobius3d-sample.flp.gz` with 15 unique verified levels."""
    raw, _levels = generate_mobius_pack(count=15, title="3D Möbius Strip")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wb", compresslevel=9) as f:
        f.write(raw)
    return out


if __name__ == "__main__":
    written = write_mobius_sample_pack()
    print(f"Wrote {written} ({written.stat().st_size:,} bytes)")
