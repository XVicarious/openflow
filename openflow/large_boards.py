"""Large graph-board and high-dimension grid puzzle generation.

Runtime is pure Python stdlib; optional `python-sat` is used only when
verifying uniqueness via `solve_graph_puzzle_sat` / `solve_puzzle_sat`.
"""

from __future__ import annotations

import gzip
import random
from collections import deque
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_graph_puzzle_sig,
    canonical_grid_puzzle_sig,
    graph_board_key,
    grid_board_key,
)
from openflow.generators import generate_partition_rem0_scramble
from openflow.geometry import (
    canonical_board_key,
    endpoints_to_grid,
    verify_solution_paths,
)
from openflow.graph_shapes import (
    GraphBoard,
    build_cube6_board,
    build_hex_board,
    canon_hex_d6,
    hex_axial_coords,
    solve_graph_puzzle_sat,
    verify_graph_solution,
)
from openflow.pack import (
    _decode_pack_to_dicts,
    compute_fun_score,
    decode_pack,
    encode_pack_v2,
)
from openflow.solvers import solve_puzzle_sat


def build_hex_r5_board() -> GraphBoard:
    """Build a radius-5 hexagonal honeycomb board (`hex-r5`, 91 cells)."""
    return build_hex_board(5)


def _hex_serpentine_hamiltonian_path(radius: int, rng: random.Random) -> list[int]:
    """Construct a randomized 6-orientation serpentine Hamiltonian path on `hex-r{radius}`."""
    coords = hex_axial_coords(radius)
    idx_map = {qr: i for i, qr in enumerate(coords)}
    rot = rng.randrange(6)
    flip = rng.random() < 0.5
    path: list[int] = []
    for ci, q in enumerate(range(-radius, radius + 1)):
        r1 = max(-radius, -q - radius)
        r2 = min(radius, -q + radius)
        rs = list(range(r1, r2 + 1))
        if (ci % 2 == 1) ^ flip:
            rs.reverse()
        for r in rs:
            x, y, z = q, -q - r, r
            for _ in range(rot):
                x, y, z = -z, -x, -y
            path.append(idx_map[(x, z)])
    return path


def _find_hamiltonian_path(
    board: GraphBoard,
    rng: random.Random,
    max_attempts: int = 25,
    max_rotations: int = 500,
) -> list[int] | None:
    """Find a Hamiltonian path on `board` using chord-avoiding Warnsdorff + Pósa rotations."""
    n = board.num_cells
    if n == 0:
        return []
    if n == 1:
        return [0]
    adj = board.adj
    adj_sets = [frozenset(ns) for ns in adj]
    _rand = rng.random

    for _ in range(max_attempts):
        start = int(_rand() * n)
        path = [start]
        in_path = [False] * n
        in_path[start] = True
        rots = 0

        while len(path) < n and rots < max_rotations:
            u = path[-1]
            unvis = [v for v in adj[u] if not in_path[v]]
            if unvis:
                prev = path[-2] if len(path) >= 2 else -1
                prev_adj = adj_sets[prev] if prev >= 0 else frozenset()
                best_key = (999, 999)
                cands: list[int] = []
                for v in unvis:
                    deg = 0
                    for w in adj[v]:
                        if not in_path[w]:
                            deg += 1
                    tri = 1 if v in prev_adj else 0
                    key = (deg, tri)
                    if key < best_key:
                        best_key = key
                        cands = [v]
                    elif key == best_key:
                        cands.append(v)
                nxt = cands[0] if len(cands) == 1 else cands[int(_rand() * len(cands))]
                path.append(nxt)
                in_path[nxt] = True
                continue

            if any(not in_path[v] for v in adj[path[0]]):
                path.reverse()
                continue

            # If endpoints close a cycle, rotate so a vertex with an unvisited neighbor is at the end.
            if path[0] in adj_sets[path[-1]]:
                rotated = False
                for idx, v in enumerate(path):
                    if any(not in_path[w] for w in adj[v]):
                        path = path[idx + 1 :] + path[: idx + 1]
                        rotated = True
                        break
                if rotated:
                    continue

            # Pósa backbite rotation.
            rots += 1
            if _rand() < 0.5:
                path.reverse()
            u = path[-1]
            pos = {v: i for i, v in enumerate(path)}
            lim = len(path) - 2
            rot_cands = [pos[v] for v in adj[u] if v in pos and pos[v] < lim]
            if not rot_cands:
                break
            cut = rot_cands[0] if len(rot_cands) == 1 else rot_cands[int(_rand() * len(rot_cands))]
            path[cut + 1 :] = reversed(path[cut + 1 :])

        if len(path) == n:
            return path
    return None


def _greedy_chord_free_segments(
    path: list[int],
    adj: tuple[tuple[int, ...], ...],
    forbid_self_touch: bool,
) -> list[list[int]]:
    """Greedily split `path` into the minimum number of chord-free contiguous segments."""
    n = len(path)
    if not forbid_self_touch:
        return [path[:]]
    pos = [0] * n
    for i, u in enumerate(path):
        pos[u] = i
    fwd_chord = [n] * n
    for i, u in enumerate(path):
        best = n
        for v in adj[u]:
            j = pos[v]
            if j >= i + 2 and j - i < best:
                best = j - i
        fwd_chord[i] = best
    max_end = [n] * n
    lim = n
    for i in range(n - 1, -1, -1):
        lim = min(lim, i + fwd_chord[i])
        max_end[i] = lim
    segs: list[list[int]] = []
    cur = 0
    while cur < n:
        nxt = max_end[cur]
        segs.append(path[cur:nxt])
        cur = nxt
    return segs


def _initial_hamiltonian_path(
    board: GraphBoard,
    num_colors: int,
    forbid_self_touch: bool,
    rng: random.Random,
) -> list[int] | None:
    """Construct a serpentine or low-chord Hamiltonian path covering all cells of `board`."""
    n = board.num_cells
    if board.name.startswith("hex-r"):
        try:
            rad = int(board.name.split("hex-r", 1)[1])
            if 1 + 3 * rad * (rad + 1) == n:
                return _hex_serpentine_hamiltonian_path(rad, rng)
        except ValueError:
            pass

    best_hp: list[int] | None = None
    best_cuts = n + 1
    for _ in range(8):
        cand = _find_hamiltonian_path(board, rng)
        if cand is None:
            continue
        cuts = len(_greedy_chord_free_segments(cand, board.adj, forbid_self_touch))
        if cuts < best_cuts:
            best_cuts = cuts
            best_hp = cand
            if cuts <= num_colors:
                break
    return best_hp


def generate_graph_puzzle_scramble(
    board: GraphBoard,
    num_colors: int,
    forbid_self_touch: bool,
    rng: random.Random,
    min_path_len: int = 3,
    steps: int | None = None,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Partition `board` into `num_colors` paths via Hamiltonian init + MCMC scramble.

    Avoids backtracking DFS blowup on large graphs (90+ cells such as `hex-r5` and
    `cube6-4`) by constructing a full-board chord-free initial partition from a
    Hamiltonian/serpentine path and applying invariant-preserving endpoint-steal
    and split-merge MCMC moves.
    """
    n = board.num_cells
    if num_colors < 1 or min_path_len < 2 or n < num_colors * min_path_len:
        return None
    adj = board.adj
    _rand = rng.random
    total_steps = steps if steps is not None else n * 40

    def check_self_touch(grid: list[int], col: int, cell: int, allowed_nb: int) -> bool:
        for v in adj[cell]:
            if v != allowed_nb and grid[v] == col:
                return True
        return False

    def can_append_seq(
        grid: list[int],
        paths: list[deque[int]],
        target_c: int,
        target_h: bool,
        seq: list[int],
    ) -> bool:
        if not forbid_self_touch:
            return True
        tp = paths[target_c]
        te = tp[-1] if target_h else tp[0]
        for idx_s, u in enumerate(seq):
            for v in adj[u]:
                if grid[v] == target_c and not (idx_s == 0 and v == te):
                    return False
        return True

    for _restart in range(6):
        hp = _initial_hamiltonian_path(board, num_colors, forbid_self_touch, rng)
        if hp is None:
            continue

        segs = _greedy_chord_free_segments(hp, adj, forbid_self_touch)
        paths: list[deque[int]] = [deque(s) for s in segs]
        grid: list[int] = [-1] * n
        for ci, p in enumerate(paths):
            for u in p:
                grid[u] = ci

        # Phase 1a: split longest segments if we have fewer than `num_colors`.
        split_ok = True
        while len(paths) < num_colors:
            best_i = max(range(len(paths)), key=lambda i: len(paths[i]))
            if len(paths[best_i]) < 2:
                split_ok = False
                break
            pl = list(paths[best_i])
            mid = len(pl) // 2
            paths[best_i] = deque(pl[:mid])
            new_c = len(paths)
            paths.append(deque(pl[mid:]))
            for u in pl[mid:]:
                grid[u] = new_c
        if not split_ok:
            continue

        # Phase 1b: reduce excess segments to `num_colors` via invariant-preserving
        # whole-path merges and victim endpoint steals.
        reduce_budget = n * 45
        r_step = 0
        while len(paths) > num_colors and r_step < reduce_budget:
            r_step += 1
            k_cur = len(paths)
            victim = min(range(k_cur), key=lambda i: (len(paths[i]), _rand()))
            vp = paths[victim]

            merged = False
            v_list = list(vp)
            for rev in (False, True):
                seq = list(reversed(v_list)) if rev else v_list
                u0 = seq[0]
                for ni in adj[u0]:
                    o = grid[ni]
                    if o == victim:
                        continue
                    op = paths[o]
                    if ni == op[-1]:
                        oh = True
                    elif ni == op[0]:
                        oh = False
                    else:
                        continue
                    if can_append_seq(grid, paths, o, oh, seq):
                        if oh:
                            op.extend(seq)
                        else:
                            for su in seq:
                                op.appendleft(su)
                        for su in seq:
                            grid[su] = o
                        last = paths.pop()
                        if victim < len(paths):
                            paths[victim] = last
                            for su in last:
                                grid[su] = victim
                        merged = True
                        break
                if merged:
                    break
            if merged:
                continue

            stole_v = False
            ends = [True, False] if len(vp) > 1 else [True]
            if len(ends) == 2 and _rand() < 0.5:
                ends.reverse()
            for v_head in ends:
                vu = vp[-1] if v_head else vp[0]
                for ni in adj[vu]:
                    o = grid[ni]
                    if o == victim:
                        continue
                    op = paths[o]
                    if ni == op[-1]:
                        oh = True
                    elif ni == op[0]:
                        oh = False
                    else:
                        continue
                    if forbid_self_touch and check_self_touch(grid, o, vu, ni):
                        continue
                    if v_head:
                        vp.pop()
                    else:
                        vp.popleft()
                    if oh:
                        op.append(vu)
                    else:
                        op.appendleft(vu)
                    grid[vu] = o
                    if len(vp) == 0:
                        last = paths.pop()
                        if victim < len(paths):
                            paths[victim] = last
                            for su in last:
                                grid[su] = victim
                    stole_v = True
                    break
                if stole_v:
                    break
            if stole_v:
                continue

            # Mix boundaries so victim becomes stealable.
            c = int(_rand() * k_cur)
            p = paths[c]
            at_head = _rand() < 0.5
            e = p[-1] if at_head else p[0]
            steal_m: list[tuple[int, int, bool]] = []
            for ni in adj[e]:
                o = grid[ni]
                if o == c or len(paths[o]) <= 1:
                    continue
                op = paths[o]
                if ni == op[-1]:
                    oh = True
                elif ni == op[0]:
                    oh = False
                else:
                    continue
                if forbid_self_touch and check_self_touch(grid, c, ni, e):
                    continue
                steal_m.append((ni, o, oh))
            if steal_m:
                ni, o, oh = (
                    steal_m[0] if len(steal_m) == 1 else steal_m[int(_rand() * len(steal_m))]
                )
                if oh:
                    paths[o].pop()
                else:
                    paths[o].popleft()
                grid[ni] = c
                if at_head:
                    p.append(ni)
                else:
                    p.appendleft(ni)

        if len(paths) != num_colors:
            continue

        # Phase 2: repair any path shorter than `min_path_len`.
        plens = [len(p) for p in paths]
        repair_budget = n * 35
        for _ in range(repair_budget):
            shorts = [i for i in range(num_colors) if plens[i] < min_path_len]
            if not shorts:
                break
            c = shorts[int(_rand() * len(shorts))] if _rand() < 0.7 else int(_rand() * num_colors)
            p = paths[c]
            at_head = _rand() < 0.5
            e = p[-1] if at_head else p[0]
            steal_r: list[tuple[int, int, bool]] = []
            for ni in adj[e]:
                o = grid[ni]
                if o == c or plens[o] <= 1:
                    continue
                if plens[o] <= min_path_len and plens[c] >= min_path_len:
                    continue
                op = paths[o]
                if ni == op[-1]:
                    oh = True
                elif ni == op[0]:
                    oh = False
                else:
                    continue
                if forbid_self_touch and check_self_touch(grid, c, ni, e):
                    continue
                steal_r.append((ni, o, oh))
            if steal_r:
                ni, o, oh = (
                    steal_r[0] if len(steal_r) == 1 else steal_r[int(_rand() * len(steal_r))]
                )
                if oh:
                    paths[o].pop()
                else:
                    paths[o].popleft()
                plens[o] -= 1
                grid[ni] = c
                if at_head:
                    p.append(ni)
                else:
                    p.appendleft(ni)
                plens[c] += 1

        if any(ln < min_path_len for ln in plens):
            continue

        # Phase 3: main invariant-preserving MCMC scramble (endpoint-steal + split-merge).
        for _ in range(total_steps):
            c = int(_rand() * num_colors)
            if _rand() < 0.14 and plens[c] >= 2 * min_path_len:
                pl = list(paths[c])
                k = min_path_len + int(_rand() * (plens[c] - 2 * min_path_len + 1))
                keep, detach = (pl[:k], pl[k:]) if _rand() < 0.5 else (pl[k:], pl[:k])
                revs = (False, True) if _rand() < 0.5 else (True, False)
                for rev in revs:
                    seq = list(reversed(detach)) if rev else detach
                    u0 = seq[0]
                    done_m = False
                    for ni in adj[u0]:
                        o = grid[ni]
                        if o == c:
                            continue
                        op = paths[o]
                        if ni == op[-1]:
                            oh = True
                        elif ni == op[0]:
                            oh = False
                        else:
                            continue
                        if can_append_seq(grid, paths, o, oh, seq):
                            if oh:
                                op.extend(seq)
                            else:
                                for su in seq:
                                    op.appendleft(su)
                            for su in seq:
                                grid[su] = o
                            plens[o] += len(seq)
                            paths[c] = deque(keep)
                            plens[c] = len(keep)
                            done_m = True
                            break
                    if done_m:
                        break
                continue

            p = paths[c]
            at_head = _rand() < 0.5
            e = p[-1] if at_head else p[0]
            steal: list[tuple[int, int, bool]] = []
            for ni in adj[e]:
                o = grid[ni]
                if o == c or plens[o] <= min_path_len:
                    continue
                op = paths[o]
                if ni == op[-1]:
                    oh = True
                elif ni == op[0]:
                    oh = False
                else:
                    continue
                if forbid_self_touch and check_self_touch(grid, c, ni, e):
                    continue
                steal.append((ni, o, oh))
            if steal:
                n_st = len(steal)
                ni, o, oh = steal[0] if n_st == 1 else steal[int(_rand() * n_st)]
                if oh:
                    paths[o].pop()
                else:
                    paths[o].popleft()
                plens[o] -= 1
                grid[ni] = c
                if at_head:
                    p.append(ni)
                else:
                    p.appendleft(ni)
                plens[c] += 1

        eps: dict[int, tuple[int, int]] = {ci: (p[0], p[-1]) for ci, p in enumerate(paths)}
        return grid, eps

    return None


def generate_unique_graph_puzzle_scramble(
    board: GraphBoard,
    num_colors: int,
    rng: random.Random,
    *,
    forbid_self_touch: bool = True,
    strict_unique: bool = False,
    min_path_len: int = 3,
    steps: int | None = None,
    max_attempts: int = 40,
    solver_name: str = "cadical195",
    cache: CacheSession | None = None,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Generate a `GraphBoard` puzzle via MCMC scramble and verify uniqueness with SAT."""
    bkey = (
        graph_board_key(board.name, board.num_cells, board.edges, fill_all=True)
        if cache is not None
        else b""
    )
    for _ in range(max_attempts):
        res = generate_graph_puzzle_scramble(
            board,
            num_colors,
            forbid_self_touch=forbid_self_touch,
            rng=rng,
            min_path_len=min_path_len,
            steps=steps,
        )
        if res is None:
            continue
        sol, eps = res
        ok, _ = verify_graph_solution(
            board, sol, eps, fill_all=True, forbid_self_touch=forbid_self_touch
        )
        if not ok:
            continue
        psig = canonical_graph_puzzle_sig(board.num_cells, eps) if cache is not None else b""
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=strict_unique,
                max_solver_nodes=250000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                return sol, eps
        sols, capped = solve_graph_puzzle_sat(
            board,
            eps,
            fill_all=True,
            forbid_self_touch=forbid_self_touch,
            max_solutions=2,
            solver_name=solver_name,
        )
        s_strict = len(sols) if forbid_self_touch else -1
        c_strict = bool(capped) if forbid_self_touch else False
        s_loose = -1 if forbid_self_touch else len(sols)
        c_loose = False if forbid_self_touch else bool(capped)
        if not capped and len(sols) == 1 and strict_unique and forbid_self_touch:
            l_sols, l_capped = solve_graph_puzzle_sat(
                board,
                eps,
                fill_all=True,
                forbid_self_touch=False,
                max_solutions=2,
                solver_name=solver_name,
            )
            s_loose = len(l_sols)
            c_loose = bool(l_capped)
        if cache is not None:
            cache.record_solve(
                bkey,
                psig,
                solutions_strict=s_strict,
                solutions_loose=s_loose,
                strict_capped=c_strict,
                loose_capped=c_loose,
                max_nodes=250000,
            )
        if capped or len(sols) != 1 or sols[0] != sol:
            continue
        if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
            continue
        return sol, eps
    return None


def graph_level_to_pack_dict(
    board: GraphBoard,
    sol: list[int],
    endpoints: dict[int, tuple[int, int]],
    *,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
) -> dict[str, Any]:
    """Convert a `(GraphBoard, sol, endpoints)` triple into an `encode_pack_v2` level dict."""
    entry: dict[str, Any] = {
        "shape": board.name,
        "viewbox": list(board.viewbox),
        "polygons": [[list(pt) for pt in poly] for poly in board.polygons],
        "centers": [list(c) for c in board.centers],
        "edges": [list(e) for e in board.edges],
        "num_colors": len(endpoints),
        "endpoints": {str(c): [s, e] for c, (s, e) in sorted(endpoints.items())},
        "sol": list(sol),
        "fill_all": fill_all,
        "forbid_self_touch": forbid_self_touch,
    }
    if board.face_ids is not None:
        entry["face_ids"] = list(board.face_ids)
    if board.edge_kinds is not None:
        entry["edge_kinds"] = list(board.edge_kinds)
    if board.mesh3d is not None:
        entry["mesh3d"] = board.mesh3d
    if board.layer_z is not None:
        entry["layer_z"] = list(board.layer_z)
    if board.required_edges is not None:
        entry["required_edges"] = list(board.required_edges)
    return entry


def _relabel_graph_endpoints(n_cells: int, eps: dict[int, tuple[int, int]]) -> tuple[int, ...]:
    vals = [-1] * n_cells
    for c, (s, e) in eps.items():
        vals[s] = c
        vals[e] = c
    remap: dict[int, int] = {}
    nxt = 0
    out: list[int] = []
    for v in vals:
        if v < 0:
            out.append(-1)
        else:
            rv = remap.get(v)
            if rv is None:
                rv = nxt
                remap[v] = nxt
                nxt += 1
            out.append(rv)
    return tuple(out)


def _count_grid_turns(sol: list[list[int]]) -> int:
    rows = len(sol)
    cols = len(sol[0]) if rows else 0
    turns = 0
    for r in range(rows):
        for c in range(cols):
            v = sol[r][c]
            if v < 0:
                continue
            has_h = (c > 0 and sol[r][c - 1] == v) or (c + 1 < cols and sol[r][c + 1] == v)
            has_v = (r > 0 and sol[r - 1][c] == v) or (r + 1 < rows and sol[r + 1][c] == v)
            if has_h and has_v:
                turns += 1
    return turns


def build_hex_r5_pack(
    count: int = 12,
    *,
    color_counts: tuple[int, ...] = (10, 11, 12),
    seed: int = 20250501,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate FLPK v2 bytes for `Hexes r=5` (`hex-r5`, 91 cells)."""
    board = build_hex_r5_board()
    rng = random.Random(seed)
    seen: set[tuple[int, ...]] = set()
    levels: list[dict[str, Any]] = []
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id="shapes-hex-r5", replace_pack=True)
    try:
        attempts = 0
        while len(levels) < count and attempts < count * 40:
            attempts += 1
            nc = color_counts[len(levels) % len(color_counts)]
            res = generate_unique_graph_puzzle_scramble(
                board, nc, rng, steps=board.num_cells * 45, cache=session
            )
            if res is None:
                continue
            sol, eps = res
            ep_arr = [-1] * board.num_cells
            for c, (s, e) in eps.items():
                ep_arr[s] = c
                ep_arr[e] = c
            key = canon_hex_d6(ep_arr, 5)
            lvl_dict = graph_level_to_pack_dict(board, sol, eps)
            ckey = canonical_corpus_dedupe_key(lvl_dict)
            if key in seen or session.has_emitted(ckey):
                continue
            seen.add(key)
            session.record_emitted(ckey)
            levels.append(lvl_dict)

        if len(levels) < count:
            raise RuntimeError(f"Only generated {len(levels)}/{count} unique hex-r5 levels")
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(
                session.pack_id, [canonical_corpus_dedupe_key(item) for item in levels]
            )
    finally:
        if owns_cache:
            session.close()
    raw = encode_pack_v2(
        levels,
        title="Hexes r=5",
        fill_all=True,
        forbid_self_touch=True,
        category="shapes",
        tags=["hex", "d6", "large", "shapes"],
    )
    return raw, levels


def build_cube3d_4x4_pack(
    count: int = 12,
    *,
    color_counts: tuple[int, ...] = (10, 11, 12),
    seed: int = 20250502,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate FLPK v2 bytes for `3D Cube 4x4` (`cube6-4`, 96 cells)."""
    board = build_cube6_board(4)
    rng = random.Random(seed)
    seen: set[tuple[int, ...]] = set()
    levels: list[dict[str, Any]] = []
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id="cube3d-4x4", replace_pack=True)
    try:
        attempts = 0
        while len(levels) < count and attempts < count * 40:
            attempts += 1
            nc = color_counts[len(levels) % len(color_counts)]
            res = generate_unique_graph_puzzle_scramble(
                board, nc, rng, steps=board.num_cells * 45, cache=session
            )
            if res is None:
                continue
            sol, eps = res
            key = _relabel_graph_endpoints(board.num_cells, eps)
            lvl_dict = graph_level_to_pack_dict(board, sol, eps)
            ckey = canonical_corpus_dedupe_key(lvl_dict)
            if key in seen or session.has_emitted(ckey):
                continue
            seen.add(key)
            session.record_emitted(ckey)
            levels.append(lvl_dict)

        if len(levels) < count:
            raise RuntimeError(f"Only generated {len(levels)}/{count} unique cube6-4 levels")
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(
                session.pack_id, [canonical_corpus_dedupe_key(item) for item in levels]
            )
    finally:
        if owns_cache:
            session.close()
    raw = encode_pack_v2(
        levels,
        title="3D Cube 4x4",
        fill_all=True,
        forbid_self_touch=True,
        category="shapes",
        tags=["cube3d", "rotatable", "large", "shapes"],
    )
    return raw, levels


def build_rainbow_progression_pack(
    existing_pack_path: Path,
    *,
    extra_8x8: int = 2,
    extra_9x9: int = 2,
    seed: int = 20250503,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Preserve existing 5x5-7x7 levels in `rainbow-progression.flp.gz` and append 8x8 & 9x9."""
    with gzip.open(existing_pack_path, "rb") as f:
        existing_raw = f.read()
    dec = decode_pack(existing_raw)
    existing_dicts = _decode_pack_to_dicts(dec)
    base_levels = [lvl for lvl in existing_dicts if int(lvl["rows"]) <= 7]

    rng = random.Random(seed)
    seen: set[str] = {
        canonical_board_key(lvl["puzzle"], int(lvl["rows"]), int(lvl["cols"]))
        for lvl in base_levels
    }

    specs: list[tuple[int, int, int]] = []
    for idx in range(extra_8x8):
        specs.append((8, 8, 8 + (idx % 2)))
    for idx in range(extra_9x9):
        specs.append((9, 9, 9 + (idx % 2)))

    appended: list[dict[str, Any]] = []
    for rows, cols, nc in specs:
        best_lvl: dict[str, Any] | None = None
        best_score = -1.0
        for _ in range(12):
            part, _, _ = generate_partition_rem0_scramble(
                rows, cols, nc, True, True, 3, None, rng, steps=rows * cols * 45
            )
            if part is None:
                continue
            sol, eps = part
            puz = endpoints_to_grid(rows, cols, eps)
            key = canonical_board_key(puz, rows, cols)
            if key in seen:
                continue
            ok, _ = verify_solution_paths(sol, puz, rows, cols, fill_all=True, forbid_self_touch=True)
            if not ok:
                continue
            sols, nodes, hit = solve_puzzle_sat(
                rows, cols, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
            )
            if hit or len(sols) != 1 or sols[0] != sol:
                continue
            cand: dict[str, Any] = {
                "rows": rows,
                "cols": cols,
                "num_colors": nc,
                "fill_all": True,
                "forbid_self_touch": True,
                "puzzle": puz,
                "solutions": [sol],
            }
            fun = compute_fun_score(cand)
            cand["metrics"] = {
                "total_turns": _count_grid_turns(sol),
                "solver_nodes": nodes,
                "fun_score": fun,
            }
            if fun > best_score:
                best_score = fun
                best_lvl = cand
        if best_lvl is None:
            raise RuntimeError(f"Failed to generate unique {rows}x{cols} c={nc} level")
        seen.add(canonical_board_key(best_lvl["puzzle"], rows, cols))
        appended.append(best_lvl)

    all_levels = base_levels + appended
    meta = dec.get("meta") or {}
    raw = encode_pack_v2(
        all_levels,
        title="Rainbow Progression (5x5-9x9)",
        fill_all=True,
        forbid_self_touch=True,
        category=meta.get("category", "standard"),
        tags=meta.get("tags", ["rainbow", "progression"]),
    )
    return raw, all_levels


def build_extreme_14x16_pack(
    *,
    per_size: int = 5,
    candidate_pool: int = 24,
    seed: int = 20250504,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate >=12 curated high-fun-score unique 14x14-16x16 levels as FLPK v2."""
    rng = random.Random(seed)
    all_selected: list[dict[str, Any]] = []
    size_specs = (
        (14, 14, (14, 15)),
        (15, 15, (15, 16)),
        (16, 16, (16, 17)),
    )
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id="extreme-14x16", replace_pack=True)
    try:
        for rows, cols, nc_choices in size_specs:
            bkey = grid_board_key(rows, cols, fill_all=True, mode="standard")
            seen: set[str] = set()
            candidates: list[tuple[float, dict[str, Any]]] = []
            tries = 0
            while len(candidates) < candidate_pool and tries < candidate_pool * 4:
                tries += 1
                nc = nc_choices[tries % len(nc_choices)]
                part, _, _ = generate_partition_rem0_scramble(
                    rows, cols, nc, True, True, 3, None, rng, steps=rows * cols * 50
                )
                if part is None:
                    continue
                sol, eps = part
                puz = endpoints_to_grid(rows, cols, eps)
                key = canonical_board_key(puz, rows, cols)
                if key in seen:
                    continue
                ok, _ = verify_solution_paths(sol, puz, rows, cols, fill_all=True, forbid_self_touch=True)
                if not ok:
                    continue
                psig = canonical_grid_puzzle_sig(rows, cols, eps)
                verdict, _, _ = session.evaluate_solve(
                    bkey, psig, uniqueness="unique", forbid_self_touch=True, strict_unique=False
                )
                if verdict == "skip":
                    continue
                nodes = 0
                if verdict != "eligible":
                    sols, nodes, hit = solve_puzzle_sat(
                        rows, cols, eps, fill_all=True, forbid_self_touch=True, max_solutions=2
                    )
                    session.record_solve(
                        bkey,
                        psig,
                        solutions_strict=len(sols),
                        strict_capped=bool(hit),
                        max_nodes=nodes,
                    )
                    if hit or len(sols) != 1 or sols[0] != sol:
                        continue
                lvl: dict[str, Any] = {
                    "rows": rows,
                    "cols": cols,
                    "num_colors": nc,
                    "fill_all": True,
                    "forbid_self_touch": True,
                    "puzzle": puz,
                    "solutions": [sol],
                }
                ckey = canonical_corpus_dedupe_key(lvl)
                if session.has_emitted(ckey):
                    continue
                seen.add(key)
                fun = compute_fun_score(lvl)
                lvl["metrics"] = {
                    "total_turns": _count_grid_turns(sol),
                    "solver_nodes": nodes,
                    "fun_score": fun,
                }
                candidates.append((fun, lvl))
            if len(candidates) < per_size:
                raise RuntimeError(f"Only generated {len(candidates)}/{per_size} unique {rows}x{cols} levels")
            candidates.sort(key=lambda item: item[0], reverse=True)
            chosen = [lvl for _, lvl in candidates[:per_size]]
            chosen.sort(key=lambda d: float(d["metrics"]["fun_score"]))
            for lvl in chosen:
                session.record_emitted(canonical_corpus_dedupe_key(lvl))
            all_selected.extend(chosen)
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(
                session.pack_id, [canonical_corpus_dedupe_key(item) for item in all_selected]
            )
    finally:
        if owns_cache:
            session.close()

    raw = encode_pack_v2(
        all_selected,
        title="Extreme 14x14-16x16",
        fill_all=True,
        forbid_self_touch=True,
        category="standard",
        tags=["extreme", "large", "curated"],
    )
    return raw, all_selected


def write_large_packs(packs_dir: Path) -> dict[str, int]:
    """Generate and write all four large-board FLPK v2 packs to `packs_dir`."""
    packs_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}

    hex_raw, hex_lvls = build_hex_r5_pack(count=12)
    with gzip.open(packs_dir / "shapes-hex-r5.flp.gz", "wb", compresslevel=9) as f:
        f.write(hex_raw)
    counts["shapes-hex-r5.flp.gz"] = len(hex_lvls)

    cube_raw, cube_lvls = build_cube3d_4x4_pack(count=12)
    with gzip.open(packs_dir / "cube3d-4x4.flp.gz", "wb", compresslevel=9) as f:
        f.write(cube_raw)
    counts["cube3d-4x4.flp.gz"] = len(cube_lvls)

    rb_path = packs_dir / "rainbow-progression.flp.gz"
    rb_raw, rb_lvls = build_rainbow_progression_pack(rb_path, extra_8x8=2, extra_9x9=2)
    with gzip.open(rb_path, "wb", compresslevel=9) as f:
        f.write(rb_raw)
    counts["rainbow-progression.flp.gz"] = len(rb_lvls)

    ext_raw, ext_lvls = build_extreme_14x16_pack(per_size=5, candidate_pool=40)
    with gzip.open(packs_dir / "extreme-14x16.flp.gz", "wb", compresslevel=9) as f:
        f.write(ext_raw)
    counts["extreme-14x16.flp.gz"] = len(ext_lvls)

    return counts
