# Callback Map Baseline

`swiss_map.mini` and `swiss_store.mini` preserve the implementation from before
the protocol-map refactor. Keep them independent of `lib/swiss`, without
refactoring, API migration, or sharing its implementation.

`hash.mini` preserves the original callback-specialization workload. Its added
import and alias select this snapshot explicitly. `test_hash` retains the
original optimization assertions; `test_hash_protocol` tests the new map.

`keyed/map.mini` pins the interface the frozen implementation satisfies. Its
`keyed.keyed` import resolves to the same `KeyedStore` as the original module.
