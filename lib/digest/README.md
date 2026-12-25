# SHA-256

Import `digest.sha256` explicitly. `SHA256` is a `Writer[u8]`, so it accepts the
same iterators and iterables as other byte writers. It hashes bytes exactly as
supplied; it does not decode text, normalize line endings, or call `close` on its source.

```text
import digest.sha256;
import file_system;
import io;

taking file = File{"intro.ptalk", "rb"} {
    key = SHA256{file}.hex();
    IO.print(key);
}
```

`SHA256{source}` consumes the entire source. An iterator is consumed from its
current position; an iterable supplies a new iterator. When an object supports
both interfaces, its iterator interface is used directly. For a string, pass
`text.bytes()` to hash its UTF-8 representation.

For incremental input, construct `SHA256{}` and use `write(byte)` or
`write_from(source, count)`. The latter consumes at most `count` bytes and returns
the number consumed. The inherited count-free `write_from(source)` has the usual
`i32.max()` per-call limit; the whole-input constructor repeats it until EOF.
Reads can suspend through the source's ordinary scheduler-aware operations.
Concurrent writes to one hash object would interleave their bytes; use separate
objects for independent inputs.

For one input, `SHA256.digest(text)` hashes the UTF-8 bytes and
`SHA256.digest(bytes, count)` hashes the first `count` bytes of a `Buffer[u8]`.
Pass the returned byte array to `Hex.encode` from `text.hex` for lowercase hex.

`SHA256.digest(path)` opens and hashes the whole file. `SHA256.digest(file)`
reads from offset zero and leaves the caller's file open. On Windows these
one-shot operations use the system SHA-256 provider.

`digest()` returns a fresh 32-byte `Array[u8]` in standard digest byte order.
`hex()` returns a fresh 64-character lowercase hexadecimal string. Neither
operation modifies the accumulated message, and previously returned results
remain unchanged when more bytes are written.

```text
hash = SHA256{};
hash.write_from("ab".bytes());
prefix = hash.hex();
hash.write_from("c".bytes());
complete = hash.hex();
```

The incremental writer uses eight state words, a 64-word message schedule,
the round constants, and a byte count. It processes complete blocks directly
from the source buffer, assembling each 32-bit word in big-endian order.
Digest extraction copies the state for padding. Inputs must be shorter than
2^64 bits as required by SHA-256.

For build caches, hash every input that affects the result, including compiler
options and relevant tool versions. Concatenating fields without lengths or
separators loses their boundaries: `"ab"` followed by `"c"` hashes identically to
`"a"` followed by `"bc"`. SHA-256 supplies a content digest, not a cache-key format
or an authenticity check for untrusted artifacts.
