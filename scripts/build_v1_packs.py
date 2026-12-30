#!/usr/bin/env python3
"""Batch builder for all OpenFlow v1.0.0 FLPK v2 packs (Tier A, Tier B, and `-sample` teasers).

Intended for local CPU execution (0% token usage):
  uv run python scripts/build_v1_packs.py --resume
"""

from __future__ import annotations

import argparse
import gzip
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from openflow.cache import StaticCacheDB, normalize_pack_id
from openflow.cli_registry import GENERATORS, PRESETS, PresetSpec, write_generated_output
from openflow.pack import (
    VERSION_V2,
    _decode_pack_to_dicts,
    audit_levels,
    decode_pack,
    write_manifest,
)


def _select_presets(
    *,
    tiers: Sequence[str],
    only: set[str],
    skip: set[str],
) -> list[PresetSpec]:
    tier_order = {"A": 0, "B": 1, "C": 2, "sample": 3}
    allowed_tiers = {t.strip() for t in tiers if t.strip()}
    selected: list[PresetSpec] = []
    for spec in PRESETS.values():
        if spec.tier not in allowed_tiers:
            continue
        if only and spec.id not in only and spec.v1_pack_id not in only:
            continue
        if spec.id in skip or spec.v1_pack_id in skip:
            continue
        selected.append(spec)
    selected.sort(key=lambda s: (tier_order.get(s.tier, 9), s.id))
    return selected


def _is_already_v2_complete(path: Path, min_levels: int) -> bool:
    if not path.is_file():
        return False
    try:
        with gzip.open(path, "rb") as f:
            raw = f.read()
        dec = decode_pack(raw)
        return dec.get("version") == VERSION_V2 and len(dec.get("levels") or []) >= min_levels
    except Exception:
        return False


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Regenerate all OpenFlow v1.0.0 FLPK v2 packs, audit for duplicates, and rebuild manifest.json."
    )
    parser.add_argument("--packs-dir", default="packs", help="Target output directory (default: packs).")
    parser.add_argument(
        "--tiers",
        default="A,B,C,sample",
        help="Comma-separated preset tiers to build (subset of A,B,C,sample).",
    )
    parser.add_argument("--only", default="", help="Comma-separated preset IDs to build exclusively.")
    parser.add_argument("--skip", default="", help="Comma-separated preset IDs to skip.")
    parser.add_argument("--count-override", type=int, default=None, help="Override level count for every preset.")
    parser.add_argument("--resume", action="store_true", help="Skip packs already present as FLPK v2 at target count.")
    parser.add_argument("-j", "--workers", default=None, help="Worker process count or 'auto'.")
    parser.add_argument(
        "--solver",
        choices=("auto", "dfs", "sat", "cpsat"),
        default="auto",
        help="Solver backend (default: auto).",
    )
    parser.add_argument("--cache-file", default="auto", help="Static SQLite cache DB path.")
    parser.add_argument("--max-seconds", type=float, default=None, help="Per-pack wall-clock limit in seconds.")
    parser.add_argument("--seed", type=int, default=20261001, help="Base deterministic v1.0 seed.")
    parser.add_argument(
        "--clean-deferred",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Remove pre-1.0 non-sample filenames when writing Tier C *-sample.flp.gz teasers.",
    )
    parser.add_argument(
        "--audit",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Audit every generated pack for duplicates before continuing.",
    )
    parser.add_argument(
        "--manifest",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Rebuild <packs-dir>/manifest.json after pack generation.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print build schedule without generating levels.")
    return parser


def run_build(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    packs_dir = Path(args.packs_dir)
    tiers = [t.strip() for t in args.tiers.split(",") if t.strip()]
    only = {normalize_pack_id(x.strip()) for x in args.only.split(",") if x.strip()}
    skip = {normalize_pack_id(x.strip()) for x in args.skip.split(",") if x.strip()}

    presets = _select_presets(tiers=tiers, only=only, skip=skip)
    if not presets:
        print("No presets matched the requested filters.", file=sys.stderr)
        return 2

    workers_val: int | None = None
    if args.workers and str(args.workers).strip().lower() not in ("auto", "none", "null"):
        workers_val = int(args.workers)

    if args.dry_run:
        print(f"Dry run: {len(presets)} pack(s) scheduled into {packs_dir}/")
        for idx, spec in enumerate(presets, 1):
            target_n = args.count_override if args.count_override is not None else spec.default_count
            out_file = f"{spec.v1_pack_id}.flp.gz"
            print(
                f"  [{idx:>2}/{len(presets)}] tier={spec.tier:<6} {out_file:<34} "
                f"n={target_n:<4} gen={spec.generator} title={spec.v1_title!r}"
            )
        return 0

    packs_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    built = 0
    skipped = 0
    failures: list[str] = []

    for idx, spec in enumerate(presets, 1):
        target_n = args.count_override if args.count_override is not None else spec.default_count
        out_stem = spec.v1_pack_id
        out_title = spec.v1_title
        out_path = packs_dir / f"{out_stem}.flp.gz"

        if args.resume:
            if _is_already_v2_complete(out_path, target_n) or (
                spec.id == "kids-4x4"
                and (packs_dir / "kids-4x4-sample.flp.gz").is_file()
                and _is_already_v2_complete(packs_dir / "kids-4x4-sample.flp.gz", 10)
            ):
                print(f"[{idx:>2}/{len(presets)}] SKIP (up-to-date FLPK v2): {out_path.name}")
                skipped += 1
                continue

        print(f"[{idx:>2}/{len(presets)}] BUILD tier={spec.tier} {out_path.name} (target={target_n})...")
        p_t0 = time.perf_counter()
        runner_opts: dict[str, Any] = {
            "count": target_n,
            "replace_pack": True,
            "output": str(out_path),
            "solver": args.solver,
            "cache_file": args.cache_file,
            "workers": workers_val,
            "max_seconds": args.max_seconds,
            "seed": args.seed + idx * 97,
            "rotate_seed": False,
            **spec.params,
        }

        try:
            levels = GENERATORS[spec.generator].runner(runner_opts)
        except Exception as exc:
            print(f"  ERROR generating {spec.id}: {exc}", file=sys.stderr)
            failures.append(spec.id)
            continue

        # Handle kids-4x4 unique ceiling (<120 -> emit kids-4x4-sample.flp.gz per v1.0 policy).
        if spec.id == "kids-4x4" and args.count_override is None and 0 < len(levels) < 120:
            out_stem = "kids-4x4-sample"
            out_title = "Kids Pack 4x4 (Sample)"
            out_path = packs_dir / f"{out_stem}.flp.gz"
            stale_full = packs_dir / "kids-4x4.flp.gz"
            if args.clean_deferred and stale_full.is_file():
                stale_full.unlink()
            print(
                f"  NOTE: kids-4x4 unique space yielded {len(levels)} levels (<120); "
                f"emitting {out_path.name}."
            )
        elif len(levels) < target_n:
            print(
                f"  SHORTFALL on {spec.id}: generated {len(levels)}/{target_n} levels.",
                file=sys.stderr,
            )
            failures.append(spec.id)
            continue

        written = write_generated_output(
            levels,
            out_path,
            title=out_title,
            category=spec.category,
            tags=spec.tags,
            sort_by_difficulty=True,
        )

        if args.clean_deferred and spec.tier == "C" and out_stem != spec.id:
            stale_path = packs_dir / f"{spec.id}.flp.gz"
            if stale_path.is_file():
                stale_path.unlink()

        if args.audit:
            with gzip.open(written, "rb") as f:
                dec = decode_pack(f.read())
            aud = audit_levels(_decode_pack_to_dicts(dec))
            is_grid_only = all(rec.get("board_kind") != "topology" for rec in dec["levels"])
            has_mode_tlvs = any(
                any(k in rec for k in ("directed_edges", "length_hints", "prism_nodes", "mirror_axis", "bridges", "blocked", "walls", "warps", "links"))
                for rec in dec["levels"]
            )
            dup_cnt = aud["dup_d4"] if (is_grid_only and not has_mode_tlvs) else aud["dup_exact"]
            if dup_cnt > 0:
                print(
                    f"  AUDIT FAILED on {written.name}: detected {dup_cnt} duplicate(s)!",
                    file=sys.stderr,
                )
                failures.append(spec.id)
                continue

        dt = time.perf_counter() - p_t0
        print(
            f"  OK {written.name}: {len(levels)} levels, {written.stat().st_size:,} B in {dt:.1f}s"
        )
        built += 1

    if args.manifest and not failures:
        manifest, mpath = write_manifest(packs_dir)
        print(f"Rebuilt manifest ({len(manifest['packs'])} packs) -> {mpath}")

    if args.cache_file and str(args.cache_file).lower() not in ("none", "null"):
        db = StaticCacheDB(args.cache_file)
        try:
            st = db.stats()
            print(
                f"Static cache summary: solve_cache={st['solve_cache_total']:,} | "
                f"emitted_corpus={st['emitted_total']:,} ({st['size_bytes']:,} B)"
            )
        finally:
            db.close()

    total_dt = time.perf_counter() - t0
    print(
        f"Done in {total_dt:.1f}s: built={built}, skipped={skipped}, failed={len(failures)}."
    )
    return 1 if failures else 0


def main() -> None:
    sys.exit(run_build())


if __name__ == "__main__":
    main()
