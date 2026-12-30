"""Reproducible performance benchmarks for OpenFlow hot paths.

Skipped by default in normal test runs (`addopts = "-m 'not bench'"`).
Run with:
    uv run pytest -m bench --benchmark-only
Save/compare baselines:
    uv run pytest -m bench --benchmark-only --benchmark-save=baseline
    uv run pytest -m bench --benchmark-only --benchmark-compare=baseline
"""

from __future__ import annotations

import gzip
import random
from pathlib import Path
from typing import Any

import pytest

from openflow import generators, geometry, graph_shapes, pack, solvers

ROOT = Path(__file__).resolve().parent.parent
PACKS_DIR = ROOT / "packs"
FIXTURES_DIR = ROOT / "tests" / "fixtures"


@pytest.fixture(scope="module")
def all_pack_raws() -> list[bytes]:
    return [gzip.decompress(p.read_bytes()) for p in sorted(PACKS_DIR.glob("*.flp.gz"))]


@pytest.fixture(scope="module")
def mega_dicts() -> list[dict[str, Any]]:
    raw = gzip.decompress((FIXTURES_DIR / "mega-5x5.flp.gz").read_bytes())
    return pack._decode_pack_to_dicts(pack.decode_pack(raw))


@pytest.fixture(scope="module")
def sample_6x6() -> tuple[int, int, dict[int, tuple[tuple[int, int], tuple[int, int]]]]:
    for seed in range(1, 50):
        res, _, _ = generators.generate_partition(6, 6, 5, True, True, 3, None, random.Random(seed), max_nodes=80000)
        if res is not None:
            return 6, 6, res[1]
    raise RuntimeError("Failed to build 6x6 benchmark puzzle")


@pytest.mark.bench
def test_bench_decode_all_packs(benchmark: Any, all_pack_raws: list[bytes]) -> None:
    def run() -> int:
        return sum(len(pack.decode_pack(raw)["levels"]) for raw in all_pack_raws)

    total = benchmark(run)
    assert total >= 6000


@pytest.mark.bench
def test_bench_build_manifest(benchmark: Any) -> None:
    res = benchmark.pedantic(pack.build_manifest, args=(PACKS_DIR,), rounds=5, warmup_rounds=1)
    assert len(res["packs"]) >= 67


@pytest.mark.bench
def test_bench_audit_levels_mega_5x5(benchmark: Any, mega_dicts: list[dict[str, Any]]) -> None:
    res = benchmark.pedantic(pack.audit_levels, args=(mega_dicts,), rounds=5, warmup_rounds=1)
    assert res["total"] == len(mega_dicts)


@pytest.mark.bench
def test_bench_generate_partition_6x6(benchmark: Any) -> None:
    def run() -> int:
        rng = random.Random(100)
        return sum(
            1
            for _ in range(10)
            if generators.generate_partition(6, 6, 5, True, True, 3, None, rng, max_nodes=40000)[0] is not None
        )

    hits = benchmark.pedantic(run, rounds=5, warmup_rounds=1)
    assert hits >= 1


@pytest.mark.bench
def test_bench_generate_partition_rem0_12x12(benchmark: Any) -> None:
    def run() -> bool:
        res, _, _ = generators.generate_partition_rem0_scramble(12, 12, 12, True, True, 3, None, random.Random(42))
        return res is not None

    assert benchmark(run) is True


@pytest.mark.bench
def test_bench_generate_graph_puzzle_cube6_3(benchmark: Any) -> None:
    board = graph_shapes.build_cube6_board(3)

    def run() -> int:
        return sum(
            1
            for i in range(5)
            if graph_shapes.generate_graph_puzzle(board, 7, True, random.Random(i), 3, 40000) is not None
        )

    hits = benchmark.pedantic(run, rounds=5, warmup_rounds=1)
    assert hits >= 0


@pytest.mark.bench
def test_bench_canon_hex_d6_r3(benchmark: Any) -> None:
    board = graph_shapes.build_hex_board(3)
    res = graph_shapes.generate_graph_puzzle(board, 6, True, random.Random(1), min_path_len=3, max_nodes=40000)
    assert res is not None
    sol, _ = res
    key = benchmark(graph_shapes.canon_hex_d6, sol, 3)
    assert len(key) == board.num_cells


@pytest.mark.bench
def test_bench_verify_solution_paths_6x6(benchmark: Any, sample_6x6: Any) -> None:
    rows, cols, eps = sample_6x6
    sols, _, _ = solvers.solve_puzzle(rows, cols, eps, True, True, 1, 50000, True)
    sol = sols[0]
    puz = geometry.endpoints_to_grid(rows, cols, eps)
    ok, _ = benchmark(geometry.verify_solution_paths, sol, puz, rows, cols, True, True)
    assert ok is True


@pytest.mark.bench
def test_bench_solve_puzzle_backtrack_6x6(benchmark: Any, sample_6x6: Any) -> None:
    rows, cols, eps = sample_6x6
    sols, _, _ = benchmark(solvers.solve_puzzle, rows, cols, eps, True, True, 2, 50000, True)
    assert sols


@pytest.mark.bench
def test_bench_solve_puzzle_sat_6x6(benchmark: Any, sample_6x6: Any) -> None:
    pytest.importorskip("pysat", reason="python-sat optional extra not installed")
    rows, cols, eps = sample_6x6
    sols, _, _ = benchmark(solvers.solve_puzzle_sat, rows, cols, eps, True, True, 2)
    assert sols
