"""Unit tests for `openflow.cli`, `openflow.cli_registry`, and `scripts/build_v1_packs.py`."""

from __future__ import annotations

import gzip
import json
import random
from pathlib import Path

import pytest

from openflow import cache, cli, cli_registry, generators, geometry, pack
from scripts import build_v1_packs


def test_registry_catalog_counts_and_preset_aliases() -> None:
    by_tier: dict[str, list[str]] = {"A": [], "B": [], "C": [], "sample": []}
    for pid, spec in cli_registry.PRESETS.items():
        by_tier[spec.tier].append(pid)

    assert len(by_tier["A"]) == 42
    assert len(by_tier["B"]) == 5
    assert len(by_tier["C"]) == 16
    assert len(by_tier["sample"]) == 17

    # Tier C presets resolve by both canonical ID and `-sample` v1.0 alias
    spec_a = cli_registry.resolve_preset("celtic-knots")
    spec_b = cli_registry.resolve_preset("celtic-knots-sample.flp.gz")
    assert spec_a == spec_b
    assert spec_a.v1_pack_id == "celtic-knots-sample"


def test_cli_list_json_and_tier_filtering(capsys: pytest.CaptureFixture[str]) -> None:
    rc = cli.run_cli(["list", "--tier", "A", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload["presets"]) == 42
    assert "grid" in payload["generators"]
    assert "3d" in payload["generators"]


def test_legacy_flat_flags_emit_deprecation_and_route_to_grid_and_audit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_jsonl = tmp_path / "legacy.jsonl.gz"
    rc = cli.run_cli(
        [
            "--rows",
            "4",
            "--cols",
            "4",
            "--num-levels",
            "1",
            "--min-path-len",
            "2",
            "--seed",
            "7",
            "--workers",
            "1",
            "--output-file",
            str(out_jsonl),
            "--plain",
        ]
    )
    assert rc == 0
    captured = capsys.readouterr()
    assert "DEPRECATION WARNING" in captured.err
    assert "flow-gen grid --rows 4 --cols 4 -n 1" in captured.err
    assert out_jsonl.is_file()

    # Legacy --check routes to `flow-gen audit` with deprecation message
    rc_audit = cli.run_cli(["--check", str(out_jsonl)])
    assert rc_audit == 0
    err_audit = capsys.readouterr().err
    assert "DEPRECATION WARNING" in err_audit
    assert "flow-gen audit" in err_audit


def test_direct_flpk_v2_output_across_subcommands_and_cache_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packs_dir = tmp_path / "packs"
    packs_dir.mkdir()
    cache_db = tmp_path / "cli_cache.db"

    cases = [
        (
            "grid-5x5.flp.gz",
            ["grid", "--rows", "5", "--cols", "5", "-n", "2", "--seed", "11", "-j", "1"],
        ),
        (
            "shape-donut.flp.gz",
            ["shape", "--shape", "donut", "--rows", "6", "--cols", "6", "-n", "1", "--seed", "12"],
        ),
        (
            "graph-hex.flp.gz",
            ["graph", "--board", "hex-r2", "-n", "1", "--seed", "13", "--solver", "dfs"],
        ),
        (
            "mesh-tetra.flp.gz",
            ["3d", "--mesh", "tetra-s1", "-n", "1", "--seed", "14", "--solver", "dfs"],
        ),
        (
            "voxel-mini.flp.gz",
            ["voxel", "--dims", "2x3x3", "-n", "1", "--seed", "15", "--solver", "dfs"],
        ),
        (
            "mode-directed.flp.gz",
            ["mode", "directed", "--rows", "5", "--cols", "5", "-n", "1", "--seed", "16"],
        ),
        (
            "preset-standard.flp.gz",
            ["preset", "standard-5x5", "-n", "1", "--seed", "17", "-j", "1"],
        ),
    ]

    for fname, cmd in cases:
        out_p = packs_dir / fname
        rc = cli.run_cli([*cmd, "-o", str(out_p), "--cache-file", str(cache_db), "--plain"])
        assert rc == 0, f"CLI failed for {cmd}"
        assert out_p.is_file()
        with gzip.open(out_p, "rb") as f:
            dec = pack.decode_pack(f.read())
        assert dec["version"] == pack.VERSION_V2
        assert len(dec["levels"]) >= 1

        # Audit via `flow-gen audit --strict`
        assert cli.run_cli(["audit", str(out_p), "--strict", "--plain"]) == 0

    capsys.readouterr()

    # Exercise `flow-gen cache stats | clear-pack | seed-packs | optimize`
    assert cli.run_cli(["cache", "stats", "--cache-file", str(cache_db), "--json"]) == 0
    stats_before = json.loads(capsys.readouterr().out)
    assert stats_before["solve_cache_total"] > 0
    assert stats_before["emitted_total"] >= len(cases)

    assert (
        cli.run_cli(["cache", "clear-pack", "grid-5x5.flp.gz", "--cache-file", str(cache_db)])
        == 0
    )
    capsys.readouterr()

    assert (
        cli.run_cli(["cache", "seed-packs", str(packs_dir), "--cache-file", str(cache_db)]) == 0
    )
    capsys.readouterr()

    assert cli.run_cli(["cache", "optimize", "--cache-file", str(cache_db)]) == 0


def test_wizard_interactive_prompt(tmp_path: Path) -> None:
    out_p = tmp_path / "wiz.flp.gz"
    answers = iter(["grid", "4x4", "1", str(out_p)])
    rc = cli.run_wizard(input_fn=lambda _prompt: next(answers))
    assert rc == 0
    assert out_p.is_file()


def test_artifact_cache_cli_seed_list_stats_and_clear(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    packs_dir = tmp_path / "artifact-packs"
    packs_dir.mkdir()
    level = {
        "rows": 3,
        "cols": 3,
        "num_colors": 2,
        "fill_all": False,
        "forbid_self_touch": True,
        "puzzle": [[0, -1, 0], [-1, -1, -1], [1, -1, 1]],
        "solutions": [[[0, 0, 0], [-1, -1, -1], [1, 1, 1]]],
    }
    with gzip.open(packs_dir / "tiny.flp.gz", "wb") as stream:
        stream.write(pack.encode_pack_v2([level], title="Tiny", fill_all=False, forbid_self_touch=True))

    cache_db = tmp_path / "artifact-cli.db"
    artifact_dir = tmp_path / "artifact-cli-files"
    assert cli.run_cli(
        [
            "cache",
            "seed-artifacts",
            str(packs_dir),
            "--cache-file",
            str(cache_db),
            "--artifact-dir",
            str(artifact_dir),
        ]
    ) == 0
    assert "Imported 1 artifact candidate" in capsys.readouterr().out

    assert cli.run_cli(
        [
            "cache",
            "artifacts",
            "--rows",
            "3",
            "--cols",
            "3",
            "--cache-file",
            str(cache_db),
            "--artifact-dir",
            str(artifact_dir),
            "--json",
        ]
    ) == 0
    listed = json.loads(capsys.readouterr().out)
    assert len(listed) == 1
    assert listed[0]["validation_status"] == "verified"

    assert cli.run_cli(
        [
            "cache",
            "stats",
            "--cache-file",
            str(cache_db),
            "--artifact-dir",
            str(artifact_dir),
            "--json",
        ]
    ) == 0
    assert json.loads(capsys.readouterr().out)["artifact_total"] == 1

    assert cli.run_cli(
        [
            "cache",
            "clear-artifacts",
            "tiny.flp.gz",
            "--cache-file",
            str(cache_db),
            "--artifact-dir",
            str(artifact_dir),
        ]
    ) == 0
    assert "Removed 1 artifact" in capsys.readouterr().out


def test_grid_runner_loads_compatible_artifact_seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    partition, _, _ = generators.generate_partition_rewire(
        5, 5, 4, True, True, 3, None, random.Random(0), max_iters=5000, restarts=2
    )
    assert partition is not None
    solution, endpoints = partition
    level = {
        "rows": 5,
        "cols": 5,
        "num_colors": 4,
        "fill_all": True,
        "forbid_self_touch": True,
        "puzzle": geometry.endpoints_to_grid(5, 5, endpoints),
        "solutions": [solution],
    }
    cache_db = tmp_path / "grid-seed-cache.db"
    db = cache.StaticCacheDB(cache_db)
    try:
        artifact_hash = db.add_artifact(level, source_id="fixture")
    finally:
        db.close()

    parser = cli.build_cli_parser()
    args = parser.parse_args(
        [
            "grid",
            "--rows",
            "6",
            "--cols",
            "6",
            "--num-colors",
            "4",
            "--artifact-seeds",
            "--cache-file",
            str(cache_db),
        ]
    )
    captured: dict[int, list[str]] = {}

    def fake_generate_levels(
        _cfg: dict,
        *,
        existing_keys: set[str] | None = None,
        ignore_cache_accepted: bool = False,
        cache_session: cache.CacheSession | None = None,
        artifact_seed_hashes_by_colors: dict[int, list[str]] | None = None,
    ) -> list[dict]:
        del existing_keys, ignore_cache_accepted, cache_session
        captured.update(artifact_seed_hashes_by_colors or {})
        return []

    monkeypatch.setattr(cli_registry.fg, "generate_levels", fake_generate_levels)
    assert cli_registry.run_grid(cli._collect_opts(args)) == []
    assert 4 in captured
    assert captured[4][0] == artifact_hash


def test_build_v1_packs_dry_run_and_mini_pipeline(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc_dry = build_v1_packs.run_build(["--dry-run", "--tiers", "A"])
    assert rc_dry == 0
    dry_out = capsys.readouterr().out
    assert "42 pack(s) scheduled" in dry_out

    pdir = tmp_path / "v1_packs"
    cdb = tmp_path / "v1_cache.db"
    # Pre-create a stale non-sample Tier C file to verify `--clean-deferred` removes it
    pdir.mkdir()
    stale_c = pdir / "directed-6x6.flp.gz"
    stale_c.write_bytes(b"stale")

    rc_build = build_v1_packs.run_build(
        [
            "--packs-dir",
            str(pdir),
            "--only",
            "standard-5x5,directed-6x6",
            "--count-override",
            "1",
            "--workers",
            "1",
            "--cache-file",
            str(cdb),
        ]
    )
    assert rc_build == 0
    assert (pdir / "standard-5x5.flp.gz").is_file()
    assert (pdir / "directed-6x6-sample.flp.gz").is_file()
    assert not stale_c.exists()
    manifest = json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
    assert [entry["id"] for entry in manifest["packs"]] == [
        "directed-6x6-sample",
        "standard-5x5",
    ]

    # Second run with `--resume` skips both already-built FLPK v2 packs
    capsys.readouterr()
    rc_resume = build_v1_packs.run_build(
        [
            "--packs-dir",
            str(pdir),
            "--only",
            "standard-5x5,directed-6x6",
            "--count-override",
            "1",
            "--resume",
            "--cache-file",
            str(cdb),
        ]
    )
    assert rc_resume == 0
    assert "built=0, skipped=2" in capsys.readouterr().out
