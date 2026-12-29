"""Celtic knot & Figure-8 crossing board builders and graph-bridge puzzle generator.

Runtime is pure stdlib; optional `python-sat` (`--extra sat`) is used inside
`generate_graph_bridge_puzzle` when available, with a pure-stdlib DFS fallback.
"""

from __future__ import annotations

import gzip
import math
import random
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_graph_puzzle_sig,
    graph_board_key,
)
from openflow.graph_shapes import (
    GraphBoard,
    Point,
    _finalize_board,
    _wedge_poly,
    expand_graph_bridges,
    solve_graph_puzzle_sat,
    verify_graph_solution,
)
from openflow.pack import encode_pack_v2
from openflow.solvers import sat_available

GraphBridgeSpec = tuple[int, int, int, int, int]
GraphBridgeResolved = tuple[int, int, int, int, int, int, int]


def validate_graph_bridges(
    board: GraphBoard,
    bridges: list[GraphBridgeSpec],
) -> None:
    """Validate that each bridge `(u, a1, a2, b1, b2)` is an independent degree-4 crossing tile."""
    n = board.num_cells
    bridge_cells: set[int] = set()
    for entry in bridges:
        if len(entry) != 5:
            raise ValueError(f"Expected 5-tuple (u, a1, a2, b1, b2), got {entry!r}")
        u, a1, a2, b1, b2 = entry
        if not (0 <= u < n):
            raise ValueError(f"Bridge cell {u} out of range [0, {n})")
        if u in bridge_cells:
            raise ValueError(f"Duplicate bridge cell {u}")
        nbrs = (a1, a2, b1, b2)
        if len(set(nbrs)) != 4:
            raise ValueError(f"Bridge cell {u} requires 4 distinct neighbors, got {nbrs}")
        if set(board.adj[u]) != set(nbrs):
            raise ValueError(
                f"Bridge cell {u} must have exact degree-4 adjacency {set(nbrs)}, "
                f"got {set(board.adj[u])}"
            )
        bridge_cells.add(u)

    for u, a1, a2, b1, b2 in bridges:
        for nb in (a1, a2, b1, b2):
            if nb in bridge_cells:
                raise ValueError(
                    f"Bridge cell {u} is directly adjacent to another bridge cell {nb}"
                )


def build_celtic_knot_board() -> tuple[GraphBoard, list[GraphBridgeSpec]]:
    """Build an interlaced 32-cell Celtic knot weave with 4 alternating degree-4 crossing tiles.

    Two orthogonal ribbon loops cross at four symmetric degree-4 tiles `(2, 2)`,
    `(2, 4)`, `(4, 2)`, and `(4, 4)` with alternating over/under strands, while
    four corner weave tiles link the ribbons into a single connected knot graph.
    """
    coords: set[tuple[int, int]] = set()
    # Vertical loop: columns 2 and 4 spanning rows 0..6, closed at (0, 3) and (6, 3).
    for r in range(7):
        coords.add((r, 2))
        coords.add((r, 4))
    coords.add((0, 3))
    coords.add((6, 3))
    # Horizontal loop: rows 2 and 4 spanning cols 0..6, closed at (3, 0) and (3, 6).
    for c in range(7):
        coords.add((2, c))
        coords.add((4, c))
    coords.add((3, 0))
    coords.add((3, 6))
    # Four corner weave tiles joining the horizontal and vertical ribbons.
    coords.update({(1, 1), (1, 5), (5, 1), (5, 5)})

    ordered = sorted(coords)
    idx = {rc: i for i, rc in enumerate(ordered)}

    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    for r, c in ordered:
        x0, y0 = float(c), float(r)
        raw_polys.append([(x0, y0), (x0 + 1.0, y0), (x0 + 1.0, y0 + 1.0), (x0, y0 + 1.0)])
        raw_centers.append((x0 + 0.5, y0 + 0.5))

    edges: set[tuple[int, int]] = set()
    for (r, c), u in idx.items():
        for dr, dc in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            v = idx.get((r + dr, c + dc))
            if v is not None and u < v:
                edges.add((u, v))

    board = _finalize_board("celtic-knot", raw_polys, raw_centers, edges)

    # Alternating over (a1, a2) / under (b1, b2) weave at the 4 degree-4 crossings.
    bridges: list[GraphBridgeSpec] = [
        (idx[(2, 2)], idx[(2, 1)], idx[(2, 3)], idx[(1, 2)], idx[(3, 2)]),
        (idx[(2, 4)], idx[(1, 4)], idx[(3, 4)], idx[(2, 3)], idx[(2, 5)]),
        (idx[(4, 2)], idx[(3, 2)], idx[(5, 2)], idx[(4, 1)], idx[(4, 3)]),
        (idx[(4, 4)], idx[(4, 3)], idx[(4, 5)], idx[(3, 4)], idx[(5, 4)]),
    ]
    validate_graph_bridges(board, bridges)
    return board, bridges


def build_figure8_crossing_board(sectors: int = 8) -> tuple[GraphBoard, list[GraphBridgeSpec]]:
    """Build an upgraded Figure-8 board with a central infinity-waist bridge crossing tile.

    Two concentric 2-ring annular lobes sit above and below a shared degree-4
    central waist crossing tile `u` where the two diagonal infinity strands cross:
    `(top_left <-> u <-> bot_right)` over `(top_right <-> u <-> bot_left)`.
    """
    if sectors < 4 or sectors % 2 != 0:
        raise ValueError(f"sectors must be an even integer >= 4, got {sectors}")

    r_in = 0.85
    r_mid_ring = 1.25
    r_out = 1.65
    waist_half_h = 0.36
    waist_half_w = 0.44
    offset_y = r_out + waist_half_h

    raw_polys: list[list[Point]] = []
    raw_centers: list[Point] = []
    edges: set[tuple[int, int]] = set()

    # Two lobes: top (cy = -offset_y) and bottom (cy = +offset_y), 2 rings each.
    for lobe, cy in enumerate((-offset_y, offset_y)):
        base = lobe * 2 * sectors
        for ri_in, ri_out in ((r_in, r_mid_ring), (r_mid_ring, r_out)):
            rm = (ri_in + ri_out) * 0.5
            for si in range(sectors):
                a0 = 2.0 * math.pi * si / sectors - math.pi * 0.5
                a1 = 2.0 * math.pi * (si + 1) / sectors - math.pi * 0.5
                am = (a0 + a1) * 0.5
                raw_polys.append(_wedge_poly(0.0, cy, ri_in, ri_out, a0, a1))
                raw_centers.append((rm * math.cos(am), cy + rm * math.sin(am)))
        for ri in range(2):
            for si in range(sectors):
                u = base + ri * sectors + si
                v = base + ri * sectors + ((si + 1) % sectors)
                edges.add((min(u, v), max(u, v)))
                if ri == 0:
                    vo = base + sectors + si
                    edges.add((min(u, vo), max(u, vo)))

    # Central infinity-waist crossing tile tucked cleanly at (0, 0) between both lobes.
    waist_u = len(raw_polys)
    cw, ch = waist_half_w, waist_half_h * 0.92
    chamfer = 0.12
    raw_polys.append(
        [
            (-cw + chamfer, -ch),
            (cw - chamfer, -ch),
            (cw, -ch + chamfer),
            (cw, ch - chamfer),
            (cw - chamfer, ch),
            (-cw + chamfer, ch),
            (-cw, ch - chamfer),
            (-cw, -ch + chamfer),
        ]
    )
    raw_centers.append((0.0, 0.0))

    # Outer-ring neighbors flanking the central waist:
    # Top lobe bottom is angle +pi/2 between si = sectors//2 - 1 (right) and si = sectors//2 (left).
    # Bottom lobe top is angle -pi/2 between si = 0 (right) and si = sectors - 1 (left).
    top_outer = sectors
    bot_outer = 3 * sectors
    top_right = top_outer + (sectors // 2 - 1)
    top_left = top_outer + (sectors // 2)
    bot_right = bot_outer + 0
    bot_left = bot_outer + (sectors - 1)

    for nb in (top_left, bot_right, top_right, bot_left):
        edges.add((min(waist_u, nb), max(waist_u, nb)))

    board = _finalize_board(f"figure8-crossing-{sectors}", raw_polys, raw_centers, edges)
    bridges: list[GraphBridgeSpec] = [(waist_u, top_left, bot_right, top_right, bot_left)]
    validate_graph_bridges(board, bridges)
    return board, bridges


def solve_graph_puzzle_dfs(
    board: GraphBoard,
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    max_solutions: int = 2,
    max_nodes: int = 250000,
) -> tuple[list[list[int]], int, bool]:
    """Pure-stdlib MRV backtracking solver for general `GraphBoard` puzzles."""
    n = board.num_cells
    adj = board.adj
    orig_colors = sorted(endpoints.keys())
    num_colors = len(orig_colors)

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
    solutions: list[list[int]] = []
    seen: set[tuple[int, ...]] = set()
    visited = [0] * n
    stamp = 0
    nodes = 0
    hit_limit = False

    def has_dead_end() -> bool:
        nonlocal stamp
        if not fill_all:
            return False
        for i in range(n):
            if grid[i] != -1:
                continue
            deg = 0
            for nb in adj[i]:
                val = grid[nb]
                if val == -1:
                    deg += 1
                elif val >= 0 and not done[val] and (nb == heads[val] or nb == goals[val]):
                    deg += 1
            if deg < 2:
                return True
        if rem == 0:
            return False
        stamp += 1
        cur_stamp = stamp
        for i in range(n):
            if grid[i] != -1 or visited[i] == cur_stamp:
                continue
            touches = False
            stack = [i]
            visited[i] = cur_stamp
            while stack:
                cur = stack.pop()
                for nb in adj[cur]:
                    val = grid[nb]
                    if val == -1:
                        if visited[nb] != cur_stamp:
                            visited[nb] = cur_stamp
                            stack.append(nb)
                    elif val >= 0 and not done[val] and (nb == heads[val] or nb == goals[val]):
                        touches = True
            if not touches:
                return True
        return False

    def dfs() -> None:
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
            if board.required_edges:
                for ei in board.required_edges:
                    u, v = board.edges[ei]
                    if grid[u] < 0 or grid[u] != grid[v]:
                        return
            sig = tuple(grid)
            if sig not in seen:
                seen.add(sig)
                solutions.append([v if v < 0 else orig_colors[v] for v in grid])
            return

        best_c = -1
        best_moves: list[int] = []
        best_len = 1_000_000
        for c in range(num_colors):
            if done[c]:
                continue
            h = heads[c]
            g = goals[c]
            mv: list[int] = []
            for nb in adj[h]:
                if nb == g or grid[nb] == -1:
                    if forbid_self_touch:
                        bad = False
                        for ai in adj[nb]:
                            if ai != h and ai != g and grid[ai] == c:
                                bad = True
                                break
                        if bad:
                            continue
                    mv.append(nb)
            if not mv:
                return
            if len(mv) < best_len:
                best_len = len(mv)
                best_c = c
                best_moves = mv
                if best_len == 1:
                    break

        if has_dead_end():
            return

        prev_head = heads[best_c]
        goal = goals[best_c]
        for nb in best_moves:
            if nb == goal:
                done[best_c] = True
                active_count -= 1
                heads[best_c] = goal
                dfs()
                heads[best_c] = prev_head
                active_count += 1
                done[best_c] = False
            else:
                grid[nb] = best_c
                rem -= 1
                heads[best_c] = nb
                dfs()
                heads[best_c] = prev_head
                rem += 1
                grid[nb] = -1
            if len(solutions) >= max_solutions or hit_limit:
                return

    dfs()
    return solutions, nodes, hit_limit


def _solve_expanded_graph(
    expanded: GraphBoard,
    endpoints: dict[int, tuple[int, int]],
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int = 2,
) -> tuple[list[list[int]], bool]:
    """Solve `expanded` via `solve_graph_puzzle_sat` when `pysat` is installed, else pure-stdlib DFS."""
    if sat_available():
        return solve_graph_puzzle_sat(
            expanded,
            endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
        )
    sols, _, capped = solve_graph_puzzle_dfs(
        expanded,
        endpoints,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
        max_solutions=max_solutions,
    )
    return sols, capped


def _generate_bridge_aware_partition(
    expanded: GraphBoard,
    bridge_nodes: frozenset[int],
    bridge_partner: dict[int, int],
    num_colors: int,
    forbid_self_touch: bool,
    rng: random.Random,
    min_path_len: int = 3,
    max_nodes: int = 40000,
    require_distinct_crossing_colors: bool = True,
) -> tuple[list[int], dict[int, tuple[int, int]]] | None:
    """Partition `expanded` into `num_colors` paths with no endpoints on bridge nodes."""
    n = expanded.num_cells
    adj = expanded.adj
    if num_colors < 1 or n < num_colors * min_path_len:
        return None
    non_bridge_count = n - len(bridge_nodes)
    if non_bridge_count < 2 * num_colors:
        return None

    grid = [-1] * n
    paths: list[list[int]] = []
    nodes = 0
    capped = False
    _rand = rng.random
    min_cut_len = max(min_path_len, (n // num_colors) - 1)

    def pick_start() -> int:
        best_deg = 99
        cands: list[int] = []
        for u in range(n):
            if grid[u] != -1 or u in bridge_nodes:
                continue
            deg = 0
            for v in adj[u]:
                if grid[v] == -1:
                    deg += 1
            if deg == 0:
                continue
            if deg < best_deg:
                best_deg = deg
                cands = [u]
            elif deg == best_deg:
                cands.append(u)
        return cands[int(_rand() * len(cands))] if cands else -1

    def extend_path(c: int, path: list[int], remaining: int) -> bool:
        nonlocal nodes, capped
        if capped:
            return False
        nodes += 1
        if nodes > max_nodes:
            capped = True
            return False
        cur_len = len(path)
        u = path[-1]
        can_end_here = u not in bridge_nodes
        colors_left = num_colors - 1 - c
        min_rem_needed = colors_left * min_path_len
        if colors_left == 0:
            if remaining == 0:
                if can_end_here and cur_len >= min_path_len:
                    paths.append(path[:])
                    return True
                return False
        if can_end_here and cur_len >= min_path_len and remaining >= min_rem_needed:
            if cur_len >= min_cut_len or _rand() < 0.35:
                paths.append(path[:])
                if build_color(c + 1, remaining):
                    return True
                paths.pop()
        if remaining <= min_rem_needed:
            return False

        adj_u = adj[u]
        if remaining > 1:
            for w in range(n):
                if grid[w] != -1 or w in adj_u:
                    continue
                deg = 0
                for z in adj[w]:
                    if grid[z] == -1:
                        deg += 1
                if deg == 0 or (w in bridge_nodes and deg < 2):
                    return False

        choices: list[int] = []
        for v in adj_u:
            if grid[v] != -1:
                continue
            if require_distinct_crossing_colors:
                partner = bridge_partner.get(v)
                if partner is not None and grid[partner] == c:
                    continue
            if forbid_self_touch:
                bad = False
                for w in adj[v]:
                    if w != u and grid[w] == c:
                        bad = True
                        break
                if bad:
                    continue
            choices.append(v)
        if not choices:
            return False
        if len(choices) > 1:
            scored: list[tuple[int, float, int]] = []
            for v in choices:
                deg = 0
                for w in adj[v]:
                    if grid[w] == -1:
                        deg += 1
                # Prefer traversing constrained bridge nodes once reached.
                prio = -1 if v in bridge_nodes else deg
                scored.append((prio, _rand(), v))
            scored.sort()
            choices = [item[2] for item in scored]
        for v in choices:
            grid[v] = c
            path.append(v)
            if extend_path(c, path, remaining - 1):
                return True
            path.pop()
            grid[v] = -1
        return False

    def build_color(c: int, remaining: int) -> bool:
        if c == num_colors:
            return remaining == 0
        start = pick_start()
        if start < 0:
            return False
        grid[start] = c
        ok = extend_path(c, [start], remaining - 1)
        if not ok:
            grid[start] = -1
        return ok

    if not build_color(0, n):
        return None
    sol = [-1] * n
    eps: dict[int, tuple[int, int]] = {}
    for c, p in enumerate(paths):
        for u in p:
            sol[u] = c
        eps[c] = (p[0], p[-1])
    return sol, eps


def verify_graph_bridge_solution(
    board: GraphBoard,
    sol: list[int],
    endpoints: dict[int, tuple[int, int]],
    graph_bridges: list[GraphBridgeResolved],
    fill_all: bool = True,
    forbid_self_touch: bool = True,
    require_distinct_crossing_colors: bool = True,
) -> tuple[bool, str]:
    """Verify a graph-bridge level solution by expanding crossing tiles and checking paths."""
    if len(sol) != board.num_cells:
        return False, "size_mismatch"
    raw_bridges: list[GraphBridgeSpec] = [
        (u, a1, a2, b1, b2) for u, a1, a2, b1, b2, _ca, _cb in graph_bridges
    ]
    try:
        validate_graph_bridges(board, raw_bridges)
    except ValueError as exc:
        return False, f"invalid_bridges:{exc}"

    bridge_cells = {u for u, *_ in raw_bridges}
    for c, (s, e) in endpoints.items():
        if s in bridge_cells or e in bridge_cells:
            return False, f"endpoint_on_bridge_c{c}"

    expanded_sol = list(sol)
    for u, _a1, _a2, _b1, _b2, ca, cb in graph_bridges:
        if sol[u] != ca:
            return False, f"bridge_color_mismatch_{u}"
        if require_distinct_crossing_colors and ca == cb:
            return False, f"same_color_crossing_{u}"
        expanded_sol.append(cb)

    expanded = expand_graph_bridges(board, raw_bridges)
    return verify_graph_solution(
        expanded,
        expanded_sol,
        endpoints,
        fill_all=fill_all,
        forbid_self_touch=forbid_self_touch,
    )


def generate_graph_bridge_puzzle(
    board: GraphBoard,
    bridges: list[GraphBridgeSpec],
    num_colors: int,
    rng: random.Random,
    min_path_len: int = 3,
    forbid_self_touch: bool = True,
    max_attempts: int = 200,
    max_nodes: int = 40000,
    require_unique: bool = True,
    strict_unique: bool = True,
    require_distinct_crossing_colors: bool = True,
    cache: CacheSession | None = None,
) -> dict[str, Any] | None:
    """Generate an FLPK v2 graph level with crossing bridges using `expand_graph_bridges` + SAT."""
    validate_graph_bridges(board, bridges)
    expanded = expand_graph_bridges(board, bridges)
    bkey = (
        graph_board_key(
            board.name,
            expanded.num_cells,
            expanded.edges,
            fill_all=True,
            mode=f"knot_dc{int(require_distinct_crossing_colors)}",
            bridges=bridges,
        )
        if cache is not None
        else b""
    )

    base_n = board.num_cells
    bridge_nodes: set[int] = set()
    bridge_partner: dict[int, int] = {}
    for bi, (u, _a1, _a2, _b1, _b2) in enumerate(bridges):
        vb = base_n + bi
        bridge_nodes.add(u)
        bridge_nodes.add(vb)
        bridge_partner[u] = vb
        bridge_partner[vb] = u
    frozen_bridge_nodes = frozenset(bridge_nodes)

    for _ in range(max_attempts):
        part = _generate_bridge_aware_partition(
            expanded,
            frozen_bridge_nodes,
            bridge_partner,
            num_colors=num_colors,
            forbid_self_touch=forbid_self_touch,
            rng=rng,
            min_path_len=min_path_len,
            max_nodes=max_nodes,
            require_distinct_crossing_colors=require_distinct_crossing_colors,
        )
        if part is None:
            continue
        sol_exp, eps_exp = part
        ok, _ = verify_graph_solution(
            expanded,
            sol_exp,
            eps_exp,
            fill_all=True,
            forbid_self_touch=forbid_self_touch,
        )
        if not ok:
            continue

        if require_unique:
            psig = (
                canonical_graph_puzzle_sig(expanded.num_cells, eps_exp)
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
                    strict_unique=strict_unique,
                    max_solver_nodes=250000,
                )
                if verdict == "skip":
                    continue
                if verdict == "eligible":
                    need_solve = False

            if need_solve:
                sols, capped = _solve_expanded_graph(
                    expanded,
                    eps_exp,
                    fill_all=True,
                    forbid_self_touch=forbid_self_touch,
                    max_solutions=2,
                )
                s_strict = len(sols) if forbid_self_touch else -1
                c_strict = bool(capped) if forbid_self_touch else False
                s_loose = -1 if forbid_self_touch else len(sols)
                c_loose = False if forbid_self_touch else bool(capped)
                if not capped and len(sols) == 1 and strict_unique and forbid_self_touch:
                    loose_sols, loose_capped = _solve_expanded_graph(
                        expanded,
                        eps_exp,
                        fill_all=True,
                        forbid_self_touch=False,
                        max_solutions=2,
                    )
                    s_loose = len(loose_sols)
                    c_loose = bool(loose_capped)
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
                if capped or len(sols) != 1:
                    continue
                if strict_unique and forbid_self_touch and (c_loose or s_loose != 1):
                    continue

        sol_base = list(sol_exp[:base_n])
        graph_bridges: list[GraphBridgeResolved] = []
        for bi, (u, a1, a2, b1, b2) in enumerate(bridges):
            vb = base_n + bi
            ca = int(sol_exp[u])
            cb = int(sol_exp[vb])
            sol_base[u] = ca
            graph_bridges.append((u, a1, a2, b1, b2, ca, cb))

        level: dict[str, Any] = {
            "shape": board.name,
            "viewbox": list(board.viewbox),
            "polygons": [[list(pt) for pt in poly] for poly in board.polygons],
            "centers": [list(c) for c in board.centers],
            "edges": [list(e) for e in board.edges],
            "num_colors": len(eps_exp),
            "endpoints": {str(c): [s, e] for c, (s, e) in sorted(eps_exp.items())},
            "sol": sol_base,
            "graph_bridges": graph_bridges,
            "fill_all": True,
            "forbid_self_touch": forbid_self_touch,
        }
        if board.face_ids is not None:
            level["face_ids"] = list(board.face_ids)
        if board.edge_kinds is not None:
            level["edge_kinds"] = list(board.edge_kinds)
        return level

    return None


def _canonical_graph_endpoint_key(
    shape_name: str,
    endpoints: dict[str, list[int]],
) -> tuple[str, tuple[tuple[int, int], ...]]:
    pairs = sorted((min(int(pair[0]), int(pair[1])), max(int(pair[0]), int(pair[1]))) for pair in endpoints.values())
    return (shape_name, tuple(pairs))


def build_celtic_knots_pack(
    seed: int = 20260401,
    celtic_count: int = 8,
    figure8_count: int = 8,
    *,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate and FLPK v2-encode the 'Celtic & Infinity Knots' pack."""
    rng = random.Random(seed)
    celtic_board, celtic_bridges = build_celtic_knot_board()
    fig8_board, fig8_bridges = build_figure8_crossing_board(sectors=8)

    specs: list[tuple[GraphBoard, list[GraphBridgeSpec], str, int, tuple[int, ...]]] = [
        (celtic_board, celtic_bridges, "Celtic Knot", celtic_count, (5, 6, 7)),
        (fig8_board, fig8_bridges, "Infinity Crossing", figure8_count, (5, 6, 7)),
    ]

    levels: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, tuple[tuple[int, int], ...]]] = set()
    owns_cache = cache is None
    session = cache if cache is not None else CacheSession(pack_id="celtic-knots", replace_pack=True)
    try:
        for board, bridges, label, target_count, color_cycle in specs:
            generated_for_board = 0
            tries = 0
            while generated_for_board < target_count and tries < target_count * 40:
                tries += 1
                nc = color_cycle[generated_for_board % len(color_cycle)]
                lvl = generate_graph_bridge_puzzle(
                    board,
                    bridges,
                    num_colors=nc,
                    rng=rng,
                    min_path_len=3,
                    forbid_self_touch=True,
                    max_attempts=60,
                    require_unique=True,
                    strict_unique=True,
                    require_distinct_crossing_colors=True,
                    cache=session,
                )
                if lvl is None:
                    continue
                key = _canonical_graph_endpoint_key(board.name, lvl["endpoints"])
                ckey = canonical_corpus_dedupe_key(lvl)
                if key in seen_keys or session.has_emitted(ckey):
                    continue
                seen_keys.add(key)
                session.record_emitted(ckey)
                generated_for_board += 1
                lvl["name"] = f"{label} #{generated_for_board}"
                levels.append(lvl)
            if generated_for_board < target_count:
                raise RuntimeError(
                    f"Only generated {generated_for_board}/{target_count} unique levels for {board.name}"
                )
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
        title="Celtic & Infinity Knots",
        fill_all=True,
        forbid_self_touch=True,
        category="bridges",
        tags=["celtic", "knots", "figure8", "bridges"],
    )
    return raw, levels


def write_celtic_knots_pack(
    output_path: Path | str = "packs/celtic-knots.flp.gz",
    seed: int = 20260401,
    celtic_count: int = 8,
    figure8_count: int = 8,
) -> Path:
    """Build and write gzipped `packs/celtic-knots.flp.gz`."""
    raw, _ = build_celtic_knots_pack(
        seed=seed,
        celtic_count=celtic_count,
        figure8_count=figure8_count,
    )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(out, "wb", compresslevel=9) as f:
        f.write(raw)
    return out


if __name__ == "__main__":
    written = write_celtic_knots_pack()
    print(f"Wrote {written} ({written.stat().st_size:,} bytes)")
