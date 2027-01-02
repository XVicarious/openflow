# OpenFlow Remaining Work — Implementation Plan

Detailed technical blueprint for every remaining item in [ROADMAP.md](ROADMAP.md) (**excluding Fog of War / spotlight mode**, which is being handled separately).

---

## Release Scope: v1.0.0 (Bugfixes & QA First — Release Date TBD) vs Post-1.0

> **Schedule note:** Tomorrow (Saturday) is **no longer** the `v1.0.0` release date. `v1.0.0` is gated on pre-1.0 bugfixes, wall-aware `forbid_self_touch`, generator fuzzing/outlier review, and fresh `FLPK v2` pack regeneration. The **in-UI admin generator** is removed from `v1.0.0` and deferred to `1.1+`.

```mermaid
flowchart LR
  DONE["Done: Sessions 1 & 2<br/>(#1, #2, #4, #13, #12, #11, #9B)"]
  BUGS["v1.0 Blocker: Bugfixes<br/>(#16, #17, #18, #19)"]
  QA["v1.0 QA: Fuzzing & Outliers<br/>(#20)"]
  PACKS["v1.0 Packs & Ops<br/>(#21, #9C, #22, #24*)"]
  SPLIT["v1.0 Final: Split, Hygiene & Rebrand<br/>(#10, #14, #15A)"]
  GA["v1.0.0 Release"]
  POST["Post-1.0 (1.1+)<br/>(#5, #6, #3, #7, #8, #23, #25, #26, Admin Gen, Pack Waves)"]
  DONE --> BUGS --> QA --> PACKS --> SPLIT --> GA --> POST
```

| Priority | Release | # | Item | Status | Primary Areas | Size |
|---|---|---|---|---|---|---|
| P0 | **v1.0.0** | 1 | Build version badge (Docker / server) | **Done (S1)** | `Dockerfile`, `docker-compose.yml`, `openflow_server/app.py`, `tests/test_server.py` | S |
| P0 | **v1.0.0** | 2 | Deployment & environment edge-case audit | **Done (S1)** | `flow_player.html`, `service-worker.js`, `openflow_server/app.py`, docs | S–M |
| P0 | **v1.0.0** | 4 | Recalibrate difficulty ratings (6 tiers) | **Done (S1)** | `openflow/pack.py`, `flow_player.html`, `packs/manifest.json` | M |
| P0 | **v1.0.0** | 13 | Achievements UI overhaul & expanded `1.0` catalog *(excl. Time Trial badges)* | **Done (S1)** | `flow_player.html`, `openflow_server/achievements.py` | M |
| P0 | **v1.0.0** | 12 | Unified static SQLite generation cache DB | **Done (S2)** | `openflow/cache.py`, `flow_generator.py`, all `openflow/` generators, `tests/conftest.py` | M–L |
| P0 | **v1.0.0** | 11 | Unified `flow-gen` CLI redesign (incl. `flow-gen cache`) | **Done (S2)** | `openflow/cli.py`, `openflow/cli_registry.py`, `flow_generator.py`, `pyproject.toml` | M–L |
| P0 | **v1.0.0** | 9B | Relocate `mega-5x5` → `tests/fixtures/` | **Done (S2)** | `packs/`, `tests/fixtures/` | S |
| **P0** | **v1.0.0** | **16** | **Cut-off line styling bug** | **Open** | `flow_player.html` | S |
| **P0** | **v1.0.0** | **17** | **Time Trial transition animation leak** | **Open** | `flow_player.html` | S |
| **P0** | **v1.0.0** | **18** | **Wall-aware `forbid_self_touch` rule** *(before #20 & #9C)* | **Open** | `openflow/` (generator, solver, validator, metrics) | M |
| **P0** | **v1.0.0** | **19** | **Achievement mismatch bug (e.g., Golden Pack) — Option A: hash re-match + archive orphans** | **Open** | `flow_player.html`, `openflow_server/` | M |
| **P1** | **v1.0.0** | **20** | **Generator fuzzing & outlier triage** | **Open** | `openflow/`, audit scripts | M–L |
| **P1** | **v1.0.0** | **21** | **Pack immutability (`--force`, `--freeze`, SHA-256) + split `manifest.json` / `<pack>.meta.json`** *(before #9C)* | **Open** | `openflow/pack.py`, `openflow_server/app.py` | S–M |
| **P1** | **v1.0.0** | **9C** | Fresh `FLPK v2` 1.0 pack regeneration (**42** Tier A + B + teasers; curated best ~150 by `fun_score` sorted by difficulty) | **Open** | `packs/`, generator modules | L |
| **P2 (Low)** | **v1.0.0** | **22** | Single read-only Docker volume for packs (`./packs:/app/packs:ro`) | **Open** | `docker-compose.yml`, `Dockerfile`, `openflow_server/app.py` | S |
| **P2 (Low / Slip)** | **v1.0.0** | **24** | Admin Pack Manager UI *(list, inspect, `visibility` toggle: `public` \| `admin_only`; slip candidate if needed)* | **Open** | `openflow_server/static/admin.html`, `openflow_server/app.py` | S–M |
| P2 | **v1.0.0** | 10 | Monorepo module layout & external pack hosting | Open (S3) | repo root, CI, Pages, Docker, imports | XL |
| P2 | **v1.0.0** | 14 | Code hygiene, readability, comments & docstrings *(full cleanup sweep)* | Open (S3) | `flow_player.html`, `openflow/`, `openflow_server/` | M |
| P2 | **v1.0.0** | 15A | Stage 1 UI & brand rebrand *(tentative `LibreLinks`, pending legal review)* | Open | ~11 UI/manifest/docs/test files | S |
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

### Updated Execution Order
- **Session 1 (Done)**: **#1** Docker `/version.json`, **#2** `service-worker.js` + `admin.html` `BASE_PATH` fixes + CSP docs, **#4** 6-tier difficulty (`Very Easy`..`Master`), **#13** `#achievementsModal` + unlock toast + `1.0` catalog.
- **Session 2 (Done)**: **#12** Static SQLite Cache (`<repo>/.cache/openflow_cache.db`, 2-layer schema, `pytest` guard), **#11** `flow-gen` subcommand CLI + `scripts/build_v1_packs.py`, **#9B** `git mv` `mega-5x5` → `tests/fixtures/`.
- **Next — Session 3 (v1.0 Bugfix Blocker Pass)**: **#16** cut-off line style, **#17** Time Trial animation leak, **#18** wall-aware `forbid_self_touch` across generator/solver/validator/metrics, **#19** Option A level-hash tracking (re-match by hash + conflict rule + archive orphans + `NULL` grandfathering), and remove `sprinter_*` Time Trial badges from `v1.0` catalog (**#23** deferred to `1.1+`).
- **Session 4 (Generator QA & Outlier Audit)**: **#20** streaming fuzz/outlier harness (`heapq` reservoirs) + independent verifier + manual triage.
- **Local CPU Phase (0% tokens, terminal only)**: **#21** pack immutability & `manifest.json` / `<pack>.meta.json` split in place, then **#9C** run `build_v1_packs.py` / `flow-gen` locally to regenerate all **42** Tier A + Tier B + `-sample` packs in `FLPK v2` (curating the best ~150 by `fun_score` sorted by difficulty from larger candidate pools), audit, and rebuild `manifest.json` + `.meta.json` sidecars.
- **Session 5 (Ops, Monorepo Split & Hygiene)**: **#22** single `:ro` Docker volume (`./packs:/app/packs:ro`), optional low-priority **#24** Admin Pack Manager UI (slip to `1.1+` if needed), **#10** scripted `git mv` Monorepo Split (`flow-gen/`, `openflow-server/`, `openflow-player/`, `packs/`), **#14** full hygiene sweep + scratch cleanup + `.gitignore`, bump `1.0.0rc1`, tag **`v1.0.0-rc.1`**.
- **Pre-Launch**: Playtest `v1.0.0-rc.1..rc.N`, fix any regressions, apply **#15A Stage 1 UI rebrand** (`LibreLinks` or counsel's final name), and tag **`v1.0.0`**.

---

## Locked v1.0.0 Scope Decisions
- **#18 (Wall-aware `forbid_self_touch`)**: Self-touch is defined strictly over **playable graph edges**, not raw grid coordinates. Two same-color cells separated by a wall/barrier do **not** violate `forbid_self_touch` (regression fixture: Courtyard 5×5 level 22 wrap around `(1,1) | (2,1)`).
- **FLPK v2 overflow**: Keep the `uint16` `65,535`-level cap for `.flp.gz` distribution packs. When a run exceeds `65,535` levels, **dump the run/overflow to `<stem>.overflow.jsonl.zst`** instead of auto-sharding into multiple `.flp.gz` files, so provenance and research metadata are never lost.
- **#19 (Level-hash mismatch — Option A)**:
  - **Canonical hash inputs**: 16-byte `BLAKE2b` (or truncated hex `sig`) computed strictly from immutable puzzle geometry and rules (grid dimensions / graph topology, `blocked` cells, `walls`, canonically sorted `endpoints`, `fill_all`, `forbid_self_touch`, and mode-specific TLVs). Excludes `level` index, pack title, `fun_score`, `difficulty`, `roll`, `attempt`, and `solutions`.
  - **Re-match & orphan archive**: Store `level_hash` alongside `(pack_id, level_index)`. On load, re-point matching hashes silently; archive missing hashes as legacy credit so `total_solved` and already-unlocked achievements (`Golden Pack`, etc.) never regress, while showing the new board as unsolved.
  - **Conflict rule**: If both `newIdx` and a re-matched `oldIdx` already have saved entries for the same `level_hash`, keep the better record (lowest `moves`, then lowest `timeMs` if present, then earliest `solved_at`).
  - **Legacy `NULL`-hash saves**: Grandfather in place on migration; backfill `level_hash` only when the player opens that pack and it can be verified.
- **#20 (Generator fuzzing & outlier triage)**: Single-pass bounded `heapq` reservoirs (`K = 100–200` per bucket) plus a deterministic `1-in-50,000` baseline sample, verified by an independent re-solver that does not trust generator flags.
- **#21 (Pack immutability & metadata split)**: Keep client-downloaded `packs/manifest.json` minimal; store server/tooling metadata (`sha256`, `format_version`, `visibility`, `level_hashes`, `difficulty_histogram`) separately in `packs/<id>.meta.json`. Refuse overwrite without `--force`. Warn loudly on SHA-256 mismatch at startup normally; fail fast only when `OPENFLOW_STRICT_PACKS=1`. Run `--freeze` (`0444` perms) only in release/publish scripts.
- **#22 (Docker volume for packs)**: **In `v1.0.0` (low priority)** — single read-only bind mount `./packs:/app/packs:ro` (`OPENFLOW_PACKS_DIR=/app/packs`). In-UI admin pack generation is removed from `v1.0.0` and deferred to `1.1+`.
- **#23 (Time Trial achievements)**: **Removed from `v1.0.0`** (drop `sprinter_5`, `sprinter_10`, `sprinter_15` from the `1.0` catalog) and deferred to **`1.1+`** for per-pack / per-size rework.
- **#24 (Admin Pack Manager UI)**: **Low-priority `v1.0.0` (slip candidate)** — basic listing, inspection, and `visibility: "public" | "admin_only"` toggling (default `"public"`). Filter `admin_only` packs out of public manifests, player listings, and challenge/achievement pools unless authenticated as admin.
- **#14 (Code hygiene)**: Full cleanup sweep across all modules.
- **#15A (Stage 1 rebrand)**: Still pending legal clearance on name.

---

## Pre-v1.0 Bugfixes & QA (P0/P1 Items)

### 16. Cut-Off Line Styling Bug
- When the "cut" setting is disabled, lines must **not** display the breaking/cut visual style (`flow_player.html`).
- Add a small regression check or manual test toggling the cut setting on/off mid-board.

### 17. Time Trial Transition Animation Leak
- When advancing to the next stage in Time Trial, the last color pair connected on the previous stage continues finishing its animation on the new stage.
- Cancel, clear, or flush pending line/dot completion animations on stage transition in `flow_player.html`.

### 18. Wall-Aware `forbid_self_touch` Rule
- Define self-touch strictly over **playable graph edges**: two same-color cells `u` and `v` violate `forbid_self_touch` only if `v` is adjacent to `u` in the board's playable adjacency graph (no wall blocking the shared edge) and they are not consecutive steps on the same path.
- Regression fixture: **Courtyard 5×5, level 22** — pink path wrapping `(1,1) → (1,0) → (2,0) → (2,1)` around the horizontal wall separating `(1,1)` and `(2,1)` is **valid**.
- Audit and update adjacency checks consistently across generator, solver, validator, and metrics modules.
- **Gate:** Must land before **#20** (outlier triage) and **#9C** (final `v1.0.0` pack regeneration).

### 19. Achievement Mismatch Bug (e.g., Golden Pack) — Option A
- Compute canonical `level_hash` (`BLAKE2b` / truncated hex `sig`) from immutable puzzle geometry and rules only (grid/graph topology, `blocked`, `walls`, sorted `endpoints`, `fill_all`, `forbid_self_touch`, mode-specific TLVs). Exclude `level` index, pack title, `fun_score`, `difficulty`, `roll`, `attempt`, and `solutions`.
- Store `level_hash` alongside `(pack_id, level_index)` on every solve; maintain an `archived_solves` table/array for orphaned hashes.
- Reconciliation on pack load:
  1. Match `saved.level_hash === pack[saved.level_index].hash` → keep.
  2. Match `saved.level_hash` at another index → silently re-point; on conflict keep lowest `moves`, then lowest `timeMs`, then earliest `solved_at`.
  3. Missing from pack → move to `archived_solves` so `total_solved` and already-unlocked achievements never regress, while the new board displays as unsolved.
- Grandfather legacy `NULL`-hash saves in place; backfill only when opened and verifiable. For current `pack_cleared`, require all current pack hashes to be solved.

### 20. Generator Fuzzing & Outlier Triage
- Stream large candidate pools through bounded `heapq` reservoirs (`K = 100–200` per bucket, plus a deterministic `1-in-50,000` baseline sample) without holding the full corpus in RAM:
  - `fun_score`: top K (heuristic exploits) and bottom K (overly trivial boards).
  - `turn_count / manhattan_sum`: top K and bottom K.
  - `min_path_len` / `max_path_len` (and ratio) from realized `solutions[0]`.
  - `interior_endpoint_ratio`: `0.0` and `1.0` extremes.
  - **Solver effort**: top K highest backtrack/node counts (even when `solutions_found == 1`).
  - **Color-count skew**: lowest `num_colors` for playable area.
  - **Orbit sanity**: any canonical-key disagreement vs. brute-force D4 + color-relabel check.
- Run an independent verifier over dumped outliers (do not trust generator flags); fail immediately on `fill_all` violation, invalid endpoint counts, crossing paths, `solutions_found != 1`, or graph-edge `forbid_self_touch` violation (including Courtyard 5×5 level 22 fixture).
- Dump failures plus top ~25 visual samples per bucket for manual review before freezing `v1.0.0` packs.

### 21. Pack Immutability & Split Sidecar Metadata
- **Client-facing `packs/manifest.json` (minimal):** Keep only `id`, `title`, `file`, `level_count`, `difficulty` summary, `category`/`tags`, and `is_sample` (for `public` packs only).
- **Server/tooling-only `packs/<id>.meta.json`:** Store `sha256`, `format_version`, `visibility` (`public` | `admin_only`), compact `level_hashes` array (for `#19` reconciliation without decoding `.flp.gz`), and `difficulty_histogram`. Drop raw `roll`/`attempt`/`seed` counters (keep those in `.jsonl.zst` research sweeps).
- **Guards & verification:**
  - Refuse to overwrite an existing `.flp.gz` without explicit `--force`.
  - Warn loudly on SHA-256 mismatch at `openflow_server` startup; fail fast only when `OPENFLOW_STRICT_PACKS=1`.
  - Provide `--freeze` (`chmod 0444`) strictly for release/publish scripts.
  - Bounds-check `len(levels) > 65535` before `struct.pack` and spill to `<stem>.overflow.jsonl.zst` instead of crashing or auto-sharding `.flp.gz`.

### 22. Read-Only Docker Volume for Packs *(v1.0.0 — Low Priority)*
- Mount published packs read-only in `docker-compose.yml`:
  ```yaml
  volumes:
    - ./packs:/app/packs:ro
  ```
- Configure `OPENFLOW_PACKS_DIR=/app/packs`. Handle an empty directory cleanly (serve empty manifest without crashing).

### 24. Admin Pack Manager UI *(v1.0.0 — Low Priority / Slip Candidate)*
- Basic list, inspect, and `visibility` (`public` | `admin_only`) toggle backed by `<pack>.meta.json`.
- Filter `admin_only` packs out of public manifests, player listings, and challenge/achievement pools unless authenticated as admin.
- **Note:** In-UI pack generation and staging/publish workflows are removed from `v1.0.0` and deferred to `1.1+`.

---

## Pre-Release Versioning Policy
- Ship the first complete `1.0` build as git tag **`v1.0.0-rc.1`** (`version = "1.0.0rc1"` in `pyproject.toml` for PEP 440 compatibility).
- Increment **`v1.0.0-rc.2`**, **`v1.0.0-rc.3`**, … (`1.0.0rc2`, `1.0.0rc3`) for any test revisions (`#buildVersionBadge` displays `v1.0.0-rc.1 (<sha>)`).
- Fold in **Stage 1 UI rebrand** (tentatively **`LibreLinks`**, pending legal review) and cut official **`v1.0.0`** (`version = "1.0.0"`) once all `v1.0.0` blockers and RC playtesting pass.

---

## v1.0.0 Pack Lineup Policy (Fresh `FLPK v2` Regeneration)
- **Clean-slate 1.0 regeneration**: Regenerate all `v1.0.0` packs fresh with the `1.0` generator + wall-aware `forbid_self_touch` (**#18**) + unified static cache DB (`<repo>/.cache/openflow_cache.db`) + `FLPK v2` + calibrated 6-tier difficulty sorting.
- **Fun- & difficulty-curated selection**: Generate large candidate pools (thousands of levels) per pack/ruleset, then select the best ~150 levels by `fun_score` and sort them by difficulty instead of taking the first levels emitted.
- **Exclude experimental `mega-5x5` from live packs**: Relocated to `tests/fixtures/mega-5x5.flp.gz` in Session 2.
- **Ship full in v1.0.0 (Tier A — 42 packs, 150 levels each, D4-verified)**: `standard-5x5..16x16` (7), `courtyard-5x5..16x16` (7), `warps-h-5x5..16x16` (7), `warps-torus-5x5..12x12` (5), `links-chain-5x5..12x12` (5), `links-loop-6x6..16x16` (5), `links-2loop-6x6/8x8` (2), `links-line-6x6/8x8` (2), `bridges-6x6/8x8` (2).
- **Expand to ≥ 120 for v1.0.0 (Tier B — D4/grid shoe-ins)**: `warps-torus-16x16`, `combined-walls-warps-6x6`, `interval-5x8`, `tower-9x4`, and `kids-4x4` (expand to unique 4×4 ceiling, or mark `-sample` if <120).
- **Keep as `-sample` teasers in v1.0.0**: `extreme-14x16`, `rainbow-progression`, and all Tier C novel modes (`partial-6x6/8x8`, `directed-6x6`, `numbered-6x6`, `one-stroke-6x6`, `shapes-hex-r3/r4/r5`, `shapes-amoeba-7x7`, `shapes-party-animals`, `prism-6x6`, `celtic-knots`, `cube3d-4x4`, `mirror-6x6`), plus the 17 existing `-sample` packs. Promote to ≥ 120 full packs in 1.1+ after playtesting.

---

## Achievements Catalog (`#13` Update for `v1.0.0`)
- **Unified `v1.0.0` catalog** (keep `streak_*` / `weekly_*` dormant in DB until `1.1+` Week 2):
  - *Solves*: `first_flow` (1), `solved_10`, `solved_50`, `solved_100`, `solved_250`, `solved_500`, `solved_1000`, `solved_2500`.
  - *Mastery*: `perfect_1`, `perfect_10`, `perfect_50`, `perfect_150`, `min_line_1`, `min_line_25`.
  - *Packs*: `explorer_5`, `explorer_15`, `explorer_30`, `pack_clear_1`, `pack_clear_5`, `pack_perfected_1`, `sampler_5`.
  - *Mechanics & Giants*: `walls_25`, `warps_25`, `links_25`, `bridges_25`, `giant_1` (`15×15`+ no hints), `giant_25`.
  - *(Removed from `v1.0.0`)*: `sprinter_5`, `sprinter_10`, `sprinter_15` — deferred to `1.1+` (**#23**).

---

## Verification Plan
- **JS syntax**: `python3 scripts/check_html_js.py` and `node --check service-worker.js`
- **Python lint / types / tests** (`uv`): `uv run ruff check`, `uv run pyright`, `uv run pytest -v`, `uv run pytest -m e2e`
- **Pack audits**: `uv run flow-pack --audit packs/*.flp.gz` and `uv run flow-pack --manifest packs/`
- **Manual checks**: cut-off line style, Time Trial stage transition animations, wall-aware `forbid_self_touch` (Courtyard 5×5 level 22 fixture), Option A level-hash re-matching / conflict rule / orphan archiving, split `manifest.json` + `<pack>.meta.json` SHA-256 verification (`--force`, `--freeze`, `OPENFLOW_STRICT_PACKS=1`), `.jsonl.zst` overflow redirect, `:ro` Docker volume, and `admin_only` pack visibility filtering.