# Explicit compaction

See [what the statement does](#what-the-statement-does) for syntax and
safety conditions, [compact.ptalk](../test_modules/cases/regions/compact.ptalk)
for runnable cases and [profiling regions](../compiler/README.md#profiling-regions)
for help choosing a placement. The implementation is split between
[the compiler](../compiler/routines/compaction.ptalk) and
[the runtime](../data_files/compaction.ll).

## Plan and decisions, December 18

The workload is a compiler worker that keeps the same parser and declaration
cache across many input files. Processing the next file can allocate into that
long-lived storage even when much of the previous file's data is dead.

1. Establish a baseline from process launch through linking, including import
   discovery. Save the installed compiler, its grammar and the worker sources.
2. Add `compact name;` to statement parsing. Check the actual allocation and
   the other references to it during the existing lifetime pass.
3. Emit field descriptions with each class, using its physical layout. Implement
   the copy and reclamation in the runtime. Test sharing, cycles, scalar data,
   buffers, dynamic types, cleanup and rejection of unsafe uses.
4. Use the statement at a file boundary in the worker. Check a native bootstrap,
   the existing suites and the complete build's peak memory and elapsed time.
5. Profile the integrated compiler. Measure further speed changes on whole builds.

### Choices that would ordinarily go to Paul

- `compact` is contextual. Existing calls to a function named `compact` and
  assignments to a variable of that name are valid.
- One statement selects one local allocation region. The compiler must be
  able to identify its creator and the references to update. Coalescing
  unrelated lifetimes into that region would give a different cost and can
  invalidate the safety argument. A borrowed argument cannot be the target.
- The program decides when to compact. An explicit statement requests a pass
  even in a small region. GC and bump builds keep their usual allocation
  policy. They must still typecheck the statement.
- Preserve object identity, mutation through aliases, and the region handle.
  A reference to the same object in a saved cleanup record counts as a live
  reference. Raw addresses are valid only until the next relocation of their
  allocation. Native code must finish using those addresses before that point.
- Reject escapes the compiler can identify. Treat hidden references such as
  suspended stacks conservatively. If runtime information is insufficient,
  preserve the old storage. Integer bit patterns are never evidence of a pointer.
- Keep distinct regions distinct, including regions with reciprocal `holds`
  relationships. Sharing lifetime requirements alone does not establish that
  all incoming pointers can be updated.

The prototype's 100 MB threshold was a measurement setting. A program can
choose a checkpoint using information it already has, such as how many files
it has processed. The compiler worker's frequency will be measured.

## What the statement does

```paultalk
items = Array[Item]{};
for page in pages {
    read_page(page, items);
    compact items;
}
```

The compiler assigns the selected local allocation its own region at the
statement that created it. At each `compact items;` it supplies the runtime
with the addresses of local slots that can refer into that region. For
`taking`, the saved receiver for `release()` is another such slot. The
runtime copies the allocations reachable from these slots and updates the
slots. An object reachable by two paths gets one copy. Cycles within the
region work the same way. References to allocations elsewhere keep their
original addresses.

For example, the allocation of `item` below can use the storage of `items`
because the append retains it. The compiler follows the chosen storage even
though the two allocations occur in different statements.

```paultalk
items = [] of Node;
item = Node{34};
items.append(item);
compact items;
item.advance(1);
IO.print(items.[0].value());  // 35
```

Both local variables have to be updated. Reading `item` later also keeps the
storage alive, even when the last use of `items` was the compaction itself.
If a separate object holds `item` in a field that cannot be updated, the
compiler rejects the compaction.

This operation relies on the same truthful region contracts as ordinary
reclamation. Only a local object or buffer with a known allocation site is
eligible. An argument, a result returned to the caller, and an object
stored in a separate container with no way to update its fields are examples
the compiler may have to reject. The compiler can keep extra local values
alive. A buffer is traced over its allocated extent. A reference remaining
in an unused slot keeps the corresponding object alive.

### Further decisions

- Compaction has no result. Its observable guarantee is preservation of
  values, aliases and cleanup. The runtime may keep all the old storage
  when a saved continuation holds it, or when any live value lacks enough
  type information to copy safely. An unsuccessful pass makes its previous
  storage usable again, including by a later compaction.
- A typed buffer may be a view into another buffer. The runtime checks exact
  allocation starts. An interior address in a live buffer slot prevents the
  move. The compiler cannot update an address encoded as an integer or
  retained privately by external code. Keep the original typed reference,
  and obtain the address again after compaction. Native operations using an
  address must have completed before the statement.
- The region handle and its lifetime records stay in place. The runtime
  suspends copying when another computation has retained the region. A
  suspended stack may contain addresses in registers as well as in memory.
- Class metadata includes a description of physical fields after their type
  and region slots. A dynamic receiver supplies its own class description,
  and a generic object supplies its type arguments. This changes the metadata
  emitted by both compilers. Rebuild class definitions before linking against
  the new runtime. The compiler cache keys distinguish the two layouts.
- The Python bootstrap compiler uses its own existing lifetime graph. It
  rejects incoming references that it cannot distinguish from a separate
  object retaining the target. Its test for that case can be more
  conservative than the PaulTalk compiler's.
- A loop can keep an implicit cursor. A compaction that could invalidate
  that cursor inside the loop is rejected. After the loop the cursor itself
  imposes no such restriction. Other retained references still count.

## Compiler use

Each [worker](../compiler/project/worker.ptalk) retains its parser, declaration cache, diagnostics and remaining
files together. It compacts between batches of approximately 64 KiB of source
work. A file stays together and a worker skips the copy on its last batch.
The scheduler already estimates work for a partial file from the span of the
selected bodies. This is a choice by the compiler as a PaulTalk program.
Changing the batch size requires no runtime or language change.

For `ptalk batch`, [the driver](../compiler/project/build.ptalk) also
compacts the batch between [groups of 16 programs](../compiler/project/batch.ptalk).
That count applies to separate entry points, while the source-size limit
above applies to work assigned to a compiler worker.

The driver still handles a small single batch directly. A large build with
one worker uses the same worker loop as a parallel build, so the storage
containing the import plan stays separate from the storage being compacted.

For one debug compiler worker processing 62 jobs, the old ten-file interval
peaked at 613 MB with the new traversal. Source work intervals of 64, 96
and 148 KiB peaked at 471, 524 and 599 MB respectively. Disabling compaction
in that worker reached 675 MB. All 62 bitcodes matched. Those measurements
used a saved job list and time only the worker. They informed the choice of
interval. The whole-build benchmark starts at process launch.
