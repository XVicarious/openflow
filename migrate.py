#!/usr/bin/env python3
"""
Audit and migrate an existing levels.json file in place (with .bak backup).
- Preserves existing fields (compatible with flow_generator.py & viewer)
- Backfills `metrics`
- Verifies path validity + explicit forbid_self_touch
- Optionally deduplicates exact or D4+color-orbit duplicates
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from flow_generator import (
    compute_level_metrics,
    level_dedupe_key,
    verify_solution_paths,
)


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate and audit levels.json")
    parser.add_argument("input_json", help="Path to existing levels.json")
    parser.add_argument("--output", default=None, help="Output path (default: overwrite input)")
    parser.add_argument(
        "--dedupe",
        choices=("none", "exact", "orbit"),
        default="none",
        help="Deduplication mode when writing migrated output",
    )
    parser.add_argument(
        "--drop-invalid",
        action="store_true",
        help="Remove entries that fail path or forbid_self_touch checks",
    )
    parser.add_argument("--no-backup", action="store_true", help="Skip creating .bak on overwrite")
    args = parser.parse_args()

    in_path = Path(args.input_json)
    out_path = Path(args.output) if args.output else in_path
    items: list[dict] = json.loads(in_path.read_text(encoding="utf-8"))

    seen_exact: set[str] = set()
    seen_orbit: set[str] = set()
    sig_counts: dict[str, int] = {}
    for it in items:
        if it.get("sig"):
            sig_counts[it["sig"]] = sig_counts.get(it["sig"], 0) + 1

    migrated: list[dict] = []
    stats = {
        "total": len(items),
        "invalid": 0,
        "exact_dups": 0,
        "orbit_dups": 0,
        "sig_collisions": sum(1 for c in sig_counts.values() if c > 1),
        "metrics_added": 0,
    }

    for it in items:
        rows = int(it["rows"])
        cols = int(it["cols"])
        fill_all = bool(it.get("fill_all", True))
        nst = bool(it.get("forbid_self_touch", True))
        sols = it.get("solutions") or []

        valid = bool(sols) and verify_solution_paths(sols[0], it["puzzle"], rows, cols, fill_all, nst)[0]
        if not valid:
            stats["invalid"] += 1
            if args.drop_invalid:
                continue

        exact_key = json.dumps(it["puzzle"], separators=(",", ":"))
        orbit_key = level_dedupe_key(it)
        is_exact_dup = exact_key in seen_exact
        is_orbit_dup = orbit_key in seen_orbit
        if is_exact_dup:
            stats["exact_dups"] += 1
        if is_orbit_dup:
            stats["orbit_dups"] += 1

        if args.dedupe == "exact" and is_exact_dup:
            continue
        if args.dedupe == "orbit" and is_orbit_dup:
            continue

        seen_exact.add(exact_key)
        seen_orbit.add(orbit_key)

        if "metrics" not in it:
            it["metrics"] = compute_level_metrics(it)
            stats["metrics_added"] += 1
        migrated.append(it)

    for idx, it in enumerate(migrated, 1):
        it["level"] = idx

    if out_path == in_path and not args.no_backup:
        bak = in_path.with_name(f"{in_path.name}.bak")
        shutil.copy2(in_path, bak)

    tmp = out_path.with_name(f"{out_path.name}.tmp")
    tmp.write_text(json.dumps(migrated, indent=2), encoding="utf-8")
    tmp.replace(out_path)

    print(json.dumps({**stats, "output_count": len(migrated), "output": str(out_path)}, indent=2))


if __name__ == "__main__":
    main()

