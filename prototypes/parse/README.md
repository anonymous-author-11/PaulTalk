# PaulTalk parser prototypes

These benchmarks import the compiler's [parser](../../compiler/syntax/parser.ptalk) and [import reader](../../compiler/syntax/prefix.ptalk). The lexer returns symbols and byte spans. The LR loop writes four integers per syntax node and a separate array of child indices. Both arrays belong to the file. Full parsing reports a top-level import after the first ordinary statement at the offending import's source location.

The main benchmark, lexer check and tree pack/unpack programs build with the
current compiler. The other three probes use earlier interfaces. The header
probe passes a local source to a factory that may retain it. The interface
and discovery probes use older versions of `InterfaceFingerprint` and
`SourceSearch`.

Generate `scalar_tables.ptalk` as in the [compiler build instructions](../../compiler/README.md#building-the-compiler-with-paultalk).
With the same environment variables set, try this small input from Windows
Command Prompt. The original corpus was a local list of source paths.

```bat
echo intro.ptalk>temp_bin\sources.txt
echo lib/array.ptalk>>temp_bin\sources.txt
echo compiler/main.ptalk>>temp_bin\sources.txt
executables\ptalk.exe compile prototypes/parse/benchmark.ptalk --debug -o temp_bin\parse.exe -- bcrypt.lib
temp_bin\parse.exe temp_bin\sources.txt check
```

Omit `--debug` to measure the optimized program. Source manifests contain
one path per line. Compilation and grammar loading are outside the reported
parser time.

| Entry | Arguments | What it exercises |
|---|---|---|
| `benchmark.ptalk` | manifest, then `tree`, `check`, or `recognize` | Times contextual lexing and LR recognition or complete tree construction. Keeps every tree alive. `check` additionally prints the checksum of each tree after timing. `recognize` measures the LR machine alone with its live lexer. |
| `lex_bench.ptalk` | manifest | Records reference lexer contexts, symbols and spans, then times and checks the byte cursor. |
| `header_bench.ptalk` | manifest, optionally `names` | Reads the optional module declaration and leading import directives, then stops at the first body token. |
| `interface_check.ptalk` | manifest | Checks that the import prefix agrees with the declaration header and verifies the fingerprint returned by the file reader. |
| `discovery.ptalk` | entry source, target system, optionally `--edges` or `--probe` | Discovers the graph from the entry and builtins. Uses directory listings by default. `--probe` uses the existing resolver's individual file probes. |
| `pack_trees.ptalk` | manifest, pack filename | Parses the files and writes a build-local indexed pack, including each source digest. Reports time writing tree records in nanoseconds. |
| `read_trees.ptalk` | manifest, pack filename, optionally `reverse` | Reads records independently by offset, checks source identities and tree structure, and prints tree checksums. Accepts the same source order as the writer. `reverse` visits that index backwards. |

The pack is for workers on the same build with the same grammar. The prototype uses portable little-endian word encoding and ordinary file IO. The installed compiler does not consume it.
