Flow Generator Performance Test Configs
======================================
Each JSON config isolates one of the benchmark dimensions using a fixed seed (1337)
and a 200-roll cap so runs stay fast and comparable.

1. Stage Breakdown (use_cache: false)
   - bench_01_stage_5x5_nocache.json
   - bench_02_stage_5x8_nocache.json
   - bench_03_stage_5x10_nocache.json
   Compare: accepted/sec, gen_capped rate, and partition vs solver node counts.

2. Node-Cap Sweep on 5x10 (use_cache: false)
   - bench_04_nodecap_5x10_low.json  (max_gen_nodes: 50000)
   - bench_03_stage_5x10_nocache.json (max_gen_nodes: 100000, baseline)
   - bench_05_nodecap_5x10_high.json (max_gen_nodes: 400000)
   Compare: whether higher node caps actually increase accepted/sec or just burn time on dead ends.

3. Cache Overhead Check (use_cache: true vs false)
   - bench_06_cache_5x5_on.json  (compare against bench_01)
   - bench_07_cache_5x10_on.json (compare against bench_03)
   Compare: wall time and cache_hit / cache_streak behavior.

Note: Adjust `max_gen_nodes` / `color_min` / `color_max` if your local config.json
uses slightly different key names for the partition node cap or color range.
