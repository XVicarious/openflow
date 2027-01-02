"""Puzzle solvers: flat 1D DFS backtracking, optional python-sat CEGAR, and optional OR-Tools CP-SAT."""

from __future__ import annotations

from typing import Any

from openflow.geometry import (
    Coord,
    build_grid_neighbors,
    normalize_blocked,
    normalize_bridges,
    normalize_walls,
    normalize_warps,
)


def solve_puzzle(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    flood_prune: bool = True,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    grid: list[int] = [-1] * total_cells
    for bi in blocked_set:
        grid[bi] = -2
    heads: list[int] = [0] * num_colors
    goals: list[int] = [0] * num_colors
    done: list[bool] = [False] * num_colors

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
    seen: set = set()
    nodes = 0
    hit_limit = False

    def has_dead_end(last_placed: int) -> bool:
        nonlocal stamp
        if not fill_all:
            return False

        for i in range(total_cells):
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

        if not flood_prune or rem == 0:
            return False

        # Pinch check: skip flood-fill unless we're at root (-1), just finished
        # a color (-2), or the last placed cell touched >=2 occupied/wall edges.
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
                mapped = [v if v == -1 else orig_colors[v] for v in grid]
                solutions.append([mapped[r * cols : (r + 1) * cols] for r in range(rows)])
            return

        best_c = -1
        best_moves: list[int] = []
        best_len = 5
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


def sat_available() -> bool:
    """Return True if python-sat (pysat) is importable."""
    try:
        from pysat.solvers import Solver  # noqa: F401
    except ImportError:
        return False
    return True


def _at_most_k_clauses(lits: list[int], k: int) -> list[list[int]]:
    """Return exact CNF clauses enforcing sum(lits) <= k for small len(lits) (<= 4)."""
    from itertools import combinations

    if k >= len(lits):
        return []
    return [[-x for x in combo] for combo in combinations(lits, k + 1)]


def _at_least_k_clauses(lits: list[int], k: int) -> list[list[int]]:
    """Return exact CNF clauses enforcing sum(lits) >= k for small len(lits) (<= 4)."""
    from itertools import combinations

    n = len(lits)
    if k <= 0:
        return []
    if k > n:
        return [[]]
    return [list(combo) for combo in combinations(lits, n - k + 1)]


def solve_puzzle_sat(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    solver_name: str = "cadical195",
    walls: object = None,
    warps: object = None,
    blocked: object = None,
    max_cegar_rounds: int = 256,
    stats_out: dict[str, int] | None = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve an OpenFlow puzzle using python-sat with lazy cycle elimination."""
    from pysat.solvers import Solver

    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)

    if num_colors == 0:
        if stats_out is not None:
            stats_out["cegar_rounds"] = 0
        return ([[[-1] * cols for _ in range(rows)]] if not fill_all else []), 0, False

    # Variable allocator (1-indexed positive integers for DIMACS CNF).
    next_var = 1

    def new_var() -> int:
        nonlocal next_var
        v = next_var
        next_var += 1
        return v

    # x[i][c]: cell i has internal color c.
    ep_color: dict[int, int] = {}
    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        ep_color[sr * cols + sc] = ci
        ep_color[er * cols + ec] = ci

    x: list[list[int]] = [[new_var() for _ in range(num_colors)] for _ in range(total_cells)]

    # Undirected grid edges u < v (omits walled pairs, so walls also exempt self-touch).
    edge_var: dict[tuple[int, int], int] = {}
    inc: list[list[int]] = [[] for _ in range(total_cells)]
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                continue
            if r + 1 < rows:
                v = u + cols
                if v not in blocked_set and (u, v) not in wall_set:
                    ev = new_var()
                    edge_var[(u, v)] = ev
                    inc[u].append(ev)
                    inc[v].append(ev)
            if c + 1 < cols:
                v = u + 1
                if v not in blocked_set and (u, v) not in wall_set:
                    ev = new_var()
                    edge_var[(u, v)] = ev
                    inc[u].append(ev)
                    inc[v].append(ev)
    for u, v in sorted(warp_set):
        if u in blocked_set or v in blocked_set:
            continue
        if (u, v) not in edge_var:
            ev = new_var()
            edge_var[(u, v)] = ev
            inc[u].append(ev)
            inc[v].append(ev)

    # Optional occupancy vars when fill_all is False.
    occ: list[int] | None = None if fill_all else [new_var() for _ in range(total_cells)]

    clauses: list[list[int]] = []

    # 1. Color assignment per cell.
    for i in range(total_cells):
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
            # At most one color per cell.
            for c1 in range(num_colors):
                v1 = xi[c1]
                for c2 in range(c1 + 1, num_colors):
                    clauses.append([-v1, -xi[c2]])
            if fill_all:
                clauses.append(list(xi))
            else:
                assert occ is not None
                oi = occ[i]
                for c in range(num_colors):
                    clauses.append([-xi[c], oi])
                clauses.append([-oi, *xi])

    # 2. Degree constraints on active edges.
    for i in range(total_cells):
        if i in blocked_set:
            continue
        ev_list = inc[i]
        if i in ep_color:
            clauses.extend(_at_least_k_clauses(ev_list, 1))
            clauses.extend(_at_most_k_clauses(ev_list, 1))
        elif fill_all:
            clauses.extend(_at_least_k_clauses(ev_list, 2))
            clauses.extend(_at_most_k_clauses(ev_list, 2))
        else:
            assert occ is not None
            oi = occ[i]
            for ev in ev_list:
                clauses.append([-ev, oi])
            for cl in _at_least_k_clauses(ev_list, 2):
                clauses.append([-oi, *cl])
            for cl in _at_most_k_clauses(ev_list, 2):
                clauses.append([-oi, *cl])

    # 3. Edge <-> same-color linking (and optional forbid_self_touch).
    for (u, v), ev in edge_var.items():
        xu = x[u]
        xv = x[v]
        for c in range(num_colors):
            clauses.append([-ev, -xu[c], xv[c]])
            clauses.append([-ev, xu[c], -xv[c]])
            if forbid_self_touch:
                clauses.append([-xu[c], -xv[c], ev])

    # Fallback solver name if cadical195 isn't bundled in the installed pysat build.
    chosen_name = solver_name
    try:
        sat = Solver(name=chosen_name, bootstrap_with=clauses)
    except Exception:
        chosen_name = "g4"
        sat = Solver(name=chosen_name, bootstrap_with=clauses)

    # Precompute inverse lookup for fast cycle extraction from model.
    edge_items = list(edge_var.items())
    solutions: list[list[list[int]]] = []
    seen_grids: set[tuple[int, ...]] = set()
    conflicts = 0
    cegar_rounds = 0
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
            # Build fast truth table indexed by var id (1-based).
            model_len = next_var
            truth = bytearray(model_len)
            for lit in model:
                if lit > 0 and lit < model_len:
                    truth[lit] = 1

            # Build adjacency from active edges and eliminate disconnected cycles lazily.
            adj: list[list[tuple[int, int]]] = [[] for _ in range(total_cells)]
            for (u, v), ev in edge_items:
                if truth[ev]:
                    adj[u].append((v, ev))
                    adj[v].append((u, ev))

            visited = bytearray(total_cells)
            cycle_clauses: list[list[int]] = []
            for start in range(total_cells):
                if visited[start] or not adj[start]:
                    continue
                comp_edges: set[int] = set()
                has_endpoint = False
                stack = [start]
                visited[start] = 1
                while stack:
                    cur = stack.pop()
                    if cur in ep_color:
                        has_endpoint = True
                    for nxt, ev in adj[cur]:
                        comp_edges.add(ev)
                        if not visited[nxt]:
                            visited[nxt] = 1
                            stack.append(nxt)
                if not has_endpoint and comp_edges:
                    cycle_clauses.append([-ev for ev in comp_edges])

            if cycle_clauses:
                if max_cegar_rounds > 0 and cegar_rounds >= max_cegar_rounds:
                    hit_limit = True
                    break
                cegar_rounds += 1
                for cl in cycle_clauses:
                    sat.add_clause(cl)
                continue

            # Valid cycle-free solution: extract color grid.
            flat_grid = [-1] * total_cells
            block_clause: list[int] = []
            for i in range(total_cells):
                xi = x[i]
                assigned = -1
                for c in range(num_colors):
                    if truth[xi[c]]:
                        assigned = c
                        break
                if assigned != -1:
                    flat_grid[i] = orig_colors[assigned]
                if i not in ep_color:
                    if assigned == -1:
                        block_clause.extend(xi)
                    else:
                        block_clause.append(-xi[assigned])

            sig = tuple(flat_grid)
            if sig not in seen_grids:
                seen_grids.add(sig)
                solutions.append([flat_grid[r * cols : (r + 1) * cols] for r in range(rows)])

            if not block_clause:
                break
            sat.add_clause(block_clause)
    finally:
        sat.delete()
        if stats_out is not None:
            stats_out["cegar_rounds"] = cegar_rounds

    return solutions, conflicts, hit_limit


def solve_bridge_puzzle_sat(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    bridges: list[int],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
    max_cegar_rounds: int = 256,
    stats_out: dict[str, int] | None = None,
) -> tuple[list[tuple[list[list[int]], dict[str, list[int]]]], int, bool]:
    """Solve a Flow puzzle with perpendicular bridge crossings using python-sat CEGAR.

    Each bridge cell is expanded into two independent virtual nodes (horizontal layer
    and vertical layer), enforcing straight-through crossings with zero special cases.
    """
    if not sat_available():
        raise RuntimeError("solve_bridge_puzzle_sat requires python-sat. Install with: uv sync --extra sat")
    bridge_set = set(normalize_bridges(rows, cols, bridges))
    if not bridge_set:
        sols, nodes, capped = solve_puzzle_sat(
            rows,
            cols,
            endpoints,
            fill_all,
            forbid_self_touch,
            max_solutions,
            max_nodes,
            walls=walls,
            warps=warps,
            blocked=blocked,
            max_cegar_rounds=max_cegar_rounds,
            stats_out=stats_out,
        )
        return [(s, {}) for s in sols], nodes, capped

    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    if bridge_set & blocked_set:
        if stats_out is not None:
            stats_out["cegar_rounds"] = 0
        return [], 0, False

    from pysat.solvers import Solver

    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)
    if num_colors == 0:
        if stats_out is not None:
            stats_out["cegar_rounds"] = 0
        return [], 0, False
    total = rows * cols

    # Build expanded node table (blocked cells have no virtual node).
    h_node: dict[int, int] = {}
    v_node: dict[int, int] = {}
    node_ids: list[int] = []
    node_to_cell: dict[int, int] = {}
    cell_to_node: dict[int, int] = {}
    for i in range(total):
        if i in blocked_set:
            continue
        if i in bridge_set:
            hid = len(node_ids)
            node_ids.append(hid)
            node_to_cell[hid] = i
            h_node[i] = hid
            vid = len(node_ids)
            node_ids.append(vid)
            node_to_cell[vid] = i
            v_node[i] = vid
        else:
            nid = len(node_ids)
            node_ids.append(nid)
            node_to_cell[nid] = i
            cell_to_node[i] = nid
    n_nodes = len(node_ids)

    ep_node_color: dict[int, int] = {}
    for ci, orig_c in enumerate(orig_colors):
        (r1, c1), (r2, c2) = endpoints[orig_c]
        i1, i2 = r1 * cols + c1, r2 * cols + c2
        if i1 in blocked_set or i2 in blocked_set or i1 in bridge_set or i2 in bridge_set:
            if stats_out is not None:
                stats_out["cegar_rounds"] = 0
            return [], 0, False
        ep_node_color[cell_to_node[i1]] = ci
        ep_node_color[cell_to_node[i2]] = ci

    next_var = 1

    def new_var() -> int:
        nonlocal next_var
        v = next_var
        next_var += 1
        return v

    x = [[new_var() for _ in range(num_colors)] for _ in range(n_nodes)]
    edge_var: dict[tuple[int, int], int] = {}
    inc: list[list[int]] = [[] for _ in range(n_nodes)]

    def add_edge(u: int, v: int) -> None:
        e = (u, v) if u < v else (v, u)
        if e in edge_var:
            return
        ev = new_var()
        edge_var[e] = ev
        inc[u].append(ev)
        inc[v].append(ev)

    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                continue
            if c + 1 < cols:
                v = u + 1
                if v not in blocked_set and (u, v) not in wall_set:
                    un = h_node[u] if u in bridge_set else cell_to_node[u]
                    vn = h_node[v] if v in bridge_set else cell_to_node[v]
                    add_edge(un, vn)
            if r + 1 < rows:
                v = u + cols
                if v not in blocked_set and (u, v) not in wall_set:
                    un = v_node[u] if u in bridge_set else cell_to_node[u]
                    vn = v_node[v] if v in bridge_set else cell_to_node[v]
                    add_edge(un, vn)
    for u, v in sorted(warp_set):
        if u in blocked_set or v in blocked_set:
            continue
        us = (h_node[u], v_node[u]) if u in bridge_set else (cell_to_node[u],)
        vs = (h_node[v], v_node[v]) if v in bridge_set else (cell_to_node[v],)
        for un in us:
            for vn in vs:
                add_edge(un, vn)

    occ = None if fill_all else [new_var() for _ in range(n_nodes)]
    clauses: list[list[int]] = []

    # 1. Color assignment per expanded node.
    for i in range(n_nodes):
        xi = x[i]
        fixed_c = ep_node_color.get(i)
        if fixed_c is not None:
            for c in range(num_colors):
                clauses.append([xi[c] if c == fixed_c else -xi[c]])
            if occ is not None:
                clauses.append([occ[i]])
        else:
            for c1 in range(num_colors):
                v1 = xi[c1]
                for c2 in range(c1 + 1, num_colors):
                    clauses.append([-v1, -xi[c2]])
            if fill_all:
                clauses.append(list(xi))
            else:
                assert occ is not None
                oi = occ[i]
                for c in range(num_colors):
                    clauses.append([-xi[c], oi])
                clauses.append([-oi, *xi])

    # 2. Prevent a single color from occupying both layers of the same bridge.
    for b in bridge_set:
        xh = x[h_node[b]]
        xv = x[v_node[b]]
        for c in range(num_colors):
            clauses.append([-xh[c], -xv[c]])

    # 3. Degree constraints.
    for i in range(n_nodes):
        ev_list = inc[i]
        if i in ep_node_color:
            clauses.extend(_at_least_k_clauses(ev_list, 1))
            clauses.extend(_at_most_k_clauses(ev_list, 1))
        elif fill_all:
            clauses.extend(_at_least_k_clauses(ev_list, 2))
            clauses.extend(_at_most_k_clauses(ev_list, 2))
        else:
            assert occ is not None
            oi = occ[i]
            for ev in ev_list:
                clauses.append([-ev, oi])
            for cl in _at_least_k_clauses(ev_list, 2):
                clauses.append([-oi, *cl])
            for cl in _at_most_k_clauses(ev_list, 2):
                clauses.append([-oi, *cl])

    # 4. Edge <-> same-color linking + forbid_self_touch.
    for (u, v), ev in edge_var.items():
        xu = x[u]
        xv = x[v]
        for c in range(num_colors):
            clauses.append([-ev, -xu[c], xv[c]])
            clauses.append([-ev, xu[c], -xv[c]])
            if forbid_self_touch:
                clauses.append([ev, -xu[c], -xv[c]])

    solutions: list[tuple[list[list[int]], dict[str, list[int]]]] = []
    seen_sigs: set[tuple[int, ...]] = set()
    conflicts = 0
    cegar_rounds = 0
    hit_limit = False

    try:
        sat = Solver(name="cadical195", bootstrap_with=clauses)
    except Exception:
        sat = Solver(name="g4", bootstrap_with=clauses)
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
            if not model:
                break
            truth = [False] * next_var
            for lit in model:
                if lit > 0 and lit < next_var:
                    truth[lit] = True

            # Lazy cycle elimination on active edges.
            adj: list[list[tuple[int, int]]] = [[] for _ in range(n_nodes)]
            for (u, v), ev in edge_var.items():
                if truth[ev]:
                    adj[u].append((v, ev))
                    adj[v].append((u, ev))

            visited = [False] * n_nodes
            cycle_clauses: list[list[int]] = []
            for start in range(n_nodes):
                if visited[start] or not adj[start] or start in ep_node_color:
                    continue
                comp_edges: list[int] = []
                comp_has_ep = False
                stack = [start]
                visited[start] = True
                while stack:
                    cur = stack.pop()
                    if cur in ep_node_color:
                        comp_has_ep = True
                    for nxt, ev in adj[cur]:
                        comp_edges.append(ev)
                        if not visited[nxt]:
                            visited[nxt] = True
                            stack.append(nxt)
                if not comp_has_ep and comp_edges:
                    cycle_clauses.append([-ev for ev in set(comp_edges)])
            if cycle_clauses:
                if max_cegar_rounds > 0 and cegar_rounds >= max_cegar_rounds:
                    hit_limit = True
                    break
                cegar_rounds += 1
                for cl in cycle_clauses:
                    sat.add_clause(cl)
                continue

            # Extract 2D grid + bridge_colors dict + blocking clause.
            node_assign = [-1] * n_nodes
            block_clause: list[int] = []
            for i in range(n_nodes):
                xi = x[i]
                assigned = -1
                for c in range(num_colors):
                    if truth[xi[c]]:
                        assigned = c
                        break
                if assigned != -1:
                    node_assign[i] = orig_colors[assigned]
                if i not in ep_node_color:
                    if assigned == -1:
                        block_clause.extend(xi)
                    else:
                        block_clause.append(-xi[assigned])

            sig = tuple(node_assign)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                sol_2d = [[-1] * cols for _ in range(rows)]
                b_colors: dict[str, list[int]] = {}
                for ci in range(total):
                    if ci in blocked_set:
                        continue
                    r, c = divmod(ci, cols)
                    if ci in bridge_set:
                        hc = node_assign[h_node[ci]]
                        vc = node_assign[v_node[ci]]
                        sol_2d[r][c] = hc
                        b_colors[f"{r},{c}"] = [hc, vc]
                    else:
                        sol_2d[r][c] = node_assign[cell_to_node[ci]]
                solutions.append((sol_2d, b_colors))

            if not block_clause:
                break
            sat.add_clause(block_clause)
    finally:
        sat.delete()
        if stats_out is not None:
            stats_out["cegar_rounds"] = cegar_rounds

    return solutions, conflicts, hit_limit


def cpsat_available() -> bool:
    """Return True if optional OR-Tools CP-SAT is installed and importable."""
    try:
        from ortools.sat.python import cp_model  # noqa: F401
        return True
    except Exception:
        return False


def solve_puzzle_cpsat(
    rows: int,
    cols: int,
    endpoints: dict[int, tuple[Coord, Coord]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int = 2,
    max_nodes: int = 150000,
    max_time_s: float = 0.0,
    walls: object = None,
    warps: object = None,
    blocked: object = None,
) -> tuple[list[list[list[int]]], int, bool]:
    """Solve an OpenFlow puzzle using OR-Tools CP-SAT with lazy cycle elimination."""
    from ortools.sat.python import cp_model

    total_cells = rows * cols
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)

    if num_colors == 0:
        return ([[[-1] * cols for _ in range(rows)]] if not fill_all else []), 0, False

    ep_color: dict[int, int] = {}
    for ci, orig_c in enumerate(orig_colors):
        (sr, sc), (er, ec) = endpoints[orig_c]
        ep_color[sr * cols + sc] = ci
        ep_color[er * cols + ec] = ci

    model = cp_model.CpModel()
    x = [[model.new_bool_var(f"x_{i}_{c}") for c in range(num_colors)] for i in range(total_cells)]

    edge_var: dict[tuple[int, int], Any] = {}
    inc: list[list[Any]] = [[] for _ in range(total_cells)]
    for r in range(rows):
        for c in range(cols):
            u = r * cols + c
            if u in blocked_set:
                continue
            if r + 1 < rows:
                v = u + cols
                if v not in blocked_set and (u, v) not in wall_set:
                    ev = model.new_bool_var(f"e_{u}_{v}")
                    edge_var[(u, v)] = ev
                    inc[u].append(ev)
                    inc[v].append(ev)
            if c + 1 < cols:
                v = u + 1
                if v not in blocked_set and (u, v) not in wall_set:
                    ev = model.new_bool_var(f"e_{u}_{v}")
                    edge_var[(u, v)] = ev
                    inc[u].append(ev)
                    inc[v].append(ev)
    for u, v in sorted(warp_set):
        if u in blocked_set or v in blocked_set:
            continue
        if (u, v) not in edge_var:
            ev = model.new_bool_var(f"w_{u}_{v}")
            edge_var[(u, v)] = ev
            inc[u].append(ev)
            inc[v].append(ev)

    occ = None if fill_all else [model.new_bool_var(f"o_{i}") for i in range(total_cells)]

    # 1. Color assignment per cell.
    for i in range(total_cells):
        xi = x[i]
        if i in blocked_set:
            for v in xi:
                model.add(v == 0)
            if occ is not None:
                model.add(occ[i] == 0)
            continue
        fixed_c = ep_color.get(i)
        if fixed_c is not None:
            for c, v in enumerate(xi):
                model.add(v == (1 if c == fixed_c else 0))
            if occ is not None:
                model.add(occ[i] == 1)
        elif fill_all:
            model.add(sum(xi) == 1)
        else:
            assert occ is not None
            model.add(sum(xi) == occ[i])

    # 2. Degree constraints on active edges.
    for i in range(total_cells):
        if i in blocked_set:
            continue
        ev_list = inc[i]
        if i in ep_color:
            model.add(sum(ev_list) == 1)
        elif fill_all:
            model.add(sum(ev_list) == 2)
        else:
            assert occ is not None
            model.add(sum(ev_list) == 2 * occ[i])

    # 3. Edge <-> same-color linking (and optional forbid_self_touch).
    for (u, v), ev in edge_var.items():
        xu = x[u]
        xv = x[v]
        for c in range(num_colors):
            model.add(xu[c] == xv[c]).only_enforce_if(ev)
            if forbid_self_touch:
                model.add_bool_or([~xu[c], ~xv[c], ev])

    edge_items = list(edge_var.items())
    solutions: list[list[list[int]]] = []
    seen_grids: set[tuple[int, ...]] = set()
    conflicts = 0
    hit_limit = False

    while len(solutions) < max_solutions:
        solver = cp_model.CpSolver()
        solver.parameters.num_search_workers = 1
        if max_time_s > 0:
            solver.parameters.max_time_in_seconds = max_time_s
        elif max_nodes > 0:
            solver.parameters.max_time_in_seconds = max(2.0, min(60.0, max_nodes / 5000.0))

        status = solver.solve(model)
        conflicts += int(solver.num_conflicts)
        if status == cp_model.UNKNOWN:
            hit_limit = True
            break
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            break

        # Build adjacency from active edges and eliminate disconnected cycles lazily.
        adj: list[list[tuple[int, Any]]] = [[] for _ in range(total_cells)]
        for (u, v), ev in edge_items:
            if solver.value(ev):
                adj[u].append((v, ev))
                adj[v].append((u, ev))

        visited = bytearray(total_cells)
        cycle_found = False
        for start in range(total_cells):
            if visited[start] or not adj[start]:
                continue
            comp_edges: list[Any] = []
            seen_ev_ids: set[int] = set()
            has_endpoint = False
            stack = [start]
            visited[start] = 1
            while stack:
                cur = stack.pop()
                if cur in ep_color:
                    has_endpoint = True
                for nxt, ev in adj[cur]:
                    if id(ev) not in seen_ev_ids:
                        seen_ev_ids.add(id(ev))
                        comp_edges.append(ev)
                    if not visited[nxt]:
                        visited[nxt] = 1
                        stack.append(nxt)
            if not has_endpoint and comp_edges:
                model.add_bool_or([~ev for ev in comp_edges])
                cycle_found = True

        if cycle_found:
            continue

        # Valid cycle-free solution: extract color grid and add blocking clause.
        flat_grid = [-1] * total_cells
        block_lits: list[Any] = []
        for i in range(total_cells):
            xi = x[i]
            assigned = -1
            for c in range(num_colors):
                if solver.value(xi[c]):
                    assigned = c
                    break
            if assigned != -1:
                flat_grid[i] = orig_colors[assigned]
            if i not in ep_color and i not in blocked_set:
                if assigned == -1:
                    block_lits.extend(xi)
                else:
                    block_lits.append(~xi[assigned])

        sig = tuple(flat_grid)
        if sig not in seen_grids:
            seen_grids.add(sig)
            solutions.append([flat_grid[r * cols : (r + 1) * cols] for r in range(rows)])

        if not block_lits:
            break
        model.add_bool_or(block_lits)

    return solutions, conflicts, hit_limit
