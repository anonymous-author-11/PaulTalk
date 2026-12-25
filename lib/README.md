# PaulTalk standard library

Start with `import std;` for the [examples in the introduction](../intro.ptalk).
[std.ptalk](std.ptalk) lists exactly what that brings in. For example, it imports
`io`, `array`, `file_system` and `swiss`, and supplies the `DefaultMap` and
`DefaultSet` aliases used by literals. [core.ptalk](core.ptalk) is a smaller
starting point. You can also [select names or qualify a module](../compiler/README.md#imports).

## Collections

* [Iterable and Iterator](iteration/iteration.ptalk) supply `iterator()` and
  `next()` respectively. Nil marks the end of iteration. Keep nil out of
  the elements. An iterable can be infinite.
* A [Collection](iteration/collection.ptalk) has a finite `size()` of type
  `i32`. A [Sequence](iteration/sequence.ptalk) has a meaningful order.
  Sequence equality compares corresponding elements. The element type
  determines whether equality and hashing are available.
* [Indexed](indexed.ptalk) adds integer indexing. `values.[0]` reads the first
  element and `values.[-1]` the last. `slice(start, end)` excludes `end`.
  A slice refers to its source. Its bounds must be valid whenever you use
  it. `slice_from(start)` takes the rest. `IndexedStore` supports writes.
* [List](list.ptalk) supports `append` and `extend`. [Array](array.ptalk)
  provides both indexed writes and a growable list. `Array[i32]{10}`
  reserves room for ten elements. `Array[i32].filled(10, 0)` creates ten
  elements. [CircleQueue](circle_queue.ptalk) also supports `dequeue()`.
* [Range](indexed.ptalk) supports `0..n`, `0...n` and steps. `(5...1).step(-2)`
  visits 5, 3, 1. The default step is 1. A zero step raises an error.
* [SwissMap and SwissSet](swiss/index.ptalk) store keys by hash and equality.
  Keep both stable while a key is in use. [MultiMap](swiss/multimap.ptalk)
  stores several values per key. Use `add(key, value)` and `values(key)`.

## By task

| Task | Module or guide |
| --- | --- |
| Read or build UTF-8 text, work with views, parse numbers | [string](text/README.md), [text.output](text/output.ptalk) |
| Read records, transfer bytes, buffer output, run processes | [io](io/README.md) |
| Read and write integers in a given byte order | [endian](endian.ptalk) |
| Read program arguments | [options and program_args](options.md) |
| Work with paths, temporary files, trees and metadata | [path and file_system](file_system/README.md) |
| Measure elapsed time or set a deadline | [time](time/index.ptalk) |
| Schedule work and wait for IO | [queue_scheduler](queue_scheduler.ptalk), [io.loop](io/loop.ptalk), [coroutines](../Coroutine%20Design/README.md) |
| Connect to a host or serve requests | [net](net/README.md), [http](http/README.md), [Relay example](../examples/relay/README.md) |
| Hash text or file contents | [digest.sha256](digest/README.md) |
| Generate a parser | [lr](lr/README.md) |
| Test a program | [testing](testing/README.md) |

Scope files, directory listings and other [resources](resource.ptalk) with
`taking`. A single `taking` can bind several resources. Their `release()`
methods run in reverse order when leaving the scope, including on an error.

For library contributors, see the [standard library design rules](../Standard%20Library%20Design%20Rules.txt)
and [suggestions](../Design%20Docs/StdLib%20Suggestions.md).
