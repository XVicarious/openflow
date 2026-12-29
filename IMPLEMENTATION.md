# OpenFlow Remaining Work — Implementation Plan

Detailed technical blueprint for every remaining item in [ROADMAP.md](ROADMAP.md) (**excluding Fog of War / spotlight mode**, which is being handled separately).

---

## Release Scope: v1.0.0 (`v1.0.0-rc.1` → Saturday `v1.0.0`) vs Post-1.0

```mermaid
flowchart LR
  V1A["v1.0 A: Fixes, Difficulty<br/>& Achievements UI (#1, #2, #4, #13)"]
  V1B["v1.0 B: Static SQLite Cache<br/>& CLI Refactor (#12, #11)"]
  V1C["v1.0 C: Fresh FLPK v2<br/>1.0 Packs (#9: 42 Tier A + B)"]
  V1D["v1.0 D: Monorepo Split +<br/>Code Hygiene (#10, #14)"]
  RC["v1.0.0-rc.1..rc.N<br/>Weekday Testing"]
  GA["Saturday Launch<br/>v1.0.0"]
  POST["Post-1.0 (7 Weeks)<br/>(#5, #6, #3, #7, #8, Pack Waves)"]
  V1A --> V1B --> V1C --> V1D --> RC --> GA --> POST
```

| Release | # | Item | Primary Areas | Size |
|---|---|---|---|---|
| **v1.0.0** | 1 | Build version badge (Docker / server) | `Dockerfile`, `docker-compose.yml`, `openflow_server/app.py`, `tests/test_server.py` | S |
| **v1.0.0** | 2 | Deployment & environment edge-case audit | `flow_player.html`, `service-worker.js`, `openflow_server/app.py`, docs | S–M |
| **v1.0.0** | 4 | Recalibrate difficulty ratings (6 tiers) | `openflow/pack.py`, `flow_player.html`, `packs/manifest.json` | M |
| **v1.0.0** | 13 | Achievements UI overhaul & expanded `1.0` catalog | `flow_player.html`, `openflow_server/achievements.py` | M |
| **v1.0.0** | 12 | Unified static SQLite generation cache DB *(before pack gen)* | `openflow/cache.py`, `flow_generator.py`, all `openflow/` generators, `tests/conftest.py` | M–L |
| **v1.0.0** | 11 | Unified `flow-gen` CLI redesign (incl. `flow-gen cache`) | `openflow/cli.py`, `openflow/cli_registry.py`, `flow_generator.py`, `pyproject.toml` | M–L |
| **v1.0.0** | 9 | Fresh `FLPK v2` 1.0 pack regeneration (**42** Tier A + Tier B + teasers; `mega-5x5` → `tests/fixtures/`) | `packs/`, `tests/fixtures/`, generator modules | L |
| **v1.0.0** | 10 | Monorepo module layout & external pack hosting | repo root, CI, Pages, Docker, imports | XL |
| **v1.0.0** | 14 | Code hygiene, readability, comments & docstrings *(touched files pre-Sat; rest post-reset)* | touched modules (`flow_player.html`, `openflow/`, `openflow_server/`) | M |
| **v1.0.0** | 15A | Stage 1 UI & brand rebrand on Saturday `v1.0.0` cut *(tentative `LibreLinks`, pending legal review)* | ~11 UI/manifest/docs/test files | S |
| **1.1+** | 5 | Per-level solve timer (normal levels) + speed achievements | `flow_player.html`, `openflow_server/{schema.sql,db.py,app.py}` | M |
| **1.1+** | 6 | Daily / Weekly / Monthly challenge tracks + streak achievements | `flow_player.html`, `openflow_server/{schema.sql,achievements.py,db.py,app.py}` | L |
| **1.1+** | 3 | Pack filtering follow-ups (`Partial`/`Knots` tabs, multi-tag) | `flow_player.html`, `openflow/pack.py` | S |
| **1.1+** | 7 | Mirror Symmetry rethink + full Mirror pack | `openflow/mode_mirror.py`, `flow_player.html` | L |
| **1.1+** | 8 | Multi-solution discovery mode | `openflow/pack.py`, `openflow/solvers.py`, new `openflow/mode_multisolution.py`, `flow_player.html` | L |
| **1.1+** | 15B | Stage 2 full internal rebrand (repo slug, packages, CLI, storage migration) | repo-wide once final name is locked | M–L |
| **1.1+** | — | Fog of War / spotlight *(merge when ready)* & optional Python GUI | *(in progress elsewhere)* | — |

### Token-Budgeted 4-Day Execution Schedule (Fits Inside 50% Weekly Quota Before Saturday ~13:30 Reset)
- **Rules**: Start a **fresh conversation** per session (`"Execute Session N in IMPLEMENTATION.md"` to avoid `O(turns²)` history burn); run pack generation locally in terminal (**0% tokens**); script `git mv` + import rewrites; limit pre-Saturday docstring sweeps to files already touched in Sessions 1–3; use medium/lighter effort on mechanical edits.
- **Session 1 (Tue — ~8–10% weekly, fresh chat)**: **#1** Docker `/version.json`, **#2** `service-worker.js` + `admin.html` `BASE_PATH` fixes + CSP docs, **#4** 6-tier difficulty (`Very Easy`..`Master`), **#13** `#achievementsModal` + unlock toast + `1.0` catalog.
- **Session 2 (Tue PM / Wed — ~12–14% weekly, fresh chat)**: **#12** Static SQLite Cache (`<repo>/.cache/openflow_cache.db`, 2-layer schema, `pytest` guard), **#11** `flow-gen` subcommand CLI + `scripts/build_v1_packs.py` batch runner, **#9B** `git mv` `mega-5x5` → `tests/fixtures/`.
- **Local CPU Phase (Wed / Thu — 0% tokens, terminal only)**: **#9C** Run `build_v1_packs.py` / `flow-gen` locally to regenerate all **42** Tier A + Tier B + `-sample` packs in `FLPK v2`, audit, and rebuild `manifest.json`.
- **Session 3 (Thu — ~10–12% weekly, fresh chat)**: **#10** Scripted `git mv` Monorepo Split (`flow-gen/`, `openflow-server/`, `openflow-player/`, `packs/`), **#14** touched-file hygiene + scratch cleanup + `.gitignore`, bump `1.0.0rc1`, tag **`v1.0.0-rc.1`**.
- **Reserve & Saturday Launch (Fri → Sat — ~14–20% weekly buffer, then 100% reset Sat ~13:30)**: **Fri** playtest & surgical `v1.0.0-rc.2+` fixes; **Sat** apply **#15A Stage 1 UI rebrand** (`LibreLinks` or counsel's final name, ~3–4% weekly) and tag **`v1.0.0`**.

### Pre-Release & Saturday `v1.0.0` Versioning Policy
- Ship the first complete `1.0` build as git tag **`v1.0.0-rc.1`** (`version = "1.0.0rc1"` in `pyproject.toml` for PEP 440 compatibility).
- Increment **`v1.0.0-rc.2`**, **`v1.0.0-rc.3`**, … (`1.0.0rc2`, `1.0.0rc3`) for any weekday test revisions (keeps SemVer 2.0 and `setuptools`/`uv` valid without a 4th numeric segment; `#buildVersionBadge` automatically displays `v1.0.0-rc.1 (<sha>)`).
- Fold in **Stage 1 UI rebrand** (tentatively **`LibreLinks`**, pending legal review) and cut official **`v1.0.0`** (`version = "1.0.0"`) on **Saturday**.

### v1.0.0 Pack Lineup Policy (Fresh `FLPK v2` Regeneration)
- **Clean-slate 1.0 regeneration**: Drop the old 60 KB root `cache.db` and regenerate all `v1.0.0` packs fresh with the `1.0` generator + unified static cache DB (`<repo>/.cache/openflow_cache.db`) + `FLPK v2` + calibrated 6-tier difficulty sorting.
- **Exclude experimental `mega-5x5` from live packs**: Relocate `packs/mega-5x5.flp.gz` → `tests/fixtures/mega-5x5.flp.gz` so FLPK v1 backward-compat decoding, ≥16 KB Web Worker decode/fallback, 200-level pagination (`tests/test_e2e.py`), and `tests/test_benchmarks.py` keep full coverage.
- **Ship full in v1.0.0 (Tier A — 42 packs, 150 levels each, D4-verified)**: `standard-5x5..16x16` (7), `courtyard-5x5..16x16` (7), `warps-h-5x5..16x16` (7), `warps-torus-5x5..12x12` (5), `links-chain-5x5..12x12` (5), `links-loop-6x6..16x16` (5), `links-2loop-6x6/8x8` (2), `links-line-6x6/8x8` (2), `bridges-6x6/8x8` (2).
- **Expand to ≥ 120 for v1.0.0 (Tier B — D4/grid shoe-ins)**: `warps-torus-16x16`, `combined-walls-warps-6x6`, `interval-5x8`, `tower-9x4`, and `kids-4x4` (expand to unique 4×4 ceiling, or mark `-sample` if <120).
- **Keep as `-sample` teasers in v1.0.0 (anything cut/untested)**: `extreme-14x16`, `rainbow-progression`, and all Tier C novel modes (`partial-6x6/8x8`, `directed-6x6`, `numbered-6x6`, `one-stroke-6x6`, `shapes-hex-r3/r4/r5`, `shapes-amoeba-7x7`, `shapes-party-animals`, `prism-6x6`, `celtic-knots`, `cube3d-4x4`, `mirror-6x6`), plus the 17 existing `-sample` packs. Promote to ≥ 120 full packs in 1.1+ after playtesting.

### Post-1.0 Weekly Schedule (Option A — 7 Weeks Interleaved)

Alternates code-heavy feature weeks with hands-on mobile/desktop playtesting + `flow-gen` pack-promotion waves (excluding the optional Python GUI; Fog of War can merge between any two weeks when ready).

```mermaid
flowchart LR
  W1["Week 1<br/>Solve Timer (#5)"]
  W2["Week 2<br/>Challenge Tracks (#6)"]
  W3["Week 3<br/>Pack Wave 1 + Filters (#3, #9)"]
  W4["Week 4<br/>Pack Wave 2 (#9)"]
  W5["Week 5<br/>Mirror Rethink (#7, #9)"]
  W6["Week 6<br/>Pack Wave 3 (#3, #9)"]
  W7["Week 7<br/>Multi-Solution (#8)"]
  W1 --> W2 --> W3 --> W4 --> W5 --> W6 --> W7
```

| Week | Milestone | Items | Deliverables | Suggested Tag |
|---|---|---|---|---|
| **Week 1** | Per-Level Solve Timer | #5 | Stopwatch starting on first board pointerdown; Hint/Peek invalidation (persisted across Reset, cleared on Replay); `best_time_ms` DB migration + HUD/solve-banner/tooltip display. *(Unblocks Week 2 challenge timing.)* | `v1.1.0` |
| **Week 2** | Daily / Weekly / Monthly Challenge Tracks | #6 | Shared JS/Python PRNG; difficulty-budgeted track builder; Challenge Banner + `#challengesModal` with UTC reset countdowns; `challenge_streaks` & `challenge_runs` tables, streak achievements, and leaderboards. | `v1.2.0` |
| **Week 3** | Pack Wave 1 (2D Shapes & Partial) + Filter Tweaks | #9, #3 | Playtest, tune, and expand `partial-6x6`, `partial-8x8`, `shapes-hex-r3/r4/r5`, `shapes-amoeba-7x7`, and `shapes-party-animals` to ≥ 120 levels. Decide `Partial` tab + multi-tag `packCategoriesOf()` + `manifest.json` `tags` with real full packs live. | `v1.2.1` / `v1.3.0` |
| **Week 4** | Pack Wave 2 (Rule-Twist Grids) | #9 | Playtest, tune, and expand `directed-6x6`, `numbered-6x6`, and `one-stroke-6x6` (plus `rainbow-progression` / `extreme-14x16` if playtesting & compute pass) to ≥ 120 audited levels. | `v1.3.1` |
| **Week 5** | Mirror Symmetry Rethink + Full Mirror Pack | #7, #9 | Short 4-level V/H intro, asymmetric walls/blocked cells on V/H boards, 180° rotational centerpiece across `6×6`–`10×10`, optional 90° 4-way / self-mirroring colors; ship full ≥ 120-level Mirror pack. | `v1.4.0` |
| **Week 6** | Pack Wave 3 (Knots, Prisms & 3D) | #9, #3 | Playtest touch/orbit/readability ergonomics on `celtic-knots`, `prism-6x6`, `cube3d-4x4`, and 3D samples (`voxel3d`, `mobius3d`, `torus3d`); polish UX rough edges, promote passing modes to ≥ 120 levels, and check `Knots` tab need. | `v1.4.1` |
| **Week 7** | Multi-Solution Discovery Mode | #8 | `V2_MODE_IDS["multi_solution"] = 9` & `TLV_MULTI_SOLUTIONS = 0x90`; `mode_multisolution.py` with grid-size-scaled caps & Hamming-distance floor; `Found X / N` slots & unfound-solution Hint/Peek; strictly separate `fill_all=True` (preferred) and `fill_all=False` packs. | `v1.5.0` |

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

### 9. 1.0 & Post-1.0 Pack Lineup, Fresh Regeneration & ≥ 120-Level Floor

#### Step A: Rename the 7 Tiny `(Sample)`-Titled Packs *(Done — `42ba5a0`)*
Renamed `shapes-{corners,cross,diamond,donut,lshape}-6x6.flp.gz` and `warps-{klein,mobius}-6x6.flp.gz` to `*-sample.flp.gz` and updated `packs/manifest.json`.

#### Step B: Relocate Experimental `mega-5x5` to Test Fixtures *(v1.0.0)*
- `git mv packs/mega-5x5.flp.gz tests/fixtures/mega-5x5.flp.gz` and remove `mega-5x5` from `packs/manifest.json`.
- Update `tests/test_benchmarks.py` and the two worker/pagination tests in `tests/test_e2e.py` to load `tests/fixtures/mega-5x5.flp.gz` so FLPK v1 decoding, ≥16 KB worker fallback, and 200-level pagination remain tested.

#### Step C: Fresh `FLPK v2` Regeneration of v1.0.0 Full Packs & Teasers *(v1.0.0 — after Items 12 & 11)*
- Regenerate the **42 Tier A** D4 packs (150 levels each) + **Tier B** shoe-ins (`warps-torus-16x16`, `combined-walls-warps-6x6`, `interval-5x8`, `tower-9x4`, `kids-4x4` up to unique ceiling) + `-sample` teasers cleanly using the `1.0` generator and fresh static cache DB (`<repo>/.cache/openflow_cache.db`).
- Rename any deferred Tier B/C packs to `*-sample.flp.gz` for `v1.0.0`.

#### Step D: Post-1.0 Waves 1–3 — Playtest & Expand Novel Packs to ≥ 120 Verified Levels *(1.1+)*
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

### 12. Unified Static SQLite Generation Cache (`openflow/cache.py`) *(do strictly before Item 9 Step C)*
Why the current `SQLiteCache` isn't truly static or universal:
- `color_rules_key()` (`flow_generator.py:354`) fragments entries by generator sampling ranges (`color_min..color_max`, `wall_mode`, `wall_count`), causing duplicate solves across runs.
- `layout_cache` mixes permanent solver math (`solutions_found`, `capped`, `max_solver_nodes`) with mutable pack emission (`emitted`).
- 12+ extra generators (`graph_shapes`, `knots`, `large_boards`, `mobius3d`, `mode_*`, `partial_fill`, `silhouettes`) bypass SQLite completely.
- Relative `"cache.db"` scatters DB files by CWD, and `load_skippable_sigs()` dumps entire partitions into RAM.

#### [MODIFY] openflow/cache.py & tests/conftest.py
- **Deterministic static path**: `--cache-file` → `OPENFLOW_CACHE_FILE` → `<repo_root>/.cache/openflow_cache.db` (gitignored; fallback `~/.local/share/openflow/cache.db`). Drop the old 60 KB root `cache.db`.
- **Hard test guard**: raise `RuntimeError` if `PYTEST_CURRENT_TEST` (or `OPENFLOW_TEST_MODE=1`) resolves to the static cache path; add an `autouse` `conftest.py` fixture routing tests to `tmp_path` / `:memory:`.
- **Two-layer `WITHOUT ROWID` schema**:
  - `solve_cache(board_key BLOB, puzzle_sig BLOB, status INT, solutions_strict INT, solutions_loose INT, max_nodes INT, fun_score_x100 INT, PRIMARY KEY (board_key, puzzle_sig))` using 16-byte `BLAKE2b` canonical symmetry-orbit digests (immutable math forever).
  - `emitted_corpus(dedupe_key TEXT PRIMARY KEY, pack_id TEXT NOT NULL, added_at INT NOT NULL)` tracking shipped levels across packs.
  - `generator_runs(preset_key TEXT PRIMARY KEY, run_count INT NOT NULL DEFAULT 0)`.
- **SQLite tuning**: `WAL`, `synchronous=NORMAL`, `temp_store=MEMORY`, `cache_size=-65536` (64 MiB), `mmap_size=268435456` (256 MiB), `journal_size_limit=67108864` (64 MiB), `busy_timeout=30000`, batched `IN (...)` lookups + batched commits instead of full-table RAM preload.
- **Universal `CacheSession` + CLI (`flow-gen cache`)**: wire every generator in `cli_registry.py` through `CacheSession`, and expose `flow-gen cache stats | seed-packs | clear-pack <id> | optimize`.

---

### 13. Achievements UI Overhaul & Expanded Catalog (`v1.0.0` + `1.1+`)
Currently `flow_player.html:5696–5724` renders 7 tiny unlabeled pills buried in `#settingsModal` (including orphaned `Streak: 0` / `Streak 3+`), with no progress bars, no unlock toast, and out of sync with `openflow_server/achievements.py`.

#### [MODIFY] flow_player.html & openflow_server/achievements.py
- **Dedicated `#achievementsModal` & header `#btnAchievements` (`🏆 X/Y`)**:
  - Summary stat cards (`Solved`, `Perfect ★`, `Packs Cleared`, `Packs Explored`, `Trial Best`; remove orphaned `Streak: 0` from Settings until `1.1+` Week 2).
  - `All` / `Unlocked` / `Locked` filter tabs and category-grouped cards showing title, description, `current / target` progress bar, and unlock badge.
- **Live unlock toast**: persist unlocked codes + timestamps in `openflow:achievements_v1` (included in Cloud Sync & Export/Import Save); fire celebration toast + chime on newly crossed thresholds after `handleLevelSolved()` and `stopTimeTrial(true)`.
- **Unified `v1.0.0` catalog** (keep `streak_*` / `weekly_*` dormant in DB until `1.1+` Week 2):
  - *Solves*: `first_flow` (1), `solved_10`, `solved_50`, `solved_100`, `solved_250`, `solved_500`, `solved_1000`, `solved_2500`.
  - *Mastery*: `perfect_1`, `perfect_10`, `perfect_50`, `perfect_150`, `min_line_1`, `min_line_25`.
  - *Packs*: `explorer_5`, `explorer_15`, `explorer_30`, `pack_clear_1`, `pack_clear_5`, `pack_perfected_1`, `sampler_5`.
  - *Mechanics & Giants*: `walls_25`, `warps_25`, `links_25`, `bridges_25`, `giant_1` (`15×15`+ no hints), `giant_25`.
  - *Time Trial*: `sprinter_5`, `sprinter_10`, `sprinter_15`.
- **Incremental `1.1+` additions**: speed badges (Week 1), Daily/Weekly/Monthly streak badges (Week 2), novel-mechanic badges (Weeks 3–6), and multi-solution badges (Week 7).

---

### 14. Code Hygiene, Human Readability, Comments & Docstrings Pass *(token-scoped: touched files pre-Saturday, untouched sweep post-refresh)*
Audit and clean the codebase while touching modules during Sessions 1–3 (deferring cosmetic-only docstring passes on untouched `mode_*.py` files until after Saturday's ~13:30 weekly quota refresh):
- **`openflow-player/` (`flow_player.html`, 6.6k LOC)**: replace leftover iteration comments (`// --- Step 6: ...`) with clean subsystem headers; add JSDoc `@typedef` blocks (`Pack`, `Level`, `GraphTopology`, `ProgressRecord`); document non-obvious rendering/input invariants (3D perspective culling, over/under bridge tracks, deferred move/undo state).
- **`flow-gen/` (`openflow/`, 20k LOC)**: split `pack.py` (2,030 LOC) wire-format codec from manifest/audit/scoring if helpful; add concise docstrings + byte-layout tables for `FLPK v1/v2` structs & TLVs (`0x01..0x90`), D4/D6 orbit canonicalization, SAT CEGAR cuts, and dead-region flood pruning (explain *why*, avoid noisy restatement comments).
- **`openflow-server/` (`app.py`, 1,037 LOC)**: split routes into clean `APIRouter` modules (`auth`, `sync`, `leaderboards`, `admin`) with clear docstrings on `BASE_PATH`, cookie scope, and WebAuthn RP/origin validation.
- **Workspace & lint hygiene**: remove/archive untracked scratch files (`gen.py`, `gen2.py`, `levels.jsonl.gz`, root `cache.db`, `packs/.shapes-graph-mega.jsonl`), add `.cache/` to `.gitignore`, and ensure `ruff check` + `pyright` pass cleanly.

---

### 15. Two-Stage Rebrand (Tentative `LibreLinks`, Pending Legal Review)
Replaces `"OpenFlow"` (collides with ONF SDN trademark, Snowflake Openflow, and `open-rpa/openflow`) with a Free/Libre FOSS identity (`AGPL-3.0-only`, zero subscriptions/paywalls). Counsel review notes: Abbott Diabetes Care holds registered mobile-app marks on singular `LibreLink` / `FreeStyle LibreLink` (CGM medical app), and `urdadx/librelinks` exists on GitHub as an MIT link-in-bio web app (no PyPI package, not a game).

#### Stage 1 — Saturday `v1.0.0` Launch Cut: UI & Brand Rebrand (~11 files)
Kept out of `v1.0.0-rc.1..rc.N` weekday test builds while legal review finishes, then applied right before tagging **`v1.0.0`** on Saturday:
- **`flow_player.html`** (`openflow-player/index.html`): `<title>`, `<meta name="application-name">`, `<meta name="apple-mobile-web-app-title">`, header brand title, `#boardSvg` `aria-label`, footer copyright line, console prefixes, and Settings **About & License** FOSS copy.
- **`manifest.webmanifest`** (`name`, `short_name`), **`service-worker.js`** (log prefix), **`openflow_server/app.py`** & **`static/admin.html`** (API/page titles).
- **`README.md`**, **`ROADMAP.md`**, **`IMPLEMENTATION.md`**, and **`tests/test_flowgame.py`** (`manifest["name"]` & `<title>` assertions).

#### Stage 2 — Post-1.0: Full Internal Rebrand *(after final brand name is legally locked)*
- Rename GitHub repo (`XVicarious/<slug>` — auto-redirects old git remotes/URLs), Pages path, and self-hosted `BASE_PATH`.
- Rename monorepo folders (`<slug>-gen/`, `<slug>-server/`, `<slug>-player/`, `packs/`), Python packages (`<slug>/`, `<slug>_server/`), `pyproject.toml` `name`, CLI commands (`<slug>-gen`, `<slug>-pack`, `<slug>-server` with deprecation shims), and `<SLUG>_*` env vars.
- Non-destructively migrate IndexedDB / `localStorage` prefix (`openflow_player_v1` → `<slug>_player_v1`) on first boot; keep `FLPK` magic bytes & `.flp.gz` files unchanged.

---

## Verification Plan

- **JS syntax**: `python3 scripts/check_html_js.py` and `node --check service-worker.js`
- **Python lint / types / tests** (desktop / CI with `uv`): `uv run ruff check`, `uv run pyright`, `uv run pytest -v`, `uv run pytest -m e2e`
- **Pack audits**: `uv run flow-pack --audit packs/*.flp.gz` and `uv run flow-pack --manifest packs/`
- **Manual checks**: version badge on Pages & self-hosted (`BASE_PATH=/openflow`, strict CSP), challenge banner/dots/streaks/timer invalidation, Mirror asymmetric-wall levels, and Multi-Solution (`fill_all=True` vs `fill_all=False` separately).
