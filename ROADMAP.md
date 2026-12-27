# OpenFlow Roadmap

Tracking completed work and remaining future ideas.

## Completed
- **Core engine & CLI**: pure-stdlib `openflow/` package (`geometry`, `solvers`, `generators`, `cache`, `pack`, `graph_shapes`) with `flow-gen` and `flow-pack` CLIs, optional `python-sat` CEGAR backend (`--solver sat` / `auto`), and helper refactor in `flow_generator.py` (`_log_solver_outcome`, `_advance_cache_streak`).
- **Binary format**: **`FLPK v2`** (`openflow/pack.py` + `flow_player.html`) with deduplicated `topologies[]`, quantized `uint16` vertices, inline `VOID_BYTE` (`0x7E`) masks, pack/level TLV extensions, and `TLV_TOPO_MESH3D`.
- **Classic & modifier modes (end-to-end)**:
  - Standard (up to `16×16`)
  - Courtyard walls (`FLAG_HAS_WALLS`)
  - Warps: horizontal, vertical, torus (even & odd grids, incl. `warps-torus-16x16`), edges, Möbius, Klein bottle (`FLAG_HAS_WARPS`)
  - Links: pairs, chain (`links-chain-5x5..12x12`), constructive closed loop, single-line (`links-line-6x6/8x8`), multi-loop (`links-2loop-6x6/8x8`) (`FLAG_HAS_LINKS`)
  - Bridges (`bridges-6x6`, `bridges-8x8`, `FLAG_HAS_BRIDGES`)
  - Masked grid Shapes: donut, cross, diamond, corners, lshape (`FLAG_HAS_SHAPES`)
  - Combined `Courtyard + Warps (6x6)` pack (`combined-walls-warps-6x6.flp.gz`)
- **Non-grid & *Shapes* boards (`openflow/graph_shapes.py`)**:
  - **Hexes** (`radius=2, 3, 4` with D6 symmetry deduplication), **Concentric Rings**, **Oval**, **Triangle**, **Star**, **Rhombic/Diamond**, and **Figure-8** (back burner).
  - Exact SVG circular/elliptical arcs on rings & ovals, fast-drag BFS interpolation, and nearest-center hit fallback.
  - `expand_graph_bridges()` helper ready for Celtic/Knot crossing nodes.
- **3D Cubes & Platonic Solids**:
  - Isometric `cube-3`, `triple-cube-2`, `cube-stacks`, `cubic-amoeba` (`packs/cubes-sample.flp.gz`).
  - Rotatable 6-face `cube6-2` (`packs/cube3d-sample.flp.gz`), `cube6-3`, `tetra-s1`, `octa-s1`, `dodecahedron` (`packs/solids3d-sample.flp.gz`), and **rotatable 3D torus donut** `torus3d-8x5` (`packs/torus3d-sample.flp.gz`) with 360° rotation-matrix orbit, perspective culling, ghosted back-face dots, unified drag glow, exact 3D-projected joint caps, and true 3D projected ribbon pipes.
- **Pack catalog & tooling**:
  - **64 packs** indexed in `packs/manifest.json` with `avg_fun_score` & difficulty tiers (incl. `shapes-amoeba-7x7`, `kids-4x4`, `interval-5x8`, `tower-9x4`, `rainbow-progression`).
  - `flow-pack --audit` supporting `.json` / `.jsonl` / `.flp` / `.gz` with duplicate breakdown, feature counts, color histogram, and solution/difficulty metrics.
  - Loose root artifacts archived into `archive/old_runs/`.
- **Web player (`flow_player.html`)**:
  - Inlined static Tailwind CSS, layered SVG rendering, incremental level grid updates, cached pack progress, lazy `dupSet`, `?pack=&level=` deep links, and GitHub Pages deployment.
  - Smart single-step hints (`H`), Daily puzzle & streaks, Weekly puzzle, Time Trial mode, stats & achievements, touch/wheel zoom & pan, active row/col crosshair highlight, "Next Pack" button, viewer/curator mode, settings/palettes/haptics/plops.
  - In-browser custom level & shape editor (`#editorModal` in Settings) with void cutouts and `?custom=` URL sharing.
- **Quality & CI**:
  - `.github/workflows/ci.yml` (`uv run ruff check` + `uv run pytest -v`, Node 22 inline JS syntax check, SHA-256 git checkout).
  - `.github/workflows/pages.yml` deployed on `setup-python@v6`, `upload-pages-artifact@v4`, `deploy-pages@v4`.
  - Automated `pytest` suite (36 tests, incl. inline JS `node --check`) and `ruff` linting.

## Remaining / Future
- [ ] **Partial-fill (`fill_all=False`) packs**: needs a stricter generator/uniqueness recipe so puzzles don't admit multiple solutions.
- [ ] **Celtic & Knot boards**: over/under player bridge rendering (backend `expand_graph_bridges()` already ready).
- [ ] **Party & Animal silhouettes**: custom mask / SVG importer.
- [ ] **Constructive large-board generators**: `cube6-4` (96 cells), `hex-r5` (91 cells), `8×8–9×9` Rainbow extension (via `generate_partition_rem0_scramble`), and `Extreme 14×14–16×16` packs.
- [ ] **Figure-8 crossing UX**: revisited later if a cleaner visual treatment is found.
- [ ] **Novel modes (beyond Flow Free)**:
  - Multi-layer / 3D interior voxel grids (`3×3×3` / `4×4×4` with layer slicing).
  - One-way / directed arrow edges.
  - Color-mixing / prism nodes.
  - Length-constrained / numbered endpoints.
  - Symmetric / mirror-coupled boards.
  - Blind / Zen / One-Stroke challenge.
  - Rotatable **Möbius strip** (`mesh3d`).
  - *(Maybe)* Fog of war / spotlight mode.
