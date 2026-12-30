"""Partition generators: backtracking, rewire, rem=0 scramble, and constructive links-loop."""

from __future__ import annotations

import random
from collections import deque
from collections.abc import Mapping, Sequence

from openflow.cache import canonical_grid_puzzle_sig
from openflow.geometry import (
    Coord,
    WallEdge,
    build_grid_neighbors,
    canonical_endpoint_signature,
    endpoints_to_grid,
    extract_links,
    generate_walls,
    generate_warps,
    verify_solution_paths,
)
from openflow.solvers import sat_available, solve_puzzle, solve_puzzle_cpsat, solve_puzzle_sat


def _partition_state_viable_flat(
    grid: list[int],
    nbrs: tuple[tuple[int, ...], ...],
    head: int,
    placed: int,
    rem: int,
    colors_left_after: int,
    min_path_len: int,
    fill_all: bool,
    visit_buf: list[int] | None = None,
    stamp: int = 1,
) -> bool:
    if not fill_all:
        return True
    if rem < colors_left_after * min_path_len:
        return False
    # Only check for stranded empty components once no future colors remain
    # to start fresh in those cells (dropping the false-positive exits < 2 check).
    if colors_left_after != 0 or rem == 0:
        return True

    # Pinch check: only flood-fill if placing `placed` touches >=2 occupied/wall edges.
    placed_nbrs = nbrs[placed]
    occ_or_edge = 4 - len(placed_nbrs)
    for ni in placed_nbrs:
        if grid[ni] != -1:
            occ_or_edge += 1
    if occ_or_edge < 2:
        return True

    if visit_buf is None:
        visited = [0] * len(grid)
        mark = 1
    else:
        visited = visit_buf
        mark = stamp
    # Single BFS from `head`'s empty neighbors; early-exit once all `rem` cells are reached.
    stack: list[int] = []
    reached = 0
    for ni in nbrs[head]:
        if grid[ni] == -1 and visited[ni] != mark:
            visited[ni] = mark
            reached += 1
            if reached == rem:
                return True
            stack.append(ni)
    while stack:
        cur = stack.pop()
        for ni in nbrs[cur]:
            if grid[ni] == -1 and visited[ni] != mark:
                visited[ni] = mark
                reached += 1
                if reached == rem:
                    return True
                stack.append(ni)
    return False


def generate_partition(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    max_nodes: int = 100000,
    walls: set[WallEdge] | frozenset[WallEdge] | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    total_cells = rows * cols
    if fill_all and num_colors * min_path_len > total_cells:
        return None, 0, False
    if max_path_len is not None and fill_all and num_colors * max_path_len < total_cells:
        return None, 0, False

    # Precompute flat 1D neighbor table (omits walls, adds warp portals).
    nbrs = build_grid_neighbors(rows, cols, walls, warps)

    grid: list[int] = [-1] * total_cells
    visit_buf: list[int] = [0] * total_cells
    visit_stamp = 0
    paths: list[list[int]] = []
    nodes = 0
    hit_limit = False
    _rand = rng.random
    _shuffle = rng.shuffle
    _max_len = max_path_len

    def extend_path(color: int, path: list[int], colors_left_after: int, rem: int) -> bool:
        nonlocal nodes, hit_limit
        nodes += 1
        if nodes > max_nodes:
            hit_limit = True
            return False

        if fill_all and rem < colors_left_after * min_path_len:
            return False
        if (
            _max_len is not None
            and fill_all
            and rem > (_max_len - len(path)) + colors_left_after * _max_len
        ):
            return False

        plen = len(path)
        can_finish = plen >= min_path_len
        if colors_left_after == 0 and fill_all and rem != 0:
            can_finish = False

        head = path[-1]
        cands: list[int] = []
        if _max_len is None or plen < _max_len:
            for ni in nbrs[head]:
                if grid[ni] != -1:
                    continue
                if forbid_self_touch:
                    bad = False
                    for ai in nbrs[ni]:
                        if ai != head and grid[ai] == color:
                            bad = True
                            break
                    if bad:
                        continue
                cands.append(ni)

        nc = len(cands)
        if nc == 2:
            if _rand() < 0.5:
                cands[0], cands[1] = cands[1], cands[0]
        elif nc == 3:
            if _rand() < 0.5:
                cands[0], cands[1] = cands[1], cands[0]
            r = _rand()
            if r < 0.3333333333333333:
                cands[0], cands[2] = cands[2], cands[0]
            elif r < 0.6666666666666667:
                cands[1], cands[2] = cands[2], cands[1]
        elif nc > 3:
            _shuffle(cands)

        if colors_left_after == 0 and fill_all:
            nonlocal visit_stamp
            if rem == 0 and can_finish:
                paths.append(path.copy())
                return True
            next_rem = rem - 1
            for ni in cands:
                grid[ni] = color
                path.append(ni)
                visit_stamp += 1
                if _partition_state_viable_flat(
                    grid, nbrs, ni, ni, next_rem, colors_left_after, min_path_len, fill_all, visit_buf, visit_stamp
                ) and extend_path(color, path, colors_left_after, next_rem):
                    return True
                path.pop()
                grid[ni] = -1
            return False

        if can_finish and nc:
            if _rand() < 0.5:
                actions = (True, False)
            else:
                actions = (False, True)
        elif can_finish:
            actions = (True,)
        elif nc:
            actions = (False,)
        else:
            return False

        next_rem = rem - 1
        for do_finish in actions:
            if do_finish:
                paths.append(path.copy())
                if build_color(color + 1, rem):
                    return True
                paths.pop()
            else:
                for ni in cands:
                    grid[ni] = color
                    path.append(ni)
                    if extend_path(color, path, colors_left_after, next_rem):
                        return True
                    path.pop()
                    grid[ni] = -1
        return False

    def build_color(color: int, rem: int) -> bool:
        nonlocal hit_limit
        if color == num_colors:
            return (not fill_all) or (rem == 0)
        if rem == 0:
            return False

        # Bucket empty cells by empty-neighbor degree (0..4) instead of full sort.
        buckets: list[list[int]] = [[], [], [], [], []]
        for i, val in enumerate(grid):
            if val != -1:
                continue
            deg = 0
            for ni in nbrs[i]:
                if grid[ni] == -1:
                    deg += 1
            buckets[deg].append(i)

        chosen: list[int] = []
        for b in buckets:
            if not b:
                continue
            need = 6 - len(chosen)
            if len(b) <= need:
                if len(b) > 1:
                    _shuffle(b)
                chosen.extend(b)
            else:
                _shuffle(b)
                chosen.extend(b[:need])
            if len(chosen) >= 6:
                break

        next_colors = num_colors - color - 1
        next_rem = rem - 1
        for si in chosen:
            grid[si] = color
            if extend_path(color, [si], next_colors, next_rem):
                return True
            grid[si] = -1
            if hit_limit:
                return False
        return False

    if not build_color(0, total_cells):
        return None, nodes, hit_limit

    grid_2d = [grid[r * cols : (r + 1) * cols] for r in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {
        c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in enumerate(paths)
    }
    return (grid_2d, endpoints), nodes, hit_limit

def _check_self_touch_cell(
    grid: list[int],
    nbrs: tuple[tuple[int, ...], ...],
    color: int,
    cell: int,
    allowed_neighbor: int,
) -> bool:
    """Return True if placing `color` at `cell` (extending from `allowed_neighbor`)
    would illegally touch another cell of the same `color`."""
    for ai in nbrs[cell]:
        if ai != allowed_neighbor and grid[ai] == color:
            return True
    return False


def _verify_flat_partition(
    grid: list[int],
    paths: list[deque[int]],
    nbrs: tuple[tuple[int, ...], ...],
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
) -> bool:
    if fill_all and any(v == -1 for v in grid):
        return False
    for color, p in enumerate(paths):
        plen = len(p)
        if plen < min_path_len:
            return False
        if max_path_len is not None and plen > max_path_len:
            return False
        if forbid_self_touch:
            prev_u = -1
            p_list = list(p)
            for k in range(plen):
                u = p_list[k]
                next_u = p_list[k + 1] if k + 1 < plen else -1
                for ai in nbrs[u]:
                    if ai != prev_u and ai != next_u and grid[ai] == color:
                        return False
                prev_u = u
    return True


def partition_paths_from_artifact(level: Mapping[str, object]) -> list[list[int]] | None:
    """Extract ordered, validated full-grid path partitions from a standard artifact."""
    rows_raw = level.get("rows")
    cols_raw = level.get("cols")
    puzzle_raw = level.get("puzzle")
    solutions_raw = level.get("solutions")
    if (
        not isinstance(rows_raw, int)
        or not isinstance(cols_raw, int)
        or not isinstance(puzzle_raw, list)
        or not isinstance(solutions_raw, list)
        or not solutions_raw
        or not isinstance(solutions_raw[0], list)
        or any(not isinstance(row, list) for row in puzzle_raw)
        or any(not isinstance(row, list) for row in solutions_raw[0])
    ):
        return None
    rows, cols = rows_raw, cols_raw
    try:
        puzzle = [[int(value) for value in row] for row in puzzle_raw]
        solution = [[int(value) for value in row] for row in solutions_raw[0]]
    except (TypeError, ValueError):
        return None
    if (
        rows < 1
        or cols < 1
        or level.get("fill_all") is not True
        or level.get("forbid_self_touch") is not True
        or level.get("mode") not in (None, "", "standard", "grid")
        or any(level.get(key) for key in ("board_kind", "edges", "bridges", "walls", "warps", "links", "blocked"))
    ):
        return None
    try:
        ok, _reason = verify_solution_paths(
            solution, puzzle, rows, cols, True, True
        )
    except (TypeError, ValueError):
        return None
    if not ok:
        return None

    puzzle_flat = [int(value) for row in puzzle for value in row]
    solution_flat = [int(value) for row in solution for value in row]
    colors = sorted({value for value in puzzle_flat if value >= 0})
    endpoints: dict[int, list[int]] = {color: [] for color in colors}
    for cell, color in enumerate(puzzle_flat):
        if color >= 0:
            endpoints[color].append(cell)
    if any(len(points) != 2 for points in endpoints.values()):
        return None

    neighbors = build_grid_neighbors(rows, cols)
    paths: list[list[int]] = []
    covered: set[int] = set()
    for color in colors:
        start, goal = endpoints[color]
        color_cells = {idx for idx, value in enumerate(solution_flat) if value == color}
        path = [start]
        seen = {start}
        previous = -1
        current = start
        while current != goal:
            next_cells = [
                neighbor
                for neighbor in neighbors[current]
                if neighbor != previous and solution_flat[neighbor] == color
            ]
            if len(next_cells) != 1:
                return None
            previous, current = current, next_cells[0]
            if current in seen:
                return None
            seen.add(current)
            path.append(current)
        if seen != color_cells or covered.intersection(seen):
            return None
        covered.update(seen)
        paths.append(path)
    if len(covered) != rows * cols:
        return None
    return paths


def embed_partition_paths(
    paths: Sequence[Sequence[int]],
    source_rows: int,
    source_cols: int,
    target_rows: int,
    target_cols: int,
    offset_row: int = 0,
    offset_col: int = 0,
) -> list[list[int]]:
    """Embed a smaller grid's ordered paths into a larger grid at a fixed offset."""
    if (
        source_rows < 1
        or source_cols < 1
        or source_rows > target_rows
        or source_cols > target_cols
        or offset_row < 0
        or offset_col < 0
        or offset_row + source_rows > target_rows
        or offset_col + source_cols > target_cols
    ):
        raise ValueError("Source grid and offset must fit inside the target grid")
    embedded: list[list[int]] = []
    for path in paths:
        mapped: list[int] = []
        for cell in path:
            if not 0 <= cell < source_rows * source_cols:
                raise ValueError("Source path contains an invalid cell")
            row, col = divmod(cell, source_cols)
            mapped.append((row + offset_row) * target_cols + col + offset_col)
        embedded.append(mapped)
    return embedded


def generate_partition_rewire(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    max_iters: int = 25000,
    restarts: int = 12,
    walls: set[WallEdge] | frozenset[WallEdge] | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
    seed_paths: Sequence[Sequence[int]] | None = None,
    min_seed_rewire_steps: int = 1,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    """Seed-and-rewire partition generator for larger grids (e.g. 8x10, 15x15, 16x16).

    Seeds `num_colors` valid simple paths, then iteratively extends into empty
    cells and steals boundary endpoints from neighboring paths while preserving
    connectivity and `forbid_self_touch`.
    """
    total_cells = rows * cols
    if fill_all and num_colors * min_path_len > total_cells:
        return None, 0, False
    if max_path_len is not None and fill_all and num_colors * max_path_len < total_cells:
        return None, 0, False

    nbrs = build_grid_neighbors(rows, cols, walls, warps)
    if seed_paths is not None:
        if not fill_all or min_seed_rewire_steps < 1:
            raise ValueError("Artifact seed partitions require fill_all and at least one rewire step")
        if len(seed_paths) != num_colors:
            raise ValueError("Seed partition color count does not match num_colors")
        seed_grid = [-1] * total_cells
        seed_deques: list[deque[int]] = []
        seen_seed_cells: set[int] = set()
        for color, raw_path in enumerate(seed_paths):
            path = [int(cell) for cell in raw_path]
            if not path or (max_path_len is not None and len(path) > max_path_len):
                raise ValueError("Seed partition violates path length constraints")
            for idx, cell in enumerate(path):
                if not 0 <= cell < total_cells or cell in seen_seed_cells:
                    raise ValueError("Seed partition has an invalid or repeated cell")
                if idx and cell not in nbrs[path[idx - 1]]:
                    raise ValueError("Seed partition path contains non-adjacent cells")
                seen_seed_cells.add(cell)
                seed_grid[cell] = color
            seed_deques.append(deque(path))
        if not seen_seed_cells or not _verify_flat_partition(
            seed_grid,
            seed_deques,
            nbrs,
            False,
            forbid_self_touch,
            1,
            max_path_len,
        ):
            raise ValueError("Seed paths are not a valid partial partition")
        prepared_seed_paths = seed_deques
    else:
        prepared_seed_paths = None

    _rand = rng.random
    _shuffle = rng.shuffle
    steps_total = 0
    iters_per_restart = max(500, max_iters // max(1, restarts))
    order = list(range(num_colors))

    def _mark_len(
        col: int,
        plens: list[int],
        short_list: list[int],
        short_pos: list[int],
    ) -> None:
        is_short = plens[col] < min_path_len
        pos = short_pos[col]
        if is_short and pos == -1:
            short_pos[col] = len(short_list)
            short_list.append(col)
        elif not is_short and pos != -1:
            last_col = short_list.pop()
            if col != last_col:
                short_list[pos] = last_col
                short_pos[last_col] = pos
            short_pos[col] = -1

    for _attempt in range(restarts):
        use_artifact_seed = False
        if _attempt == 0 and prepared_seed_paths is not None:
            use_artifact_seed = True
            paths = [deque(path) for path in prepared_seed_paths]
            grid = [-1] * total_cells
            plens = [len(path) for path in paths]
            for color, path in enumerate(paths):
                for cell in path:
                    grid[cell] = color
            rem = total_cells - sum(plens)
        else:
            grid = [-1] * total_cells
            starts = list(range(total_cells))
            _shuffle(starts)

            paths = []
            plens = [1] * num_colors
            for c in range(num_colors):
                si = starts[c]
                grid[si] = c
                paths.append(deque((si,)))
            rem = total_cells - num_colors

            # Round-robin greedy seed growth
            progressed = True
            while progressed and rem > 0:
                progressed = False
                _shuffle(order)
                for c in order:
                    if max_path_len is not None and plens[c] >= max_path_len:
                        continue
                    p = paths[c]
                    ends = (True, False) if _rand() < 0.5 else (False, True)
                    for at_head in ends:
                        end_cell = p[-1] if at_head else p[0]
                        cands: list[int] = []
                        for ni in nbrs[end_cell]:
                            if grid[ni] != -1:
                                continue
                            if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, end_cell):
                                continue
                            cands.append(ni)
                        if cands:
                            nc = len(cands)
                            pick = cands[0] if nc == 1 else cands[int(_rand() * nc)]
                            grid[pick] = c
                            if at_head:
                                p.append(pick)
                            else:
                                p.appendleft(pick)
                            plens[c] += 1
                            rem -= 1
                            progressed = True
                            break

        # Track colors below min_path_len in O(1) via swap-pop array.
        short_list: list[int] = []
        short_pos: list[int] = [-1] * num_colors
        for c in range(num_colors):
            if plens[c] < min_path_len:
                short_pos[c] = len(short_list)
                short_list.append(c)

        # Rewire loop: fill empties and repair length constraints
        stagnant = 0
        seed_moves = 0
        for _step in range(iters_per_restart):
            steps_total += 1
            seed_ready = not use_artifact_seed or seed_moves >= min_seed_rewire_steps
            if seed_ready and not short_list and (not fill_all or rem == 0) and _verify_flat_partition(
                grid, paths, nbrs, fill_all, forbid_self_touch, min_path_len, max_path_len
            ):
                grid_2d = [grid[r * cols : (r + 1) * cols] for r in range(rows)]
                endpoints: dict[int, tuple[Coord, Coord]] = {
                    c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in enumerate(paths)
                }
                return (grid_2d, endpoints), steps_total, False

            moved = False
            n_short = len(short_list)
            if n_short and _rand() < 0.6:
                c = short_list[int(_rand() * n_short)]
            else:
                c = int(_rand() * num_colors)

            p = paths[c]
            can_grow = max_path_len is None or plens[c] < max_path_len
            at_head = _rand() < 0.5
            end_cell = p[-1] if at_head else p[0]

            # Move 1: extend directly into an empty neighbor
            if can_grow and rem > 0:
                cands = []
                for ni in nbrs[end_cell]:
                    if grid[ni] != -1:
                        continue
                    if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, end_cell):
                        continue
                    cands.append(ni)
                if cands:
                    nc = len(cands)
                    pick = cands[0] if nc == 1 else cands[int(_rand() * nc)]
                    grid[pick] = c
                    if at_head:
                        p.append(pick)
                    else:
                        p.appendleft(pick)
                    plens[c] += 1
                    _mark_len(c, plens, short_list, short_pos)
                    rem -= 1
                    moved = True

            # Move 2: steal an endpoint cell from a neighboring color
            if not moved and can_grow:
                steal_cands: list[tuple[int, int, bool]] = []
                for ni in nbrs[end_cell]:
                    other = grid[ni]
                    if other == -1 or other == c:
                        continue
                    if plens[other] <= 2:
                        continue
                    if stagnant < 40 and plens[other] <= min_path_len and plens[c] >= min_path_len:
                        continue
                    op = paths[other]
                    if ni == op[-1]:
                        o_head = True
                    elif ni == op[0]:
                        o_head = False
                    else:
                        continue
                    if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, end_cell):
                        continue
                    steal_cands.append((ni, other, o_head))
                if steal_cands:
                    nsc = len(steal_cands)
                    ni, other, o_head = steal_cands[0] if nsc == 1 else steal_cands[int(_rand() * nsc)]
                    if o_head:
                        paths[other].pop()
                    else:
                        paths[other].popleft()
                    plens[other] -= 1
                    _mark_len(other, plens, short_list, short_pos)
                    grid[ni] = c
                    if at_head:
                        p.append(ni)
                    else:
                        p.appendleft(ni)
                    plens[c] += 1
                    _mark_len(c, plens, short_list, short_pos)
                    moved = True

            # Move 3: perturbation on plateau — shrink a long path end by 1 cell
            if not moved and stagnant > 25:
                rc = int(_rand() * num_colors)
                if plens[rc] > 2:
                    rp = paths[rc]
                    freed = rp.pop() if _rand() < 0.5 else rp.popleft()
                    plens[rc] -= 1
                    _mark_len(rc, plens, short_list, short_pos)
                    grid[freed] = -1
                    rem += 1
                    moved = True
                    stagnant = 0

            if moved:
                if use_artifact_seed:
                    seed_moves += 1
                stagnant = 0 if (rem == 0 or _rand() < 0.5) else stagnant + 1
            else:
                stagnant += 1

    return None, steps_total, True


def compute_scaled_budgets(
    rows: int,
    cols: int,
    base_gen_nodes: int,
    base_solver_nodes: int,
    scale_with_area: bool,
) -> tuple[int, int]:
    if not scale_with_area:
        return base_gen_nodes, base_solver_nodes
    area = rows * cols
    factor = max(1.0, area / 25.0) ** 1.35
    return int(round(base_gen_nodes * factor)), int(round(base_solver_nodes * factor))


def _init_valid_strips(
    rows: int,
    cols: int,
    num_colors: int,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[list[int], list[deque[int]]] | None:
    """Build a valid rem=0 partition from straight row/column strips."""
    warp_set = warps or frozenset()
    orientations = [(rows, cols, False), (cols, rows, True)]
    if rng.random() < 0.5:
        orientations.reverse()
    for R, C, transposed in orientations:
        if num_colors < R:
            continue
        if R * (C // max(1, min_path_len)) < num_colors:
            continue
        # Any strip whose two ends are linked by a warp must be split into >=2 segments
        # so it doesn't wrap around and touch itself on initialization.
        counts = [1] * R
        if warp_set:
            for r in range(R):
                if transposed:
                    u, v = r, (rows - 1) * cols + r
                else:
                    u, v = r * cols, r * cols + (cols - 1)
                edge = (u, v) if u < v else (v, u)
                if edge in warp_set:
                    counts[r] = 2
        if sum(counts) > num_colors:
            continue
        if any(C // counts[r] < min_path_len for r in range(R)):
            continue
        rem = num_colors - sum(counts)
        ok = True
        for _ in range(rem):
            cands = [r for r in range(R) if C // (counts[r] + 1) >= min_path_len]
            if not cands:
                ok = False
                break
            counts[cands[int(rng.random() * len(cands))]] += 1
        if not ok:
            continue
        paths: list[deque[int]] = []
        for r in range(R):
            k = counts[r]
            base, extra = divmod(C, k)
            lens = [base + (1 if i < extra else 0) for i in range(k)]
            rng.shuffle(lens)
            if any(ln < min_path_len for ln in lens):
                ok = False
                break
            if max_path_len is not None and any(ln > max_path_len for ln in lens):
                ok = False
                break
            col_cur = 0
            for ln in lens:
                if transposed:
                    seg = [c * cols + r for c in range(col_cur, col_cur + ln)]
                else:
                    seg = [r * cols + c for c in range(col_cur, col_cur + ln)]
                paths.append(deque(seg))
                col_cur += ln
        if ok and len(paths) == num_colors:
            grid = [-1] * (rows * cols)
            for c, p in enumerate(paths):
                for u in p:
                    grid[u] = c
            return grid, paths
    # On even square torus grids (rows == cols >= 6), straight strips wrap into cycles
    # and require >= 2*rows colors; fall back to 2-diagonal staircase rings which need >= rows colors.
    if warp_set and rows == cols and rows >= 6 and rows % 2 == 0 and num_colors >= rows:
        return _init_torus_staircases(rows, num_colors, min_path_len, max_path_len, rng)
    if warp_set and rows == cols and rows >= 5 and rows % 2 == 1 and num_colors >= rows:
        return _init_odd_torus_staircases(rows, num_colors, min_path_len, max_path_len, rng)
    return None


def _init_torus_staircases(
    n: int,
    num_colors: int,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
) -> tuple[list[int], list[deque[int]]] | None:
    """Tile an even n x n torus with num_colors >= n self-touch-free staircase paths."""
    n_rings = n // 2
    if num_colors < 2 * n_rings:
        return None
    if 2 * n // 2 < min_path_len:
        return None

    # Build n/2 disjoint closed staircase rings of length 2*n from adjacent diagonals.
    rings: list[list[int]] = []
    for m in range(n_rings):
        d = 2 * m
        ring: list[int] = []
        for s in range(n):
            ring.append(((d + s) % n) * n + (s % n))
            ring.append(((d + s) % n) * n + ((s + 1) % n))
        rot = int(rng.random() * len(ring))
        rings.append(ring[rot:] + ring[:rot])

    counts = [2] * n_rings
    rem = num_colors - 2 * n_rings
    ring_len = 2 * n
    for _ in range(rem):
        cands = [i for i in range(n_rings) if ring_len // (counts[i] + 1) >= min_path_len]
        if not cands:
            return None
        counts[cands[int(rng.random() * len(cands))]] += 1

    paths: list[deque[int]] = []
    for ring, k in zip(rings, counts, strict=True):
        base, extra = divmod(ring_len, k)
        lens = [base + (1 if i < extra else 0) for i in range(k)]
        rng.shuffle(lens)
        if any(ln < min_path_len for ln in lens):
            return None
        if max_path_len is not None and any(ln > max_path_len for ln in lens):
            return None
        cur = 0
        for ln in lens:
            paths.append(deque(ring[cur : cur + ln]))
            cur += ln

    grid = [-1] * (n * n)
    for c, p in enumerate(paths):
        for u in p:
            grid[u] = c
    return grid, paths


def _init_odd_torus_staircases(
    n: int,
    num_colors: int,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
) -> tuple[list[int], list[deque[int]]] | None:
    """Tile an odd n x n torus with num_colors >= n self-touch-free staircase paths.

    Along an alternating (0,1)/(1,0) staircase of length n, r+c visits 0..n-1.
    Translating by k*(1,-1) preserves r+c and shifts r-c by 2k mod n; since n
    is odd, gcd(2, n) == 1 so the n translates partition the torus cleanly.
    """
    if num_colors < n or n < min_path_len:
        return None
    base_path: list[tuple[int, int]] = [(0, 0)]
    for i in range(n - 1):
        r, c = base_path[-1]
        if i % 2 == 0:
            base_path.append((r, (c + 1) % n))
        else:
            base_path.append(((r + 1) % n, c))

    r0 = int(rng.random() * n)
    c0 = int(rng.random() * n)
    strips: list[list[int]] = []
    for k in range(n):
        dr = (r0 + k) % n
        dc = (c0 - k) % n
        strip = [((r + dr) % n) * n + ((c + dc) % n) for r, c in base_path]
        if rng.random() < 0.5:
            strip.reverse()
        strips.append(strip)

    counts = [1] * n
    rem = num_colors - n
    for _ in range(rem):
        cands = [i for i in range(n) if n // (counts[i] + 1) >= min_path_len]
        if not cands:
            return None
        counts[cands[int(rng.random() * len(cands))]] += 1

    paths: list[deque[int]] = []
    for strip, k in zip(strips, counts, strict=True):
        base, extra = divmod(n, k)
        lens = [base + (1 if i < extra else 0) for i in range(k)]
        rng.shuffle(lens)
        if any(ln < min_path_len for ln in lens):
            return None
        if max_path_len is not None and any(ln > max_path_len for ln in lens):
            return None
        cur = 0
        for ln in lens:
            paths.append(deque(strip[cur : cur + ln]))
            cur += ln

    grid = [-1] * (n * n)
    for c, p in enumerate(paths):
        for u in p:
            grid[u] = c
    return grid, paths


def generate_walls_for_solution(
    rows: int,
    cols: int,
    mode: str,
    wall_count: int | None,
    grid_2d: list[list[int]],
    rng: random.Random,
) -> list[WallEdge]:
    """Place walls only between different-color cells of an already-valid solution."""
    m = mode.lower()
    if m == "none" or rows * cols < 9:
        return []

    def is_diff(u: int, v: int) -> bool:
        r1, c1 = divmod(u, cols)
        r2, c2 = divmod(v, cols)
        return grid_2d[r1][c1] != grid_2d[r2][c2]

    if m == "courtyard":
        max_h = max(2, rows - 2)
        max_w = max(2, cols - 2)
        best: list[WallEdge] = []
        for _ in range(16):
            rh = rng.randint(2, max_h)
            rw = rng.randint(2, max_w)
            r1 = rng.randint(1, max(1, rows - rh - 1)) if rows > rh + 1 else 0
            c1 = rng.randint(1, max(1, cols - rw - 1)) if cols > rw + 1 else 0
            r2 = r1 + rh - 1
            c2 = c1 + rw - 1
            cand: list[WallEdge] = []
            for c in range(c1, c2 + 1):
                if r1 > 0:
                    e = ((r1 - 1) * cols + c, r1 * cols + c)
                    if is_diff(e[0], e[1]):
                        cand.append(e)
                if r2 + 1 < rows:
                    e = (r2 * cols + c, (r2 + 1) * cols + c)
                    if is_diff(e[0], e[1]):
                        cand.append(e)
            for r in range(r1, r2 + 1):
                if c1 > 0:
                    e = (r * cols + (c1 - 1), r * cols + c1)
                    if is_diff(e[0], e[1]):
                        cand.append(e)
                if c2 + 1 < cols:
                    e = (r * cols + c2, r * cols + (c2 + 1))
                    if is_diff(e[0], e[1]):
                        cand.append(e)
            if len(cand) > len(best):
                best = cand
            if len(best) >= 4:
                break
        if wall_count is not None and wall_count > 0 and len(best) > wall_count:
            best = rng.sample(best, wall_count)
        return sorted(set(best))

    if m == "random":
        target = wall_count if (wall_count is not None and wall_count > 0) else max(1, (rows * cols) // 8)
        candidates: list[WallEdge] = []
        for r in range(rows):
            for c in range(cols - 1):
                u, v = r * cols + c, r * cols + c + 1
                if grid_2d[r][c] != grid_2d[r][c + 1]:
                    candidates.append((u, v))
        for r in range(rows - 1):
            for c in range(cols):
                u, v = r * cols + c, (r + 1) * cols + c
                if grid_2d[r][c] != grid_2d[r + 1][c]:
                    candidates.append((u, v))
        rng.shuffle(candidates)
        return sorted(candidates[:target])

    return []


def generate_partition_rem0_scramble(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    steps: int | None = None,
    warps: set[WallEdge] | frozenset[WallEdge] | None = None,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    """Generate a guaranteed rem=0 full-board partition by scrambling valid strips.

    Starts from straight row/column strips (100% valid, zero empties, zero
    self-touches) and applies invariant-preserving endpoint-steal and
    split-and-merge moves. Ideal for dense large grids such as 10x10 and 15x15.
    """
    if not fill_all:
        return None, 0, False
    total_cells = rows * cols
    if num_colors * min_path_len > total_cells:
        return None, 0, False
    if max_path_len is not None and num_colors * max_path_len < total_cells:
        return None, 0, False

    init = _init_valid_strips(rows, cols, num_colors, min_path_len, max_path_len, rng, warps=warps)
    if init is None:
        return None, 0, False
    grid, paths = init
    plens = [len(p) for p in paths]

    nbrs = build_grid_neighbors(rows, cols, None, warps)
    _rand = rng.random
    total_steps = steps if steps is not None else total_cells * 40

    def can_append_seq(target_c: int, target_h: bool, seq: list[int]) -> bool:
        if max_path_len is not None and plens[target_c] + len(seq) > max_path_len:
            return False
        if not forbid_self_touch:
            return True
        tp = paths[target_c]
        te = tp[-1] if target_h else tp[0]
        for idx, u in enumerate(seq):
            for v in nbrs[u]:
                if grid[v] == target_c and not (idx == 0 and v == te):
                    return False
        return True

    def try_split_merge(c: int) -> bool:
        plen = plens[c]
        if plen < 2 * min_path_len:
            return False
        pl = list(paths[c])
        k = min_path_len + int(_rand() * (plen - 2 * min_path_len + 1))
        if _rand() < 0.5:
            keep, detach = pl[:k], pl[k:]
        else:
            keep, detach = pl[k:], pl[:k]
        revs = (False, True) if _rand() < 0.5 else (True, False)
        for rev in revs:
            seq = list(reversed(detach)) if rev else detach
            u = seq[0]
            for ni in nbrs[u]:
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
                if can_append_seq(o, oh, seq):
                    if oh:
                        op.extend(seq)
                    else:
                        for ru in seq:
                            op.appendleft(ru)
                    for ru in seq:
                        grid[ru] = o
                    plens[o] += len(seq)
                    paths[c] = deque(keep)
                    plens[c] = len(keep)
                    return True
        return False

    for _ in range(total_steps):
        c = int(_rand() * num_colors)
        if _rand() < 0.12:
            try_split_merge(c)
            continue
        if max_path_len is not None and plens[c] >= max_path_len:
            continue
        p = paths[c]
        at_head = _rand() < 0.5
        e = p[-1] if at_head else p[0]
        steal: list[tuple[int, int, bool]] = []
        for ni in nbrs[e]:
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
            if forbid_self_touch and _check_self_touch_cell(grid, nbrs, c, ni, e):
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

    grid_2d = [grid[r * cols : (r + 1) * cols] for r in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {
        c: (divmod(p[0], cols), divmod(p[-1], cols)) for c, p in enumerate(paths)
    }
    return (grid_2d, endpoints), total_steps, False


def _canonical_hamiltonian_cycle(rows: int, cols: int) -> list[int] | None:
    """Return a canonical snake Hamiltonian cycle for any even-sized grid."""
    if rows < 2 or cols < 2 or (rows * cols) % 2 == 1:
        return None
    transpose = rows % 2 == 1
    r_cnt, c_cnt = (cols, rows) if transpose else (rows, cols)
    pts: list[tuple[int, int]] = []
    for r in range(r_cnt):
        if r % 2 == 0:
            for c in range(1, c_cnt):
                pts.append((r, c))
        else:
            for c in range(c_cnt - 1, 0, -1):
                pts.append((r, c))
    for r in range(r_cnt - 1, -1, -1):
        pts.append((r, 0))
    if transpose:
        return [c * cols + r for r, c in pts]
    return [r * cols + c for r, c in pts]


def _cut_cycle_into_segments(
    cycle: list[int],
    rows: int,
    cols: int,
    num_colors: int,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
) -> list[list[int]] | None:
    """Partition a Hamiltonian cycle into num_colors valid contiguous segments."""
    n = len(cycle)
    if forbid_self_touch:
        pos = [0] * n
        for idx, cell in enumerate(cycle):
            pos[cell] = idx
        fwd_chord = [n] * n
        for i in range(n):
            u = cycle[i]
            r, c = divmod(u, cols)
            best = n
            if r > 0:
                d = (pos[u - cols] - i) % n
                if 2 <= d < best:
                    best = d
            if r + 1 < rows:
                d = (pos[u + cols] - i) % n
                if 2 <= d < best:
                    best = d
            if c > 0:
                d = (pos[u - 1] - i) % n
                if 2 <= d < best:
                    best = d
            if c + 1 < cols:
                d = (pos[u + 1] - i) % n
                if 2 <= d < best:
                    best = d
            fwd_chord[i] = best
        max_end = [0] * (2 * n)
        lim = 2 * n
        for i in range(2 * n - 1, -1, -1):
            lim = min(lim, i + fwd_chord[i % n])
            max_end[i] = lim
    else:
        max_end = [i + n for i in range(2 * n)]

    _rand = rng.random
    for _ in range(12):
        s = int(_rand() * n)
        end_target = s + n
        cur = s
        cuts = [s]
        ok = True
        while cur < end_target:
            nxt = max_end[cur]
            if max_path_len is not None:
                nxt = min(nxt, cur + max_path_len)
            if nxt >= end_target:
                break
            if nxt - cur < min_path_len:
                ok = False
                break
            cuts.append(nxt)
            cur = nxt
            if len(cuts) > num_colors:
                ok = False
                break
        if not ok or len(cuts) > num_colors:
            continue
        last_len = end_target - cuts[-1]
        if last_len < min_path_len or (max_path_len is not None and last_len > max_path_len):
            continue

        # Split longest segments until we have exactly num_colors segments.
        lens = [
            (cuts[i + 1] if i + 1 < len(cuts) else end_target) - cuts[i]
            for i in range(len(cuts))
        ]
        while len(cuts) < num_colors:
            best_i = -1
            best_l = -1
            for i, seg_len in enumerate(lens):
                if seg_len >= 2 * min_path_len and seg_len > best_l:
                    best_l = seg_len
                    best_i = i
            if best_i < 0:
                break
            half = lens[best_i] // 2
            mid = cuts[best_i] + half
            cuts.insert(best_i + 1, mid)
            lens[best_i] = half
            lens.insert(best_i + 1, best_l - half)
        if len(cuts) != num_colors:
            continue

        # Gently slide boundaries left/right to balance and randomize segment lengths.
        for _ in range(num_colors * 6):
            bi = int(_rand() * num_colors)
            prev_i = (bi - 1) % num_colors
            delta = -1 if _rand() < 0.5 else 1
            if delta == -1:
                if lens[prev_i] <= min_path_len:
                    continue
                if max_path_len is not None and lens[bi] >= max_path_len:
                    continue
                new_cut = cuts[bi] - 1
                seg_end = cuts[bi] + lens[bi]
                if seg_end <= max_end[new_cut % n] + (new_cut - new_cut % n):
                    cuts[bi] = new_cut
                    lens[prev_i] -= 1
                    lens[bi] += 1
            else:
                if lens[bi] <= min_path_len:
                    continue
                if max_path_len is not None and lens[prev_i] >= max_path_len:
                    continue
                prev_start = cuts[bi] - lens[prev_i]
                new_cut = cuts[bi] + 1
                if new_cut <= max_end[prev_start % n] + (prev_start - prev_start % n):
                    cuts[bi] = new_cut
                    lens[prev_i] += 1
                    lens[bi] -= 1

        # Recompute segments using cyclic cuts to avoid wraparound edge bugs.
        segs: list[list[int]] = []
        base_start = cuts[0]
        cur_pos = base_start
        for i in range(num_colors):
            seg_len = lens[i]
            segs.append([cycle[(cur_pos + offset) % n] for offset in range(seg_len)])
            cur_pos += seg_len
        return segs
    return None


def generate_partition_links_loop(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    rounds: int | None = None,
) -> tuple[
    tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None,
    list[WallEdge],
    int,
    bool,
]:
    """Constructively generate a full-board closed-cycle links-loop partition.

    On an unwarped grid graph (bipartite), a closed Hamiltonian cycle only exists
    when rows * cols is even. Starts from a canonical snake Hamiltonian cycle and
    applies accepted backbite-close mutations that preserve valid K-color cutting
    with zero self-touches.
    """
    if not fill_all or num_colors < 2:
        return None, [], 0, False
    total_cells = rows * cols
    if total_cells % 2 == 1:
        return None, [], 0, False
    if num_colors * min_path_len > total_cells:
        return None, [], 0, False
    if max_path_len is not None and num_colors * max_path_len < total_cells:
        return None, [], 0, False

    cyc = _canonical_hamiltonian_cycle(rows, cols)
    if cyc is None:
        return None, [], 0, False

    nbrs = build_grid_neighbors(rows, cols, None, None)
    _rand = rng.random
    n_rounds = rounds if rounds is not None else min(100, max(40, total_cells))
    best_segs: list[list[int]] | None = None
    work_steps = 0

    for _ in range(n_rounds):
        rot = int(_rand() * total_cells)
        p = cyc[rot:] + cyc[:rot]
        pos = [0] * total_cells
        for idx, u in enumerate(p):
            pos[u] = idx
        closed: list[int] | None = None
        for step in range(40):
            work_steps += 1
            if _rand() < 0.5:
                u = p[-1]
                ns = nbrs[u]
                v = ns[int(_rand() * len(ns))]
                iv = pos[v]
                if iv < total_cells - 2:
                    lo, hi = iv + 1, total_cells - 1
                    while lo < hi:
                        a, b = p[lo], p[hi]
                        p[lo], p[hi] = b, a
                        pos[a], pos[b] = hi, lo
                        lo += 1
                        hi -= 1
            else:
                u = p[0]
                ns = nbrs[u]
                v = ns[int(_rand() * len(ns))]
                iv = pos[v]
                if iv > 1:
                    lo, hi = 0, iv - 1
                    while lo < hi:
                        a, b = p[lo], p[hi]
                        p[lo], p[hi] = b, a
                        pos[a], pos[b] = hi, lo
                        lo += 1
                        hi -= 1
            if step >= 1 and p[0] in nbrs[p[-1]]:
                closed = p
                break
        if closed is not None:
            segs = _cut_cycle_into_segments(
                closed, rows, cols, num_colors, forbid_self_touch, min_path_len, max_path_len, rng
            )
            if segs is not None:
                cyc = closed
                best_segs = segs

    if best_segs is None:
        best_segs = _cut_cycle_into_segments(
            cyc, rows, cols, num_colors, forbid_self_touch, min_path_len, max_path_len, rng
        )
    if best_segs is None:
        return None, [], work_steps, False

    grid_2d = [[-1] * cols for _ in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {}
    links: list[WallEdge] = []
    for c, seg in enumerate(best_segs):
        for cell in seg:
            r, col = divmod(cell, cols)
            grid_2d[r][col] = c
        endpoints[c] = (divmod(seg[0], cols), divmod(seg[-1], cols))
        nxt_seg = best_segs[(c + 1) % num_colors]
        u, v = seg[-1], nxt_seg[0]
        links.append((u, v) if u < v else (v, u))
    links.sort()
    return (grid_2d, endpoints), links, work_steps, False


def _canonical_hamiltonian_path(rows: int, cols: int) -> list[int] | None:
    """Return a canonical snake Hamiltonian path for any grid with rows >= 2, cols >= 2."""
    if rows < 2 or cols < 2:
        return None
    pts: list[int] = []
    for r in range(rows):
        if r % 2 == 0:
            for c in range(cols):
                pts.append(r * cols + c)
        else:
            for c in range(cols - 1, -1, -1):
                pts.append(r * cols + c)
    return pts


def _cut_path_into_segments(
    path: list[int],
    rows: int,
    cols: int,
    num_colors: int,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
) -> list[list[int]] | None:
    """Partition a linear Hamiltonian path into num_colors valid contiguous segments."""
    n = len(path)
    if forbid_self_touch:
        pos = [0] * n
        for idx, cell in enumerate(path):
            pos[cell] = idx
        fwd_chord = [n] * n
        for i in range(n):
            u = path[i]
            r, c = divmod(u, cols)
            best = n
            if r > 0:
                j = pos[u - cols]
                if j >= i + 2 and j - i < best:
                    best = j - i
            if r + 1 < rows:
                j = pos[u + cols]
                if j >= i + 2 and j - i < best:
                    best = j - i
            if c > 0:
                j = pos[u - 1]
                if j >= i + 2 and j - i < best:
                    best = j - i
            if c + 1 < cols:
                j = pos[u + 1]
                if j >= i + 2 and j - i < best:
                    best = j - i
            fwd_chord[i] = best
        max_end = [n] * n
        lim = n
        for i in range(n - 1, -1, -1):
            lim = min(lim, i + fwd_chord[i])
            max_end[i] = lim
    else:
        max_end = [n] * n

    cur = 0
    cuts = [0]
    while cur < n:
        nxt = max_end[cur]
        if max_path_len is not None:
            nxt = min(nxt, cur + max_path_len)
        if nxt >= n:
            break
        if nxt - cur < min_path_len:
            return None
        cuts.append(nxt)
        cur = nxt
        if len(cuts) > num_colors:
            return None
    if len(cuts) > num_colors:
        return None
    last_len = n - cuts[-1]
    if last_len < min_path_len or (max_path_len is not None and last_len > max_path_len):
        return None

    lens = [(cuts[i + 1] if i + 1 < len(cuts) else n) - cuts[i] for i in range(len(cuts))]
    while len(cuts) < num_colors:
        best_i = -1
        best_l = -1
        for i, seg_len in enumerate(lens):
            if seg_len >= 2 * min_path_len and seg_len > best_l:
                best_l = seg_len
                best_i = i
        if best_i < 0:
            return None
        half = lens[best_i] // 2
        mid = cuts[best_i] + half
        cuts.insert(best_i + 1, mid)
        lens[best_i] = half
        lens.insert(best_i + 1, best_l - half)

    _rand = rng.random
    for _ in range(num_colors * 6):
        bi = 1 + int(_rand() * (num_colors - 1)) if num_colors > 1 else 0
        if bi == 0:
            continue
        prev_i = bi - 1
        if _rand() < 0.5:
            if lens[prev_i] <= min_path_len:
                continue
            if max_path_len is not None and lens[bi] >= max_path_len:
                continue
            new_cut = cuts[bi] - 1
            seg_end = cuts[bi] + lens[bi]
            if seg_end <= max_end[new_cut]:
                cuts[bi] = new_cut
                lens[prev_i] -= 1
                lens[bi] += 1
        else:
            if lens[bi] <= min_path_len:
                continue
            if max_path_len is not None and lens[prev_i] >= max_path_len:
                continue
            prev_start = cuts[bi] - lens[prev_i]
            new_cut = cuts[bi] + 1
            if new_cut <= max_end[prev_start]:
                cuts[bi] = new_cut
                lens[prev_i] += 1
                lens[bi] -= 1

    segs: list[list[int]] = []
    cur_pos = 0
    for seg_len in lens:
        segs.append(path[cur_pos : cur_pos + seg_len])
        cur_pos += seg_len
    return segs


def generate_partition_links_chain(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    rounds: int | None = None,
) -> tuple[
    tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None,
    list[WallEdge],
    int,
    bool,
]:
    """Constructively generate a full-board links-chain partition (num_colors - 1 links)."""
    if not fill_all or num_colors < 2:
        return None, [], 0, False
    total_cells = rows * cols
    if num_colors * min_path_len > total_cells:
        return None, [], 0, False
    if max_path_len is not None and num_colors * max_path_len < total_cells:
        return None, [], 0, False

    p = _canonical_hamiltonian_path(rows, cols)
    if p is None:
        return None, [], 0, False
    nbrs = build_grid_neighbors(rows, cols, None, None)
    _rand = rng.random
    n_rounds = rounds if rounds is not None else min(100, max(40, total_cells))
    best_segs: list[list[int]] | None = None
    work_steps = 0

    for _ in range(n_rounds):
        cand = p[:]
        pos = [0] * total_cells
        for idx, u in enumerate(cand):
            pos[u] = idx
        for _ in range(max(4, min(16, total_cells // 4))):
            work_steps += 1
            if _rand() < 0.5:
                u = cand[-1]
                ns = nbrs[u]
                v = ns[int(_rand() * len(ns))]
                iv = pos[v]
                if iv < total_cells - 2:
                    lo, hi = iv + 1, total_cells - 1
                    while lo < hi:
                        a, b = cand[lo], cand[hi]
                        cand[lo], cand[hi] = b, a
                        pos[a], pos[b] = hi, lo
                        lo += 1
                        hi -= 1
            else:
                u = cand[0]
                ns = nbrs[u]
                v = ns[int(_rand() * len(ns))]
                iv = pos[v]
                if iv > 1:
                    lo, hi = 0, iv - 1
                    while lo < hi:
                        a, b = cand[lo], cand[hi]
                        cand[lo], cand[hi] = b, a
                        pos[a], pos[b] = hi, lo
                        lo += 1
                        hi -= 1
        segs = _cut_path_into_segments(
            cand, rows, cols, num_colors, forbid_self_touch, min_path_len, max_path_len, rng
        )
        if segs is not None:
            p = cand
            best_segs = segs

    if best_segs is None:
        best_segs = _cut_path_into_segments(
            p, rows, cols, num_colors, forbid_self_touch, min_path_len, max_path_len, rng
        )
    if best_segs is None:
        return None, [], work_steps, False

    grid_2d = [[-1] * cols for _ in range(rows)]
    endpoints: dict[int, tuple[Coord, Coord]] = {}
    links: list[WallEdge] = []
    for c, seg in enumerate(best_segs):
        for cell in seg:
            r, col = divmod(cell, cols)
            grid_2d[r][col] = c
        endpoints[c] = (divmod(seg[0], cols), divmod(seg[-1], cols))
        if c + 1 < num_colors:
            u, v = seg[-1], best_segs[c + 1][0]
            links.append((u, v) if u < v else (v, u))
    links.sort()
    return (grid_2d, endpoints), links, work_steps, False


def generate_partition_links_single_line(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    rounds: int | None = None,
) -> tuple[
    tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None,
    list[WallEdge],
    list[WallEdge],
    int,
    bool,
]:
    """Generate a single-line links-chain with walls enclosing the two outer endpoints."""
    part, links, work_steps, capped = generate_partition_links_chain(
        rows, cols, num_colors, fill_all, forbid_self_touch, min_path_len, max_path_len, rng, rounds
    )
    if part is None:
        return None, [], [], work_steps, capped
    grid_2d, endpoints = part
    link_set = {e for e in links}
    # Determine which endpoint cells are NOT linked (the 2 outer start/end cells).
    linked_cells: set[int] = set()
    for u, v in link_set:
        linked_cells.add(u)
        linked_cells.add(v)
    outer: list[int] = []
    for (r1, c1), (r2, c2) in endpoints.values():
        for rr, cc in ((r1, c1), (r2, c2)):
            idx = rr * cols + cc
            if idx not in linked_cells:
                outer.append(idx)
    nbrs = build_grid_neighbors(rows, cols, None, None)
    walls: set[WallEdge] = set()
    for ep in outer:
        er, ec = divmod(ep, cols)
        ecolor = grid_2d[er][ec]
        # Wall off every adjacent cell except the path's own neighbor (leaving 1 exit).
        for ni in nbrs[ep]:
            nr, nc = divmod(ni, cols)
            if grid_2d[nr][nc] != ecolor:
                walls.add((ep, ni) if ep < ni else (ni, ep))
    return part, sorted(walls), links, work_steps, False


def generate_partition_links_multi_loop(
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    rng: random.Random,
    rounds: int | None = None,
) -> tuple[
    tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None,
    list[WallEdge],
    int,
    bool,
]:
    """Generate two disjoint closed-cycle links loops tiling the board."""
    if not fill_all or num_colors < 4 or rows < 4 or cols < 4:
        return None, [], 0, False
    # Try splitting horizontally or vertically into two even-area sub-rectangles.
    splits: list[tuple[bool, int]] = []
    for r_cut in range(2, rows - 1):
        if (r_cut * cols) % 2 == 0 and ((rows - r_cut) * cols) % 2 == 0:
            splits.append((False, r_cut))
    for c_cut in range(2, cols - 1):
        if (rows * c_cut) % 2 == 0 and (rows * (cols - c_cut)) % 2 == 0:
            splits.append((True, c_cut))
    if not splits:
        return None, [], 0, False
    rng.shuffle(splits)
    for is_vert, cut in splits:
        if is_vert:
            r1, c1, r2, c2 = rows, cut, rows, cols - cut
            off2 = (0, cut)
        else:
            r1, c1, r2, c2 = cut, cols, rows - cut, cols
            off2 = (cut, 0)
        area1, area2 = r1 * c1, r2 * c2
        k1 = max(2, min(num_colors - 2, round(num_colors * area1 / (area1 + area2))))
        k2 = num_colors - k1
        if k1 * min_path_len > area1 or k2 * min_path_len > area2:
            continue
        p1, l1, w1, _ = generate_partition_links_loop(
            r1, c1, k1, True, forbid_self_touch, min_path_len, max_path_len, rng, rounds
        )
        if p1 is None:
            continue
        p2, l2, w2, _ = generate_partition_links_loop(
            r2, c2, k2, True, forbid_self_touch, min_path_len, max_path_len, rng, rounds
        )
        if p2 is None:
            continue
        grid_2d = [[-1] * cols for _ in range(rows)]
        endpoints: dict[int, tuple[Coord, Coord]] = {}
        links: list[WallEdge] = []
        g1, ep1 = p1
        g2, ep2 = p2
        for r in range(r1):
            for c in range(c1):
                grid_2d[r][c] = g1[r][c]
        for c, (a, b) in ep1.items():
            endpoints[c] = (a, b)
        for u, v in l1:
            ur, uc = divmod(u, c1)
            vr, vc = divmod(v, c1)
            uu, vv = ur * cols + uc, vr * cols + vc
            links.append((uu, vv) if uu < vv else (vv, uu))
        dr, dc = off2
        for r in range(r2):
            for c in range(c2):
                grid_2d[r + dr][c + dc] = g2[r][c] + k1
        for c, ((ar, ac), (br, bc)) in ep2.items():
            endpoints[c + k1] = ((ar + dr, ac + dc), (br + dr, bc + dc))
        for u, v in l2:
            ur, uc = divmod(u, c2)
            vr, vc = divmod(v, c2)
            uu, vv = (ur + dr) * cols + (uc + dc), (vr + dr) * cols + (vc + dc)
            links.append((uu, vv) if uu < vv else (vv, uu))
        links.sort()
        return (grid_2d, endpoints), links, w1 + w2, False
    return None, [], 0, False


def generate_partition_bridges(
    rows: int,
    cols: int,
    num_colors: int,
    num_bridges: int | None,
    fill_all: bool,
    forbid_self_touch: bool,
    rng: random.Random,
    scramble_steps: int | None = None,
) -> tuple[
    dict[int, tuple[Coord, Coord]] | None,
    list[int],
    tuple[list[list[int]], dict[str, list[int]]] | None,
]:
    """Constructively generate a full-board partition with perpendicular bridge crossings.

    Places non-overlapping 5-cell '+' crossings on the expanded two-layer graph
    (each bridge cell split into horizontal and vertical virtual nodes), then fills
    the remaining cells via randomized endpoint-steal rewiring.
    """
    if not fill_all or rows < 5 or cols < 5 or num_colors < 3:
        return None, [], None
    target_bridges = num_bridges if (num_bridges is not None and num_bridges > 0) else 1
    if num_colors <= 2 * target_bridges:
        return None, [], None

    total = rows * cols
    all_inner = [(r, c) for r in range(1, rows - 1) for c in range(1, cols - 1)]
    _rand = rng.random
    max_iters = scramble_steps if scramble_steps is not None else total * 450

    for _attempt in range(12):
        rng.shuffle(all_inner)
        chosen: list[tuple[int, int]] = []
        used_cross: set[tuple[int, int]] = set()
        for r, c in all_inner:
            if len(chosen) >= target_bridges:
                break
            cross = {(r, c), (r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)}
            if cross & used_cross:
                continue
            chosen.append((r, c))
            used_cross |= cross
        if len(chosen) < target_bridges:
            return None, [], None

        bridges = sorted(r * cols + c for r, c in chosen)
        b_set = set(bridges)

        # Build expanded node graph: regular cell -> 1 node, bridge -> (h_node, v_node).
        h_node: dict[int, int] = {}
        v_node: dict[int, int] = {}
        cell_node: dict[int, int] = {}
        n_nodes = 0
        for i in range(total):
            if i in b_set:
                h_node[i] = n_nodes
                n_nodes += 1
                v_node[i] = n_nodes
                n_nodes += 1
            else:
                cell_node[i] = n_nodes
                n_nodes += 1

        nbrs: list[list[int]] = [[] for _ in range(n_nodes)]
        for r in range(rows):
            for c in range(cols):
                u = r * cols + c
                if c + 1 < cols:
                    v = u + 1
                    un = h_node[u] if u in b_set else cell_node[u]
                    vn = h_node[v] if v in b_set else cell_node[v]
                    nbrs[un].append(vn)
                    nbrs[vn].append(un)
                if r + 1 < rows:
                    v = u + cols
                    un = v_node[u] if u in b_set else cell_node[u]
                    vn = v_node[v] if v in b_set else cell_node[v]
                    nbrs[un].append(vn)
                    nbrs[vn].append(un)

        bridge_nodes = set(h_node.values()) | set(v_node.values())
        node_partner: dict[int, int] = {}
        for bi in b_set:
            node_partner[h_node[bi]] = v_node[bi]
            node_partner[v_node[bi]] = h_node[bi]

        paths: list[deque[int]] = []
        grid = [-1] * n_nodes
        for br, bc in chosen:
            bi = br * cols + bc
            ch = len(paths)
            p_h = [cell_node[bi - 1], h_node[bi], cell_node[bi + 1]]
            paths.append(deque(p_h))
            for u in p_h:
                grid[u] = ch
            cv = len(paths)
            p_v = [cell_node[bi - cols], v_node[bi], cell_node[bi + cols]]
            paths.append(deque(p_v))
            for u in p_v:
                grid[u] = cv

        rem_nodes = [i for i in range(n_nodes) if grid[i] == -1]
        rem_k = num_colors - len(paths)
        if rem_k <= 0 or len(rem_nodes) < rem_k * 3:
            return None, [], None
        for s in rng.sample(rem_nodes, rem_k):
            ci = len(paths)
            paths.append(deque([s]))
            grid[s] = ci
        un_set = {i for i in rem_nodes if grid[i] == -1}

        for _ in range(max_iters):
            if not un_set:
                break
            ci = int(_rand() * num_colors)
            p = paths[ci]
            at_head = _rand() < 0.5
            e = p[-1] if at_head else p[0]
            if e in bridge_nodes:
                continue
            ns = nbrs[e]
            absorbed = False
            start_i = int(_rand() * len(ns))
            for off in range(len(ns)):
                ni = ns[(start_i + off) % len(ns)]
                if ni in un_set and ni not in bridge_nodes:
                    if forbid_self_touch:
                        if ni in node_partner and grid[node_partner[ni]] == ci:
                            continue
                        if any(grid[nn] == ci and nn != e for nn in nbrs[ni]):
                            continue
                    grid[ni] = ci
                    if at_head:
                        p.append(ni)
                    else:
                        p.appendleft(ni)
                    un_set.remove(ni)
                    absorbed = True
                    break
            if absorbed:
                continue
            for off in range(len(ns)):
                ni = ns[(start_i + off) % len(ns)]
                if ni in bridge_nodes:
                    continue
                o = grid[ni]
                if o < 0 or o == ci or len(paths[o]) <= 3:
                    continue
                op = paths[o]
                if ni == op[-1]:
                    oh = True
                elif ni == op[0]:
                    oh = False
                else:
                    continue
                if (op[-2] if oh else op[1]) in bridge_nodes:
                    continue
                if forbid_self_touch:
                    if ni in node_partner and grid[node_partner[ni]] == ci:
                        continue
                    if any(grid[nn] == ci and nn != e for nn in nbrs[ni]):
                        continue
                if oh:
                    op.pop()
                else:
                    op.popleft()
                grid[ni] = ci
                if at_head:
                    p.append(ni)
                else:
                    p.appendleft(ni)
                break

        if un_set or any(len(p) < 3 for p in paths):
            continue

        node_to_cell: dict[int, int] = {nid: ci for ci, nid in cell_node.items()}
        for bi in b_set:
            node_to_cell[h_node[bi]] = bi
            node_to_cell[v_node[bi]] = bi
        endpoints: dict[int, tuple[Coord, Coord]] = {
            c: (divmod(node_to_cell[p[0]], cols), divmod(node_to_cell[p[-1]], cols))
            for c, p in enumerate(paths)
        }
        sol_2d = [[-1] * cols for _ in range(rows)]
        bridge_colors: dict[str, list[int]] = {}
        for i in range(total):
            r, c = divmod(i, cols)
            if i in b_set:
                hc = grid[h_node[i]]
                vc = grid[v_node[i]]
                sol_2d[r][c] = hc
                bridge_colors[f"{r},{c}"] = [hc, vc]
            else:
                sol_2d[r][c] = grid[cell_node[i]]
        return endpoints, bridges, (sol_2d, bridge_colors)

    return None, [], None


def _roll_partition_worker(
    roll: int,
    roll_seed: int,
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    min_path_len: int,
    max_path_len: int | None,
    max_gen_nodes: int = 100000,
    wall_mode: str = "none",
    wall_count: int | None = None,
    warp_mode: str = "none",
    warp_count: int | None = None,
    link_mode: str = "none",
    link_count: int | None = None,
    seed_paths: list[list[int]] | None = None,
) -> dict:
    rng = random.Random(roll_seed)
    warps = generate_warps(rows, cols, warp_mode, warp_count, rng)
    warp_set = set(warps) if warps else None
    part = None
    walls: list[WallEdge] = []
    wall_set: set[WallEdge] | None = None
    links_preset: list[WallEdge] | None = None
    gen_nodes = 0
    gen_capped = False

    lm = str(link_mode).lower()
    if lm == "loop" and fill_all and link_count is None and wall_mode == "none" and warp_mode == "none":
        if (rows * cols) % 2 == 1:
            return {"roll": roll, "ok": False, "gen_nodes": 0, "gen_capped": False}
        part, links_loop, gen_nodes, gen_capped = generate_partition_links_loop(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
        )
        if part is not None:
            links_preset = links_loop
    elif lm == "chain" and fill_all and link_count is None and wall_mode == "none" and warp_mode == "none":
        part, links_chain, gen_nodes, gen_capped = generate_partition_links_chain(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
        )
        if part is not None:
            links_preset = links_chain
    elif lm == "single_line" and fill_all and link_count is None and warp_mode == "none":
        part, sl_walls, sl_links, gen_nodes, gen_capped = generate_partition_links_single_line(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
        )
        if part is not None:
            walls = sl_walls
            wall_set = set(walls) if walls else None
            links_preset = sl_links
    elif lm == "multi_loop" and fill_all and link_count is None and wall_mode == "none" and warp_mode == "none":
        part, ml_links, gen_nodes, gen_capped = generate_partition_links_multi_loop(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
        )
        if part is not None:
            links_preset = ml_links

    if part is None and seed_paths is not None:
        part, gen_nodes, gen_capped = generate_partition_rewire(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            max_iters=max(25000, rows * cols * 400),
            restarts=1,
            seed_paths=seed_paths,
        )

    # On larger boards (or unwalled boards), run fast rem=0 scramble first
    # (with warp-aware neighbors) and place walls post-hoc between distinct colors.
    use_scramble = fill_all and num_colors >= min(rows, cols) and rows * cols >= 36
    if part is None and use_scramble and (wall_mode == "none" or rows * cols >= 64):
        part, gen_nodes, gen_capped = generate_partition_rem0_scramble(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            warps=warp_set,
        )
        if part is not None and wall_mode != "none":
            walls = generate_walls_for_solution(rows, cols, wall_mode, wall_count, part[0], rng)
            wall_set = set(walls) if walls else None

    if part is None:
        walls = generate_walls(rows, cols, wall_mode, wall_count, fill_all, rng)
        wall_set = set(walls) if walls else None
        rewire_iters = max(25000, rows * cols * 400)
        part, gen_nodes, gen_capped = generate_partition_rewire(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            max_iters=rewire_iters,
            walls=wall_set,
            warps=warp_set,
        )
    if part is None and rows * cols <= 49:
        fb_part, fb_nodes, fb_capped = generate_partition(
            rows=rows,
            cols=cols,
            num_colors=num_colors,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            min_path_len=min_path_len,
            max_path_len=max_path_len,
            rng=rng,
            max_nodes=max_gen_nodes,
            walls=wall_set,
            warps=warp_set,
        )
        if fb_part is not None:
            part = fb_part
            gen_nodes = fb_nodes
            gen_capped = False
        else:
            gen_capped = fb_capped
    if part is None:
        return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": gen_capped}
    sol_grid, endpoints = part
    if warps and str(warp_mode).lower() == "progressive":
        uses_warp = any(
            sol_grid[u // cols][u % cols] >= 0
            and sol_grid[u // cols][u % cols] == sol_grid[v // cols][v % cols]
            for u, v in warps
        )
        if not uses_warp:
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
    links: list[WallEdge] = []
    if links_preset is not None:
        links = links_preset
    elif lm != "none":
        nbrs_eff = build_grid_neighbors(rows, cols, wall_set, warp_set)
        links = extract_links(rows, cols, endpoints, link_mode, link_count, nbrs_eff, rng)
        if not links:
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
        if lm == "chain" and link_count is None and len(links) < len(endpoints) - 1:
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
        if lm == "loop" and len(links) != len(endpoints):
            return {"roll": roll, "ok": False, "gen_nodes": gen_nodes, "gen_capped": False}
    sig = canonical_endpoint_signature(
        rows, cols, endpoints, as_blob=True, walls=walls, warps=warps, links=links
    )
    puzzle_sig = canonical_grid_puzzle_sig(
        rows, cols, endpoints, walls=walls, warps=warps, links=links
    )
    return {
        "roll": roll,
        "ok": True,
        "gen_nodes": gen_nodes,
        "gen_capped": gen_capped,
        "sol": sol_grid,
        "endpoints": endpoints,
        "walls": walls,
        "warps": warps,
        "links": links,
        "sig": sig,
        "puzzle_sig": puzzle_sig,
    }


def _solve_worker(
    roll: int,
    sig: bytes,
    endpoints: dict[int, tuple[Coord, Coord]],
    gen_nodes: int,
    rows: int,
    cols: int,
    fill_all: bool,
    forbid_self_touch: bool,
    max_solutions: int,
    max_solver_nodes: int,
    flood_prune: bool = True,
    solver_backend: str = "auto",
    walls: list[WallEdge] | None = None,
    warps: list[WallEdge] | None = None,
    links: list[WallEdge] | None = None,
    strict_unique: bool = True,
) -> dict:
    use_cpsat = solver_backend == "cpsat"
    use_sat = solver_backend == "sat" or (
        solver_backend == "auto"
        and sat_available()
        and (rows * cols >= 49 or (not fill_all and rows * cols >= 36))
    )
    if use_cpsat:
        sols, solve_nodes, solve_capped = solve_puzzle_cpsat(
            rows=rows,
            cols=cols,
            endpoints=endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            max_nodes=max_solver_nodes,
            walls=walls,
            warps=warps,
        )
    elif use_sat:
        sols, solve_nodes, solve_capped = solve_puzzle_sat(
            rows=rows,
            cols=cols,
            endpoints=endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            max_nodes=max_solver_nodes,
            walls=walls,
            warps=warps,
        )
    else:
        sols, solve_nodes, solve_capped = solve_puzzle(
            rows=rows,
            cols=cols,
            endpoints=endpoints,
            fill_all=fill_all,
            forbid_self_touch=forbid_self_touch,
            max_solutions=max_solutions,
            max_nodes=max_solver_nodes,
            flood_prune=flood_prune,
            walls=walls,
            warps=warps,
        )
    puzzle_grid = endpoints_to_grid(rows, cols, endpoints)
    verified_sols = []
    for sol in sols:
        ok, _ = verify_solution_paths(
            sol, puzzle_grid, rows, cols, fill_all, forbid_self_touch, walls=walls, warps=warps, links=links
        )
        if ok:
            verified_sols.append(sol)

    strict_count = len(verified_sols) if forbid_self_touch else -1
    strict_capped_flag = bool(solve_capped) if forbid_self_touch else False
    loose_count = -1 if forbid_self_touch else len(verified_sols)
    loose_capped_flag = False if forbid_self_touch else bool(solve_capped)

    if strict_unique and forbid_self_touch and len(verified_sols) == 1 and not solve_capped:
        loose_max = max(2, max_solutions)
        if use_cpsat:
            loose_sols, loose_nodes, loose_capped = solve_puzzle_cpsat(
                rows=rows,
                cols=cols,
                endpoints=endpoints,
                fill_all=fill_all,
                forbid_self_touch=False,
                max_solutions=loose_max,
                max_nodes=max_solver_nodes,
                walls=walls,
                warps=warps,
            )
        elif use_sat:
            loose_sols, loose_nodes, loose_capped = solve_puzzle_sat(
                rows=rows,
                cols=cols,
                endpoints=endpoints,
                fill_all=fill_all,
                forbid_self_touch=False,
                max_solutions=loose_max,
                max_nodes=max_solver_nodes,
                walls=walls,
                warps=warps,
            )
        else:
            loose_sols, loose_nodes, loose_capped = solve_puzzle(
                rows=rows,
                cols=cols,
                endpoints=endpoints,
                fill_all=fill_all,
                forbid_self_touch=False,
                max_solutions=loose_max,
                max_nodes=max_solver_nodes,
                flood_prune=flood_prune,
                walls=walls,
                warps=warps,
            )
        solve_nodes += loose_nodes
        loose_capped_flag = bool(loose_capped)
        verified_loose = [
            ls
            for ls in loose_sols
            if verify_solution_paths(
                ls, puzzle_grid, rows, cols, fill_all, False, walls=walls, warps=warps, links=links
            )[0]
        ]
        loose_count = len(verified_loose)
        if loose_capped:
            solve_capped = True
        elif len(verified_loose) > 1:
            for ls in verified_loose:
                if ls != verified_sols[0]:
                    verified_sols.append(ls)
                    break
    return {
        "roll": roll,
        "sig": sig,
        "endpoints": endpoints,
        "walls": walls or [],
        "warps": warps or [],
        "links": links or [],
        "gen_nodes": gen_nodes,
        "sols": verified_sols,
        "solve_nodes": solve_nodes,
        "solve_capped": solve_capped,
        "solutions_strict": strict_count,
        "solutions_loose": loose_count,
        "strict_capped": strict_capped_flag,
        "loose_capped": loose_capped_flag,
    }


def generate_partition_shape(
    rows: int,
    cols: int,
    num_colors: int,
    blocked: object,
    fill_all: bool,
    forbid_self_touch: bool,
    rng: random.Random,
    min_path_len: int = 3,
    max_path_len: int | None = None,
    walls: object = None,
    warps: object = None,
    max_nodes: int = 200000,
) -> tuple[tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None, int, bool]:
    """Generate a random Flow partition over non-blocked shape cells."""
    from openflow.geometry import normalize_blocked, normalize_walls, normalize_warps

    blocked_set = set(normalize_blocked(blocked, rows, cols)) if blocked else set()
    wall_set = set(normalize_walls(walls, rows, cols)) if walls else set()
    warp_set = set(normalize_warps(warps, rows, cols)) if warps else set()
    nbrs = build_grid_neighbors(rows, cols, wall_set, warp_set, blocked_set)
    active_cells = [u for u in range(rows * cols) if u not in blocked_set]
    n_active = len(active_cells)
    if num_colors < 1 or n_active < num_colors * min_path_len:
        return None, 0, False

    grid = [-1] * (rows * cols)
    for bi in blocked_set:
        grid[bi] = -2
    paths: list[list[int]] = []
    nodes = 0
    capped = False

    def touches_same_color(u: int, c: int, prev: int) -> bool:
        if not forbid_self_touch:
            return False
        for v in nbrs[u]:
            if v != prev and grid[v] == c:
                return True
        return False

    def pick_start() -> int:
        # Prefer constrained (lowest empty-neighbor degree) active cell to avoid orphans.
        best_u = -1
        best_deg = 9
        cands: list[int] = []
        for u in active_cells:
            if grid[u] != -1:
                continue
            deg = sum(1 for v in nbrs[u] if grid[v] == -1)
            if deg < best_deg:
                best_deg = deg
                cands = [u]
                best_u = u
            elif deg == best_deg:
                cands.append(u)
        if best_u < 0:
            return -1
        return cands[int(rng.random() * len(cands))]

    def extend_path(c: int, path: list[int], remaining: int) -> bool:
        nonlocal nodes, capped
        if capped:
            return False
        nodes += 1
        if nodes > max_nodes:
            capped = True
            return False
        cur_len = len(path)
        colors_left = num_colors - 1 - c
        min_rem_needed = colors_left * min_path_len

        if colors_left == 0:
            if not fill_all or remaining == 0:
                if cur_len >= min_path_len and (max_path_len is None or cur_len <= max_path_len):
                    paths.append(path[:])
                    return True
                return False
        else:
            if cur_len >= min_path_len and remaining >= min_rem_needed:
                # Allow stopping this path early if remaining cells can hold remaining colors.
                avg_left = remaining / colors_left
                if avg_left <= (max_path_len or n_active) and (
                    cur_len >= max(min_path_len, (n_active // num_colors) - 1)
                    or (max_path_len is not None and cur_len >= max_path_len)
                    or rng.random() < 0.35
                ):
                    paths.append(path[:])
                    if build_color(c + 1, remaining):
                        return True
                    paths.pop()

        if max_path_len is not None and cur_len >= max_path_len:
            return False
        if remaining <= min_rem_needed:
            return False

        u = path[-1]
        choices = [
            v for v in nbrs[u] if grid[v] == -1 and not touches_same_color(v, c, u)
        ]
        if not choices:
            return False
        rng.shuffle(choices)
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
            return (not fill_all) or (remaining == 0)
        start = pick_start()
        if start < 0:
            return False
        grid[start] = c
        ok = extend_path(c, [start], remaining - 1)
        if not ok:
            grid[start] = -1
        return ok

    if not build_color(0, n_active):
        return None, nodes, capped

    sol = [[-1] * cols for _ in range(rows)]
    eps: dict[int, tuple[Coord, Coord]] = {}
    for c, p in enumerate(paths):
        for u in p:
            r, col = divmod(u, cols)
            sol[r][col] = c
        eps[c] = (divmod(p[0], cols), divmod(p[-1], cols))
    return (sol, eps), nodes, capped
