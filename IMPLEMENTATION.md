# OpenFlow Remaining Work — Staged v1.0.0 Implementation Plan

Detailed technical blueprint for every remaining item in [ROADMAP.md](ROADMAP.md) and [PERF_FINDINGS.md](PERF_FINDINGS.md) (**excluding Fog of War / spotlight mode**, which is being handled separately).

---

## Release Scope: v1.0.0 (7-Stage Plan) vs Post-1.0

> **Schedule note:** `v1.0.0` is gated on the 7 dependency-ordered stages below: player/rule bugfixes (Stage 1 — done), generator/solver performance blockers from [PERF_FINDINGS.md](PERF_FINDINGS.md) (Stage 2), level-hash orphan reconciliation (Stage 3), pack immutability & sidecar metadata split (Stage 4), streaming fuzz/outlier QA + fresh `FLPK v2` pack regeneration (Stage 5), read-only Docker pack mounting + Admin Pack Manager (Stage 6), and monorepo split, hygiene sweep, `v1.0.0-rc.1`, and Stage 1 UI rebrand (Stage 7). The **in-UI admin generator** is removed from `v1.0.0` and deferred to `1.1+`.

```mermaid
flowchart LR
  PRE["Pre-Stages: Sessions 1 & 2<br/>(#1, #2, #4, #13, #12, #11, #9B)"]
  S1["Stage 1 (Done: 5becf70)<br/>Player Bugs & Wall-Aware Self-Touch<br/>(#16, #17, #18, #23 drop)"]
  S2["Stage 2<br/>Solver & Generator Perf Blockers<br/>(PERF_FINDINGS §4, §5, §6.3)"]
  S3["Stage 3<br/>Level-Hash Tracking & Orphans<br/>(#19 Option A)"]
  S4["Stage 4<br/>Pack Immutability & Meta Split<br/>(#21 + build_v1_packs.py)"]
  S5["Stage 5<br/>Fuzz/Outlier Audit & Pack Regen<br/>(#20 + #9C Local CPU)"]
  S6["Stage 6<br/>Read-Only Packs & Admin Manager<br/>(#22 + #24)"]
  S7["Stage 7<br/>Monorepo Split, Hygiene, RC & Rebrand<br/>(#10, #14, v1.0.0-rc.1, #15A)"]
  POST["Post-1.0 (1.1+)<br/>(#5, #6, #3, #7, #8, #23, #25, #26, Admin Gen)"]
  PRE --> S1 --> S2 --> S3 --> S4 --> S5 --> S6 --> S7 --> POST
```

| Priority | Release | # | Item | Status | Primary Areas | Size |
|---|---|---|---|---|---|---|
| P0 | **v1.0.0** | 1 | Build version badge (Docker / server) | **Done (S1)** | `Dockerfile`, `docker-compose.yml`, `openflow_server/app.py`, `tests/test_server.py` | S |
| P0 | **v1.0.0** | 2 | Deployment & environment edge-case audit | **Done (S1)** | `flow_player.html`, `service-worker.js`, `openflow_server/app.py`, docs | S–M |
| P0 | **v1.0.0** | 4 | Recalibrate difficulty ratings (6 tiers) | **Done (S1)** | `openflow/pack.py`, `flow_player.html`, `packs/manifest.json` | M |
| P0 | **v1.0.0** | 13 | Achievements UI overhaul & expanded `1.0` catalog *(excl. Time Trial badges)* | **Done (S1 + Stage 1)** | `flow_player.html`, `openflow_server/achievements.py` | M |
| P0 | **v1.0.0** | 12 | Unified static SQLite generation cache DB | **Done (S2)** | `openflow/cache.py`, `flow_generator.py`, all `openflow/` generators, `tests/conftest.py` | M–L |
| P0 | **v1.0.0** | 11 | Unified `flow-gen` CLI redesign (incl. `flow-gen cache`) | **Done (S2)** | `openflow/cli.py`, `openflow/cli_registry.py`, `flow_generator.py`, `pyproject.toml` | M–L |
| P0 | **v1.0.0** | 9B | Relocate `mega-5x5` → `tests/fixtures/` | **Done (S2)** | `packs/`, `tests/fixtures/` | S |
| **P0** | **v1.0.0** | **16** | **Cut-off line styling bug** | **Done (Stage 1: `5becf70`)** | `flow_player.html`, `tests/test_regressions.py` | S |
| **P0** | **v1.0.0** | **17** | **Time Trial transition animation leak** | **Done (Stage 1: `5becf70`)** | `flow_player.html`, `tests/test_regressions.py` | S |
| **P0** | **v1.0.0** | **18** | **Wall-aware `forbid_self_touch` rule** *(before #20 & #9C)* | **Done (Stage 1: `5becf70`)** | `openflow/`, `flow_player.html`, `tests/test_regressions.py` | M |
| **P0** | **v1.0.0** | **PF** | **Solver & generator perf blockers** (`PERF_FINDINGS.md` §4, §5, §6.3) | **Open (Stage 2)** | `openflow/solvers.py`, `openflow/graph_shapes.py`, `openflow/generators.py`, `flow_generator.py`, `openflow/cli_registry.py` | M |
| **P0** | **v1.0.0** | **19** | **Achievement mismatch bug (e.g., Golden Pack) — Option A: hash re-match + archive orphans** | **Open (Stage 3)** | `openflow/geometry.py`, `openflow/pack.py`, `flow_player.html`, `openflow_server/` | M |
| **P1** | **v1.0.0** | **21** | **Pack immutability (`--force`, `--freeze`, SHA-256) + split `manifest.json` / `<pack>.meta.json` + builder hardening** *(before #9C)* | **Open (Stage 4)** | `openflow/pack.py`, `openflow/cli_registry.py`, `openflow_server/app.py`, `scripts/build_v1_packs.py` | M |
| **P1** | **v1.0.0** | **20** | **Generator fuzzing & outlier triage** | **Open (Stage 5)** | `scripts/fuzz_outliers.py`, `openflow/` | M–L |
| **P1** | **v1.0.0** | **9C** | Fresh `FLPK v2` 1.0 pack regeneration (**80** presets: **42** Tier A + **5** Tier B + teasers; curated by `fun_score` sorted by difficulty) | **Open (Stage 5 — Local CPU)** | `packs/`, `scripts/build_v1_packs.py` | L |
| **P2 (Low)** | **v1.0.0** | **22** | Single read-only Docker volume for packs (`./packs:/app/packs:ro`) | **Open (Stage 6)** | `docker-compose.yml`, `Dockerfile`, `openflow_server/app.py` | S |
| **P2 (Low)** | **v1.0.0** | **24** | Admin Pack Manager UI *(list, inspect, `visibility` toggle: `public` \| `admin_only`)* | **Open (Stage 6)** | `openflow_server/static/admin.html`, `openflow_server/{app.py,db.py,schema.sql}` | S–M |
| P2 | **v1.0.0** | 10 | Monorepo module layout & external pack hosting | **Open (Stage 7)** | repo root, CI, Pages, Docker, imports | XL |
| P2 | **v1.0.0** | 14 | Code hygiene, readability, comments & docstrings *(full cleanup sweep)* | **Open (Stage 7)** | `flow_player.html`, `openflow/`, `openflow_server/` | M |
| P2 | **v1.0.0** | 15A | Stage 1 UI & brand rebrand *(tentative `LibreLinks`, pending legal review)* | **Open (Stage 7)** | ~11 UI/manifest/docs/test files | S |
| P3 | **1.1+** | — | Admin UI in-app pack generator & staging/publish workflow *(removed from `v1.0.0`)* | Deferred | `openflow_server/static/admin.html`, `openflow_server/app.py` | M |
| P3 | **1.1+** | 23 | Time Trial achievements scoping (per pack / grid size; replaces removed `v1.0` `sprinter_*` badges) | Open | `flow_player.html`, `openflow_server/achievements.py` | S–M |
| P3 | **1.1+** | 25 | Level-type presentation & onboarding (bridge clarity, intro levels) | Open | `flow_player.html`, `packs/`, generator modules | M |
| P3 | **1.1+** | 5 | Per-level solve timer (normal levels) + speed achievements | Open | `flow_player.html`, `openflow_server/{schema.sql,db.py,app.py}` | M |
| P3 | **1.1+** | 6 | Daily / Weekly / Monthly challenge tracks + streak achievements | Open | `flow_player.html`, `openflow_server/{schema.sql,achievements.py,db.py,app.py}` | L |
| P3 | **1.1+** | 3 | Pack filtering follow-ups (`Partial`/`Knots` tabs, multi-tag) | Open | `flow_player.html`, `openflow/pack.py` | S |
| P3 | **1.1+** | 7 | Mirror Symmetry rethink + full Mirror pack | Open | `openflow/mode_mirror.py`, `flow_player.html` | L |
| P3 | **1.1+** | 8 | Multi-solution discovery mode | Open | `openflow/pack.py`, `openflow/solvers.py`, new `openflow/mode_multisolution.py`, `flow_player.html` | L |
| P3 | **1.1+** | 15B | Stage 2 full internal rebrand (repo slug, packages, CLI, storage migration) | Open | repo-wide once final name is locked | M–L |
| P4 | **1.1+** | 26 | "Mega" 5×5 pack + perfect-clear achievement & avg time/level | Open | `packs/`, `flow_player.html`, `openflow_server/achievements.py` | S–M |
| — | **1.1+** | — | Fog of War / spotlight *(merge when ready)* & optional Python GUI | In progress elsewhere | — | — |

---

## Staged v1.0.0 Execution Plan

> **Execution cadence:** Complete one stage at a time. Run `py_compile`, `ruff`, `pyright`, `node --check` (when web files change), targeted `pytest`, and `git diff --check`; stage with `git add`, show `--stat`, and pause for explicit commit confirmation before advancing.

### Stage 1 — Player Bugfixes, Wall-Aware `forbid_self_touch`, & Achievement Catalog Cleanup (`#16`, `#17`, `#18`, `#23` Deferral) — **Done (`5becf70`)**
- **`#16` (`flow_player.html`)**: When `Cut: Off` (`flowCutMode === 'off'`) blocks dragging through an existing pipe, preserve block sound/haptic feedback (`triggerBlockFeedback(-1)`) while suppressing all `.flow-blocked-pattern` pipe-crack visuals, and clear active `blockedColor` immediately when cycling `Cut` to `Off`.
- **`#17` (`flow_player.html`)**: Track `popTimers` and `timeTrialAdvanceTimer`; flush `popColors`, `blockedColor`, and pending timers in `loadLevel()` and `stopTimeTrial()` so 380ms `flowPop` rings never leak across the 180ms Time Trial stage transition.
- **`#18` (`openflow/`, `flow_player.html`)**: Enforce playable-graph-edge adjacency (`walls`, `warps`, `blocked`, and FLPK v2 `0x81` `TLV_EDGE_WALLS`) across validators, solvers, turn metrics (`count_playable_grid_turns`, `compute_level_metrics`, `_count_grid_turns`), `generate_partition_rem0_scramble`, `check_levels_file`, `verify_graph_solution`, and JS `decodeFlpk` / `hasSelfTouch` / `checkSolved`. Verified with Courtyard 5×5 `(1,1) → (1,0) → (2,0) → (2,1)` wrap-around-wall regression tests. *(Note: switching `openflow/pack.py:compute_fun_score` to `count_playable_grid_turns` lands in Stage 4 alongside the `manifest.json` update so `packs/` stays untouched until Stage 4/5.)*
- **`#13` / `#23` (`openflow_server/achievements.py`, `flow_player.html`)**: Drop `sprinter_5`, `sprinter_10`, `sprinter_15` from the `v1.0.0` catalog (`27` active badges; scoped Time Trial badges deferred to `1.1+`).

### Stage 2 — Generator & Solver Performance Fixes (`PERF_FINDINGS.md` §4, §5, §6.3) — **Next**
- **CEGAR cycle-elimination bounds (`openflow/solvers.py`, `openflow/graph_shapes.py`)**: Add `max_cegar_rounds: int = 256` to `solve_puzzle_sat`, `solve_bridge_puzzle_sat`, and `solve_graph_puzzle_sat` (plus `conf_budget` + `solve_limited(expect_interrupt=True)` in `solve_graph_puzzle_sat`), setting `hit_limit = True` when exceeded so `forbid_self_touch=False` loose passes never stall indefinitely at low SAT conflict counts.
- **Partial-warp witness fix (`openflow/generators.py`)**: Guard `_init_torus_staircases` / `_init_odd_torus_staircases` inside `_init_valid_strips` on `len(warp_set) == rows + cols` (all `2N` border wrap portals present) so partial progressive warps fall back cleanly to `generate_partition_rewire` instead of sending disconnected witnesses (`bad_w`) to SAT.
- **`strict_unique` auto-scoping on giant & torus grids (`flow_generator.py`, `openflow/cli_registry.py`)**: Keep 100% `forbid_self_touch=True` uniqueness everywhere; when `strict_unique` is not explicitly forced via CLI flags, resolve `strict_unique = False` for `rows * cols >= 225` (`15×15+`) or `warp_mode == "torus"` (matching `build_extreme_14x16_pack` and `_run_graph_boards`), eliminating the multi-hour `15×15`–`16×16` loose-SAT stalls.
- **Graph scramble threshold & constructive hotspot cleanups (`openflow/cli_registry.py`, `openflow/generators.py`, `flow_generator.py`)**:
  - Lower `_run_graph_boards` MCMC scramble cutoff from `board.num_cells >= 80` to `>= 50` (fixing the 95× slowdown on 61-cell `shapes-hex-r4` and 54-cell `cube6-3`).
  - Fix progressive cross-band `dedupe_key` tracking in `flow_generator.py` and expose per-`warp_count` worker timing/rejection telemetry (`part_wall_s`, `strict_wall_s`, `loose_wall_s`, `cegar_rounds`, `rej_strict`, `rej_loose`, `solver_capped`) via `--stats-json`.
  - Cut `links-loop` and `links-chain` segments after the backbite walk (with bounded retry if length constraints miss) instead of all ~100 intermediate rounds; prevent `generate_partition_bridges` from exiting early while `any(len(p) < 3)` and add a stagnation bailout; add disconnected-component viability pruning to `generate_partition_shape`.

### Stage 3 — Level-Hash Tracking & Orphan Reconciliation (`#19` Option A)
- **Canonical `level_hash` (`openflow/geometry.py`, `openflow/pack.py`, `flow_player.html`)**:
  - Compute 16-byte `BLAKE2b` (`digest_size=16`, 32 lowercase hex chars) from immutable puzzle geometry and rules only: board kind (`grid` dims/layers vs. `topology` edges), sorted `blocked`, `walls` / `edge_walls`, `warps`, `links`, `bridges` / `graph_bridges`, canonically ordered `endpoints`, `fill_all`, `forbid_self_touch`, and mode TLVs (`mode`, `directed_edges`, `length_hints`, `prism_nodes`, `mirror_axis`). Exclude `level` index, pack `title`, `fun_score`, `difficulty`, `roll`, `attempt`, and `solutions`.
  - Implement a self-contained ~45-line pure-JS `blake2b128Hex` in `flow_player.html` (synchronous, works offline on `file://` and LAN `http://` without `crypto.subtle`) tested for byte-for-byte parity against Python `hashlib.blake2b(..., digest_size=16)`.
- **Client `localStorage` & pack-load reconciliation (`flow_player.html`)**:
  - Store `hash` and `solvedAt` on solve records; maintain `openflow:archived_solves` for orphaned hashes.
  - On pack load: (1) `saved.hash === pack[idx].levelHash` → keep; (2) `saved.hash` found at `newIdx` → silently re-point, resolving conflicts by lowest `moves`, then lowest `timeMs` (if present) / `strokes`, then earliest `solvedAt`; (3) hash absent from pack → move to `archived_solves` so `total_solved` and already-unlocked achievements (`Golden Pack`, etc.) never regress while the new board displays unsolved; (4) legacy `null`-hash entries → grandfather in place and backfill `hash` only when opened and verifiable. Require all current pack hashes solved for current `pack_clear_*` / `pack_perfected_1`.
- **Server schema & sync (`openflow_server/schema.sql`, `migrations/`, `db.py`, `app.py`)**:
  - Add nullable `level_hash TEXT` to `level_progress` and create `archived_solves (player_id, pack_id, level_hash, best_moves, best_strokes, is_perfect, solved_at, PRIMARY KEY (player_id, pack_id, level_hash))`.
  - Reconcile hashes against `<pack>.meta.json` `level_hashes` during `/api/sync`, counting `archived_solves` toward `total_solved` / `perfect_count` without counting toward current `packs_cleared` / `packs_perfected`, and never revoking unlocked rows in `achievements`.

### Stage 4 — Pack Immutability, Sidecar Metadata Split, & Builder Hardening (`#21` + `build_v1_packs.py`)
- **Minimal `packs/manifest.json` vs. `packs/<id>.meta.json` (`openflow/pack.py`, `openflow/cli_registry.py`)**:
  - Switch `compute_fun_score` in `openflow/pack.py` to `count_playable_grid_turns` (completing `#18` pack-scoring parity).
  - Keep client-downloaded `packs/manifest.json` minimal (`id`, `title`, `file`, `level_count`, `difficulty` summary, `category`, `tags`, `is_sample`, `public` packs only).
  - Write `packs/<id>.meta.json` with `sha256`, `format_version`, `visibility` (`"public"` | `"admin_only"`), ordered `level_hashes` array (for `#19` server reconciliation without decoding `.flp.gz`), and 6-tier `difficulty_histogram` (omitting `roll`/`attempt`/`seed`).
- **Immutability & `> 65,535` overflow guards (`openflow/pack.py`, `openflow_server/app.py`)**:
  - Refuse overwriting an existing `.flp(.gz)` without explicit `--force`.
  - Add `--freeze` (`chmod 0444`) strictly for release/publish scripts.
  - Verify `.flp.gz` SHA-256 against `<id>.meta.json` at `openflow_server` startup: warn loudly by default; fail fast (`RuntimeError`) when `OPENFLOW_STRICT_PACKS=1`.
  - Bounds-check `len(levels) > 65535` before `struct.pack("<H", ...)` and spill overflow levels with provenance metadata to `<stem>.overflow.jsonl.zst` (using Python 3.14 `compression.zstd`, falling back cleanly if unavailable).
- **`scripts/build_v1_packs.py` hardening (`PERF_FINDINGS.md` §6.3.4–5 + `#9C` prep)**:
  - Add upfront `sat_available()` preflight check (abort when `--solver auto` and `python-sat` is missing).
  - Fix duplicate auditing by checking `dup_exact + dup_color + dup_d4` on plain D4 grids and verifying 100% distinct `canonical_corpus_dedupe_key` across all decoded levels for every pack.
  - Add tiered candidate-pool oversampling for `fun_score` curation (`4x` on `<= 10×10`, `2.5x` on `12×12`, `1.5x–2x` on `15×15–16×16` and teasers): generate candidate pool, curate top `target_n` by `fun_score` (preserving progressive warp bands), and sort by difficulty.

### Stage 5 — Generator Fuzzing, Outlier Triage, & Local CPU Pack Regeneration (`#20` & `#9C`)
- **`#20` Streaming fuzz & outlier harness (`scripts/fuzz_outliers.py`)**:
  - Stream large candidate pools through bounded `heapq` reservoirs (`K = 150` per bucket) + deterministic `1-in-50,000` baseline sample without holding the corpus in RAM: `fun_score` top/bottom K, `turn_count / manhattan_sum` top/bottom K, `min_path_len`/`max_path_len` ratio extremes, `interior_endpoint_ratio` `0.0`/`1.0`, solver conflict/backtrack effort top K, color-count skew, and brute-force 8-way D4 + color-relabel orbit check against `canonical_board_key`.
  - Run an independent verifier over every sampled/outlier puzzle (`fill_all`, exact 2 endpoints per color, non-crossing simple paths over playable edges, wall-aware `forbid_self_touch`, and `solutions_found == 1`), failing immediately on any violation and dumping top ~25 visual samples per bucket for manual triage.
- **`#9C` Local CPU `FLPK v2` pack regeneration (`0%` tokens, terminal execution)**:
  - Run `uv run python scripts/build_v1_packs.py --force` locally with `python-sat` active to regenerate all **80** scheduled `v1.0.0` presets (`42` Tier A × 150, `5` Tier B × 120 [or `kids-4x4` ceiling], `16` Tier C `-sample` teasers, `17` `-sample` packs) in `FLPK v2`, audit 0 duplicates, and emit `packs/manifest.json` + `packs/<id>.meta.json`.

### Stage 6 — Read-Only Docker Volume & Admin Pack Manager (`#22` & `#24`)
- **`#22` Read-only pack mount (`docker-compose.yml`, `Dockerfile`, `openflow_server/app.py`)**:
  - Mount `./packs:/app/packs:ro` and honor `OPENFLOW_PACKS_DIR=/app/packs`; serve an empty manifest cleanly without crashing when the directory is empty.
  - Hide/disable the deferred `1.1+` in-UI admin pack generator controls in `admin.html`.
- **`#24` Admin Pack Manager UI (`openflow_server/static/admin.html`, `openflow_server/{app.py,db.py,schema.sql}`)**:
  - Add `visibility TEXT NOT NULL DEFAULT 'public'` to PostgreSQL `packs` table (seeded from `<id>.meta.json` on startup so runtime admin toggles work cleanly while `/app/packs` is mounted `:ro`).
  - List and inspect packs (SHA-256 verification status, `FLPK` version, level count, 6-tier difficulty histogram) and toggle `visibility: "public" | "admin_only"` via `PATCH /api/admin/packs/{pack_id}`.
  - Filter `admin_only` packs out of public `/packs/manifest.json`, unauthenticated `/packs/<file>` fetches, player listings, and achievement pack denominators unless authenticated as admin.

### Stage 7 — Monorepo Layout Split, Hygiene Sweep, `v1.0.0-rc.1`, & Stage 1 Rebrand (`#10`, `#14`, `#15A`)
- **`#10` Monorepo directory split**:
  - Scripted `git mv` reorganization into `flow-gen/`, `openflow-server/`, `openflow-player/`, and `packs/` (plus configurable `OPENFLOW_PACKS_URL` / `MANIFEST_URL` for external pack hosting), updating `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `service-worker.js`, `scripts/`, and `tests/` so CLI entrypoints, tests, and Docker builds work seamlessly.
- **`#14` Full code hygiene sweep & RC tag**:
  - Cleanup pass across docstrings, comments, dead code, scratch files, and `.gitignore`; run full test & audit gates; bump `version = "1.0.0rc1"` in `pyproject.toml` and tag **`v1.0.0-rc.1`**.
- **`#15A` Stage 1 UI rebrand & `v1.0.0` GA**:
  - Playtest `v1.0.0-rc.1..rc.N`, fold in the cleared player-facing brand name (tentatively `LibreLinks`) across ~11 UI/manifest/docs/test files (leaving internal package names and `localStorage` keys intact until `1.1+` `#15B`), bump `version = "1.0.0"`, and tag **`v1.0.0`**.

---

## Locked v1.0.0 Scope Decisions
- **#16 (`Cut: Off` feedback)**: Keep block sound/haptic feedback on blocked cross-pipe touches while suppressing all `.flow-blocked-pattern` pipe-crack visuals when `flowCutMode === 'off'`.
- **#18 (Wall-aware `forbid_self_touch`)**: Self-touch is defined strictly over **playable graph edges**, not raw grid coordinates. Two same-color cells separated by a wall/barrier do **not** violate `forbid_self_touch` (regression fixture: Courtyard 5×5 wrap `(1,1) → (1,0) → (2,0) → (2,1)` around `(1,1) | (2,1)`).
- **Stage 2 (`strict_unique` & CEGAR bounds)**: Enforce 100% `forbid_self_touch=True` uniqueness everywhere, bound CEGAR cycle-elimination rounds (`max_cegar_rounds = 256`), and auto-default `strict_unique=False` on `15×15+` (`rows * cols >= 225`) and `torus` grid packs.
- **FLPK v2 overflow**: Keep the `uint16` `65,535`-level cap for `.flp.gz` distribution packs. When a run exceeds `65,535` levels, **dump the run/overflow to `<stem>.overflow.jsonl.zst`** instead of auto-sharding into multiple `.flp.gz` files, so provenance and research metadata are never lost.
- **#19 (Level-hash mismatch — Option A)**:
  - **Canonical hash inputs**: 16-byte `BLAKE2b` computed strictly from immutable puzzle geometry and rules (grid dimensions / graph topology, `blocked` cells, `walls` / `edge_walls`, `warps`, `links`, `bridges`, canonically sorted `endpoints`, `fill_all`, `forbid_self_touch`, and mode-specific TLVs), with pure-JS offline parity in `flow_player.html`. Excludes `level` index, pack title, `fun_score`, `difficulty`, `roll`, `attempt`, and `solutions`.
  - **Re-match & orphan archive**: Store `level_hash` alongside `(pack_id, level_index)`. On load, re-point matching hashes silently; archive missing hashes as legacy credit so `total_solved` and already-unlocked achievements (`Golden Pack`, etc.) never regress, while showing the new board as unsolved.
  - **Conflict rule**: If both `newIdx` and a re-matched `oldIdx` already have saved entries for the same `level_hash`, keep the better record (lowest `moves`, then lowest `timeMs` / `strokes` if present, then earliest `solved_at`).
  - **Legacy `NULL`-hash saves**: Grandfather in place on migration; backfill `level_hash` only when the player opens that pack and it can be verified.
- **#20 (Generator fuzzing & outlier triage)**: Single-pass bounded `heapq` reservoirs (`K = 150` per bucket) plus a deterministic `1-in-50,000` baseline sample, verified by an independent re-solver that does not trust generator flags.
- **#21 (Pack immutability & metadata split)**: Keep client-downloaded `packs/manifest.json` minimal; store server/tooling metadata (`sha256`, `format_version`, `visibility`, `level_hashes`, `difficulty_histogram`) separately in `packs/<id>.meta.json`. Refuse overwrite without `--force`. Warn loudly on SHA-256 mismatch at startup normally; fail fast only when `OPENFLOW_STRICT_PACKS=1`. Run `--freeze` (`0444` perms) only in release/publish scripts.
- **#9C (Tiered candidate-pool oversampling)**: Use tiered oversampling multipliers in `scripts/build_v1_packs.py` (`4x` on `<= 10×10`, `2.5x` on `12×12`, `1.5x–2x` on `15×15–16×16` and teasers) to curate top levels by `fun_score` before sorting by difficulty.
- **#22 & #24 (Read-only Docker packs + Admin Pack Manager)**: Mount `./packs:/app/packs:ro` (`OPENFLOW_PACKS_DIR=/app/packs`). Seed pack `visibility` (`public` | `admin_only`) from `<pack>.meta.json` and persist runtime admin toggles in PostgreSQL `packs.visibility` so `/app/packs` remains strictly read-only. In-UI admin pack generation is deferred to `1.1+`.
- **#23 (Time Trial achievements)**: Removed from `v1.0.0` (`sprinter_5`, `sprinter_10`, `sprinter_15` dropped in Stage 1) and deferred to **`1.1+`** for per-pack / per-size rework.
- **#10 (Monorepo split)**: Retained in Stage 7 after logic, schema, and pack-format changes stabilize.
- **#14 (Code hygiene)**: Full cleanup sweep across all modules in Stage 7.
- **#15A (Stage 1 rebrand)**: Pending legal clearance on final brand name.

---

## Pre-Release Versioning Policy
- Ship the first complete `1.0` build as git tag **`v1.0.0-rc.1`** (`version = "1.0.0rc1"` in `pyproject.toml` for PEP 440 compatibility).
- Increment **`v1.0.0-rc.2`**, **`v1.0.0-rc.3`**, … (`1.0.0rc2`, `1.0.0rc3`) for any test revisions (`#buildVersionBadge` displays `v1.0.0-rc.1 (<sha>)`).
- Fold in **Stage 1 UI rebrand** (tentatively **`LibreLinks`**, pending legal review) and cut official **`v1.0.0`** (`version = "1.0.0"`) once all `v1.0.0` blockers and RC playtesting pass.

---

## v1.0.0 Pack Lineup Policy (Fresh `FLPK v2` Regeneration)
- **Clean-slate 1.0 regeneration**: Regenerate all `v1.0.0` packs fresh with the `1.0` generator + wall-aware `forbid_self_touch` (**#18**) + Stage 2 perf/witness fixes + unified static cache DB (`<repo>/.cache/openflow_cache.db`) + `FLPK v2` + calibrated 6-tier difficulty sorting.
- **Fun- & difficulty-curated selection**: Generate tiered candidate pools (`4x` on `<= 10×10`, `2.5x` on `12×12`, `1.5x–2x` on `15×15+` / teasers) per pack/ruleset, then select the best `target_n` levels by `fun_score` and sort them by difficulty instead of taking the first levels emitted.
- **Exclude experimental `mega-5x5` from live packs**: Relocated to `tests/fixtures/mega-5x5.flp.gz` in Session 2.
- **Ship full in v1.0.0 (Tier A — 42 packs, 150 levels each, D4-verified)**: `standard-5x5..16x16` (7), `courtyard-5x5..16x16` (7), `warps-h-5x5..16x16` (7), `warps-torus-5x5..12x12` (5), `links-chain-5x5..12x12` (5), `links-loop-6x6..16x16` (5), `links-2loop-6x6/8x8` (2), `links-line-6x6/8x8` (2), `bridges-6x6/8x8` (2).
- **Expand to ≥ 120 for v1.0.0 (Tier B — D4/grid shoe-ins)**: `warps-torus-16x16`, `combined-walls-warps-6x6`, `interval-5x8`, `tower-9x4`, and `kids-4x4` (expand to unique 4×4 ceiling, or mark `-sample` if <120).
- **Keep as `-sample` teasers in v1.0.0**: `extreme-14x16`, `rainbow-progression`, and all Tier C novel modes (`partial-6x6/8x8`, `directed-6x6`, `numbered-6x6`, `one-stroke-6x6`, `shapes-hex-r3/r4/r5`, `shapes-amoeba-7x7`, `shapes-party-animals`, `prism-6x6`, `celtic-knots`, `cube3d-4x4`, `mirror-6x6`), plus the 17 existing `-sample` packs. Promote to ≥ 120 full packs in 1.1+ after playtesting.

---

## Achievements Catalog (`#13` Update for `v1.0.0` — Applied in Stage 1)
- **Unified `v1.0.0` catalog (`27` active badges; `streak_*` / `weekly_*` dormant in DB until `1.1+` Week 2)**:
  - *Solves (8)*: `first_flow` (1), `solved_10`, `solved_50`, `solved_100`, `solved_250`, `solved_500`, `solved_1000`, `solved_2500`.
  - *Mastery (6)*: `perfect_1`, `perfect_10`, `perfect_50`, `perfect_150`, `min_line_1`, `min_line_25`.
  - *Packs (7)*: `explorer_5`, `explorer_15`, `explorer_30`, `pack_clear_1`, `pack_clear_5`, `pack_perfected_1`, `sampler_5`.
  - *Mechanics & Giants (6)*: `walls_25`, `warps_25`, `links_25`, `bridges_25`, `giant_1` (`15×15`+ no hints), `giant_25`.
  - *(Removed from `v1.0.0` in Stage 1)*: `sprinter_5`, `sprinter_10`, `sprinter_15` — deferred to `1.1+` (**#23**).

---

## Verification Plan (Per-Stage & Pre-Release Gates)
- **Per-stage gate**:
  - `uv run python -m py_compile <touched_py_files>`
  - `uv run ruff check <touched_py_files>`
  - `uv run pyright`
  - `node --check service-worker.js` and inline JS check on `flow_player.html` / `admin.html` when touched
  - `uv run pytest -q <target_test_files>` and `git diff --check`
- **Pre-RC / Stage 5 & 7 full gates**:
  - `uv run python scripts/fuzz_outliers.py --samples-per-preset 500`
  - `uv run flow-pack --audit packs/*.flp.gz` and `uv run flow-pack --manifest packs/`
  - `uv run pytest -v` and `uv run pytest -m e2e`
- **Manual checks**: cut-off line style (`Cut: Off`), Time Trial stage transition animations, wall-aware `forbid_self_touch` (Courtyard 5×5 wrap fixture), Option A level-hash re-matching / conflict rule / orphan archiving, split `manifest.json` + `<pack>.meta.json` SHA-256 verification (`--force`, `--freeze`, `OPENFLOW_STRICT_PACKS=1`), `.jsonl.zst` overflow redirect, `:ro` Docker volume, and `admin_only` pack visibility filtering.
