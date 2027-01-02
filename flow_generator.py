#!/usr/bin/env python3
"""
Configurable, parallel OpenFlow level generator, solver, and auditor.
Uses pure Python standard library (including sqlite3). All parameters live in config.json.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import logging
import os
import random
import signal
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any

from openflow.cache import (
    CacheSession,
    SQLiteCache,
    _is_gzip_path,
    _is_jsonl_path,
    blake2b_16,
    canonical_corpus_dedupe_key,
    check_levels_file,
    evaluate_cached_solve,
    grid_board_key,
    load_levels_file,
    normalize_pack_id,
    save_levels_file,
    should_skip_cached,
)
from openflow.cli_ui import RichProgressReporter, rich_available
from openflow.generators import (
    _canonical_hamiltonian_cycle,
    _check_self_touch_cell,
    _cut_cycle_into_segments,
    _init_torus_staircases,
    _init_valid_strips,
    _partition_state_viable_flat,
    _roll_partition_worker,
    _solve_worker,
    _verify_flat_partition,
    compute_scaled_budgets,
    generate_partition,
    generate_partition_bridges,
    generate_partition_links_chain,
    generate_partition_links_loop,
    generate_partition_links_multi_loop,
    generate_partition_links_single_line,
    generate_partition_rem0_scramble,
    generate_partition_rewire,
    generate_walls_for_solution,
)
from openflow.geometry import (
    DIRS,
    LABELS,
    Coord,
    WallEdge,
    _raw_endpoint_string,
    _raw_walls_string,
    _transform_coord,
    _walls_graph_valid,
    bridges_to_json,
    build_grid_neighbors,
    canonical_board_key,
    canonical_endpoint_signature,
    color_rules_key,
    compute_level_metrics,
    endpoints_to_grid,
    extract_links,
    format_grid,
    generate_walls,
    generate_warps,
    infer_color_range,
    level_dedupe_key,
    neighbors,
    normalize_bridges,
    normalize_links,
    normalize_walls,
    normalize_warps,
    parse_color_range,
    progressive_warp_count,
    touches_own_path_illegally,
    verify_bridge_solution,
    verify_solution_paths,
    walls_to_json,
)
from openflow.solvers import (
    _at_least_k_clauses,
    _at_most_k_clauses,
    cpsat_available,
    sat_available,
    solve_bridge_puzzle_sat,
    solve_puzzle,
    solve_puzzle_cpsat,
    solve_puzzle_sat,
)

__all__ = [
    "Coord",
    "DIRS",
    "LABELS",
    "SQLiteCache",
    "WallEdge",
    "_at_least_k_clauses",
    "_at_most_k_clauses",
    "_canonical_hamiltonian_cycle",
    "_check_self_touch_cell",
    "_cut_cycle_into_segments",
    "_init_torus_staircases",
    "_init_valid_strips",
    "_is_gzip_path",
    "_is_jsonl_path",
    "_partition_state_viable_flat",
    "_raw_endpoint_string",
    "_raw_walls_string",
    "_roll_partition_worker",
    "_solve_worker",
    "_transform_coord",
    "_verify_flat_partition",
    "_walls_graph_valid",
    "build_grid_neighbors",
    "bridges_to_json",
    "canonical_board_key",
    "canonical_endpoint_signature",
    "check_levels_file",
    "color_rules_key",
    "compute_level_metrics",
    "compute_scaled_budgets",
    "cpsat_available",
    "endpoints_to_grid",
    "extract_links",
    "format_grid",
    "generate_partition",
    "generate_partition_bridges",
    "generate_partition_links_chain",
    "generate_partition_links_loop",
    "generate_partition_links_multi_loop",
    "generate_partition_links_single_line",
    "generate_partition_rem0_scramble",
    "generate_partition_rewire",
    "generate_walls",
    "generate_walls_for_solution",
    "generate_warps",
    "infer_color_range",
    "level_dedupe_key",
    "load_levels_file",
    "neighbors",
    "normalize_bridges",
    "normalize_links",
    "normalize_walls",
    "normalize_warps",
    "parse_color_range",
    "progressive_warp_count",
    "resolve_grid_strict_unique",
    "sat_available",
    "save_levels_file",
    "should_skip_cached",
    "solve_bridge_puzzle_sat",
    "solve_puzzle",
    "solve_puzzle_cpsat",
    "solve_puzzle_sat",
    "touches_own_path_illegally",
    "verify_bridge_solution",
    "verify_solution_paths",
    "walls_to_json",
]

logger = logging.getLogger("flow_gen")
stop_requested = False


def setup_logging(debug: bool) -> None:
    level = logging.DEBUG if debug else logging.INFO
    handler = logging.StreamHandler()
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    handler.setFormatter(formatter)
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False


def install_signal_handlers() -> None:
    def _handle_stop(signum: int, _frame: object) -> None:
        global stop_requested
        sig_name = signal.Signals(signum).name
        if not stop_requested:
            stop_requested = True
            logger.info(
                "Received %s; draining active workers, saving cache, and exiting safely "
                "(send again to force quit).",
                sig_name,
            )
        else:
            logger.warning("Received %s again; forcing exit.", sig_name)
            raise KeyboardInterrupt

    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_stop)


def _worker_init() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)


def load_config(path: str) -> dict:
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Config file not found: {cfg_path.resolve()}")
    try:
        with cfg_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in config file {cfg_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"Config file {cfg_path} must contain a JSON object.")
    return data


def _format_duration(seconds: float) -> str:
    sec = max(0, int(round(seconds)))
    if sec < 60:
        return f"{sec}s"
    mins, s = divmod(sec, 60)
    if mins < 60:
        return f"{mins}m{s:02d}s"
    hrs, m = divmod(mins, 60)
    return f"{hrs}h{m:02d}m"


def _format_progress_bar(
    accepted: int,
    target: int,
    elapsed: float,
    total_rolls: int,
    cache_hits: int,
    cache_streak: int,
    part_fail: int,
    rejected: int,
    orbit_dup: int,
    width: int = 20,
) -> str:
    if target > 0:
        frac = min(1.0, accepted / target)
        filled = int(round(frac * width))
        bar = "█" * filled + "░" * (width - filled)
        pct = f"{frac * 100:3.0f}%"
    else:
        bar = "░" * width
        pct = "  -"
    rate = accepted / elapsed if elapsed > 0 else 0.0
    if rate > 0 and target > accepted:
        eta = _format_duration((target - accepted) / rate)
    elif target > 0 and accepted >= target:
        eta = "0s"
    else:
        eta = "?"
    return (
        f"[{bar}] {accepted:>4}/{target} ({pct}) | {rate:5.1f}/s | "
        f"rolls={total_rolls:,} hits={cache_hits:,} streak={cache_streak} "
        f"fail={part_fail} rej={rejected} dup={orbit_dup} | "
        f"{_format_duration(elapsed)} ETA {eta}"
    )


_UNSET = object()


def resolve_grid_strict_unique(
    rows: int,
    cols: int,
    warp_mode: str = "none",
    strict_unique: object = None,
) -> bool:
    """Default strict_unique to False on 15x15+ (area >= 225) and torus grids unless explicitly set."""
    if strict_unique is not None and strict_unique is not _UNSET:
        return bool(strict_unique)
    if int(rows) * int(cols) >= 225 or str(warp_mode).lower() == "torus":
        return False
    return True


def _parse_generation_config(cfg: dict) -> dict:
    """Normalize and validate generator config options into a flat runtime dict."""
    rows = int(cfg["rows"])
    cols = int(cfg["cols"])
    fill_all = bool(cfg.get("fill_all", True))
    forbid_self_touch = bool(cfg.get("forbid_self_touch", True))
    uniqueness = cfg.get("uniqueness", "any").lower()
    min_path_len = int(cfg.get("min_path_len", 3))
    max_path_len = cfg.get("max_path_len")
    color_min, color_max = parse_color_range(
        cfg.get("num_colors", "auto"), rows, cols, fill_all, min_path_len
    )
    max_solutions = int(cfg.get("max_solutions_to_find", 2))
    if uniqueness == "unique" and max_solutions < 2:
        logger.debug(
            "Clamping max_solutions_to_find from %d to 2 to verify true uniqueness.",
            max_solutions,
        )
        max_solutions = 2
    if uniqueness == "multi" and max_solutions < 2:
        max_solutions = 2

    raw_max_rolls = cfg.get("max_total_rolls")
    raw_max_seconds = cfg.get("max_seconds")
    base_gen_nodes = int(cfg.get("max_gen_nodes", 100000))
    base_solver_nodes = int(cfg.get("max_solver_nodes", 150000))
    scale_budgets = bool(cfg.get("scale_node_budgets", True))
    solver_backend = str(cfg.get("solver", "auto")).lower()
    if solver_backend == "backtrack":
        solver_backend = "dfs"
    if solver_backend == "sat" and not sat_available():
        raise RuntimeError(
            "solver='sat' requires python-sat. Install it with: uv sync --extra sat"
        )
    if solver_backend == "cpsat" and not cpsat_available():
        raise RuntimeError(
            "solver='cpsat' requires ortools. Install it with: uv sync --extra ortools"
        )
    max_gen_nodes, max_solver_nodes = compute_scaled_budgets(
        rows, cols, base_gen_nodes, base_solver_nodes, scale_budgets
    )
    cfg_workers = cfg.get("workers")
    workers = (
        max(1, os.cpu_count() or 1)
        if (cfg_workers is None or int(cfg_workers) <= 0)
        else int(cfg_workers)
    )
    wall_mode = str(cfg.get("wall_mode", "none")).lower()
    wall_count = int(cfg["wall_count"]) if cfg.get("wall_count") is not None else None
    warp_mode = str(cfg.get("warp_mode", "none")).lower()
    warp_count = int(cfg["warp_count"]) if cfg.get("warp_count") is not None else None
    warp_step = max(1, int(cfg.get("warp_step", 30) or 30))
    link_mode = str(cfg.get("link_mode", "none")).lower()
    link_count = int(cfg["link_count"]) if cfg.get("link_count") is not None else None
    return {
        "rows": rows,
        "cols": cols,
        "fill_all": fill_all,
        "forbid_self_touch": forbid_self_touch,
        "uniqueness": uniqueness,
        "min_path_len": min_path_len,
        "max_path_len": max_path_len,
        "color_min": color_min,
        "color_max": color_max,
        "color_sampling": str(cfg.get("color_sampling", "cycle")).lower(),
        "num_levels": int(cfg.get("num_levels", 1)),
        "max_solutions": max_solutions,
        "max_attempts": int(cfg.get("max_gen_attempts", 500)),
        "max_total_rolls": 0 if raw_max_rolls is None else int(raw_max_rolls),
        "max_seconds": 0.0 if raw_max_seconds is None else float(raw_max_seconds),
        "max_gen_nodes": max_gen_nodes,
        "max_solver_nodes": max_solver_nodes,
        "flood_prune": bool(cfg.get("flood_prune", True)),
        "solver_backend": solver_backend,
        "strict_unique": resolve_grid_strict_unique(
            rows, cols, warp_mode, cfg.get("strict_unique")
        ),
        "max_cache_streak": int(cfg.get("max_cache_streak", 200)),
        "max_seed_rotations": int(cfg.get("max_seed_rotations", 0)),
        "base_seed": cfg.get("seed"),
        "rotate_seed": bool(cfg.get("rotate_seed", True)),
        "workers": workers,
        "use_cache": bool(cfg.get("use_cache", True)),
        "cache_file": cfg.get("cache_file", "auto"),
        "output_file": cfg.get("output_file"),
        "stats_json": cfg.get("stats_json"),
        "wall_mode": wall_mode,
        "wall_count": wall_count,
        "warp_mode": warp_mode,
        "warp_count": warp_count,
        "warp_step": warp_step,
        "link_mode": link_mode,
        "link_count": link_count,
        "rkey": color_rules_key(
            rows,
            cols,
            color_min,
            color_max,
            fill_all,
            forbid_self_touch,
            wall_mode,
            wall_count,
            warp_mode,
            warp_count,
            link_mode,
            link_count,
        ),
    }


def _classify_solve_status(sols: list, uniqueness: str, solve_capped: bool = False) -> str:
    if not sols:
        return "unsolvable"
    if uniqueness == "unique" and (len(sols) != 1 or solve_capped):
        return "rejected_not_unique"
    if uniqueness == "multi" and len(sols) < 2:
        return "rejected_not_multi"
    return "accepted"


def _build_level_entry(
    level_num: int,
    rows: int,
    cols: int,
    num_colors: int,
    fill_all: bool,
    forbid_self_touch: bool,
    res: dict,
    puzzle_grid: list[list[int]],
    walls_json: list,
    warps_json: list,
    links_json: list,
    attempt: int,
    effective_seed: int | None,
    sig: bytes,
) -> dict:
    sols = res["sols"]
    lvl_entry: dict = {
        "level": level_num,
        "rows": rows,
        "cols": cols,
        "num_colors": num_colors,
        "fill_all": fill_all,
        "forbid_self_touch": forbid_self_touch,
        "solutions_found": len(sols),
        "puzzle": puzzle_grid,
        "endpoints": {LABELS[c]: [list(s), list(e)] for c, (s, e) in res["endpoints"].items()},
        "solutions": sols,
        "attempt": attempt,
        "roll": res["roll"],
        "seed": effective_seed,
        "sig": sig.hex(),
    }
    if walls_json:
        lvl_entry["walls"] = walls_json
    if warps_json:
        lvl_entry["warps"] = warps_json
    if links_json:
        lvl_entry["links"] = links_json
    lvl_entry["metrics"] = compute_level_metrics(lvl_entry)
    return lvl_entry


def _streak_action(
    cache_streak: int,
    max_cache_streak: int,
    effective_seed: int | None,
    rotate_seed: bool,
    seed_rotations: int,
    max_seed_rotations: int,
) -> str:
    """Return 'continue', 'rotate', or 'stop' based on cache-hit streak policy."""
    if max_cache_streak <= 0 or cache_streak < max_cache_streak:
        return "continue"
    if effective_seed is not None and rotate_seed and seed_rotations < max_seed_rotations:
        return "rotate"
    return "stop"


def _log_solver_outcome(
    status: str,
    roll: int,
    solve_nodes: int,
    solve_capped: bool,
    num_sols: int,
    is_dup: bool,
    stats: dict[str, int],
) -> None:
    """Record stats and debug logs for non-accepted solver outcomes."""
    if status == "unsolvable":
        stats["unsolvable"] += 1
        logger.debug(
            "roll=%d: solver found 0 solutions (cached, nodes=%d, capped=%s)",
            roll,
            solve_nodes,
            solve_capped,
        )
    elif status == "rejected_not_unique":
        stats["uniqueness_reject"] += 1
        logger.debug(
            "roll=%d: rejected for uniqueness='unique' (cached, found=%d, capped=%s)",
            roll,
            num_sols,
            solve_capped,
        )
    elif status == "rejected_not_multi":
        stats["uniqueness_reject"] += 1
        logger.debug(
            "roll=%d: rejected for uniqueness='multi' (cached, found=%d, capped=%s)",
            roll,
            num_sols,
            solve_capped,
        )
    elif is_dup:
        logger.debug(
            "roll=%d: skipped as D4+color-orbit duplicate (cached, nodes=%d)",
            roll,
            solve_nodes,
        )


def _advance_cache_streak(
    cache_streak: int,
    max_cache_streak: int,
    effective_seed: int | None,
    rotate_seed: bool,
    seed_rotations: int,
    max_seed_rotations: int,
) -> tuple[str, int, int, int | None]:
    """Advance cache-streak state and return (action, new_streak, new_rotations, new_seed)."""
    action = _streak_action(
        cache_streak,
        max_cache_streak,
        effective_seed,
        rotate_seed,
        seed_rotations,
        max_seed_rotations,
    )
    if action == "rotate":
        new_seed = int(effective_seed) + 1  # type: ignore[arg-type]
        new_rotations = seed_rotations + 1
        logger.info(
            "Hit %d consecutive cached layouts; rotating seed -> %d (%d/%d).",
            max_cache_streak,
            new_seed,
            new_rotations,
            max_seed_rotations,
        )
        return action, 0, new_rotations, new_seed
    if action == "stop":
        logger.info(
            "Hit %d consecutive cached layouts on seed=%s; stopping early "
            "(run again to rotate seed, or bump 'seed').",
            cache_streak,
            effective_seed,
        )
    return action, cache_streak, seed_rotations, effective_seed


def _normalize_corpus_key(key: str) -> str:
    if len(key) == 32 and all(ch in "0123456789abcdef" for ch in key):
        return key
    return blake2b_16(key).hex()


def _new_warp_bucket(wc: int) -> dict[str, Any]:
    return {
        "warp_count": int(wc),
        "rolls": 0,
        "accepted": 0,
        "solves": 0,
        "part_wall_s": 0.0,
        "strict_wall_s": 0.0,
        "loose_wall_s": 0.0,
        "cegar_rounds": 0,
        "partition_fail": 0,
        "unused_warp": 0,
        "search_fail": 0,
        "unsolvable": 0,
        "rej_strict": 0,
        "rej_loose": 0,
        "solver_capped": 0,
        "strict_capped": 0,
        "loose_capped": 0,
        "orbit_dup": 0,
    }


def _round_warp_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    out = dict(bucket)
    for fk in ("part_wall_s", "strict_wall_s", "loose_wall_s"):
        out[fk] = round(float(out.get(fk, 0.0)), 6)
    return out


def _write_stats_json_file(path_raw: str | Path, payload: dict[str, Any]) -> None:
    target = Path(path_raw)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, sort_keys=False) + "\n", encoding="utf-8")


def generate_levels(
    cfg: dict,
    existing_keys: set[str] | None = None,
    ignore_cache_accepted: bool = False,
    *,
    cache_session: CacheSession | None = None,
    stats_out: dict[str, Any] | None = None,
    _emitted_keys_out: set[str] | None = None,
    _write_stats_file: bool = True,
) -> list[dict]:
    pc = _parse_generation_config(cfg)
    rows = pc["rows"]
    cols = pc["cols"]
    fill_all = pc["fill_all"]
    forbid_self_touch = pc["forbid_self_touch"]
    uniqueness = pc["uniqueness"]
    min_path_len = pc["min_path_len"]
    max_path_len = pc["max_path_len"]
    color_min = pc["color_min"]
    color_max = pc["color_max"]
    color_sampling = pc["color_sampling"]
    num_levels = pc["num_levels"]
    max_solutions = pc["max_solutions"]
    max_attempts = pc["max_attempts"]
    max_total_rolls = pc["max_total_rolls"]
    max_seconds = pc["max_seconds"]
    max_gen_nodes = pc["max_gen_nodes"]
    max_solver_nodes = pc["max_solver_nodes"]
    flood_prune = pc["flood_prune"]
    solver_backend = pc["solver_backend"]
    strict_unique = pc["strict_unique"]
    max_cache_streak = pc["max_cache_streak"]
    max_seed_rotations = pc["max_seed_rotations"]
    base_seed = pc["base_seed"]
    rotate_seed = pc["rotate_seed"]
    workers = pc["workers"]
    use_cache = pc["use_cache"]
    cache_file = pc["cache_file"]
    output_file = pc["output_file"]
    stats_json = pc["stats_json"]
    wall_mode = pc["wall_mode"]
    wall_count = pc["wall_count"]
    warp_mode = pc["warp_mode"]
    warp_count = pc["warp_count"]
    warp_step = pc["warp_step"]
    link_mode = pc["link_mode"]
    link_count = pc["link_count"]
    rkey = pc["rkey"]

    # FlowFree-style progressive warps: ramp warp portal count every `warp_step` levels (1..30 -> 1, 31..60 -> 2, ...)
    if warp_mode == "progressive" and warp_count is None and num_levels > 0:
        bands: list[tuple[int, int]] = []
        for idx in range(num_levels):
            wc = progressive_warp_count(idx, rows, cols, step_levels=warp_step)
            if bands and bands[-1][0] == wc:
                bands[-1] = (wc, bands[-1][1] + 1)
            else:
                bands.append((wc, 1))
        pack_id = normalize_pack_id(output_file) if output_file else rkey
        owns_prog_session = False
        prog_session: CacheSession | None = cache_session
        if prog_session is None and use_cache and cache_file is not None:
            prog_session = CacheSession(
                pack_id=pack_id,
                cache_path=cache_file,
                enabled=True,
                ignore_emitted=ignore_cache_accepted,
            )
            owns_prog_session = True
        try:
            all_results: list[dict] = []
            running_keys: set[str] = {_normalize_corpus_key(k) for k in (existing_keys or ())}
            t0_prog = time.perf_counter()
            rem_levels = num_levels
            agg_by_wc: dict[int, dict[str, Any]] = {}
            agg_counts: dict[str, int] = {
                "total_rolls": 0,
                "attempts": 0,
                "cegar_rounds": 0,
                "partition_fail": 0,
                "unused_warp": 0,
                "search_fail": 0,
                "partition_capped": 0,
                "cache_hit": 0,
                "cache_retry": 0,
                "inflight_dup": 0,
                "orbit_dup": 0,
                "unsolvable": 0,
                "uniqueness_reject": 0,
                "rej_strict": 0,
                "rej_loose": 0,
                "solver_capped": 0,
                "strict_capped": 0,
                "loose_capped": 0,
            }
            agg_floats: dict[str, float] = {
                "part_wall_s": 0.0,
                "strict_wall_s": 0.0,
                "loose_wall_s": 0.0,
            }
            last_reason = "target_reached"
            for band_idx, (wc, band_n) in enumerate(bands):
                band_cfg = dict(cfg)
                band_cfg.pop("stats_json", None)
                band_cfg["warp_mode"] = "progressive"
                band_cfg["warp_count"] = wc
                band_cfg["num_levels"] = band_n
                if base_seed is not None:
                    band_cfg["seed"] = int(base_seed) + band_idx * 1009
                if max_seconds and float(max_seconds) > 0 and rem_levels > 0:
                    elapsed = time.perf_counter() - t0_prog
                    rem_sec = max(0.0, float(max_seconds) - elapsed)
                    if rem_sec <= 0.0:
                        last_reason = "max_seconds"
                        break
                    band_cfg["max_seconds"] = rem_sec * (band_n / rem_levels)
                band_stats: dict[str, Any] = {}
                band_emitted: set[str] = set()
                band_lvls = generate_levels(
                    band_cfg,
                    existing_keys=running_keys,
                    ignore_cache_accepted=ignore_cache_accepted,
                    cache_session=prog_session,
                    stats_out=band_stats,
                    _emitted_keys_out=band_emitted,
                    _write_stats_file=False,
                )
                running_keys |= band_emitted
                for item in band_lvls:
                    item["level"] = len(all_results) + 1
                    all_results.append(item)
                    dk = item.get("dedupe_key")
                    if isinstance(dk, str) and dk:
                        running_keys.add(_normalize_corpus_key(dk))
                    elif not band_emitted:
                        running_keys.add(canonical_corpus_dedupe_key(item))
                for ck in agg_counts:
                    agg_counts[ck] += int(band_stats.get(ck, 0))
                for fk in agg_floats:
                    agg_floats[fk] += float(band_stats.get(fk, 0.0))
                for wc_str, b_dict in (band_stats.get("by_warp_count") or {}).items():
                    wc_i = int(b_dict.get("warp_count", wc_str))
                    dst = agg_by_wc.setdefault(wc_i, _new_warp_bucket(wc_i))
                    for k_num, v_num in b_dict.items():
                        if k_num == "warp_count":
                            continue
                        dst[k_num] += v_num
                last_reason = str(band_stats.get("stop_reason", last_reason))
                rem_levels -= band_n
                if len(band_lvls) < band_n:
                    break
            if _emitted_keys_out is not None:
                _emitted_keys_out.update(running_keys)
            prog_elapsed = time.perf_counter() - t0_prog
            prog_telemetry: dict[str, Any] = {
                "rows": rows,
                "cols": cols,
                "warp_mode": warp_mode,
                "strict_unique": strict_unique,
                "target": num_levels,
                "accepted": len(all_results),
                "wall_s": round(prog_elapsed, 6),
                "stop_reason": "target_reached" if len(all_results) >= num_levels else last_reason,
                **agg_counts,
                "part_wall_s": round(agg_floats["part_wall_s"], 6),
                "strict_wall_s": round(agg_floats["strict_wall_s"], 6),
                "loose_wall_s": round(agg_floats["loose_wall_s"], 6),
                "by_warp_count": {
                    str(k): _round_warp_bucket(agg_by_wc[k]) for k in sorted(agg_by_wc)
                },
            }
            if stats_out is not None:
                stats_out.clear()
                stats_out.update(prog_telemetry)
            if _write_stats_file and stats_json:
                _write_stats_json_file(stats_json, prog_telemetry)
            return all_results
        finally:
            if owns_prog_session and prog_session is not None:
                prog_session.close()

    board_key = grid_board_key(rows, cols, fill_all=fill_all, mode="standard")
    pack_id = normalize_pack_id(output_file) if output_file else rkey
    seen_dedupe_keys: set[str] = {_normalize_corpus_key(k) for k in (existing_keys or ())}

    owns_session = False
    session: CacheSession | None = cache_session
    run_count = 0
    if session is None and use_cache and cache_file is not None:
        session = CacheSession(
            pack_id=pack_id,
            cache_path=cache_file,
            enabled=True,
            ignore_emitted=ignore_cache_accepted,
        )
        owns_session = True
    if session is not None:
        run_count = session.bump_run_count(rkey)
        if seen_dedupe_keys:
            added = session.seed_emitted(seen_dedupe_keys)
            logger.debug(
                "Seeded %d canonical key(s) into SQLite emitted_corpus for %s",
                added,
                pack_id,
            )
        session.preload_solve_board(board_key)

    effective_seed = (int(base_seed) + run_count) if (base_seed is not None and rotate_seed) else base_seed

    master_rng = random.Random(effective_seed)
    results: list[dict] = []
    cache_streak = 0
    seed_rotations = 0
    stop_reason = "target_reached"
    attempt = 0
    total_rolls = 0
    in_flight_sigs: set[bytes] = set()
    # For uniqueness='unique', accepted puzzles have a single solution orbit, so
    # their puzzle signature uniquely identifies their corpus key within this run.
    accepted_psigs: set[bytes] = set()
    stats = {
        "partition_fail": 0,
        "unused_warp": 0,
        "search_fail": 0,
        "partition_capped": 0,
        "cache_hit": 0,
        "cache_retry": 0,
        "inflight_dup": 0,
        "orbit_dup": 0,
        "unsolvable": 0,
        "uniqueness_reject": 0,
        "rej_strict": 0,
        "rej_loose": 0,
        "solver_capped": 0,
        "strict_capped": 0,
        "loose_capped": 0,
        "cegar_rounds": 0,
    }
    timing_totals = {
        "part_wall_s": 0.0,
        "strict_wall_s": 0.0,
        "loose_wall_s": 0.0,
    }
    by_warp_count: dict[int, dict[str, Any]] = {}

    def _get_wc_bucket(wc_val: int) -> dict[str, Any]:
        b = by_warp_count.get(wc_val)
        if b is None:
            b = _new_warp_bucket(wc_val)
            by_warp_count[wc_val] = b
        return b

    t_start = time.perf_counter()
    logger.debug(
        "Starting parallel generation: workers=%d grid=%dx%d colors=%d..%d fill_all=%s "
        "self_touch=%s uniqueness=%s target=%d max_attempts=%d max_total_rolls=%d "
        "base_seed=%s effective_seed=%s rotate_seed=%s existing_keys=%d "
        "max_cache_streak=%d pack_id=%s preset_key=%s",
        workers,
        rows,
        cols,
        color_min,
        color_max,
        fill_all,
        forbid_self_touch,
        uniqueness,
        num_levels,
        max_attempts,
        max_total_rolls,
        base_seed,
        effective_seed,
        rotate_seed,
        len(seen_dedupe_keys),
        max_cache_streak,
        pack_id,
        rkey,
    )

    pool = cf.ProcessPoolExecutor(max_workers=workers, initializer=_worker_init)
    gen_futures: set = set()
    solve_futures: set = set()
    stop_submitting = False

    def pick_colors(roll_num: int) -> int:
        if color_min == color_max:
            return color_min
        if color_sampling == "random":
            return master_rng.randint(color_min, color_max)
        span = color_max - color_min + 1
        return color_min + ((roll_num - 1) % span)

    def submit_gen() -> None:
        nonlocal total_rolls
        total_rolls += 1
        roll_seed = master_rng.getrandbits(64)
        roll_colors = pick_colors(total_rolls)
        fut = pool.submit(
            _roll_partition_worker,
            total_rolls,
            roll_seed,
            rows,
            cols,
            roll_colors,
            fill_all,
            forbid_self_touch,
            min_path_len,
            max_path_len,
            max_gen_nodes,
            wall_mode,
            wall_count,
            warp_mode,
            warp_count,
            link_mode,
            link_count,
            compute_sig=False,
        )
        fut._roll_colors = roll_colors  # type: ignore[attr-defined]
        gen_futures.add(fut)

    def _endpoint_sig(res: dict) -> bytes:
        sig = res.get("sig")
        if sig is not None:
            return sig
        sig = canonical_endpoint_signature(
            rows,
            cols,
            res["endpoints"],
            as_blob=True,
            walls=res.get("walls") or [],
            warps=res.get("warps") or [],
            links=res.get("links") or [],
        )
        assert isinstance(sig, bytes)
        res["sig"] = sig
        return sig

    def _compute_grid_corpus_key(
        puzzle_grid: list[list[int]],
        sol_grid: list[list[int]],
        res_walls: list,
        res_warps: list,
        res_links: list,
    ) -> str:
        raw_dk = (
            f"f{int(fill_all)}n{int(forbid_self_touch)}:"
            f"{canonical_board_key(puzzle_grid, rows, cols, walls=res_walls, warps=res_warps, links=res_links)}:"
            f"{canonical_board_key(sol_grid, rows, cols, walls=res_walls, warps=res_warps, links=res_links)}"
        )
        return blake2b_16(raw_dk).hex()

    def _record_cache_hit_streak(roll_id: int, reason: str) -> None:
        nonlocal cache_streak, seed_rotations, effective_seed, master_rng, stop_reason, stop_submitting
        stats["cache_hit"] += 1
        cache_streak += 1
        logger.debug(
            "roll=%d: cache hit (%s, streak=%d), not counted as attempt",
            roll_id,
            reason,
            cache_streak,
        )
        action, cache_streak, seed_rotations, effective_seed = _advance_cache_streak(
            cache_streak,
            max_cache_streak,
            effective_seed,
            rotate_seed,
            seed_rotations,
            max_seed_rotations,
        )
        if action == "rotate":
            master_rng = random.Random(effective_seed)
        elif action == "stop":
            stop_reason = "cache_streak"
            stop_submitting = True

    def can_submit_more() -> bool:
        nonlocal stop_submitting, stop_reason
        if stop_submitting:
            return False
        if stop_requested:
            stop_submitting = True
            stop_reason = "signal"
            return False
        if len(results) >= num_levels:
            stop_submitting = True
            stop_reason = "target_reached"
            return False
        if attempt >= max_attempts:
            stop_submitting = True
            stop_reason = "max_attempts"
            return False
        if max_total_rolls > 0 and total_rolls >= max_total_rolls:
            stop_submitting = True
            stop_reason = "max_total_rolls"
            return False
        if max_seconds > 0 and (time.perf_counter() - t_start) >= max_seconds:
            stop_submitting = True
            stop_reason = "max_seconds"
            return False
        return True

    show_live_progress = not logger.isEnabledFor(logging.DEBUG)
    is_tty = sys.stderr.isatty()
    rich_reporter: RichProgressReporter | None = (
        RichProgressReporter(num_levels, description=f"Gen {rows}x{cols}")
        if (show_live_progress and is_tty and rich_available())
        else None
    )
    last_progress_at = 0.0
    progress_drawn = False

    def maybe_render_progress(force: bool = False) -> None:
        nonlocal last_progress_at, progress_drawn
        if not show_live_progress:
            return
        now = time.perf_counter()
        interval = 0.1 if is_tty else 5.0
        if not force and (now - last_progress_at) < interval:
            return
        last_progress_at = now
        elapsed_now = now - t_start
        if rich_reporter is not None:
            rate = len(results) / elapsed_now if elapsed_now > 0 else 0.0
            rich_reporter.update(
                accepted=len(results),
                rate=rate,
                total_rolls=total_rolls,
                cache_hits=stats["cache_hit"],
                cache_streak=cache_streak,
                part_fail=stats["partition_fail"],
                rejected=stats["unsolvable"] + stats["uniqueness_reject"],
                orbit_dup=stats["orbit_dup"],
            )
            progress_drawn = True
            return
        line = _format_progress_bar(
            accepted=len(results),
            target=num_levels,
            elapsed=elapsed_now,
            total_rolls=total_rolls,
            cache_hits=stats["cache_hit"],
            cache_streak=cache_streak,
            part_fail=stats["partition_fail"],
            rejected=stats["unsolvable"] + stats["uniqueness_reject"],
            orbit_dup=stats["orbit_dup"],
        )
        if is_tty:
            sys.stderr.write(f"\r{line}\x1b[K")
            sys.stderr.flush()
            progress_drawn = True
        else:
            logger.info("%s", line)

    try:
        while len(gen_futures) + len(solve_futures) < workers and can_submit_more():
            submit_gen()
        maybe_render_progress(force=True)

        while gen_futures or solve_futures:
            done, _ = cf.wait(gen_futures | solve_futures, return_when=cf.FIRST_COMPLETED)
            # Drain any additional completed futures so SQLite queries run in batches.
            done |= {f for f in (gen_futures | solve_futures) if f.done()}

            done_solves = [f for f in done if f in solve_futures]
            done_gens = [f for f in done if f in gen_futures]

            # 1. Process completed solver futures as a batch.
            solve_items: list[tuple[Any, dict, bytes, list[list[int]], list, list, list, str]] = []
            solve_corpus_candidates: list[str] = []
            for fut in done_solves:
                solve_futures.remove(fut)
                res = fut.result()
                psig: bytes = getattr(fut, "_puzzle_sig", res["sig"])
                in_flight_sigs.discard(psig)
                sols = res["sols"]
                res_warps = res.get("warps") or []
                wc_b = _get_wc_bucket(int(res.get("warp_count", len(res_warps))))
                wc_b["solves"] += 1
                sw_s = float(res.get("strict_wall_s", 0.0))
                lw_s = float(res.get("loose_wall_s", 0.0))
                cr_n = int(res.get("cegar_rounds", 0))
                timing_totals["strict_wall_s"] += sw_s
                timing_totals["loose_wall_s"] += lw_s
                stats["cegar_rounds"] += cr_n
                wc_b["strict_wall_s"] += sw_s
                wc_b["loose_wall_s"] += lw_s
                wc_b["cegar_rounds"] += cr_n
                if res["solve_capped"]:
                    stats["solver_capped"] += 1
                    wc_b["solver_capped"] += 1
                if res.get("strict_capped"):
                    stats["strict_capped"] += 1
                    wc_b["strict_capped"] += 1
                if res.get("loose_capped"):
                    stats["loose_capped"] += 1
                    wc_b["loose_capped"] += 1
                puzzle_grid = endpoints_to_grid(rows, cols, res["endpoints"])
                res_walls = res.get("walls") or []
                res_links = res.get("links") or []
                ckey = (
                    _compute_grid_corpus_key(puzzle_grid, sols[0], res_walls, res_warps, res_links)
                    if sols
                    else ""
                )
                if ckey:
                    solve_corpus_candidates.append(ckey)
                solve_items.append((fut, res, psig, puzzle_grid, res_walls, res_warps, res_links, ckey))

            emitted_solve_hits = (
                session.filter_emitted_batch(solve_corpus_candidates)
                if (session is not None and solve_corpus_candidates)
                else set()
            )

            for fut, res, psig, puzzle_grid, res_walls, res_warps, res_links, ckey in solve_items:
                sols = res["sols"]
                solve_nodes = res["solve_nodes"]
                solve_capped = res["solve_capped"]
                status = _classify_solve_status(sols, uniqueness, bool(solve_capped))
                wc_b = _get_wc_bucket(int(res.get("warp_count", len(res_warps))))

                s_strict = int(
                    res.get("solutions_strict", len(sols) if forbid_self_touch else -1)
                )
                s_loose = int(
                    res.get("solutions_loose", -1 if forbid_self_touch else len(sols))
                )
                c_strict = bool(
                    res.get("strict_capped", solve_capped if forbid_self_touch else False)
                )
                c_loose = bool(
                    res.get("loose_capped", False if forbid_self_touch else solve_capped)
                )
                if session is not None:
                    session.record_solve(
                        board_key,
                        psig,
                        solutions_strict=s_strict,
                        solutions_loose=s_loose,
                        strict_capped=c_strict,
                        loose_capped=c_loose,
                        max_nodes=max_solver_nodes,
                    )

                is_dup = bool(ckey and (ckey in seen_dedupe_keys or ckey in emitted_solve_hits))
                if is_dup:
                    stats["orbit_dup"] += 1
                    wc_b["orbit_dup"] += 1

                accepted_now = status == "accepted" and not is_dup and len(results) < num_levels
                if not accepted_now:
                    if status == "unsolvable":
                        wc_b["unsolvable"] += 1
                    elif status in ("rejected_not_unique", "rejected_not_multi"):
                        if forbid_self_touch and status == "rejected_not_unique" and s_strict == 1 and not c_strict:
                            stats["rej_loose"] += 1
                            wc_b["rej_loose"] += 1
                        elif not forbid_self_touch:
                            stats["rej_loose"] += 1
                            wc_b["rej_loose"] += 1
                        else:
                            stats["rej_strict"] += 1
                            wc_b["rej_strict"] += 1
                    _log_solver_outcome(
                        status, res["roll"], solve_nodes, solve_capped, len(sols), is_dup, stats
                    )
                    continue

                wc_b["accepted"] += 1
                seen_dedupe_keys.add(ckey)
                emitted_solve_hits.add(ckey)
                accepted_psigs.add(psig)
                if _emitted_keys_out is not None and ckey:
                    _emitted_keys_out.add(ckey)
                if session is not None and ckey:
                    session.record_emitted(ckey)

                walls_json = walls_to_json(res_walls, cols) if res_walls else []
                warps_json = walls_to_json(res_warps, cols) if res_warps else []
                links_json = walls_to_json(res_links, cols) if res_links else []
                lvl_entry = _build_level_entry(
                    level_num=len(results) + 1,
                    rows=rows,
                    cols=cols,
                    num_colors=getattr(fut, "_roll_colors", color_min),
                    fill_all=fill_all,
                    forbid_self_touch=forbid_self_touch,
                    res=res,
                    puzzle_grid=puzzle_grid,
                    walls_json=walls_json,
                    warps_json=warps_json,
                    links_json=links_json,
                    attempt=getattr(fut, "_attempt", attempt),
                    effective_seed=effective_seed,
                    sig=res["sig"],
                )
                results.append(lvl_entry)
                logger.debug(
                    "roll=%d: ACCEPTED level %d (solutions=%d, gen_nodes=%d, solve_nodes=%d)",
                    res["roll"],
                    len(results),
                    len(sols),
                    res["gen_nodes"],
                    solve_nodes,
                )
                if len(results) >= num_levels:
                    stop_submitting = True

            # 2. Process completed partition futures with batched cache lookups.
            raw_gen_candidates: list[tuple[Any, dict, bytes]] = []
            batch_psigs: list[bytes] = []
            for fut in done_gens:
                gen_futures.remove(fut)
                res = fut.result()
                pw_s = float(res.get("part_wall_s", 0.0))
                timing_totals["part_wall_s"] += pw_s
                wc_b = _get_wc_bucket(int(res.get("warp_count", len(res.get("warps") or ()))))
                wc_b["rolls"] += 1
                wc_b["part_wall_s"] += pw_s
                if res["gen_capped"]:
                    stats["partition_capped"] += 1
                if not res["ok"]:
                    attempt += 1
                    stats["partition_fail"] += 1
                    wc_b["partition_fail"] += 1
                    if res.get("fail_reason") == "unused_warp":
                        stats["unused_warp"] += 1
                        wc_b["unused_warp"] += 1
                    else:
                        stats["search_fail"] += 1
                        wc_b["search_fail"] += 1
                    logger.debug(
                        "attempt=%d (roll=%d): partition failed (nodes=%d, capped=%s)",
                        attempt,
                        res["roll"],
                        res["gen_nodes"],
                        res["gen_capped"],
                    )
                    if attempt >= max_attempts:
                        stop_submitting = True
                    continue

                psig = res.get("puzzle_sig") or _endpoint_sig(res)
                if psig in in_flight_sigs:
                    stats["inflight_dup"] += 1
                    logger.debug("roll=%d: duplicate already in-flight, skipping", res["roll"])
                    continue
                batch_psigs.append(psig)
                raw_gen_candidates.append((fut, res, psig))

            cached_solves = (
                session.get_solve_batch(board_key, batch_psigs)
                if (session is not None and batch_psigs)
                else {}
            )

            # Build puzzle grids/corpus keys only when the cache verdict or an
            # accepted-unique psig cannot already decide the candidate.
            gen_candidates: list[tuple[Any, dict, bytes, str, list[list[int]] | None]] = []
            batch_ckeys: list[str] = []
            for fut, res, psig in raw_gen_candidates:
                cand_puz: list[list[int]] | None = None
                cand_ckey = ""
                if (
                    res.get("sol") is not None
                    and not (uniqueness == "unique" and psig in accepted_psigs)
                ):
                    cached_rec = cached_solves.get(psig)
                    cache_skip = False
                    if cached_rec is not None:
                        verdict, _reason = evaluate_cached_solve(
                            cached_rec,
                            uniqueness=uniqueness,
                            forbid_self_touch=forbid_self_touch,
                            strict_unique=strict_unique,
                            max_solver_nodes=max_solver_nodes,
                        )
                        cache_skip = verdict == "skip"
                    if not cache_skip:
                        cand_puz = endpoints_to_grid(rows, cols, res["endpoints"])
                        cand_ckey = _compute_grid_corpus_key(
                            cand_puz,
                            res["sol"],
                            res.get("walls") or [],
                            res.get("warps") or [],
                            res.get("links") or [],
                        )
                        batch_ckeys.append(cand_ckey)
                gen_candidates.append((fut, res, psig, cand_ckey, cand_puz))

            emitted_gen_hits = (
                session.filter_emitted_batch(batch_ckeys)
                if (session is not None and batch_ckeys)
                else set()
            )

            for fut, res, psig, cand_ckey, cand_puz in gen_candidates:
                if psig in in_flight_sigs:
                    stats["inflight_dup"] += 1
                    continue

                if uniqueness == "unique" and psig in accepted_psigs:
                    _record_cache_hit_streak(res["roll"], "already_emitted")
                    continue

                if cand_ckey and (cand_ckey in seen_dedupe_keys or cand_ckey in emitted_gen_hits):
                    _record_cache_hit_streak(res["roll"], "already_emitted")
                    continue

                cached_rec = cached_solves.get(psig)
                if cached_rec is not None:
                    verdict, reason = evaluate_cached_solve(
                        cached_rec,
                        uniqueness=uniqueness,
                        forbid_self_touch=forbid_self_touch,
                        strict_unique=strict_unique,
                        max_solver_nodes=max_solver_nodes,
                    )
                    if verdict == "skip":
                        _record_cache_hit_streak(res["roll"], reason)
                        continue
                    if (
                        verdict == "eligible"
                        and uniqueness != "multi"
                        and res.get("sol") is not None
                        and cand_puz is not None
                        and cand_ckey
                    ):
                        if stop_submitting or stop_requested or len(results) >= num_levels:
                            continue
                        res_walls = res.get("walls") or []
                        res_warps = res.get("warps") or []
                        res_links = res.get("links") or []
                        ok, _ = verify_solution_paths(
                            res["sol"],
                            cand_puz,
                            rows,
                            cols,
                            fill_all,
                            forbid_self_touch,
                            walls=res_walls,
                            warps=res_warps,
                            links=res_links,
                        )
                        if ok:
                            attempt += 1
                            cache_streak = 0
                            wc_b = _get_wc_bucket(int(res.get("warp_count", len(res_warps))))
                            wc_b["accepted"] += 1
                            seen_dedupe_keys.add(cand_ckey)
                            emitted_gen_hits.add(cand_ckey)
                            accepted_psigs.add(psig)
                            if _emitted_keys_out is not None and cand_ckey:
                                _emitted_keys_out.add(cand_ckey)
                            if session is not None:
                                session.record_emitted(cand_ckey)
                            synth_res = {**res, "sols": [res["sol"]], "solve_nodes": 0}
                            lvl_entry = _build_level_entry(
                                level_num=len(results) + 1,
                                rows=rows,
                                cols=cols,
                                num_colors=getattr(fut, "_roll_colors", color_min),
                                fill_all=fill_all,
                                forbid_self_touch=forbid_self_touch,
                                res=synth_res,
                                puzzle_grid=cand_puz,
                                walls_json=walls_to_json(res_walls, cols) if res_walls else [],
                                warps_json=walls_to_json(res_warps, cols) if res_warps else [],
                                links_json=walls_to_json(res_links, cols) if res_links else [],
                                attempt=attempt,
                                effective_seed=effective_seed,
                                sig=_endpoint_sig(res),
                            )
                            results.append(lvl_entry)
                            if len(results) >= num_levels:
                                stop_submitting = True
                            continue
                    stats["cache_retry"] += 1
                    logger.debug("roll=%d: cache retry (%s)", res["roll"], reason)

                if stop_submitting or stop_requested or len(results) >= num_levels:
                    continue
                if attempt >= max_attempts:
                    stop_submitting = True
                    continue

                attempt += 1
                cache_streak = 0
                in_flight_sigs.add(psig)
                roll_colors = getattr(fut, "_roll_colors", color_min)
                sfut = pool.submit(
                    _solve_worker,
                    res["roll"],
                    _endpoint_sig(res),
                    res["endpoints"],
                    res["gen_nodes"],
                    rows,
                    cols,
                    fill_all,
                    forbid_self_touch,
                    max_solutions,
                    max_solver_nodes,
                    flood_prune,
                    solver_backend,
                    res.get("walls") or [],
                    res.get("warps") or [],
                    res.get("links") or [],
                    strict_unique,
                )
                sfut._roll_colors = roll_colors  # type: ignore[attr-defined]
                sfut._attempt = attempt  # type: ignore[attr-defined]
                sfut._puzzle_sig = psig  # type: ignore[attr-defined]
                solve_futures.add(sfut)

            if stop_requested:
                stop_reason = "signal"
                stop_submitting = True
            elif len(results) >= num_levels:
                stop_reason = "target_reached"
                stop_submitting = True
            elif attempt >= max_attempts:
                stop_reason = "max_attempts"
                stop_submitting = True

            while len(gen_futures) + len(solve_futures) < workers and can_submit_more():
                submit_gen()
            maybe_render_progress()
    finally:
        if rich_reporter is not None:
            if progress_drawn:
                maybe_render_progress(force=True)
            rich_reporter.close()
        elif progress_drawn:
            maybe_render_progress(force=True)
            sys.stderr.write("\n")
            sys.stderr.flush()
        pool.shutdown(wait=True, cancel_futures=True)
        if owns_session and session is not None:
            try:
                cache_p = session.path
                session.close()
                logger.debug(
                    "Flushed & closed SQLite cache (run_count=%d for %s) at %s",
                    run_count + 1,
                    rkey,
                    cache_p,
                )
            except sqlite3.Error as exc:
                logger.warning("Failed to close SQLite cache: %s", exc)

    elapsed = time.perf_counter() - t_start
    if len(results) >= num_levels:
        stop_reason = "target_reached"
    telemetry: dict[str, Any] = {
        "rows": rows,
        "cols": cols,
        "warp_mode": warp_mode,
        "strict_unique": strict_unique,
        "target": num_levels,
        "accepted": len(results),
        "wall_s": round(elapsed, 6),
        "stop_reason": stop_reason,
        "total_rolls": total_rolls,
        "attempts": attempt,
        **stats,
        "part_wall_s": round(timing_totals["part_wall_s"], 6),
        "strict_wall_s": round(timing_totals["strict_wall_s"], 6),
        "loose_wall_s": round(timing_totals["loose_wall_s"], 6),
        "by_warp_count": {
            str(k): _round_warp_bucket(by_warp_count[k]) for k in sorted(by_warp_count)
        },
    }
    if stats_out is not None:
        stats_out.clear()
        stats_out.update(telemetry)
    if _write_stats_file and stats_json:
        _write_stats_json_file(stats_json, telemetry)
    logger.info(
        "Finished in %.2fs (reason=%s, stopped=%s): accepted=%d/%d attempts=%d rolls=%d seed_rotations=%d stats=%s",
        elapsed,
        stop_reason,
        stop_requested,
        len(results),
        num_levels,
        attempt,
        total_rolls,
        seed_rotations,
        stats,
    )
    return results


def _parse_optional_int(raw: str) -> int | None:
    val = raw.strip().lower()
    if val in ("none", "null", ""):
        return None
    try:
        return int(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected an integer or 'none', got {raw!r}") from exc


def _parse_optional_float(raw: str) -> float | None:
    val = raw.strip().lower()
    if val in ("none", "null", ""):
        return None
    try:
        return float(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected a number or 'none', got {raw!r}") from exc


def _parse_optional_workers(raw: str) -> int | None:
    val = raw.strip().lower()
    if val in ("auto", "none", "null", ""):
        return None
    try:
        return int(val)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"Expected a positive integer or 'auto'/'none', got {raw!r}") from exc


def _parse_optional_str(raw: str) -> str | None:
    val = raw.strip()
    if val.lower() in ("none", "null", ""):
        return None
    return val


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Configurable parallel OpenFlow level generator. Any CLI option overrides the loaded JSON config."
    )
    parser.add_argument("--config", default="config.json", help="Path to JSON config file.")
    parser.add_argument(
        "--check",
        metavar="LEVELS_JSON",
        default=None,
        help="Audit an existing levels file (.json/.jsonl/.gz) and exit.",
    )
    parser.add_argument(
        "--reseed-cache",
        action="store_true",
        help="Re-hash matching existing levels into SQLite emitted_keys even if already populated.",
    )
    parser.add_argument(
        "--ignore-cache-accepted",
        action="store_true",
        help="Ignore cached accepted/emitted entries so they can be regenerated while still skipping known rejects.",
    )
    parser.add_argument(
        "--fill-to",
        type=int,
        metavar="N",
        default=None,
        help="Generate only enough matching levels to bring the output file up to N total.",
    )
    parser.add_argument(
        "--strict-unique",
        action=argparse.BooleanOptionalAction,
        default=_UNSET,
        help="Reject puzzles that have extra rule-breaking (self-touching) solutions. Default: auto (enabled below 15x15 on non-torus grids).",
    )

    board_group = parser.add_argument_group("Board & Rules")
    board_group.add_argument("--rows", type=int, default=_UNSET, help="Override grid row count (rows).")
    board_group.add_argument("--cols", type=int, default=_UNSET, help="Override grid column count (cols).")
    board_group.add_argument(
        "--num-colors",
        "--colors",
        dest="num_colors",
        type=str,
        default=_UNSET,
        help="Override color count/range: 'auto', 'N', or 'MIN-MAX' (num_colors).",
    )
    board_group.add_argument(
        "--color-sampling",
        choices=("cycle", "random"),
        type=str.lower,
        default=_UNSET,
        help="Override color sampling strategy across rolls (color_sampling).",
    )
    board_group.add_argument(
        "--fill-all",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Require every grid cell to be filled (fill_all).",
    )
    board_group.add_argument(
        "--forbid-self-touch",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Disallow paths from touching themselves orthogonally (forbid_self_touch).",
    )
    board_group.add_argument(
        "--uniqueness",
        choices=("any", "unique", "multi"),
        type=str.lower,
        default=_UNSET,
        help="Override solution uniqueness requirement (uniqueness).",
    )
    board_group.add_argument(
        "--min-path-len",
        type=int,
        default=_UNSET,
        help="Override minimum path length in cells (min_path_len).",
    )
    board_group.add_argument(
        "--max-path-len",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override maximum path length in cells, or 'none' for unlimited (max_path_len).",
    )
    board_group.add_argument(
        "--wall-mode",
        choices=("none", "random", "courtyard"),
        type=str.lower,
        default=_UNSET,
        help="Override wall generation mode: 'none', 'random', or 'courtyard' (wall_mode).",
    )
    board_group.add_argument(
        "--wall-count",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override target wall count for random/courtyard modes (wall_count).",
    )
    board_group.add_argument(
        "--warp-mode",
        choices=("none", "horizontal", "vertical", "torus", "mobius", "klein", "edges", "progressive"),
        type=str.lower,
        default=_UNSET,
        help="Override border warp mode: 'none', 'horizontal', 'vertical', 'torus', 'edges', or 'progressive' (warp_mode).",
    )
    board_group.add_argument(
        "--warp-count",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override target warp portal count for 'edges'/'progressive' modes (warp_count).",
    )
    board_group.add_argument(
        "--warp-step",
        type=int,
        default=_UNSET,
        metavar="N",
        help="Levels per warp-count tier in 'progressive' warp mode (default: 30).",
    )
    board_group.add_argument(
        "--link-mode",
        choices=("none", "pairs", "chain", "loop", "multi_loop", "single_line"),
        type=str.lower,
        default=_UNSET,
        help="Override linked color-handoff mode: 'none', 'pairs', 'chain', or 'loop' (link_mode).",
    )
    board_group.add_argument(
        "--link-count",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override target link junction count for 'pairs'/'chain' modes (link_count).",
    )

    search_group = parser.add_argument_group("Search & Budgets")
    search_group.add_argument(
        "--num-levels",
        type=int,
        default=_UNSET,
        help="Override target number of levels to generate (num_levels).",
    )
    search_group.add_argument(
        "--max-solutions-to-find",
        "--max-solutions",
        dest="max_solutions_to_find",
        type=int,
        default=_UNSET,
        help="Override maximum solutions searched per candidate (max_solutions_to_find).",
    )
    search_group.add_argument(
        "--max-gen-attempts",
        type=int,
        default=_UNSET,
        help="Override maximum valid-partition solver attempts (max_gen_attempts).",
    )
    search_group.add_argument(
        "--max-total-rolls",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override maximum total roll submissions; 0 or 'none' disables (max_total_rolls).",
    )
    search_group.add_argument(
        "--max-seconds",
        type=_parse_optional_float,
        default=_UNSET,
        metavar="S|none",
        help="Override wall-clock time limit in seconds; 0 or 'none' disables (max_seconds).",
    )
    search_group.add_argument(
        "--max-gen-nodes",
        type=int,
        default=_UNSET,
        help="Override base partition generator node cap (max_gen_nodes).",
    )
    search_group.add_argument(
        "--max-solver-nodes",
        type=int,
        default=_UNSET,
        help="Override base solver node cap (max_solver_nodes).",
    )
    search_group.add_argument(
        "--scale-node-budgets",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Scale node budgets with board area (scale_node_budgets).",
    )
    search_group.add_argument(
        "--flood-prune",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable flood-fill dead-region pruning in the solver (flood_prune).",
    )
    search_group.add_argument(
        "--solver",
        choices=("auto", "dfs", "backtrack", "sat", "cpsat"),
        type=str.lower,
        default=_UNSET,
        help="Override solver backend: 'auto', 'dfs' (or 'backtrack'), 'sat' (python-sat), or 'cpsat' (ortools) (solver).",
    )

    cache_group = parser.add_argument_group("Cache & Output")
    cache_group.add_argument(
        "--use-cache",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable SQLite deduplication cache (use_cache).",
    )
    cache_group.add_argument(
        "--cache-file",
        type=_parse_optional_str,
        default=_UNSET,
        metavar="PATH|none",
        help="Override SQLite cache file path, or 'none' to disable path (cache_file).",
    )
    cache_group.add_argument(
        "--max-cache-streak",
        type=int,
        default=_UNSET,
        help="Override consecutive cache-hit stop threshold; 0 disables (max_cache_streak).",
    )
    cache_group.add_argument(
        "--output-file",
        "--output",
        "--levels",
        dest="output_file",
        type=_parse_optional_str,
        default=_UNSET,
        metavar="PATH|none",
        help="Override output file path, or 'none' to skip writing (output_file).",
    )
    cache_group.add_argument(
        "--stats-json",
        type=_parse_optional_str,
        default=_UNSET,
        metavar="PATH|none",
        help="Write worker timing and per-warp_count rejection telemetry JSON to PATH.",
    )

    exec_group = parser.add_argument_group("Execution & Logging")
    exec_group.add_argument(
        "--workers",
        type=_parse_optional_workers,
        default=_UNSET,
        metavar="N|auto",
        help="Override worker process count, or 'auto'/'none' for CPU count (workers).",
    )
    exec_group.add_argument(
        "--seed",
        type=_parse_optional_int,
        default=_UNSET,
        metavar="N|none",
        help="Override RNG base seed, or 'none' for nondeterministic (seed).",
    )
    exec_group.add_argument(
        "--rotate-seed",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Increment base seed by cache run_count each run (rotate_seed).",
    )
    exec_group.add_argument(
        "--max-seed-rotations",
        type=int,
        default=_UNSET,
        help="Rotate fixed seed in-run on cache streak up to N times before stopping (max_seed_rotations).",
    )
    exec_group.add_argument(
        "--debug",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable debug logging (debug).",
    )

    return parser


def apply_cli_overrides(cfg: dict, args: argparse.Namespace) -> dict:
    """Merge explicitly provided CLI flags into cfg and validate values."""
    merged = dict(cfg)
    cli_keys = (
        "rows",
        "cols",
        "num_colors",
        "color_sampling",
        "fill_all",
        "forbid_self_touch",
        "uniqueness",
        "strict_unique",
        "min_path_len",
        "max_path_len",
        "wall_mode",
        "wall_count",
        "warp_mode",
        "warp_count",
        "warp_step",
        "link_mode",
        "link_count",
        "num_levels",
        "max_solutions_to_find",
        "max_gen_attempts",
        "max_total_rolls",
        "max_seconds",
        "max_gen_nodes",
        "max_solver_nodes",
        "scale_node_budgets",
        "flood_prune",
        "solver",
        "use_cache",
        "cache_file",
        "max_cache_streak",
        "output_file",
        "stats_json",
        "workers",
        "seed",
        "rotate_seed",
        "max_seed_rotations",
        "debug",
    )
    for key in cli_keys:
        val = getattr(args, key)
        if val is not _UNSET and val is not None:
            merged[key] = val
        elif key in ("max_path_len", "wall_count", "warp_count", "link_count", "max_total_rolls", "max_seconds", "workers", "seed", "cache_file", "output_file", "stats_json") and val is None:
            merged[key] = None

    rows = int(merged["rows"])
    cols = int(merged["cols"])
    if rows < 1:
        raise ValueError("rows must be >= 1")
    if cols < 1:
        raise ValueError("cols must be >= 1")

    fill_all = bool(merged.get("fill_all", True))
    min_path_len = int(merged.get("min_path_len", 3))
    if min_path_len < 2:
        raise ValueError("min_path_len must be >= 2")

    max_path_len = merged.get("max_path_len")
    if max_path_len is not None:
        max_path_len = int(max_path_len)
        if max_path_len < 1:
            raise ValueError("max_path_len must be >= 1 or null")
        if max_path_len < min_path_len:
            raise ValueError(f"max_path_len ({max_path_len}) must be >= min_path_len ({min_path_len})")
        merged["max_path_len"] = max_path_len

    parse_color_range(merged.get("num_colors", "auto"), rows, cols, fill_all, min_path_len)

    if int(merged.get("num_levels", 1)) < 0:
        raise ValueError("num_levels must be >= 0")
    if int(merged.get("max_solutions_to_find", 2)) < 1:
        raise ValueError("max_solutions_to_find must be >= 1")
    if int(merged.get("max_gen_attempts", 500)) < 0:
        raise ValueError("max_gen_attempts must be >= 0")
    if merged.get("max_total_rolls") is not None and int(merged["max_total_rolls"]) < 0:
        raise ValueError("max_total_rolls must be >= 0 or null")
    if merged.get("max_seconds") is not None and float(merged["max_seconds"]) < 0:
        raise ValueError("max_seconds must be >= 0 or null")
    if int(merged.get("max_gen_nodes", 100000)) < 1:
        raise ValueError("max_gen_nodes must be >= 1")
    if int(merged.get("max_solver_nodes", 150000)) < 1:
        raise ValueError("max_solver_nodes must be >= 1")
    if int(merged.get("max_cache_streak", 200)) < 0:
        raise ValueError("max_cache_streak must be >= 0")
    if int(merged.get("max_seed_rotations", 0)) < 0:
        raise ValueError("max_seed_rotations must be >= 0")

    if str(merged.get("wall_mode", "none")).lower() not in ("none", "random", "courtyard"):
        raise ValueError("wall_mode must be one of: none, random, courtyard")
    if merged.get("wall_count") is not None and int(merged["wall_count"]) < 0:
        raise ValueError("wall_count must be >= 0 or null")
    if str(merged.get("warp_mode", "none")).lower() not in ("none", "horizontal", "vertical", "torus", "mobius", "klein", "edges", "progressive"):
        raise ValueError("warp_mode must be one of: none, horizontal, vertical, torus, mobius, klein, edges, progressive")
    if merged.get("warp_count") is not None and int(merged["warp_count"]) < 0:
        raise ValueError("warp_count must be >= 0 or null")
    if merged.get("warp_step") is not None and int(merged["warp_step"]) < 1:
        raise ValueError("warp_step must be >= 1")
    if str(merged.get("link_mode", "none")).lower() not in ("none", "pairs", "chain", "loop", "multi_loop", "single_line"):
        raise ValueError("link_mode must be one of: none, pairs, chain, loop, multi_loop, single_line")
    if merged.get("link_count") is not None and int(merged["link_count"]) < 0:
        raise ValueError("link_count must be >= 0 or null")

    solver_val = str(merged.get("solver", "auto")).lower()
    if solver_val == "backtrack":
        merged["solver"] = "dfs"
    elif solver_val not in ("auto", "dfs", "sat", "cpsat"):
        raise ValueError("solver must be one of: auto, dfs, backtrack, sat, cpsat")

    workers = merged.get("workers")
    if workers is not None and int(workers) < 1:
        raise ValueError("workers must be >= 1 or auto/null")

    return merged


def main() -> None:
    install_signal_handlers()

    if len(sys.argv) > 1 and sys.argv[1] not in ("-h", "--help"):
        from openflow.cli import format_legacy_equivalent_command

        _, pretty = format_legacy_equivalent_command(sys.argv[1:])
        print(
            f"DEPRECATION WARNING: Direct flat-flag invocation is deprecated; use:\n  {pretty}",
            file=sys.stderr,
        )

    parser = build_parser()
    args = parser.parse_args()

    setup_logging(bool(args.debug))
    if args.check:
        sys.exit(check_levels_file(args.check))

    try:
        cfg = apply_cli_overrides(load_config(args.config), args)
    except (FileNotFoundError, ValueError) as exc:
        logger.error("%s", exc)
        sys.exit(1)

    setup_logging(bool(cfg.get("debug", False)))
    logger.debug("Loaded config from %s", Path(args.config).resolve())

    existing: list[dict] = []
    existing_keys: set[str] = set()
    out_path = cfg.get("output_file")
    if out_path:
        out_p = Path(out_path)
        if out_p.is_file():
            try:
                loaded = load_levels_file(out_p)
                if isinstance(loaded, list):
                    existing = loaded
                    rows = int(cfg["rows"])
                    cols = int(cfg["cols"])
                    fill_all = bool(cfg.get("fill_all", True))
                    nst = bool(cfg.get("forbid_self_touch", True))
                    min_pl = int(cfg.get("min_path_len", 3))
                    cmin, cmax = parse_color_range(
                        cfg.get("num_colors", "auto"), rows, cols, fill_all, min_pl
                    )
                    need_seed = args.reseed_cache
                    if not need_seed and cfg.get("use_cache", True) and cfg.get("cache_file") is not None:
                        pack_id = normalize_pack_id(out_p)
                        tmp_cache = SQLiteCache(cfg.get("cache_file") or "auto")
                        try:
                            need_seed = tmp_cache.count_emitted_keys(pack_id) == 0
                        finally:
                            tmp_cache.close()
                    elif not cfg.get("use_cache", True):
                        need_seed = True

                    if need_seed:
                        skipped_other_rules = 0
                        for item in existing:
                            if not (isinstance(item, dict) and "puzzle" in item):
                                continue
                            it_rows = int(item.get("rows", -1))
                            it_cols = int(item.get("cols", -1))
                            it_fill = bool(item.get("fill_all", True))
                            it_nst = bool(item.get("forbid_self_touch", True))
                            if (it_rows, it_cols, it_fill, it_nst) != (rows, cols, fill_all, nst):
                                skipped_other_rules += 1
                                continue
                            raw_nc = item.get("num_colors")
                            it_nc = int(raw_nc) if raw_nc is not None else len(
                                {v for row in item["puzzle"] for v in row if v >= 0}
                            )
                            if not (cmin <= it_nc <= cmax):
                                skipped_other_rules += 1
                                continue
                            existing_keys.add(level_dedupe_key(item))
                        logger.debug(
                            "Hashed %d matching existing level(s) for emitted_keys seed (skipped %d from other rules/sizes).",
                            len(existing_keys),
                            skipped_other_rules,
                        )
                    else:
                        logger.debug("Skipped re-hashing %d existing level(s) (SQLite emitted_keys already populated).", len(existing))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Could not read existing %s (%s); backing up.", out_p.resolve(), exc)
                out_p.replace(out_p.with_name(f"{out_p.name}.bak"))

    if args.fill_to is not None:
        if args.fill_to < 0:
            logger.error("--fill-to must be >= 0")
            sys.exit(2)
        rows = int(cfg["rows"])
        cols = int(cfg["cols"])
        fill_all = bool(cfg.get("fill_all", True))
        nst = bool(cfg.get("forbid_self_touch", True))
        min_pl = int(cfg.get("min_path_len", 3))
        cmin, cmax = parse_color_range(cfg.get("num_colors", "auto"), rows, cols, fill_all, min_pl)
        match_count = 0
        for item in existing:
            if not (isinstance(item, dict) and "puzzle" in item):
                continue
            if (
                int(item.get("rows", -1)),
                int(item.get("cols", -1)),
                bool(item.get("fill_all", True)),
                bool(item.get("forbid_self_touch", True)),
            ) != (rows, cols, fill_all, nst):
                continue
            raw_nc = item.get("num_colors")
            it_nc = int(raw_nc) if raw_nc is not None else len(
                {v for row in item["puzzle"] for v in row if v >= 0}
            )
            if cmin <= it_nc <= cmax:
                match_count += 1
        needed = max(0, args.fill_to - match_count)
        logger.info(
            "fill-to=%d: found %d matching existing level(s), generating %d more.",
            args.fill_to,
            match_count,
            needed,
        )
        cfg["num_levels"] = needed

    try:
        levels = generate_levels(
            cfg,
            existing_keys=existing_keys,
            ignore_cache_accepted=args.ignore_cache_accepted,
        )
    except RuntimeError as exc:
        logger.error("%s", exc)
        sys.exit(1)
    print(
        f"Generated {len(levels)}/{cfg.get('num_levels', 1)} level(s) "
        f"({cfg['rows']}x{cfg['cols']}, colors={cfg.get('num_colors', 'auto')}, "
        f"uniqueness={cfg.get('uniqueness', 'any')})\n"
    )

    if out_path and (levels or not stop_requested):
        out_p = Path(out_path)
        combined = existing + levels
        for idx, item in enumerate(combined, 1):
            if isinstance(item, dict):
                item["level"] = idx
        save_levels_file(out_p, combined)
        logger.info("Saved %d total level(s) to %s", len(combined), out_p.resolve())


if __name__ == "__main__":
    main()
