# PaulTalk compiler

On Windows, open a terminal in the folder containing `intro.ptalk` and `executables`.
See the [prerequisites](../README.md#install-prerequisites) for the system libraries.

```text
executables\ptalk.exe compile intro.ptalk --debug -o temp_bin\intro.exe
temp_bin\intro.exe
```

For a debug executable, a worker compiles a small source file straight to
a native object. In a large file the compiler can put the declarations,
synthesized methods and entry point in one object and groups of routine
bodies in separate objects. A method edit rechecks its group and the
declaration unit. If those two parts are the only work, the driver normally
checks them together so they share the parse and class layouts. Later groups
can reuse their objects when their source positions still match.

Requesting a single combined object keeps the intermediate bitcode for
linking. Omit `--debug` for whole-module bitcode and release optimization.

Native release builds use the local CPU's instruction set. Pass `--target TRIPLE`
to build for that target's baseline CPU. Both can share a build directory.
`--build-dir` selects the module and object cache (default `temp_build`).
`--backend` chooses the allocator. The default is [region](../Region%20Runtime%20System.md).
Use `bump` or `gc` to compare allocation strategies.
`-j` sets the maximum number of workers. By default the compiler uses up to eight
hardware threads. When compiling from another directory, set `PTALK_HOME` to
the folder containing `lib`, `data_files` and `executables`, or pass that
folder to `--sdk`. The native command reads the PaulTalk sources, discovers their imports, lowers MLIR
through the SDK library, and invokes LLVM and the linker. The Windows distribution uses LLD.
Use `--runtime-dir` to supply a directory of LLVM runtime sources independently
of the SDK. Both debug and release builds include their contents in the cache key.

### Building independent programs

Use `executables\ptalk.exe batch programs.jsonl --debug` for multiple entry points in a fixed
source tree. Give each program its own output. Paths are relative to the working
directory. Each nonblank line contains one JSON pair.

```jsonl
["one/main.ptalk", "bin/one.exe"]
["two/main.ptalk", "bin/two.exe"]
```

The compiler checks the manifest before writing outputs. A malformed manifest
or conflicting path fails the command. A program error leaves later programs
free to build. Each program produces one stdout line with the exit status,
compilation time in nanoseconds and diagnostic text, in input order. The
command exits with 1 if any build fails. To keep intermediate files for one
program, use `compile --save-temps` instead.

The compiler shares tool discovery, grammar tables, directory lookups and
parsed declarations. Each program resolves its own imports, checks its own
source and publishes its own output. Start a new invocation after editing
sources or changing dependencies.

### Debug information and caching

Both modes emit source line tables. On Windows keep the matching `.pdb`
beside the executable for source breakpoints and readable exception traces.
The default error handler prints to stderr, starting with the innermost
PaulTalk call. An explicit `Stacktrace{}.print();` shows the native stack,
including generated functions and addresses. Linux and Darwin objects carry
DWARF line information for external debuggers.

An unchanged build checks source contents and the filesystem lookups that
resolved the imports. Adding a platform-specific module, for example, can change
the build even when no existing file was edited. Once those checks pass, the
compiler can relink without parsing the sources again.

For a source edit, [Revision](project/revisions.ptalk) checks the file's
interface and the names it uses. When only the body asks about new names,
the compiler can check the changed file against the full source snapshot
and reuse the other units. This also works for changes to declarations
in an entry file that nobody imports. A change to imports, type lookups
used for scheduling, or the set of modules used by a unit triggers a new
dependency walk. [DeclarationIndex](project/dependencies.ptalk) follows
type references in signatures, so changing the class returned by a factory
can invalidate a caller that never names the class. A method with the same
name as a free function creates no such dependency. For bodies the parser
records identifiers and the types required by literals. It skips comments
and literal text.

Rechecking a client can reproduce exactly the same instructions. Each
checked unit records its imports and the name of its compiled file.
Within a given compiler, target and build mode, that name depends on the
emitted MLIR, selected lowering passes, source path and source locations.
When these match, a debug build can reuse the native object. Moving a
statement can therefore update a stack trace even if the instructions
stay the same.

In release mode the compiler optimizes the entry point with the definitions
it calls, restores the remaining reachable library code, then optimizes the
combined program. Large programs generate machine code in parallel after this
step. The native object cache uses bitcode contents, so an edit that emits
identical bitcode can reuse the optimized object.

## Profiling regions

In these examples, replace `main.ptalk`, `src` and `input.txt` with your program,
its source directory and its input.

Use `ptalk-compact` to see which loops accumulate storage. It builds a debug
executable, runs it once and checks proposed `compact` statements against
the source. The default scope is the entry file. Pass a file or directory
to `--scope` to profile dependencies.

```text
executables\ptalk-compact.exe profile main.ptalk --scope src -- input.txt
```

For a release build, or to repeat the workload, use the compiler flag
directly. These commands save standard error as a trace in Command Prompt.

```bat
executables\ptalk.exe compile main.ptalk --profile-regions src -o temp_bin\sample.exe
temp_bin\sample.exe input.txt 2>growth.log
executables\ptalk-compact.exe rank growth.log --check
```

The compiler instruments only the selected modules and links the profiling
runtime into that build. Profiling requires the region backend. Ordinary
and profiled builds can share a build directory.

Growth is measured through the last visit to the end of a loop body.
The summary shows which loop saw the most growth across all lifetimes.
Inside each lifetime the breakdown counts overlapping observations once.
It groups lifetimes by the first local observed, or by the loop accounting
for the most bytes when no local was recorded. A loop can appear in several
groups. Each breakdown describes the largest lifetime in its group.
Use `--all` for overlaps and growth below 64 KiB.

Ranking alone reads the trace. With `--check`, the tool also checks each
proposed edit against the current source. Use the same `PTALK_PATH` as the
profiled build. When a loop works on `self` or a parameter, the tool looks
for standalone calls in the same file that supply a locally allocated
object. It matches the selected declaration and the assignment reaching
the call. These are possible callers. The trace records no call stack.

For a single matching call, the tool tests a `compact` statement immediately
after it. Even if that edit compiles, the loop has already finished at that
point. To try compaction between iterations, move the loop into the caller
and have the method process one item or batch at a time.

To try a placement in an executable source file, use the local name and
the line where the loop begins.

```text
executables\ptalk-compact.exe main.ptalk
executables\ptalk-compact.exe main.ptalk pages@23 1 2 4 -- input.txt
```

The control run disables copying at the selected statement. The next
three runs copy on every visit, every second visit and every fourth visit.
The tool compares standard output, bytes retained, bytes copied, copy
time and storage during copying. All runs execute the program's other
effects. Growth alone cannot tell how much data a copy will reclaim.

## Diagnostics

Compiler errors go to standard error. A terminal gets color automatically.
Use `--color=never` for plain text or `--color=always` to keep color through
a pipe. In automatic mode, setting `NO_COLOR` to a nonempty value or
`TERM=dumb` selects plain text.

```text
error: Expected i32, got String.
 --> main.ptalk:2:15
  |
2 | print(area(3, "four"));
  |               ^~~~~~
note: Parameter 'height' declared here.
 --> rect.ptalk:1:23
  |
1 | def area(width : i32, height : i32) -> i32 { return width * height; }
  |                       ^~~~~~~~~~~~
```

Lines and columns start at one. Columns count Unicode code points.
The excerpt expands tabs to four-column stops. Parallel builds collect the
errors from each worker and print them in file and source order. The default
limit is 12. Use `--max-errors 30` to see up to 30.

For region errors, read the notes from the operation back to the declarations.
For example, a call to `copy.inspect()` can put `box` and `box.$item` in the
same region. The notes point to the assignment that made `copy` refer to
`box`, the method's `all_alias` clause, and the enclosing routine's contract.
An override can also expose a reference indirectly. If `@slot holds b`,
the receiver can retain `b` through `@slot`. The compiler shows that path
and the inherited contract together. All notes count toward a single error.

The [parser](syntax/recovery.ptalk) can try a missing token on a copy of its
state stack. It uses that copy only to find further syntax errors. Type checking
requires a successful parse. The compiler checks independent declarations
together before building the inheritance tables. After a statement fails,
[statement recovery](routines/recovery.ptalk) can recheck the body with fresh
bindings, omitting the failed statement and statements that depend on it.
Only the original, successfully checked program can produce output.

## Imports

Place imports after the optional module declaration and before other statements.
Each comma-separated item works like a separate import.

```text
import array, io;
import std.{Path, FileSystem as Files};
import time as clock;
```

`import array;` makes `Array` and `array.Array` available. Use
`import array.Array;` or `import array.{Array};` to bring in just that name.
Braces also select declarations from a package's public interface, so a
client can write `import io.{IO};` without mentioning its index file.
The example binds `FileSystem` as `Files` and requires a qualifier for
names from `time`, as in `clock.Clock.milliseconds()`.

Open imports and selected names are re-exported by default, under the
names used locally. A namespace alias is local to the importing file.
`no_export` can hide an imported module or a name from clients.

The driver discovers the import graph and reads declarations to resolve
names. [BuildSchedule](project/plan.ptalk) checks the entry before compiling
the implicit runtime dependencies. A mistake in a new program can therefore
be reported before building the prelude. Written types and constructors let
it schedule work early. Each worker records the modules supplying the
declarations it used alongside its compiled file. The driver follows these
references until it has all required modules, including on cache hits.
An unused re-export can therefore contribute to name lookup without
requiring a build of its bodies. Each required module is compiled as a
whole, including its uncalled functions.

## Forwarding

Write `forwards @field` after the fields and any class region clause.
Use commas for multiple fields. This [badge](../test_modules/cases/forwarding/records.ptalk)
combines three existing objects.

```text
class Badge extends Entry {
    @entry : Entry
    @counter : Counter
    @color : Color
    forwards @entry, @counter, @color

    def init(@entry : Entry, @counter : Counter, @color : Color)
    def id() -> i32 { return 5; }

}
```

`badge.advance()` calls `@counter.advance()`. The declared type `Counter`
determines which methods are available, including inherited methods and their
`where` conditions. The actual counter supplies the implementation. Only
`extends` establishes subtyping, so the badge can be passed as an `Entry`.

The wrapper's own methods take priority. If two targets supply the same
signature, implement it explicitly. The receiver inside a forwarded call
is the target. When `@entry.label()` calls `self.id()`, it uses the entry's
`id()`, even though `badge.id()` returns 5.

Initialize each target once in the wrapper's constructor. When a target
supplies a parent, it owns the parent's storage. Use the parent's methods
to access that storage. A forwarded `Self` result has the field's declared
type. An inherited promise to return the wrapper's `Self` needs an explicit
implementation, as in [Column](../test_modules/cases/forwarding/columns.ptalk).

See the [examples](../prototypes/forwarding/README.md) for generic methods,
region contracts, and rejected programs.

## Running the compiler tests

[The PaulTalk test runner](../test_modules/suite/README.md) owns selection,
execution, assertions and reporting. `python tests.py` builds and launches
it with the installed compiler. The runner then builds and tests a compiler from
the current sources. Use `--installed` to target the installed image directly.
The default selection includes correctness,
stress and codegen. Use `--suite fast` for a smaller selection and `--list`
to see which tests a command selects. Use `--python` to exercise the Python
compiler on shared cases.

To test a candidate before installation, pass its path with `--compiler`.

```text
python tests.py --suite codegen --compiler path/to/candidate.exe --build-dir temp_build
python tests.py --suite handlers --compiler path/to/candidate.exe --build-dir temp_build
python tests.py CompilerTests.test_mapped_callback --compiler path/to/candidate.exe --build-dir temp_build
```

The handler suite compiles its programs and instrumented runtime together with
the selected compiler. It checks suspension, resumption, cleanup, and the lifetimes
of borrowed data. The codegen suites also run the tail and backup tests so that
the candidate must meet the storage limits for repeated resumptions.

Release builds can write just the optimized LLVM bitcode with
`--emit-bitcode FILE`. A repeated build with the same inputs reuses that
bitcode alongside the cached object or archive. Requesting `--save-temps DIR`
always runs the optimizer to supply every intermediate stage. In the test
runner `--fresh-codegen` takes that route for all release IR checks.

The candidate builds the frozen callback map and the public protocol map in release mode.
A separate program checks insertion, successful lookup, misses, and removal on 600,000 keys.
The test counts executed stores and block copies/fills in its final optimized LLVM IR.
It checks the program's answers in both the ordinary and instrumented builds. Per-operation
budgets allow different instruction order, inlining, and loop shapes. The report records the
candidate path and saves the write counts in the instrumented program’s stdout. The `native-codegen` selector runs the same cases
as `codegen` and requires a PaulTalk executable.

The callback test uses the candidate's ordinary `compile` command, then runs the
program and calls a mapped collection's size callback after its factory has returned.

## Coming from the Python compiler

Python's `CompilationJob.compile` in `ptalk_compile.py` owns the build. In
PaulTalk, start at [Compilation.build](project/compilation.ptalk) for the whole
program and [TranslationUnit](frontend.ptalk) for one file. The project
discovers imports and schedules missing units. [Workers](project/pool.ptalk)
start with the largest jobs. Each worker requests another source as soon
as it is ready. When checking uncovers further imports, the driver can
send another batch to the same workers. Each worker parses a file and
declares its classes and functions once per job. Each group of bodies gets a fresh
set of references, constants and callbacks. [BatchCompiler](project/jobs.ptalk)
prepares the MLIR rewrite rules when its first module is ready for lowering.
It reuses them across batches, including those the driver runs locally.
[NativeWriter](backend/objects.ptalk) simplifies each debug unit in its
worker. It emits native code for an executable and bitcode for a combined
object. Release builds use [BitcodeWriter](backend/emission.ptalk).
[NativeLink.build](backend/link.ptalk) combines the results with the runtime.

In x86-64 debug builds, many calls can share the code for selecting and
invoking a method. [SharedCall](calls/shared.ptalk) passes the receiver,
the declared class's selector record, a relative slot and the operands.
The record contains the class ID and the position just past the selectors.
Counting backward keeps inherited slots stable when a subclass adds a
method. The helper consults the dynamic vtable and passes both receivers
to the selected implementation. Calls that need caller-specific work,
such as reconstructing a result frame on one branch, keep their local code.

Each cached unit records the machine signatures it needs.
[DispatchLibrary](backend/dispatch.ptalk) groups equal signatures across
units and sorts each group before compiling it. Changing the worker count
keeps the same groups and link order.

For x86-64 debug executables, LLVM uses SelectionDAG and the Fast register
allocator for program code. This reduces build time at the cost of extra
loads and stores in the resulting program. The shared dispatch routines
and runtime are optimized separately at O1.

For a large Windows x64 debug object, [CoffWriter](backend/coff/writer.ptalk)
splits the reachable LLVM program for parallel instruction selection with
the Basic register allocator.
[ObjectBuilder](backend/coff/object.ptalk) combines the sections, fixes
symbol indices and joins the CodeView line tables. If LLVM emits an
unrecognized layout, the compiler emits the object from the original
LLVM module in one piece.

For a combined debug object, `--save-temps DIR` saves `program.bc` after
the workers' simplifications and the bitcode link. It saves `final.bc`
after removing unreachable code, before any split for machine-code generation.

In Python, `CSTTransformer` constructs the nodes in `AST.py`. The compiler
walks that AST for `typeflow` and again for `codegen`. In PaulTalk, the LR
parser returns grammar trees. `ModuleReader.declare` establishes signatures
and classes. Follow [MethodBody](routines/bodies.ptalk) for the three steps
between a method declaration and an executable routine.

1. [BodyReader.resolve](routines/body.ptalk) builds a tree of [operations](routines/flow.ptalk).
   A branch owns its condition and two blocks. A write records which local or
   field it changes and the typed value being stored. An invocation keeps its
   selected declaration, receiver, arguments and the bindings in scope at the call.
2. [ResolvedRoutine.analyze](routines/resolved.ptalk) checks calls in evaluation
   order and follows definitions of escaping locals to their allocations.
   [RegionAnalysis](routines/contracts/analysis.ptalk) checks the resulting
   relationships against the method's contract. It follows both paths through
   a branch and joins their origins where control can continue.
3. `ResolvedRoutine.lower` builds the call frames and statements, including
   cleanup for private storage. [ModuleIR](ir/emit_module.ptalk) writes the MLIR.

The compiler uses the grammar and LR tables generated by `lib/lr`.
[Import discovery](syntax/prefix.ptalk) reads the optional module name and the
leading imports. On a declaration-cache miss, the driver [parses the file](syntax/parser.ptalk)
to hash its public interface and count its tokens for scheduling. A worker parses
the files assigned to it. Its [syntax tree](syntax/nodes.ptalk) stores rule or
token IDs, byte spans, and child indices. [SyntaxDocument](syntax/document.ptalk)
exposes individual nodes to the existing readers when they ask for them.
The normal build uses MLIR and LLVM from PaulTalk. The Python scripts in this
directory support bootstrapping, comparisons, and benchmarks.

## Source layout

| Location | Responsibility |
| --- | --- |
| [main.ptalk](main.ptalk), `project/` | Accept a command, discover imports, choose target-specific sources, and schedule builds. |
| [frontend.ptalk](frontend.ptalk) | Read a file's declarations and emit the requested routine groups. |
| `diagnostics/` | [Capture](diagnostics/issue.ptalk) the offending source lines, related declarations and help while the source is live. [Render](diagnostics/display.ptalk) the collected errors in the parent process. |
| `syntax/`, `declarations/` | Read grammar nodes, then resolve declarations, names, signatures, and imports. [ModuleReader](declarations/module.ptalk) owns the module being checked. |
| `types/` | Represent source types, check conformance and bounds, and cache class specializations in [ModuleEnvironment](types/environment.ptalk). |
| `classes/` | Construct classes and check inheritance and overrides. `layout/` determines field and frame layouts. `dispatch/` builds selectors and overload adapters. |
| [classes/forwarding](classes/forwarding/methods.ptalk) | Collect the methods exposed by each target field and generate calls to them. Both method lookup and class construction use this interface. |
| `routines/` | [Bodies](routines/bodies.ptalk) checks each body. `objects/` covers construction, conversion and returned views. `storage/` handles lifetimes and placement. `contracts/` checks the relationships promised by a routine. |
| `calls/`, `frames/` | [CallLookup](calls/lookup.ptalk) resolves a call. [MethodCall](calls/method.ptalk) emits it. `frames/inputs/` and `frames/results/` describe the allocation destinations exchanged at the call. |
| `literals/`, `strings/`, `handlers/`, `coroutines/` | Implement those language features, including their checked expressions and emitted operations. |
| `ir/` | Represent checked expressions, statements, and routines, then [write the MLIR module](ir/emit_module.ptalk). |
| `backend/` | Lower MLIR to LLVM bitcode, optimize it, generate machine code, and link a native program. |
| `bootstrap/` | Python support for building and comparing compilers. Run the developer commands below from the project root. |

To follow an instance method call, start at [RoutineReader.apply](routines/reader.ptalk).
`CallLookup` selects the slot. [CallChecks](routines/storage/receivers.ptalk)
checks the argument lifetimes and whether the receiver can retain them.
[MethodCall.lower](calls/method.ptalk) turns the result's required storage
into a frame for dispatch. At runtime the slot can still select an override.

For the questions answered by Python's `Scope.type_env`, read
[conformance](types/conformance.ptalk) for subtype checks and
[bounds](types/bounds.ptalk) for constraints on type parameters.
[ModuleEnvironment](types/environment.ptalk) holds reusable class information.
It keeps the method lookup order per class and [specializations](types/specialization.ptalk)
per applied type, so `List[i32]` and `List[String]` share an order but retain
different inherited type arguments.

## Development

The following Python tools were used to bring up the self-hosting compiler.
They keep their own development images and measurements under
`artifacts/scalar_bootstrap/`. For ordinary development, use the [test
runner](../test_modules/suite/README.md) or [build with PaulTalk](#building-the-compiler-with-paultalk).
For timings that include the whole build, use `python tests.py --suite perf --time-compiler`.

The Python tools below expect a matching parser table at a fixed path.
After [building the parser generator](#building-the-compiler-with-paultalk),
generate a copy for these tools in Windows Command Prompt.

```bat
if not exist artifacts\scalar_bootstrap mkdir artifacts\scalar_bootstrap
temp_bin\bootstrap\parser_gen.exe lib/lr/paultalk.grammar lib/lr/paultalk.messages artifacts\scalar_bootstrap\scalar_tables.ptalk
```

| Command | What it measures or checks |
| --- | --- |
| `py -m compiler.check --plan` | Show pending host builds without compiling. Add a module such as `calls.site` to see its dependents. |
| `py -m compiler.check` | Refresh the development frontend and compare native execution of the Linux clock wrappers with a host-runnable POSIX stand-in. |
| `py -m compiler.check --stage --dispatch` | Compile the selected whole modules with PaulTalk, link them back into the frontend, compare native layouts and output, and exercise dispatch across modules. |
| `py -m compiler.check --optimized-stage` | Optimize the self-hosted executable and require it to reproduce the same modules. |
| `py -m compiler.check --stage-module PATH` | Require an additional whole source file in the native stage. |
| `py -m compiler.check --prepare calls.overloads` | Prepare per-routine artifacts before working repeatedly on one module. |
| `py -m compiler.check --checked-edit compiler/declarations/reader.ptalk` | Verify a single body-only change against its previous interface and inherited construction requirements. |

When compiling with `--module-frontend`, add `--verify-frontend` to compare
the emitted function signatures, vtable slots and entry point with the reference
compiler's declarations. The bootstrap conformance checks enable this comparison.

The focused checks `--fields`, `--results`, `--writer`, `--strings`,
`--literals`, and `--diagnostic` exercise generated code using native callers.
Run the bootstrap regression with `python tests.py --suite bootstrap`.

The separate [Python benchmark](benchmark.py) is historical. It imports a
`TYPES` fixture removed from [compiler.check](check.py) and currently fails
before argument parsing. Its saved import catalogs also excluded import
discovery from some timings. The [suite's compiler benchmark](../test_modules/suite/README.md#performance)
measures the native command from process start through linking.

The development stage compiles every compiler module, including the executable
entry. It records a hash of each module's MLIR. After linking, the new executable
must reproduce every hash on the same inputs. The compiler file count excludes
the generated LR table and library modules.

### Build and declaration caches

The Python development build keeps private artifacts under `temp_build/jobs` and
reuses current dependency bitcode. Its module keys include source content,
target, import bindings and declarations. The host also records the bodies it
consults for inherited `Self{}` construction requirements. Module workers
publish completed artifacts independently. A new executable and build receipt
are required before a stage can use the replacements. Use `--fresh` after a
backend or tool change that the cache version does not cover.

The native [build session](project/session.ptalk) keeps headers under
`headers` in the selected build directory. The Python driver can instead
supply `PTALK_DECL_CACHE` to a PaulTalk frontend. That separate
[cache](declarations/cache.ptalk) is under `temp_build/frontend_declarations`
by default and uses the executable digest. It pairs the
original source bytes with declared and hidden names and an encoded declaration
tree. The tree retains source offsets. Most bodies are omitted. A method
that constructs `Self` can impose requirements on a subclass's constructors.
The declaration cache keeps its body and records the names used there.
Imports can read the names alone or decode the tree when they need signatures.
The frontend parses each module whose body it compiles. In a batch of edits to
one module, the dependency files are fixed. The frontend checks the edited
module's declarations and import bindings before reusing its region layouts
and resolved method families. Start a new batch when a dependency file changes.
For a whole-compiler build, the driver supplies one project catalog per worker.
Each module resolves names through its own import edges in that catalog.

### Building the compiler with PaulTalk

`python tests.py --suite bootstrap` automates the two builds and checks the
result. To keep a compiler of your own, the following example uses Windows
Command Prompt in the folder containing `compiler` and `executables`. The compiler imports its
generated LR table. Generate that table on the first build and whenever the
grammar, messages, or generator change.

```bat
set "out=temp_bin\bootstrap"
if not exist "%out%" mkdir "%out%"
set "PTALK_HOME=%CD%"
set "PATH=%CD%\executables;%PATH%"
executables\ptalk.exe compile lib/exhibits/parser_gen.ptalk --debug -o "%out%\parser_gen.exe"
"%out%\parser_gen.exe" lib/lr/paultalk.grammar lib/lr/paultalk.messages "%out%\scalar_tables.ptalk"

set "COMPILER_SRC=%CD%\compiler"
set "FRONTEND_TABLES=%CD%\%out%"
set "PTALK_PATH=COMPILER_SRC;FRONTEND_TABLES"
set "libs=executables/ptalk_mlir.lib bcrypt.lib /Brepro /debug:none,symtab"
executables\ptalk.exe compile compiler/main.ptalk --debug -o "%out%\ptalk.exe" -- %libs%
executables\ptalk.exe compile tools/compact/main.ptalk --debug -o "%out%\ptalk-compact.exe" -- %libs%
"%out%\ptalk.exe" compile compiler/main.ptalk --debug --build-dir temp_build\third -o "%out%\third.exe" -- %libs%
fc /b "%out%\ptalk.exe" "%out%\third.exe"
```

The two compilers use separate build directories. For a fresh reproduction
check, choose an empty directory for the second build. The installed
compiler in `executables` stays in place. Keep `executables` on `PATH` so
the new compiler can load `ptalk_mlir.dll`.

Place `ptalk-compact.exe` beside the matching `ptalk.exe`. It uses the
same parser tables, frontend and package search rules to validate edits.

For byte-for-byte comparison, these LLD options give the executable a
content-based timestamp and keep its function symbols in the executable.
Ordinary Windows links write a separate PDB whose identity depends on the
paths of the input objects.

### Using both compilers

In the same Command Prompt, this command uses the Python driver with the
new PaulTalk frontend for one dependency while producing a Linux object.

```bat
python ptalk_compile.py lib/file_system/file_io.posix.ptalk -o "%out%\file_io.o" --debug --target x86_64-unknown-linux-gnu --build-dir temp_build --module-frontend lib/file_system/file_flags.linux.ptalk "%out%\third.exe"
```

The driver passes source locations, module IDs and target-selected import edges
in a UTF-8, NUL-separated argument file. PaulTalk uses those declarations to
resolve member types in their defining module and checks that inferred names
are visible from the client. It computes class layouts and selector slots
there, before emitting the call.
