# Reading the parser's child slots

> **Historical replay.** The current compiler rejects the original lifetime
> contract for `NodeReader.read`. The current [parser](../../compiler/syntax/parser.ptalk)
> also omits some reductions. The saved child indices belong to the original
> trees. For example, `types.environment` requests slot 913 and now has only
> 607 child slots. Do not replay the trace against a different tree layout.
> See [PagedDocument](../../compiler/syntax/document.ptalk) for the current reader.

The parser produces flat node records and child indices. The semantic readers consume `Token` and `ParsedTree` objects. This prototype measures the conversion and repeated child access independently of parsing and MLIR emission.

`workload.zip` contains nine source files and the ordered sequence of 1,648,815 child requests made while checking their declarations and bodies. The corpus uses 359,189 distinct child slots. The preserved baseline in `document.ptalk` constructs a view for each request. `lazy.ptalk` caches individual nodes. `pages.ptalk` constructs small groups on first use, and `complete.ptalk` constructs every view up front.

The prototype groups 32 adjacent child slots. The integrated compiler groups 64 and shares one reader across all groups in a document. Header discovery touched just 1,678 distinct slots in these same sources, so headers and saved declaration outlines still decode individual nodes on demand.

The original replay used the following setup and a local copy of the generated parser tables.

```powershell
$env:PTALK_HOME = (Get-Location).Path
$env:COMPILER_SRC = (Resolve-Path compiler).Path
$env:FRONTEND_TABLES = (Resolve-Path artifacts/scalar_bootstrap).Path
$env:PTALK_PATH = 'COMPILER_SRC;FRONTEND_TABLES'
$env:PATH = (Resolve-Path executables).Path + ';' + $env:PATH
executables/ptalk.exe compile prototypes/syntax_views/benchmark.ptalk --build-dir temp_build -j 4 -o temp_bin/syntax-views.exe -- bcrypt.lib
python prototypes/syntax_views/replay.py temp_bin/syntax-views.exe
```

Each row gives the module name, nanoseconds for the first pass including construction, nanoseconds for a second pass on the same document, and the span checksum. Each module is measured on three fresh documents. The reported corpus time sums the nine per-module medians. To measure debug code, add `--debug` to the compile command.

Compile `verify.ptalk` in the same way and run the executable with `replay.py --verify` to check every token, rule, span, and child range against the packed tree.

## Buffer abstractions

`factoring/prepare.py` stages any of five versions in a fresh directory. `original` preserves the original per-page reader construction. `inline` keeps one reader in the document and serves as the control for the other three. `elements` uses a generic cache whose source reads individual elements. `bulk` asks the source to fill a page through a writer. `coverage` factors out only the record of loaded pages and leaves the element buffer with the document.

For example, run `python prototypes/syntax_views/factoring/prepare.py bulk artifacts/page-test/syntax` and use that directory's `benchmark.ptalk` or `verify.ptalk` in the commands above. Each uses the same frozen trace and tree checks.
