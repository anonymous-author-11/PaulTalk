# Method lookup prototype

The complete compiler source used by this prototype is preserved in `compiler/`.
Its method cache changes are separate from the production compiler. The performance
budgets are 350 ms optimized and 900 ms debug for candidate preparation across the
37-module sample. The original report, build helper, replay script and reference data
were local files under `artifacts/overnight-dec11/`, outside this repository.

The implementation is centered on these files.

- `compiler/classes/member_cache.ptalk` owns receiver-specific method families and signatures.
- `compiler/classes/member_header.ptalk` shares declaration headers and parent descriptions.
- `compiler/classes/member_template.ptalk` describes parameter-dependent types once per declaration.
- `compiler/calls/member_types.ptalk` binds those descriptions to an actual class.
- `compiler/syntax/cached_document.ptalk` retains decoded declaration nodes.

`measure.ptalk` compiles the frozen sample and prints phase times and output hashes.
`control.ptalk` measures elementary lookup and record-construction costs.
`examples.ptalk` checks inherited Self, changing bounds, and declaration invalidation.
`tuples.ptalk` checks inherited tuple signatures. The retention and nullable reductions
record compiler issues encountered during the experiment.

The original build used the following local helper.

```powershell
& ./artifacts/overnight-dec11/build_probe.ps1 -SourceDirectory prototypes/member_lookup/compiler -Entry prototypes/member_lookup/measure.ptalk -Compiler executables/ptalk.exe -Label preserved-probe
```

Add `-Release` for the optimized executable. Run the resulting executable through
`artifacts.overnight-dec11.measure_probe`, supplying its path, a result label, and
`artifacts/overnight-dec11/corrected-reference.txt`. That script verifies every emitted
module against an independently generated reference before accepting the measurement.
