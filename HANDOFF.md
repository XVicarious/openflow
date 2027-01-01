# OpenFlow Session Handoff

**Date:** 2026-12-27  
**Repo:** `/home/jon/syncthing/PhoneMusic/flowgame` (branch `master`, SHA-256 object format)  
**Note:** Leave `.env.example` untouched (local unstaged edit). Remember to follow `AGENTS.md` rules: keep changes minimal/focused, verify with `uv run ruff check`, `uv run pyright`, `uv run pytest -v`, and `node --check` on HTML/JS changes, stage with `git add`, and **do not run `git commit` without explicit user approval**. Use `sudo` on Docker commands.

---

## 1. Completed Commits (Latest First)
- `70151e9` — `Add Playwright E2E test suite and e2e marker` (`pyproject.toml`, `uv.lock`, `tests/test_e2e.py`)
- `7262552` — `Add pytest-benchmark suite and bench marker` (`.gitignore`, `pyproject.toml`, `uv.lock`, `tests/test_benchmarks.py`)
- `58c371d` — `Add pyright and hypothesis dev checks, fix type narrowing` (`pyproject.toml`, `uv.lock`, `openflow/geometry.py`, `openflow/pack.py`, `openflow/solvers.py`, `tests/test_regressions.py`, `tests/test_properties.py`)
- `1af8e8e` — `Optimize D4 audit, graph puzzle search, and partition viability BFS` (`openflow/pack.py`, `openflow/graph_shapes.py`, `openflow/generators.py`)
  - `audit_levels(mega-5x5)`: 815.27 → **417.30 ms** (-48.8%)
  - `generate_graph_puzzle(cube6-3, c=7) x10`: 1,332.05 → **869.92 ms** (-34.7%)
  - `generate_partition 6x6 c=5 x25`: 1,794.45 → **1,469.52 ms** (-18.1%)
  - `build_manifest(packs)`: 494.15 → **451.81 ms** (-8.6%)
- `19eb2a6` — `Fix remaining audit, verifier, pack, server, and player bugs` (Bugs #5–#16, #18 across `openflow/`, `openflow_server/`, `flow_generator.py`, `flow_player.html`, `packs/manifest.json`, `tests/test_regressions.py`)
- `79d3e79` — `Fix high-severity audit, CLI, and graph-hint bugs and add regression suite` (Bugs #1–#4, #17 + added `tests/test_regressions.py`)

Earlier key commits in context: `e80b3a1` (admin user mgmt & registration toggle), `16edf54` (Docker packaging/cache, expanded `/admin` generator UI, guest metrics), `3bc62be` (`/admin` dashboard), `6d5f088` (CORS + `?api=`), `df22dbd` (optional FastAPI + Postgres backend).

---

## 2. All 18 Profiling Bugs — Status: **ALL FIXED**
1. `_decode_pack_to_dicts` `KeyError(0)` on all 16 FLPK v2 packs → fixed (`79d3e79`).
2. `_decode_pack_to_dicts` dropping `blocked` (`rec[8]`) on all 5 FLPK v1 shape packs → fixed (`79d3e79`).
3. `flow_generator.py` rejecting `solver="backtrack"` sent by `/admin` → aliased to `"dfs"` (`79d3e79`).
4. `flow_player.html` `reconstructSolutionPath` ignoring `lvl.graph.adj` → fixed (`79d3e79`).
5. `flow_player.html` `utcWeekKey()` mid-Saturday rollover → fixed to ISO 8601 UTC (`19eb2a6`).
6. 10 FLPK v2 graph/3D packs scoring `0.0` in `manifest.json` → added `_compute_v2_level_fun_score`, regenerated `packs/manifest.json` (`19eb2a6`).
7. `_topology_key` colliding on differing TLVs → SHA-256 digest of TLV payloads (`19eb2a6`).
8. Missing bounds checks in v1 title, v2 TLVs, `decode_walls_bitmask` → raise `ValueError` (`19eb2a6`).
9. `decodeFlpkV2` missing bounds checks + ignoring per-level `overrideRules` → fixed (`19eb2a6`).
10. `verify_solution_paths` & `verify_graph_solution` ignoring `forbid_self_touch=False` + missing endpoint count/set check → fixed (`19eb2a6`).
11. `expand_graph_bridges` leaving unexpanded `face_ids` / dropping `layer_z` & `required_edges` → fixed (`19eb2a6`).
12. `should_skip_cached` skipping `rejected_not_multi(sols=1)` under `uniqueness="unique"` → fixed (`19eb2a6`).
13. `admin_promote_pack` missing `pack_id` regex + `resolve()` containment check → fixed (`19eb2a6`).
14. `db.py` `record_daily_solve` rewinding `last_date` + `merge_sync_import` `bool`/bounds/date validation → fixed (`19eb2a6`).
15. Stale `warp_mode`/`link_mode` error messages in `flow_generator.py` → updated (`19eb2a6`).
16. Unescaped HTML interpolation in `admin.html` → added `esc()` + `data-*` attributes (`19eb2a6`).
17. `apply_cli_overrides` omitting `"strict_unique"` → added (`79d3e79`).
18. `encode_pack_v2` allowing color ID `126` (`0x7E`, colliding with `VOID_BYTE`) → rejected (`19eb2a6`).

Minor non-bug observations still worth remembering:
- `openflow_server/app.py`: `jobs` list grows unboundedly; log progress regex `(\d+)\s*/\s*(\d+)` can match unrelated fractions; `.removesuffix(".gz").removesuffix(".flp")` is case-sensitive; `POST /api/metrics/event` has no rate limit.
- `openflow_server/db.py`: leaderboard `me_rank` returns `None` outside top `limit` (cap 50).

---

## 3. Ranked Improvement Roadmap (Re-evaluate After Each Step)
| Step | Item | Status |
|---:|---|---|
| **1** | `pyright` + `hypothesis` (dev) | **Done** (`58c371d`) — 0 pyright errors (8 warnings from uninstalled `[server]` extras); 8 property suites |
| **2** | `pytest-benchmark` (dev) | **Done** (`7262552`) — 10 benchmarks under `bench` marker (`addopts` excludes `bench` & `e2e`) |
| **3** | Real Postgres (`testcontainers` or Docker) + `httpx` server integration tests | **Skipped in sandbox** (no Docker CLI in sandbox) — ready to do in non-sandboxed env |
| **4** | `Playwright` headless Chromium E2E tests | **Done** (`70151e9`) — skipped in sandbox only because `libatk-1.0.so.0` was missing |
| **5** | `pre-commit` (`ruff` + `pyright` + `node --check`) | **Pending** |
| **6** | Native DFS/BFS kernel (`PyO3`/Rust or `mypyc`) as optional extra (~20–100× speedup on generators/DFS solver) | **Pending** |
| **7** | Browser perf (`Web Worker` for big packs like `mega-5x5` + `IndexedDB` instead of `localStorage`) | **Pending** |
| **8** | Feature-driven optional additions (`ortools` CP-SAT, `msgspec`/`orjson`, `numpy`, `alembic`, `typer`+`rich`, `redis`/rate-limit, `zstd`) | **Pending** |

---

## 4. Baseline Verification & Benchmarks
- **Corpus:** 67 `.flp.gz` packs (29,222 levels; 584,724 B gz / 1,547,419 B raw; v1=51, v2=16).
- **Normal suite (`uv run pytest -q`):** `95 passed, 1 skipped, 17 deselected in 3.52s` (`test_server.py` route test skips without `[server]` extra).
- **Static checks:** `uv run ruff check` clean; `uv run pyright` 0 errors, 8 optional-import warnings; `node --check` clean on `flow_player.html` and `openflow_server/static/admin.html`.
- **`pytest-benchmark` mean timings (pre-save, snap sandbox blocked `dmesg`):**
  - `verify_solution_paths_6x6`: **33.5 µs**
  - `canon_hex_d6_r3`: **74.5 µs**
  - `solve_puzzle_backtrack_6x6`: **463.3 µs**
  - `solve_puzzle_sat_6x6`: **526.7 µs**
  - `generate_partition_rem0_12x12`: **2.98 ms**
  - `decode_all_packs` (67 packs): **22.0 ms**
  - `build_manifest`: **351.9 ms**
  - `audit_levels_mega_5x5`: **416.5 ms**
  - `generate_graph_puzzle_cube6_3` (×5): **427.5 ms**
  - `generate_partition_6x6` (×10): **525.5 ms**

---

## 5. Immediate Commands to Run in Non-Sandboxed Environment
```bash
# 1. Install Playwright OS libs and run the 7 E2E tests (previously skipped for libatk-1.0.so.0)
sudo uv run playwright install-deps chromium
uv run pytest -m e2e -v

# 2. Save a pytest-benchmark baseline (previously blocked on dmesg in snap sandbox)
uv run pytest -m bench --benchmark-only --benchmark-save=baseline

# 3. Optional: install [server] extra to clear the 8 pyright warnings and enable test_server.py API test
uv sync --extra sat --extra server --group dev
uv run pyright
uv run pytest -v
```
Then decide whether to:
- Circle back to **Step 3** (real Postgres integration tests against Docker Postgres or `testcontainers`), or
- Continue straight to **Step 5 (`pre-commit`)**, then **Step 6 (Rust `PyO3` / `mypyc` DFS/BFS kernel)**.

*Previous artifact directory (in snap sandbox, for reference only):*  
`/home/jon/snap/antigravity-cli/common/.gemini/antigravity-cli/brain/0676422c-c61d-4ff2-8e89-c58ed905ed58/profile_report.md`
