# OpenFlow Roadmap

Tracking completed work and remaining future ideas.

## Completed
- **Core engine & CLI**: pure-stdlib `openflow/` package (`geometry`, `solvers`, `generators`, `cache`, `pack`, `graph_shapes`, `large_boards`, `partial_fill`, `knots`, `silhouettes`, `mobius3d`, `mode_voxel`, `mode_directed`, `mode_numbered`, `mode_mirror`, `mode_prism`, `mode_challenges`) with `flow-gen` and `flow-pack` CLIs, optional `python-sat` CEGAR backend (`--solver sat` / `auto`), optional OR-Tools CP-SAT backend (`--extra ortools`), and helper refactor in `flow_generator.py` (`_log_solver_outcome`, `_advance_cache_streak`).
- **Binary format**: **`FLPK v2`** (`openflow/pack.py` + `flow_player.html`) with deduplicated `topologies[]`, quantized `uint16` vertices, inline `VOID_BYTE` (`0x7E`) masks, pack/level TLV extensions (`0x85` graph bridges, `0x89` per-level rules, `0x8B` directed edges, `0x8C` length hints, `0x8D` prism nodes, `0x8E` mirror axis, `0x8F` voxel layers), and `TLV_TOPO_MESH3D` (incl. `doubleSided`).
- **Classic & modifier modes (end-to-end)**:
  - Standard (up to `16×16`)
  - Courtyard walls (`FLAG_HAS_WALLS`)
  - Warps: horizontal, vertical, torus (even & odd grids, incl. `warps-torus-16x16`), edges, Möbius, Klein bottle (`FLAG_HAS_WARPS`)
  - Links: pairs, chain (`links-chain-5x5..12x12`), constructive closed loop, single-line (`links-line-6x6/8x8`), multi-loop (`links-2loop-6x6/8x8`) (`FLAG_HAS_LINKS`)
  - Bridges (`bridges-6x6`, `bridges-8x8`, `FLAG_HAS_BRIDGES`)
  - Masked grid Shapes: donut, cross, diamond, corners, lshape (`FLAG_HAS_SHAPES`) and **Party & Animal silhouettes** (`packs/shapes-party-animals.flp.gz` via `openflow/silhouettes.py` + custom SVG/ASCII mask parser)
  - Combined `Courtyard + Warps (6x6)` pack (`combined-walls-warps-6x6.flp.gz`)
  - **Partial-fill (`fill_all=False`) unique packs**: `packs/partial-6x6.flp.gz` and `packs/partial-8x8.flp.gz` via `openflow/partial_fill.py`.
- **Constructive large-board generators (`openflow/large_boards.py`)**:
  - MCMC scramble and large-board packs: `cube6-4` (96 cells, `packs/cube3d-4x4.flp.gz`), `hex-r5` (91 cells, `packs/shapes-hex-r5.flp.gz`), and `Extreme 14×16` (`packs/extreme-14x16.flp.gz`).
- **Non-grid & *Shapes* boards (`openflow/graph_shapes.py`, `openflow/knots.py`)**:
  - **Hexes** (`radius=2, 3, 4, 5` with D6 symmetry deduplication), **Concentric Rings**, **Oval**, **Triangle**, **Star**, **Rhombic/Diamond**, and **Figure-8**.
  - **Celtic & Figure-8 crossing boards**: 32-cell Celtic knot weave and upgraded Figure-8 infinity-waist crossing (`packs/celtic-knots.flp.gz`) with `TLV_LVL_GRAPH_BRIDGES` (`0x85`), `expand_graph_bridges()`, and 3-layer over/under bridge rendering in `flow_player.html`.
  - Exact SVG circular/elliptical arcs on rings & ovals, fast-drag BFS interpolation, and nearest-center hit fallback.
- **3D Cubes, Platonic Solids & Möbius Strip (`openflow/graph_shapes.py`, `openflow/mobius3d.py`)**:
  - Isometric `cube-3`, `triple-cube-2`, `cube-stacks`, `cubic-amoeba` (`packs/cubes-sample.flp.gz`).
  - Rotatable 6-face `cube6-2` (`packs/cube3d-sample.flp.gz`), `cube6-3`, `cube6-4` (`packs/cube3d-4x4.flp.gz`), `tetra-s1`, `octa-s1`, `dodecahedron` (`packs/solids3d-sample.flp.gz`), and **rotatable 3D torus donut** `torus3d-8x5` (`packs/torus3d-sample.flp.gz`) with 360° rotation-matrix orbit, perspective culling, ghosted back-face dots, unified drag glow, exact 3D-projected joint caps, and true 3D projected ribbon pipes.
  - **Rotatable 3D Möbius strip** `mobius3d-10x3` (`packs/mobius3d-sample.flp.gz`) with `doubleSided` 2-sided lighting and per-face depth-sorted rendering.
- **Novel modes (beyond classic path puzzles)**:
  - **Multi-layer / 3D interior voxel grids**: `3×3×3` / `4×4×4` slice boards (`openflow/mode_voxel.py`, `packs/voxel3d-sample.flp.gz`) with side-by-side `Layer 1..L` grids and `▲`/`▼` inter-layer elevator badges.
  - **One-way / directed arrow edges**: `openflow/mode_directed.py` (`packs/directed-6x6.flp.gz`) with directional border/edge chevrons and reverse-step blocking.
  - **Length-constrained / numbered endpoints**: `openflow/mode_numbered.py` (`packs/numbered-6x6.flp.gz`) with target length labels and mismatch indicator rings.
  - **Symmetric / mirror-coupled boards**: `openflow/mode_mirror.py` (`packs/mirror-6x6.flp.gz`) with vertical/horizontal/180° symmetry overlays and synchronized twin drawing & hints.
  - **Color-mixing / prism nodes**: `openflow/mode_prism.py` (`packs/prism-6x6.flp.gz`) with split-color diamond prism crystals and mid-path color shifts.
  - **Blind / Zen / One-Stroke challenge modes**: `openflow/mode_challenges.py` (`packs/one-stroke-6x6.flp.gz`) plus `#settingsModal` `Blind` and `Zen` toggles.
- **Pack catalog & tooling**:
  - **81 packs** indexed in `packs/manifest.json` with `avg_fun_score` & difficulty tiers (incl. `shapes-amoeba-7x7`, `kids-4x4`, `interval-5x8`, `tower-9x4`, `rainbow-progression`, and all 15 novel-mode / large-board / silhouette / knot packs).
  - `flow-pack --audit` supporting `.json` / `.jsonl` / `.flp` / `.gz` with duplicate breakdown, feature counts, color histogram, and solution/difficulty metrics.
  - Loose root artifacts archived into `archive/old_runs/`.
- **Web player (`flow_player.html`)**:
  - Inlined static Tailwind CSS, layered SVG rendering, Blob Web Worker pack decoding, IndexedDB persistence with localStorage migration, paginated level grid, cached pack progress, lazy `dupSet`, `?pack=&level=` deep links, and GitHub Pages deployment.
  - Smart single-step hints (`H`), Daily puzzle & streaks, Weekly puzzle, Time Trial mode, stats & achievements, touch/wheel zoom & pan, active row/col crosshair highlight, "Next Pack" button, viewer/curator mode, settings/palettes/haptics/plops.
  - In-browser custom level & shape editor (`#editorModal` in Settings, up to `10×10`) with void cutouts, `Heart`/`Crown`/`Star`/`Cat` presets, SVG & `#/.` ASCII silhouette mask importer, and `?custom=` URL sharing.
- **Quality & CI**:
  - `.github/workflows/ci.yml` (`uv run ruff check`, `uv run pyright`, `uv run python scripts/check_html_js.py`, `uv run pytest -v`, SHA-256 git checkout).
  - `.github/workflows/pages.yml` deployed on `setup-python@v6`, `upload-pages-artifact@v4`, `deploy-pages@v4`.
  - Automated `pytest` suite (**204 total tests**: 176 unit/regression/property/server tests, 18 headless Chromium Playwright E2E tests, and 10 benchmarks), `pyright` type checking, inline JS `node --check`, and `ruff` linting.

## v1.0.0 Launch (`v1.0.0-rc.1`..`rc.N` testing → Saturday `v1.0.0`)

Detailed specs, schemas, and pack lineup live in [IMPLEMENTATION.md](IMPLEMENTATION.md).

- [x] Remove legacy Daily/Weekly buttons from v1.0 UI (backend kept dormant for 1.1+ redesign).
- [ ] Build version badge for self-hosted Docker / server (`v1.0.0-rc.1`..`v1.0.0` tag support).
- [ ] Deployment & environment edge-case audit (CSP, `BASE_PATH` / SW bugs, gzip, `file://`, mobile PWA).
- [ ] Recalibrate difficulty ratings (6 tiers: `Very Easy` to `Master`).
- [ ] Achievements UI overhaul (`#achievementsModal`, progress bars, unlock toast) & expanded `1.0` catalog.
- [ ] Unified static SQLite generation cache DB (`<repo>/.cache/openflow_cache.db`, all generators, hard `pytest` isolation — strictly before pack generation).
- [ ] Redesign `flow-gen` CLI with subcommands, registry, `cache` commands, wizard, and legacy deprecation hints.
- [ ] Fresh `FLPK v2` 1.0 pack regeneration (**42** Tier A D4 packs + Tier B shoe-ins + `-sample` teasers; move `mega-5x5` to `tests/fixtures/`).
- [ ] Monorepo module layout (`flow-gen/`, `openflow-server/`, `openflow-player/`, `packs/`), external full-pack hosting, and touched-file code hygiene / docstrings pass.
- [ ] Cut `v1.0.0-rc.1` (`1.0.0rc1`), iterate `rc.2+` during weekday playtesting, apply **Stage 1 UI rebrand** (tentatively **`LibreLinks`**, pending legal review), and tag **`v1.0.0`** on Saturday.

## Post-1.0 (1.1+, Week-by-Week)

- [ ] **Week 1** — Per-level solve timer (normal levels; invalidated by Peek or Hint) + speed achievements.
- [ ] **Week 2** — Daily / Weekly / Monthly challenge tracks (difficulty-budgeted, streaks, achievements, leaderboards, better UI).
- [ ] **Week 3** — Pack Wave 1 (`partial-6x6/8x8`, `shapes-hex-r3..r5`, `shapes-amoeba-7x7`, `shapes-party-animals` → ≥ 120) + pack filtering follow-ups (`Partial` tab, multi-tag combo matching).
- [ ] **Week 4** — Pack Wave 2: playtest & promote rule-twist grids (`directed-6x6`, `numbered-6x6`, `one-stroke-6x6`, optional `rainbow-progression` / `extreme-14x16` → ≥ 120).
- [ ] **Week 5** — Mirror Symmetry rethink (`openflow/mode_mirror.py`) + full ≥ 120-level Mirror pack.
- [ ] **Week 6** — Pack Wave 3: playtest UX & promote crossing knots, prisms, and 3D modes (`celtic-knots`, `prism-6x6`, `cube3d-4x4`, passing 3D samples → ≥ 120) + `Knots` tab check.
- [ ] **Week 7** — Multi-solution discovery mode (`fill_all=True` and `fill_all=False` kept separate; grid-size-scaled cap).
- [ ] **Post-1.0 Rebrand & Hygiene** — Stage 2 full internal rebrand (repo slug, package/CLI/folder names, storage migration once name is legally locked) + remaining untouched-module docstring sweep.
- [ ] *(In progress elsewhere — merge when ready)* Fog of war / spotlight mode.
- [ ] *(Optional / in progress elsewhere)* Python GUI frontend.
