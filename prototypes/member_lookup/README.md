# Method lookup prototype

The complete compiler source used by this prototype is preserved in `compiler/`.
Its method cache changes are separate from the production compiler. The performance
budgets are 350 ms optimized and 900 ms debug for candidate preparation across the
37-module sample. The latest verified measurements and completion status are in
[the run report](../../artifacts/overnight-dec11/run1.md).

The implementation is centered on these files.

- `compiler/classes/member_cache.mini` owns receiver-specific method families and signatures.
- `compiler/classes/member_header.mini` shares declaration headers and parent descriptions.
- `compiler/classes/member_template.mini` describes parameter-dependent types once per declaration.
- `compiler/calls/member_types.mini` binds those descriptions to an actual class.
- `compiler/syntax/cached_document.mini` retains decoded declaration nodes.

`measure.mini` compiles the frozen sample and prints phase times and output hashes.
`control.mini` measures elementary lookup and record-construction costs.
`examples.mini` checks inherited Self, changing bounds, and declaration invalidation.
`tuples.mini` checks inherited tuple signatures. The retention and nullable reductions
record compiler issues encountered during the experiment.

From the repository root, the saved build helper compiles either mode.

```powershell
& ./artifacts/overnight-dec11/build_probe.ps1 -SourceDirectory prototypes/member_lookup/compiler -Entry prototypes/member_lookup/measure.mini -Compiler executables/paultalk.exe -Label preserved-probe
```

Add `-Release` for the optimized executable. Run the resulting executable through
`artifacts.overnight-dec11.measure_probe`, supplying its path, a result label, and
`artifacts/overnight-dec11/corrected-reference.txt`. That script verifies every emitted
module against an independently generated reference before accepting the measurement.
