# OpenFlow D4 & Warp Generation Performance Investigation

**Date:** 2026-12-30  
**Branches Inspected:** `master` (`2f7e59b`) and `experiment/grid-artifact-seeds` (`31a08de`)  
**Benchmark Host:** Pixel 10 (Android `aarch64`, Python 3.14.10, single worker `workers=1`, isolated temporary SQLite caches, bounded timeouts)

---

## 1. Executive Summary

1. **`experiment/grid-artifact-seeds` vs. `master`:**
   - `--artifact-seeds` **does not apply to warp modes** (or walls, links, bridges, or partial fill): `run_grid` (`openflow/cli_registry.py:632-644`) and `partition_paths_from_artifact` (`openflow/generators.py:357-366`) explicitly reject non-plain configurations, and the worker's `seed_paths` branch (`openflow/generators.py:2028-2041`) does not pass `warps` or `walls`.
   - On plain `5x5` grids (3,000-level comparison: 9.9s vs. 9.2s, +23.5% rolls), `run_grid` caps seed lookup at `limit=16` per color count and `generate_partition_rewire` (`min_seed_rewire_steps=1`) stops after a **single endpoint-steal move** on same-size (`rem == 0`) seeds, repeatedly sampling 1-step neighbors of the top 16 seeds while paying cross-process pickling and `_verify_flat_partition` overhead.
2. **Root Cause of the >7-Hour Warp Run (with `python-sat` Enabled):**
   - Pack inspection confirms `packs/warps-torus-16x16.flp.gz` is the lone incomplete warp pack on disk (`40/120` levels, FLPK v1; originally `40/150` in commit `d5af647`), while all `warps-h-*.flp.gz` packs on disk are pre-progressive FLPK v1 (`build_v1_packs.py --resume` rebuilds any non-v2 pack).
   - With `python-sat` (`cadical195`) enabled, primary `forbid_self_touch=True` SAT solving (`strict_s`) is fast even on `15x15` and `16x16` (**`0.05–0.12s`/candidate** on progressive warps; **`~1.2s`/candidate** on `16x16` full torus).
   - The multi-hour stall comes from **`strict_unique=True`'s second `forbid_self_touch=False` SAT pass (`loose_s`)** combined with an **uncapped CEGAR lazy cycle-elimination loop** in `solve_puzzle_sat` (`openflow/solvers.py:379-427`):
     - Dropping `forbid_self_touch` omits the `[-xu[c], -xv[c], ev]` adjacency-linking clauses (`openflow/solvers.py:361`), letting CaDiCaL tile slack regions with combinatorially many disconnected `2x2` and wrap-around cycles at **near-zero SAT conflicts per iteration**.
     - Because `solve_puzzle_sat` only budgets `conflicts` (`max_solver_nodes = 6,938,091` on `16x16`) and does **not** bound CEGAR cycle-blocking rounds, a single `16x16 prog-w5` or `16x16 torus` candidate stalls past `18s+` (`cap_s/l = 0/0`), while rejecting **93%+** of candidates that were already proven 100% unique under OpenFlow's actual `forbid_self_touch=True` gameplay rule.
     - Disabling `strict_unique` (`--no-strict-unique`) dropped `16x16 prog-w5` from **`>18.05s` timeout (`0/1`) → `0.36s` (`1/1`)** and `16x16 torus` from **`>18.05s` timeout (`0/1`) → `3.98s` (`1/1`)** on 1 Pixel 10 core.
3. **Secondary Bug Confirmed (`_init_valid_strips` Partial-Warp Witness Corruption):**
   - In `_init_valid_strips` (`openflow/generators.py:777-780`), whenever progressive/edge warps span both axes and `N + axis_warps > num_colors`, strip initialization fails and falls back to `if warp_set and rows == cols ...: _init_torus_staircases` / `_init_odd_torus_staircases`.
   - Those initializers wrap paths across **all `2N` border pairs** as if the board were a full torus, emitting disconnected witness endpoints (`bad_w`) on `24–44%` of `12x12..16x16` progressive rolls at `wc >= 2`. Every `bad_w` roll matched an `unsolvable` SAT solve **1-for-1** (e.g., `8/19` SAT solves wasted on `15x15 prog-w2`).
4. **Other D4 Variants (`standard`, `courtyard`, `links-*`, `bridges`, `shapes`, rectangular/kids):**
   - **`links-*` (`chain`, `loop`, `2loop`, `single_line`), `bridges-6x6/8x8`, `shapes-6x6/7x7`, `kids-4x4`, `interval-5x8`, `tower-9x4`, `combined-walls-warps-6x6`, and `mobius/klein-6x6` are all fast (`0.03s–0.54s` on 1 core)**. Notably, `links-loop-16x16` completed in **`0.41s`** even with `strict_unique=True` (`loose_s = 0.04s`, `rej_l = 0`) because backbite-mutated snake Hamiltonian cycles pack corridors tightly without `2x2` slack pockets.
   - **`standard-15x15/16x16` and `courtyard-16x16`** suffer high `rej_l` rejection (`67–100%` rejected by the `strict_unique` loose pass; `standard-15x15` went `0/1` in `6.24s` with `11/11` rejected by `rej_l` after `0/11` `rej_s`), though their per-call `loose_s` stays finite (`0.25–0.75s`) because outer board walls prevent torus/warp wrap-around cycle blowups.

---

## 2. Progressive Warp Tier Isolation Methodology

`progressive_warp_count` (`openflow/geometry.py:113-128`) ramps portal counts every `warp_step=30` levels (`wc = min(rows + cols - 2, 1 + idx // 30)`), splitting a 150-level pack into 5 bands of 30 levels (`wc = 1, 2, 3, 4, 5`). Aggregate 150-level runs hide late-tier stalls because:
- Fast `wc = 1..2` levels dominate mean `levels/s`.
- Proportional `max_seconds` slicing (`flow_generator.py:616-635`) starves later bands and `if len(band_lvls) < band_n: break` aborts remaining tiers on the first shortfall.
- Cross-band in-memory key tracking at `flow_generator.py:629` reads `item.get("dedupe_key")`, which `_build_level_entry` never populates (relying solely on `CacheSession` when SQLite caching is active).

To benchmark progressive tiers accurately:
1. Run each tier independently with `warp_mode="progressive"` and explicit `warp_count = wc` (`1..5`).
2. Pin `seed = base_seed + (wc - 1) * 1009` with `rotate_seed=False`.
3. Use an isolated temporary SQLite cache per tier (`output_file=None`).
4. Enforce both `max_seconds` and an outer process-group hard timeout (`start_new_session=True` + `os.killpg`), because `generate_levels` only checks `max_seconds` between completed futures and waits in `pool.shutdown(wait=True)`.

---

## 3. Empirical Profiles on Pixel 10 (`workers=1`)

### 3.1 Without `python-sat` (Pure-Stdlib DFS `solve_puzzle`, `sat_avail=False`)

On pure-stdlib DFS, solver wall time (`s_wall`) explodes once `rows >= 8` and `warp_count >= 4` because border warps remove degree-2/3 corner/edge pruning and prevent empty regions from disconnecting during flood-fill (`openflow/solvers.py:61-119`):

| Grid & Tier | Target | Accepted | Wall (s) | Rolls | Part Wall (s) | Part Fail | Solves | Solve Wall (s) | `rej_s` | `rej_l` | Caps (`s/l`) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `6x6 prog-w1..w5` (range) | 2/tier | 2/2 each | 0.25–0.37 | 3–9 | 0.01–0.04 | 0–7 | 2–6 | 0.01–0.09 | 0–1 | 0–3 | 0/0 |
| `6x6 torus (w12)` | 2 | 2/2 | 1.32 | 24 | 0.05 | 0 | 24 | 0.78 | 9 | 13 | 0/0 |
| `8x8 prog-w1` | 2 | 2/2 | 1.58 | 7 | 0.02 | 4 | 3 | 1.32 | 0 | 1 | 0/0 |
| `8x8 prog-w2` | 2 | 2/2 | 2.17 | 6 | 0.03 | 1 | 5 | 1.84 | 0 | 3 | 0/0 |
| `8x8 prog-w3` | 2 | 2/2 | 3.86 | 5 | 0.01 | 1 | 4 | 3.58 | 0 | 2 | 0/0 |
| `8x8 prog-w4` | 2 | 2/2 | 8.61 | 2 | 0.01 | 0 | 2 | **8.37** | 0 | 0 | 0/0 |
| `8x8 prog-w5` | 2 | **0/2** | 6.56 | 1 | 0.01 | 0 | 1 | **6.32** | 0 | 1 | 0/0 |
| `8x8 torus (w16)` | 2 | **0/2** | **10.06** | — | — | — | — | **>10.0** | — | — | **`HARD_TIMEOUT`** |

---

### 3.2 With `python-sat` Enabled (`cadical195`, `sat_avail=True`)

Under `--solver auto`, `8x8+` grids use `solve_puzzle_sat`:

| Grid & Tier | `strict_unique` | Accepted | Wall (s) | Rolls | Part Wall (s) | Part Fail | Broken Witness (`bad_w`) | Solves | Strict SAT (`strict_s`) | Loose SAT (`loose_s`) | `unsolv` | `rej_s` | `rej_l` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `8x8 prog-w1..w5` | `True` | 2/2 each | 0.31–0.44 | 2–7 | 0.01–0.04 | 0–4 | 0 | 2–5 | *(0.05–0.11 total)* | — | 0 | 0 | 0–3 |
| `8x8 torus (w16)` | `True` | 2/2 | 0.36 | 3 | 0.02 | 0 | 0 | 3 | *(0.11 total)* | — | 0 | 0 | 1 |
| `12x12 prog-w1` | `True` | 2/2 | 1.42 | 32 | 0.23 | 21 | 0 | 11 | *(0.66 total)* | — | 0 | 0 | 9 |
| `12x12 prog-w2` | `True` | 2/2 | 0.56 | 6 | 0.05 | 2 | **1** | 4 | *(0.26 total)* | — | **1** | 0 | 1 |
| `12x12 prog-w3` | `True` | 2/2 | 0.63 | 5 | 0.04 | 0 | 0 | 5 | *(0.26 total)* | — | 0 | 0 | 3 |
| `12x12 prog-w4` | `True` | 2/2 | 1.17 | 15 | 0.09 | 4 | **1** | 11 | *(0.69 total)* | — | **1** | 0 | 8 |
| `12x12 prog-w5` | `True` | 2/2 | 0.69 | 6 | 0.04 | 0 | **3** | 6 | *(0.30 total)* | — | **3** | 0 | 1 |
| `12x12 torus (w24)` | `True` | **1/2** | 6.26 | 8 | 0.05 | 0 | 0 | 8 | *(5.77 total)* | — | 0 | 3 | 4 |
| `15x15 prog-w1` | `True` | 1/1 | 1.45 | 8 | 0.12 | 7 | 0 | 1 | 0.05 | **0.99** | 0 | 0 | 0 |
| `15x15 prog-w2` | `True` | **0/1** | 6.13 | 34 | 0.29 | 15 | **8** | 19 | 1.09 | **4.08** | **8** | 0 | **11** |
| `15x15 prog-w3` | `True` | **0/1** | 6.28 | 14 | 0.13 | 4 | **1** | 10 | 0.60 | **5.07** | **1** | 0 | **9** |
| `15x15 prog-w4` | `True` | 1/1 | 2.11 | 3 | 0.03 | 0 | **1** | 3 | 0.22 | **1.51** | **1** | 0 | 1 |
| `15x15 prog-w5` | `True` | **0/1** | 11.52 | 9 | 0.08 | 1 | **3** | 8 | 0.81 | **10.11** | **3** | 0 | **5** |
| `16x16 prog-w1` | `True` | 1/1 | 6.33 | 24 | 0.27 | 17 | 0 | 7 | 1.17 | **4.33** | 0 | 0 | **6** |
| `16x16 prog-w2` | `True` | 1/1 | 1.88 | 5 | 0.07 | 3 | 0 | 2 | 0.17 | **1.30** | 0 | 0 | 1 |
| `16x16 prog-w3` | `True` | 1/1 | 2.48 | 5 | 0.07 | 1 | **1** | 4 | 0.36 | **1.65** | **1** | 0 | 2 |
| `16x16 prog-w4` | `True` | 1/1 | 0.73 | 1 | 0.02 | 0 | 0 | 1 | 0.07 | **0.37** | 0 | 0 | 0 |
| **`16x16 prog-w5`** | **`True`** | **0/1** | **18.05** | — | — | — | — | — | — | **`HARD_TIMEOUT`** | — | — | — |
| **`16x16 torus (w32)`** | **`True`** | **0/1** | **18.05** | — | — | — | — | — | — | **`HARD_TIMEOUT`** | — | — | — |
| **`16x16 prog-w5`** | **`False`** | **1/1** | **0.36** | **1** | **0.02** | **0** | **0** | **1** | **0.08** | **0.00** | **0** | **0** | **0** |
| **`16x16 torus (w32)`** | **`False`** | **1/1** | **3.98** | **3** | **0.05** | **0** | **0** | **3** | **3.60** | **0.00** | **0** | **2** | **0** |

---

### 3.3 Other D4 Grid Variants (`workers=1`, `sat_avail=True`, `soft=6s / hard=10s`)

| Variant | `strict_unique` | Accepted | Wall (s) | Rolls | Part Wall (s) | Part Fail | Solves | Strict (`strict_s`) | Loose (`loose_s`) | `rej_s` | `rej_l` |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| `standard-6x6` | `True` | 2/2 | 0.31 | 4 | 0.01 | 0 | 4 | 0.01 | 0.01 | 0 | 2 |
| `standard-12x12` | `True` | 2/2 | 0.69 | 5 | 0.04 | 0 | 5 | 0.11 | 0.22 | 0 | 3 |
| **`standard-15x15`** | **`True`** | **0/1** | **6.24** | **11** | **0.10** | **0** | **11** | **0.84** | **4.77** | **0** | **11** |
| `standard-16x16` | `True` | 1/1 | 3.43 | 3 | 0.04 | 0 | 3 | 0.74 | **2.28** | 0 | 2 |
| **`standard-16x16`** | **`False`** | **1/1** | **0.38** | **1** | **0.02** | **0** | **1** | **0.09** | **0.00** | **0** | **0** |
| `courtyard-6x6` | `True` | 2/2 | 0.28 | 2 | 0.01 | 0 | 2 | 0.00 | 0.00 | 0 | 0 |
| `courtyard-12x12` | `True` | 2/2 | 0.39 | 2 | 0.02 | 0 | 2 | 0.04 | 0.03 | 0 | 0 |
| `courtyard-16x16` | `True` | 1/1 | 2.58 | 7 | 0.08 | 0 | 7 | 0.51 | **1.52** | 0 | **6** |
| **`courtyard-16x16`** | **`False`** | **1/1** | **0.40** | **1** | **0.03** | **0** | **1** | **0.10** | **0.00** | **0** | **0** |
| `combined-walls-warps-6x6 (w1)` | `True` | 2/2 | 0.30 | 3 | 0.01 | 1 | 2 | 0.00 | 0.00 | 0 | 0 |
| `combined-walls-warps-6x6 (w4)` | `True` | 2/2 | 0.40 | 7 | 0.03 | 1 | 6 | 0.02 | 0.01 | 0 | 4 |
| `warps-mobius-6x6` | `True` | 2/2 | 0.34 | 4 | 0.01 | 0 | 4 | 0.02 | 0.03 | 1 | 1 |
| `warps-klein-6x6` | `True` | 2/2 | 0.54 | 2 | 0.01 | 0 | 2 | 0.04 | 0.24 | 0 | 0 |
| `links-chain-8x8` | `True` | 2/2 | 0.32 | 2 | 0.01 | 0 | 2 | 0.02 | 0.01 | 0 | 0 |
| `links-chain-12x12` | `True` | 2/2 | 0.39 | 2 | 0.03 | 0 | 2 | 0.05 | 0.03 | 0 | 0 |
| `links-loop-8x8` | `True` | 2/2 | 0.31 | 2 | 0.02 | 0 | 2 | 0.02 | 0.01 | 0 | 0 |
| `links-loop-12x12` | `True` | 2/2 | 0.40 | 2 | 0.04 | 0 | 2 | 0.05 | 0.03 | 0 | 0 |
| **`links-loop-16x16`** | **`True`** | **1/1** | **0.41** | **1** | **0.04** | **0** | **1** | **0.06** | **0.04** | **0** | **0** |
| `links-2loop-8x8` | `True` | 2/2 | 0.37 | 3 | 0.02 | 0 | 3 | 0.03 | 0.02 | 1 | 0 |
| `links-line-8x8` | `True` | 2/2 | 0.31 | 2 | 0.01 | 0 | 2 | 0.02 | 0.01 | 0 | 0 |
| `kids-4x4` | `True` | 4/4 | 0.36 | 4 | 0.00 | 0 | 4 | 0.00 | 0.00 | 0 | 0 |
| `interval-5x8` | `True` | 2/2 | 0.35 | 3 | 0.01 | 0 | 3 | 0.01 | 0.05 | 0 | 1 |
| `tower-9x4` | `True` | 2/2 | 0.29 | 2 | 0.01 | 0 | 2 | 0.00 | 0.01 | 0 | 0 |
| `bridges-6x6 (b=1)` | `True` | 2/2 | 0.04 | 2 | 0.00 | 0 | 2 | 0.00 | 0.00 | 0 | 0 |
| `bridges-8x8 (b=2)` | `True` | 2/2 | 0.15 | 2 | 0.11 | 0 | 2 | 0.01 | 0.01 | 0 | 0 |
| `shape-donut-6x6` | `True` | 2/2 | 0.03 | 2 | 0.00 | 0 | 2 | 0.00 | 0.00 | 0 | 0 |
| `shape-amoeba-7x7` | `True` | 2/2 | 0.05 | 2 | 0.01 | 0 | 2 | 0.00 | 0.00 | 0 | 0 |

---

## 4. Prioritized Low-Risk Action Plan (For `master`)

1. **Bound CEGAR cycle-elimination rounds in `solve_puzzle_sat` (`openflow/solvers.py:379-427`) and `solve_bridge_puzzle_sat` (`openflow/solvers.py:641-698`):**
   - Add a `max_cegar_rounds` cap (e.g., `256` or scaled modestly with board area) alongside `conf_budget`. When exceeded, set `hit_limit = True` and break so `forbid_self_touch=False` loose checks can never hang indefinitely at low conflict counts.
2. **Fix `_init_valid_strips` torus-staircase guard (`openflow/generators.py:777-780`):**
   - Require `len(warp_set) == rows + cols` (all horizontal and vertical wrap portals present) before calling `_init_torus_staircases` / `_init_odd_torus_staircases`. For partial warps where straight strips cannot fit, return `None` so `_roll_partition_worker` falls back cleanly to `generate_partition_rewire(..., warps=warp_set)` instead of sending broken witnesses (`bad_w`) to SAT.
3. **Scope `strict_unique` appropriately for giant (`>=15x15`) and high-warp/torus grids:**
   - Across `standard-15x15`, `courtyard-16x16`, and `warps-15x15/16x16`, `generate_partition_rem0_scramble` produces candidates with near-100% strict (`forbid_self_touch=True`) uniqueness, while `strict_unique`'s loose (`forbid_self_touch=False`) pass rejects `67–100%` of candidates and consumes `80–95%+` of runtime. Relaxing `strict_unique` (or auto-disabling it above e.g. `12x12` / on torus packs) makes `15x15` and `16x16` pack builds `10x–200x` faster while preserving true `forbid_self_touch=True` uniqueness.
4. **Add worker-level timing & per-`warp_count` stats (`openflow/generators.py`, `flow_generator.py`) + fix progressive `dedupe_key` propagation (`flow_generator.py:629`):**
   - Track `part_wall_s`, `strict_wall_s`, `loose_wall_s`, `cegar_rounds`, `partition_fail` (`unused_warp` vs. `search_fail`), `unsolvable`, `rej_strict`, `rej_loose`, and `solver_capped` per `warp_count` bucket, exposed via `--stats-json`.


---

## 5. Hotspots in Unaffected D4 Variants (`cProfile` Breakdown on Pixel 10)

For D4 variants unaffected by the `15x15–16x16` `strict_unique` loose-SAT blowup, function-level `cProfile` runs on Pixel 10 expose five distinct bottlenecks:

### 5.1 Masked D4 Shapes (`shape-amoeba-7x7`, `shapes-*-6x6`) — `generate_partition_shape` (`95.1%` of CPU)
*Workload: 10 levels of `shape-amoeba-7x7` (`1,942.4 ms` total)*
- **`generate_partition_shape` (`openflow/generators.py:2295`) consumed `1,846.7 ms` (`95.1%`)**, while solving + caching took `<96 ms` (`<5%`):
  - **`pick_start` (`openflow/generators.py:2333`) took `1,098.1 ms` (`56.5%` of total job time)** across `83,022` calls (`891,626` `builtins.sum` calls and `2.30M` generator-expression iterations on `sum(1 for v in nbrs[u] if grid[v] == -1)`).
  - **Root cause:** Unlike `generate_partition`, `generate_partition_shape` lacks `_partition_state_viable_flat` dead-end / disconnected-component pruning (`272,647` `extend_path` calls for 10 small levels when early paths pinch off masked peninsulas).
  - **Concurrency gap:** `run_shape` (`openflow/cli_registry.py:741`) runs single-threaded and ignores `-j / --workers`.

### 5.2 Bridges D4 Grids (`bridges-6x6`, `bridges-8x8`) — `generate_partition_bridges` (`90.3%` of CPU)
*Workload: 10 levels of `bridges-8x8 (bridges=2)` (`3,015.2 ms` total)*
- **`generate_partition_bridges` (`openflow/generators.py:1740`) consumed `2,723.2 ms` (`90.3%`) across 16 calls (`170 ms/call`)**, whereas 30 `solve_bridge_puzzle_sat` calls took only `239.9 ms` (`8.0%`):
  - Executed `5,842,342` `len()` calls, `1,508,844` `rng.random()` calls, and `788,267` `<genexpr>` allocations (`openflow/generators.py:1901`).
  - **Root causes:**
    1. `if not un_set: break` (`openflow/generators.py:1832`) exits rewiring immediately once unassigned cells are absorbed even if a color still has `len(p) < 3`, failing `any(len(p) < 3 for p in paths)` at line 1911 and discarding the attempt.
    2. When an unassigned cell is trapped behind locked 5-cell bridge crosses (`(op[-2] if oh else op[1]) in bridge_nodes`), there is no stagnation counter or shrink-perturbation move, so failed attempts spin all `max_iters = total * 450 = 28,800` iterations.
  - **Concurrency gap:** `_run_bridges_grid` (`openflow/cli_registry.py:469`) runs single-threaded and ignores `-j / --workers`.

### 5.3 Medium `8x8..12x12` SAT-Backed Grids (`courtyard`, `standard`, `links`, `warps`) — Python CNF Construction & `add_clause` (`85%` of SAT Time)
*Workloads: 15 rolls + 30 SAT solves of `links-loop-12x12` (`1,409.3 ms`) and `courtyard-10x10` (`695.3 ms`)*
- In `links-loop-12x12`, `solve_puzzle_sat` took `919.7 ms` cumulative across 30 calls, of which **`779.4 ms` (`84.7%` of SAT time, `55.3%` of total job CPU) was pure-Python clause construction and `Solver(bootstrap_with=clauses)` (`515,972` `add_clause` → `cadical195_add_cl` calls)**; actual C++ CaDiCaL search took `<140 ms` (`<4.7 ms/solve`). Same ratio on `courtyard-10x10` (`390.1 ms / 470.8 ms = 82.9%` in Python CNF setup + `258,542` `add_clause` calls).
- **Root cause:** Every candidate builds and bootstraps the full `O(N * C^2 + E * C)` CNF **twice from scratch** (strict + loose), even though ~99% of clauses are identical across candidates of the same `(rows, cols, num_colors, walls, warps)` and could be cached per worker via incremental assumptions.

### 5.4 Constructive `links-loop` & `links-chain` — Per-Round Segment Cutting (`15–22%` of CPU)
*Workloads: 15 rolls of `links-loop-12x12` (`1,409.3 ms`) and `links-chain-12x12` (`1,250.2 ms`)*
- `_cut_cycle_into_segments` (`openflow/generators.py:1132`) ran **`1,305` times for 15 rolls (`87` calls/roll, `315.3 ms` = `22.4%` of total CPU)**; `_cut_path_into_segments` (`openflow/generators.py:1393`) ran **`1,500` times for 15 rolls (`100` calls/roll, `183.9 ms` = `14.7%` of total CPU)**.
- **Root cause:** Both generators run `n_rounds = min(100, max(40, total_cells))` backbite rounds (`openflow/generators.py:1236, 1538`) and re-cut the entire Hamiltonian cycle/path on **every intermediate round**, overwriting `best_segs` ~90–100 times per roll instead of running the backbite walk first and cutting once at the end.

### 5.5 Small / High-Throughput Grids (`kids-4x4`, `standard-5x5/6x6`, `interval-5x8`, `tower-9x4`) — `4x` D4 Canonicalization & Per-Roll IPC
*Workload: Full 120-level `kids-4x4` preset (`120/120` accepted in `236` rolls, `3.11s` on 1 core — confirming `4x4` unique D4 space supports >= 120 levels)*
- **Redundant D4 hashing (`687.4 ms` cumulative = `33%` of active parent CPU):** `canonical_board_key` (`openflow/geometry.py:856`) ran **`962` times across `236` rolls (`4.08` calls/roll; `123,136` `_transform_coord` calls + `json.dumps` per call)** because `_compute_grid_corpus_key` hashes both `puzzle` and `sol` pre-solve (`flow_generator.py:971`) and recomputes both post-solve (`flow_generator.py:902`) without reusing `cand_ckey` when `sols[0] == cand_sol`, on top of dual worker-side signatures (`canonical_endpoint_signature` + `canonical_grid_puzzle_sig` at `openflow/generators.py:2106-2111`).
- **Fine-grained `ProcessPoolExecutor` IPC (`~1,330 ms` = `43%` of wall time):** Dispatching `<1 ms` partition and `<1 ms` solve calls as separate single-roll futures incurs two cross-process pipe/pickle round-trips per roll (`472` tasks for 120 levels; `6,000+` tasks on a 3,000-level `5x5` run).


---

## 6. Full v1.0.0 Release Generator & Pack-Builder Audit (`scripts/build_v1_packs.py`)

### 6.1 Current Disk State vs. `build_v1_packs.py` Schedule (80 Presets)
- **Already FLPK v2 & at target count (`10/80`):** 10 `-sample` packs (`cube3d-sample`, `cubes-sample`, `mobius3d-sample`, `shapes-extra-sample`, `shapes-graph-sample`, `shapes-new-sample`, `solids3d-sample`, `torus3d-sample`, `voxel3d-sample`, `weave-overpass-sample`).
- **Needs rebuild/build (`70/80`):**
  - **Tier A (`42/42`):** All 42 packs (`150` levels each) exist on disk as **FLPK v1**, so `build_v1_packs.py --resume` will regenerate all 42 into FLPK v2 (including migrating `warps-h-5x5..16x16` from fixed horizontal warps to `warp_mode="progressive"`).
  - **Tier B (`5/5`):** `combined-walls-warps-6x6`, `interval-5x8`, `kids-4x4`, `tower-9x4` are 10-level FLPK v2 placeholders (`10 -> 120`), and `warps-torus-16x16` is 40-level FLPK v1 (`40 -> 120`).
  - **Tier C (`16/16`):** None of the `*-sample.flp.gz` filenames exist yet (`--clean-deferred` will replace the pre-1.0 non-`-sample` files once built).
  - **Tier `sample` (`7/17`):** `shapes-{corners,cross,diamond,donut,lshape}-6x6-sample` and `warps-{klein,mobius}-6x6-sample` are still FLPK v1 (`5 -> 5`).

### 6.2 Bounded Probe of All 15 Remaining Non-Grid Tier C Generators (`workers=1`, Pixel 10)

| Preset | Generator | Probe (`got/n`) | Probe Wall (s) | Sec / Level | v1 Target | Est. 1-Core Time |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: |
| `celtic-knots` | `knot` | 2/2 | 0.07 | 0.03 | 16 | 0.5s |
| `cube3d-4x4` | `large` | 2/2 | 0.07 | 0.03 | 12 | 0.4s |
| `extreme-14x16` | `large` | 3/3 | 0.90 | 0.30 | 15 | 4.5s |
| `shapes-hex-r5` | `large` | 2/2 | 0.07 | 0.03 | 12 | 0.4s |
| `rainbow-progression` | `large` | 5/5 | 0.71 | 0.14 | 10 | 1.4s |
| `directed-6x6` | `mode` | 2/2 | 0.04 | 0.02 | 20 | 0.4s |
| `mirror-6x6` | `mode` | 3/3 | 0.03 | 0.01 | 18 | 0.2s |
| `numbered-6x6` | `mode` | 2/2 | 0.17 | 0.08 | 20 | 1.7s |
| `one-stroke-6x6` | `mode` | 2/2 | 0.03 | 0.01 | 15 | 0.2s |
| `partial-6x6` | `mode` | 2/2 | 0.05 | 0.03 | 15 | 0.4s |
| `partial-8x8` | `mode` | 2/2 | 0.11 | 0.06 | 15 | 0.8s |
| `prism-6x6` | `mode` | 2/2 | 0.07 | 0.03 | 15 | 0.5s |
| `shapes-hex-r3` | `graph` | 2/2 | 0.11 | 0.06 | 10 | 0.6s |
| **`shapes-hex-r4`** | **`graph`** | **2/2** | **5.67** | **2.83** | **5** | **14.2s** |
| `shapes-party-animals` | `shape` | 3/3 | 0.07 | 0.02 | 21 | 0.5s |

### 6.3 Six Overlooked v1.0.0 Generator & Builder Issues Found

1. **Inconsistent `strict_unique` policy across `14x14–16x16` generators:**
   - `build_extreme_14x16_pack` (`openflow/large_boards.py:935-945`) and `_run_graph_boards` (`openflow/cli_registry.py:922`) **already use `strict_unique=False`**, allowing `extreme-14x16` to generate curated `14x14–16x16` puzzles at **`0.30s/level`**.
   - `run_grid` (`flow_generator.py`) still defaults to `strict_unique=True` even on `15x15`, `16x16`, and `torus`, causing the multi-hour stalls on `warps-h-15x15/16x16` and `warps-torus-16x16` plus heavy `rej_l` drag on `standard-15x15/16x16` and `courtyard-15x15/16x16`.
2. **`shapes-hex-r4` (61 cells) misses the `>= 80`-cell MCMC scramble fast path (`95x` slower than 91-cell `hex-r5`):**
   - `_run_graph_boards` (`openflow/cli_registry.py:957`) only switches from DFS `generate_unique_graph_puzzle` to `generate_unique_graph_puzzle_scramble` when `board.num_cells >= 80`. As a result, 61-cell `hex-r4` (`2.83s/level`) runs ~95x slower than 91-cell `hex-r5` (`0.03s/level`), even though `_hex_serpentine_hamiltonian_path` (`openflow/large_boards.py:49`) works for any hex radius. Lowering the threshold to `>= 50` fixes `hex-r4` (and 54-cell `cube6-3`).
3. **Unbounded `sat.solve()` in `solve_graph_puzzle_sat` (`openflow/graph_shapes.py:1537`):**
   - Unlike `solve_puzzle_sat` and `solve_voxel_puzzle_sat`, `solve_graph_puzzle_sat` calls `sat.solve()` with neither `conf_budget` nor a CEGAR cycle-round limit. Safe under default `strict_unique=False`, but passing `--strict-unique` to `flow-gen graph` or `flow-gen 3d` on large meshes can stall indefinitely.
4. **Two bugs in `scripts/build_v1_packs.py`'s post-build duplicate audit (`scripts/build_v1_packs.py:204-219`, `openflow/pack.py:1678-1735`):**
   - *Missed exact/color duplicates on plain D4 packs:* `aud["dup_d4"]` in `audit_levels` is only `len(color_seen) - len(d4_seen)` (incremental D4 collisions), not `total - len(d4_seen)`. Line 213 checks `aud["dup_d4"]` alone and ignores `aud["dup_exact"] + aud["dup_color"]`.
   - *Constraint-blind `dup_exact` on walled/warped/mode packs:* `audit_levels` builds `k_exact` from endpoint cells (`puzzle`) only, ignoring `walls`, `warps`, `links`, `bridges`, `blocked`, `directed_edges`, `length_hints`, and `prism_nodes`. Two distinct levels sharing endpoint coordinates with different walls/warps/arrows/hints will trigger a **false-positive `AUDIT FAILED`**, while D4-rotated duplicates in `courtyard-*` or `warps-torus-*` go unchecked. Auditing `canonical_corpus_dedupe_key` across decoded levels solves both.
5. **Silent pure-Python DFS fallback in `scripts/build_v1_packs.py` when `python-sat` is missing:**
   - `--solver auto` prints no warning if `sat_available()` is `False`, silently running `10x10–16x16` packs on pure-Python DFS where they will hang for hours. Add an upfront preflight check in `build_v1_packs.py` requiring `sat_available()` (unless `--solver dfs` is explicitly requested).
6. **Android / Termux `python-sat` packaging note:**
   - On desktop Linux/macOS, `uv sync --extra sat` uses prebuilt PyPI wheels. On Termux/Android API 24, `uv sync` hits a missing `hypothesis` wheel in `dev`, and `python-sat` sdist compilation fails only in `mergesat3` (`fwrite_unlocked` undeclared unless `CXXFLAGS="-Dfwrite_unlocked=fwrite"` or `setup.py` `to_install` is trimmed to `['cadical195', 'glucose41']`).

### 6.4 Recommended Next-Week Pre-Build Checklist (Order of Execution)
1. Check out `master` and fix the 3 generator/solver blockers (`solve_puzzle_sat` + `solve_graph_puzzle_sat` CEGAR round cap, `_init_valid_strips` `len(warp_set) == rows + cols` guard, and `strict_unique=False` alignment on `15x15+` / `torus` matching `extreme-14x16`).
2. Fix `scripts/build_v1_packs.py` preflight (`sat_available()` check + `canonical_corpus_dedupe_key` audit check) and lower `_run_graph_boards` scramble cutoff from `80` to `50` cells.
3. *(Optional speedups if desired)* Fix `generate_partition_bridges` short-path/stagnation loop + `generate_partition_shape` viability pruning + single-cut `links-loop`/`links-chain`.
4. Run `scripts/build_v1_packs.py --resume` locally (0 token usage) with `python-sat` active.

---

## 7. Dependency & Source-Build Minimization Audit

An AST import scan across `openflow/`, `openflow_server/`, `scripts/`, `tests/`, and `flow_generator.py` confirmed which optional/dev dependencies carry unused native extensions, scripts, or transitive packages when building from source (e.g., on Termux/Android `aarch64` or minimal containers):

### 7.1 Generation & Pack Building (`core`, `sat`, `ortools`, `cli`)
- **Core (`flowgame`):** `dependencies = []` — 100% pure Python stdlib (`sqlite3`, `gzip`, `multiprocessing`, `urllib.request`).
- **`python-sat` (`--extra sat`):**
  - Upstream sdist compiles **20 C/C++ SAT solvers** (`cadical103/153/195/300`, `ergo`, `gluecard30/41`, `glucose30/41/421`, `kissat404`, `lingeling`, `maplechrono`, `maplecm`, `maplesat`, `mergesat3`, `minicard`, `minisat22`, `minisatgh`, `minisatep`), **3 C++ extensions** (`pycard`, `pyformula`, `pysolvers`), **14 standalone CLI scripts** (`examples/*`, `allies/*`), and pulls `six`.
  - OpenFlow only invokes `pysat.solvers.Solver` with **`cadical195`** (plus `g4`/`glucose41` only as a `try/except` fallback in `openflow/solvers.py`, `openflow/graph_shapes.py`, and `openflow/mode_voxel.py`). Runtime `sys.modules` inspection confirms only `pysolvers` and `pyformula` are loaded; `pycard`, `six`, `pysat.examples`, `pysat.allies`, and all 14 CLI scripts are unused.
  - Trimming `setup.py` via `scripts/build_minimal_pysat.py` to `['cadical195']` (or `['cadical195', 'glucose41']`) eliminates ~85–90% of C++ compilation, drops 14 `.venv/bin/*.py` scripts and `six`, and avoids Android Bionic API 24 build failures in `mergesat3` (`fwrite_unlocked`).
- **`ortools` (`--extra ortools`):** Only imported inside `solve_puzzle_cpsat` (`openflow/solvers.py:714`), never selected by `--solver auto` or `scripts/build_v1_packs.py`. Skip entirely on source builds.
- **`rich` (`--extra cli`):** Pure Python (`markdown-it-py`, `mdurl`, `pygments`); already optional with stdlib ANSI fallback in `openflow/cli_ui.py`.

### 7.2 Web Backend (`server`, `server-accel`, `server-binary`)
- **`uvicorn[standard]` → `uvicorn`:** Base `uvicorn` uses stdlib `asyncio` + pure-Python `h11`, avoiding `uvloop` (Cython/libuv), `httptools` (C), `websockets` (C), `watchfiles` (Rust/`maturin`), `PyYAML` (C `libyaml`), and `python-dotenv`. Optional C/Rust extras live under `server-accel`.
- **`orjson` → `server-accel`:** `openflow_server/app.py:202-209` (`_default_json_response_class`) already falls back cleanly to Starlette's stdlib `JSONResponse` when `orjson` (Rust/`maturin`) is absent.
- **`httpx` → `test` dependency group:** Never imported by `openflow_server/` (`Dockerfile` healthcheck uses stdlib `urllib.request`); used exclusively by `fastapi.testclient.TestClient` in `tests/test_server.py`.
- **`psycopg[binary,pool]` → `psycopg[pool]` (+ `server-binary`):** Base `server` uses pure-Python `psycopg[pool]` (loads system `libpq` via `ctypes` with zero C compilation); prebuilt wheel deployments without system `libpq` can add `server-binary` (`psycopg[binary]`).
- **`alembic` / `sqlalchemy`:** Synchronous migration runner only; builds pure-Python with `DISABLE_SQLALCHEMY_CEXT=1` and requires no `greenlet`.

### 7.3 Dev & Test Dependency Groups (`test`, `lint`, `dev`)
- Splitting `test` (`pytest`, `httpx`) and `lint` (`ruff`) out of full `dev` (which includes `hypothesis`, `playwright`, `pytest-benchmark`, `pyright`, `pre-commit` via PEP 735 `include-group`) keeps `uv sync` identical in CI while letting constrained/source hosts run `uv sync --only-group test` without Chromium, `nodeenv`, or platform-locked wheels.

