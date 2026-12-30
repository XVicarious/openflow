"""Unified `flow-gen` subcommand CLI for OpenFlow puzzle generation, auditing, and cache ops."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import flow_generator as fg
from openflow.cache import (
    StaticCacheDB,
    check_levels_file,
    load_levels_file,
    normalize_pack_id,
)
from openflow.cli_registry import (
    ALL_SHAPE_NAMES,
    GENERATORS,
    GRAPH_2D_BOARDS,
    KNOT_BOARDS,
    LARGE_BOARDS,
    MESH_3D_BOARDS,
    MODE_VARIANTS,
    PRESETS,
    is_flpk_output_path,
    run_preset,
    write_generated_output,
)
from openflow.cli_ui import render_audit_report
from openflow.geometry import level_dedupe_key, parse_color_range
from openflow.pack import _load_levels_for_audit, audit_levels

KNOWN_SUBCOMMANDS: frozenset[str] = frozenset(
    {
        "list",
        "wizard",
        "grid",
        "shape",
        "graph",
        "knot",
        "3d",
        "voxel",
        "mode",
        "large",
        "preset",
        "audit",
        "cache",
    }
)


def _add_shared_generation_flags(
    parser: argparse.ArgumentParser,
    *,
    default_count: int | None = 10,
) -> None:
    """Attach shared generation, budget, solver, cache, and output flags to a subparser."""
    parser.add_argument(
        "-n",
        "--count",
        "--num-levels",
        dest="count",
        type=int,
        default=default_count,
        help="Target number of levels to generate.",
    )
    parser.add_argument(
        "-o",
        "--output",
        "--output-file",
        "--levels",
        dest="output",
        type=fg._parse_optional_str,
        default=None,
        metavar="PATH|none",
        help="Output path (.flp.gz / .flp writes FLPK v2 directly; .jsonl.gz / .json writes JSON).",
    )
    parser.add_argument("--title", default=None, help="Pack header title when writing .flp(.gz).")
    parser.add_argument(
        "--seed",
        type=fg._parse_optional_int,
        default=None,
        metavar="N|none",
        help="Base RNG seed, or 'none' for nondeterministic.",
    )
    parser.add_argument(
        "-j",
        "--workers",
        type=fg._parse_optional_workers,
        default=None,
        metavar="N|auto",
        help="Worker process count, or 'auto' for CPU count.",
    )
    parser.add_argument(
        "--solver",
        choices=("auto", "dfs", "backtrack", "sat", "cpsat"),
        type=str.lower,
        default=None,
        help="Solver backend ('auto', 'dfs', 'sat', or 'cpsat').",
    )
    parser.add_argument(
        "--fill-all",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Require every playable cell to be filled.",
    )
    parser.add_argument(
        "--partial",
        dest="fill_all",
        action="store_false",
        help="Allow uncolored empty cells (shorthand for --no-fill-all).",
    )
    parser.add_argument(
        "--no-self-touch",
        "--forbid-self-touch",
        dest="forbid_self_touch",
        action="store_true",
        default=None,
        help="Disallow orthogonal self-touch along a path (default).",
    )
    parser.add_argument(
        "--allow-self-touch",
        "--no-forbid-self-touch",
        dest="forbid_self_touch",
        action="store_false",
        help="Allow paths to touch themselves orthogonally.",
    )
    parser.add_argument(
        "--strict-unique",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Reject puzzles that gain extra solutions when self-touch is relaxed.",
    )
    parser.add_argument(
        "--max-seconds",
        type=fg._parse_optional_float,
        default=None,
        metavar="S|none",
        help="Wall-clock generation time limit in seconds.",
    )
    parser.add_argument(
        "--use-cache",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable or disable the unified static SQLite generation cache.",
    )
    parser.add_argument(
        "--cache-file",
        type=fg._parse_optional_str,
        default="auto",
        metavar="PATH|none",
        help="Override static SQLite cache path (default: <repo>/.cache/openflow_cache.db).",
    )
    parser.add_argument(
        "--ignore-cache-accepted",
        action="store_true",
        help="Ignore emitted_corpus skips while retaining solve_cache math.",
    )
    parser.add_argument(
        "--allow-shortfall",
        action="store_true",
        help="Exit 0 and write partial results even if fewer than --count levels were found.",
    )
    parser.add_argument(
        "--no-sort",
        action="store_true",
        help="Preserve generation order instead of sorting .flp(.gz) levels easiest -> hardest.",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Force plain stdlib progress/audit output even when Rich is installed.",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Optional JSON config file providing base defaults.",
    )
    parser.add_argument(
        "--debug",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Enable verbose debug logging.",
    )


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="flow-gen",
        description="Unified OpenFlow puzzle generator, auditor, and static cache CLI.",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Force plain stdlib output even when Rich is installed.",
    )
    sub = parser.add_subparsers(dest="subcommand", metavar="<subcommand>")

    # 1. list
    p_list = sub.add_parser("list", help="List available generators, boards, shapes, modes, and presets.")
    p_list.add_argument(
        "--category",
        choices=("all", "generators", "shape", "graph", "knot", "3d", "mode", "large", "preset"),
        default="all",
        help="Filter catalog listing by category.",
    )
    p_list.add_argument(
        "--tier",
        choices=("A", "B", "C", "sample"),
        default=None,
        help="Optional preset tier filter.",
    )
    p_list.add_argument("--json", action="store_true", help="Emit machine-readable JSON catalog.")

    # 2. wizard
    p_wiz = sub.add_parser("wizard", help="Interactive prompt to configure and run a generator.")
    p_wiz.add_argument("--plain", action="store_true", help="Force plain stdlib output.")

    # 3. grid
    p_grid = sub.add_parser(
        "grid",
        help="Generate classic 2D grids (+ walls, warps, links, bridges, partial fill).",
    )
    _add_shared_generation_flags(p_grid, default_count=None)
    p_grid.add_argument(
        "--artifact-seeds",
        action="store_true",
        help="Opt in to reseeding grid partitions from compatible cached artifacts.",
    )
    p_grid.add_argument("--rows", type=int, default=None, help="Grid row count.")
    p_grid.add_argument("--cols", type=int, default=None, help="Grid column count.")
    p_grid.add_argument("--colors", "--num-colors", dest="num_colors", default=None, help="Color count or MIN-MAX.")
    p_grid.add_argument("--color-sampling", choices=("cycle", "random"), type=str.lower, default=None)
    p_grid.add_argument("--uniqueness", choices=("any", "unique", "multi"), type=str.lower, default=None)
    p_grid.add_argument("--min-path-len", type=int, default=None)
    p_grid.add_argument("--max-path-len", type=fg._parse_optional_int, default=fg._UNSET)
    p_grid.add_argument("--wall-mode", choices=("none", "random", "courtyard"), type=str.lower, default=None)
    p_grid.add_argument("--wall-count", type=fg._parse_optional_int, default=fg._UNSET)
    p_grid.add_argument(
        "--warp-mode",
        choices=("none", "horizontal", "vertical", "torus", "mobius", "klein", "edges", "progressive"),
        type=str.lower,
        default=None,
    )
    p_grid.add_argument("--warp-count", type=fg._parse_optional_int, default=fg._UNSET)
    p_grid.add_argument("--warp-step", type=int, default=None, help="Levels per warp-count tier in progressive mode (default: 30).")
    p_grid.add_argument(
        "--link-mode",
        choices=("none", "pairs", "chain", "loop", "multi_loop", "single_line"),
        type=str.lower,
        default=None,
    )
    p_grid.add_argument("--link-count", type=fg._parse_optional_int, default=fg._UNSET)
    p_grid.add_argument("--bridges", type=int, default=0, help="Perpendicular crossing bridge count.")
    p_grid.add_argument("--max-solutions-to-find", "--max-solutions", dest="max_solutions_to_find", type=int, default=None)
    p_grid.add_argument("--max-gen-attempts", type=int, default=None)
    p_grid.add_argument("--max-total-rolls", type=fg._parse_optional_int, default=fg._UNSET)
    p_grid.add_argument("--max-gen-nodes", type=int, default=None)
    p_grid.add_argument("--max-solver-nodes", type=int, default=None)
    p_grid.add_argument("--scale-node-budgets", action=argparse.BooleanOptionalAction, default=None)
    p_grid.add_argument("--flood-prune", action=argparse.BooleanOptionalAction, default=None)
    p_grid.add_argument("--max-cache-streak", type=int, default=None)
    p_grid.add_argument("--rotate-seed", action=argparse.BooleanOptionalAction, default=None)
    p_grid.add_argument("--max-seed-rotations", type=int, default=None)
    p_grid.add_argument("--reseed-cache", action="store_true")
    p_grid.add_argument("--fill-to", type=int, default=None, metavar="N")

    # 4. shape
    p_shape = sub.add_parser("shape", help="Generate masked 2D grids and animal/party silhouettes.")
    _add_shared_generation_flags(p_shape, default_count=10)
    p_shape.add_argument(
        "--shape",
        default="donut",
        help=f"Preset shape ({', '.join((*ALL_SHAPE_NAMES, 'party-animals'))}).",
    )
    p_shape.add_argument("--mask-file", default=None, help="Custom ASCII or SVG mask file.")
    p_shape.add_argument("--rows", type=int, default=None, help="Grid row count.")
    p_shape.add_argument("--cols", type=int, default=None, help="Grid column count.")
    p_shape.add_argument("--colors", "--num-colors", dest="num_colors", default=None)
    p_shape.add_argument("--min-path-len", type=int, default=3)

    # 5. graph
    p_graph = sub.add_parser("graph", help="Generate 2D polygonal graph boards (hex, ring, star, trihex, etc.).")
    _add_shared_generation_flags(p_graph, default_count=10)
    p_graph.add_argument(
        "--board",
        default="hex-r3",
        help=f"2D graph board name or comma-separated list ({', '.join(GRAPH_2D_BOARDS)}).",
    )
    p_graph.add_argument("--colors", "--num-colors", dest="num_colors", default=None)
    p_graph.add_argument("--min-path-len", type=int, default=3)

    # 6. knot
    p_knot = sub.add_parser("knot", help="Generate over/under crossing knot puzzles.")
    _add_shared_generation_flags(p_knot, default_count=16)
    p_knot.add_argument("--board", choices=KNOT_BOARDS, default="both", help="Knot board topology.")
    p_knot.add_argument("--colors", "--num-colors", dest="num_colors", default=None)
    p_knot.add_argument("--min-path-len", type=int, default=3)

    # 7. 3d
    p_3d = sub.add_parser("3d", help="Generate rotatable 3D surface mesh puzzles.")
    _add_shared_generation_flags(p_3d, default_count=10)
    p_3d.add_argument(
        "--mesh",
        default="cube6-3",
        help=f"3D mesh name or comma-separated list ({', '.join(MESH_3D_BOARDS)}).",
    )
    p_3d.add_argument("--colors", "--num-colors", dest="num_colors", default=None)
    p_3d.add_argument("--min-path-len", type=int, default=3)

    # 8. voxel
    p_voxel = sub.add_parser("voxel", help="Generate multi-layer 3D interior voxel puzzles.")
    _add_shared_generation_flags(p_voxel, default_count=12)
    p_voxel.add_argument("--dims", default="3x3x3", help="Voxel dimensions LxHxW (comma-separated allowed).")
    p_voxel.add_argument("--colors", "--num-colors", dest="num_colors", default=None)
    p_voxel.add_argument("--min-interlayer", type=int, default=None)
    p_voxel.add_argument("--min-path-len", type=int, default=3)

    # 9. mode
    p_mode = sub.add_parser("mode", help="Generate rule-twist puzzles (directed, numbered, mirror, prism, one-stroke, partial).")
    p_mode.add_argument("variant", choices=MODE_VARIANTS, help="Rule-twist mode variant.")
    _add_shared_generation_flags(p_mode, default_count=15)
    p_mode.add_argument("--rows", type=int, default=6, help="Grid row count.")
    p_mode.add_argument("--cols", type=int, default=6, help="Grid column count.")
    p_mode.add_argument("--colors", "--num-colors", dest="num_colors", default=None)
    p_mode.add_argument("--min-path-len", type=int, default=3)
    p_mode.add_argument("--min-arrows", type=int, default=None, help="Min directed arrows (directed mode).")
    p_mode.add_argument("--max-arrows", type=int, default=7, help="Max directed arrows (directed mode).")
    p_mode.add_argument("--axis", type=int, choices=(1, 2, 3), default=None, help="Mirror axis: 1=V, 2=H, 3=180-rot.")
    p_mode.add_argument("--min-prisms", type=int, default=1, help="Min prism nodes (prism mode).")
    p_mode.add_argument("--max-prisms", type=int, default=3, help="Max prism nodes (prism mode).")
    p_mode.add_argument("--wall-count", type=int, default=None, help="Max CEGAR walls (partial mode).")

    # 10. large
    p_large = sub.add_parser("large", help="Generate MCMC scramble large boards (extreme-14x16, hex-r5, cube3d-4x4, rainbow-progression).")
    _add_shared_generation_flags(p_large, default_count=12)
    p_large.add_argument("--board", choices=LARGE_BOARDS, default="extreme-14x16", help="Large board target.")

    # 11. preset
    p_preset = sub.add_parser("preset", help="Rebuild a named catalog pack preset (e.g. `flow-gen preset standard-6x6 -n 150`).")
    p_preset.add_argument("name", help="Catalog preset ID (see `flow-gen list --category preset`).")
    _add_shared_generation_flags(p_preset, default_count=None)

    # 12. audit
    p_audit = sub.add_parser("audit", help="Audit a .flp(.gz) or .json/.jsonl(.gz) pack for duplicates and solution validity.")
    p_audit.add_argument("path", help="Path to pack or levels file.")
    p_audit.add_argument("--size", default=None, help="Optional RxC size filter.")
    p_audit.add_argument("--strict", action="store_true", help="Return non-zero if any D4/exact duplicate is detected.")
    p_audit.add_argument("--plain", action="store_true", help="Force plain stdlib output.")

    # 13. cache
    p_cache = sub.add_parser("cache", help="Inspect and manage solve, emitted, and artifact caches.")
    cache_sub = p_cache.add_subparsers(dest="cache_action", metavar="<action>", required=True)

    p_cstats = cache_sub.add_parser("stats", help="Display solve, emitted, and artifact statistics.")
    p_cstats.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")
    p_cstats.add_argument("--artifact-dir", default=None, help="Optional content-addressed artifact directory.")
    p_cstats.add_argument("--json", action="store_true", help="Output JSON.")

    p_cseed = cache_sub.add_parser("seed-packs", help="Seed emitted_corpus from existing .flp(.gz) packs.")
    p_cseed.add_argument("packs_dir", nargs="?", default="packs", help="Directory containing .flp(.gz) packs.")
    p_cseed.add_argument("--replace", action="store_true", help="Replace existing corpus rows per seeded pack.")
    p_cseed.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")

    p_cseed_artifacts = cache_sub.add_parser(
        "seed-artifacts", help="Import solution-witness candidates from existing .flp(.gz) packs."
    )
    p_cseed_artifacts.add_argument("packs_dir", nargs="?", default="packs", help="Directory containing pack files.")
    p_cseed_artifacts.add_argument("--replace", action="store_true", help="Replace artifacts sourced from each pack.")
    p_cseed_artifacts.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")
    p_cseed_artifacts.add_argument("--artifact-dir", default=None, help="Optional content-addressed artifact directory.")

    p_c_artifacts = cache_sub.add_parser("artifacts", help="List artifact metadata without loading payloads.")
    p_c_artifacts.add_argument("--mode", default=None, help="Filter by generator mode.")
    p_c_artifacts.add_argument("--rows", type=int, default=None)
    p_c_artifacts.add_argument("--cols", type=int, default=None)
    p_c_artifacts.add_argument("--include-unverified", action="store_true")
    p_c_artifacts.add_argument("--limit", type=int, default=100)
    p_c_artifacts.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")
    p_c_artifacts.add_argument("--artifact-dir", default=None, help="Optional content-addressed artifact directory.")
    p_c_artifacts.add_argument("--json", action="store_true", help="Output JSON.")

    p_cclear_artifacts = cache_sub.add_parser("clear-artifacts", help="Remove artifacts imported from a source pack.")
    p_cclear_artifacts.add_argument("source_id", help="Source pack ID or filename.")
    p_cclear_artifacts.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")
    p_cclear_artifacts.add_argument("--artifact-dir", default=None, help="Optional content-addressed artifact directory.")

    p_cclear_artifact = cache_sub.add_parser("clear-artifact", help="Remove one artifact and its unreferenced payload.")
    p_cclear_artifact.add_argument("artifact_hash", help="64-character SHA-256 artifact hash.")
    p_cclear_artifact.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")
    p_cclear_artifact.add_argument("--artifact-dir", default=None, help="Optional content-addressed artifact directory.")

    p_cclear = cache_sub.add_parser("clear-pack", help="Remove a pack's emitted_corpus rows while keeping solve_cache intact.")
    p_cclear.add_argument("pack_id", help="Pack ID or filename (e.g. `standard-6x6`).")
    p_cclear.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")

    p_copt = cache_sub.add_parser("optimize", help="Run PRAGMA optimize, WAL checkpoint, and VACUUM on the cache DB.")
    p_copt.add_argument("--cache-file", default=None, help="Optional SQLite cache DB path.")

    return parser


# =============================================================================
# LEGACY FLAT-FLAG TRANSLATION & DEPRECATION SHIM
# =============================================================================


def format_legacy_equivalent_command(argv: Sequence[str]) -> tuple[list[str], str]:
    """Translate legacy `flow-gen --rows ...` or `flow-gen --check ...` argv to new subcommand argv."""
    tokens = list(argv)
    for idx, tok in enumerate(tokens):
        if tok == "--check" and idx + 1 < len(tokens):
            target = tokens[idx + 1]
            new_argv = ["audit", target]
            return new_argv, f"flow-gen audit {shlex.quote(target)}"
        if tok.startswith("--check="):
            target = tok.split("=", 1)[1]
            new_argv = ["audit", target]
            return new_argv, f"flow-gen audit {shlex.quote(target)}"

    rewritten: list[str] = ["grid"]
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--num-levels":
            rewritten.append("-n")
        elif tok.startswith("--num-levels="):
            rewritten.extend(["-n", tok.split("=", 1)[1]])
            i += 1
            continue
        elif tok in ("--output-file", "--levels"):
            rewritten.append("-o")
        elif tok.startswith(("--output-file=", "--levels=")):
            rewritten.extend(["-o", tok.split("=", 1)[1]])
            i += 1
            continue
        else:
            rewritten.append(tok)
        i += 1
    pretty = "flow-gen " + " ".join(shlex.quote(x) for x in rewritten)
    return rewritten, pretty


# =============================================================================
# SUBCOMMAND HANDLERS
# =============================================================================


def _handle_list(args: argparse.Namespace) -> int:
    cat = args.category
    tier_filter = args.tier
    presets_filtered = [
        spec
        for spec in PRESETS.values()
        if (tier_filter is None or spec.tier == tier_filter)
    ]

    if args.json:
        payload = {
            "generators": {
                k: {"category": g.category, "description": g.description}
                for k, g in GENERATORS.items()
            },
            "shapes": list(ALL_SHAPE_NAMES),
            "graphs_2d": list(GRAPH_2D_BOARDS),
            "knots": list(KNOT_BOARDS),
            "meshes_3d": list(MESH_3D_BOARDS),
            "modes": list(MODE_VARIANTS),
            "large": list(LARGE_BOARDS),
            "presets": [
                {
                    "id": p.id,
                    "v1_pack_id": p.v1_pack_id,
                    "title": p.title,
                    "tier": p.tier,
                    "default_count": p.default_count,
                    "category": p.category,
                    "generator": p.generator,
                }
                for p in presets_filtered
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    if cat in ("all", "generators"):
        print("Generators:")
        for name, g in GENERATORS.items():
            print(f"  {name:<10}  {g.description}")
        print()
    if cat in ("all", "shape"):
        print(f"Shapes & Silhouettes ({len(ALL_SHAPE_NAMES)}): {', '.join(ALL_SHAPE_NAMES)}\n")
    if cat in ("all", "graph"):
        print(f"2D Graph Boards ({len(GRAPH_2D_BOARDS)}): {', '.join(GRAPH_2D_BOARDS)}\n")
    if cat in ("all", "knot"):
        print(f"Crossing Knots ({len(KNOT_BOARDS)}): {', '.join(KNOT_BOARDS)}\n")
    if cat in ("all", "3d"):
        print(f"3D Surface Meshes ({len(MESH_3D_BOARDS)}): {', '.join(MESH_3D_BOARDS)}\n")
    if cat in ("all", "mode"):
        print(f"Rule-Twist Modes ({len(MODE_VARIANTS)}): {', '.join(MODE_VARIANTS)}\n")
    if cat in ("all", "large"):
        print(f"Large Scramble Boards ({len(LARGE_BOARDS)}): {', '.join(LARGE_BOARDS)}\n")
    if cat in ("all", "preset"):
        print(f"Catalog Presets ({len(presets_filtered)}):")
        for p in presets_filtered:
            print(
                f"  {p.id:<28} tier={p.tier:<6} n={p.default_count:<4} "
                f"gen={p.generator:<6} title={p.title}"
            )
    return 0


def _handle_cache(args: argparse.Namespace) -> int:
    action = args.cache_action
    db = StaticCacheDB(args.cache_file, artifact_dir=getattr(args, "artifact_dir", None))
    try:
        if action == "stats":
            st = db.stats()
            if getattr(args, "json", False):
                print(json.dumps(st, indent=2))
            else:
                print(f"Cache DB:          {st['path']}")
                print(f"Size on disk:      {st['size_bytes']:,} B")
                print(
                    f"solve_cache:       {st['solve_cache_total']:,} entries across "
                    f"{st['distinct_boards']} board domain(s) (capped={st['solve_cache_capped']:,})"
                )
                print(f"  by status:       {st['solve_cache_by_status']}")
                print(
                    f"emitted_corpus:    {st['emitted_total']:,} levels across "
                    f"{st['emitted_packs']} pack(s)"
                )
                print(
                    f"generator_runs:    {st['generator_runs_total']:,} run(s) across "
                    f"{st['generator_presets']} preset(s)"
                )
                print(
                    f"artifacts:         {st['artifact_total']:,} stored "
                    f"({st['artifact_verified']:,} witness-verified), "
                    f"{st['artifact_payload_bytes']:,} indexed payload bytes"
                )
            return 0
        if action == "seed-packs":
            seeded = db.seed_packs(args.packs_dir, replace=bool(args.replace))
            total = sum(seeded.values())
            print(f"Seeded {total:,} level(s) across {len(seeded)} pack(s) from {args.packs_dir}.")
            return 0
        if action == "seed-artifacts":
            imported = db.seed_artifacts_from_packs(args.packs_dir, replace=bool(args.replace))
            total = sum(imported.values())
            print(
                f"Imported {total:,} artifact candidate(s) across {len(imported)} pack(s) "
                f"from {args.packs_dir}."
            )
            return 0
        if action == "artifacts":
            entries = db.find_artifacts(
                mode=args.mode,
                rows=args.rows,
                cols=args.cols,
                verified_only=not args.include_unverified,
                limit=args.limit,
            )
            if args.json:
                print(json.dumps(entries, indent=2))
            else:
                for entry in entries:
                    print(
                        f"{entry['artifact_hash']}  {entry['rows']}x{entry['cols']} "
                        f"{entry['mode']}  {entry['validation_status']} "
                        f"proof={entry['proof_status']}  uses={entry['use_count']}"
                    )
                print(f"{len(entries)} artifact(s)")
            return 0
        if action == "clear-artifacts":
            source_id = normalize_pack_id(args.source_id)
            removed = db.remove_artifacts(source_id=source_id)
            print(f"Removed {removed:,} artifact(s) sourced only from {source_id!r}.")
            return 0
        if action == "clear-artifact":
            removed = db.remove_artifacts(artifact_hash=args.artifact_hash)
            print(f"Removed {removed:,} artifact(s).")
            return 0
        if action == "clear-pack":
            removed = db.clear_pack(args.pack_id)
            print(
                f"Cleared {removed:,} emitted_corpus level(s) for pack {normalize_pack_id(args.pack_id)!r} "
                "(solve_cache retained)."
            )
            return 0
        if action == "optimize":
            res = db.optimize()
            print(
                f"Optimized cache DB ({res['before_bytes']:,} B -> {res['after_bytes']:,} B)."
            )
            return 0
    finally:
        db.close()
    return 2


def _handle_audit(args: argparse.Namespace) -> int:
    in_path = Path(args.path)
    if not in_path.is_file():
        print(f"File not found: {in_path}", file=sys.stderr)
        return 1

    lower = in_path.name.lower()
    if not lower.endswith((".flp", ".flp.gz")):
        rc = check_levels_file(str(in_path))
        if rc != 0:
            return rc

    try:
        levels = _load_levels_for_audit(in_path)
    except Exception as exc:
        print(f"Failed to decode {in_path}: {exc}", file=sys.stderr)
        return 1

    res = audit_levels(levels, size=args.size)
    if not render_audit_report(res):
        print(
            f"Total audited: {res['total']} | Unique exact: {res['unique_exact']} "
            f"(dups={res['dup_exact']}) | Unique D4+color: {res['unique_d4']} "
            f"(dups={res['dup_d4']}) | Avg fun: {res['avg_fun_score']:.2f}"
        )
    if res["total"] == 0:
        return 1
    if args.strict and (res["dup_exact"] > 0 or res["dup_color"] > 0 or res["dup_d4"] > 0):
        return 1
    return 0


def _collect_opts(args: argparse.Namespace) -> dict[str, Any]:
    opts: dict[str, Any] = {}
    if getattr(args, "config", None):
        opts["base_config"] = fg.load_config(args.config)
    for k, v in vars(args).items():
        if k in ("subcommand", "config"):
            continue
        if v is fg._UNSET:
            continue
        if v is not None or k in (
            "max_path_len",
            "wall_count",
            "warp_count",
            "link_count",
            "max_total_rolls",
            "max_seconds",
            "workers",
            "seed",
            "cache_file",
            "output",
        ):
            # Only set explicit None if user actually passed a nullable flag (not default None).
            if v is not None:
                opts[k] = v
            elif k == "cache_file" and v is None:
                opts["cache_file"] = None
    return opts


def _handle_grid(args: argparse.Namespace, *, legacy_mode: bool = False) -> int:
    base_cfg: dict[str, Any] = {}
    cfg_path = args.config or ("config.json" if legacy_mode and Path("config.json").is_file() else None)
    if cfg_path:
        base_cfg = fg.load_config(cfg_path)

    opts = _collect_opts(args)
    if base_cfg:
        opts["base_config"] = base_cfg

    rows = int(opts.get("rows", base_cfg.get("rows", 5)))
    cols = int(opts.get("cols", base_cfg.get("cols", 5)))
    opts["rows"] = rows
    opts["cols"] = cols

    count_val = opts.get("count", base_cfg.get("num_levels", 10))
    target_count = int(count_val)
    opts["count"] = target_count

    out_val = args.output if args.output is not None else (base_cfg.get("output_file") if legacy_mode else None)
    existing: list[dict[str, Any]] = []
    existing_keys: set[str] = set()

    if out_val and not is_flpk_output_path(out_val):
        out_p = Path(out_val)
        if out_p.is_file():
            loaded = load_levels_file(out_p)
            existing = loaded
            fill_all = bool(opts.get("fill_all", base_cfg.get("fill_all", True)))
            nst = bool(opts.get("forbid_self_touch", base_cfg.get("forbid_self_touch", True)))
            min_pl = int(opts.get("min_path_len", base_cfg.get("min_path_len", 3)))
            cmin, cmax = parse_color_range(
                opts.get("num_colors", base_cfg.get("num_colors", "auto")),
                rows,
                cols,
                fill_all,
                min_pl,
            )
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
                    existing_keys.add(level_dedupe_key(item))
                    match_count += 1
            if args.fill_to is not None:
                if args.fill_to < 0:
                    print("--fill-to must be >= 0", file=sys.stderr)
                    return 2
                target_count = max(0, int(args.fill_to) - match_count)
                opts["count"] = target_count

    if existing_keys:
        opts["existing_keys"] = existing_keys
    if out_val:
        opts["output"] = out_val

    levels = GENERATORS["grid"].runner(opts)
    shortfall = len(levels) < target_count
    print(f"Generated {len(levels)}/{target_count} level(s) ({rows}x{cols}).")

    if out_val and (levels or target_count == 0):
        if is_flpk_output_path(out_val):
            if levels:
                written = write_generated_output(
                    levels,
                    out_val,
                    title=args.title,
                    fill_all=opts.get("fill_all"),
                    forbid_self_touch=opts.get("forbid_self_touch"),
                    sort_by_difficulty=not args.no_sort,
                )
                print(f"Wrote FLPK v2 pack ({len(levels)} levels) -> {written}")
        else:
            combined = existing + levels
            written = write_generated_output(combined, out_val, sort_by_difficulty=False)
            print(f"Wrote {len(combined)} level(s) -> {written}")

    if shortfall and not args.allow_shortfall:
        return 1
    return 0


def _handle_generic_generator(gen_name: str, args: argparse.Namespace) -> int:
    opts = _collect_opts(args)
    target_count = int(opts.get("count", 10))
    levels = GENERATORS[gen_name].runner(opts)
    shortfall = len(levels) < target_count
    print(f"Generated {len(levels)}/{target_count} level(s) [{gen_name}].")

    if args.output and levels:
        written = write_generated_output(
            levels,
            args.output,
            title=args.title,
            fill_all=opts.get("fill_all"),
            forbid_self_touch=opts.get("forbid_self_touch"),
            sort_by_difficulty=not args.no_sort,
        )
        fmt_label = "FLPK v2 pack" if is_flpk_output_path(written) else "levels file"
        print(f"Wrote {fmt_label} ({len(levels)} levels) -> {written}")

    if shortfall and not args.allow_shortfall:
        return 1
    return 0


def _handle_preset(args: argparse.Namespace) -> int:
    opts = _collect_opts(args)
    preset_name = opts.pop("name")
    spec, levels = run_preset(preset_name, opts)
    target_count = int(opts.get("count") or spec.default_count)
    shortfall = len(levels) < target_count
    out_path = args.output or f"packs/{spec.id}.flp.gz"
    print(f"Preset {spec.id}: generated {len(levels)}/{target_count} level(s).")

    if levels and str(out_path).lower() not in ("none", "null"):
        written = write_generated_output(
            levels,
            out_path,
            title=args.title or spec.title,
            category=spec.category,
            tags=spec.tags,
            sort_by_difficulty=not args.no_sort,
        )
        print(f"Wrote {written} ({written.stat().st_size:,} B).")

    if shortfall and not args.allow_shortfall:
        return 1
    return 0


def run_wizard(input_fn: Callable[[str], str] = input) -> int:
    """Interactive CLI prompt (mode -> shape/size -> count -> output)."""
    print("OpenFlow Level Generator Wizard")
    print("Categories: grid, shape, graph, knot, 3d, voxel, mode, large, preset")
    cat = (input_fn("Select category [grid]: ").strip().lower() or "grid")
    if cat not in GENERATORS and cat != "preset":
        print(f"Unknown category: {cat!r}", file=sys.stderr)
        return 2

    argv: list[str] = [cat]
    if cat == "preset":
        pname = input_fn("Preset name [standard-6x6]: ").strip() or "standard-6x6"
        argv.append(pname)
    elif cat == "grid":
        size = input_fn("Grid size RxC [6x6]: ").strip().lower() or "6x6"
        r_str, c_str = size.split("x", 1) if "x" in size else (size, size)
        argv.extend(["--rows", r_str, "--cols", c_str])
    elif cat == "shape":
        sh = input_fn("Shape preset [donut]: ").strip() or "donut"
        argv.extend(["--shape", sh])
    elif cat == "graph":
        bd = input_fn("Graph board [hex-r3]: ").strip() or "hex-r3"
        argv.extend(["--board", bd])
    elif cat == "knot":
        bd = input_fn("Knot board [both]: ").strip() or "both"
        argv.extend(["--board", bd])
    elif cat == "3d":
        ms = input_fn("3D mesh [cube6-3]: ").strip() or "cube6-3"
        argv.extend(["--mesh", ms])
    elif cat == "voxel":
        dm = input_fn("Voxel dims LxHxW [3x3x3]: ").strip() or "3x3x3"
        argv.extend(["--dims", dm])
    elif cat == "mode":
        vr = input_fn(f"Mode variant ({'/'.join(MODE_VARIANTS)}) [directed]: ").strip() or "directed"
        argv.append(vr)
    elif cat == "large":
        lb = input_fn("Large board [extreme-14x16]: ").strip() or "extreme-14x16"
        argv.extend(["--board", lb])

    cnt = input_fn("Level count [10]: ").strip() or "10"
    out = input_fn("Output path (.flp.gz or .jsonl.gz) [wizard-pack.flp.gz]: ").strip() or "wizard-pack.flp.gz"
    argv.extend(["-n", cnt, "-o", out])
    print(f"Running: flow-gen {' '.join(shlex.quote(a) for a in argv)}")
    return run_cli(argv)


def run_cli(argv: Sequence[str] | None = None) -> int:
    """Parse `argv` (routing legacy flat flags with a deprecation warning) and execute."""
    raw_args = list(sys.argv[1:] if argv is None else argv)
    parser = build_cli_parser()

    if not raw_args:
        parser.print_help()
        return 0

    legacy_mode = False
    first = raw_args[0]
    if first not in KNOWN_SUBCOMMANDS and first not in ("-h", "--help"):
        # Check whether `--plain` precedes a known subcommand (e.g. `flow-gen --plain list`).
        if not (first == "--plain" and len(raw_args) > 1 and raw_args[1] in KNOWN_SUBCOMMANDS):
            new_argv, pretty = format_legacy_equivalent_command(raw_args)
            print(
                f"DEPRECATION WARNING: Legacy flat CLI flags are deprecated; use:\n  {pretty}",
                file=sys.stderr,
            )
            raw_args = new_argv
            legacy_mode = raw_args[0] == "grid"

    try:
        args = parser.parse_args(raw_args)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    if getattr(args, "plain", False):
        os.environ["OPENFLOW_PLAIN_CLI"] = "1"

    fg.install_signal_handlers()
    fg.setup_logging(bool(getattr(args, "debug", False)))

    cmd = args.subcommand
    try:
        if cmd == "list":
            return _handle_list(args)
        if cmd == "wizard":
            return run_wizard()
        if cmd == "cache":
            return _handle_cache(args)
        if cmd == "audit":
            return _handle_audit(args)
        if cmd == "grid":
            return _handle_grid(args, legacy_mode=legacy_mode)
        if cmd in ("shape", "graph", "knot", "3d", "voxel", "mode", "large"):
            return _handle_generic_generator(cmd, args)
        if cmd == "preset":
            return _handle_preset(args)
    except KeyError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"Generation failed: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 2


def main() -> None:
    sys.exit(run_cli())


if __name__ == "__main__":
    main()
