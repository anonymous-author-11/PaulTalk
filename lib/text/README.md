# Text

## Searching and formatting

`index_of_any(delimiters)` returns the byte offset of the first character
in the delimiter text, or nil when none occurs. `equals_ignore_ascii_case`
folds ASCII letters only. `ASCII.lower` and `ASCII.upper` apply that convention
to a single byte.

For finite `f64` data, use `decimal(value)` or `TextWriter.number(value)`
from `text.output`. These use 17 significant digits in the standard C numeric
locale so parsing the result recovers the original value, including negative
zero. The spelling may use an exponent or additional trailing digits.
Interpolation retains its usual display precision.

## Text and views

Import `string` for `Text`, `TextView` and `String`. `std` also exports them.

`Text` is finite UTF-8 text, iterable as `Character` values. `String` owns
growable storage; `TextView` refers to a range of existing text. Searches return
byte offsets, and `slice_bytes` checks that both endpoints are character
boundaries. `slice_bytes_from(start)` runs from that byte offset to the end.
Splitting, lines, words, and trimming return views rather than copies.

Implementations provide `byte_at(index)` for an in-bounds byte offset as well as
their byte collection. Creating a slice checks only its endpoints. String-backed
subviews and nested generic slices compose their offsets instead of rescanning
prefixes or building chains of nested slices.

`text.codepoints()` exposes the Unicode scalar values as `i32` elements.
`split_once` and `rsplit_once` return a pair of text views at the first
or last separator, or nil when there is no match.

`String` maintains both its byte length and character count. Append a character
with `append`, a codepoint with `append_codepoint`, or text with `extend`.
`write_codepoints` consumes a codepoint iterator. `write_bytes` consumes a complete
UTF-8 byte sequence and raises on malformed or truncated input; it publishes the
appended text only when that operation succeeds. Do not mutate a String through
another reference while an append is in progress.

The `bytes()` view is read-only. A `ValidStringBytes` range carries its UTF-8
boundaries and, when available, its character count, so appending that range can
copy bytes without decoding them again. Arbitrary byte input passes through the
UTF-8 decoder and encoder. Use a byte collection for data that is not text.

`String` implements `Sink[u8]`: `drain` consumes one complete UTF-8 input stream.
For example, pass String objects directly as the stdout and stderr destinations
of `Command.run`. Writers also implement `Sink`, but a sink need not support
individual byte writes.

`import text.output;` provides `TextWriter{destination}` for a byte writer or a
String. It writes text and characters, formats integers with `number`, and joins
formatted values with `separated`. UTF-8 encoding stays in `unicode`; generic
buffer and counting adapters live in `iteration.buffer_writer` and
`iteration.counting_writer`.

## Numeric Parsing

`Text` supports checked conversion of strings and views:

```text
import string;

count = "42" into i32;
mask = "ff".to_int[u8](16);
maybe = "123".parse_int[i64]();
ratio = "1.25e-3" into f64;
small = "1.25" into f32;
```

`parse_int[T]`, `parse_f32`, and `parse_f64` return nil for invalid or
out-of-range input. `to_int[T]`, `to_f32`, and `to_f64` raise through `err`.
`into` chooses the checked conversion using its destination type.

Integer parsing defaults to radix 10; an explicit radix must be between 2
and 36. Digits above 9 use case-insensitive ASCII letters. A leading plus
is accepted. A leading minus is accepted only for signed types, including
their minimum value. No whitespace, separators, or radix prefixes are
implicitly consumed. Every byte must belong to the number.

All primitive integers conform to `Integer`. Its class methods `width()`
and `is_signed()` describe the representation. `from_bits(u128)` converts
the low bits to that representation, just as an explicit integer cast
does; it does not check range. The shared parser checks range first.
Integer widening remains a value conversion, not subtype conformance.
The parser supports widths from 1 through 128. An abstract integer type
cannot be used as its destination: the type must implement the required
class methods.

Floating-point parsing accepts decimal digits, an optional decimal point,
an optional leading sign, and an optional `e`/`E` exponent with its own
sign. It requires at least one significand digit and, when present, at
least one exponent digit. Whitespace, hexadecimal floats, NaN, infinity,
embedded NULs, and trailing characters are rejected.

The native conversion uses an explicit C locale, independent of the
application's locale. `f32` is converted directly by `strtof`, so it is
not rounded through `f64`. Finite subnormals and signed zero are accepted;
overflow to infinity and nonzero input that underflows to zero are
rejected. Parsing uses `c_string()` and `byte_length()` to obtain terminated
storage and its full length, so embedded NULs do not truncate the input.
The integer parser reads this buffer directly. `Text.byte_length()` defaults
to `bytes().size()`; String and StringView provide direct length access.
## Source Locations

`import text.source;` provides `Source`, `Location`, and `SourceError`.
`Source{name, text}` associates a name with UTF-8 source text without copying it.
`Source{text}` uses `<input>` as its name. Do not mutate that text while using the
source or its locations. The line index is built only when a location needs it.

`source.location(start, end)` describes a half-open byte range; the one-argument
overload describes a point, including EOF. Locations expose their source, byte
range, and one-based line and column. Columns count Unicode codepoints. CRLF is
one line break; the other line endings supported by `String.lines()` work too.
A trailing line break creates an empty final line for EOF diagnostics.

`source.error(start, end, message)` creates a `SourceError`; its point overload
accepts an offset and message. Errors retain their structured range and source.
`detail()` returns the raw wording, and `message()` renders the location:

```text
demo.ptalk:1:9: Expected an expression.
1 | value = ;
            ^
```

`Location.write(output, detail)` and `Location.message(detail)` use the same
renderer. Tabs advance to four-column stops, and control characters are displayed
as `?`. Ranges crossing a line show the first line and an ellipsis. Rendering
currently assumes one display cell per other codepoint; terminal widths for
wide and combining characters are not modelled.

