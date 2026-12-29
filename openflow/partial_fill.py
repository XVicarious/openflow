"""Partial-fill (`fill_all=False`) strictly unique Flow puzzle generator and pack builder.

Runtime is pure Python stdlib; optional `python-sat` is invoked via
`solve_puzzle_sat(..., fill_all=False)` for CEGAR corridor-wall refinement and
strict uniqueness verification.
"""

from __future__ import annotations

import gzip
import random
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    canonical_corpus_dedupe_key,
    canonical_grid_puzzle_sig,
    grid_board_key,
)
from openflow.generators import (
    generate_partition,
    generate_partition_rem0_scramble,
    generate_partition_rewire,
)
from openflow.geometry import (
    Coord,
    WallEdge,
    blocked_to_json,
    canonical_board_key,
    endpoints_to_grid,
    verify_solution_paths,
    walls_to_json,
)
from openflow.pack import compute_fun_score, encode_pack_v2
from openflow.solvers import solve_puzzle_sat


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


def _generate_base_full_partition(
    rows: int,
    cols: int,
    total_colors: int,
    min_path_len: int,
    rng: random.Random,
) -> tuple[list[list[int]], dict[int, tuple[Coord, Coord]]] | None:
    """Generate a self-touch-free full partition of `total_colors` paths on `rows x cols`."""
    total = rows * cols
    if total_colors >= min(rows, cols):
        part, _, _ = generate_partition_rem0_scramble(
            rows, cols, total_colors, True, True, min_path_len, None, rng, steps=total * 40
        )
        if part is not None:
            return part
    part, _, _ = generate_partition_rewire(
        rows, cols, total_colors, True, True, min_path_len, None, rng, max_iters=total * 200, restarts=6
    )
    if part is not None:
        return part
    part, _, _ = generate_partition(
        rows, cols, total_colors, True, True, min_path_len, None, rng, max_nodes=40000
    )
    return part


def _select_dropped_colors(
    color_cells: dict[int, list[int]],
    total_cells: int,
    extra: int,
    min_occupancy: float,
    max_occupancy: float,
    min_dropped_cells: int,
    rng: random.Random,
) -> set[int] | None:
    """Pick `extra` colors whose removal yields cell occupancy within `[min_occupancy, max_occupancy]`."""
    cands = list(color_cells.keys())
    rng.shuffle(cands)
    if extra == 1:
        for dc in cands:
            dropped_cnt = len(color_cells[dc])
            occ = (total_cells - dropped_cnt) / total_cells
            if min_occupancy <= occ <= max_occupancy and dropped_cnt >= min_dropped_cells:
                return {dc}
        return None
    if extra == 2:
        for i in range(len(cands)):
            ci = cands[i]
            li = len(color_cells[ci])
            for j in range(i + 1, len(cands)):
                cj = cands[j]
                dropped_cnt = li + len(color_cells[cj])
                occ = (total_cells - dropped_cnt) / total_cells
                if min_occupancy <= occ <= max_occupancy and dropped_cnt >= min_dropped_cells:
                    return {ci, cj}
        return None
    return None


def generate_partition_partial_unique(
    rows: int,
    cols: int,
    num_colors: int,
    rng: random.Random,
    *,
    min_occupancy: float = 0.72,
    max_occupancy: float = 0.85,
    min_path_len: int = 3,
    void_count: int | None = None,
    max_walls: int | None = None,
    strict_unique: bool = True,
    max_attempts: int = 100,
    min_empty_cells: int = 2,
    solver_name: str = "cadical195",
    cache: CacheSession | None = None,
) -> dict[str, Any] | None:
    """Generate a strictly unique partial-fill (`fill_all=False`) puzzle.

    Targets ~72-85% cell occupancy by carving empty pockets + void pillars out of
    a full self-touch-free partition and placing minimal CEGAR corridor walls so
    `solve_puzzle_sat(..., fill_all=False, max_solutions=2)` has strictly 1
    solution (and when `strict_unique=True`, also verifies strictly 1 solution
    under `forbid_self_touch=False`).
    """
    total = rows * cols
    if rows < 4 or cols < 4 or num_colors < 2:
        return None
    if num_colors * min_path_len > int(total * max_occupancy):
        return None

    for _attempt in range(max_attempts):
        n_voids = (
            void_count
            if void_count is not None
            else (rng.randint(1, 2) if total <= 40 else rng.randint(2, 4))
        )
        n_voids = max(0, min(n_voids, total - num_colors * min_path_len - min_empty_cells))
        extra = 1 if total <= 40 else rng.choice((1, 2))
        total_c = num_colors + extra
        if total_c * min_path_len > total:
            extra = 1
            total_c = num_colors + 1
            if total_c * min_path_len > total:
                return None

        part = _generate_base_full_partition(rows, cols, total_c, min_path_len, rng)
        if part is None:
            continue
        full_grid, full_eps = part

        color_cells: dict[int, list[int]] = {c: [] for c in range(total_c)}
        for r in range(rows):
            for c_idx in range(cols):
                color_cells[full_grid[r][c_idx]].append(r * cols + c_idx)

        dropped = _select_dropped_colors(
            color_cells,
            total,
            extra,
            min_occupancy,
            max_occupancy,
            n_voids + min_empty_cells,
            rng,
        )
        if dropped is None:
            continue

        dropped_cells = [u for dc in dropped for u in color_cells[dc]]
        interior_d = [
            u
            for u in dropped_cells
            if 0 < (u // cols) < rows - 1 and 0 < (u % cols) < cols - 1
        ]
        rng.shuffle(interior_d)
        rng.shuffle(dropped_cells)
        blocked: list[int] = []
        for u in interior_d + dropped_cells:
            if u not in blocked and len(blocked) < n_voids:
                blocked.append(u)
        blocked_set = set(blocked)

        kept_colors = [c for c in range(total_c) if c not in dropped]
        cmap = {old: new for new, old in enumerate(kept_colors)}
        sol: list[list[int]] = [[-1] * cols for _ in range(rows)]
        for r in range(rows):
            for c_idx in range(cols):
                v = full_grid[r][c_idx]
                if v in cmap:
                    sol[r][c_idx] = cmap[v]
        endpoints: dict[int, tuple[Coord, Coord]] = {
            cmap[old]: full_eps[old] for old in kept_colors
        }

        # CEGAR corridor-wall addition against the most permissive target rule.
        check_no_touch = not strict_unique
        walls: set[WallEdge] = set()
        unique_ok = False
        max_cegar_iters = min(40, total)
        for _it in range(max_cegar_iters):
            sols, _nodes, hit = solve_puzzle_sat(
                rows,
                cols,
                endpoints,
                fill_all=False,
                forbid_self_touch=check_no_touch,
                max_solutions=2,
                solver_name=solver_name,
                walls=walls,
                blocked=blocked_set,
            )
            if hit or not sols:
                break
            if len(sols) == 1:
                if sols[0] == sol:
                    unique_ok = True
                break
            alt = sols[0] if sols[0] != sol else sols[1]
            sep_empty: list[WallEdge] = []
            sep_other: list[WallEdge] = []
            for r in range(rows):
                for c_idx in range(cols):
                    u = r * cols + c_idx
                    if u in blocked_set:
                        continue
                    au = alt[r][c_idx]
                    if au < 0:
                        continue
                    for dr, dc in ((0, 1), (1, 0)):
                        nr, nc = r + dr, c_idx + dc
                        if nr < rows and nc < cols:
                            v = nr * cols + nc
                            if v in blocked_set or (u, v) in walls:
                                continue
                            if alt[nr][nc] == au and sol[r][c_idx] != sol[nr][nc]:
                                if sol[r][c_idx] == -1 or sol[nr][nc] == -1:
                                    sep_empty.append((u, v))
                                else:
                                    sep_other.append((u, v))
            pool = sep_empty if sep_empty else sep_other
            if not pool:
                break
            walls.add(rng.choice(pool))

        if not unique_ok:
            continue

        # Minimal wall pruning pass: keep only walls strictly required for uniqueness.
        wall_list = list(walls)
        rng.shuffle(wall_list)
        for w in wall_list:
            walls.remove(w)
            sols, _, hit = solve_puzzle_sat(
                rows,
                cols,
                endpoints,
                fill_all=False,
                forbid_self_touch=check_no_touch,
                max_solutions=2,
                solver_name=solver_name,
                walls=walls,
                blocked=blocked_set,
            )
            if hit or len(sols) != 1 or sols[0] != sol:
                walls.add(w)

        if max_walls is not None and len(walls) > max_walls:
            continue

        # Final explicit verification under both forbid_self_touch=True and (if strict) False.
        bkey = grid_board_key(rows, cols, fill_all=False, mode="standard") if cache is not None else b""
        psig = (
            canonical_grid_puzzle_sig(rows, cols, endpoints, walls=walls, blocked=blocked_set)
            if cache is not None
            else b""
        )
        solve_nodes = 0
        need_solve = True
        if cache is not None:
            verdict, _, _ = cache.evaluate_solve(
                bkey,
                psig,
                uniqueness="unique",
                forbid_self_touch=True,
                strict_unique=strict_unique,
            )
            if verdict == "skip":
                continue
            if verdict == "eligible":
                need_solve = False

        if need_solve:
            sols_t, nodes_t, hit_t = solve_puzzle_sat(
                rows,
                cols,
                endpoints,
                fill_all=False,
                forbid_self_touch=True,
                max_solutions=2,
                solver_name=solver_name,
                walls=walls,
                blocked=blocked_set,
            )
            s_loose = -1
            c_loose = False
            if not hit_t and len(sols_t) == 1 and strict_unique:
                sols_f, nodes_f, hit_f = solve_puzzle_sat(
                    rows,
                    cols,
                    endpoints,
                    fill_all=False,
                    forbid_self_touch=False,
                    max_solutions=2,
                    solver_name=solver_name,
                    walls=walls,
                    blocked=blocked_set,
                )
                s_loose = len(sols_f)
                c_loose = bool(hit_f)
                solve_nodes = max(nodes_t, nodes_f)
            else:
                solve_nodes = nodes_t
            if cache is not None:
                cache.record_solve(
                    bkey,
                    psig,
                    solutions_strict=len(sols_t),
                    solutions_loose=s_loose,
                    strict_capped=bool(hit_t),
                    loose_capped=c_loose,
                    max_nodes=solve_nodes,
                )
            if hit_t or len(sols_t) != 1 or sols_t[0] != sol:
                continue
            if strict_unique and (c_loose or s_loose != 1):
                continue

        puzzle = endpoints_to_grid(rows, cols, endpoints)
        ok, _ = verify_solution_paths(
            sol,
            puzzle,
            rows,
            cols,
            fill_all=False,
            forbid_self_touch=True,
            walls=walls,
            blocked=blocked_set,
        )
        if not ok:
            continue

        colored = sum(1 for row in sol for v in row if v >= 0)
        occ = colored / total
        empty_unblocked = total - len(blocked_set) - colored
        if not (min_occupancy <= occ <= max_occupancy) or empty_unblocked < min_empty_cells:
            continue

        lvl: dict[str, Any] = {
            "rows": rows,
            "cols": cols,
            "num_colors": num_colors,
            "fill_all": False,
            "forbid_self_touch": True,
            "puzzle": puzzle,
            "solutions": [sol],
            "endpoints": {
                str(c): [[r1, c1], [r2, c2]]
                for c, ((r1, c1), (r2, c2)) in sorted(endpoints.items())
            },
            "walls": walls_to_json(walls, cols),
            "blocked": blocked_to_json(blocked_set, rows, cols),
            "occupancy": round(occ, 4),
            "empty_cells": empty_unblocked,
        }
        fun = compute_fun_score(lvl)
        lvl["metrics"] = {
            "total_turns": _count_grid_turns(sol),
            "solver_nodes": solve_nodes,
            "fun_score": fun,
        }
        return lvl

    return None


def _partial_dedupe_key(lvl: dict[str, Any]) -> str:
    rows = int(lvl["rows"])
    cols = int(lvl["cols"])
    puz = [row[:] for row in lvl["puzzle"]]
    for br, bc in lvl.get("blocked") or []:
        puz[int(br)][int(bc)] = -2
    walls = [
        (int(a[0]) * cols + int(a[1]), int(b[0]) * cols + int(b[1]))
        for a, b in (lvl.get("walls") or [])
    ]
    walls = [(min(u, v), max(u, v)) for u, v in walls]
    return canonical_board_key(puz, rows, cols, walls=walls)


def build_partial_pack(
    rows: int,
    cols: int,
    count: int = 15,
    *,
    title: str,
    color_counts: tuple[int, ...] | None = None,
    max_walls: int | None = None,
    seed: int = 20250601,
    cache: CacheSession | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Generate a curated FLPK v2 `fill_all=False` pack of strictly unique partial-fill levels."""
    rng = random.Random(seed)
    if color_counts is None:
        color_counts = (5,) if rows <= 6 else (6, 7, 8)
    if max_walls is None:
        max_walls = 9 if rows <= 6 else 14

    seen: set[str] = set()
    pool_target = max(count + 8, int(count * 1.5))
    candidates: list[dict[str, Any]] = []
    owns_cache = cache is None
    session = (
        cache
        if cache is not None
        else CacheSession(pack_id=f"partial-{rows}x{cols}", replace_pack=True)
    )
    try:
        attempts = 0
        while len(candidates) < pool_target and attempts < pool_target * 15:
            attempts += 1
            nc = color_counts[attempts % len(color_counts)]
            lvl = generate_partition_partial_unique(
                rows,
                cols,
                nc,
                rng,
                min_occupancy=0.72,
                max_occupancy=0.85,
                max_walls=max_walls,
                strict_unique=True,
                cache=session,
            )
            if lvl is None:
                continue
            key = _partial_dedupe_key(lvl)
            ckey = canonical_corpus_dedupe_key(lvl)
            if key in seen or session.has_emitted(ckey):
                continue
            seen.add(key)
            candidates.append(lvl)

        if len(candidates) < count:
            raise RuntimeError(
                f"Only generated {len(candidates)}/{count} unique partial {rows}x{cols} levels"
            )

        candidates.sort(key=lambda d: float(d["metrics"]["fun_score"]), reverse=True)
        selected = candidates[:count]
        selected.sort(key=lambda d: float(d["metrics"]["fun_score"]))
        for item in selected:
            session.record_emitted(canonical_corpus_dedupe_key(item))
        if owns_cache and session.db is not None:
            session.flush()
            session.db.replace_pack_corpus(session.pack_id, session._session_emitted)
    finally:
        if owns_cache:
            session.close()

    raw = encode_pack_v2(
        selected,
        title=title,
        fill_all=False,
        forbid_self_touch=True,
        category="partial",
        tags=["partial", "fill-optional", f"{rows}x{cols}"],
    )
    return raw, selected


def write_partial_packs(packs_dir: Path) -> dict[str, int]:
    """Generate and write `partial-6x6.flp.gz` and `partial-8x8.flp.gz` to `packs_dir`."""
    packs_dir.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}

    raw_6, lvls_6 = build_partial_pack(
        6,
        6,
        count=15,
        title="Partial Fill 6x6",
        color_counts=(4, 5, 5),
        max_walls=8,
        seed=20250601,
    )
    with gzip.open(packs_dir / "partial-6x6.flp.gz", "wb", compresslevel=9) as f:
        f.write(raw_6)
    counts["partial-6x6.flp.gz"] = len(lvls_6)

    raw_8, lvls_8 = build_partial_pack(
        8,
        8,
        count=15,
        title="Partial Fill 8x8",
        color_counts=(6, 7, 8),
        max_walls=12,
        seed=20250602,
    )
    with gzip.open(packs_dir / "partial-8x8.flp.gz", "wb", compresslevel=9) as f:
        f.write(raw_8)
    counts["partial-8x8.flp.gz"] = len(lvls_8)

    return counts
