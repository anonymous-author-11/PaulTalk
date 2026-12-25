# Method lookup by selector

> **Experiment notes.** The timings use an earlier compiler and the local `artifacts/n9` workload. The source snapshot is preserved here. The captured headers and reference output are outside the repository.

## 1. Selection

The previous experiment saved 5.01 seconds on average to the last bitcode in
two reversed pairs of four-worker builds of 321 modules. The two individual
savings were 7.85 and 2.17 seconds. That is enough to justify revisiting this
phase. Today's release replay spent 1.16 and 1.37 seconds in the original
candidate lookup and 442 and 372 ms in the previous prototype. This is the
cost of assembling the candidates for 16,995 calls across 37 modules, before
choosing an overload. The larger build includes parsing, checking, lowering,
code generation and linking.

## 2. Cost in principle

A hit needs a name and argument-count lookup, the receiver's specialization
and an indexed read. The cost should depend on the spelling length, not the
number of parents, overloads or calls already checked. At 3.3 GHz a hundred
cycles is 30 ns. Four dependent, uncached loads at 80 ns each would cost
about 5.4 ms over all 16,995 calls. A PaulTalk control on this machine took
1.12 ms optimized and 9.34 ms debug for this many integer lookups and the
creation of 2,962 three-input records. It measures the cheap end of the job.

The cost of a miss depends on declaration size and the ancestors contributing
methods. The old detailed debug run recorded 229 ms building or finding
families, 325 ms interpreting signatures and 17 ms on contextual inference.
The later prototype spent 119 ms optimized and 207 ms debug in binding on
2,834 misses, or 42 and 73 microseconds per miss. Those figures include the
language's own type representations, ABI decisions and region contracts.

## 3. Budgets

Keep the original 350 ms optimized and 900 ms debug totals. Allow 60/150 ms
for the 16,995 directory probes (3.5/8.8 microseconds each, including key
construction and specialization lookup), 140/300 ms to interpret or bind
roughly 3,000 signatures (47/100 microseconds each), 120/390 ms to walk
ancestors and build about 3,000 new families (40/130 microseconds each),
and 30/60 ms for contextual checks and registering checked signatures.
Compare emitted MLIR to the current compiler. Count any work moved to
declaration in the total. Check the cost of the whole build independently.

## 4. Design

Use the slot that Selectors already assigns to a method name and argument
count. A specialization keeps its families in numbered Slots. A missing
slot is a cache miss. Reuse ordinary candidates, distinguishing a Self
receiver from a statically named receiver. Keep callback inference, explicit
type arguments and caller-dependent bounds at the call site. Leave selector
invalidation independent of specialization creation.

Measure that first. Then share the typed declaration between specializations.
Use the existing declaration reader and TypeSubstitution. Keep the original
declaration's parameter representations, tuple layout and handler information.
Bind Self and inherited contracts to the receiver. Avoid a parallel hierarchy
of syntax recipes. Check both changes independently before combining them.

## 5. Prototype and controls

The compiler in this folder started as a copy of the current 214 PaulTalk
modules. The older experiment remains in the sibling member_lookup folder.
The workload uses the original 37-module manifest, its import graph and saved
declaration outlines. Each invocation starts a fresh process and compiles the
modules into memory. The harness checks the SHA-256 of each emitted module
against the currently installed compiler's output before accepting a timing.
The 37-module workload measures lookup in a working frontend. The independent
whole-build comparison starts at the command line with an empty build folder.

For lookup, start the clock at MemberLookup.candidates and stop after returning
the list of signatures. Add time spent recording checked signatures during
declaration. The directory and elaboration measurements are included in that
total. The selector timer measures building every class dispatch table, a
separate existing task that runs for other reasons too. I measured it to check
whether the faster lookup was just transferring work into index construction.

## 6. Measurements during development

| Debug prototype, successive versions | Lookup including registration |
| --- | ---: |
| Current implementation with timers | 2,766 ms |
| Receiver-specific groups indexed by existing slots | 1,779 ms |
| Reuse typed declarations and substitute types | 1,745 ms |
| Index imported names and reuse decoded syntax pages | 1,265 ms |
| Record contributing classes once per selector, reuse closed bounds | 853 ms |
| Give type names an integer index within the module | 800 ms |
| Skip linker spelling at calls and infer only method type parameters | 712 ms |
| Index ancestor scopes by spelling | 665 ms |
| Skip empty parameter lists during erasure checks, remove detailed sub-timers | 596 ms |

These are individual development observations. Load varied, so adjacent rows
do not measure precise marginal savings. In a paired run while another build
was optimizing, building selector tables took 1,178 ms before and 889 ms with
the sixth version. Lookup took 3,484 and 940 ms in that pair. Every row
produced 37 matching modules. The sixth version took 429 and 400 ms optimized
in two quiet runs, which missed the 350 ms target.

The examples check both inherited Self arguments and results, changing bounds,
invalidation through an ancestor, replacing a class before and after creating
a specialization, and requesting arities 2, 0, 1 (absent), then 2 again.

| Final prototype | Three independent invocations | Median | Budget |
| --- | --- | ---: | ---: |
| Release | 319.17, 292.60, 236.96 ms | 292.60 ms | 350 ms |
| Debug | 596.42, 639.81, 649.05 ms | 639.81 ms | 900 ms |

Each invocation matched the current reference on all 37 modules. The release
median includes 4.46 ms registering checked methods and 102.95 ms in the
lookup directory. It spent 88.56 ms binding 2,965 signatures. The remaining
96.63 ms includes filtering, accessors and the cases requiring inference.
The debug median includes 9.48 ms of registration, 183.14 ms in the
directory, 259.39 ms binding signatures and 187.80 ms in the remaining work.
The prototype passed the PaulTalk linter, including its compiler copy.

## 7. Reuse experiment

The two dense tables for selector names and class scopes use Spellings to
assign an integer to each distinct UTF-8 key. I tried putting Spellings and
the parallel array of values inside a NameTable[T] with get, insert, index,
and get_or_insert_with. I ran the factored, direct, direct and factored
versions in that order in debug. All 148 module comparisons matched.

| Work | Factored, first | Direct, first | Direct, second | Factored, second |
| --- | ---: | ---: | ---: | ---: |
| Lookup | 530.52 ms | 479.58 ms | 470.42 ms | 490.68 ms |
| Building selector tables | 682.72 ms | 643.33 ms | 588.74 ms | 617.87 ms |
| Whole sample | 26.70 s | 24.93 s | 23.56 s | 23.87 s |

The generic version cost an extra 35.6 ms in lookup on average. It also
required extra forwarding methods on the class-scope collection. Spellings
already shares byte hashing, collision checks and stable numbering. I kept
it as the common implementation. The two clients own different rules for
duplicate keys. A method joins an overload set. A second application of an
ancestor has to agree with the first application's type arguments.

## 8. Production results

The compiler now keeps the ordered declarations in classes/dispatch/selectors,
the signature and candidate caches in classes/candidates, and the reader and
substitution code for calls in calls/binding. The prototype retains the timing
probes. The production compiler adds 270 lines net across 17 PaulTalk files.

I compared these two optimized executables by SHA-256.

* Starting image, 2dad404998d7cdd626788504348365a8fc319075cad7f3904f32241155dfd34a
* Integrated image, ef65e103bbca970b345cbc3c8c457d72a2ab059b1a02b8705184a6453ca672d6

The production frontend compiled the same 37-module project to text files in
13.88, 22.94, 18.71 and 16.02 seconds in new, old, old, new order. All output
hashes matched. This measurement includes parsing, declaration checking, bodies
and emission. It uses the supplied project manifest. The following measurement
starts with ordinary import discovery.

Both programs compiled the integrated compiler/main.ptalk with --debug -j 4,
the same libraries and /Brepro. Each run began with a new build directory.
Windows could cache the source files. Times in seconds are cumulative from
process launch. The order was old, new, new, old, a self-reproduction check,
then old, new. Each row includes 324 modules.

| Image | Last bitcode | Last object | Linked executable |
| --- | ---: | ---: | ---: |
| Starting 1 | 84.18 | 129.37 | 130.24 |
| Integrated 1 | 62.00 | 100.94 | 101.73 |
| Integrated 2 | 63.56 | 103.87 | 104.57 |
| Starting 2 | 63.94 | 102.73 | 103.52 |
| Starting 3 | 65.77 | 104.27 | 104.95 |
| Integrated 3 | 61.50 | 99.41 | 100.02 |
| Starting median | 65.77 | 104.27 | 104.95 |
| Integrated median | 62.00 | 100.94 | 101.73 |

The median whole-build saving was 3.22 seconds. Pairwise savings were 28.50,
−1.05 and 4.93 seconds. Even the machine-code stage took 45.19 seconds in
the first run, versus 37.91–40.30 in the others on identical inputs. That
variation makes the first pair a poor predictor of a typical gain. Repeating
the command twice with each populated build directory gave median elapsed
times of 1.82 seconds before and 1.78 seconds after.

The compiler built by the first integrated run compiled its own source again
in a fresh directory. It reproduced every bitcode and the 30,843,392-byte
executable. All seven builds produced the same executable SHA-256,
36b63b0f479fd462f8fbd085912d763d9faa48d854206d7f3ea21cd6f55fa335.

All 32 existing release codegen tests passed with their original thresholds.
Seven native compiler tests passed. Nine debug programs printed the expected
output, including inheritance, callbacks, method bounds, dispatch, handler
types and tuples. The installed executable matched all 37 reference hashes.
The compiler and this prototype passed the PaulTalk linter.

The same 31 negative cases produced identical results on the starting and
integrated executables. Both rejected 24 and accepted seven that the Python
tests expect to fail. Two concern variance and five concern inherited
initialization. Both also rejected the positive union_dispatch program with
“Unsupported open type descriptor.” The two compilers agreed on the emitted
IR for handler_bounds and union_bound.

To rerun the prototype, set COMPILER_SRC to the absolute path of this
folder's compiler subdirectory, FRONTEND_TABLES to artifacts/scalar_bootstrap,
PTALK_PATH to COMPILER_SRC;FRONTEND_TABLES and PTALK_HOME to the repository
root. Put executables on PATH. From the repository root, the timing entry
point is prototypes/method_lookup/measure.ptalk. Its three arguments are
the absolute paths to artifacts/n9/outline-work, artifacts/method_lookup/headers
and artifacts/n9/sample. Compare the hash lines with the reference.json
in artifacts/method_lookup. The examples.ptalk entry point prints 1 on success.
