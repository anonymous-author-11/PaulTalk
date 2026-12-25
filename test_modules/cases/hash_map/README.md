# Callback Map Baseline

`swiss_map.ptalk` and `swiss_store.ptalk` preserve the implementation from before
the protocol-map refactor. Keep them independent of `lib/swiss`, without
refactoring, API migration, or sharing its implementation.

`hash.ptalk` preserves the original callback-specialization workload. Its added
import and alias select this snapshot explicitly. `test_hash` retains the
original optimization assertions; `test_hash_protocol` tests the new map.

Run `python tests.py --suite codegen` to include both versions and the
executed-write checks. See the [suite guide](../../suite/README.md#time-and-evidence)
for selecting a compiler and forcing fresh optimization.

`keyed/map.ptalk` pins the interface the frozen implementation satisfies. Its
`keyed.keyed` import resolves to the same `KeyedStore` as the original module.
