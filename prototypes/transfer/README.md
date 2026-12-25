# Transfer Prototype

> **Experiment notes.** The implemented transfer protocol is documented under [bulk transfer](../../lib/io/README.md#bulk-transfer). This directory preserves the design sketch.

Source for design review, not an integrated or compiled library. These files
sketch changes to the existing Iterator, Writer, Indexed, List, Array, File,
FileReader, FileWriter, Mapper, Chainer, and BufferedWriter. They do not introduce a second
set of interfaces for existing stdlib objects to adapt to. The examples assume
existing range, string, and collection iterators have the augmented Iterator
interface. Unrelated existing methods and region declarations are omitted.

Start with `core.ptalk`, then `examples.ptalk`.

| File | Contents |
| --- | --- |
| `core.ptalk` | Iterator/Writer transfer protocol and element fallback |
| `buffers.ptalk` | Generic BufferIterator and fixed-capacity staging BufferWriter |
| `indexed.ptalk` | Shared indexed iteration, range transfer, and positioned writing |
| `list.ptalk` | Shared extension operations and the append-oriented ListWriter |
| `array.ptalk` | Array storage, growth, contiguous transfer, and block extension |
| `adapters.ptalk` | Limiter, Chainer, Mapper, CountingWriter, and generic BufferedWriter |
| `files.ptalk` | File ownership, reader/writer positions, cached input, file-copy selection |
| `native.linux.ptalk` | Blocking Linux calls, including the actual two-handle copy operation |
| `examples.ptalk` | Array transfers, i32 buffering, computed values, and file copying |

## Calls

Writer.write_from drives a transfer by repeatedly calling Iterator.transfer_to.
An iterator adapter can forward that call, adjusting its limit. The exposed
iterator calls Writer.receive, whose overloads select the operation using both
types. The default receiver calls Iterator.copy_to: the element fallback, or a
specialized fallback supplied by that iterator. It does not offer the same pair
again.

Writer also accepts a buffer range through transfer(buffer, start, count).
Its default loops over scalar write; implementations can override the block
operation. Scalar write remains abstract. There is no separate BulkWriter or
ChunkWriter in this sketch, and no mutually recursive scalar/bulk defaults.

CountingWriter.receive forwards the iterator without changing its identity. If
the destination is FileWriter and the iterator is FileReader, the file-copy
overload runs. The counter need not know about files. Mapper offers itself, so
the destination uses iteration and invokes the transformation.

BulkIterator is the one additional iterator capability: it identifies iterators
that can supply blocks. BufferIterator and FileReader have this capability;
Mapper does not. BufferedWriter can delegate a large bulk transfer after flushing,
but keeps a computed iterator on its buffered element path. Otherwise it could
accidentally turn mapping a file into one native write per computed byte.

## Buffers and Files

BufferIterator[T] holds a cursor and bounds over an existing Buffer[T]. It can
give any Writer[T] a contiguous range through its copy_to override. BufferWriter[T] copies it using
typed indexed accesses, without next() or write() calls for individual elements.
BufferedWriter[T] uses BufferWriter[T] for its storage and forwards large blocks.
Only file operations specialize these interfaces to i8. The first example uses
i32 throughout.

BufferWriter.iterator has a specific purpose: exposing the populated prefix for
BufferedWriter.flush. The writer is kept as a bounded staging object; owning
storage does not require making it implement a collection interface.

Indexed.iterator returns the shared IndexedIterator. Each transfer delegates to
the indexed collection. The default reads elements by index; Array overrides it
to offer a BufferIterator over the requested portion of its current storage.
IndexedIterator itself makes no assumption about contiguous storage.

List.writer returns the shared ListWriter. Scalar writing calls append(value);
block transfer calls extend(buffer, start, count). List supplies an append-based
fallback and Array overrides it to grow once and copy the block. The extend
overloads all return Self; the writer reports the number transferred separately.
Array needs neither its own iterator class nor its own writer class.

The array-to-array call path is:

```text
Writer.write_from
  IndexedIterator.transfer_to
    Array.transfer_to
      BufferIterator.transfer_to
        Writer.receive
          BufferIterator.copy_to
            ListWriter.transfer
              Array.extend(buffer, start, count)
```

Writer's iterable overload makes `result.writer() << values` use that path.
Array.extend(Collection) additionally reserves the known space and captures the
count before writing, so self-extension does not chase the growing array's end.
The iterator sees array mutations between steps; mutation during an offered
buffer transfer remains outside the sketch's borrowing contract.

IndexedStore.writer(position) provides overwriting through IndexedWriter.
List.writer() provides appending. Array inherits both operations, distinguished
by whether a position is supplied.

File owns the native handle. FileReader and FileWriter each own their position.
The target-specific backend supplies native operations; no FileDevice or
public OS-specific file subclass is involved.

FileReader exposes unread cached data as a BufferIterator before offering itself
for native copying. BufferedWriter preserves pending output before delegating.
Successful short copies advance both positions. An unsupported native copy
returns nil without progress, selecting read/write fallback. Ordinary IO errors
are raised instead.

Only FileWriter implements scalar write using a one-element buffer: the native
call requires an address. BufferWriter, ListWriter, and the other writers write
scalar elements directly.

## Boundaries

This remains an uncompiled source sketch. Allocation avoidance is not a goal.
Generic copies are written as typed loops; no generated-code claims are made.
Region contracts have not been worked through.

The native implementation is a blocking Linux example supporting r/w modes.
Scheduler integration, other OS implementations, append mode, and overlapping
file copies are outside the sketch. File-copy examples require distinct files.

Iterator and Writer expose no raw storage getters. Writer.transfer accepts
a buffer range, and File.copy_from is the internal two-handle handoff. These
low-level operations are an API boundary, not language-enforced isolation from
callers deliberately using them.

There is no transactional failure guarantee. An exception within a fallback can
consume input or write a prefix before returning a count; resuming that failed
pipeline is not specified. Interrupted buffer flushes are not retried. Unsupported
native routes are not cached and may be tried again on a later transfer step.

BufferWriter has fixed capacity and raises when full. Its iterators borrow its
storage; that storage must remain valid and unchanged during reading. Overlapping
buffer copies and concurrent mutation are outside this sketch.
