# OpenFlow Remaining Work — Implementation Plan

Detailed technical blueprint for every remaining item in [ROADMAP.md](ROADMAP.md) (**excluding Fog of War / spotlight mode**, which is being handled separately).

---

## Release Scope: v1.0.0 vs Post-1.0

```mermaid
flowchart LR
  V1A["v1.0.0 A: Fixes & Metadata<br/>(Items 1, 2, 4)"]
  V1B["v1.0.0 B: Tooling<br/>(Item 11: CLI Refactor)"]
  V1C["v1.0.0 C: 1.0 Pack Lineup<br/>(Item 9: Tier A + B, Teasers)"]
  V1D["v1.0.0 D: Repo Layout<br/>(Item 10: Monorepo Split)"]
  POST["Post-1.0 (1.1+)<br/>(Items 3, 5, 6, 7, 8 + GUI + FoW)"]
  V1A --> V1B --> V1C --> V1D --> POST
```

| Release | # | Item | Primary Areas | Size |
|---|---|---|---|---|
| **v1.0.0** | 1 | Build version badge (Docker / server) | `Dockerfile`, `docker-compose.yml`, `openflow_server/app.py`, `tests/test_server.py` | S |
| **v1.0.0** | 2 | Deployment & environment edge-case audit | `flow_player.html`, `service-worker.js`, `openflow_server/app.py`, docs | S–M |
| **v1.0.0** | 4 | Recalibrate difficulty ratings (6 tiers) | `openflow/pack.py`, `flow_player.html`, `packs/manifest.json` | M |
| **v1.0.0** | 11 | Unified `flow-gen` CLI redesign | `openflow/cli.py`, `openflow/cli_registry.py`, `flow_generator.py`, `pyproject.toml` | M–L |
| **v1.0.0** | 9 | Curated 1.0 pack lineup (43 ready + Tier B; cut modes ship as `-sample` teasers) | `packs/`, generator modules | L |
| **v1.0.0** | 10 | Monorepo module layout & pack hosting | repo root, CI, Pages, Docker, imports | XL (refactor) |
| **1.1+** | 3 | Pack filtering follow-ups | `flow_player.html`, `openflow/pack.py` | S |
| **1.1+** | 5 | Per-level solve timer (normal levels) | `flow_player.html`, `openflow_server/{schema.sql,db.py,app.py}` | M |
| **1.1+** | 6 | Daily / Weekly / Monthly challenge tracks | `flow_player.html`, `openflow_server/{schema.sql,achievements.py,db.py,app.py}` | L |
| **1.1+** | 7 | Mirror Symmetry rethink | `openflow/mode_mirror.py`, `flow_player.html` | L |
| **1.1+** | 8 | Multi-solution discovery mode | `openflow/pack.py`, `openflow/solvers.py`, new `openflow/mode_multisolution.py`, `flow_player.html` | L |
| **1.1+** | — | Python GUI & Fog of War / spotlight | *(in progress elsewhere)* | — |

### v1.0.0 Pack Lineup Policy
- **Ship full in v1.0.0 (Tier A — 43 packs, already ≥ 150 levels & D4-verified)**: `standard-5x5..16x16` + `mega-5x5`, `courtyard-5x5..16x16`, `warps-h-5x5..16x16`, `warps-torus-5x5..12x12`, `links-chain-5x5..12x12`, `links-loop-6x6..16x16`, `links-2loop-6x6/8x8`, `links-line-6x6/8x8`, `bridges-6x6/8x8`.
- **Expand to ≥ 120 for v1.0.0 (Tier B — D4/grid shoe-ins)**: `warps-torus-16x16` (40→120), `combined-walls-warps-6x6` (10→120), `interval-5x8` (10→120), `tower-9x4` (10→120), and `kids-4x4` (expand to unique 4×4 ceiling, or mark `-sample` if <120).
- **Keep as `-sample` teasers in v1.0.0 (anything cut/untested)**: `extreme-14x16`, `rainbow-progression`, and all Tier C novel modes (`partial-6x6/8x8`, `directed-6x6`, `numbered-6x6`, `one-stroke-6x6`, `shapes-hex-r3/r4/r5`, `shapes-amoeba-7x7`, `shapes-party-animals`, `prism-6x6`, `celtic-knots`, `cube3d-4x4`, `mirror-6x6`), plus the 17 existing `-sample` packs. Promote to ≥ 120 full packs in 1.1+ after playtesting.

---

## Locked Design Decisions

- **Difficulty tiers (Item 4)**: 6 tiers — add **Very Easy** (kids/child-friendly intros) at the bottom and **Master** at the top alongside `Easy`, `Medium`, `Hard`, `Expert`.
- **Challenge track length (Item 6)**: **Difficulty-budgeted** tracks rather than fixed counts — easier puzzles yield longer tracks, harder puzzles yield shorter tracks.
- **Multi-solution cap (Item 8)**: Scale the target solution count with grid size; keep `fill_all=True` (preferred) strictly separate from `fill_all=False` packs.
- **Sample packs (Item 9)**: ~~Rename the 7 tiny `(Sample)`-titled packs to include `-sample`~~ *(done in `42ba5a0`)*; expand the remaining 21 non-sample packs to ≥ 120 verified levels.
- **`flow-gen` CLI redesign (Item 11)**: Keep legacy `flow-gen --rows ...` auto-routing to `grid` with a **deprecation warning printing the new equivalent command**; auto-detect output format from `--output` (`.flp.gz` directly vs `.jsonl.gz`); place subcommand router in `openflow/cli.py` (keeping `flow_generator.py` as classic grid engine + shim); include an optional `flow-gen wizard` alongside subcommands + `flow-gen list`; keep registry reusable by the in-progress Python GUI.
- **Open (Item 3)**: Decide later whether `Knots` / `Partial` become top-level tabs and whether combo packs match multiple category tabs (`packCategoriesOf()`).

---

## Phase 1: Ops & Polish

### 1. Build Version Badge (Self-Hosted Docker / Server)
Pages side is already implemented (`59d91ca`, YAML fix `dbbf863`). Mirror the same payload and placeholder substitution for Docker.

#### [MODIFY] Dockerfile
- Add optional build args before `USER openflow` (Docker exposes `ARG` values to subsequent `RUN` commands):
  ```dockerfile
  ARG OPENFLOW_COMMIT=""
  ARG OPENFLOW_APP_COMMIT=""
  ARG OPENFLOW_PACKS_COMMIT=""
  ARG OPENFLOW_TAG=""
  RUN python -c "import json, os, pathlib; c=os.environ.get('OPENFLOW_COMMIT',''); a=os.environ.get('OPENFLOW_APP_COMMIT','') or c; p=os.environ.get('OPENFLOW_PACKS_COMMIT',''); t=os.environ.get('OPENFLOW_TAG',''); pathlib.Path('/app/static/version.json').write_text(json.dumps({'commit':c,'app_commit':a,'packs_commit':p,'tag':t})+'\n', encoding='utf-8'); hp=pathlib.Path('/app/static/flow_player.html'); hp.write_text(hp.read_text(encoding='utf-8').replace('__OPENFLOW_COMMIT__',c or '__OPENFLOW_COMMIT__').replace('__OPENFLOW_APP_COMMIT__',a or '__OPENFLOW_APP_COMMIT__').replace('__OPENFLOW_TAG__',t or '__OPENFLOW_TAG__'), encoding='utf-8')"
  ```

#### [MODIFY] docker-compose.yml
- Under `openflow-server`, change `build: .` to:
  ```yaml
  build:
    context: .
    args:
      OPENFLOW_COMMIT: "${OPENFLOW_COMMIT:-}"
      OPENFLOW_APP_COMMIT: "${OPENFLOW_APP_COMMIT:-}"
      OPENFLOW_PACKS_COMMIT: "${OPENFLOW_PACKS_COMMIT:-}"
      OPENFLOW_TAG: "${OPENFLOW_TAG:-}"
  ```

#### [MODIFY] openflow_server/app.py
- Alongside `/service-worker.js`, serve `/version.json`:
  ```python
  version_file = static_root / "version.json"
  if version_file.is_file():

      @app.get("/version.json")
      def build_version() -> FileResponse:
          return FileResponse(
              version_file,
              media_type="application/json",
              headers={"Cache-Control": "no-cache"},
          )
  ```

#### [MODIFY] tests/test_server.py
- Extend the static-asset test to write `version.json`, hit `GET /version.json`, and assert `200`, `application/json`, and `cache-control: no-cache`.

---

### 2. Deployment & Environment Edge-Case Audit
Systematically verify every non-default hosting setup (e.g., `josedr88.com/openflow` behind a reverse proxy).

#### Audit Checklist & Known Bugs to Fix
1. **Strict CSP (`blob:` workers, fonts, `connect-src`)**:
   - Already fixed worker fallback (`c0c1c43`) and self-hosted fonts (`a854204`).
   - Document recommended CSP header in `README.md` (pure `'self'` + `'unsafe-inline'`, optional `worker-src 'self' blob:`, optional `connect-src 'self' https://api.github.com`).
2. **Subpath `BASE_PATH` routing** (e.g. `/openflow`):
   - **Known bug in `service-worker.js:86`**: compares `url.pathname === MANIFEST_URL.pathname`, where `MANIFEST_URL` is a string (`new URL(...).href`), so `.pathname` is `undefined`. Fix by storing `const MANIFEST_PATH = new URL("manifest.webmanifest", SCOPE_URL).pathname;` and comparing `url.pathname === MANIFEST_PATH`.
   - **Known bug in `service-worker.js:64`**: `if (url.pathname.startsWith("/api/"))` misses subpath `/openflow/api/`. Change to `const API_PREFIX = new URL("api/", SCOPE_URL).pathname;` and check `url.pathname.startsWith(API_PREFIX)`.
   - Verify `openflow_server/static/admin.html` links (`href="/"`, `href="/?pack=..."`) use relative paths (`./`) so they work under `BASE_PATH`.
   - Verify `openflow_server/app.py` WebAuthn `rp_id` / `expected_origin` and cookie `path` under `BASE_PATH` + `X-Forwarded-Proto: https`.
3. **Proxy/CDN transparent gzip**:
   - Confirm `decodePackBufferMain()` detects gzip solely by magic bytes (`0x1F 0x8B`), not `.gz` suffix, and add a test serving an uncompressed `.flp` under a `.flp.gz` URL.
4. **`file://` & Mobile PWA/WebView**:
   - Confirm zero uncaught errors when opening `flow_player.html` via `file://` (SW registration, `fetchManifest()`, `checkBuildVersion()`, `apiFetch()` all guarded).
   - Add a Playwright E2E test loading the player with a mock subpath prefix and strict CSP header (`default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; worker-src 'none'`).

---

### 3. Pack Filtering Follow-Ups *(open design decision)*
Current implementation (`774915c`) has search, 2 secondary dropdowns, 9 single-assignment tabs, and grouped headings.

#### Options to Decide Later
- **Multi-tag matching**: replace `packCategoryOf(entry)` with `packCategoriesOf(entry): Set<string>` so `combined-walls-warps-6x6` shows under both `Walls` and `Warps`, `celtic-knots` under `Bridges` and `Shapes`, `partial-*` under `Modes` and `Walls`, etc.
- **Top-level tabs**: decide whether `Knots` and/or `Partial` warrant their own tabs (both are already searchable).
- **Manifest metadata**: optionally emit `category`, `tags`, and `is_sample` in `openflow/pack.py:build_manifest()` so the player doesn't have to infer them from filename regexes.

---

## Phase 2: Metadata & Player UX

### 4. Recalibrate Difficulty Ratings (`openflow/pack.py`)
Currently `difficulty_label(score)` (`openflow/pack.py:1753`) buckets raw turn-density + interior-endpoint ratio + small flat bonuses into `<35 Easy`, `<45 Medium`, `<55 Hard`, `>=55 Expert`. That causes `cube3d-4x4` and `voxel3d-sample` to rate `Easy` and `mobius3d-sample` / `celtic-knots` to rate `Medium`.

#### [MODIFY] openflow/pack.py
- Expand to **6 tiers**:
  ```python
  def difficulty_label(score: float) -> str:
      if score < 25.0:
          return "Very Easy"
      if score < 38.0:
          return "Easy"
      if score < 52.0:
          return "Medium"
      if score < 66.0:
          return "Hard"
      if score < 80.0:
          return "Expert"
      return "Master"
  ```
- Reweight `_compute_v2_level_fun_score()` and `compute_fun_score()` to capture cognitive & topological complexity:
  - **Board size scaling**: `max(0.0, (n_cells - 25) * 0.18)` so 96-cell `cube6-4` and 16×16 boards aren't flattened by normalized `turns / area`.
  - **Topology weights**:
    - 3D mesh (`TLV_TOPO_MESH3D`): `+14.0` (up from `+6.0`)
    - Non-orientable surface (`mobius`, `klein`): `+10.0`
    - 3D torus (`torus3d`): `+12.0`
    - Multi-layer voxel (`layer_count >= 2`): `+12.0 + 2.5 * (layer_count - 2)`
    - Graph crossings (`graph_bridges`): `+4.0` per crossing (up from `+1.5`)
  - **Mode weights**:
    - `mirror_axis == 3` (180° rotational): `+12.0`; V/H mirror: `+5.0`
    - `prism_nodes`: `+4.0` per node (min `+8.0`)
    - `directed_edges`: `+1.2` per arrow (capped)
    - `length_hints`: `+1.0` per hint (capped)
    - `fill_all == False` (partial fill): `+8.0`
    - `one_stroke`: `+10.0`
- Keep `kids-4x4` and gentle small intros inside `Very Easy` (score `< 25.0`).
- Regenerate `packs/manifest.json` with `flow-pack --manifest packs/`.

#### [MODIFY] flow_player.html
- Update `#packDifficultyFilter` options to: `All difficulties`, `Very Easy`, `Easy`, `Medium`, `Hard`, `Expert`, `Master`.
- (Optional) Use a subtle color tint per tier on pack rows so `Very Easy` and `Master` pop immediately.

#### [MODIFY] tests/test_flowgame.py
- Add regression assertions verifying `kids-4x4` rates `Very Easy` and `cube3d-4x4`, `torus3d-sample`, `mobius3d-sample`, `voxel3d-sample`, and `celtic-knots` all rate strictly harder than `standard-5x5`.

---

### 5. Per-Level Solve Timer (Normal Levels)
Count-up stopwatch per level, distinct from Time Trial (`timeTrialActive`). Using **Peek** or **Hint** invalidates the recorded time for that attempt.

#### [MODIFY] flow_player.html
- State variables:
  - `levelTimerStart = 0` (started on first pointer down on the board so reading the board first is fair).
  - `levelElapsedMs = 0`, `levelTimerInterval = null`, `levelTimerInvalidated = false`.
- **Invalidation triggers**:
  - `giveHint()` sets `levelTimerInvalidated = true`.
  - `#btnPeek` click sets `levelTimerInvalidated = true`.
  - `loadLevel(idx)` resets timer + `levelTimerInvalidated = false`; `btnReset` keeps the running timer and invalidation flag (prevents restarting to hide hints/peek).
- **HUD**:
  - Add `<span id="statLevelTimer" class="font-mono text-zinc-400">0:00</span>` next to moves (hidden when `isZenActive(lvl)` or `timeTrialActive`). Apply muted/strikethrough styling + tooltip `"Time invalidated (Hint/Peek)"` when invalidated.
- **Persistence**:
  - Store optional `timeMs` in `progress[levelIdx]` only when `!levelTimerInvalidated` and faster than `prev?.timeMs`.
  - Show `timeMs` in `#solvedDetail` (`"Completed in 4 moves · 0:23"` or `"Time invalidated (Hint/Peek)"`) and in level tile tooltips.
  - Send nullable `time_ms` in `syncPostProgress()`.

#### [MODIFY] openflow_server/schema.sql & migrations
- Add nullable column `best_time_ms INT CHECK (best_time_ms IS NULL OR best_time_ms >= 0)` to `level_progress` (idempotent `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` in Alembic migration + updated `schema.sql`).

#### [MODIFY] openflow_server/app.py & db.py
- Add `time_ms: int | None = Field(default=None, ge=0, le=86_400_000)` to `ProgressReq`.
- Update `db.upsert_progress()` to store `LEAST(existing, new)` when non-null.

---

## Phase 3: Retention & New Modes

### 6. Daily / Weekly / Monthly Challenge Tracks *(Post-1.0; legacy buttons removed in v1.0)*
Legacy `#btnDaily` / `#btnWeekly` buttons are removed from `flow_player.html` for `v1.0.0` (backend schema/endpoints stay dormant so existing saves remain compatible). Replace them in `1.1+` with deterministic, difficulty-budgeted multi-level challenge tracks shared identically across all users, with streak achievements, clearer UI, and optional leaderboards.

#### Difficulty-Budgeted Track Generation
- Use a shared deterministic PRNG (`fnv1a_32` / Mulberry32 implemented identically in JS and Python so server can verify track membership):
  - Assign each pack a weight from its difficulty tier (`Very Easy: 1`, `Easy: 2`, `Medium: 3`, `Hard: 5`, `Expert: 8`, `Master: 12`).
  - Pick levels until the cadence's **total complexity budget** is met — so easier draws produce *more* levels and harder draws produce *fewer* levels:
    - **Daily** (`YYYY-MM-DD`): e.g. budget `~10–12` (typically 4–6 easier levels or 2–3 harder levels), ordered easiest → hardest.
    - **Weekly** (`YYYY-Www`): e.g. budget `~22–26` (typically 6–10 easier or 3–5 harder levels), ordered easiest → hardest.
    - **Monthly** (`YYYY-MM`): e.g. budget `~45–55` (longer marathon escalating across modes), ordered easiest → hardest.
  - Pin pack selection order by sorting `manifestPacks` by `id` (and exclude `sample` packs once Item 9 renames land).

#### [MODIFY] flow_player.html
- Add a dedicated **Challenge Banner** directly above the board when inside a challenge:
  - Cadence badge (`DAILY CHALLENGE`, `WEEKLY CHALLENGE`, `MONTHLY CHALLENGE`), step progress dots (`● ● ○`), track timer, and `Exit Challenge` button.
- Add a **Challenges Modal** (`#challengesModal`, opened from a prominent button in header / action bar) showing Daily / Weekly / Monthly cards with:
  - Current streak, best streak, completion progress (`2/4` or `Complete ✓`), countdown to UTC reset, and `Play` / `Resume`.
- **Persistence**:
  - Extend `openflow:daily_v1`, `openflow:weekly_v1`, and add `openflow:monthly_v1`:
    `{ currentKey, completedSteps: [], streak, bestStreak, lastKey, totalCompleted, bestTimeMs }`.
  - Auto-advance to the next step on solve; award streak credit only when **all steps** in the track finish.
- **Achievements** (client + server parity):
  - Daily: `streak_3`, `streak_7`, `streak_30` (existing).
  - Weekly: `weekly_1`, `weekly_4` (existing) + `weekly_streak_4`, `weekly_streak_12`.
  - Monthly: `monthly_1`, `monthly_streak_3`, `monthly_streak_6`.

#### [MODIFY] openflow_server/{schema.sql,achievements.py,db.py,app.py}
- Add unified `challenge_streaks(player_id, kind, streak, best_streak, last_key, total_completed, PRIMARY KEY (player_id, kind))` (or migrate existing `daily_state` + `weekly_completions` alongside `monthly_completions`).
- Add `challenge_runs(id, player_id, kind, period_key, total_moves, total_time_ms, completed_at)` with index on `(kind, period_key, total_time_ms ASC, total_moves ASC)`.
- Endpoints:
  - `POST /api/challenges/{kind}/solve` (`kind ∈ {daily, weekly, monthly}` — validates `period_key`, updates streaks + achievements + leaderboard run).
  - `GET /api/leaderboards/challenges/{kind}?period=<key>` (fastest/cleanest completions for the period, plus all-time streak ranking).

---

### 7. Mirror Symmetry Rethink (`openflow/mode_mirror.py`)
Today `generate_mirror_pack()` (`openflow/mode_mirror.py:777`) creates 6 V-mirror + 6 H-mirror levels without midline crossing (mathematically independent 6×3 / 3×6 boards) and 6 180° rotational levels (`require_midline_crossing=True`).

#### Proposed Enhancements (additive, backwards-compatible TLV)
1. **New pack structure**:
   - Levels 1–4: short V/H intro (`6×6` or `8×8`) to teach twin drawing.
   - Core pack: emphasize **180° rotational symmetry** (`MIRROR_AXIS_ROT180 = 3`) with `require_midline_crossing=True` across `6×6`, `8×8`, and `10×10`.
2. **Asymmetric obstacles on V/H boards**:
   - Place `walls` and/or `blocked` cells **asymmetrically** (not mirrored), so drawing on the left half must simultaneously satisfy the left geometry *and* avoid obstacles on the right half — eliminating the independent half-board problem.
   - Update `solve_puzzle_mirror()` and `generate_partition_mirror()` to accept `walls` / `blocked` and enforce both `u` and `mirror(u)` passability.
3. **Optional 4-way 90° rotational symmetry & self-mirroring colors**:
   - `MIRROR_AXIS_ROT90 = 4` (square grids, 4-tuple twin coupling) as an expert/master variant.
   - Or allow a color whose two endpoints are mirror images of each other (`ep1 == mirror(ep0)`), forcing the single path across the center/axis symmetrically.
4. **Player support (`flow_player.html`)**:
   - Already checks `lvl.blocked` for `mIdx` and `isWallBetween(mHead, mIdx)` (`flow_player.html:4134–4146`) — asymmetric walls/cutouts work with no draw-loop rewrite.
   - Only add visual overlay for `MIRROR_AXIS_ROT90` if added, and update `updatePackMeta()`.

---

### 8. Multi-Solution Discovery Mode
Puzzles with **multiple valid solutions**, where the goal is to find **all** of them. Separate packs for `fill_all=True` (preferred) vs. `fill_all=False` (partial fill).

#### Size-Scaled Target Solution Count
Scale the required solution count with playable grid area `N`:
- `N ≤ 25` (up to `5×5`): `2–3` distinct solutions
- `26 ≤ N ≤ 36` (`6×6`): `2–4` distinct solutions
- `37 ≤ N ≤ 64` (`7×7`–`8×8`): `2–6` distinct solutions
- `N > 64` (`9×9+`): `2–8` distinct solutions

#### Binary Format (`openflow/pack.py` + `flow_player.html`)
- Add `V2_MODE_IDS["multi_solution"] = 9` in `openflow/pack.py:98` and update `MODE_NAMES` in `flow_player.html`.
- Add `TLV_MULTI_SOLUTIONS = 0x90`: payload is `uint8 count` followed by `count` packed cell-color arrays (`n_cells` bytes each).
  - Storing exact solution grids avoids running a solver in JS, keeps packs tiny (e.g. `6×6 × 4` = 144 bytes raw, ~50 bytes gzipped), and lets **Hint** / **Peek** target an *unfound* solution!

#### [NEW] openflow/mode_multisolution.py
- Reuse `solve_puzzle()` (`openflow/solvers.py:17`) with `max_solutions = target + 1`.
- Accept iff `len(sols) == target` and `not hit_limit`.
- Enforce meaningful distinctness: pairwise Hamming distance ≥ `max(4, area // 8)` cells so solutions aren't trivial 2×2 corner swaps.
- Build **strictly separate packs**:
  - `packs/multi-solution-fill-6x6.flp.gz` (`fill_all=True`, default/preferred)
  - `packs/multi-solution-partial-6x6.flp.gz` (`fill_all=False`, separate pack & clearly tagged)

#### [MODIFY] flow_player.html
- Display a **Found X / N** counter badge with clickable mini thumbnail slots to review already-found layouts.
- On valid board completion:
  - Compare canonicalized grid against `lvl.multiSolutions`.
  - Already found → toast `"Already found! Try a different layout."` (keep level open).
  - New discovery → append to `foundSolutions[]`, play chime, clear board (until `foundSolutions.length === targetCount`, then call `handleLevelSolved()`).
- Persist `foundSolutions` indices in `progress[levelIdx]` so partial progress survives reloads.

---

## Phase 4: Scale & Layout

### 9. Non-Sample Pack Size Floor (≥ 120 Levels)
Current `packs/manifest.json` audit found **28 IDs** under 120 levels (10 already have `-sample` in their ID).

#### Step A: Rename the 7 Tiny `(Sample)`-Titled Packs *(Done — `42ba5a0`)*
Renamed `shapes-{corners,cross,diamond,donut,lshape}-6x6.flp.gz` and `warps-{klein,mobius}-6x6.flp.gz` to `*-sample.flp.gz` and updated `packs/manifest.json`. *(Optional follow-up: alias old progress keys in `loadProgress()` if preserving old player saves matters.)*

#### Step B: Expand the Remaining 21 Non-Sample Packs to ≥ 120 Verified Levels
Grouped by generator module (run with `--workers auto` and optional `--solver sat` / `ortools` on desktop):
- `openflow/knots.py`: `celtic-knots` (16 → 120)
- `flow_generator.py` / `openflow/generators.py`: `combined-walls-warps-6x6` (10 → 120), `interval-5x8` (10 → 120), `kids-4x4` (10 → 120; verify whether 4×4 unique space supports 120 distinct levels), `tower-9x4` (10 → 120), `warps-torus-16x16` (40 → 120)
- `openflow/large_boards.py`: `cube3d-4x4` (12 → 120), `extreme-14x16` (15 → 120), `rainbow-progression` (10 → 120), `shapes-hex-r3` (10 → 120), `shapes-hex-r4` (5 → 120), `shapes-hex-r5` (12 → 120)
- `openflow/mode_directed.py`: `directed-6x6` (20 → 120)
- `openflow/mode_mirror.py`: `mirror-6x6` (18 → 120 — **do after Item 7 rethink**)
- `openflow/mode_numbered.py`: `numbered-6x6` (20 → 120)
- `openflow/mode_challenges.py`: `one-stroke-6x6` (15 → 120)
- `openflow/partial_fill.py`: `partial-6x6` (15 → 120), `partial-8x8` (15 → 120)
- `openflow/mode_prism.py`: `prism-6x6` (15 → 120)
- `openflow/silhouettes.py`: `shapes-amoeba-7x7` (10 → 120), `shapes-party-animals` (21 → 120)
- Verify each pack with `flow-pack --audit` (0 duplicates, 0 invalid solutions) and rebuild `packs/manifest.json`. Add a test asserting every pack without `-sample` in its ID has `levels >= 120`.

---

### 10. Monorepo Module Layout & External Pack Hosting
Do this **last** on a dedicated branch after active Fog of War work merges, to avoid massive git move conflicts.

#### Target Directory Structure
```text
openflow/
├── flow-gen/                  # Python generator/solver/packer package
│   ├── pyproject.toml
│   ├── flow_generator.py
│   ├── openflow/
│   ├── configs/
│   └── tests/
├── openflow-server/           # FastAPI + Postgres backend
│   ├── pyproject.toml
│   ├── openflow_server/
│   ├── alembic.ini
│   ├── Dockerfile
│   ├── docker-compose.yml
│   └── tests/
├── openflow-player/           # Static PWA frontend
│   ├── index.html             # (was flow_player.html)
│   ├── service-worker.js
│   ├── manifest.webmanifest
│   ├── fonts/
│   ├── icons/
│   └── scripts/check_html_js.py
├── packs/                     # Only small sample packs kept in git (+ manifest template)
│   ├── samples/
│   └── README.md
└── .github/workflows/
    ├── ci.yml
    ├── pages.yml
    └── release-packs.yml      # Optional: publish full packs to GitHub Releases
```

#### Migration Steps
1. Move files with `git mv` (preserves blame/history) in atomic commits per folder.
2. Update GitHub API check in `openflow-player/index.html` to `path=openflow-player` (solves the API `path=` exclusion issue cleanly).
3. Update `pages.yml` to copy `openflow-player/` into `_site/`, fetch full packs from the latest **GitHub Release** (fallback: `packs/samples/`), run `openflow.pack --manifest _site/packs`, and bake `app_commit` from `git log -n 1 -- openflow-player`.
4. Update `Dockerfile` / `docker-compose.yml` build context to repo root referencing `openflow-server/` and `openflow-player/`.
5. Update `ci.yml` path filters so server/gen/player checks run cleanly.

### 11. Unified `flow-gen` CLI Redesign *(do before Item 9 Step B)*
`flow_generator.py` currently has 40 flat flags and only generates classic grids (+ walls, warps, links). **15+ extra generators** (`graph_shapes`, `knots`, `silhouettes`, `mobius3d`, `mode_voxel`, `mode_directed`, `mode_numbered`, `mode_mirror`, `mode_prism`, `mode_challenges`, `partial_fill`, `large_boards`, upcoming `mode_multisolution`) cannot be invoked through `flow-gen`.

#### [NEW] openflow/cli_registry.py
- Declarative generator registry mapping `(name, category, description, options_fn, runner_fn)`.
- Drives `flow-gen list`, `flow-gen --help`, `preset`, `wizard`, `openflow_server/app.py` admin generation jobs, and stays reusable by the in-progress Python GUI.

#### [NEW] openflow/cli.py
- Entry point (`flow-gen = "openflow.cli:main"` in `pyproject.toml`).
- Subcommand tree:
  ```text
  flow-gen
  ├── list [--category <cat>]     # Discover all modes, shapes, silhouettes, 3D meshes, presets
  ├── wizard                      # Optional interactive prompt (mode -> shape/size -> count -> output)
  ├── grid      [legacy default]  # Classic, walls, warps, links, bridges, partial
  ├── shape                       # Masked grids (donut, cross, diamond, corners, lshape, amoeba, silhouettes)
  ├── graph                       # 2D graphs (hex, ring, oval, tri, star, diamond, figure8, capsule, trihex, quatrefoil)
  ├── knot                        # Crossing knots (celtic-knot, figure8-crossing, weave-overpass)
  ├── 3d                          # 3D meshes (cube-3, cube6, tetra, octa, dodecahedron, torus3d, mobius3d)
  ├── voxel                       # Multi-layer voxel grids (3x3x3, 4x4x4, custom LxHxW)
  ├── mode                        # directed | numbered | mirror | prism | one-stroke | multi-solution
  ├── large                       # MCMC scramble (extreme-14x16, hex-r5, cube3d-4x4, rainbow-progression)
  ├── preset <name>               # Rebuild named catalog packs (e.g. `flow-gen preset celtic-knots -n 120`)
  └── audit <path>                # Delegate to openflow.pack.audit_levels
  ```
- **Shared parent flags**: `-n/--count`, `-o/--output` (auto-detects `.flp.gz` directly vs `.jsonl.gz` / `.json`), `--title`, `--seed`, `-j/--workers`, `--solver auto|dfs|sat|cpsat`, `--fill-all / --partial`, `--no-self-touch / --allow-self-touch`, `--strict-unique`, `--max-seconds`, `--plain`, `--config`.
- **Legacy compatibility & deprecation warning**: when `argv[1:]` doesn't start with a known subcommand (e.g., `flow-gen --rows 5 --cols 8 --warp-mode torus ...`), print a deprecation warning to `stderr` showing the equivalent `flow-gen grid ...` command and delegate to `grid`.
- **Unified UX**: reuse `openflow/cli_ui.py` (`RichProgressReporter` + plain stdlib fallback) across all generators; clean exit codes (`0` ok, `1` shortfall/failure, `2` usage error).

#### [MODIFY] flow_generator.py & pyproject.toml
- Keep `flow_generator.py` as the classic grid engine and backward-compatible shim (emitting the same deprecation warning when invoked directly with legacy flags).
- Point `[project.scripts] flow-gen` in `pyproject.toml` to `openflow.cli:main`.

---

## Verification Plan

- **JS syntax**: `python3 scripts/check_html_js.py` and `node --check service-worker.js`
- **Python lint / types / tests** (desktop / CI with `uv`): `uv run ruff check`, `uv run pyright`, `uv run pytest -v`, `uv run pytest -m e2e`
- **Pack audits**: `uv run flow-pack --audit packs/*.flp.gz` and `uv run flow-pack --manifest packs/`
- **Manual checks**: version badge on Pages & self-hosted (`BASE_PATH=/openflow`, strict CSP), challenge banner/dots/streaks/timer invalidation, Mirror asymmetric-wall levels, and Multi-Solution (`fill_all=True` vs `fill_all=False` separately).
