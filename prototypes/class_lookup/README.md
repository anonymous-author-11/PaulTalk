# Looking up class specializations

> **Experiment notes.** This experiment needs the original `artifacts/n9` inputs, compiler snapshot and reference answers. Those files are outside the repository.

`class_index.ptalk` is a standalone copy of the index used by the compiler. The index assigns a number to a class specialization. One declaration can have several specializations, and replacing the declaration retires their numbers.

A compiler-bound application owns its argument list. Two fixed, equal applications can reuse the same row. A caller can also supply a live argument list. That list can change after lookup, and an earlier key can become equal to a later one. The ordered search handles both cases. Each fast lookup checks the row's identity token because a second directory can assign the same number to a different type.

| Replay of 117,527 lookups and 144 declaration refreshes | Release | Debug |
| --- | ---: | ---: |
| Original directory | 406 ms | 1,040 ms |
| Overnight prototype with the mutation check | 53.8 ms | 60.6 ms |
| Shared rows, median across two processes | 30.0 ms | 31.2 ms |
| Original budget | 40 ms | 85 ms |

`benchmark.ptalk` collects the actual type objects while compiling 37 modules and prints each module's MLIR digest. An independent insertion-order search records which request first created each answer. The benchmark checks every answer before timing and checks the sum on each of five timed replays in a fresh directory. It accepts an optional fourth argument with the original expected serials as NUL-separated decimal numbers.

The first three arguments are `artifacts/n9/outline-work`, `artifacts/n9/outline-cache/headers`, and `artifacts/n9/sample`. To reproduce the original request stream, copy `artifacts/overnight-dec10/round1/compiler` and apply `type_support.patch` to the private copy. Use the copy, this prototype directory, and `artifacts/scalar_bootstrap` as compiler package roots. Link bcrypt on Windows. The preserved original answers are in `artifacts/lookup-repair/expected`.

`examples.ptalk` exercises argument mutation, nested applications, insertion order when keys become equal, mutable owner strings, independent import graphs, and declaration refresh. `experiments.zip` retains the earlier implementations.
