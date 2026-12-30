"""Unit tests for the unified static SQLite generation cache (openflow/cache.py)."""

from __future__ import annotations

import gzip
import random
from pathlib import Path

import pytest

import flow_generator as fg
from openflow import cache, generators, geometry, pack
from openflow.mobius3d import generate_mobius_pack


def test_conftest_routes_default_cache_away_from_static_path() -> None:
    resolved = cache.resolve_cache_path()
    assert resolved != ":memory:"
    resolved_path = Path(resolved).resolve()
    assert resolved_path != cache.default_static_cache_path().resolve()
    assert "pytest_openflow_cache.db" in resolved_path.name


def test_resolve_cache_path_precedence_and_legacy_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_db = tmp_path / "env_cache.db"
    explicit_db = tmp_path / "explicit_cache.db"
    monkeypatch.setenv("OPENFLOW_CACHE_FILE", str(env_db))

    # Explicit path wins over OPENFLOW_CACHE_FILE
    assert Path(cache.resolve_cache_path(explicit_db)) == explicit_db
    assert cache.resolve_cache_path(":memory:") == ":memory:"

    # Legacy relative "cache.db" / "auto" / "default" fall through to OPENFLOW_CACHE_FILE
    for alias in (None, "", "auto", "default", "cache.db"):
        assert Path(cache.resolve_cache_path(alias)) == env_db

    # Without OPENFLOW_CACHE_FILE, resolves to <repo_root>/.cache/openflow_cache.db
    monkeypatch.delenv("OPENFLOW_CACHE_FILE", raising=False)
    static_p = Path(cache.resolve_cache_path("cache.db"))
    repo_root = cache.find_repo_root()
    assert repo_root is not None
    assert static_p == repo_root / ".cache" / "openflow_cache.db"


def test_hard_test_guard_blocks_static_cache_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    static_path = cache.default_static_cache_path()
    with pytest.raises(RuntimeError, match="Refusing to open static generation cache"):
        cache.StaticCacheDB(static_path)

    with pytest.raises(RuntimeError, match="Refusing to open static generation cache"):
        cache.SQLiteCache(str(static_path))

    # Also triggers if OPENFLOW_CACHE_FILE is unset during pytest
    monkeypatch.delenv("OPENFLOW_CACHE_FILE", raising=False)
    with pytest.raises(RuntimeError, match="Refusing to open static generation cache"):
        cache.CacheSession(pack_id="guard-check")


def test_two_layer_without_rowid_schema_and_pragmas(tmp_path: Path) -> None:
    db_path = tmp_path / "schema_check.db"
    db = cache.StaticCacheDB(db_path)
    try:
        rows = db.conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
        table_sql = {name: sql for name, sql in rows}
        assert {
            "solve_cache",
            "emitted_corpus",
            "generator_runs",
            "artifacts",
            "artifact_sources",
        } <= set(table_sql)
        for name in ("solve_cache", "emitted_corpus", "generator_runs", "artifacts", "artifact_sources"):
            assert "WITHOUT ROWID" in table_sql[name].upper(), f"{name} missing WITHOUT ROWID"

        jmode = str(db.conn.execute("PRAGMA journal_mode;").fetchone()[0]).lower()
        assert jmode == "wal"
        csize = int(db.conn.execute("PRAGMA cache_size;").fetchone()[0])
        assert csize == -65536
        btimeout = int(db.conn.execute("PRAGMA busy_timeout;").fetchone()[0])
        assert btimeout == 30000
    finally:
        db.close()


def test_canonical_16_byte_blake2b_d4_and_color_invariance() -> None:
    bkey_a = cache.grid_board_key(5, 5, fill_all=True, mode="standard")
    assert len(bkey_a) == 16

    eps_orig = {0: ((0, 0), (0, 4)), 1: ((1, 2), (4, 2))}
    walls_orig = [(0, 5)]  # vertical edge between (0,0) and (1,0)
    # 90-degree rotation + swapped color IDs (0 <-> 1):
    # (r, c) -> (c, 4 - r): (0,0)->(0,4), (0,4)->(4,4); (1,2)->(2,3), (4,2)->(2,0)
    # wall (0,0)-(1,0) -> (0,4)-(0,3) -> flat (3, 4)
    eps_rot = {9: ((0, 4), (4, 4)), 3: ((2, 3), (2, 0))}
    walls_rot = [(3, 4)]

    sig1 = cache.canonical_grid_puzzle_sig(5, 5, eps_orig, walls=walls_orig)
    sig2 = cache.canonical_grid_puzzle_sig(5, 5, eps_rot, walls=walls_rot)
    sig_diff = cache.canonical_grid_puzzle_sig(5, 5, eps_orig, walls=[(0, 1)])
    assert len(sig1) == 16
    assert sig1 == sig2
    assert sig1 != sig_diff


def test_solve_record_merging_and_decision_engine() -> None:
    # Start with strict-only unique observation (loose untested = -1)
    r_strict = cache.SolveRecord(
        status=cache.encode_solve_status(solutions_strict=1, solutions_loose=-1),
        solutions_strict=1,
        solutions_loose=-1,
        max_nodes=50000,
    )
    assert cache.evaluate_cached_solve(
        r_strict, uniqueness="unique", forbid_self_touch=True, strict_unique=False
    ) == ("eligible", "cached_unique")
    assert cache.evaluate_cached_solve(
        r_strict, uniqueness="unique", forbid_self_touch=True, strict_unique=True
    ) == ("retry", "retry_loose_untested")

    # Upgrade with loose observation (loose = 2 -> NST-only unique, fails strict_unique)
    r_loose = cache.SolveRecord(
        status=cache.encode_solve_status(solutions_strict=-1, solutions_loose=2),
        solutions_strict=-1,
        solutions_loose=2,
        max_nodes=80000,
    )
    merged = cache.merge_solve_records(r_strict, r_loose)
    assert merged.solutions_strict == 1
    assert merged.solutions_loose == 2
    assert merged.max_nodes == 80000
    assert (merged.status & 0x0F) == cache.SOLVE_UNIQUE_NST_ONLY
    assert cache.evaluate_cached_solve(
        merged, uniqueness="unique", forbid_self_touch=True, strict_unique=True
    ) == ("skip", "cached_loose_non_unique")
    assert cache.evaluate_cached_solve(
        merged, uniqueness="unique", forbid_self_touch=True, strict_unique=False
    ) == ("eligible", "cached_unique")

    # 0 loose solutions uncapped implies 0 strict solutions without running strict solver
    r_zero_loose = cache.SolveRecord(
        status=cache.encode_solve_status(solutions_strict=-1, solutions_loose=0),
        solutions_strict=-1,
        solutions_loose=0,
        max_nodes=40000,
    )
    assert cache.evaluate_cached_solve(
        r_zero_loose, uniqueness="unique", forbid_self_touch=True, strict_unique=True
    ) == ("skip", "cached_unsolvable")


def test_batched_queries_seed_packs_clear_pack_and_optimize(tmp_path: Path) -> None:
    db = cache.StaticCacheDB(tmp_path / "batch_test.db")
    try:
        bkey = cache.grid_board_key(6, 6, fill_all=True)
        # Insert > _BATCH_QUERY_CHUNK entries to exercise chunked IN (...) queries
        rows = []
        sigs = []
        for i in range(600):
            psig = cache.blake2b_16(f"sig-{i}")
            sigs.append(psig)
            rec = cache.SolveRecord(
                status=cache.encode_solve_status(solutions_strict=1, solutions_loose=1),
                solutions_strict=1,
                solutions_loose=1,
                max_nodes=50000,
                fun_score_x100=4250,
            )
            rows.append((bkey, psig, rec))
        db.upsert_solve_batch(rows, commit=True)

        fetched = db.get_solve_batch(bkey, sigs)
        assert len(fetched) == 600
        assert fetched[sigs[599]].fun_score_x100 == 4250

        # Build two tiny packs on disk and test seed_packs / clear_pack / stats / optimize
        packs_dir = tmp_path / "packs"
        packs_dir.mkdir()
        lvl_a = {
            "rows": 3,
            "cols": 3,
            "num_colors": 2,
            "fill_all": False,
            "forbid_self_touch": True,
            "puzzle": [[0, -1, 0], [-1, -1, -1], [1, -1, 1]],
            "solutions": [[[0, 0, 0], [-1, -1, -1], [1, 1, 1]]],
        }
        raw_a = pack.encode_pack_v2([lvl_a], title="Pack A", fill_all=False, forbid_self_touch=True)
        with gzip.open(packs_dir / "pack-a.flp.gz", "wb") as f:
            f.write(raw_a)

        raw_m, _ = generate_mobius_pack(count=1, seed=999, color_counts=(6,), prefer_sat=False)
        with gzip.open(packs_dir / "mobius-mini.flp.gz", "wb") as f:
            f.write(raw_m)

        seeded = db.seed_packs(packs_dir)
        assert seeded == {"mobius-mini": 1, "pack-a": 1}

        st = db.stats()
        assert st["solve_cache_total"] == 600
        assert st["emitted_total"] == 2
        assert st["emitted_by_pack"] == {"mobius-mini": 1, "pack-a": 1}

        removed = db.clear_pack("pack-a.flp.gz")
        assert removed == 1
        assert db.stats()["emitted_by_pack"] == {"mobius-mini": 1}
        assert db.stats()["solve_cache_total"] == 600  # solve_cache remains untouched

        opt = db.optimize()
        assert opt["after_bytes"] > 0
    finally:
        db.close()


def test_artifact_catalog_content_addressing_validation_and_source_cleanup(tmp_path: Path) -> None:
    db = cache.StaticCacheDB(
        tmp_path / "artifact_cache.db",
        artifact_dir=tmp_path / "artifacts",
    )
    level = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "fill_all": False,
        "forbid_self_touch": True,
        "puzzle": [[0, -1, 0], [-1, -1, -1], [1, -1, 1]],
        "solutions": [[[0, 0, 0], [-1, -1, -1], [1, 1, 1]]],
    }
    try:
        digest = db.add_artifact(
            level,
            source_id="pack-a",
            generator_version="test-generator-1",
            quality={"fun_score": 4.25},
        )
        assert len(digest) == 64
        assert db.add_artifact(level, source_id="pack-b") == digest

        entries = db.find_artifacts(rows=3, cols=3)
        assert len(entries) == 1
        assert entries[0]["validation_status"] == "verified"
        assert entries[0]["proof_status"] == "unknown"
        assert entries[0]["generator_version"] == "test-generator-1"
        assert entries[0]["quality"] == {"fun_score": 4.25}
        assert db.get_artifact(digest) == level
        assert db.find_artifacts()[0]["use_count"] == 1
        session = cache.CacheSession(db=db)
        assert session.find_artifact_seeds_for(level)[0]["artifact_hash"] == digest
        assert session.get_artifact_seed(digest) == level
        session.close()

        assert db.remove_artifacts(source_id="pack-a") == 0
        assert db.get_artifact(digest) == level
        assert db.remove_artifacts(artifact_hash=digest) == 1
        assert db.get_artifact(digest) is None

        digest = db.add_artifact(level, source_id="pack-b")
        assert db.remove_artifacts(source_id="pack-b") == 1
        assert db.get_artifact(digest) is None

        with pytest.raises(ValueError, match="solution witness"):
            db.add_artifact({**level, "solutions": []})
    finally:
        db.close()


def test_artifact_retrieval_rejects_modified_payload_and_filters_unverified(
    tmp_path: Path,
) -> None:
    artifacts_dir = tmp_path / "artifact-files"
    db = cache.StaticCacheDB(tmp_path / "artifact_cache.db", artifact_dir=artifacts_dir)
    level = {
        "rows": 2,
        "cols": 2,
        "num_colors": 1,
        "mode": "one_stroke",
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": [[0, -1], [-1, 0]],
        "solutions": [[[0, 0], [-1, -1]]],
    }
    try:
        digest = db.add_artifact(level, source_id="mode-pack")
        assert db.find_artifacts() == []
        assert len(db.find_artifacts(verified_only=False)) == 1
        hinted = {**level, "mode": "standard", "length_hints": {"0": 2}}
        hinted_digest = db.add_artifact(hinted, source_id="hinted-pack")
        candidates = db.find_artifacts(verified_only=False)
        assert {candidate["validation_status"] for candidate in candidates} == {"unverified"}

        artifact_path = artifacts_dir / "sha256" / digest[:2] / f"{digest}.json.gz"
        artifact_path.write_bytes(gzip.compress(b"{}"))
        with pytest.raises(RuntimeError, match="hash check"):
            db.get_artifact(digest)
        assert db.get_artifact(hinted_digest) == hinted
    finally:
        db.close()


def test_artifact_partition_seed_is_rewired_before_acceptance() -> None:
    original, _, _ = generators.generate_partition_rewire(
        5, 5, 4, True, True, 3, None, random.Random(0), max_iters=5000, restarts=2
    )
    assert original is not None
    solution, endpoints = original
    level = {
        "rows": 5,
        "cols": 5,
        "num_colors": 4,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": geometry.endpoints_to_grid(5, 5, endpoints),
        "solutions": [solution],
    }
    seed_paths = generators.partition_paths_from_artifact(level)
    assert seed_paths is not None

    rewired, _, _ = generators.generate_partition_rewire(
        5,
        5,
        4,
        True,
        True,
        3,
        None,
        random.Random(45),
        max_iters=5000,
        restarts=1,
        seed_paths=seed_paths,
    )
    assert rewired is not None
    assert rewired[1] != endpoints
    assert geometry.verify_solution_paths(
        rewired[0], geometry.endpoints_to_grid(5, 5, rewired[1]), 5, 5, True, True
    )[0]
    worker_result = generators._roll_partition_worker(
        1, 45, 5, 5, 4, True, True, 3, None, max_gen_nodes=5000, seed_paths=seed_paths
    )
    assert worker_result["ok"]
    assert worker_result["endpoints"] != endpoints


def test_smaller_artifact_partition_can_seed_a_larger_grid() -> None:
    original, _, _ = generators.generate_partition_rewire(
        5, 5, 4, True, True, 3, None, random.Random(0), max_iters=5000, restarts=2
    )
    assert original is not None
    solution, endpoints = original
    level = {
        "rows": 5,
        "cols": 5,
        "num_colors": 4,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": geometry.endpoints_to_grid(5, 5, endpoints),
        "solutions": [solution],
    }
    source_paths = generators.partition_paths_from_artifact(level)
    assert source_paths is not None
    embedded_paths = generators.embed_partition_paths(
        source_paths, 5, 5, 6, 6, offset_row=1, offset_col=1
    )
    assert sum(map(len, embedded_paths)) == 25

    expanded, _, capped = generators.generate_partition_rewire(
        6, 6, 4, True, True, 3, None, random.Random(20), max_iters=25000, restarts=1,
        seed_paths=embedded_paths,
    )
    assert expanded is not None and not capped
    expanded_solution, expanded_endpoints = expanded
    assert geometry.verify_solution_paths(
        expanded_solution,
        geometry.endpoints_to_grid(6, 6, expanded_endpoints),
        6,
        6,
        True,
        True,
    )[0]


def test_flow_generator_shares_solve_cache_across_sampling_ranges(tmp_path: Path) -> None:
    cache_db = tmp_path / "shared_static.db"
    cfg1 = {
        "rows": 5,
        "cols": 5,
        "num_colors": "4",
        "fill_all": True,
        "forbid_self_touch": True,
        "uniqueness": "unique",
        "num_levels": 2,
        "seed": 42,
        "rotate_seed": False,
        "workers": 1,
        "use_cache": True,
        "cache_file": str(cache_db),
        "output_file": str(tmp_path / "pack-one.jsonl"),
    }
    lvls1 = fg.generate_levels(cfg1)
    assert len(lvls1) == 2

    # Second run uses a DIFFERENT color range ("4-5") and DIFFERENT output pack,
    # yet shares the exact same 5x5 grid board_key and avoids already-emitted levels!
    cfg2 = {
        **cfg1,
        "num_colors": "4-5",
        "output_file": str(tmp_path / "pack-two.jsonl"),
    }
    lvls2 = fg.generate_levels(cfg2)
    assert len(lvls2) == 2

    keys1 = {cache.canonical_corpus_dedupe_key(x) for x in lvls1}
    keys2 = {cache.canonical_corpus_dedupe_key(x) for x in lvls2}
    assert keys1.isdisjoint(keys2)

    db = cache.StaticCacheDB(cache_db)
    try:
        st = db.stats()
        assert st["distinct_boards"] == 1
        assert st["emitted_total"] == 4
        assert st["emitted_by_pack"] == {"pack-one": 2, "pack-two": 2}
    finally:
        db.close()
