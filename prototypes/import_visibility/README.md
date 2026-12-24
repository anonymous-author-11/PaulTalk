# Imported-name lookup

This is the PaulTalk prototype used to benchmark how the compiler finds declarations through imports. `IndexedImports` inherits file and edge registration from the compiler and routes lookups to the resolver in this directory. The integrated resolver lives in `compiler/declarations/imports`.

`benchmark.mini` loads the frozen project and its 305 declaration headers, then checks 4,489 recorded queries. Each line of output gives the number checked and the nanoseconds spent inside lookup. The first line of each pair includes building the index. The second repeats those queries on the same index. Reading headers from disk, decoding the trace, and comparing the answers happen outside those timers.

Run these commands in PowerShell from the repository root. The `inputs` directory contains the recorded module declarations, ordered import edges and expected answers. The benchmark uses the compiler's import-file and header interfaces. It can run without the historical source checkout or the compiler build that recorded the trace.

```powershell
$env:PTALK_HOME = (Get-Location).Path
$env:COMPILER_SRC = (Resolve-Path compiler).Path
$env:PTALK_PATH = 'COMPILER_SRC'
$env:PATH = (Resolve-Path executables).Path + ';' + $env:PATH
executables/paultalk.exe compile prototypes/import_visibility/benchmark.mini --build-dir temp_build -j 4 -o temp_bin/lookup.exe -- bcrypt.lib
temp_bin/lookup.exe prototypes/import_visibility/inputs
```

Add `--debug` to the compile command to measure the development build. Compile `examples.mini` in the same way for the small cyclic, selective, private and ambiguous import examples. Running it without arguments prints `passed`. Passing one argument requests an ambiguous type and must produce that diagnostic.

The [traversal experiments](walks/README.md) compare this walk with cursor objects, recursive methods, and several stack representations on the recorded searches.

The same `walks/prepare.py` command accepts `marked`, `records`, and `multimap`. Each changes one part of the original resolver. `marked` extracts the reusable visited marks. `records` stores the heads and linked facts in standard arrays. `multimap` replaces the linked lists with a standard multimap. The `catalog` variant shows the intended snapshot-on-insert adapter. The Python host accepts its contract, while the PaulTalk compiler currently rejects retaining the result of `name.copy()` in the catalog under `no_alias`.
