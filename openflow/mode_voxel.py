"""Multi-layer 3D interior voxel Flow mode: neighbors, verifier, solver, generator, packer.

A `layers x H x W` 3D voxel grid is flattened into an FLPK v2 grid of shape
`(layers * H) x W` where voxel `(z, r, c)` maps to flat 2D row `z * H + r`,
column `c` (1D index `(z * H + r) * W + c`), tagged with level TLV
`0x8F` (`TLV_LAYER_COUNT`, payload `struct.pack("<B", layers)`).

Runtime is pure stdlib; optional `python-sat` is used automatically when installed.
"""

from __future__ import annotations

import gzip
import random
import struct
from itertools import combinations, permutations, product
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    blake2b_16,
    canonical_corpus_dedupe_key,
    canonical_graph_puzzle_sig,
)
from openflow.pack import compute_fun_score, encode_pack_v2
from openflow.solvers import sat_available

TLV_LAYER_COUNT = 0x8F
VOXEL_DIRS: tuple[tuple[int, int, int], ...] = (
    (-1, 0, 0),
    (1, 0, 0),
    (0, -1, 0),
    (0, 1, 0),
    (0, 0, -1),
    (0, 0, 1),
)


def voxel_to_flat(z: int, r: int, c: int, height: int, width: int) -> int:
    """Convert 3D voxel coordinate `(z, r, c)` to flattened 1D index."""
    return (z * height + r) * width + c


def flat_to_voxel(idx: int, height: int, width: int) -> tuple[int, int, int]:
    """Convert flattened 1D index to 3D voxel coordinate `(z, r, c)`."""
    flat_r, c = divmod(idx, width)
    z, r = divmod(flat_r, height)
    return (z, r, c)


def encode_layer_count_tlv(layers: int) -> tuple[int, bytes]:
    """Encode `TLV_LAYER_COUNT` (`0x8F`) as a 1-byte little-endian uint8 payload."""
    if not isinstance(layers, int) or isinstance(layers, bool) or not (2 <= layers <= 255):
        raise ValueError(f"Invalid TLV_LAYER_COUNT: {layers!r} (must be integer in 2..255)")
    return (TLV_LAYER_COUNT, struct.pack("<B", layers))


def decode_layer_count_tlv(payload: bytes) -> int:
    """Decode `TLV_LAYER_COUNT` (`0x8F`) payload bytes into an integer `>= 2`."""
    if len(payload) != 1:
        raise ValueError(f"Invalid TLV_LAYER_COUNT payload length: {len(payload)}")
    (layers,) = struct.unpack("<B", payload)
    if layers < 2:
        raise ValueError(f"Invalid TLV_LAYER_COUNT value: {layers}")
    return layers


def build_voxel_neighbors(
    layers: int,
    height: int,
    width: int,
    blocked: set[int] | frozenset[int] | None = None,
) -> tuple[tuple[int, ...], ...]:
    """Precompute true 3D 6-connected neighbor table (`|dz| + |dr| + |dc| == 1`).

    There is no false 2D vertical adjacency between `(z, height - 1, c)` and
    `(z + 1, 0, c)` when `height >= 2`.
    """
    if layers < 1 or height < 1 or width < 1:
        raise ValueError(f"Voxel dimensions must be >= 1, got {layers}x{height}x{width}")
    blocked_set = blocked or frozenset()
    adj: list[tuple[int, ...]] = []
    for z in range(layers):
        for r in range(height):
            for c in range(width):
                u = (z * height + r) * width + c
                if u in blocked_set:
                    adj.append(())
                    continue
                ns: list[int] = []
                for dz, dr, dc in VOXEL_DIRS:
                    nz, nr, nc = z + dz, r + dr, c + dc
                    if 0 <= nz < layers and 0 <= nr < height and 0 <= nc < width:
                        v = (nz * height + nr) * width + nc
                        if v not in blocked_set:
                            ns.append(v)
                ns.sort()
                adj.append(tuple(ns))
    return tuple(adj)


def _flatten_grid(
    grid: list[list[int]] | list[int],
    layers: int,
    height: int,
    width: int,
) -> list[int] | None:
    total = layers * height * width
    if not grid:
        return None
    first = grid[0]
    if isinstance(first, list):
        rows_expected = layers * height
        if len(grid) != rows_expected:
            return None
        flat: list[int] = []
        for row in grid:
            if not isinstance(row, list) or len(row) != width:
                return None
            flat.extend(int(v) for v in row)
        return flat
    if len(grid) != total:
        return None
    return [int(v) for v in grid]  # type: ignore[arg-type]


def _normalize_voxel_endpoints(
    endpoints: dict[int, Any] | list[list[int]] | list[int],
    layers: int,
    height: int,
    width: int,
) -> tuple[dict[int, tuple[int, int]] | None, str]:
    total = layers * height * width
    if isinstance(endpoints, list):
        flat = _flatten_grid(endpoints, layers, height, width)
        if flat is None:
            return None, "puzzle_dimensions_mismatch"
        by_color: dict[int, list[int]] = {}
        for idx, val in enumerate(flat):
            if val >= 0:
                by_color.setdefault(val, []).append(idx)
        out: dict[int, tuple[int, int]] = {}
        for col, idxs in by_color.items():
            if len(idxs) != 2:
                return None, f"bad_endpoint_count_color_{col}"
            out[col] = (idxs[0], idxs[1])
        return out, "ok"

    def _to_flat(pt: Any) -> int | None:
        if isinstance(pt, int) and not isinstance(pt, bool):
            return pt if 0 <= pt < total else None
        if isinstance(pt, (list, tuple)):
            if len(pt) == 2:
                fr, c = int(pt[0]), int(pt[1])
                if 0 <= fr < layers * height and 0 <= c < width:
                    return fr * width + c
                return None
            if len(pt) == 3:
                z, r, c = int(pt[0]), int(pt[1]), int(pt[2])
                if 0 <= z < layers and 0 <= r < height and 0 <= c < width:
                    return voxel_to_flat(z, r, c, height, width)
                return None
        return None

    out = {}
    used: set[int] = set()
    for raw_c, pair in endpoints.items():
        col = int(raw_c)
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None, f"bad_endpoint_pair_color_{col}"
        s = _to_flat(pair[0])
        e = _to_flat(pair[1])
        if s is None or e is None or s == e:
            return None, f"invalid_endpoint_coords_color_{col}"
        if s in used or e in used:
            return None, f"overlapping_endpoint_color_{col}"
        used.add(s)
        used.add(e)
        out[col] = (s, e)
    return out, "ok"


def verify_voxel_solution(
    sol: list[list[int]] | list[int],
    endpoints: dict[int, Any] | list[list[int]] | list[int],
    layers: int,
    height: int,
    width: int,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    blocked: set[int] | frozenset[int] | None = None,
) -> tuple[bool, str]:
    """Verify a 3D voxel solution against true 6-neighbor adjacency."""
    if layers < 1 or height < 1 or width < 1:
        return False, "invalid_dimensions"
    flat_sol = _flatten_grid(sol, layers, height, width)
    if flat_sol is None:
        return False, "dimensions_mismatch"
    ep_map, ep_msg = _normalize_voxel_endpoints(endpoints, layers, height, width)
    if ep_map is None:
        return False, ep_msg

    blocked_set = blocked or frozenset()
    total = layers * height * width
    for i in range(total):
        if i in blocked_set:
            if flat_sol[i] >= 0:
                return False, f"blocked_cell_used@{i}"
            continue
        if fill_all and flat_sol[i] < 0:
            return False, f"unfilled@{i}"

    for c, (s, e) in ep_map.items():
        if s in blocked_set or e in blocked_set:
            return False, f"blocked_endpoint_c{c}"
        if flat_sol[s] != c or flat_sol[e] != c:
            return False, f"endpoint_mismatch_c{c}"

    nbrs = build_voxel_neighbors(layers, height, width, blocked_set)
    colors_present = {v for v in flat_sol if v >= 0}
    for c in colors_present:
        if c not in ep_map:
            return False, f"orphan_color_{c}"

    for c, (s, e) in ep_map.items():
        cells = [i for i, v in enumerate(flat_sol) if v == c]
        cell_set = set(cells)
        if s not in cell_set or e not in cell_set:
            return False, f"missing_endpoint_c{c}"
        adj = {u: [v for v in nbrs[u] if v in cell_set] for u in cells}
        if forbid_self_touch:
            if len(adj[s]) != 1 or len(adj[e]) != 1:
                return False, f"bad_endpoint_deg_c{c}"
            for u in cells:
                if u != s and u != e and len(adj[u]) != 2:
                    return False, f"bad_mid_deg_c{c}"
        seen = {s}
        stack = [s]
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        if len(seen) != len(cells):
            return False, f"disconnected_c{c}"
        if e not in seen:
            return False, f"endpoints_disconnected_c{c}"

    return True, "ok"


def _at_most_k(lits: list[int], k: int) -> list[list[int]]:
    if k >= len(lits):
        return []
    return [[-x for x in combo] for combo in combinations(lits, k + 1)]


def _at_least_k(lits: list[int], k: int) -> list[list[int]]:
    n = len(lits)
    if k <= 0:
        return []
    if k > n:
        return [[]]
    return [list(combo) for combo in combinations(lits, n - k + 1)]


def _flat_to_2d(flat: list[int], rows: int, cols: int) -> list[list[int]]:
    return [flat[r * cols : (r + 1) * cols] for r in range(rows)]


def _solve_voxel_dfs(
    layers: int,
    height: int,
    width: int,
    ep_map: dict[int, tuple[int, int]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int,
    max_nodes: int,
    blocked_set: frozenset[int],
) -> tuple[list[list[list[int]]], int, bool]:
    total = layers * height * width
    rows = layers * height
    cols = width
    nbrs = build_voxel_neighbors(layers, height, width, blocked_set)
    orig_colors = sorted(ep_map.keys())
    num_colors = len(orig_colors)
    if num_colors == 0:
        return ([[[-1] * cols for _ in range(rows)]] if not fill_all else []), 0, False

    grid = [-1] * total
    for bi in blocked_set:
        grid[bi] = -2
    heads = [0] * num_colors
    goals = [0] * num_colors
    done = [False] * num_colors
    for ci, orig_c in enumerate(orig_colors):
        s, e = ep_map[orig_c]
        grid[s] = ci
        grid[e] = ci
        heads[ci] = s
        goals[ci] = e

    rem = total - len(blocked_set) - 2 * num_colors
    active_count = num_colors
    visited = [0] * total
    stamp = 0
    solutions: list[list[list[int]]] = []
    seen: set[tuple[int, ...]] = set()
    nodes = 0
    hit_limit = False

    def has_dead_end(last_placed: int) -> bool:
        nonlocal stamp
        if not fill_all:
            return False
        for i in range(total):
            if grid[i] != -1:
                continue
            deg = 0
            for ni in nbrs[i]:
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
            pn = nbrs[last_placed]
            occ_or_edge = 6 - len(pn)
            for ni in pn:
                if grid[ni] != -1:
                    occ_or_edge += 1
            if occ_or_edge < 2:
                return False
        stamp += 1
        cur_stamp = stamp
        for i in range(total):
            if grid[i] != -1 or visited[i] == cur_stamp:
                continue
            touches_active = False
            stack = [i]
            visited[i] = cur_stamp
            while stack:
                cur = stack.pop()
                for ni in nbrs[cur]:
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
                mapped = [-1 if v < 0 else orig_colors[v] for v in grid]
                solutions.append(_flat_to_2d(mapped, rows, cols))
            return

        best_c = -1
        best_moves: list[int] = []
        best_len = 8
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            mv: list[int] = []
            for ni in nbrs[h]:
                if ni == g or grid[ni] == -1:
                    if forbid_self_touch:
                        bad = False
                        for ai in nbrs[ni]:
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


def _solve_voxel_sat(
    layers: int,
    height: int,
    width: int,
    ep_map: dict[int, tuple[int, int]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int,
    max_nodes: int,
    blocked_set: frozenset[int],
    solver_name: str,
) -> tuple[list[list[list[int]]], int, bool]:
    from pysat.solvers import Solver

    total = layers * height * width
    rows = layers * height
    cols = width
    nbrs = build_voxel_neighbors(layers, height, width, blocked_set)
    orig_colors = sorted(ep_map.keys())
    num_colors = len(orig_colors)
    if num_colors == 0:
        return ([[[-1] * cols for _ in range(rows)]] if not fill_all else []), 0, False

    next_var = 1

    def new_var() -> int:
        nonlocal next_var
        v = next_var
        next_var += 1
        return v

    ep_color: dict[int, int] = {}
    for ci, orig_c in enumerate(orig_colors):
        s, e = ep_map[orig_c]
        ep_color[s] = ci
        ep_color[e] = ci

    x = [[new_var() for _ in range(num_colors)] for _ in range(total)]
    edge_var: dict[tuple[int, int], int] = {}
    inc: list[list[int]] = [[] for _ in range(total)]
    for u in range(total):
        if u in blocked_set:
            continue
        for v in nbrs[u]:
            if u < v:
                ev = new_var()
                edge_var[(u, v)] = ev
                inc[u].append(ev)
                inc[v].append(ev)

    occ: list[int] | None = None if fill_all else [new_var() for _ in range(total)]
    clauses: list[list[int]] = []

    for i in range(total):
        xi = x[i]
        if i in blocked_set:
            for c in range(num_colors):
                clauses.append([-xi[c]])
            if occ is not None:
                clauses.append([-occ[i]])
            continue
        fixed_c = ep_color.get(i)
        if fixed_c is not None:
            for c in range(num_colors):
                clauses.append([xi[c] if c == fixed_c else -xi[c]])
            if occ is not None:
                clauses.append([occ[i]])
        else:
            for c1 in range(num_colors):
                for c2 in range(c1 + 1, num_colors):
                    clauses.append([-xi[c1], -xi[c2]])
            if fill_all:
                clauses.append(list(xi))
            else:
                assert occ is not None
                oi = occ[i]
                for c in range(num_colors):
                    clauses.append([-xi[c], oi])
                clauses.append([-oi, *xi])

    for i in range(total):
        if i in blocked_set:
            continue
        ev_list = inc[i]
        if i in ep_color:
            clauses.extend(_at_least_k(ev_list, 1))
            clauses.extend(_at_most_k(ev_list, 1))
        elif fill_all:
            clauses.extend(_at_least_k(ev_list, 2))
            clauses.extend(_at_most_k(ev_list, 2))
        else:
            assert occ is not None
            oi = occ[i]
            for ev in ev_list:
                clauses.append([-ev, oi])
            for cl in _at_least_k(ev_list, 2):
                clauses.append([-oi, *cl])
            for cl in _at_most_k(ev_list, 2):
                clauses.append([-oi, *cl])

    for (u, v), ev in edge_var.items():
        xu, xv = x[u], x[v]
        for c in range(num_colors):
            clauses.append([-ev, -xu[c], xv[c]])
            clauses.append([-ev, xu[c], -xv[c]])
            if forbid_self_touch:
                clauses.append([-xu[c], -xv[c], ev])

    try:
        sat = Solver(name=solver_name, bootstrap_with=clauses)
    except Exception:
        sat = Solver(name="g4", bootstrap_with=clauses)

    edge_items = list(edge_var.items())
    solutions: list[list[list[int]]] = []
    seen_grids: set[tuple[int, ...]] = set()
    conflicts = 0
    hit_limit = False

    try:
        while len(solutions) < max_solutions:
            if max_nodes > 0:
                sat.conf_budget(max(1000, max_nodes - conflicts))
                res = sat.solve_limited(expect_interrupt=True)
            else:
                res = sat.solve()
            stats = sat.accum_stats()
            if stats:
                conflicts = int(stats.get("conflicts", conflicts))
            if res is None:
                hit_limit = True
                break
            if not res:
                break
            model = sat.get_model()
            if model is None:
                break
            truth = bytearray(next_var)
            for lit in model:
                if 0 < lit < next_var:
                    truth[lit] = 1

            adj: list[list[tuple[int, int]]] = [[] for _ in range(total)]
            for (u, v), ev in edge_items:
                if truth[ev]:
                    adj[u].append((v, ev))
                    adj[v].append((u, ev))

            visited = bytearray(total)
            cycle_clauses: list[list[int]] = []
            for start in range(total):
                if visited[start] or not adj[start]:
                    continue
                comp_edges: set[int] = set()
                has_ep = False
                stack = [start]
                visited[start] = 1
                while stack:
                    cur = stack.pop()
                    if cur in ep_color:
                        has_ep = True
                    for nxt, ev in adj[cur]:
                        comp_edges.add(ev)
                        if not visited[nxt]:
                            visited[nxt] = 1
                            stack.append(nxt)
                if not has_ep and comp_edges:
                    cycle_clauses.append([-ev for ev in comp_edges])
            if cycle_clauses:
                for cl in cycle_clauses:
                    sat.add_clause(cl)
                continue

            flat_grid = [-1] * total
            block_clause: list[int] = []
            for i in range(total):
                xi = x[i]
                assigned = -1
                for c in range(num_colors):
                    if truth[xi[c]]:
                        assigned = c
                        break
                if assigned != -1:
                    flat_grid[i] = orig_colors[assigned]
                for c in range(num_colors):
                    lit = xi[c]
                    block_clause.append(-lit if truth[lit] else lit)
            sig = tuple(flat_grid)
            if sig not in seen_grids:
                seen_grids.add(sig)
                solutions.append(_flat_to_2d(flat_grid, rows, cols))
            sat.add_clause(block_clause)
    finally:
        sat.delete()

    return solutions, conflicts, hit_limit


def solve_voxel_puzzle(
    layers: int,
    height: int,
    width: int,
    endpoints: dict[int, Any] | list[list[int]] | list[int],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 200000,
    prefer_sat: bool = True,
    blocked: set[int] | frozenset[int] | None = None,
    solver_name: str = "cadical195",
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve a 3D voxel puzzle via `python-sat` (when available) or pure-stdlib DFS.

    Returns `(solutions, nodes_or_conflicts, hit_limit)` where each solution is a
    flattened 2D grid of shape `(layers * height) x width`.
    """
    if layers < 1 or height < 1 or width < 1:
        raise ValueError(f"Voxel dimensions must be >= 1, got {layers}x{height}x{width}")
    ep_map, msg = _normalize_voxel_endpoints(endpoints, layers, height, width)
    if ep_map is None:
        raise ValueError(f"Invalid voxel endpoints: {msg}")
    blocked_set = frozenset(blocked) if blocked else frozenset()
    if prefer_sat and sat_available():
        return _solve_voxel_sat(
            layers,
            height,
            width,
            ep_map,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            max_nodes=max_nodes,
            blocked_set=blocked_set,
            solver_name=solver_name,
        )
    return _solve_voxel_dfs(
        layers,
        height,
        width,
        ep_map,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        max_solutions=max_solutions,
        max_nodes=max_nodes,
        blocked_set=blocked_set,
    )


def _can_merge_paths(
    path_a: list[int],
    end_a: int,
    path_b: list[int],
    end_b: int,
    nbrs: tuple[tuple[int, ...], ...],
    owner: list[int],
    color_b: int,
    forbid_self_touch: bool,
) -> bool:
    u = path_a[end_a]
    v = path_b[end_b]
    if v not in nbrs[u]:
        return False
    if not forbid_self_touch:
        return True
    for x in path_a:
        for w in nbrs[x]:
            if owner[w] == color_b and not (x == u and w == v):
                return False
    return True


def _merge_two_paths(path_a: list[int], end_a: int, path_b: list[int], end_b: int) -> list[int]:
    a_seq = list(reversed(path_a)) if end_a == 0 else list(path_a)
    b_seq = list(path_b) if end_b == 0 else list(reversed(path_b))
    return a_seq + b_seq


def _partition_voxel_grid(
    layers: int,
    height: int,
    width: int,
    nbrs: tuple[tuple[int, ...], ...],
    num_colors: int,
    forbid_self_touch: bool,
    rng: random.Random,
    min_path_len: int = 3,
    scramble_steps: int | None = None,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Partition a `layers x H x W` voxel cuboid via constructive lines + MCMC scramble."""
    n = layers * height * width
    if num_colors < 1 or n < num_colors * min_path_len:
        return None

    # Build initial guaranteed self-touch-free straight lines along a valid axis.
    axis_choices: list[int] = []
    dims = (layers, height, width)
    for ax, dim_len in enumerate(dims):
        if dim_len >= min_path_len:
            axis_choices.append(ax)
    if not axis_choices:
        max_dim = max(dims)
        axis_choices = [ax for ax, dim_len in enumerate(dims) if dim_len == max_dim]
    axis = rng.choice(axis_choices)

    paths: list[list[int]] = []
    if axis == 0:
        for r in range(height):
            for c in range(width):
                paths.append([voxel_to_flat(z, r, c, height, width) for z in range(layers)])
    elif axis == 1:
        for z in range(layers):
            for c in range(width):
                paths.append([voxel_to_flat(z, r, c, height, width) for r in range(height)])
    else:
        for z in range(layers):
            for r in range(height):
                paths.append([voxel_to_flat(z, r, c, height, width) for c in range(width)])

    owner = [-1] * n
    for ci, p in enumerate(paths):
        for u in p:
            owner[u] = ci

    def _steal_step(allow_short: bool) -> bool:
        a = rng.randrange(len(paths))
        pa = paths[a]
        end_a = 0 if rng.random() < 0.5 else -1
        u = pa[end_a]
        cand_nbs = list(nbrs[u])
        rng.shuffle(cand_nbs)
        for v in cand_nbs:
            b = owner[v]
            if b == a or b < 0:
                continue
            pb = paths[b]
            min_len_b = 2 if allow_short else min_path_len
            if len(pb) <= min_len_b:
                continue
            if v == pb[0]:
                end_b = 0
            elif v == pb[-1]:
                end_b = -1
            else:
                continue
            if forbid_self_touch:
                bad = False
                for w in nbrs[v]:
                    if w != u and owner[w] == a:
                        bad = True
                        break
                if bad:
                    continue
            if end_b == 0:
                pb.pop(0)
            else:
                pb.pop()
            if end_a == 0:
                pa.insert(0, v)
            else:
                pa.append(v)
            owner[v] = a
            return True
        return False

    # Adjust path count to `num_colors` via invariant-preserving splits and merges.
    adjust_guard = 0
    while len(paths) < num_colors and adjust_guard < 500:
        adjust_guard += 1
        splittable = [i for i, p in enumerate(paths) if len(p) >= 2 * min_path_len]
        if splittable:
            ci = rng.choice(splittable)
            p = paths[ci]
            cut = rng.randint(min_path_len, len(p) - min_path_len)
            left, right = p[:cut], p[cut:]
            paths[ci] = left
            new_ci = len(paths)
            paths.append(right)
            for u in right:
                owner[u] = new_ci
        else:
            _steal_step(allow_short=False)

    while len(paths) > num_colors and adjust_guard < 1500:
        adjust_guard += 1
        idxs = list(range(len(paths)))
        rng.shuffle(idxs)
        merged = False
        # Prefer merging short paths first if any are below min_path_len.
        idxs.sort(key=lambda i: len(paths[i]))
        for a in idxs:
            pa = paths[a]
            for end_a in (0, -1):
                u = pa[end_a]
                nbs = list(nbrs[u])
                rng.shuffle(nbs)
                for v in nbs:
                    b = owner[v]
                    if b == a or b < 0:
                        continue
                    pb = paths[b]
                    if v == pb[0]:
                        end_b = 0
                    elif v == pb[-1]:
                        end_b = -1
                    else:
                        continue
                    if _can_merge_paths(pa, end_a, pb, end_b, nbrs, owner, b, forbid_self_touch):
                        comb = _merge_two_paths(pa, end_a, pb, end_b)
                        keep, drop = (a, b) if a < b else (b, a)
                        paths[keep] = comb
                        paths.pop(drop)
                        for idx_p, pp in enumerate(paths):
                            for cell in pp:
                                owner[cell] = idx_p
                        merged = True
                        break
                if merged:
                    break
            if merged:
                break
        if not merged:
            _steal_step(allow_short=True)

    if len(paths) != num_colors or any(len(p) < min_path_len for p in paths):
        return None

    # MCMC scramble: endpoint steals + split-merges preserving self-touch-free invariant.
    steps = scramble_steps if scramble_steps is not None else max(160, n * 6)
    for _ in range(steps):
        if rng.random() < 0.85:
            _steal_step(allow_short=False)
        else:
            # Attempt a split-and-merge move to change path topology.
            a = rng.randrange(num_colors)
            pa = paths[a]
            end_a = 0 if rng.random() < 0.5 else -1
            u = pa[end_a]
            nbs = list(nbrs[u])
            rng.shuffle(nbs)
            for v in nbs:
                b = owner[v]
                if b == a or b < 0:
                    continue
                pb = paths[b]
                if v == pb[0]:
                    end_b = 0
                elif v == pb[-1]:
                    end_b = -1
                else:
                    continue
                if not _can_merge_paths(pa, end_a, pb, end_b, nbrs, owner, b, forbid_self_touch):
                    continue
                splittable = [
                    i for i in range(num_colors) if i != a and i != b and len(paths[i]) >= 2 * min_path_len
                ]
                if not splittable:
                    continue
                c = rng.choice(splittable)
                pc = paths[c]
                cut = rng.randint(min_path_len, len(pc) - min_path_len)
                comb = _merge_two_paths(pa, end_a, pb, end_b)
                left, right = pc[:cut], pc[cut:]
                paths[a] = comb
                paths[c] = left
                paths[b] = right
                for cell in comb:
                    owner[cell] = a
                for cell in right:
                    owner[cell] = b
                break

    sol = [-1] * n
    eps: dict[int, tuple[int, int]] = {}
    for c, p in enumerate(paths):
        for u in p:
            sol[u] = c
        eps[c] = (p[0], p[-1])
    return sol, eps


def canon_voxel_puzzle(
    endpoints: dict[int, tuple[int, int]],
    layers: int,
    height: int,
    width: int,
) -> tuple[int, ...]:
    """Canonicalize a 3D voxel puzzle under valid 3D axis symmetries + color relabeling."""
    dims = (layers, height, width)
    total = layers * height * width
    base = [-1] * total
    for c, (s, e) in endpoints.items():
        base[s] = c
        base[e] = c

    valid_perms = [p for p in permutations((0, 1, 2)) if (dims[p[0]], dims[p[1]], dims[p[2]]) == dims]
    best: list[int] | None = None
    for perm in valid_perms:
        for flips in product((False, True), repeat=3):
            remap: dict[int, int] = {}
            nxt = 0
            cand: list[int] = []
            for z in range(layers):
                for r in range(height):
                    for c in range(width):
                        coord = (z, r, c)
                        sz = (dims[perm[0]] - 1 - coord[perm[0]]) if flips[0] else coord[perm[0]]
                        sr = (dims[perm[1]] - 1 - coord[perm[1]]) if flips[1] else coord[perm[1]]
                        sc = (dims[perm[2]] - 1 - coord[perm[2]]) if flips[2] else coord[perm[2]]
                        val = base[(sz * height + sr) * width + sc]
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


def generate_voxel_puzzle(
    layers: int,
    height: int,
    width: int,
    num_colors: int,
    rng: random.Random,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    min_path_len: int = 3,
    max_attempts: int = 400,
    min_interlayer_colors: int = 2,
    prefer_sat: bool = True,
    cache: CacheSession | None = None,
) -> dict[str, Any] | None:
    """Generate a uniquely-solvable 3D voxel level dict ready for FLPK v2 encoding."""
    if layers < 2 or height < 1 or width < 1:
        raise ValueError(f"Voxel puzzles require layers >= 2 and H,W >= 1, got {layers}x{height}x{width}")
    nbrs = build_voxel_neighbors(layers, height, width)
    rows = layers * height
    cols = width
    min_cross = min(min_interlayer_colors, num_colors)
    bkey = (
        blake2b_16(f"voxel:v1:{layers}x{height}x{width}:fill={int(bool(fill_all))}")
        if cache is not None
        else b""
    )

    for _ in range(max_attempts):
        res = _partition_voxel_grid(
            layers,
            height,
            width,
            nbrs,
            num_colors=num_colors,
            forbid_self_touch=forbid_self_touch,
            rng=rng,
            min_path_len=min_path_len,
        )
        if res is None:
            continue
        flat_sol, eps_flat = res
        # Require enough colors to span multiple Z layers so puzzles feel genuinely 3D.
        interlayer = 0
        for c in range(num_colors):
            zs = {flat_to_voxel(i, height, width)[0] for i, v in enumerate(flat_sol) if v == c}
            if len(zs) >= 2:
                interlayer += 1
        if interlayer < min_cross:
            continue

        sol_2d = _flat_to_2d(flat_sol, rows, cols)
        ok, _msg = verify_voxel_solution(
            sol_2d,
            eps_flat,
            layers,
            height,
            width,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
        )
        if not ok:
            continue

        psig = (
            canonical_graph_puzzle_sig(
                layers * height * width,
                eps_flat,
                symmetry_key=canon_voxel_puzzle(eps_flat, layers, height, width),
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
                forbid_self_touch=forbid_self_touch,
                strict_unique=False,
                max_solver_nodes=200000,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols, _nodes, hit_limit = solve_voxel_puzzle(
                layers,
                height,
                width,
                eps_flat,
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
            if hit_limit or len(sols) != 1:
                continue

        puzzle_2d = [[-1] * cols for _ in range(rows)]
        endpoints_2d: dict[int, list[list[int]]] = {}
        for c, (s, e) in sorted(eps_flat.items()):
            sr, sc = divmod(s, cols)
            er, ec = divmod(e, cols)
            puzzle_2d[sr][sc] = c
            puzzle_2d[er][ec] = c
            endpoints_2d[c] = [[sr, sc], [er, ec]]

        return {
            "rows": rows,
            "cols": cols,
            "layers": layers,
            "layer_rows": height,
            "layer_cols": width,
            "num_colors": num_colors,
            "fill_all": fill_all,
            "forbid_self_touch": forbid_self_touch,
            "puzzle": puzzle_2d,
            "endpoints": endpoints_2d,
            "solutions": [sol_2d],
            "extra_tlvs": [encode_layer_count_tlv(layers)],
        }
    return None


def generate_voxel_pack(
    count_3x3x3: int = 8,
    count_4x4x4: int = 4,
    seed: int = 20260402,
    title: str = "3D Voxel Layers",
    prefer_sat: bool = True,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate unique `3x3x3` and `4x4x4` voxel levels and encode as FLPK v2."""
    rng = random.Random(seed)
    all_levels: list[dict[str, Any]] = []
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id="voxel3d-sample", replace_pack=True)
    try:
        specs: list[tuple[int, int, int, int, tuple[int, ...], int]] = [
            (3, 3, 3, count_3x3x3, (5, 6), 2),
            (4, 4, 4, count_4x4x4, (11, 12, 13, 14), 5),
        ]
        for layers, height, width, target, color_choices, min_inter in specs:
            seen_canon: set[tuple[int, ...]] = set()
            batch: list[dict[str, Any]] = []
            budget = target * 120
            tries = 0
            while len(batch) < target and tries < budget:
                tries += 1
                nc = color_choices[len(batch) % len(color_choices)]
                lvl = generate_voxel_puzzle(
                    layers=layers,
                    height=height,
                    width=width,
                    num_colors=nc,
                    rng=rng,
                    fill_all=True,
                    forbid_self_touch=True,
                    min_path_len=3,
                    max_attempts=120,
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
                key = canon_voxel_puzzle(eps_flat, layers, height, width)
                ckey = canonical_corpus_dedupe_key(lvl)
                if key in seen_canon or session.has_emitted(ckey):
                    continue
                seen_canon.add(key)
                session.record_emitted(ckey)
                batch.append(lvl)
            if len(batch) < target:
                raise RuntimeError(
                    f"Generated only {len(batch)}/{target} unique {layers}x{height}x{width} voxel levels"
                )
            batch.sort(key=lambda item: (item["num_colors"], compute_fun_score(item)))
            all_levels.extend(batch)
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    raw = encode_pack_v2(
        all_levels,
        title=title,
        fill_all=True,
        forbid_self_touch=True,
        category="3d",
        tags=["3d", "voxel", "layers"],
    )
    return raw, all_levels


def write_voxel_sample_pack(output_path: Path | str = "packs/voxel3d-sample.flp.gz") -> Path:
    """Generate and write `packs/voxel3d-sample.flp.gz` (8 3x3x3 + 4 4x4x4 unique levels)."""
    raw, _levels = generate_voxel_pack(count_3x3x3=8, count_4x4x4=4, title="3D Voxel Layers")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wb", compresslevel=9) as f:
        f.write(raw)
    return out


if __name__ == "__main__":
    written = write_voxel_sample_pack()
    print(f"Wrote {written} ({written.stat().st_size:,} bytes)")
