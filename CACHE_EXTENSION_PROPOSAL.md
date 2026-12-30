# Extended Generation Cache Proposal

## Status and relationship to `IMPLEMENTATION.md`

Item 12, “Unified Static SQLite Generation Cache,” is present on the updated `origin/master` baseline (including `StaticCacheDB`, `CacheSession`, and the `flow-gen cache` commands). This proposal adds a layer **above** that implementation: it does not redefine or replace its cache path, test isolation, solve facts, emitted-corpus tracking, generator-run accounting, or CLI.

The extension targets reuse of generated material for larger, more constrained, or mechanically richer puzzles. It is intentionally not an implementation plan for every optimization idea: first establish whether storing reusable artifacts improves generation throughput and puzzle quality.

## Experimental implementation status

The first slice is implemented on this branch: SQLite artifact metadata, compressed SHA-256-addressed level payloads, import from existing packs, filtered metadata lookup, hash-checked retrieval, source-aware cleanup, statistics, and `CacheSession` seed-access methods. `flow-gen cache seed-artifacts`, `artifacts`, `clear-artifacts`, and `clear-artifact` expose basic catalog operations. `flow-gen grid --artifact-seeds` can opt in to using compatible same-size partitions or embedding smaller witness partitions as partial starting states for the endpoint-rewire generator.

Imported artifacts record proof status as `unknown`; a solution witness is not a uniqueness proof. Only standard grid witnesses checked by the existing path verifier are marked `verified`. Other modes remain `unverified` and are excluded from default artifact listings. Artifact-based grid seeding is explicit opt-in, limited to full-fill, no-self-touch grids without walls, warps, or links; every fifth generation roll may embed a same-color smaller partition into the target board, extend its paths into uncovered cells, and then run the ordinary solve/uniqueness checks. Fresh rolls remain interleaved so a weak seed corpus cannot starve generation. An initial local 6×6, four-color comparison across eight fixed RNG seeds (one worker, five requested levels) measured 0.335s median without artifact seeds and 0.377s with 5×5 seeds; mean rolls fell from 10.75 to 9.75. A direct profile of 100 partition-worker attempts measured 0.489s without cross-size seeds and 0.622s with one in five seeded. This demonstrates functional reuse, not a speed improvement. Motif composition and persistent search-state caching remain deferred.

## Goals

- Reuse verified puzzles and useful structural seeds across runs and generator modes.
- Keep cache metadata searchable without loading the complete corpus into Python memory.
- Make large artifact storage practical on machines with ample disk, without imposing a small global size cap.
- Preserve correctness: a cached artifact is a candidate or seed, not proof that a transformed or composed puzzle remains valid or unique.
- Keep the runtime dependency-free; use SQLite and the standard library unless measurement justifies another backend.

## Explicitly out of scope

- Replacing Item 12's `solve_cache`, `emitted_corpus`, `generator_runs`, `CacheSession`, or `flow-gen cache` commands.
- Persisting every random roll, failed candidate, or capped solver run.
- A persistent, cross-mode cache of arbitrary DFS states as an initial feature.
- Treating two puzzles as interchangeable merely because their dimensions or generator names match.

## Proposed data layers

### 1. Keep Item 12's solve cache compact

Use the Item 12 solve cache for reusable solver facts about an exact canonical puzzle under exact rules. Preserve whether a result was proven or stopped by a node/time budget. A capped search must never be treated as proof of unsolvability, uniqueness, or non-uniqueness.

This layer is for avoiding repeated solving; it is not the storage location for full puzzle payloads or composition templates.

### 2. Add a verified artifact catalog

Add a separate catalog for complete generated puzzles and, later, explicitly composable motifs. Store searchable metadata in SQLite and keep larger payloads in a content-addressed artifact directory under the configured cache root:

- The catalog row records artifact hash, kind, schema version, generator and algorithm version, canonical topology/board key, dimensions, mode, rule fingerprint, proof status, quality metrics, creation time, last-use time, and reuse count.
- A compressed payload stores the canonical puzzle representation and a solution witness. For a full puzzle, record whether it was validated, proven unique, or proven to have multiple solutions, and the solver settings/budget used.
- Payload filenames derive from a cryptographic content hash. Write to a temporary file and atomically rename into place; verify the hash when reading.
- Reuse exact artifacts directly. Symmetry or color relabeling may be applied only when the transform preserves the recorded topology and rules; run the normal validation path on the resulting puzzle.

Keep *full puzzle seeds* distinct from *composable motifs*. A motif needs a defined interface—for example, boundary cells, endpoint/color constraints, and topology compatibility—rather than being an arbitrary partial board. Combining motifs produces a new candidate that must be solved and audited; the component proofs do not establish the combined puzzle's validity or uniqueness.

### 3. Defer persistent search-state caching

An in-process transposition table may be worth testing for a solver that revisits identical states. Key it by the complete normalized state, topology, rules, and solver version; cache only outcomes that are proven safe to reuse. Keep node/time-capped outcomes distinct.

Do not persist arbitrary search states across runs initially. State keys and values can dominate storage, most states may never recur, and a missing constraint in the key can make reuse incorrect. Add disk-backed state caching only after profiling demonstrates substantial exact-state reuse across separate solves.

## Storage and memory policy

Do not impose a small fixed total-disk quota. Expose optional per-layer limits or retention policies, with conservative defaults for transient data and user control for the artifact corpus. Use soft watermarks to report growth rather than silently deleting verified content.

- Keep the SQLite index and hot metadata small relative to the payload corpus.
- Allow the OS to cache frequently read database/artifact pages; tune SQLite page-cache and mmap settings from measured resident memory and throughput, not from disk capacity.
- Avoid converting the full signature corpus into Python `set`/`dict` objects. For large immutable indexes, evaluate a compact filter or sorted/indexed representation only if lookup profiling warrants it.
- Retain proven solve facts and verified artifacts by default. Give failed, capped, obsolete, or never-reused experimental entries shorter retention or explicit cleanup controls.
- If the catalog becomes large enough that maintenance or backup is costly, shard by stable dimensions such as artifact kind and topology family. Sharding is an operational choice, not a prerequisite.

## Cache lookup and generator integration

The shared generator session should offer optional seed retrieval keyed by compatible mode, topology, dimensions, and rule fingerprint. A generator can request:

1. exact prior artifacts for deduplication or reuse;
2. symmetry-equivalent seeds when the transform is rule-preserving; and
3. compatible motifs only when the generator declares a matching interface.

No generator should silently accept a cache hit as a newly generated, certified level. Retrieved candidates pass the same validation, uniqueness, and quality checks required for fresh candidates. Record whether each accepted output came from a direct hit, transformed seed, composed seed, or fresh search.

## Measurement and rollout

1. Measure the existing Item 12 cache's hit rate, memory use, and cold/warm generation time as the baseline.
2. Add artifact metadata and payload storage, then seed it from existing audited packs. Compare cold-cache and warm-cache runs with fixed seeds.
3. Integrate exact and symmetry-preserving artifact reuse before attempting motif composition.
4. Add motif support for one generator family with a clear boundary/interface contract; validate every assembled result normally.
5. Consider persistent search-state caching only if profiling shows repeated states across runs.

For each phase, record generation time, solve time, accepted puzzles, cache-hit category, audit/proof outcomes, bytes written/read, database and artifact sizes, peak RSS, and worker count. Compare puzzle quality and correctness as well as levels per second; a faster run that emits more duplicates or weaker puzzles is not a successful cache improvement.

## Open design questions for implementation

- Which generator family is the first target for reusable seeds or motifs?
- What difficulty/quality metrics should be stored and used to rank seeds?
- Should proof records distinguish solver implementations and versions, or only semantic rule fingerprints plus proof budgets?
- What retention controls and reporting belong in `flow-gen cache` after Item 12 lands?
