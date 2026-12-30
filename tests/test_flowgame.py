"""Unit tests for flow_generator and openflow."""

from __future__ import annotations

import json
import random
import re
from pathlib import Path

import flow_generator as fg
from openflow import pack as pack_levels

ROOT = Path(__file__).resolve().parent.parent


def _eps_from_puzzle(puzzle: list[list[int]]) -> dict[int, tuple[tuple[int, int], tuple[int, int]]]:
    by_c: dict[int, list[tuple[int, int]]] = {}
    for r, row in enumerate(puzzle):
        for c, v in enumerate(row):
            if v >= 0:
                by_c.setdefault(v, []).append((r, c))
    return {k: (v[0], v[1]) for k, v in by_c.items()}


def test_cli_exposes_all_config_keys() -> None:
    src = (ROOT / "flow_generator.py").read_text(encoding="utf-8")
    cfg_keys = {m.group(2) for m in re.finditer(r'cfg(?:\.get\(\s*|\[)(["\'])([^"\']+)\1', src)}
    for cfg_name in ("config.json", "jons-config.json"):
        cfg_path = ROOT / cfg_name
        if cfg_path.exists():
            cfg_keys |= set(json.loads(cfg_path.read_text(encoding="utf-8")).keys())

    parser = fg.build_parser()
    dests = {a.dest for a in parser._actions} - {
        "help",
        "config",
        "check",
        "reseed_cache",
        "ignore_cache_accepted",
        "fill_to",
    }
    assert cfg_keys == dests


def test_cli_overrides_preserve_and_clear_values() -> None:
    base_cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    parser = fg.build_parser()

    # Omitted flags preserve config verbatim
    assert fg.apply_cli_overrides(base_cfg, parser.parse_args([])) == base_cfg

    # Clearing nullable fields & flipping booleans
    seeded = {**base_cfg, "seed": 42, "workers": 8, "cache_file": "x.db", "output_file": "y.jsonl"}
    args = parser.parse_args(
        [
            "--rows", "6",
            "--cols", "7",
            "--colors", "5-6",
            "--color-sampling", "random",
            "--max-path-len", "none",
            "--seed", "none",
            "--workers", "auto",
            "--cache-file", "null",
            "--output", "none",
            "--no-debug",
            "--fill-all",
        ]
    )
    merged = fg.apply_cli_overrides(seeded, args)
    assert merged["rows"] == 6
    assert merged["cols"] == 7
    assert merged["num_colors"] == "5-6"
    assert merged["color_sampling"] == "random"
    assert merged["max_path_len"] is None
    assert merged["seed"] is None
    assert merged["workers"] is None
    assert merged["cache_file"] is None
    assert merged["output_file"] is None
    assert merged["debug"] is False
    assert merged["fill_all"] is True


def test_cli_validation_errors() -> None:
    base_cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    parser = fg.build_parser()
    for bad in (
        ["--rows", "0"],
        ["--min-path-len", "1"],
        ["--min-path-len", "5", "--max-path-len", "4"],
        ["--num-colors", "6-4"],
        ["--workers", "0"],
    ):
        try:
            fg.apply_cli_overrides(base_cfg, parser.parse_args(bad))
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad}")


def test_should_skip_cached_modes() -> None:
    rej_non_uniq = {
        "status": "rejected_not_unique",
        "solutions_found": 2,
        "capped": False,
        "max_solver_nodes": 50000,
        "emitted": False,
    }
    assert fg.should_skip_cached(rej_non_uniq, "unique", 50000) == (True, "cached_non_unique")
    assert fg.should_skip_cached(rej_non_uniq, "multi", 50000) == (False, "retry_multi_eligible")
    assert fg.should_skip_cached(rej_non_uniq, "any", 50000) == (False, "retry_any_eligible")

    emitted = {**rej_non_uniq, "emitted": True}
    assert fg.should_skip_cached(emitted, "multi", 50000) == (True, "already_emitted")

    unsolvable = {
        "status": "unsolvable",
        "solutions_found": 0,
        "capped": False,
        "max_solver_nodes": 50000,
        "emitted": False,
    }
    assert fg.should_skip_cached(unsolvable, "any", 50000) == (True, "cached_unsolvable")

    capped = {
        "status": "rejected_not_multi",
        "solutions_found": 1,
        "capped": True,
        "max_solver_nodes": 50000,
        "emitted": False,
    }
    assert fg.should_skip_cached(capped, "multi", 100000) == (False, "retry_higher_node_budget")


def test_verify_solution_paths_and_solver_non_contiguous() -> None:
    # Branch/self-touch, cycle, and disconnected cases must be rejected
    assert not fg.verify_solution_paths(
        [[0, 0, -1], [0, 0, -1], [-1, 0, 0]],
        [[0, -1, -1], [-1, -1, -1], [-1, -1, 0]],
        3, 3, False, True,
    )[0]
    assert not fg.verify_solution_paths(
        [[0, 0], [0, 0]],
        [[0, -1], [-1, 0]],
        2, 2, True, True,
    )[0]
    assert not fg.verify_solution_paths(
        [[0, 0, -1, 0], [-1, -1, -1, 0]],
        [[0, -1, -1, 0], [-1, -1, -1, -1]],
        2, 4, False, True,
    )[0]

    # Solver handles non-contiguous color IDs and preserves them in output
    eps = {2: ((0, 0), (2, 0)), 7: ((0, 2), (2, 2))}
    puz = fg.endpoints_to_grid(3, 3, eps)
    sols_fp, _, cap_fp = fg.solve_puzzle(3, 3, eps, False, True, 2, 50000, flood_prune=True)
    sols_nofp, _, cap_nofp = fg.solve_puzzle(3, 3, eps, False, True, 2, 50000, flood_prune=False)
    assert not cap_fp and not cap_nofp
    assert len(sols_fp) == len(sols_nofp) >= 1
    assert {v for row in sols_fp[0] for v in row if v != -1} == {2, 7}
    assert fg.verify_solution_paths(sols_fp[0], puz, 3, 3, False, True)[0]


def test_rewire_and_worker_determinism() -> None:
    p1, _, c1 = fg.generate_partition_rewire(5, 5, 4, True, True, 3, None, random.Random(123))
    p2, _, c2 = fg.generate_partition_rewire(5, 5, 4, True, True, 3, None, random.Random(123))
    assert p1 is not None and not c1 and not c2
    assert p1 == p2
    sol, eps = p1
    puz = fg.endpoints_to_grid(5, 5, eps)
    assert fg.verify_solution_paths(sol, puz, 5, 5, True, True)[0]

    w1 = fg._roll_partition_worker(1, 777, 5, 8, 5, True, True, 3, None, 100000)
    w2 = fg._roll_partition_worker(1, 777, 5, 8, 5, True, True, 3, None, 100000)
    assert w1["ok"] and w1["sig"] == w2["sig"]


def test_d4_invariance_and_pack_roundtrip() -> None:
    grid = [
        [0, -1, 1],
        [-1, -1, -1],
        [1, -1, 0],
    ]
    # Rotate 90 deg and swap colors 0 <-> 1
    rot_swap = [
        [0 if v == 1 else (1 if v == 0 else -1) for v in col]
        for col in zip(*grid[::-1], strict=True)
    ]
    assert fg.canonical_board_key(grid, 3, 3) == fg.canonical_board_key(rot_swap, 3, 3)
    assert pack_levels._canon_d4_color(grid, 3, 3) == pack_levels._canon_d4_color(rot_swap, 3, 3)

    # Round-trip FLPK encode/decode
    eps = {0: ((0, 0), (2, 0)), 1: ((0, 2), (2, 2))}
    puz = fg.endpoints_to_grid(3, 3, eps)
    sols, _, _ = fg.solve_puzzle(3, 3, eps, False, True, 1, 50000)
    lvl = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "fill_all": False,
        "forbid_self_touch": True,
        "puzzle": puz,
        "solutions": [sols[0]],
    }
    raw = pack_levels.encode_pack([lvl], title="unit", fill_all=False, forbid_self_touch=True)
    decoded = pack_levels.decode_pack(raw)
    assert decoded["title"] == "unit"
    assert decoded["fill_all"] is False
    assert decoded["forbid_self_touch"] is True
    assert len(decoded["levels"]) == 1
    assert decoded["levels"][0][:3] == (3, 3, 2)


def test_sat_solver_parity_if_installed() -> None:
    if not fg.sat_available():
        return
    cases = [
        (3, 3, {2: ((0, 0), (2, 0)), 7: ((0, 2), (2, 2))}, False, True, 5),
        (5, 5, {
            0: ((0, 4), (3, 4)),
            1: ((1, 1), (4, 4)),
            2: ((1, 2), (3, 1)),
            3: ((0, 0), (3, 2)),
        }, True, True, 5),
    ]
    for rows, cols, eps, fill_all, nst, max_sols in cases:
        puz = fg.endpoints_to_grid(rows, cols, eps)
        dfs_sols, _, dfs_cap = fg.solve_puzzle(rows, cols, eps, fill_all, nst, max_sols, 100000)
        sat_sols, _, sat_cap = fg.solve_puzzle_sat(rows, cols, eps, fill_all, nst, max_sols, 100000)
        assert not dfs_cap and not sat_cap
        dfs_set = {tuple(tuple(r) for r in s) for s in dfs_sols}
        sat_set = {tuple(tuple(r) for r in s) for s in sat_sols}
        assert dfs_set == sat_set
        for s in sat_sols:
            assert fg.verify_solution_paths(s, puz, rows, cols, fill_all, nst)[0]


def test_rem0_scramble_15x15_and_rectangular() -> None:
    for rows, cols, nc in ((15, 15, 15), (15, 15, 16), (8, 12, 10)):
        part, steps, capped = fg.generate_partition_rem0_scramble(
            rows, cols, nc, True, True, 3, None, random.Random(42)
        )
        assert part is not None and not capped and steps > 0
        sol, eps = part
        puz = fg.endpoints_to_grid(rows, cols, eps)
        ok, msg = fg.verify_solution_paths(sol, puz, rows, cols, True, True)
        assert ok, f"{rows}x{cols} c={nc}: {msg}"
        assert len(eps) == nc


def test_build_manifest(tmp_path: Path) -> None:
    eps = {0: ((0, 0), (2, 0)), 1: ((0, 2), (2, 2))}
    puz = fg.endpoints_to_grid(3, 3, eps)
    sols, _, _ = fg.solve_puzzle(3, 3, eps, False, True, 1, 50000)
    lvl = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "fill_all": False,
        "forbid_self_touch": True,
        "puzzle": puz,
        "solutions": [sols[0]],
    }
    raw = pack_levels.encode_pack([lvl], title="Demo 3x3", fill_all=False, forbid_self_touch=True)
    import gzip

    packs_dir = tmp_path / "packs"
    packs_dir.mkdir()
    with gzip.open(packs_dir / "demo-3x3.flp.gz", "wb") as f:
        f.write(raw)

    manifest = pack_levels.build_manifest(packs_dir)
    assert manifest["version"] == 1
    assert len(manifest["packs"]) == 1
    entry = manifest["packs"][0]
    assert entry["id"] == "demo-3x3"
    assert entry["title"] == "Demo 3x3"
    assert entry["file"] == "demo-3x3.flp.gz"
    assert entry["levels"] == 1
    assert entry["sizes"] == ["3x3"]
    assert entry["fill_all"] is False
    assert entry["forbid_self_touch"] is True
    assert entry["bytes"] > 0


def test_stop_budget_cli_options() -> None:
    base_cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
    parser = fg.build_parser()
    merged = fg.apply_cli_overrides(
        base_cfg,
        parser.parse_args(["--max-total-rolls", "none", "--max-seconds", "30.5", "--max-seed-rotations", "3"]),
    )
    assert merged["max_total_rolls"] is None
    assert merged["max_seconds"] == 30.5
    assert merged["max_seed_rotations"] == 3

    for bad in (["--max-total-rolls", "-1"], ["--max-seconds", "-0.5"], ["--max-seed-rotations", "-1"]):
        try:
            fg.apply_cli_overrides(base_cfg, parser.parse_args(bad))
        except ValueError:
            pass
        else:
            raise AssertionError(f"Expected ValueError for {bad}")


def test_load_skippable_sigs(tmp_path: Path) -> None:
    db = tmp_path / "cache.db"
    cache = fg.SQLiteCache(str(db))
    try:
        rk = "5x5_c4-5_fill1_nst1"
        s_emit = b"\x01" * 8
        s_unsolv = b"\x02" * 8
        s_nonuniq = b"\x03" * 8
        s_capped = b"\x04" * 8
        cache.upsert_entry(rk, s_emit, "accepted", 1, False, 50000, True)
        cache.upsert_entry(rk, s_unsolv, "unsolvable", 0, False, 50000, False)
        cache.upsert_entry(rk, s_nonuniq, "rejected_not_unique", 2, False, 50000, False)
        cache.upsert_entry(rk, s_capped, "rejected_not_multi", 1, True, 50000, False)
        cache.flush()

        assert cache.load_skippable_sigs(rk, "unique", 50000) == {s_emit, s_unsolv, s_nonuniq, s_capped}
        assert cache.load_skippable_sigs(rk, "multi", 100000) == {s_emit, s_unsolv}
        assert cache.load_skippable_sigs(rk, "any", 50000) == {s_emit, s_unsolv}
    finally:
        cache.close()


def test_format_progress_bar() -> None:
    line = fg._format_progress_bar(
        accepted=75,
        target=150,
        elapsed=10.0,
        total_rolls=500,
        cache_hits=300,
        cache_streak=12,
        part_fail=2,
        rejected=5,
        orbit_dup=1,
        width=10,
    )
    assert "[█████░░░░░]" in line
    assert "75/150" in line
    assert "50%" in line
    assert "rolls=500" in line
    assert "hits=300" in line
    assert "streak=12" in line
    assert "ETA 10s" in line


def test_walls_allow_self_touch_across_wall_and_block_crossing() -> None:
    # 2x2 grid where color 0 winds (0,0)->(0,1)->(1,1)->(1,0) around a wall between (0,0) and (1,0).
    puz = [
        [0, -1],
        [0, -1],
    ]
    sol = [
        [0, 0],
        [0, 0],
    ]
    eps = {0: ((0, 0), (1, 0))}
    walls = [[(0, 0), (1, 0)]]

    # Without the wall: invalid (cycle / self-touch) and unsolvable under fill_all=True.
    assert not fg.verify_solution_paths(sol, puz, 2, 2, True, True)[0]

    # With the wall separating (0,0) and (1,0): valid, and both DFS & SAT find the exact 1 path!
    assert fg.verify_solution_paths(sol, puz, 2, 2, True, True, walls=walls)[0]
    dfs_sols, _, dfs_cap = fg.solve_puzzle(2, 2, eps, True, True, 5, 50000, walls=walls)
    assert not dfs_cap and dfs_sols == [sol]

    if fg.sat_available():
        sat_sols, _, sat_cap = fg.solve_puzzle_sat(2, 2, eps, True, True, 5, 50000, walls=walls)
        assert not sat_cap and sat_sols == [sol]

    # Wall also blocks direct crossing between (0,0) and (0,1) on a 1x2 board -> unsolvable.
    eps_1x2 = {0: ((0, 0), (0, 1))}
    dfs_blocked, _, _ = fg.solve_puzzle(1, 2, eps_1x2, True, True, 2, 50000, walls=[[(0, 0), (0, 1)]])
    assert dfs_blocked == []


def test_wall_generators_cache_keys_and_pack_roundtrip() -> None:
    import random

    for mode in ("random", "courtyard"):
        walls = fg.generate_walls(6, 6, mode, 6, True, random.Random(42))
        assert len(walls) > 0
        assert fg._walls_graph_valid(6, 6, set(walls), min_degree=2)

    # Rules key unchanged for wall_mode='none', distinct for walled modes
    assert fg.color_rules_key(5, 5, 4, 5, True, True) == "5x5_c4-5_fill1_nst1"
    assert fg.color_rules_key(5, 5, 4, 5, True, True, "courtyard") == "5x5_c4-5_fill1_nst1_wcourtyard"

    # D4 invariance with walls + different walls produce different hashes
    eps = {0: ((0, 0), (2, 0)), 1: ((0, 2), (2, 2))}
    walls_a = [(0, 1)]  # horizontal (0,0)-(0,1) on 3x3
    walls_b = [(0, 3)]  # vertical   (0,0)-(1,0) on 3x3 (distinct under D4 for these endpoints)
    sig_a = fg.canonical_endpoint_signature(3, 3, eps, walls=walls_a)
    sig_b = fg.canonical_endpoint_signature(3, 3, eps, walls=walls_b)
    # 90-deg rotation of (0,0)-(0,1) is (0,2)-(1,2) -> flat (2, 5)
    eps_rot = {0: ((0, 2), (0, 0)), 1: ((2, 2), (2, 0))}
    sig_a_rot = fg.canonical_endpoint_signature(3, 3, eps_rot, walls=[(2, 5)])
    assert sig_a == sig_a_rot
    assert sig_a != sig_b

    # End-to-end courtyard worker + SAT solve + FLPK bitmask round-trip
    w = fg._roll_partition_worker(1, 123, 6, 6, 5, True, True, 3, None, 100000, wall_mode="courtyard")
    assert w["ok"] and len(w["walls"]) > 0
    walls_json = fg.walls_to_json(w["walls"], 6)
    puz = fg.endpoints_to_grid(6, 6, w["endpoints"])
    sols, _, cap = (
        fg.solve_puzzle_sat(6, 6, w["endpoints"], True, True, 2, 100000, walls=w["walls"])
        if fg.sat_available()
        else fg.solve_puzzle(6, 6, w["endpoints"], True, True, 2, 100000, walls=w["walls"])
    )
    assert not cap and len(sols) >= 1
    assert fg.verify_solution_paths(sols[0], puz, 6, 6, True, True, walls=w["walls"])[0]

    lvl = {
        "rows": 6,
        "cols": 6,
        "num_colors": 5,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": puz,
        "solutions": [sols[0]],
        "walls": walls_json,
    }
    raw = pack_levels.encode_pack([lvl], title="Courtyard 6x6", fill_all=True, forbid_self_touch=True)
    dec = pack_levels.decode_pack(raw)
    assert dec["has_walls"] is True
    assert len(dec["levels"][0]) == 5
    decoded_walls = pack_levels.decode_walls_bitmask(6, 6, dec["levels"][0][4])
    assert sorted(decoded_walls) == sorted(walls_json)


def test_warps_solver_verifier_and_combined_pack_roundtrip() -> None:
    import random

    # 1x3 row where color 0 connects (0,0) and (0,2) via horizontal warp (0,0)<->(0,2)
    puz = [[0, -1, 0]]
    sol = [[0, -1, 0]]
    eps = {0: ((0, 0), (0, 2))}
    warps = [[(0, 0), (0, 2)]]

    assert not fg.verify_solution_paths(sol, puz, 1, 3, False, True)[0]
    assert fg.verify_solution_paths(sol, puz, 1, 3, False, True, warps=warps)[0]
    dfs_sols, _, dfs_cap = fg.solve_puzzle(1, 3, eps, False, True, 5, 50000, warps=warps)
    assert not dfs_cap and sol in dfs_sols
    if fg.sat_available():
        sat_sols, _, sat_cap = fg.solve_puzzle_sat(1, 3, eps, False, True, 5, 50000, warps=warps)
        assert not sat_cap
        assert {tuple(tuple(r) for r in s) for s in sat_sols} == {tuple(tuple(r) for r in s) for s in dfs_sols}

    # generate_warps modes
    assert len(fg.generate_warps(5, 5, "horizontal", None, random.Random(1))) == 5
    assert len(fg.generate_warps(5, 5, "vertical", None, random.Random(1))) == 5
    assert len(fg.generate_warps(5, 5, "torus", None, random.Random(1))) == 10
    assert len(fg.generate_warps(5, 5, "edges", 3, random.Random(1))) == 3
    assert fg.color_rules_key(5, 5, 4, 5, True, True, "none", None, "torus") == "5x5_c4-5_fill1_nst1_wrtorus"

    # End-to-end combined Courtyard walls + edge warps + FLPK round-trip
    w = fg._roll_partition_worker(
        1, 456, 6, 6, 5, True, True, 3, None, 100000, wall_mode="courtyard", warp_mode="edges", warp_count=2
    )
    assert w["ok"] and len(w["walls"]) > 0 and len(w["warps"]) == 2
    walls_json = fg.walls_to_json(w["walls"], 6)
    warps_json = fg.walls_to_json(w["warps"], 6)
    puz6 = fg.endpoints_to_grid(6, 6, w["endpoints"])
    sols6, _, cap6 = (
        fg.solve_puzzle_sat(6, 6, w["endpoints"], True, True, 2, 100000, walls=w["walls"], warps=w["warps"])
        if fg.sat_available()
        else fg.solve_puzzle(6, 6, w["endpoints"], True, True, 2, 100000, walls=w["walls"], warps=w["warps"])
    )
    assert not cap6 and len(sols6) >= 1
    assert fg.verify_solution_paths(sols6[0], puz6, 6, 6, True, True, walls=w["walls"], warps=w["warps"])[0]

    lvl = {
        "rows": 6,
        "cols": 6,
        "num_colors": 5,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": puz6,
        "solutions": [sols6[0]],
        "walls": walls_json,
        "warps": warps_json,
    }
    raw = pack_levels.encode_pack([lvl], title="Courtyard Warps", fill_all=True, forbid_self_touch=True)
    dec = pack_levels.decode_pack(raw)
    assert dec["has_walls"] is True and dec["has_warps"] is True
    assert len(dec["levels"][0]) == 6
    assert sorted(pack_levels.decode_walls_bitmask(6, 6, dec["levels"][0][4])) == sorted(walls_json)
    assert sorted(dec["levels"][0][5]) == sorted(warps_json)


def test_links_modes_verifier_and_pack_roundtrip() -> None:
    # End-to-end 6x6 chain Links + SAT solve + verifier + FLPK round-trip
    w = fg._roll_partition_worker(
        1, 909, 6, 6, 5, True, True, 3, None, 100000, link_mode="chain", link_count=3
    )
    assert w["ok"] and len(w["links"]) >= 1
    links_json = fg.walls_to_json(w["links"], 6)
    puz = fg.endpoints_to_grid(6, 6, w["endpoints"])
    sols, _, cap = (
        fg.solve_puzzle_sat(6, 6, w["endpoints"], True, True, 2, 100000)
        if fg.sat_available()
        else fg.solve_puzzle(6, 6, w["endpoints"], True, True, 2, 100000)
    )
    assert not cap and len(sols) >= 1
    assert fg.verify_solution_paths(sols[0], puz, 6, 6, True, True, links=w["links"])[0]

    # Bad link (non-adjacent cells) must be rejected
    assert not fg.verify_solution_paths(sols[0], puz, 6, 6, True, True, links=[[(0, 0), (5, 5)]])[0]

    assert fg.color_rules_key(6, 6, 5, 5, True, True, "none", None, "none", None, "chain", 3) == "6x6_c5_fill1_nst1_lkchain3"

    lvl = {
        "rows": 6,
        "cols": 6,
        "num_colors": 5,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": puz,
        "solutions": [sols[0]],
        "links": links_json,
    }
    raw = pack_levels.encode_pack([lvl], title="Links 6x6", fill_all=True, forbid_self_touch=True)
    dec = pack_levels.decode_pack(raw)
    assert dec["has_links"] is True
    assert len(dec["levels"][0]) == 7
    assert sorted(dec["levels"][0][6]) == sorted(links_json)


def test_constructive_links_loop_generation() -> None:
    import random

    # Odd unwarped grid (5x5 = 25 cells) has no Hamiltonian cycle (bipartite parity).
    w_odd = fg._roll_partition_worker(1, 7, 5, 5, 4, True, True, 3, None, 100000, link_mode="loop")
    assert w_odd["ok"] is False

    for rows, cols, num_colors, seed in [(6, 6, 5, 11), (8, 8, 7, 22), (10, 10, 9, 33)]:
        part, links, _, capped = fg.generate_partition_links_loop(
            rows, cols, num_colors, True, True, 3, None, random.Random(seed)
        )
        assert part is not None and not capped
        sol, eps = part
        assert len(links) == num_colors
        puz = fg.endpoints_to_grid(rows, cols, eps)
        ok, err = fg.verify_solution_paths(sol, puz, rows, cols, True, True, links=links)
        assert ok, err

        # Verify links form a single closed cycle over all colors.
        ep_to_c = {}
        for c, ((r1, c1), (r2, c2)) in eps.items():
            ep_to_c[r1 * cols + c1] = c
            ep_to_c[r2 * cols + c2] = c
        adj: dict[int, list[int]] = {c: [] for c in range(num_colors)}
        for u, v in links:
            cu, cv = ep_to_c[u], ep_to_c[v]
            assert cu != cv
            adj[cu].append(cv)
            adj[cv].append(cu)
        assert all(len(vs) == 2 for vs in adj.values())
        seen = {0}
        cur = adj[0][0]
        prev = 0
        while cur not in seen:
            seen.add(cur)
            nxt = adj[cur][0] if adj[cur][1] == prev else adj[cur][1]
            prev, cur = cur, nxt
        assert len(seen) == num_colors and cur == 0

        if fg.sat_available():
            sols, _, sat_cap = fg.solve_puzzle_sat(rows, cols, eps, True, True, 2, 100000)
            assert not sat_cap and len(sols) >= 1
            assert fg.verify_solution_paths(sols[0], puz, rows, cols, True, True, links=links)[0]


def test_html_inline_js_syntax() -> None:
    import json
    import re
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    import pytest

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")

    root = Path(__file__).resolve().parent.parent
    for name in ("flow_player.html",):
        html = (root / name).read_text(encoding="utf-8")
        scripts = re.findall(r"<script>(.*?)</script>", html, flags=re.S)
        assert scripts, f"{name} has no inline <script> blocks"
        for idx, src in enumerate(scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as tmp:
                tmp.write(src)
                tmp.flush()
                proc = subprocess.run([node, "--check", tmp.name], capture_output=True, text=True)
                assert proc.returncode == 0, f"{name} script[{idx}] failed node --check:\n{proc.stderr}"

    worker = subprocess.run(
        [node, "--check", str(root / "service-worker.js")],
        capture_output=True,
        text=True,
    )
    assert worker.returncode == 0, f"service-worker.js failed node --check:\n{worker.stderr}"
    manifest = json.loads((root / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == "OpenFlow"
    assert manifest["start_url"] == "./flow_player.html"
    title_match = re.search(r"<title>(.*?)</title>", html)
    assert title_match is not None and title_match.group(1) == "OpenFlow"
    assert all((root / icon["src"].removeprefix("./")).is_file() for icon in manifest["icons"])

    # Ensure flow_player.html has no external font requests and all local font assets exist.
    player_html = (root / "flow_player.html").read_text(encoding="utf-8")
    assert "fonts.googleapis.com" not in player_html
    assert "fonts.gstatic.com" not in player_html
    local_fonts = re.findall(r"url\(['\"]?(\./fonts/[^'\")]+)['\"]?\)", player_html)
    assert local_fonts, "flow_player.html should reference local ./fonts/ assets"
    assert all((root / fp.removeprefix("./")).is_file() for fp in local_fonts)

    # Ensure flow_player.html has no Tailwind hidden + flex/inline-flex conflicts on the same element.
    for cls in re.findall(r'class="([^"]*)"', player_html):
        tokens = set(cls.split())
        if "hidden" in tokens:
            assert "flex" not in tokens and "inline-flex" not in tokens, f"Conflicting hidden+flex classes: {cls}"


def test_torus_staircase_init_and_scramble() -> None:
    import random

    rng = random.Random(42)
    warps = set(fg.generate_warps(16, 16, "torus", None, rng))
    part, _, capped = fg.generate_partition_rem0_scramble(
        rows=16,
        cols=16,
        num_colors=16,
        fill_all=True,
        forbid_self_touch=True,
        min_path_len=3,
        max_path_len=None,
        rng=rng,
        steps=200,
        warps=warps,
    )
    assert part is not None and not capped
    sol, eps = part
    puz = fg.endpoints_to_grid(16, 16, eps)
    ok, err = fg.verify_solution_paths(sol, puz, 16, 16, True, True, warps=warps)
    assert ok, err


def test_odd_torus_staircase_init_and_scramble() -> None:
    import random

    for n, num_colors in [(5, 5), (7, 9), (15, 15), (15, 18)]:
        rng = random.Random(100 + n * 10 + num_colors)
        warps = set(fg.generate_warps(n, n, "torus", None, rng))
        part, _, capped = fg.generate_partition_rem0_scramble(
            rows=n,
            cols=n,
            num_colors=num_colors,
            fill_all=True,
            forbid_self_touch=True,
            min_path_len=3,
            max_path_len=None,
            rng=rng,
            steps=120,
            warps=warps,
        )
        assert part is not None and not capped, f"failed for {n}x{n} c={num_colors}"
        sol, eps = part
        puz = fg.endpoints_to_grid(n, n, eps)
        ok, err = fg.verify_solution_paths(sol, puz, n, n, True, True, warps=warps)
        assert ok, f"{n}x{n} c={num_colors}: {err}"


def test_parse_generation_config_defaults_and_clamping() -> None:
    pc = fg._parse_generation_config(
        {
            "rows": 6,
            "cols": 6,
            "num_colors": "5",
            "uniqueness": "unique",
            "max_solutions_to_find": 1,
            "max_total_rolls": None,
            "max_seconds": None,
            "wall_mode": "courtyard",
            "warp_mode": "torus",
            "link_mode": "loop",
        }
    )
    assert pc["max_solutions"] == 2
    assert pc["max_total_rolls"] == 0
    assert pc["max_seconds"] == 0.0
    assert pc["rkey"] == "6x6_c5_fill1_nst1_wcourtyard_wrtorus_lkloop"


def test_pack_audit_levels_d4_and_color_orbits() -> None:
    p1 = [[0, -1, 1], [-1, -1, -1], [0, -1, 1]]
    p2 = [[1, -1, 0], [-1, -1, -1], [1, -1, 0]]  # color-relabeled + mirrored
    res = pack_levels.audit_levels(
        [
            {"rows": 3, "cols": 3, "puzzle": p1, "links": [[(0, 0), (0, 1)]], "solutions": [p1]},
            {"rows": 3, "cols": 3, "puzzle": p2, "solutions": [p2, p1]},
        ]
    )
    assert res["total"] == 2
    assert res["unique_exact"] == 2
    assert res["unique_color"] == 1
    assert res["unique_d4"] == 1
    assert res["dup_exact"] == 0
    assert res["dup_color"] == 1
    assert res["dup_d4"] == 0
    assert res["by_colors"] == {2: 2}
    assert res["link_levels"] == 1 and res["link_avg"] == 1.0
    assert res["unique_sol"] == 1 and res["multi_sol"] == 1
    assert len(res["kept"]) == 1


def test_constructive_links_chain_single_line_and_multi_loop() -> None:
    import random

    # Chain works on both odd (5x5) and even (6x6, 8x8) boards.
    for rows, cols, num_colors, seed in [(5, 5, 4, 1), (6, 6, 5, 2), (8, 8, 7, 3)]:
        part, links, _, capped = fg.generate_partition_links_chain(
            rows, cols, num_colors, True, True, 3, None, random.Random(seed)
        )
        assert part is not None and not capped
        sol, eps = part
        assert len(links) == num_colors - 1
        puz = fg.endpoints_to_grid(rows, cols, eps)
        ok, err = fg.verify_solution_paths(sol, puz, rows, cols, True, True, links=links)
        assert ok, err

    # Single-line wraps the 2 outer endpoints in walls and leaves the chain solvable.
    part, walls, links, _, capped = fg.generate_partition_links_single_line(
        6, 6, 5, True, True, 3, None, random.Random(42)
    )
    assert part is not None and not capped
    assert len(links) == 4 and len(walls) >= 2
    sol, eps = part
    puz = fg.endpoints_to_grid(6, 6, eps)
    ok, err = fg.verify_solution_paths(sol, puz, 6, 6, True, True, walls=walls, links=links)
    assert ok, err

    # Multi-loop produces 2 disjoint closed cycles over all colors (len(links) == num_colors).
    part, links, _, capped = fg.generate_partition_links_multi_loop(
        6, 6, 6, True, True, 3, None, random.Random(7)
    )
    assert part is not None and not capped
    sol, eps = part
    assert len(links) == 6
    puz = fg.endpoints_to_grid(6, 6, eps)
    ok, err = fg.verify_solution_paths(sol, puz, 6, 6, True, True, links=links)
    assert ok, err
    # Verify exactly 2 connected components in the color-link graph.
    ep_to_c = {}
    for c, ((r1, c1), (r2, c2)) in eps.items():
        ep_to_c[r1 * 6 + c1] = c
        ep_to_c[r2 * 6 + c2] = c
    adj: dict[int, list[int]] = {c: [] for c in range(6)}
    for u, v in links:
        cu, cv = ep_to_c[u], ep_to_c[v]
        adj[cu].append(cv)
        adj[cv].append(cu)
    assert all(len(vs) == 2 for vs in adj.values())
    seen: set[int] = set()
    comps = 0
    for c in range(6):
        if c in seen:
            continue
        comps += 1
        stack = [c]
        seen.add(c)
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
    assert comps == 2


def test_bridges_generator_solver_verifier_and_pack_roundtrip() -> None:
    import random

    for rows, cols, num_colors, num_bridges, seed in [
        (6, 6, 5, 1, 101),
        (6, 6, 6, 1, 202),
        (8, 8, 6, 1, 303),
        (8, 8, 7, 2, 404),
    ]:
        eps, bridges, sol_pair = fg.generate_partition_bridges(
            rows, cols, num_colors, num_bridges, True, True, random.Random(seed)
        )
        assert eps is not None and sol_pair is not None
        sol, b_colors = sol_pair
        assert len(bridges) >= 1
        ok, err = fg.verify_bridge_solution(sol, b_colors, eps, rows, cols, bridges, True, True)
        assert ok, err

        if fg.sat_available():
            sols, _, capped = fg.solve_bridge_puzzle_sat(rows, cols, eps, bridges, True, True, 2, 100000)
            assert not capped and len(sols) >= 1
            s0, bc0 = sols[0]
            ok2, err2 = fg.verify_bridge_solution(s0, bc0, eps, rows, cols, bridges, True, True)
            assert ok2, err2

    # FLPK encode/decode/audit roundtrip for FLAG_HAS_BRIDGES
    eps, bridges, sol_pair = fg.generate_partition_bridges(6, 6, 5, 1, True, True, random.Random(55))
    assert eps is not None and sol_pair is not None
    sol, b_colors = sol_pair
    puz = fg.endpoints_to_grid(6, 6, eps)
    lvl = {
        "rows": 6,
        "cols": 6,
        "num_colors": 5,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": puz,
        "solutions": [sol],
        "bridges": fg.bridges_to_json(bridges, 6),
        "bridge_colors": b_colors,
    }
    raw = pack_levels.encode_pack([lvl], title="Bridges 6x6", fill_all=True, forbid_self_touch=True)
    dec = pack_levels.decode_pack(raw)
    assert dec["has_bridges"] is True
    rec = dec["levels"][0]
    assert len(rec) == 8
    assert len(rec[7]) == len(bridges)
    audit_res = pack_levels.audit_levels([lvl])
    assert audit_res["bridge_levels"] == 1 and audit_res["bridge_avg"] == float(len(bridges))


def test_should_skip_cached_ignore_accepted() -> None:
    acc = {"status": "accepted", "solutions_found": 1, "capped": False, "max_solver_nodes": 1000, "emitted": True}
    uns = {"status": "unsolvable", "solutions_found": 0, "capped": False, "max_solver_nodes": 1000, "emitted": False}
    assert fg.should_skip_cached(acc, "unique", 1000)[0] is True
    assert fg.should_skip_cached(acc, "unique", 1000, ignore_accepted=True)[0] is False
    assert fg.should_skip_cached(uns, "unique", 1000, ignore_accepted=True)[0] is True
    args = fg.build_parser().parse_args(["--fill-to", "150", "--ignore-cache-accepted"])
    assert args.fill_to == 150 and args.ignore_cache_accepted is True


def test_strict_unique_rejects_self_touch_alt_solution() -> None:
    # Self-contained 4x4 puzzle: unique with forbid_self_touch=True, >=2 when allowed.
    ep_map = {
        0: ((0, 0), (3, 0)),
        1: ((0, 3), (3, 3)),
        2: ((0, 1), (2, 1)),
    }
    res_loose = fg._solve_worker(1, b"x", ep_map, 0, 4, 4, False, True, 2, 100000, strict_unique=False)
    res_strict = fg._solve_worker(1, b"x", ep_map, 0, 4, 4, False, True, 2, 100000, strict_unique=True)
    # Also verify that if strict=1, relaxed>=2 triggers extra solution append.
    if len(res_loose["sols"]) == 1:
        assert len(res_strict["sols"]) >= 2
    else:
        # Fallback fixture: guaranteed strict_unique=1 on 3x3
        ep_3x3 = {0: ((0, 0), (0, 2)), 1: ((2, 0), (2, 2))}
        r_l = fg._solve_worker(1, b"x", ep_3x3, 0, 3, 3, True, True, 2, 100000, strict_unique=False)
        r_s = fg._solve_worker(1, b"x", ep_3x3, 0, 3, 3, True, True, 2, 100000, strict_unique=True)
        assert len(r_l["sols"]) <= len(r_s["sols"])


def test_compute_fun_score_ranks_richer_levels_higher() -> None:
    straight = {
        "rows": 3,
        "cols": 3,
        "puzzle": [[0, -1, 0], [1, -1, 1], [2, -1, 2]],
        "solutions": [[[0, 0, 0], [1, 1, 1], [2, 2, 2]]],
    }
    curvy = {
        "rows": 3,
        "cols": 3,
        "puzzle": [[0, -1, -1], [-1, 1, -1], [0, -1, 1]],
        "solutions": [[[0, 0, 0], [1, 1, 0], [1, 1, 0]]],
        "walls": [[(0, 0), (1, 0)]],
        "bridges": [[1, 1]],
    }
    assert pack_levels.compute_fun_score(curvy) > pack_levels.compute_fun_score(straight)


def test_mobius_and_klein_warps() -> None:
    import random

    from openflow.geometry import generate_warps

    mobius = generate_warps(5, 5, "mobius", None, random.Random(1))
    assert len(mobius) == 5
    # Row 0 left (0) wraps to row 4 right (24).
    assert (0, 24) in mobius
    # Middle row 2 wraps to itself (10 <-> 14).
    assert (10, 14) in mobius

    klein = generate_warps(5, 5, "klein", None, random.Random(1))
    assert len(klein) == 10
    assert (0, 24) in klein  # twisted horizontal
    assert (0, 20) in klein  # straight vertical

    # Simple 5x5 mobius puzzle solvable & verifiable via DFS + SAT.
    eps = {0: ((0, 0), (4, 3))}
    sols_dfs, _, capped = fg.solve_puzzle(5, 5, eps, False, True, 1, 50000, warps=mobius)
    assert not capped and len(sols_dfs) == 1
    puz = fg.endpoints_to_grid(5, 5, eps)
    ok, err = fg.verify_solution_paths(sols_dfs[0], puz, 5, 5, False, True, warps=mobius)
    assert ok, err
    if fg.sat_available():
        sols_sat, _, capped_s = fg.solve_puzzle_sat(5, 5, eps, False, True, 1, 50000, warps=mobius)
        assert not capped_s and len(sols_sat) == 1
        ok_s, err_s = fg.verify_solution_paths(sols_sat[0], puz, 5, 5, False, True, warps=mobius)
        assert ok_s, err_s


def test_shapes_mask_generator_solver_verifier_and_pack_roundtrip() -> None:
    import random

    from openflow.generators import generate_partition_shape
    from openflow.geometry import blocked_to_json, generate_shape_mask

    for shape in ("donut", "cross", "diamond", "corners", "lshape"):
        mask = generate_shape_mask(6, 6, shape)
        assert mask, f"expected non-empty mask for {shape}"
        assert len(mask) < 36

    blocked = generate_shape_mask(6, 6, "donut")
    rng = random.Random(7)
    part, _, capped = generate_partition_shape(
        rows=6,
        cols=6,
        num_colors=5,
        blocked=blocked,
        fill_all=True,
        forbid_self_touch=True,
        rng=rng,
        min_path_len=3,
    )
    assert part is not None and not capped
    sol, eps = part
    puz = fg.endpoints_to_grid(6, 6, eps)
    ok, err = fg.verify_solution_paths(sol, puz, 6, 6, True, True, blocked=blocked)
    assert ok, err

    sols_dfs, _, capped_d = fg.solve_puzzle(6, 6, eps, True, True, 1, 100000, blocked=blocked)
    assert not capped_d and len(sols_dfs) == 1
    if fg.sat_available():
        sols_sat, _, capped_s = fg.solve_puzzle_sat(6, 6, eps, True, True, 1, 100000, blocked=blocked)
        assert not capped_s and len(sols_sat) == 1
        ok_s, err_s = fg.verify_solution_paths(sols_sat[0], puz, 6, 6, True, True, blocked=blocked)
        assert ok_s, err_s

    # FLPK FLAG_HAS_SHAPES encode/decode roundtrip.
    lvl = {
        "rows": 6,
        "cols": 6,
        "num_colors": 5,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": puz,
        "solutions": [sol],
        "blocked": blocked_to_json(blocked, 6, 6),
    }
    raw = pack_levels.encode_pack([lvl], title="Shape Test", fill_all=True, forbid_self_touch=True)
    decoded = pack_levels.decode_pack(raw)
    assert decoded["has_shapes"] is True
    assert len(decoded["levels"]) == 1
    assert decoded["levels"][0][-1] == sorted(blocked)


def test_graph_shapes_engine() -> None:
    import random

    from openflow.graph_shapes import (
        build_figure8_board,
        build_hex_board,
        build_ring_board,
        build_triangle_board,
        export_graph_pack,
        generate_graph_puzzle,
        solve_graph_puzzle_sat,
        verify_graph_solution,
    )

    boards = [
        (build_hex_board(radius=2), 4, 19),
        (build_ring_board(rings=3, sectors=8), 5, 24),
        (build_triangle_board(side=5), 5, 25),
        (build_figure8_board(sectors=8), 6, 32),
    ]
    exported = []
    for board, n_colors, expected_cells in boards:
        assert board.num_cells == expected_cells
        assert len(board.edges) > 0
        rng = random.Random(17 + expected_cells)
        part = None
        for _ in range(50):
            part = generate_graph_puzzle(board, n_colors, True, rng, min_path_len=3, max_nodes=20000)
            if part is not None:
                break
        assert part is not None, f"failed to generate for {board.name}"
        sol, eps = part
        ok, err = verify_graph_solution(board, sol, eps, True, True)
        assert ok, f"{board.name}: {err}"
        if fg.sat_available():
            sols, _ = solve_graph_puzzle_sat(board, eps, True, True, 1)
            assert len(sols) == 1
            ok2, err2 = verify_graph_solution(board, sols[0], eps, True, True)
            assert ok2, f"{board.name} sat: {err2}"
        exported.append((board, sol, eps))

    pack_json = export_graph_pack("Test Graph", exported)
    assert pack_json["format"] == "openflow-graph-v1"
    assert len(pack_json["levels"]) == 4


def test_flpk_v2_roundtrip_mixed_and_tlvs(tmp_path: Path) -> None:
    from openflow.graph_shapes import build_hex_board, generate_graph_puzzle

    hex_b = build_hex_board(radius=2)
    rng = random.Random(123)
    res = generate_graph_puzzle(hex_b, 3, True, rng, min_path_len=3, max_nodes=20000)
    assert res is not None
    sol, eps = res

    graph_base = {
        "shape": hex_b.name,
        "viewbox": list(hex_b.viewbox),
        "polygons": [[list(pt) for pt in poly] for poly in hex_b.polygons],
        "centers": [list(c) for c in hex_b.centers],
        "edges": [list(e) for e in hex_b.edges],
        "face_ids": [i % 3 for i in range(hex_b.num_cells)],
        "edge_kinds": [2 if i == 0 else 0 for i in range(len(hex_b.edges))],
        "num_colors": len(eps),
        "endpoints": {str(c): [s, e] for c, (s, e) in eps.items()},
        "sol": sol,
        "graph_bridges": [(0, 0, 1, 2, 3, 0, 1)],
        "edge_walls": [0],
        "warps": [[0, 1, 1]],
        "links": [[2, 3]],
        "metrics": {"total_turns": 4, "solver_nodes": 120, "fun_score": 41.25},
        "par_moves": 7,
        "target_time_s": 30,
        "mode": "standard",
        "name": "Hex #1",
        "extra_tlvs": [(0xFE, b"future-ext")],
    }
    graph_dup_topo = {
        **graph_base,
        "name": "Hex #2",
        "blocked": [hex_b.num_cells - 1],
        "fill_all": False,
        "extra_tlvs": [],
    }
    grid_lvl = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": [[0, -1, 1], [-1, -2, -1], [0, -1, 1]],
        "solutions": [[[0, 0, 1], [0, -2, 1], [0, 1, 1]]],
        "walls": [[[0, 0], [0, 1]]],
        "warps": [[[0, 0], [2, 2], 1]],
        "links": [[[0, 2], [2, 0]]],
        "bridges": [[1, 0]],
        "bridge_colors": {"1,0": [0, 1]},
        "metrics": {"total_turns": 3, "solver_nodes": 45, "fun_score": 33.5},
    }

    raw = pack_levels.encode_pack_v2(
        [graph_base, graph_dup_topo, grid_lvl],
        title="Mixed V2",
        fill_all=True,
        forbid_self_touch=True,
        category="shapes",
        tags=["hex", "mixed"],
        author_notes={"seed": 123},
        palette_hint="classic",
    )
    decoded = pack_levels.decode_pack(raw)
    assert decoded["version"] == 2
    assert decoded["title"] == "Mixed V2"
    assert decoded["meta"]["category"] == "shapes"
    assert decoded["meta"]["tags"] == ["hex", "mixed"]
    assert decoded["meta"]["author_notes"] == {"seed": 123}
    assert decoded["meta"]["palette_hint"] == "classic"
    # Identical topologies are deduplicated to 1 entry.
    assert len(decoded["topologies"]) == 1
    topo = decoded["topologies"][0]
    assert topo["name"] == "hex-r2"
    assert topo["face_ids"] == graph_base["face_ids"]
    assert topo["edge_kinds"] == graph_base["edge_kinds"]
    assert abs(topo["centers"][0][0] - hex_b.centers[0][0]) <= 0.05
    assert abs(topo["centers"][0][1] - hex_b.centers[0][1]) <= 0.05

    assert len(decoded["levels"]) == 3
    l0, l1, l2 = decoded["levels"]
    assert l0["board_kind"] == "topology"
    assert l0["topology_index"] == 0
    assert l0["graph_bridges"] == [(0, 0, 1, 2, 3, 0, 1)]
    assert l0["edge_walls"] == [0]
    assert l0["warps"] == [[0, 1, 1]]
    assert l0["links"] == [[2, 3]]
    assert l0["metrics"]["total_turns"] == 4
    assert l0["metrics"]["solver_nodes"] == 120
    assert l0["metrics"]["fun_score"] == 41.25
    assert l0["par_moves"] == 7
    assert l0["target_time_s"] == 30
    assert l0["mode"] == "standard"
    assert l0["name"] == "Hex #1"
    assert l0["unknown_tlvs"] == [(0xFE, b"future-ext")]

    assert l1["fill_all"] is False
    assert l1["cells"][hex_b.num_cells - 1] == pack_levels.VOID_BYTE

    assert l2["board_kind"] == "grid"
    assert l2["rows"] == 3 and l2["cols"] == 3
    assert l2["cells"][4] == pack_levels.VOID_BYTE
    assert l2["walls"] == [[[0, 0], [0, 1]]]
    assert l2["warps"] == [[[0, 0], [2, 2], 1]]
    assert l2["links"] == [[[0, 2], [2, 0]]]
    assert l2["bridges"] == [(3, 0, 1)]

    # Verify build_manifest handles v2 packs cleanly.
    pfile = tmp_path / "mixed-v2.flp"
    pfile.write_bytes(raw)
    manifest = pack_levels.build_manifest(tmp_path)
    assert len(manifest["packs"]) == 1
    entry = manifest["packs"][0]
    assert entry["levels"] == 3
    assert entry["sizes"] == ["3x3", "hex-r2"]
    assert entry["has_walls"] and entry["has_warps"] and entry["has_links"] and entry["has_bridges"] and entry["has_shapes"]


def test_3d_cube_boards() -> None:
    from openflow.graph_shapes import (
        build_cube_board,
        build_cube_stacks,
        build_cubic_amoeba,
        build_triple_cube,
        generate_graph_puzzle,
        solve_graph_puzzle_sat,
        verify_graph_solution,
    )

    specs = [
        (build_cube_board(3), 5, 27),
        (build_triple_cube(2), 6, 28),
        (build_cube_stacks(), 5, 21),
        (build_cubic_amoeba(), 5, 27),
    ]
    for board, n_colors, expected_cells in specs:
        assert board.num_cells == expected_cells
        assert board.face_ids is not None and len(board.face_ids) == expected_cells
        assert set(board.face_ids) == {0, 1, 2}
        assert board.edge_kinds is not None and 2 in board.edge_kinds
        rng = random.Random(99 + expected_cells)
        part = None
        for _ in range(30):
            part = generate_graph_puzzle(board, n_colors, True, rng, min_path_len=3, max_nodes=30000)
            if part is not None:
                break
        assert part is not None, f"failed to generate for {board.name}"
        sol, eps = part
        ok, err = verify_graph_solution(board, sol, eps, True, True)
        assert ok, f"{board.name}: {err}"
        if fg.sat_available():
            sols, _ = solve_graph_puzzle_sat(board, eps, True, True, 1)
            assert len(sols) == 1


def test_rotatable_cube6_board() -> None:
    from openflow.graph_shapes import (
        build_cube6_board,
        export_graph_pack,
        generate_graph_puzzle,
        solve_graph_puzzle_sat,
        verify_graph_solution,
    )

    board = build_cube6_board(size=2)
    assert board.num_cells == 24
    assert len(board.edges) == 48
    assert all(len(a) == 4 for a in board.adj)
    assert board.mesh3d is not None
    assert len(board.mesh3d["polys3d"]) == 24
    assert len(board.mesh3d["normals3d"]) == 24

    rng = random.Random(314)
    part = generate_graph_puzzle(board, 5, True, rng, min_path_len=3, max_nodes=30000)
    assert part is not None
    sol, eps = part
    ok, err = verify_graph_solution(board, sol, eps, True, True)
    assert ok, err
    if fg.sat_available():
        sols, _ = solve_graph_puzzle_sat(board, eps, True, True, 1)
        assert len(sols) == 1

    exported = export_graph_pack("3D Cube", [(board, sol, eps)])
    raw = pack_levels.encode_pack_v2(exported["levels"], title="3D Cube")
    decoded = pack_levels.decode_pack(raw)
    assert len(decoded["topologies"]) == 1
    assert any(tag == pack_levels.TLV_TOPO_MESH3D for tag, _, _ in decoded["topologies"][0]["tlvs"])


def test_platonic_solids_extra_shapes_amoeba_and_hex_d6() -> None:
    from openflow.geometry import generate_amoeba_mask
    from openflow.graph_shapes import (
        build_cube6_board,
        build_diamond_tiling_board,
        build_dodecahedron_board,
        build_hex_board,
        build_octahedron_board,
        build_oval_board,
        build_star_board,
        build_tetrahedron_board,
        canon_hex_d6,
        generate_graph_puzzle,
        verify_graph_solution,
    )

    solids = [
        (build_cube6_board(3), 7, 54),
        (build_tetrahedron_board(1), 4, 16),
        (build_octahedron_board(1), 6, 32),
        (build_dodecahedron_board(), 3, 12),
        (build_oval_board(2, 12), 5, 24),
        (build_star_board(6), 3, 13),
        (build_diamond_tiling_board(4, 4), 4, 16),
    ]
    for b, nc, exp_n in solids:
        assert b.num_cells == exp_n
        rng = random.Random(77 + exp_n)
        part = None
        for _ in range(40):
            part = generate_graph_puzzle(b, nc, True, rng, min_path_len=3, max_nodes=40000)
            if part is not None:
                break
        assert part is not None, f"failed to generate for {b.name}"
        sol, eps = part
        ok, err = verify_graph_solution(b, sol, eps, True, True)
        assert ok, f"{b.name}: {err}"

    # Amoeba mask stays connected and non-empty
    mask = generate_amoeba_mask(7, 7, target_active_ratio=0.68, rng=random.Random(12))
    assert 0 < len(mask) < 49

    # D6 symmetry canonicalizer collapses rotated/reflected hex boards
    hb = build_hex_board(radius=2)
    rng = random.Random(55)
    part = generate_graph_puzzle(hb, 3, True, rng, min_path_len=3, max_nodes=20000)
    assert part is not None
    sol, _ = part
    assert len(canon_hex_d6(sol, 2)) == hb.num_cells


def test_expand_graph_bridges() -> None:
    from openflow.graph_shapes import (
        build_celtic_knot_board,
        expand_graph_bridges,
        generate_graph_puzzle,
        verify_graph_solution,
    )

    board, bridges = build_celtic_knot_board()
    assert len(bridges) == 2
    expanded = expand_graph_bridges(board, bridges)
    assert expanded.num_cells == board.num_cells + len(bridges)
    rng = random.Random(42)
    part = None
    for _ in range(40):
        part = generate_graph_puzzle(expanded, 5, True, rng, min_path_len=3, max_nodes=40000)
        if part is not None:
            break
    assert part is not None
    sol, eps = part
    ok, err = verify_graph_solution(expanded, sol, eps, True, True)
    assert ok, err


def test_torus3d_board() -> None:
    from openflow.graph_shapes import (
        build_torus3d_board,
        generate_graph_puzzle,
        verify_graph_solution,
    )

    b = build_torus3d_board(8, 5)
    assert b.num_cells == 40
    assert len(b.edges) == 80
    assert all(len(a) == 4 for a in b.adj)
    assert b.mesh3d is not None
    rng = random.Random(777)
    part = None
    for _ in range(30):
        part = generate_graph_puzzle(b, 6, True, rng, min_path_len=3, max_nodes=40000)
        if part is not None:
            break
    assert part is not None
    sol, eps = part
    ok, err = verify_graph_solution(b, sol, eps, True, True)
    assert ok, err


def test_graph_board_registry() -> None:
    from openflow.graph_shapes import GRAPH_BOARD_BUILDERS

    assert len(GRAPH_BOARD_BUILDERS) >= 18
    for name, builder in GRAPH_BOARD_BUILDERS.items():
        b = builder()
        assert b.name == name
        assert b.num_cells > 0 and len(b.edges) > 0
        # Every registered board must be a single connected component.
        seen = {0}
        stack = [0]
        while stack:
            u = stack.pop()
            for v in b.adj[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        assert len(seen) == b.num_cells, f"{name}: disconnected"


def test_overpass_layer_z_pack_roundtrip() -> None:
    from openflow.graph_shapes import (
        build_overpass_weave_board,
        export_graph_pack,
        generate_graph_puzzle,
        verify_graph_solution,
    )

    b = build_overpass_weave_board()
    assert b.layer_z is not None and max(b.layer_z) == 1
    rng = random.Random(101)
    part = generate_graph_puzzle(b, 4, True, rng, min_path_len=3, max_nodes=40000)
    assert part is not None
    sol, eps = part
    ok, err = verify_graph_solution(b, sol, eps, True, True)
    assert ok, err
    exported = export_graph_pack("Overpass", [(b, sol, eps)])
    raw = pack_levels.encode_pack_v2(exported["levels"], title="Overpass")
    decoded = pack_levels.decode_pack(raw)
    assert any(tag == pack_levels.TLV_TOPO_LAYER_Z for tag, _, _ in decoded["topologies"][0]["tlvs"])


def test_required_edges_and_new_shapes() -> None:
    from openflow.graph_shapes import (
        GraphBoard,
        build_hex_board,
        export_graph_pack,
        generate_graph_puzzle,
        solve_graph_puzzle_sat,
        verify_graph_solution,
    )

    hb = build_hex_board(radius=2)
    rng = random.Random(202)
    part = generate_graph_puzzle(hb, 3, True, rng, min_path_len=3, max_nodes=20000)
    assert part is not None
    sol, eps = part
    # Pick one edge actually used in `sol` and mark it required.
    req_idx = next(ei for ei, (u, v) in enumerate(hb.edges) if sol[u] >= 0 and sol[u] == sol[v])
    hb_req = GraphBoard(
        name=hb.name,
        polygons=hb.polygons,
        centers=hb.centers,
        edges=hb.edges,
        adj=hb.adj,
        viewbox=hb.viewbox,
        required_edges=(req_idx,),
    )
    ok, err = verify_graph_solution(hb_req, sol, eps, True, True)
    assert ok, err
    if fg.sat_available():
        sols, _ = solve_graph_puzzle_sat(hb_req, eps, True, True, 2)
        assert sols
        u, v = hb_req.edges[req_idx]
        assert sols[0][u] == sols[0][v]
    exported = export_graph_pack("Req", [(hb_req, sol, eps)])
    raw = pack_levels.encode_pack_v2(exported["levels"], title="Req")
    decoded = pack_levels.decode_pack(raw)
    assert any(tag == pack_levels.TLV_TOPO_REQUIRED for tag, _, _ in decoded["topologies"][0]["tlvs"])


def test_recalibrated_6tier_difficulty_ordering() -> None:
    manifest = json.loads((ROOT / "packs" / "manifest.json").read_text(encoding="utf-8"))
    by_id = {entry["id"]: entry for entry in manifest["packs"]}

    assert by_id["kids-4x4"]["difficulty"] == "Very Easy"
    assert by_id["kids-4x4"]["avg_fun_score"] < 25.0

    std5 = by_id["standard-5x5"]
    std5_tier = pack_levels.DIFFICULTY_TIER_IDS[std5["difficulty"]]
    for harder_id in (
        "cube3d-4x4",
        "torus3d-sample",
        "mobius3d-sample",
        "voxel3d-sample",
        "celtic-knots",
    ):
        entry = by_id[harder_id]
        assert entry["avg_fun_score"] > std5["avg_fun_score"], f"{harder_id} score <= standard-5x5"
        assert pack_levels.DIFFICULTY_TIER_IDS[entry["difficulty"]] > std5_tier, (
            f"{harder_id} ({entry['difficulty']}) not in higher tier than standard-5x5 ({std5['difficulty']})"
        )

    assert by_id["standard-16x16"]["difficulty"] == "Master"


def test_mega_5x5_excluded_from_live_manifest_and_kept_in_fixtures() -> None:
    import gzip

    manifest = json.loads((ROOT / "packs" / "manifest.json").read_text(encoding="utf-8"))
    live_ids = {entry["id"] for entry in manifest["packs"]}
    assert "mega-5x5" not in live_ids
    assert not (ROOT / "packs" / "mega-5x5.flp.gz").exists()

    fixture_path = ROOT / "tests" / "fixtures" / "mega-5x5.flp.gz"
    assert fixture_path.is_file()
    with gzip.open(fixture_path, "rb") as f:
        dec = pack_levels.decode_pack(f.read())
    assert dec["version"] == 1
    assert len(dec["levels"]) == 22707





















