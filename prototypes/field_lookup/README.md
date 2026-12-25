# Resolving fields

> **Experiment notes.** The reported timings use the local `artifacts/n9/sample` corpus and a compiler snapshot outside the repository.

The benchmark compiles the 37 frozen modules in `artifacts/n9/sample`. It times each call from receiver lookup through registration of the declaring vtable in the using module. It prints the request count, elapsed nanoseconds, and a SHA-256 digest for each module's MLIR.

| Implementation | Release | Debug |
| --- | ---: | ---: |
| Reinterpret the declaration on each request | 669 ms | 1,690 ms |
| Discard every field answer when any class is registered | — | 654 ms |
| Discard the changed class and its descendants | 111 ms | 251 ms |
| Also share inherited fields through the declaring specialization | 111 ms | 236 ms |
| Integrated class index and field cache, including live argument changes | 92 ms | 234 ms |
| Original budget | 155 ms | 380 ms |

The three implementations with descendant invalidation produced identical MLIR to the reference for all 37 modules. They performed 8,526 requests. Refreshing descendants also caused the frontend to ask for fields again while rebuilding some class metadata. The reference performed 8,477 requests. The integrated timings are medians of two fresh processes per compiler mode.

The final implementation keeps a resolved field on a specialization whose type is fixed. A live argument list can change while keeping its lookup row, so the compiler elaborates its field type again on demand.

Compile `benchmark.ptalk` with the compiler source, this directory, and `artifacts/scalar_bootstrap` as package roots. Link bcrypt on Windows. Pass `artifacts/n9/outline-work`, `artifacts/n9/outline-cache/headers`, and `artifacts/n9/sample` to the executable in that order.

To reconstruct the implementation separately, copy `artifacts/overnight-dec10/output-fix/compiler`. Apply `../class_lookup/type_support.patch` and `integration.patch` to the copy. Place `../class_lookup/class_index.ptalk` in the copy's `types` directory. The earlier alternatives are in `experiments.zip`.

`examples.ptalk` checks distinct substituted field types. `refresh.ptalk` changes an intermediate parent's base class and asks for the grandchild's field again. `arguments.ptalk` changes the argument of the same generic type object after its first field lookup. Both cases must change the reported field type from `i32` to `i64`.
