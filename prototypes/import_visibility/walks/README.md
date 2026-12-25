# Traversal experiments

> **Experiment notes.** These variants use the [original resolver](../README.md) and its compiler interfaces. The scripts below describe the original experiments.

Each variant replaces `ExportWalk` in a private copy of the import-visibility prototype. Building a separate executable for each gives LLVM the concrete types that version would have in use.

- `per_search.ptalk` constructs an `ImportCursor` for each search and reuses the frame buffer. `cursor_walk.ptalk` also keeps the cursor between searches.
- `definitions.ptalk` separates visited-file tracking, the cursor, and collecting definitions into three objects.
- `ranges.ptalk` moves saved edge ranges into a stack object. `value_frames.ptalk` stores each range as a pair of integers directly in a buffer.
- `frames.ptalk` uses an object for each suspended file. `pending.ptalk` pushes file numbers onto an array in reverse declaration order. `recursive.ptalk` uses the native call stack.

From the repository root, in PowerShell, choose a fresh output directory for each variant.

```powershell
$env:PTALK_HOME = (Get-Location).Path
$env:COMPILER_SRC = (Resolve-Path compiler).Path
$env:PTALK_PATH = 'COMPILER_SRC'
$env:PATH = (Resolve-Path executables).Path + ';' + $env:PATH
$prototype = 'prototypes/import_visibility'
$work = 'artifacts/import-walk-example'
python "$prototype/walks/prepare.py" per_search "$work/per_search"
executables/ptalk.exe compile "$work/per_search/measure.ptalk" --build-dir "$work/cache" -j 4 -o "$work/per_search.exe" -- bcrypt.lib
& "$work/per_search.exe" "$prototype/inputs" "$prototype/walks/requests" 10
```

The first output line gives the number of complete lookups checked and their elapsed nanoseconds. The `walk` line gives the number of searches, repetitions, total hits, and elapsed nanoseconds for all repetitions. It checks every ordered list of defining files before timing, prepares headers once, and rereads the same sequence of names on each repetition. Divide the last number by the repetition count to get the cost of one pass. The trial includes selecting each name's declaration flags. It bypasses the answer cache.

`requests` records the 2,511 actual calls to `ExportWalk.search` made during the 4,489-lookup trace. Each found one defining file. Compile `examples.ptalk` in the prepared directory to check cases such as ambiguity, cycles, and private or selective imports. Add `--debug` to either compile command to measure the development build.
