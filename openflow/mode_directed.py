"""One-Way Arrows (directed edges, FLPK v2 TLV 0x8B) solver, verifier, and generator.

Semantics:
- Directed edges are ordered adjacent cell pairs ``(from_cell, to_cell)``.
- Each color forms a simple path between its two endpoints oriented in either
  direction (``ep0 -> ep1`` or ``ep1 -> ep0``). Stepping in the reverse
  direction ``to_cell -> from_cell`` of any directed edge is always forbidden.
- When ``fill_all=True``, every directed edge ``(from_cell, to_cell)`` is a
  mandatory gate that must be traversed forward by some color's oriented flow.
"""

from __future__ import annotations

import gzip
import random
import struct
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
    normalize_pack_id,
)
from openflow.generators import generate_partition, generate_partition_rewire
from openflow.geometry import (
    Coord,
    WallEdge,
    _transform_coord,
    build_grid_neighbors,
    compute_level_metrics,
    endpoints_to_grid,
    normalize_blocked,
    normalize_walls,
    normalize_warps,
    verify_solution_paths,
)
from openflow.pack import compute_fun_score, encode_pack_v2
from openflow.solvers import solve_puzzle

TLV_DIRECTED_EDGES = 0x8B
DirectedEdge = tuple[int, int]


def normalize_directed_edges(
    directed_edges: object,
    rows: int,
    cols: int,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> list[DirectedEdge]:
    """Normalize ordered directed edges into sorted unique flat ``(from_cell, to_cell)`` pairs."""
    if not directed_edges:
        return []
    total = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    out: set[DirectedEdge] = set()
    for item in directed_edges:  # type: ignore[union-attr]
        a, b = item
        if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
            r1, c1 = int(a[0]), int(a[1])
            r2, c2 = int(b[0]), int(b[1])
            if not (0 <= r1 < rows and 0 <= c1 < cols and 0 <= r2 < rows and 0 <= c2 < cols):
                continue
            u = r1 * cols + c1
            v = r2 * cols + c2
        elif not isinstance(a, (list, tuple)) and not isinstance(b, (list, tuple)):
            u = int(a)
            v = int(b)
            if not (0 <= u < total and 0 <= v < total):
                continue
            r1, c1 = divmod(u, cols)
            r2, c2 = divmod(v, cols)
        else:
            continue
        if u == v or u in blocked_set or v in blocked_set:
            continue
        undir = (u, v) if u < v else (v, u)
        is_adj = abs(r1 - r2) + abs(c1 - c2) == 1
        if is_adj:
            if undir in wall_set:
                continue
        elif undir not in warp_set:
            continue
        out.add((u, v))
    return sorted(out)


def directed_edges_to_json(
    directed_edges: list[DirectedEdge] | set[DirectedEdge],
    cols: int,
) -> list[list[list[int]]]:
    """Convert flat directed edge pairs to JSON coord pairs ``[[[r1, c1], [r2, c2]], ...]``."""
    out: list[list[list[int]]] = []
    for u, v in sorted(directed_edges):
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        out.append([[r1, c1], [r2, c2]])
    return out


def encode_directed_edges_tlv(
    directed_edges: object,
    rows: int,
    cols: int,
) -> tuple[int, bytes]:
    """Pack directed edges into FLPK v2 TLV ``0x8B`` ``(<H count + count * <HH)``."""
    pairs = normalize_directed_edges(directed_edges, rows, cols)
    payload = struct.pack("<H", len(pairs)) + b"".join(struct.pack("<HH", u, v) for u, v in pairs)
    return TLV_DIRECTED_EDGES, payload


def decode_directed_edges_tlv(payload: bytes) -> list[DirectedEdge]:
    """Decode FLPK v2 TLV ``0x8B`` payload into ordered flat ``(u, v)`` pairs."""
    if len(payload) < 2:
        raise ValueError("Truncated TLV_DIRECTED_EDGES count")
    (count,) = struct.unpack_from("<H", payload, 0)
    expected = 2 + count * 4
    if len(payload) != expected:
        raise ValueError(
            f"Truncated TLV_DIRECTED_EDGES payload: got {len(payload)} bytes, expected {expected}"
        )
    pairs: list[DirectedEdge] = []
    seen: set[DirectedEdge] = set()
    for i in range(count):
        u, v = struct.unpack_from("<HH", payload, 2 + i * 4)
        if u != v and (u, v) not in seen:
            seen.add((u, v))
            pairs.append((u, v))
    return pairs


def _find_valid_directed_hamiltonian(
    cells: list[int],
    ep0: int,
    ep1: int,
    adj: dict[int, list[int]],
    dir_set: set[DirectedEdge],
    required_edges: set[DirectedEdge],
) -> set[DirectedEdge] | None:
    """Find a valid oriented Hamiltonian path ep0..ep1 covering required_edges."""
    n = len(cells)
    visited: set[int] = {ep0}
    used_req: set[DirectedEdge] = set()
    traversed_fwd: list[DirectedEdge] = []
    traversed_bwd: list[DirectedEdge] = []

    def dfs(cur: int, orient: int) -> set[DirectedEdge] | None:
        if len(visited) == n:
            if cur != ep1:
                return None
            if len(used_req) != len(required_edges):
                return None
            if orient & 1:
                return set(traversed_fwd)
            if orient & 2:
                return set(traversed_bwd)
            return None

        for nxt in adj[cur]:
            if nxt in visited:
                continue
            if nxt == ep1 and len(visited) + 1 != n:
                continue
            new_orient = orient
            is_fwd = (cur, nxt) in dir_set
            is_rev = (nxt, cur) in dir_set
            if is_fwd:
                new_orient &= ~2
            if is_rev:
                new_orient &= ~1
            if new_orient == 0:
                continue

            visited.add(nxt)
            added_req: DirectedEdge | None = None
            if is_fwd:
                traversed_fwd.append((cur, nxt))
                if (cur, nxt) in required_edges:
                    used_req.add((cur, nxt))
                    added_req = (cur, nxt)
            if is_rev:
                traversed_bwd.append((nxt, cur))
                if (nxt, cur) in required_edges:
                    used_req.add((nxt, cur))
                    added_req = (nxt, cur)

            res = dfs(nxt, new_orient)
            if res is not None:
                return res

            if added_req is not None:
                used_req.discard(added_req)
            if is_rev:
                traversed_bwd.pop()
            if is_fwd:
                traversed_fwd.pop()
            visited.discard(nxt)
        return None

    return dfs(ep0, 3)


def verify_directed_solution(
    sol: list[list[int]],
    puzzle: list[list[int]],
    rows: int,
    cols: int,
    directed_edges: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[bool, str]:
    """Verify a Flow solution against one-way directed edge rules."""
    ok, reason = verify_solution_paths(
        sol,
        puzzle,
        rows,
        cols,
        fill_all,
        forbid_self_touch,
        walls=walls,
        warps=warps,
        blocked=blocked,
    )
    if not ok:
        return False, reason

    dir_list = normalize_directed_edges(directed_edges, rows, cols, warps=warps)
    if not dir_list:
        return True, "ok"

    dir_set = set(dir_list)
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs_table = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)

    # Check if any arrow is blocked by walls/void cells when fill_all=True.
    if fill_all:
        for u, v in dir_list:
            if v not in nbrs_table[u]:
                return False, f"unreachable_directed_gate@{u}->{v}"
            r1, c1 = divmod(u, cols)
            r2, c2 = divmod(v, cols)
            if sol[r1][c1] < 0 or sol[r1][c1] != sol[r2][c2]:
                return False, f"untraversed_directed_gate@{u}->{v}"

    puzzle_eps: dict[int, list[int]] = {}
    for r in range(rows):
        for c in range(cols):
            pe = puzzle[r][c]
            if pe != -1:
                puzzle_eps.setdefault(pe, []).append(r * cols + c)

    traversed_arrows: set[DirectedEdge] = set()
    for col, eps in sorted(puzzle_eps.items()):
        ep0, ep1 = eps[0], eps[1]
        cells = [r * cols + c for r in range(rows) for c in range(cols) if sol[r][c] == col]
        cell_set = set(cells)
        adj = {u: [v for v in nbrs_table[u] if v in cell_set] for u in cells}

        if forbid_self_touch:
            # Unique simple path from ep0 to ep1.
            path = [ep0]
            prev = -1
            cur = ep0
            while cur != ep1:
                nxt = next(v for v in adj[cur] if v != prev)
                path.append(nxt)
                prev, cur = cur, nxt
            fwd_ok = True
            bwd_ok = True
            fwd_used: list[DirectedEdge] = []
            bwd_used: list[DirectedEdge] = []
            for i in range(len(path) - 1):
                a, b = path[i], path[i + 1]
                if (b, a) in dir_set:
                    fwd_ok = False
                    bwd_used.append((b, a))
                if (a, b) in dir_set:
                    bwd_ok = False
                    fwd_used.append((a, b))
            if not fwd_ok and not bwd_ok:
                return False, f"directed_edge_conflict_color_{col}"
            if fwd_ok:
                traversed_arrows.update(fwd_used)
            else:
                traversed_arrows.update(bwd_used)
        else:
            req_in_col = {
                (u, v) for (u, v) in dir_set if fill_all and u in cell_set and v in cell_set
            }
            used = _find_valid_directed_hamiltonian(cells, ep0, ep1, adj, dir_set, req_in_col)
            if used is None:
                return False, f"directed_edge_conflict_color_{col}"
            traversed_arrows.update(used)

    if fill_all:
        missing = dir_set - traversed_arrows
        if missing:
            u, v = min(missing)
            return False, f"untraversed_directed_gate@{u}->{v}"

    return True, "ok"


def solve_puzzle_directed(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    directed_edges: object,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    flood_prune: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve a Flow puzzle with one-way directed edges using flat 1D DFS."""
    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)

    dir_list = normalize_directed_edges(directed_edges, rows, cols, warps=warps)
    if fill_all:
        for u, v in dir_list:
            if v not in nbrs[u]:
                return [], 0, False
    # Filter directed edges to active edges present in nbrs.
    active_dirs = [(u, v) for (u, v) in dir_list if v in nbrs[u]]
    num_dir = len(active_dirs)
    dir_id: dict[DirectedEdge, int] = {e: idx for idx, e in enumerate(active_dirs)}
    used_dir: list[bool] = [False] * num_dir
    used_dir_count = 0

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    grid: list[int] = [-1] * total_cells
    for bi in blocked_set:
        grid[bi] = -2
    heads: list[int] = [0] * num_colors
    goals: list[int] = [0] * num_colors
    done: list[bool] = [False] * num_colors
    # Orientation bitmask per color: bit 0 (1) = ep0->ep1 valid, bit 1 (2) = ep1->ep0 valid.
    orient: list[int] = [3] * num_colors

    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        si = sr * cols + sc
        ei = er * cols + ec
        grid[si] = ci
        grid[ei] = ci
        heads[ci] = si
        goals[ci] = ei

    rem = total_cells - len(blocked_set) - 2 * num_colors
    active_count = num_colors
    visited: list[int] = [0] * total_cells
    stamp = 0
    solutions: list[list[list[int]]] = []
    seen: set[tuple[int, ...]] = set()
    nodes = 0
    hit_limit = False

    def gates_feasible() -> bool:
        if not fill_all or used_dir_count == num_dir:
            return True
        for idx in range(num_dir):
            if used_dir[idx]:
                continue
            u, v = active_dirs[idx]
            gu = grid[u]
            gv = grid[v]
            if gu != -1 and gv != -1:
                if gu != gv or done[gu]:
                    return False
                c = gu
                oc = orient[c]
                if not (
                    (heads[c] == u and goals[c] == v and (oc & 1))
                    or (heads[c] == v and goals[c] == u and (oc & 2))
                ):
                    return False
            elif gu != -1:
                if done[gu]:
                    return False
                c = gu
                oc = orient[c]
                if not ((heads[c] == u and (oc & 1)) or (goals[c] == u and (oc & 2))):
                    return False
            elif gv != -1:
                if done[gv]:
                    return False
                c = gv
                oc = orient[c]
                if not ((heads[c] == v and (oc & 2)) or (goals[c] == v and (oc & 1))):
                    return False
        return True

    def has_dead_end(last_placed: int) -> bool:
        nonlocal stamp
        if not fill_all:
            return False

        for i in range(total_cells):
            if grid[i] != -1:
                continue
            deg = 0
            in_cnt = 0
            out_cnt = 0
            only_in = -1
            only_out = -1
            for ni in nbrs[i]:
                val = grid[ni]
                if val == -1 or (
                    val >= 0 and not done[val] and (ni == heads[val] or ni == goals[val])
                ):
                    deg += 1
                    if (i, ni) not in dir_id:
                        in_cnt += 1
                        only_in = ni
                    if (ni, i) not in dir_id:
                        out_cnt += 1
                        only_out = ni
            if deg < 2 or in_cnt == 0 or out_cnt == 0:
                return True
            if in_cnt == 1 and out_cnt == 1 and only_in == only_out:
                return True

        if not flood_prune or rem == 0:
            return False

        if last_placed >= 0:
            pn = nbrs[last_placed]
            occ_or_edge = 4 - len(pn)
            for ni in pn:
                if grid[ni] != -1:
                    occ_or_edge += 1
            if occ_or_edge < 2:
                return False

        stamp += 1
        cur_stamp = stamp
        for i in range(total_cells):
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
        nonlocal nodes, hit_limit, rem, active_count, used_dir_count
        if len(solutions) >= max_solutions or hit_limit:
            return
        nodes += 1
        if nodes > max_nodes:
            hit_limit = True
            return

        if active_count == 0:
            if fill_all and (rem != 0 or used_dir_count != num_dir):
                return
            sig = tuple(grid)
            if sig not in seen:
                seen.add(sig)
                mapped = [v if v < 0 else orig_colors[v] for v in grid]
                solutions.append([mapped[r * cols : (r + 1) * cols] for r in range(rows)])
            return

        if not gates_feasible():
            return

        best_c = -1
        best_moves: list[tuple[int, int, int]] = []
        best_len = 100
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            oc = orient[c]
            mv: list[tuple[int, int, int]] = []
            for ni in nbrs[h]:
                if ni == g or grid[ni] == -1:
                    fwd_id = dir_id.get((h, ni), -1)
                    rev_id = dir_id.get((ni, h), -1)
                    new_o = oc
                    if fwd_id != -1:
                        new_o &= ~2
                    if rev_id != -1:
                        new_o &= ~1
                    if new_o == 0:
                        continue
                    if forbid_self_touch:
                        bad = False
                        for ai in nbrs[ni]:
                            if ai != h and ai != g and grid[ai] == c:
                                bad = True
                                break
                        if bad:
                            continue
                    used_id = fwd_id if fwd_id != -1 else rev_id
                    mv.append((ni, new_o, used_id))
            n_mv = len(mv)
            if n_mv == 0:
                return
            if n_mv < best_len:
                best_len = n_mv
                best_c = c
                best_moves = mv

        if has_dead_end(last_placed):
            return

        prev_head = heads[best_c]
        prev_orient = orient[best_c]
        goal = goals[best_c]
        for ni, new_o, used_id in best_moves:
            if used_id != -1:
                used_dir[used_id] = True
                used_dir_count += 1
            orient[best_c] = new_o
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
            orient[best_c] = prev_orient
            if used_id != -1:
                used_dir[used_id] = False
                used_dir_count -= 1
            if len(solutions) >= max_solutions or hit_limit:
                return

    if gates_feasible():
        dfs(-1)
    return solutions, nodes, hit_limit


def _extract_oriented_paths(
    sol: list[list[int]],
    endpoints: dict[int, tuple[Coord, Coord]],
    rows: int,
    cols: int,
    rng: random.Random,
    walls: set[WallEdge] | None = None,
    warps: set[WallEdge] | None = None,
) -> dict[int, list[int]]:
    """Trace each color's simple path and assign it a random travel direction."""
    nbrs = build_grid_neighbors(rows, cols, walls, warps)
    paths: dict[int, list[int]] = {}
    for col, (s, e) in endpoints.items():
        si = s[0] * cols + s[1]
        ei = e[0] * cols + e[1]
        cells = {r * cols + c for r in range(rows) for c in range(cols) if sol[r][c] == col}
        path = [si]
        prev = -1
        cur = si
        while cur != ei:
            nxt = next(v for v in nbrs[cur] if v in cells and v != prev)
            path.append(nxt)
            prev, cur = cur, nxt
        if rng.random() < 0.5:
            path.reverse()
        paths[col] = path
    return paths


def _edge_traversed_in_solution(
    sol: list[list[int]],
    u: int,
    v: int,
    cols: int,
) -> bool:
    r1, c1 = divmod(u, cols)
    r2, c2 = divmod(v, cols)
    return sol[r1][c1] >= 0 and sol[r1][c1] == sol[r2][c2]


def generate_directed_puzzle(
    rows: int,
    cols: int,
    num_colors: int,
    rng: random.Random | None = None,
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    min_path_len: int = 3,
    max_path_len: int | None = None,
    min_arrows: int = 3,
    max_arrows: int = 7,
    require_arrows_for_uniqueness: bool = False,
    strict_unique: bool = True,
    max_attempts: int = 250,
    max_nodes: int = 100000,
    cache: CacheSession | None = None,
) -> dict[str, Any] | None:
    """Generate a unique One-Way Arrows puzzle with verified directed edge constraints."""
    rgen = rng if rng is not None else random.Random()
    if max_arrows < min_arrows:
        max_arrows = min_arrows
    check_nst = False if (strict_unique and forbid_self_touch) else forbid_self_touch
    bkey = (
        grid_board_key(rows, cols, fill_all=fill_all, mode="directed")
        if cache is not None
        else b""
    )

    for _ in range(max_attempts):
        part = None
        if fill_all and rows * cols >= 16:
            part, _, _ = generate_partition_rewire(
                rows,
                cols,
                num_colors,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                min_path_len=min_path_len,
                max_path_len=max_path_len,
                rng=rgen,
            )
        if part is None:
            part, _, _ = generate_partition(
                rows,
                cols,
                num_colors,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                min_path_len=min_path_len,
                max_path_len=max_path_len,
                rng=rgen,
                max_nodes=max_nodes,
            )
        if part is None:
            continue
        sol, endpoints = part
        puzzle = endpoints_to_grid(rows, cols, endpoints)

        base_sols, _, base_hit = solve_puzzle(
            rows,
            cols,
            endpoints,
            fill_all=fill_all,
            forbid_self_touch=check_nst,
            max_solutions=2,
            max_nodes=min(max_nodes, 40000),
        )
        if base_hit or not base_sols:
            continue
        if require_arrows_for_uniqueness and len(base_sols) < 2:
            continue

        paths = _extract_oriented_paths(sol, endpoints, rows, cols, rgen)
        all_edges: list[tuple[int, DirectedEdge]] = []
        for col, p in paths.items():
            for i in range(len(p) - 1):
                all_edges.append((col, (p[i], p[i + 1])))
        if len(all_edges) < min_arrows:
            continue

        chosen: list[DirectedEdge] = []
        chosen_set: set[DirectedEdge] = set()
        cur_sols = base_sols

        # Greedily add arrows that eliminate alternative solutions until unique.
        while len(cur_sols) != 1 and len(chosen) < max_arrows:
            alt = next((s for s in cur_sols if s != sol), None)
            if alt is None:
                break
            breaking: list[DirectedEdge] = [
                e
                for _, e in all_edges
                if e not in chosen_set and not _edge_traversed_in_solution(alt, e[0], e[1], cols)
            ]
            if not breaking:
                breaking = [e for _, e in all_edges if e not in chosen_set]
            if not breaking:
                break
            pick = breaking[int(rgen.random() * len(breaking))]
            chosen.append(pick)
            chosen_set.add(pick)
            cur_sols, _, hit = solve_puzzle_directed(
                rows,
                cols,
                endpoints,
                chosen,
                fill_all=fill_all,
                forbid_self_touch=check_nst,
                max_solutions=2,
                max_nodes=min(max_nodes, 40000),
            )
            if hit or not cur_sols:
                break

        if len(cur_sols) != 1 or cur_sols[0] != sol:
            continue

        # Top up to at least min_arrows, encouraging multi-arrow paths for orientation deduction.
        if len(chosen) < min_arrows:
            remaining_edges = [e for _, e in all_edges if e not in chosen_set]
            rgen.shuffle(remaining_edges)
            for e in remaining_edges:
                if len(chosen) >= min_arrows:
                    break
                chosen.append(e)
                chosen_set.add(e)

        pairs = sorted(chosen_set)
        psig = (
            canonical_grid_puzzle_sig(rows, cols, endpoints, directed_edges=pairs)
            if cache is not None
            else b""
        )
        nodes = 0
        need_solve = True
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=forbid_self_touch,
                strict_unique=strict_unique,
                max_solver_nodes=max_nodes,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols, nodes, hit = solve_puzzle_directed(
                rows,
                cols,
                endpoints,
                pairs,
                fill_all=fill_all,
                forbid_self_touch=forbid_self_touch,
                max_solutions=2,
                max_nodes=max_nodes,
            )
            s_strict = len(sols) if forbid_self_touch else -1
            c_strict = bool(hit) if forbid_self_touch else False
            s_loose = -1 if forbid_self_touch else len(sols)
            c_loose = False if forbid_self_touch else bool(hit)
            if not hit and len(sols) == 1 and strict_unique and forbid_self_touch:
                strict_sols, _, strict_hit = solve_puzzle_directed(
                    rows,
                    cols,
                    endpoints,
                    pairs,
                    fill_all=fill_all,
                    forbid_self_touch=False,
                    max_solutions=2,
                    max_nodes=max_nodes,
                )
                s_loose = len(strict_sols)
                c_loose = bool(strict_hit)
            if cache is not None:
                cache.record_solve(
                    bkey,
                    psig,
                    solutions_strict=s_strict,
                    solutions_loose=s_loose,
                    strict_capped=c_strict,
                    loose_capped=c_loose,
                    max_nodes=max_nodes,
                )
            if hit or len(sols) != 1 or sols[0] != sol:
                continue
            if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
                continue

        ok, _ = verify_directed_solution(
            sol,
            puzzle,
            rows,
            cols,
            pairs,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
        )
        if not ok:
            continue

        dir_json = directed_edges_to_json(pairs, cols)
        lvl: dict[str, Any] = {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": fill_all,
            "forbid_self_touch": forbid_self_touch,
            "endpoints": endpoints,
            "puzzle": puzzle,
            "solutions": [sol],
            "directed_edges": dir_json,
        }
        m = compute_level_metrics(lvl)
        fscore = round(compute_fun_score(lvl) + 0.7 * len(pairs), 2)
        lvl["metrics"] = {
            "total_turns": int(m["turn_count"]),
            "solver_nodes": int(nodes),
            "fun_score": fscore,
        }
        return lvl

    return None


def _canonical_directed_key(
    puzzle: list[list[int]],
    pairs: list[DirectedEdge],
    rows: int,
    cols: int,
) -> tuple[object, ...]:
    """D4 + color-relabeling canonical signature including directed arrows."""
    transforms = range(8) if rows == cols else (0, 2, 4, 5)
    best: tuple[object, ...] | None = None
    for t in transforms:
        remap: dict[int, int] = {}
        nxt = 0
        coord_map: dict[Coord, Coord] = {}
        canon_rows: list[tuple[int, ...]] = []
        for r in range(rows):
            row_vals: list[int] = []
            for c in range(cols):
                sr, sc = _transform_coord(r, c, rows, cols, t)
                coord_map[(sr, sc)] = (r, c)
                v = puzzle[sr][sc]
                if v < 0:
                    row_vals.append(-1)
                else:
                    if v not in remap:
                        remap[v] = nxt
                        nxt += 1
                    row_vals.append(remap[v])
            canon_rows.append(tuple(row_vals))
        t_pairs = tuple(
            sorted(
                (
                    coord_map[divmod(u, cols)][0] * cols + coord_map[divmod(u, cols)][1],
                    coord_map[divmod(v, cols)][0] * cols + coord_map[divmod(v, cols)][1],
                )
                for u, v in pairs
            )
        )
        cand = (tuple(canon_rows), t_pairs)
        if best is None or cand < best:
            best = cand
    assert best is not None
    return best


def build_directed_pack(
    out_path: Path | None = None,
    count: int = 20,
    seed: int = 20260811,
    cache: CacheSession | None = None,
) -> bytes:
    """Generate and encode the 20-level 6x6 One-Way Arrows FLPK v2 pack."""
    rng = random.Random(seed)
    levels: list[dict[str, Any]] = []
    seen_keys: set[tuple[object, ...]] = set()
    color_cycle = (4, 5, 5, 6)
    pid = normalize_pack_id(out_path) if out_path is not None else "directed-6x6"
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id=pid, replace_pack=True)
    try:
        attempts = 0
        while len(levels) < count and attempts < count * 80:
            attempts += 1
            num_colors = color_cycle[len(levels) % len(color_cycle)]
            min_arrows = 3 + (len(levels) % 3)
            lvl = generate_directed_puzzle(
                6,
                6,
                num_colors,
                rng=rng,
                fill_all=True,
                forbid_self_touch=True,
                min_path_len=3,
                min_arrows=min_arrows,
                max_arrows=7,
                require_arrows_for_uniqueness=True,
                strict_unique=True,
                max_attempts=40,
                cache=session,
            )
            if lvl is None:
                continue
            pairs = normalize_directed_edges(lvl["directed_edges"], 6, 6)
            key = _canonical_directed_key(lvl["puzzle"], pairs, 6, 6)
            ckey = canonical_corpus_dedupe_key(lvl)
            if key in seen_keys or session.has_emitted(ckey):
                continue
            seen_keys.add(key)
            session.record_emitted(ckey)
            levels.append(lvl)

        if len(levels) != count:
            raise RuntimeError(f"Generated only {len(levels)}/{count} directed levels")
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    levels.sort(key=lambda item: float(item["metrics"]["fun_score"]))
    pack_levels: list[dict[str, Any]] = []
    for lvl in levels:
        tlv = encode_directed_edges_tlv(lvl["directed_edges"], lvl["rows"], lvl["cols"])
        pack_levels.append(
            {
                "rows": lvl["rows"],
                "cols": lvl["cols"],
                "num_colors": lvl["num_colors"],
                "fill_all": lvl["fill_all"],
                "forbid_self_touch": lvl["forbid_self_touch"],
                "puzzle": lvl["puzzle"],
                "solutions": lvl["solutions"],
                "metrics": lvl["metrics"],
                "extra_tlvs": [tlv],
            }
        )

    raw = encode_pack_v2(
        pack_levels,
        title="One-Way Arrows",
        fill_all=True,
        forbid_self_touch=True,
        category="novel",
        tags=["directed", "one-way", "arrows", "6x6"],
    )
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(out_path, "wb", compresslevel=9) as f:
            f.write(raw)
    return raw


if __name__ == "__main__":
    default_out = Path(__file__).resolve().parent.parent / "packs" / "directed-6x6.flp.gz"
    raw_bytes = build_directed_pack(default_out)
    print(f"Wrote {default_out} ({len(raw_bytes):,} raw bytes, {default_out.stat().st_size:,} gz bytes)")
