python3 - <<'EOF'
import cProfile, pstats, random
import flow_generator as fg

pr = cProfile.Profile()
pr.enable()
part, nodes, capped = fg.generate_partition(
    rows=5, cols=10, num_colors=6,
    fill_all=True, forbid_self_touch=True,
    min_path_len=3, max_path_len=12,
    rng=random.Random(42), max_nodes=100000,
)
pr.disable()
print(f"ok={part is not None} nodes={nodes} capped={capped}")
pstats.Stats(pr).sort_stats("tottime").print_stats(20)
EOF

