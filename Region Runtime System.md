# Region Runtime System

A region owns storage for allocations that can be reclaimed together. For
example, an array may keep its elements after the function that appended
them returns. The compiler must choose storage that survives that return.
It can still reclaim unrelated temporaries inside the function.

## From a contract to an allocation

* A relationship such as `ret == self` places the result and receiver in
  the same region. `self holds item` allows the receiver to retain a reference
  to the item. The item must remain valid while the receiver can use it.
* [Contract checking](compiler/routines/contracts/analysis.ptalk) and
  [placement](compiler/routines/storage) use the declared relationships at a
  call. The caller can make that decision without seeing an override's body.
  See [String.extend](lib/string.ptalk) and [Writer.write_from](lib/iteration/iteration.ptalk)
  for examples of returning a receiver and retaining input.
* The [call machinery](compiler/frames) supplies allocation destinations
  that the callee cannot derive from its inputs. A destination can name a
  region that already exists or a cell that will acquire one on demand.
  `MaterializeRegion` in [region_runtime.ll](data_files/region_runtime.ll)
  handles the latter. Passing a destination need not allocate a region.

## Ordinary regions

The following sizes describe the 64-bit region backend. They are implementation
details. The other allocator choices are `--backend bump` and `--backend gc`.

1. **Create.** `AcquireRegion` takes a slot from the free list or calls
   `FreshRegion`. Slots have stable addresses and come in slabs of 256.
   Each 256-byte slot has a 96-byte header and 160 bytes of initial storage.
   The low eight bits of the region ID select a slot inside a slab. The
   remaining bits select the slab. ID zero is reserved.
2. **Allocate.** `AllocateFromRegion` advances a cursor by the size rounded
   up to a multiple of 16. When the request won't fit, `GrowRegion` adds an
   overflow block. Ordinary block sizes double from 4 KiB to 1 MiB. Larger
   requests can get their own contiguous block. Existing objects stay put.
3. **Release.** `ReleaseRegion` processes cleanup records, resets the region
   and returns its slot to the free list. The allocator can keep one 4 KiB
   overflow block for reuse. Acquisition and release advance the generation.
   Records that outlive a call can check the generation before reusing a handle.

## Suspended calls and compaction

A suspended call can still use local allocations and its arguments. The
[borrowing runtime](data_files/borrow_runtime.ll) registers the regions
that must survive. `TryRemoveRegion` can mark a removal as pending until
the last hold is released. See [coroutines and handlers](Coroutine%20Design/README.md).

A program can request [compaction](Design%20Docs/Compaction.md) at an
explicit `compact name;` statement. For such a region, movable objects live
in separate segments. Cleanup and borrowing records stay at stable
addresses. The [copier](data_files/compaction.ll) follows live references
from the slots identified by the compiler. It can leave storage in place
when it cannot update all references safely.

To find where storage accumulates, see [profiling regions](compiler/README.md#profiling-regions).

## Original proposal

The following notes describe the earlier virtual-memory design. The current
allocator uses the slabs and overflow blocks described above.

<details>
<summary>Proposed primitives and pseudocode</summary>


Each region will be a VirtualAlloc / mmapped hunk of memory, paged in as it is touched.
	- Commit the first page, only reserve the rest
	- Register a vectored exception handler to commit pages upon fault

To avoid the overhead of a system call upon region creation, we will maintain a free list of regions.
	- When we do multithreading, this can be a thread-local free list

Each region should have a header storing info such as:
	- Current_ptr location (ptr)
	- Generation number (i64)
	- Protection count (i32)
	- Region id (i32)

Primitives:

CreateRegion() -> Ptr[Region]

- If region available from free list:
	- Pop region from free list
	- Increment its generation number
	- Return the region
- If none left in free list:
	- Do syscall to get new slab of memory (big, gigabytes probably)
	- Increment a global counter (atomically if you like) to generate a new region_id
	- Generation number, protection are already zeroed
	- Set current_ptr to start of region + 32 bytes (after 24-bytes header, 16 byte aligned)
	- Store region ptr in RegionsArray[region_id]
		- Does not need to be synchronized
	- Return the region

CreateRegion(old_reg : Ptr[Region], gen_number : i64) -> Ptr[Region]

- If given an old region to revive, it checks if the generation number is as expected
- If yes, return this region instead of popping from the free list
- If no:
	- the region had been freed and re-allocated already
	- call CreateRegion() and return it

RemoveRegion(region: Ptr[Region])

- Check the protection count
	- If nonzero: return immediately
	- If zero: continue
- VirtualFree with MEM_DECOMMIT or madvise with MADV_DONTNEED
	- Will logically memset to zero (without physically doing the work)
	- Returns physical memory pages to the OS
- Set the region current_ptr back to the start
- Increment the generation counter
- Push the region to the free list

AllocateFromRegion(region : Ptr[Region], size : i64) -> Ptr

- Bump allocator
	- Increment the region current_ptr by size
	- Pad to align to 16 bytes
	- Return the old current_ptr as the result
- Make clear to LLVM that this is a general-purpose allocator
	- noalias align 16 ptr @AllocateFromRegion(ptr, i64) ... allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc" ...
	- This should enable heap-to-stack optimizations

ProtectRegion(region : Ptr[Region])

- Increment the region header's protection count

UnprotectRegion(region : Ptr[Region])

- Decrement the region header's protection count
- NOT a reference count (does not push to the free list when hits zero)

RegionOf(FatPtr : Ptr[FatPtr]) -> Ptr[Region]

- Obtain the region in which the object is allocated
- Retrieve the region ID (i32) from the FatPtr
- FatPtr layout: { vptr, data_ptr, empty_i64, vtble_offset_i32, region_id_i32 } (4 words)
- Call GetRegion(region_id), return the result

GetRegion(region_id : i32) -> Ptr[Region]

- Maintain a flat array of region ptrs where the region_id is the index (RegionsArray)
- Have a global counter which generates new region id's
- This array shouldn't grow unboundedly, because of the free-list reuse
	- After a certain point in the program, all created regions should be coming off the free-list
- Only when a brand-new slab is allocated from the OS do we append to the array
	- Worst-case memory overhead if every region is only 4096 bytes:
		- 1 ptr per region: 1/64th of high-water-mark memory usage
- Have this array itself be VirtualAlloc'd / mmapped, paged in on demand; never freed

</details>
