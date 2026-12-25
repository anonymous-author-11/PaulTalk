# Follow-Link Metadata

Add a metadata query that classifies a symbolic link's target, including missing
targets. `FileSystem.create_dirs` could then accept an existing directory link at
its destination instead of rejecting that link. The current metadata queries
inspect the link itself. Opening a directory iterator to validate the target
would impose an additional directory-read permission requirement.

# String Splitting Contracts

[Text.split_once and rsplit_once](../lib/string.ptalk) now return pairs of
text views with explicit lifetime contracts. The original `StringBytes`
helpers no longer exist.

# String Copy Contracts

**Implemented.** [String.extend](../lib/string.ptalk) can declare
`~> { ret == self }` without inheriting the permission to retain inputs.
See [narrowing inherited contracts](Language%20Suggestions.md#narrowing-inherited-contracts).

# Text Codepoints

**Implemented.** `for codepoint in text.codepoints()` works on `Text`,
including views. `String` keeps its specialized implementation.

# File Prefixes And Publication

**Implemented.** [File.starts_with](../lib/file_system/file.ptalk) accepts another
file or text and compares in bounded blocks. [FileSystem.publish](../lib/file_system/index.ptalk)
takes a `FileContents` and closes the staged file before replacing the
destination. See [temporary build output](../lib/file_system/README.md#temporary-build-output).

# Directory Entry Names

**Implemented.** `FileSystem.names(path)` produces [DirItem](../lib/file_system/info.ptalk)
values with the name and file/directory flags. The caller can wait until
it finds a match to build a full path. See [entries and metadata](../lib/file_system/README.md#entries-and-metadata).

# Comparing Byte Ranges

[compare_bytes](../lib/bytes.ptalk) preserves the sign of `memcmp` and
compares lengths when one range is a prefix. The separate question is
which collection views should use that bulk operation for `compare`.

# Interning mutable identifiers

**Implemented.** [Spellings](../lib/spellings.ptalk) owns the byte
representation of the names it interns.

The compiler's import resolver uses two tables that number UTF-8 spellings,
one for module names and another for declaration names. Their callers need
`intern(name)` and `find(name)`. Mutating a supplied String afterward must
leave the stored spelling and its ID intact. For the original comparisons with `Catalog[String]` see the
[import resolver prototype](../prototypes/import_visibility/README.md).

# Indexed buckets

`Digraph` assigns one incoming and one outgoing row to each new node.
`GrammarAnalysis` and `ContractGraph` allocate one row per symbol or path.
An indexed collection of rows could express a known number of buckets,
append values to a specified row, and expose each row through `Indexed[V]`.
For example, grammar construction could use `productions.add(rule.left(), start)`
and keep its existing `for start in productions.[symbol]` traversal.

The row domain matters. These clients know when an ID becomes valid, including
when it still has no values. A dictionary keyed by arbitrary integers must
also accommodate negative and far-apart keys. The [bucket experiments](../prototypes/import_visibility/buckets/README.md)
compare direct indexing, hashing, append order, and frozen rows on both dense
and spaced-out IDs.

# A contiguous byte writer

**Implemented.** [GrowingWriter](../lib/iteration/buffer_writer.ptalk) is
shared by [ModuleText](../compiler/ir/instructions.ptalk) and [String](../lib/string.ptalk).
A subsequent write can replace the backing buffer. Finish using its bytes
before the next write. See the [output prototype](../prototypes/module_output/README.md)
for comparisons with the earlier implementations.

# Hashes for compiler caches

[SHA256.digest](../lib/digest/README.md) accepts text, a buffer and byte
count, an open file or a path. [Hex.encode](../lib/text/hex.ptalk) formats
the digest.

The compiler can also reuse a tool's digest across builds when the file
system supplies its identity and change stamp. A file API that exposes this
pair would remove the platform-specific lookup from the compiler. The write
timestamp alone can be restored when an executable is replaced.

# Splitting a string into owned strings

The original workload was a compiler worker reading NUL-separated fields.
The goal was to keep this loop.

```paultalk
for word in text.split("\0") { args.append(word.to_string()); }
```

On a 137,419-byte catalog with 11,628 fields, a PaulTalk prototype counted
characters as it scanned for separators, then copied each field in one
transfer. It also preserved adjacent separators, a final empty field, and
non-ASCII character counts. This took under 1 ms in the isolated optimized
run, compared with 22–25 ms for the loop above.

[SplitTextIterator](../lib/string.ptalk) now uses `slice_bytes_until`.
The numbers above describe the original experiment.

# Reading and updating binary records

**Implemented.** [ByteOrder](../lib/endian.ptalk) reads and writes integers
at byte offsets. For example, COFF symbols have an 18-byte stride, so a
field can be unaligned.

```paultalk
order = ByteOrder.little();
index = order.get[u32](data, offset);
order.put(data, offset, index + base);
```

# Capturing a subprocess

The test runner in `test_modules/suite/lib/runner/capture.ptalk` needs both output
streams, the exit status and a deadline. It keeps the bytes for reports
and decodes them only for assertions. Other callers already choose their
own sinks with `Command.run`.

A capture operation could return a result with the status and two byte
collections. Then tests could write `result = command.capture(limit);`
and save `result.stderr()` even on a nonzero exit. The test runner would
still decide whether that exit is expected. Keep output available on a
timeout so a hung test can be diagnosed.

# Reading part of a JSON document

The benchmark manifest contains both program tests and interactive
benchmarks. A streaming reader with object and array iteration and a
`skip_value()` operation would let the reader in `test_modules/suite/benchmarks.ptalk`
skip the interactive configuration without implementing its own nesting logic.

# Repeatable command-line options

The test runner accepts multiple `--suite` values. The current Options parser
rejects every repeated flag, so the runner has to collect this one option
separately before parsing the others. A repeatable value declaration would
let it consume `args.values("suite")` in order and leave the parser in charge
of `--suite=name`, missing values, and the end of options after `--`.

# ISO dates for timestamped output

The performance suite writes a UTC date on each result file. It currently has
to call the C library to format the modification time of its last event.
A wall clock and an ISO 8601 formatter would let the benchmark code use
`Clock.now().iso_utc()` while keeping elapsed time on the monotonic clock.

