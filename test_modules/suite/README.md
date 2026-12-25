# Testing PaulTalk

Run these commands in the folder containing `tests.py`. The
[CI workflow](../../.github/workflows/verify-build.yaml) runs the second
command for its correctness checks.

```text
python tests.py --suite fast
python tests.py --suite fast --suite tools --suite codegen --mode both
python tests.py test_numbers test_bad_binary --mode both
python tests.py --subject arrays,collections --mode debug
python tests.py --suite tools --list
python tests.py --suite codegen --compiler path/to/candidate.exe
```

**By default the tests exercise the compiler in this checkout.** [tests.py](../../tests.py)
builds the PaulTalk runner with the installed compiler. The runner builds
the parser generator and [compiler/main.ptalk](../../compiler/main.ptalk)
with that same seed, then runs the requested checks with its private executable.
The grammar, messages and generator binary all participate in the parser table
cache key. The bootstrap check always regenerates the tables independently.

Use `--installed` for the installed compiler or `--compiler PATH` for another
executable. `PTALK_TEST_COMPILER` supplies an explicit path by default.
With `--python`, shared cases exercise `ptalk_compile.py`. Native-only tests
continue to use PaulTalk. The linter, legacy CLI and mixed compiler checks
also require Python.

To skip rebuilding the runner itself during development, keep it outside
the build cache and run it directly. Rebuild it when its sources change. For example, in Windows Command Prompt:

```bat
set "PTALK_HOME=%CD%"
set "PATH=%CD%\executables;%PATH%"
executables\ptalk.exe compile test_modules/suite/main.ptalk --debug --build-dir temp_build -o temp_bin\suite.exe
temp_bin\suite.exe --list
temp_bin\suite.exe --suite handlers --mode both --slowest 10
```

## Selecting tests

The default `full` runs the correctness suite. Use `--list` to see names.
`--list-checks` leaves out the cases loaded from `tests.tsv`. Repeat
`--suite` to take a union and use `--subject` to restrict that selection
to source directories. For example, `--subject files,process,streams` selects
file, process and stream fixtures. It matches the registered input path,
so it cannot identify every program that happens to use a particular API.
A short test name such as `test_numbers` selects every input for that test.
The full name and `tests.CompilerTests.test_numbers` are also accepted.

| Suite | Purpose |
| --- | --- |
| `fast` | Language checks plus a small runtime and codegen selection, debug by default |
| `tools` | CLI, build cache, parser contracts, linters and runner |
| `frontend` | Language diagnostics and tools |
| `regression` | Programs, library behavior and the compiler bootstrap |
| `bootstrap` | Compiler self-reproduction and its client checks |
| `interop` | Standalone mixed-compiler checks in both directions. Select by itself |
| `handlers` | Effects, coroutines, borrowing, cancellation and cleanup |
| `codegen` | Optimized IR, executable size, lowering, executed writes and stack copies |
| `io` | Files, directories, subprocesses, sockets and deadlines |
| `stress` | Large programs, scheduling and concurrent builds |
| `perf` | Serial measurements of the benchmark manifest |
| `all` | Full correctness, then performance |

Use `--suite fast --suite tools --mode debug` for the former fast selection.
Every selection except `fast` alone defaults to `--mode both`. Two pairs of
hashmap test names refer to identical checks when targeting PaulTalk. Each
pair runs once and both names remain selectable. Under `--python` the pairs
exercise different compilers.

## Adding a case

Choose the subject directory under [cases](../cases) for a single file or
[projects](../projects) for an import tree. Put ordinary rejection cases
in that subject's `invalid/` directory. Add one row to the adjacent `tests.tsv`.
The runner reads these manifests at launch. Project entries are relative to
their subject directory. Keep their local imports in the project's own folder.

```text
regression	test_binary_literals	both	test_binary_literals.ptalk	"165\n0\n10\n1\n255\n-1\n4294967295\n4294967296"
frontend	test_bad_binary	parse	invalid/test_bad_binary.ptalk	"Expected a binary digit"	"Parsing Error:"
```

These examples come from [integers/tests.tsv](../cases/integers/tests.tsv). Separate columns with tabs.

1. Suite name.
2. Stable test name. Repeat for additional inputs under the same name.
3. Execution mode.
4. Path relative to the manifest.
5. A JSON string containing expected output or a diagnostic fragment.
6. An optional Python diagnostic as a JSON string, or the unquoted word
   `native` for PaulTalk-only cases.

| Mode | What runs |
| --- | --- |
| `both` | Each requested build mode |
| `release-first` | Same matrix, with release first in the plan |
| `debug`, `release` | A check that needs that particular build, regardless of the mode switch |
| `debug-only` | Debug, skipped when only release is selected |
| `reject`, `parse` | Rejection in a debug compile. The Python host also checks the error category. |

A program must exit successfully and match its transcript after line-ending
normalization and trimming the outer whitespace. A rejection requires status 1,
empty stdout, no executable, and the expected phrase in an error headline. A
match in a note or echoed source line alone is insufficient.

## Tests with several steps

A [Scenario](lib/runner/cases.ptalk) supplies `check(test : Test, project : Project)`.
Register it through [checks.ptalk](checks.ptalk) and its group. Use
`catalog.check` for a fixed mode, `catalog.only` for a mode that can be filtered
out, and `catalog.matrix` for both modes. Keep test-specific code in its group.
Use `catalog.native()` for a check that requires a PaulTalk compiler when
shared checks target the Python host.

* [Frontend](lib/frontend) checks diagnostics and changes across source edits.
  To edit files, call `project.stage()` and use the project's private source tree.
* [Contracts](lib/contracts) checks the CLI, cache, linter and runner. The
  runner checks launch a second copy of the executable with a temporary test
  project. They include intentional failures and check what the user sees.
* [Integration](lib/integration) runs programs with files, child processes,
  sockets and time limits. [Peers](lib/peers) supplies the child programs.
* [Runtime](lib/runtime) measures resource lifetimes, stack copies and
  cleanup with private runtime sources. Test runs leave the SDK untouched.
* [Codegen](lib/codegen) runs optimized executables and inspects their IR.
  The lookup test also instruments writes and checks the answers again.
* [Bootstrap](lib/bootstrap) generates the parser tables, builds the compiler,
  has that compiler rebuild itself in an empty cache and runs client tests with
  the second executable. On Windows the two builds must be byte-identical.
  The client checks compile the same callers and providers twice, switching
  which compiler builds each side. They exercise virtual dispatch, generic
  fields, copied and shared strings, typed results, callbacks and error
  handling. They explicitly assign the iteration module to PaulTalk because
  the Python compiler rejects the contract of `Writer.write_from(Iterable)`.
  To run those clients directly against the installed compiler use
  `python tests.py --suite interop --installed`.

A scheduled task owns one input in one mode from setup through any number of
compilations and executions. An assertion or child process failure fails the
test. Any other inputs for that test still run. Use `test.skip(reason)` for
a check that does not apply to the selected backend.

## Time and evidence

```text
python tests.py --suite fast --report-dir artifacts/tests/example --slowest 10
python tests.py --failed artifacts/tests/example --list
python tests.py --failed artifacts/tests/example --mode debug -v
```

Reports default to a new folder under `artifacts/tests`. Use a new
`--report-dir` for each run. The runner records seed and compiler hashes,
the plan, command arguments, start times, exit statuses and durations in
`events.jsonl`. A batch has one command and one result per input. The
[runner](lib/runner) keeps raw output and sources, plus executables and
optimized IR for failures. The bootstrap's client report lives under its
test directory in `evidence_1`.

`--failed` selects failed, errored and unfinished tests from a previous run
and uses the compiler and modes of the new command. A completed report with
no failures has an empty rerun. An interrupted report without a recoverable
plan is an error. If a request excludes every check, the runner returns
a nonzero status.

The summary reports elapsed time and worker occupancy. `worker_seconds`
sums time inside worker tasks, including time waiting for subprocesses.
`capacity_seconds` sums elapsed group time multiplied by the worker limit
for that group. Their ratio measures how much of the available concurrency
the runner used. CPU utilization is a different measurement.

`-j` (default 4) limits concurrent checks. Independent debug programs and
rejections can share compiler processes through `ptalk batch`. Each worker runs its own batch of at most 16 inputs and releases the
outputs before taking more work. Each input retains its own assertions. Edits, compiler process tests and
custom link commands use separate invocations. `--no-batch` disables batching.
A positive `--compile-timeout` also disables it, so each compilation has its
own deadline. `--timeout` and `--compile-timeout` are in milliseconds.
The defaults are 60000 for programs and unlimited for compiles. The environment
defaults `PTALK_TEST_TIMEOUT` and `PTALK_TEST_COMPILE_TIMEOUT` use seconds.
Individual scenarios can specify their own program deadlines.

Use `--slowest N` to see the N most expensive test names. Their times sum the
checks for each name, including preparation and the time spent waiting for
children. Concurrent checks overlap. The suite wall time is separate and
includes batch startup. Building the runner with `tests.py` takes additional time.

Release IR checks request the compiler's `--emit-bitcode FILE` output. Its
cache keys cover the compiled inputs, compiler, backend, target, runtime and
tools. The suite still links, executes and checks the IR on a cache hit.
`--fresh-codegen` forces the optimizer to run again by requesting all the
intermediates. Checks of earlier stages always request those intermediates.

Use `project.generate(name, text)` in a scenario's `prepare` method to build
an immutable, single-file input from a template. The report saves the generated
source. The compiler includes the source path in the module identity, so the
runner stores these inputs under `test_sources` in the build directory, keyed
by their contents. Tests that edit files use `project.stage()` in their private
working directory instead.

## Performance

```text
python tests.py --suite perf --warmups 1 --runs 5 --time-compiler
python tests.py test_modules.performance.CompilerPerformanceTests.test_scheduler_yield
```

Use the full name printed by `python tests.py --suite perf --list` when
running one benchmark. Register programs, names and outputs in [manifest.json](../perf_cases/manifest.json).
The runner checks every warmup and timed sample. A private runtime reads
the platform clock after startup and again at exit. Each record contains
the in-program samples, mean, median and separate process elapsed times.
The latter include launching the executable and collecting its output.

`--time-compiler` also times complete debug builds of the compiler from
source using the freshly built candidate. Each pair starts in an empty
build directory and immediately repeats the unedited build in that
directory. These samples include launch, import discovery, code generation
and linking. Parser table generation and the build of the candidate itself
are separate. No operating system caches are cleared.

The default regression limit is 1.25 times the reference median. A difference
of at most 1 ms is ignored. The same rule compares release against debug
when both are measured. Set `PTALK_PERF_MAX_REGRESSION_RATIO` to override
the ratio. `PTALK_PERF_RESULTS_FILE` overrides the default `perf.json` in
the report directory. `PTALK_PERF_BASELINE_FILE` overrides
`artifacts/perf/perf_baseline.json`. Use references measured the same way.
CI keeps the first passing measurements per branch, CPU and
`PTALK_PERF_EPOCH` in the Actions cache. A cache miss establishes a new
reference. Previous run artifacts keep the samples and the reference used.

## CI bootstrap

The [workflow](../../.github/workflows/verify-build.yaml) verifies the
five Windows seed files against [windows.json](../../.github/bootstrap/windows.json).
Supply those files in `executables/` or set the repository variable
`PTALK_BOOTSTRAP_URL` to a zip produced by the following PowerShell 7 command.

```powershell
./.github/bootstrap/windows.ps1 -Pack artifacts/bootstrap.zip
```

The package contains only the seed and the four link/runtime dependencies.
The checkout must also supply the compiler, runner, fixtures and LLVM tools.
A seed update requires deliberately updating the pinned file hashes.
