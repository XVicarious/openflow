"""SQLite deduplication cache and level file I/O."""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3
from pathlib import Path

from openflow.geometry import (
    level_dedupe_key,
    verify_solution_paths,
)

logger = logging.getLogger(__name__)


def _is_jsonl_path(p: Path) -> bool:
    name = p.name.lower()
    return name.endswith(".jsonl") or name.endswith(".jsonl.gz")


def _is_gzip_path(p: Path) -> bool:
    return p.name.lower().endswith(".gz")


def load_levels_file(path: str | Path) -> list[dict]:
    p = Path(path)
    opener = gzip.open if _is_gzip_path(p) else open
    if _is_jsonl_path(p):
        items: list[dict] = []
        with opener(p, "rt", encoding="utf-8") as f:
            for line_no, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"Invalid JSON on line {line_no} of {p}: {exc}") from exc
                if not isinstance(obj, dict):
                    raise ValueError(f"Expected JSON object on line {line_no} of {p}")
                items.append(obj)
        return items
    with opener(p, "rt", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {p.resolve()}")
    return data


def save_levels_file(path: str | Path, levels: list[dict]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.tmp")
    is_gz = _is_gzip_path(p)
    is_jsonl = _is_jsonl_path(p)

    if is_jsonl:
        if is_gz:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                for item in levels:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
        else:
            with tmp.open("w", encoding="utf-8") as f:
                for item in levels:
                    f.write(json.dumps(item, separators=(",", ":")))
                    f.write("\n")
    else:
        payload = json.dumps(levels, indent=2)
        if is_gz:
            with gzip.open(tmp, "wt", encoding="utf-8") as f:
                f.write(payload)
        else:
            tmp.write_text(payload, encoding="utf-8")

    tmp.replace(p)


def check_levels_file(path: str, forbid_self_touch_override: bool | None = None) -> int:
    p = Path(path)
    if not p.is_file():
        logger.error("Levels file not found: %s", p.resolve())
        return 1
    try:
        data = load_levels_file(p)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        logger.error("Failed to read %s: %s", p.resolve(), exc)
        return 1

    seen_exact: dict[str, int] = {}
    seen_canon: dict[str, int] = {}
    seen_sigs: dict[str, int] = {}
    issues = 0

    for idx, item in enumerate(data, 1):
        lvl_id = item.get("level", idx)
        rows = int(item["rows"])
        cols = int(item["cols"])
        fill_all = bool(item.get("fill_all", True))
        nst = (
            bool(item.get("forbid_self_touch", True))
            if forbid_self_touch_override is None
            else forbid_self_touch_override
        )
        puzzle = item["puzzle"]
        sols = item.get("solutions") or []

        if not sols:
            logger.warning("Level %s: missing solutions", lvl_id)
            issues += 1
        else:
            ok, reason = verify_solution_paths(
                sols[0],
                puzzle,
                rows,
                cols,
                fill_all,
                nst,
                walls=item.get("walls"),
                warps=item.get("warps"),
                links=item.get("links"),
            )
            if not ok:
                logger.warning("Level %s: invalid solution (%s)", lvl_id, reason)
                issues += 1

        exact_key = json.dumps(puzzle, separators=(",", ":"))
        if exact_key in seen_exact:
            logger.warning("Level %s: exact puzzle duplicate of level %s", lvl_id, seen_exact[exact_key])
            issues += 1
        else:
            seen_exact[exact_key] = lvl_id

        ckey = level_dedupe_key(item)
        if ckey in seen_canon:
            logger.info("Level %s: D4+color-orbit duplicate of level %s", lvl_id, seen_canon[ckey])
        else:
            seen_canon[ckey] = lvl_id

        sig = item.get("sig")
        if sig:
            if sig in seen_sigs:
                logger.debug("Level %s: sig collision with level %s", lvl_id, seen_sigs[sig])
            else:
                seen_sigs[sig] = lvl_id

    logger.info(
        "Audit complete: %d levels, %d unique exact puzzles, %d unique D4+color orbits, %d unique sigs, %d issues.",
        len(data),
        len(seen_exact),
        len(seen_canon),
        len(seen_sigs),
        issues,
    )
    return 1 if issues else 0


class SQLiteCache:
    """Parent-owned SQLite cache with WAL mode and incremental upserts."""

    def __init__(self, db_path: str) -> None:
        p = Path(db_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        self.path = p
        self.conn = sqlite3.connect(str(p), timeout=30.0)
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        self.conn.execute("PRAGMA temp_store=MEMORY;")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS rules_meta (
                rules_key TEXT PRIMARY KEY,
                run_count INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS layout_cache (
                rules_key TEXT NOT NULL,
                sig BLOB NOT NULL,
                status TEXT NOT NULL,
                solutions_found INTEGER NOT NULL,
                capped INTEGER NOT NULL,
                max_solver_nodes INTEGER NOT NULL,
                emitted INTEGER NOT NULL,
                PRIMARY KEY (rules_key, sig)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS emitted_keys (
                rules_key TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,
                PRIMARY KEY (rules_key, dedupe_key)
            ) WITHOUT ROWID;
            """
        )
        self.conn.commit()

    def get_and_bump_run_count(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT run_count FROM rules_meta WHERE rules_key = ?",
            (rkey,),
        ).fetchone()
        run_count = int(row[0]) if row else 0
        self.conn.execute(
            """
            INSERT INTO rules_meta (rules_key, run_count)
            VALUES (?, ?)
            ON CONFLICT(rules_key) DO UPDATE SET run_count = excluded.run_count
            """,
            (rkey, run_count + 1),
        )
        self.conn.commit()
        return run_count

    def count_entries(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM layout_cache WHERE rules_key = ?",
            (rkey,),
        ).fetchone()
        return int(row[0]) if row else 0

    def load_skippable_sigs(
        self,
        rkey: str,
        uniqueness: str,
        max_solver_nodes: int,
        ignore_accepted: bool = False,
    ) -> set[bytes]:
        """Preload signatures guaranteed to be skipped under current rules."""
        skippable: set[bytes] = set()
        rows = self.conn.execute(
            """
            SELECT sig, status, solutions_found, capped, max_solver_nodes, emitted
            FROM layout_cache
            WHERE rules_key = ?
            """,
            (rkey,),
        )
        for sig, status, sols_found, capped, prev_nodes, emitted in rows:
            entry = {
                "status": status,
                "solutions_found": int(sols_found),
                "capped": bool(capped),
                "max_solver_nodes": int(prev_nodes),
                "emitted": bool(emitted),
            }
            skip, _ = should_skip_cached(
                entry, uniqueness, max_solver_nodes, ignore_accepted=ignore_accepted
            )
            if skip:
                skippable.add(bytes(sig))
        return skippable

    def get_entry(self, rkey: str, sig: bytes) -> dict | None:
        row = self.conn.execute(
            """
            SELECT status, solutions_found, capped, max_solver_nodes, emitted
            FROM layout_cache
            WHERE rules_key = ? AND sig = ?
            """,
            (rkey, sqlite3.Binary(sig)),
        ).fetchone()
        if row is None:
            return None
        return {
            "status": row[0],
            "solutions_found": int(row[1]),
            "capped": bool(row[2]),
            "max_solver_nodes": int(row[3]),
            "emitted": bool(row[4]),
        }

    def upsert_entry(
        self,
        rkey: str,
        sig: bytes,
        status: str,
        solutions_found: int,
        capped: bool,
        max_solver_nodes: int,
        emitted: bool,
    ) -> None:
        self.conn.execute(
            """
            INSERT INTO layout_cache (
                rules_key, sig, status, solutions_found, capped, max_solver_nodes, emitted
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(rules_key, sig) DO UPDATE SET
                status = excluded.status,
                solutions_found = excluded.solutions_found,
                capped = excluded.capped,
                max_solver_nodes = excluded.max_solver_nodes,
                emitted = excluded.emitted
            """,
            (
                rkey,
                sqlite3.Binary(sig),
                status,
                int(solutions_found),
                int(bool(capped)),
                int(max_solver_nodes),
                int(bool(emitted)),
            ),
        )

    def count_emitted_keys(self, rkey: str) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM emitted_keys WHERE rules_key = ?",
            (rkey,),
        ).fetchone()
        return int(row[0]) if row else 0

    def has_emitted_key(self, rkey: str, dedupe_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM emitted_keys WHERE rules_key = ? AND dedupe_key = ?",
            (rkey, dedupe_key),
        ).fetchone()
        return row is not None

    def add_emitted_key(self, rkey: str, dedupe_key: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO emitted_keys (rules_key, dedupe_key) VALUES (?, ?)",
            (rkey, dedupe_key),
        )

    def seed_emitted_keys(self, rkey: str, keys: set[str]) -> int:
        if not keys:
            return 0
        before = self.count_emitted_keys(rkey)
        self.conn.executemany(
            "INSERT OR IGNORE INTO emitted_keys (rules_key, dedupe_key) VALUES (?, ?)",
            [(rkey, k) for k in keys],
        )
        self.conn.commit()
        return self.count_emitted_keys(rkey) - before

    def flush(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        try:
            self.conn.commit()
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        finally:
            self.conn.close()


def should_skip_cached(
    entry: dict,
    uniqueness: str,
    max_solver_nodes: int,
    ignore_accepted: bool = False,
) -> tuple[bool, str]:
    status = entry.get("status", "")
    if ignore_accepted and (entry.get("emitted", False) or status == "accepted"):
        return False, "retry_ignore_accepted"
    if entry.get("emitted", False):
        return True, "already_emitted"
    capped = bool(entry.get("capped", False))
    sols_found = int(entry.get("solutions_found", 0))
    prev_nodes = int(entry.get("max_solver_nodes", 0))
    if capped and max_solver_nodes > prev_nodes:
        return False, "retry_higher_node_budget"
    if status == "unsolvable":
        return True, "cached_unsolvable"
    if uniqueness == "unique":
        if sols_found >= 2:
            return True, "cached_non_unique"
        if status == "rejected_not_multi" and sols_found == 1 and not capped:
            return False, "retry_unique_eligible"
    if uniqueness == "multi":
        if status == "rejected_not_unique" and sols_found >= 2:
            return False, "retry_multi_eligible"
        if sols_found == 1 and not capped:
            return True, "cached_not_multi"
    if uniqueness == "any" and status in ("rejected_not_unique", "rejected_not_multi") and sols_found >= 1:
        return False, "retry_any_eligible"
    return True, f"cached_{status or 'seen'}"
