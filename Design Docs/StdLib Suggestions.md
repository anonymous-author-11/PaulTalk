# Follow-Link Metadata

Add a metadata query that classifies a symbolic link's target, including missing
targets. `FileSystem.create_dirs` could then accept an existing directory link at
its destination instead of rejecting that link. The current metadata queries
inspect the link itself. Opening a directory iterator to validate the target
would impose an additional directory-read permission requirement.

# String Splitting Contracts

Give the byte-oriented StringBytes.split_once/rsplit_once helpers precise view
contracts. Their default contracts currently coalesce the source String and its
buffer. Text.split_once/rsplit_once now return text views with explicit lifetime
contracts, so the build exhibit no longer needs all_alias(text). The remaining
issue applies to callers of the lower-level byte splitting API, such as Path.

# String Copy Contracts

String.extend copies characters, but inherits List's permission to retain them.
An explicit `ret == self` contract adds to the inherited contract; it does not
replace it. `no_alias` suppresses inheritance, but cannot describe returning self.
Narrowing this needs a decision about explicit override contracts, not body-based
inference. The LR message formatter currently uses TextWriter's byte-copy API;
with a precise String contract it could use `message.extend(text)` directly.

# Text Codepoints

Expose codepoint iteration on Text, retaining String's specialized implementation.
The source-location renderer could use `for codepoint in text.codepoints()`
instead of `for codepoint in ValidUTF8Decoder{text.bytes().iterator()}` when
rendering a StringView. Keep the underlying text alive through the iterator.

# File Prefixes And Publication

The declaration cache checks that a file starts with the exact UTF-8 bytes of
some text. A file-prefix comparison should also accept another file, compare
in bounded blocks, and distinguish EOF from an IO error. This would replace
the cache-local comparison without decoding stale bytes or needing a C string.

The cache also needs to replace a destination only after its writer finishes
and the file closes. A filesystem operation for staged publication would let
the caller supply the contents without managing a temporary directory and
rename; an error or cancellation must leave the previous destination intact.

# Directory Entry Names

An import search can index the names and kinds directly inside a directory.
For that operation, constructing a complete normalized Path for each entry is
unnecessary. A directory iterator exposing the entry name and kind would let
the compiler form a Path only when it finds a matching module. Preserve the
existing full-path iteration for callers that use it.

# Comparing Byte Ranges

Binary search over sorted UTF-8 names needs the order of two byte ranges,
including when one is a prefix of the other or contains a zero byte.
`bytes.equal_bytes` calls `memcmp` and discards its sign. The compiler
prototype in `prototypes/region_slots` declares `memcmp` again to obtain
that sign. A bulk implementation of the existing `compare` operation for
contiguous byte spans would let it write `names.[mid].compare(needle)`
and leave byte comparison and prefix ordering to the library.

# Interning mutable identifiers

The compiler's import resolver uses two tables that number UTF-8 spellings,
one for module names and another for declaration names. Their callers need
`intern(name)` and `find(name)`. Mutating a supplied String afterward must
leave the stored spelling and its ID intact. The prototype's `Spellings`
already implements that ownership rule by copying just the bytes of new keys.

`Catalog[String]` supports stable numbering but requires stored keys to keep
their hash and equality. Copying on a miss satisfies that requirement. On the
captured resolver requests, the packed spelling table was substantially faster
in both compiler modes. If more clients need owned string keys, consider
sharing the packed interner in the library. The prototype and its comparison
are in `prototypes/import_visibility` and `artifacts/buffer-review`.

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

The native compiler streams MLIR to a writer, then passes the accumulated
bytes and their length to MLIR. A writer with growable contiguous storage
would let it do that without copying a completed Array. The compiler's
`ByteBuilder` and String's private `TailWriter` both implement this operation.
A subsequent write can replace the backing buffer, so a consumer borrowing
the bytes must finish before the next write. MLIR's extra zero byte belongs
in its adapter. The [output prototype](../prototypes/module_output/README.md)
compares the existing bounded writer, Array, and the two growing writers.

# Hashes for compiler caches

The build system hashes a file and later hashes the text it read. Both
operations should be able to use the platform SHA-256 implementation. A
one-shot `SHA256.digest(text)` and a buffer-range overload would let the compiler
hash its snapshots and keys directly. A shared hex encoder would let callers
format the result of `SHA256.digest(path)` as well.

The compiler can also reuse a tool's digest across builds when the file
system supplies its identity and change stamp. A file API that exposes this
pair would remove the platform-specific lookup from the compiler. The write
timestamp alone can be restored when an executable is replaced.

# Directory names without metadata

The compiler checks generated filenames in batches. It needs each name once
and already knows the directory. A scoped directory reader that supplies
names without first constructing an Entry and a full Path would let the
compiler use the same code on every platform. For example, it could insert
each name from `FileSystem.names(directory)` into a set, stop at its scan
limit and release the handle with `taking`. On Windows a bulk reader could
decode UTF-16 names directly. For an exact match against generated ASCII
keys it can skip names containing other characters.

# Splitting a string into owned strings

A compiler worker reads NUL-separated fields. The caller should be able to
keep writing this loop.

```paultalk
for word in text.split("\0") { args.append(word.to_string()); }
```

On a 137,419-byte catalog with 11,628 fields, a PaulTalk prototype counted
characters as it scanned for separators, then copied each field in one
transfer. It also preserved adjacent separators, a final empty field, and
non-ASCII character counts. This took under 1 ms in the isolated optimized
run, compared with 22–25 ms for the loop above.

For a one-byte delimiter, String can find each boundary and count the
characters in the same scan. A StringView with that count can materialize
its contents using a single range transfer from the source. The compiler
would then benefit without having to construct strings from raw storage.

# Reading and updating binary records

The compiler reads COFF section headers, symbol records and relocations at
fixed byte offsets. The library has `read_u64_le` for indexed bytes. The
same operation for 16 and 32 bits, with corresponding writes, would let
the object writer express a relocation update directly.

```paultalk
index = data.read_u32_le(offset);
data.write_u32_le(offset, index + base);
```

These operations need to work at unaligned offsets. COFF symbols are 18
bytes long. Checking a full record once should be sufficient for a series
of accesses to fields within it.

# Capturing a subprocess

The test runner in `test_modules/suite/capture.ptalk` needs both output
streams, the exit status and a deadline. It keeps the bytes for reports
and decodes them only for assertions. Other callers already choose their
own sinks with `Command.run`.

A capture operation could return a result with the status and two byte
collections. Then tests could write `result = command.capture(limit);`
and save `result.stderr()` even on a nonzero exit. The test runner would
still decide whether that exit is expected. Keep output available on a
timeout so a hung test can be diagnosed.

## Reading part of a JSON document

The benchmark manifest contains both program tests and interactive
benchmarks. A streaming reader with object and array iteration and a
`skip_value()` operation would let the reader in `test_modules/suite/benchmarks.ptalk`
skip the interactive configuration without implementing its own nesting logic.

## Repeatable command-line options

The test runner accepts multiple `--suite` values. The current Options parser
rejects every repeated flag, so the runner has to collect this one option
separately before parsing the others. A repeatable value declaration would
let it consume `args.values("suite")` in order and leave the parser in charge
of `--suite=name`, missing values, and the end of options after `--`.

## ISO dates for timestamped output

The performance suite writes a UTC date on each result file. It currently has
to call the C library to format the modification time of its last event.
A wall clock and an ISO 8601 formatter would let the benchmark code use
`Clock.now().iso_utc()` while keeping elapsed time on the monotonic clock.

