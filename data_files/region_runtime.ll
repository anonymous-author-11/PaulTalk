source_filename = "region_runtime.ll"

; A region handle encodes an index into a table of stable 256-byte slots.
; Each slot contains a 96-byte header and 160 bytes of initial storage.
; Acquisition and release both advance the generation. A retained reference
; therefore identifies a particular lifetime by its handle and generation.

; Header indices used by allocation, cleanup and the region audit:
; 0 cursor or free-list link, 1 generation, 2 movable flag, 3 ID, 4 limit,
; 5 cleanup bucket, 6 previous, 7 next, 8 owned buckets,
; 9 hold count and pending removal bit, 10 coroutine storage, 11 visit epoch, 12 overflow.
%RegionHeader = type { ptr, i64, i32, i32, ptr, ptr, ptr, ptr, ptr, i64, ptr, i64, ptr }
; Previous block, cursor before this block, total bytes, available stack images.
%RegionBlock = type { ptr, ptr, i64, ptr }
; A compactable region keeps its cleanup and borrow records in the usual
; nonmoving storage. Its first 24 bytes describe the movable blocks.
%Space = type { ptr, ptr, ptr }
%Segment = type { ptr, ptr, i64 }

%FatPtr = type { ptr, ptr, i64, i32, i32 }

@spare_block = internal global ptr null

; Head of the singly-linked free list of regions.
; The 'current_ptr' field of a freed region is repurposed to be the 'next' pointer.
@g_region_free_list_head = global ptr null, align 8

; The high 24 bits of an ID select a slab, the low eight a 256-byte slot.
; Slabs and directory entries keep their addresses when the table grows.
@region_slabs = internal global ptr null, align 8

; The next available region_id. This also serves as the count of total regions ever allocated.
; Region id 0 is the always-dead pseudo-region.
@g_next_region_id = global i32 1, align 4

declare noalias ptr @map_pages(i64)
declare noalias ptr @virtual_reserve(i64)
declare void @virtual_commit(ptr, i64)
declare noalias ptr @calloc(i64, i64)
declare void @free(ptr)
declare void @abort() noreturn nounwind

declare ptr @OutputRegionSlot(i32) alwaysinline mustprogress nofree nosync nounwind willreturn memory(read)

declare void @llvm.memcpy.p0.p0.i64(ptr nocapture writeonly, ptr nocapture readonly, i64, i1 immarg)
declare void @llvm.memset.p0.i64(ptr nocapture writeonly, i8, i64, i1 immarg) nocallback nofree nounwind willreturn memory(argmem: write)
declare i64 @llvm.umin.i64(i64, i64)
declare ptr @llvm.ptrmask.p0.i64(ptr, i64)
declare i64 @llvm.umax.i64(i64, i64)
declare ptr @BorrowBucket(ptr)
declare void @BorrowClose(ptr)
declare void @BorrowAbort(ptr)
declare ptr @RegionBoundaryParent(ptr)

; Region handles and slot lifetimes

; Must be called once at program startup.
define void @runtime_init() {
  ; Reserve 2^24 pointers. Commit one 64 KiB directory page at a time.
  %table = call ptr @virtual_reserve(i64 134217728)
  %null = icmp eq ptr %table, null
  %invalid = icmp eq ptr %table, inttoptr (i64 -1 to ptr)
  %failed = or i1 %null, %invalid
  br i1 %failed, label %abort, label %start
abort:
  call void @abort()
  unreachable
start:
  store ptr %table, ptr @region_slabs, align 8
  call void @add_slab(i32 0)
  ret void
}

define internal void @add_slab(i32 %index) {
  %table = load ptr, ptr @region_slabs
  %slot = getelementptr ptr, ptr %table, i32 %index
  %offset = and i32 %index, 8191
  %first = icmp eq i32 %offset, 0
  br i1 %first, label %commit, label %map
commit:
  call void @virtual_commit(ptr %slot, i64 65536)
  br label %map
map:
  %slab = call ptr @RegionPages(i64 65536)
  store ptr %slab, ptr %slot
  ret void
}

define i32 @RegionId(ptr %handle) alwaysinline speculatable willreturn mustprogress nofree nounwind memory(none) {
  %addrspace_handle = addrspacecast ptr %handle to ptr addrspace(271)
  %id = ptrtoint ptr addrspace(271) %addrspace_handle to i32
  ret i32 %id
}

define ptr @GetRegion(i32 %id) alwaysinline speculatable willreturn mustprogress nofree nounwind memory(none) {
  %addrspace_handle = inttoptr i32 %id to ptr addrspace(271)
  %handle = addrspacecast ptr addrspace(271) %addrspace_handle to ptr
  ret ptr %handle
}

; The directory page for a new ID becomes readable at the first allocation.
define hidden ptr @RegionHeaderFromHandle(ptr %handle) alwaysinline willreturn mustprogress nofree nounwind memory(none, inaccessiblemem: read) {
  %id = call i32 @RegionId(ptr %handle)
  %index = lshr i32 %id, 8
  %offset = and i32 %id, 255
  %table = load ptr, ptr @region_slabs, !invariant.load !1
  %slot = getelementptr ptr, ptr %table, i32 %index
  %slab = load ptr, ptr %slot, !invariant.load !1, !tbaa !3
  %header = getelementptr [256 x i8], ptr %slab, i32 %offset
  %pseudo = icmp eq i32 %id, 0
  %region = select i1 %pseudo, ptr null, ptr %header
  ret ptr %region
}

define i64 @RegionGeneration(ptr %handle) alwaysinline willreturn mustprogress nofree nounwind memory(none, inaccessiblemem: read) {
entry:
  %is_pseudo = icmp eq ptr %handle, null
  br i1 %is_pseudo, label %exit, label %load_generation

load_generation:
  %region = call ptr @RegionHeaderFromHandle(ptr %handle)
  %generation_ptr = getelementptr inbounds %RegionHeader, ptr %region, i32 0, i32 1
  %generation = load i64, ptr %generation_ptr, align 8, !tbaa !3
  br label %exit

exit:
  %result = phi i64 [ 0, %entry ], [ %generation, %load_generation ]
  ret i64 %result
}

define ptr @RegionOf(ptr %fat_ptr) alwaysinline speculatable {
  %region_id_gep = getelementptr inbounds %FatPtr, ptr %fat_ptr, i32 0, i32 4
  %region_id = load i32, ptr %region_id_gep, align 4
  %handle = call ptr @GetRegion(i32 %region_id)
  ret ptr %handle
}

define internal void @advance_generation(ptr %header) alwaysinline {
  %slot = getelementptr inbounds %RegionHeader, ptr %header, i32 0, i32 1
  %generation = load i64, ptr %slot, align 8
  %next = add i64 %generation, 1
  store i64 %next, ptr %slot, align 8
  ret void
}

define noalias nonnull ptr @CreateRegion() alwaysinline willreturn mustprogress nofree nounwind memory(none, argmem: none, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  %handle = call noalias nonnull ptr @CreateRegionInternal() willreturn mustprogress nofree nounwind memory(inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region", !tbaa !3
  ret ptr %handle
}

define noalias nonnull ptr @CreateRegionInternal() noinline willreturn mustprogress nofree nounwind memory(inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  %handle = call noalias nonnull ptr @AcquireRegion()
  ret ptr %handle
}

define internal noalias nonnull ptr @AcquireRegion() alwaysinline willreturn mustprogress nofree nounwind memory(inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
entry:
  %header_out = alloca ptr, align 8
  %first = load ptr, ptr @g_region_free_list_head, align 8
  %empty = icmp eq ptr %first, null
  br i1 %empty, label %alloc_new, label %from_freelist

from_freelist:
  %next = load ptr, ptr %first, align 8
  store ptr %next, ptr @g_region_free_list_head, align 8

  call void @advance_generation(ptr %first)

  %data_start = getelementptr %RegionHeader, ptr %first, i64 1
  store ptr %data_start, ptr %first, align 8
  %id_slot = getelementptr inbounds %RegionHeader, ptr %first, i32 0, i32 3
  %id = load i32, ptr %id_slot, !invariant.load !1
  %reused = call ptr @GetRegion(i32 %id)
  store ptr %first, ptr %header_out, align 8
  br label %return

alloc_new:
  ; The free list is empty. Assign the next slot from the current slab.
  %new_handle = call noalias nonnull ptr @FreshRegion(ptr %header_out) willreturn mustprogress nofree nounwind memory(argmem: write, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region"
  br label %return

return:
  %handle = phi ptr [ %reused, %from_freelist ], [ %new_handle, %alloc_new ]
  %header = load ptr, ptr %header_out, align 8
  %references = getelementptr %RegionHeader, ptr %header, i32 0, i32 9
  store i64 0, ptr %references
  %records = getelementptr %RegionHeader, ptr %header, i32 0, i32 10
  store ptr null, ptr %records
  %stamp = getelementptr %RegionHeader, ptr %header, i32 0, i32 11
  store i64 0, ptr %stamp
  ret ptr %handle
}

define internal ptr @RegionPages(i64 %bytes) {
  %pages = call ptr @map_pages(i64 %bytes)
  %failed = icmp eq ptr %pages, null
  br i1 %failed, label %abort, label %done
abort:
  call void @abort()
  unreachable
done:
  ret ptr %pages
}

define noalias nonnull ptr @FreshRegion(ptr noalias nocapture writeonly %header_out) noinline willreturn mustprogress nofree nounwind memory(argmem: write, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
entry:
  %id = load i32, ptr @g_next_region_id, align 4
  %available = icmp ne i32 %id, -1
  br i1 %available, label %assign, label %exhausted
exhausted:
  call void @abort()
  unreachable
assign:
  %next_id = add i32 %id, 1
  store i32 %next_id, ptr @g_next_region_id, align 4
  %index = and i32 %id, 255
  %first = icmp eq i32 %index, 0
  br i1 %first, label %map, label %init
map:
  %page = lshr i32 %id, 8
  call void @add_slab(i32 %page)
  br label %init
init:
  %handle = call ptr @GetRegion(i32 %id)
  %head = call ptr @RegionHeaderFromHandle(ptr %handle)
  %id_slot = getelementptr %RegionHeader, ptr %head, i32 0, i32 3
  store i32 %id, ptr %id_slot
  %data = getelementptr %RegionHeader, ptr %head, i64 1
  store ptr %data, ptr %head
  %limit = getelementptr [256 x i8], ptr %head, i32 1
  %limit_slot = getelementptr %RegionHeader, ptr %head, i32 0, i32 4
  store ptr %limit, ptr %limit_slot
  store ptr %head, ptr %header_out
  ret ptr %handle
}

; A recycled slot requires a fresh handle if the saved generation has expired.
define ptr @CreateRegionWithRevive(ptr %old_handle, i64 %expected_gen) {
entry:
  %old_reg = call ptr @RegionHeaderFromHandle(ptr %old_handle)
  %gen_gep = getelementptr inbounds %RegionHeader, ptr %old_reg, i32 0, i32 1
  %current_gen = load i64, ptr %gen_gep, align 8
  %is_gen_match = icmp eq i64 %current_gen, %expected_gen
  br i1 %is_gen_match, label %return, label %revive_fail

revive_fail:
  %new_reg = call noalias ptr @CreateRegion() willreturn mustprogress nofree nounwind memory(none, argmem: none, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region"
  br label %return

return:
  %retval = phi ptr [ %old_handle, %entry ], [ %new_reg, %revive_fail ]
  ret ptr %retval
}

define void @RemoveInternal(ptr allocptr %handle) noinline willreturn mustprogress nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("free") "alloc-family"="region" {
  call void @ReleaseRegion(ptr %handle)
  ret void
}

define internal void @ReleaseRegion(ptr allocptr %handle) alwaysinline willreturn mustprogress nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("free") "alloc-family"="region" {
entry:
  call void @ReapBuckets(ptr %handle)
  %region = call ptr @RegionHeaderFromHandle(ptr %handle)
  call void @ResetRegion(ptr %region)

  call void @advance_generation(ptr %region)

  ; Push to free list (repurposing current_ptr as 'next').
  %old_head = load ptr, ptr @g_region_free_list_head, align 8
  store ptr %old_head, ptr %region, align 8
  store ptr %region, ptr @g_region_free_list_head, align 8
  ret void
}

define void @RemoveRegionExact(ptr %handle) alwaysinline willreturn mustprogress nounwind memory(none, argmem: readwrite, inaccessiblemem: readwrite) {
  %is_pseudo = icmp eq ptr %handle, null
  br i1 %is_pseudo, label %exit, label %remove

remove:
  call void @RemoveInternal(ptr allocptr %handle) willreturn mustprogress nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("free") "alloc-family"="region", !tbaa !3
  br label %exit

exit:
  ret void
}

define void @RemoveRegionExactAtGeneration(ptr %handle, i64 %expected_generation) alwaysinline willreturn mustprogress nounwind memory(none, argmem: readwrite, inaccessiblemem: readwrite) {
  %generation = call i64 @RegionGeneration(ptr %handle)
  %same_generation = icmp eq i64 %generation, %expected_generation
  br i1 %same_generation, label %remove, label %exit

remove:
  call void @RemoveRegionExact(ptr %handle) willreturn mustprogress nounwind memory(none, argmem: readwrite, inaccessiblemem: readwrite)
  br label %exit

exit:
  ret void
}

; Allocation within a region

define void @EnableCompaction(ptr %handle) {
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %space = call ptr @AllocateFromRegion(ptr %header, i64 24)
  %start = getelementptr %RegionHeader, ptr %header, i64 1
  %fresh = icmp eq ptr %space, %start
  br i1 %fresh, label %enable, label %invalid
invalid:
  call void @abort()
  unreachable
enable:
  %flag = getelementptr %RegionHeader, ptr %header, i32 0, i32 2
  store i32 1, ptr %flag
  ret void
}

; A retained continuation can have pointers in saved machine registers.
; Only the compiler's own cleanup reference is accounted for by the roots.
define hidden ptr @MovableSpace(ptr %handle, i32 %local_holds) {
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %flag = getelementptr %RegionHeader, ptr %header, i32 0, i32 2
  %value = load i32, ptr %flag
  %enabled = icmp eq i32 %value, 1
  %holds = getelementptr %RegionHeader, ptr %header, i32 0, i32 9
  %count = load i64, ptr %holds
  %expected = zext i32 %local_holds to i64
  %alone = icmp eq i64 %count, %expected
  %ready = and i1 %enabled, %alone
  %space = getelementptr %RegionHeader, ptr %header, i64 1
  %result = select i1 %ready, ptr %space, ptr null
  ret ptr %result
}

define noalias ptr @Allocate(ptr nocapture nofree %handle, i64 %size) memory(none, argmem: readwrite, inaccessiblemem: readwrite) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc" {
  %region = call ptr @RegionHeaderFromHandle(ptr %handle)
  %flag = getelementptr %RegionHeader, ptr %region, i32 0, i32 2
  %value = load i32, ptr %flag
  %ordinary = icmp eq i32 %value, 0
  br i1 %ordinary, label %bump, label %move
move:
  %space = getelementptr %RegionHeader, ptr %region, i64 1
  %data = call ptr @AllocateMovable(ptr %space, i64 %size)
  ret ptr %data
bump:
  %allocation = call noalias ptr @AllocateFromRegion(ptr %region, i64 %size) memory(none, argmem: readwrite, inaccessiblemem: readwrite) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
  ; probe allocation %handle %allocation %size
  ret ptr %allocation
}

define noalias ptr @AllocateFromRegion(ptr nocapture nofree %region, i64 %size) memory(none, argmem: readwrite, inaccessiblemem: readwrite) alwaysinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc" {
entry:
  %current = load ptr, ptr %region
  %limit_slot = getelementptr %RegionHeader, ptr %region, i32 0, i32 4
  %limit = load ptr, ptr %limit_slot
  %start = ptrtoint ptr %current to i64
  %end = ptrtoint ptr %limit to i64
  %remaining = sub i64 %end, %start
  %fits = icmp ule i64 %size, %remaining
  br i1 %fits, label %bump, label %grow
bump:
  %padded = add i64 %size, 15
  %space = and i64 %padded, -16
  %next = getelementptr i8, ptr %current, i64 %space
  store ptr %next, ptr %region
  ret ptr %current
grow:
  %block = call ptr @GrowRegion(ptr %region, i64 %size)
  ret ptr %block
}

; Overflow blocks double from 4 KiB to 1 MiB. A larger single request gets its own
; contiguous block. Only a single 4 KiB block survives release for immediate reuse.
define internal ptr @GrowRegion(ptr %head, i64 %size) noinline {
entry:
  ; Leave room for the block header and page rounding within PTRDIFF_MAX.
  %too_large = icmp ugt i64 %size, 9223372036854771680
  br i1 %too_large, label %abort, label %choose
choose:
  %list = getelementptr %RegionHeader, ptr %head, i32 0, i32 12
  %old = load ptr, ptr %list
  %first = icmp eq ptr %old, null
  br i1 %first, label %capacity, label %double
double:
  %pool_slot = getelementptr %RegionBlock, ptr %old, i32 0, i32 3
  %pool = load ptr, ptr %pool_slot
  %old_size_slot = getelementptr %RegionBlock, ptr %old, i32 0, i32 2
  %old_size = load i64, ptr %old_size_slot
  %half = call i64 @llvm.umin.i64(i64 %old_size, i64 524288)
  %twice = shl i64 %half, 1
  br label %capacity
capacity:
  %images = phi ptr [ null, %choose ], [ %pool, %double ]
  %normal = phi i64 [ 4096, %choose ], [ %twice, %double ]
  %rounded = add i64 %size, 4127 ; header + round up to 4 KiB
  %minimum = and i64 %rounded, -4096
  %bytes = call i64 @llvm.umax.i64(i64 %normal, i64 %minimum)
  %small = icmp eq i64 %bytes, 4096
  br i1 %small, label %spare, label %allocate
spare:
  %cached = load ptr, ptr @spare_block
  %available = icmp ne ptr %cached, null
  br i1 %available, label %take, label %allocate
take:
  store ptr null, ptr @spare_block
  br label %attach
allocate:
  %fresh = call ptr @calloc(i64 1, i64 %bytes)
  %failed = icmp eq ptr %fresh, null
  br i1 %failed, label %abort, label %attach
abort:
  call void @abort()
  unreachable
attach:
  %block = phi ptr [ %cached, %take ], [ %fresh, %allocate ]
  ; probe growth %bytes
  %prior_cursor = load ptr, ptr %head
  store ptr %old, ptr %block
  %saved = getelementptr %RegionBlock, ptr %block, i32 0, i32 1
  store ptr %prior_cursor, ptr %saved
  %stored_size = getelementptr %RegionBlock, ptr %block, i32 0, i32 2
  store i64 %bytes, ptr %stored_size
  %destination = getelementptr %RegionBlock, ptr %block, i32 0, i32 3
  store ptr %images, ptr %destination
  store ptr %block, ptr %list
  %data = getelementptr %RegionBlock, ptr %block, i64 1
  %padded = add i64 %size, 15
  %space = and i64 %padded, -16
  %next = getelementptr i8, ptr %data, i64 %space
  store ptr %next, ptr %head
  %limit_slot = getelementptr %RegionHeader, ptr %head, i32 0, i32 4
  %limit = getelementptr i8, ptr %block, i64 %bytes
  store ptr %limit, ptr %limit_slot
  ret ptr %data
}

; A foreign call can return a pointer into a buffer. Mark exact allocation
; starts with one bit per 16 bytes after the segment's usable portion, so
; the copier never interprets bytes inside a buffer as a size word.
define hidden i1 @MovableStart(ptr %block, ptr %payload, i1 %mark) alwaysinline {
  %slot = getelementptr %Segment, ptr %block, i32 0, i32 2
  %bytes = load i64, ptr %slot
  %map = getelementptr i8, ptr %block, i64 %bytes
  %a = ptrtoint ptr %payload to i64
  %b = ptrtoint ptr %block to i64
  %index = sub i64 %a, %b
  %byte = lshr i64 %index, 7
  %entry = getelementptr i8, ptr %map, i64 %byte
  %bits = load i8, ptr %entry
  %low = trunc i64 %index to i8
  %bit = lshr i8 %low, 4
  %pos = and i8 %bit, 7
  %mask = shl i8 1, %pos
  br i1 %mark, label %set, label %check
set:
  %added = or i8 %bits, %mask
  store i8 %added, ptr %entry
  ret i1 true
check:
  %found = and i8 %bits, %mask
  %present = icmp ne i8 %found, 0
  %offset = and i8 %low, 15
  %aligned = icmp eq i8 %offset, 0
  %ok = and i1 %aligned, %present
  ret i1 %ok
}

define hidden i64 @MovableStride(i64 %size) alwaysinline memory(none) {
  %padded = add i64 %size, 23
  %stride = and i64 %padded, -16
  ret i64 %stride
}

; Each movable allocation has a size word immediately before the aligned
; payload. The low bit distinguishes a forwarding pointer during a move.
define hidden noalias ptr @AllocateMovable(ptr %space, i64 %size) {
entry:
  %cursor = getelementptr %Space, ptr %space, i32 0, i32 1
  %limit = getelementptr %Space, ptr %space, i32 0, i32 2
  %start = load ptr, ptr %cursor
  %end = load ptr, ptr %limit
  %a = ptrtoint ptr %start to i64
  %b = ptrtoint ptr %end to i64
  %room = sub i64 %b, %a
  %stride = call i64 @MovableStride(i64 %size)
  %fits = icmp ule i64 %stride, %room
  %valid = icmp ult i64 %size, 4611686018427387904
  br i1 %valid, label %choose, label %abort
choose:
  br i1 %fits, label %take, label %grow
grow:
  %head = load ptr, ptr %space
  %empty = icmp eq ptr %head, null
  br i1 %empty, label %allocate, label %save
save:
  %used = getelementptr %Segment, ptr %head, i32 0, i32 1
  store ptr %start, ptr %used
  %previous = getelementptr %Segment, ptr %head, i32 0, i32 2
  %prior = load i64, ptr %previous
  %twice = shl i64 %prior, 1
  %growth = call i64 @llvm.umin.i64(i64 %twice, i64 1048576)
  br label %allocate
allocate:
  %normal = phi i64 [ 4096, %grow ], [ %growth, %save ]
  %needed = add i64 %stride, 24
  %bytes = call i64 @llvm.umax.i64(i64 %normal, i64 %needed)
  %rounded = add i64 %bytes, 127
  %map = lshr i64 %rounded, 7
  %total = add i64 %bytes, %map
  %block = call ptr @calloc(i64 1, i64 %total)
  %failed = icmp eq ptr %block, null
  br i1 %failed, label %abort, label %link
abort:
  call void @abort()
  unreachable
link:
  store ptr %head, ptr %block
  %capacity = getelementptr %Segment, ptr %block, i32 0, i32 2
  store i64 %bytes, ptr %capacity
  store ptr %block, ptr %space
  %last = getelementptr i8, ptr %block, i64 %bytes
  store ptr %last, ptr %limit
  %first = getelementptr %Segment, ptr %block, i64 1
  br label %take
take:
  %header = phi ptr [ %start, %choose ], [ %first, %link ]
  %length = shl i64 %size, 1
  store i64 %length, ptr %header
  %next = getelementptr i8, ptr %header, i64 %stride
  store ptr %next, ptr %cursor
  %payload = getelementptr i64, ptr %header, i64 1
  %current = load ptr, ptr %space
  call i1 @MovableStart(ptr %current, ptr %payload, i1 true)
  ret ptr %payload
}

define hidden void @DropMovable(ptr %space) {
entry:
  %first = load ptr, ptr %space
  br label %loop
loop:
  %block = phi ptr [ %first, %entry ], [ %previous, %release ]
  %empty = icmp eq ptr %block, null
  br i1 %empty, label %exit, label %release
release:
  %previous = load ptr, ptr %block
  call void @free(ptr %block)
  br label %loop
exit:
  ret void
}

; Attempts to reallocate a memory block within a region.
define ptr @ReallocFromRegion(ptr %allocation, ptr nocapture nofree %region, i64 %old_size, i64 %new_size) mustprogress nounwind willreturn {
entry:
  %current = load ptr, ptr %region
  %padded_old = add i64 %old_size, 15
  %old_space = and i64 %padded_old, -16
  %old_end = getelementptr i8, ptr %allocation, i64 %old_space
  %last = icmp eq ptr %old_end, %current
  %limit_slot = getelementptr %RegionHeader, ptr %region, i32 0, i32 4
  %limit = load ptr, ptr %limit_slot
  %end = ptrtoint ptr %limit to i64
  %start = ptrtoint ptr %allocation to i64
  %room = sub i64 %end, %start
  %fits = icmp ule i64 %new_size, %room
  %in_place = and i1 %last, %fits
  br i1 %in_place, label %resize, label %copy
resize:
  %padded = add i64 %new_size, 15
  %space = and i64 %padded, -16
  %next = getelementptr i8, ptr %allocation, i64 %space
  store ptr %next, ptr %region
  %shrink = icmp ult i64 %new_size, %old_size
  br i1 %shrink, label %clear, label %done
clear:
  %suffix = getelementptr i8, ptr %allocation, i64 %new_size
  %removed = sub i64 %old_size, %new_size
  call void @llvm.memset.p0.i64(ptr %suffix, i8 0, i64 %removed, i1 false)
  br label %done
done:
  ret ptr %allocation
copy:
  %fresh = call ptr @AllocateFromRegion(ptr %region, i64 %new_size)
  %length = call i64 @llvm.umin.i64(i64 %old_size, i64 %new_size)
  call void @llvm.memcpy.p0.p0.i64(ptr align 16 %fresh, ptr align 16 %allocation, i64 %length, i1 false)
  ret ptr %fresh
}

; The saved cursors give the used prefix of each block and of the original slot.
; Only memory kept for reuse needs clearing.
define internal void @ResetRegion(ptr %head) {
entry:
  %flag = getelementptr %RegionHeader, ptr %head, i32 0, i32 2
  %value = load i32, ptr %flag
  %ordinary = icmp eq i32 %value, 0
  br i1 %ordinary, label %clear, label %moving
moving:
  %space = getelementptr %RegionHeader, ptr %head, i64 1
  call void @DropMovable(ptr %space)
  store i32 0, ptr %flag
  br label %clear
clear:
  %list = getelementptr %RegionHeader, ptr %head, i32 0, i32 12
  %first = load ptr, ptr %list
  %end = load ptr, ptr %head
  br label %loop
loop:
  %block = phi ptr [ %first, %clear ], [ %previous, %advance ]
  %cursor = phi ptr [ %end, %clear ], [ %previous_end, %advance ]
  %root = icmp eq ptr %block, null
  br i1 %root, label %slot, label %overflow
overflow:
  %previous = load ptr, ptr %block
  %saved = getelementptr %RegionBlock, ptr %block, i32 0, i32 1
  %previous_end = load ptr, ptr %saved
  %size_slot = getelementptr %RegionBlock, ptr %block, i32 0, i32 2
  %bytes = load i64, ptr %size_slot
  %small = icmp eq i64 %bytes, 4096
  %spare = load ptr, ptr @spare_block
  %empty = icmp eq ptr %spare, null
  %keep = and i1 %small, %empty
  br i1 %keep, label %cache, label %release
cache:
  %data = getelementptr %RegionBlock, ptr %block, i64 1
  call void @ClearRegionPrefix(ptr %data, ptr %cursor)
  store ptr %block, ptr @spare_block
  br label %advance
release:
  call void @free(ptr %block)
  br label %advance
advance:
  br label %loop
slot:
  %start = getelementptr %RegionHeader, ptr %head, i64 1
  call void @ClearRegionPrefix(ptr %start, ptr %cursor)
  store ptr null, ptr %list
  %limit_slot = getelementptr %RegionHeader, ptr %head, i32 0, i32 4
  %limit = getelementptr [256 x i8], ptr %head, i32 1
  store ptr %limit, ptr %limit_slot
  ret void
}

define internal void @ClearRegionPrefix(ptr %start, ptr %end) alwaysinline {
  %a = ptrtoint ptr %start to i64
  %b = ptrtoint ptr %end to i64
  %used = sub i64 %b, %a
  call void @llvm.memset.p0.i64(ptr align 16 %start, i8 0, i64 %used, i1 false)
  ret void
}

; Cleanup buckets and binding a region to a scope

; Keep registration inside the allocator boundary so paired creation/removal can disappear.
; The bucket address is captured until removal. Its head and the links are mutable.
define ptr @RegionBucket(ptr %bucket, ptr %cell) alwaysinline {
  %empty = icmp eq ptr %bucket, null
  br i1 %empty, label %create, label %existing
create:
  %destination_slot = getelementptr { ptr, ptr }, ptr %cell, i32 0, i32 1
  %destination = load ptr, ptr %destination_slot, !tbaa !25
  %region = call ptr @MaterializeRegion(ptr %cell, ptr %destination)
  %fresh = call noalias ptr @AllocateBucket(ptr %region, i64 8), !tbaa !33
  ; Expose the empty head across the opaque allocation boundary.
  store i64 0, ptr %fresh, !tbaa !23
  ret ptr %fresh
existing:
  ret ptr %bucket
}

; Ordinary captures need a stable head only when a region is attached or a
; cross-handler operation requests its identity. Until then, the boundary holds
; the owning physical region header + 1, not a logical region handle.
define ptr @CaptureBucket(ptr %bucket, ptr %cell) alwaysinline {
  %missing = icmp eq ptr %bucket, null
  br i1 %missing, label %deferred, label %existing
deferred:
  %slot = getelementptr ptr, ptr %cell, i64 1
  %destination = load ptr, ptr %slot, !tbaa !25
  %region = call ptr @MaterializeRegion(ptr %cell, ptr %destination)
  %header = call ptr @RegionHeaderFromHandle(ptr %region)
  %encoded = getelementptr i8, ptr %header, i64 1
  ret ptr %encoded
existing:
  ret ptr %bucket
}

define hidden align 8 ptr @RegionBoundaryBucket(ptr nocapture %boundary) alwaysinline nounwind willreturn {
  %encoded = load ptr, ptr %boundary, !tbaa !20
  %bits = ptrtoint ptr %encoded to i64
  %deferred = trunc i64 %bits to i1
  br i1 %deferred, label %materialize, label %existing
materialize:
  %fresh = call align 8 ptr @materialize_bucket(ptr %encoded)
  store ptr %fresh, ptr %boundary, !tbaa !20
  ret ptr %fresh
existing:
  ret ptr %encoded
}

define hidden align 8 ptr @materialize_bucket(ptr %encoded) noinline nounwind willreturn {
  ; A deferred head identifies the owning region header (+1) or an active
  ; borrowing record (+3). Materialize the latter through its shared slot.
  %tag = ptrtoint ptr %encoded to i64
  %flag = and i64 %tag, 2
  %tracked = icmp ne i64 %flag, 0
  br i1 %tracked, label %borrow, label %ordinary
borrow:
  %head = call ptr @BorrowBucket(ptr %encoded)
  ret ptr %head
ordinary:
  %header = call ptr @llvm.ptrmask.p0.i64(ptr %encoded, i64 -2)
  %id_slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 3
  %id = load i32, ptr %id_slot, !tbaa !3
  %region = call ptr @GetRegion(i32 %id)
  %fresh = call noalias ptr @AllocateBucket(ptr %region, i64 8)
  store i64 0, ptr %fresh, !tbaa !23
  ret ptr %fresh
}

; Reaping an unused boundary must not allocate its otherwise empty list.
define ptr @PeekBucket(ptr nocapture readonly %boundary) alwaysinline nounwind willreturn memory(argmem: read) {
  %encoded = load ptr, ptr %boundary, !tbaa !20
  %bits = ptrtoint ptr %encoded to i64
  %deferred = trunc i64 %bits to i1
  %bucket = select i1 %deferred, ptr null, ptr %encoded
  ret ptr %bucket
}

; Deferred cell destinations hold boundary + 2. Bit 0 remains reserved for
; tracked-cell cleanup. Resolve the boundary only inside surviving allocation.
define ptr @ResolveBucket(ptr %reference) alwaysinline nounwind willreturn {
  %bits = ptrtoint ptr %reference to i64
  %tag = and i64 %bits, 2
  %deferred = icmp ne i64 %tag, 0
  br i1 %deferred, label %resolve, label %existing
resolve:
  %boundary = getelementptr i8, ptr %reference, i64 -2
  %head = call align 8 ptr @RegionBoundaryBucket(ptr %boundary)
  ret ptr %head
existing:
  ret ptr %reference
}

; A bucket can live in any overflow block. Its preceding word links the owner's buckets.
define hidden noalias ptr @AllocateBucket(ptr nocapture nofree %handle, i64 %size) noinline mustprogress nofree nounwind willreturn allockind("alloc") allocsize(1) memory(argmem: readwrite, inaccessiblemem: readwrite) "alloc-family"="malloc" {
  ; probe bucket %size
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 8
  %previous = load ptr, ptr %slot, !tbaa !3
  %small = icmp eq i64 %size, 8
  %prefix = select i1 %small, i64 8, i64 16
  %bytes = add nuw i64 %size, %prefix
  %raw = call ptr @AllocateFromRegion(ptr %header, i64 %bytes)
  %bucket = getelementptr i8, ptr %raw, i64 %prefix
  %link = getelementptr i8, ptr %bucket, i64 -8
  store ptr %previous, ptr %link, !tbaa !23
  store ptr %bucket, ptr %slot, !tbaa !3
  ret ptr %bucket
}

; Heap bucket heads must be reaped before their containing region is reused.
define hidden void @ReapBuckets(ptr %handle) noinline {
entry:
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 8
  %first = load ptr, ptr %slot, !tbaa !3
  store ptr null, ptr %slot, !tbaa !3
  br label %loop
loop:
  %bucket = phi ptr [ %first, %entry ], [ %next, %reap ]
  %empty = icmp eq ptr %bucket, null
  br i1 %empty, label %exit, label %reap
reap:
  %link = getelementptr i8, ptr %bucket, i64 -8
  %next = load ptr, ptr %link, !tbaa !23
  call void @BorrowClose(ptr %bucket), !tbaa !23
  call void @ReapRegions(ptr %bucket)
  br label %loop
exit:
  ret void
}

define noalias nonnull ptr @CreateBoundRegion(ptr %bucket) noinline willreturn mustprogress nofree nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  %handle = call ptr @AcquireBoundRegion(ptr %bucket)
  ret ptr %handle
}

; Only cleanup reads this slot. If the returned handle has no remaining program
; uses, eliminating the allocation also leaves its cleanup slot null. Keeping
; guarded removal off the returned SSA value lets empty regions disappear.
define hidden noalias noundef nonnull ptr @CreateTrackedRegion(ptr %bucket, ptr nocapture writeonly %slot) alwaysinline willreturn mustprogress nofree nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  %handle = call noalias nonnull ptr @CreateTrackedRegionInternal(ptr %bucket, ptr %slot) willreturn mustprogress nofree nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region", !tbaa !33, !noalias !38
  ret ptr %handle
}

define hidden noalias noundef nonnull ptr @CreateTrackedRegionInternal(ptr %bucket, ptr nocapture writeonly %slot) noinline willreturn mustprogress nofree nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  %handle = call ptr @AcquireBoundRegion(ptr %bucket)
  store ptr %handle, ptr %slot
  ret ptr %handle
}

; Keep first-materialization setup out of the caller's ordinary inlining cost.
; The program-visible cell handle is stored by MaterializeRegion, not here.
define hidden noalias nonnull ptr @CreateCellRegion(ptr %destination, ptr nocapture writeonly %cell) noinline willreturn mustprogress nofree nounwind memory(argmem: readwrite, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  %bucket = call ptr @llvm.ptrmask.p0.i64(ptr %destination, i64 -2)
  %handle = call ptr @AcquireBoundRegion(ptr %bucket)
  %bits = ptrtoint ptr %destination to i64
  %tag = and i64 %bits, 1
  %tracked = icmp ne i64 %tag, 0
  br i1 %tracked, label %record, label %exit
record:
  %cleanup = getelementptr ptr, ptr %cell, i64 3
  store ptr %handle, ptr %cleanup
  br label %exit
exit:
  ret ptr %handle
}

; The first two fields retain the ordinary cell layout. The low destination bit
; marks the appended { destination, cleanup handle }; bit 1 may still encode a
; boundary reference. No stack self-pointer makes the cell escape alias analysis.
define hidden ptr @TrackRegionCell(ptr %cell, ptr %spec) alwaysinline nounwind {
  %bucket = load ptr, ptr %spec
  %destination = getelementptr ptr, ptr %cell, i64 1
  %recipe = getelementptr ptr, ptr %cell, i64 2
  %cleanup = getelementptr ptr, ptr %cell, i64 3
  store ptr %bucket, ptr %recipe
  store ptr null, ptr %cleanup
  %marked = getelementptr i8, ptr %bucket, i64 1
  store ptr %marked, ptr %destination
  ret ptr %cleanup
}

define internal noalias nonnull ptr @AcquireBoundRegion(ptr %reference) alwaysinline {
  %bucket = call ptr @ResolveBucket(ptr %reference)
  %handle = call noalias nonnull ptr @AcquireRegion()
  call void @BindRegion(ptr %handle, ptr %bucket)
  ret ptr %handle
}

define internal void @BindRegion(ptr %handle, ptr %bucket) alwaysinline {
  %unbound = icmp eq ptr %bucket, null
  br i1 %unbound, label %exit, label %bound
bound:
  %region = call ptr @RegionHeaderFromHandle(ptr %handle)
  %tag = getelementptr %RegionHeader, ptr %region, i32 0, i32 5
  %previous = getelementptr %RegionHeader, ptr %region, i32 0, i32 6
  %next = getelementptr %RegionHeader, ptr %region, i32 0, i32 7
  %head_id = load i32, ptr %bucket, !tbaa !23
  %head = call ptr @GetRegion(i32 %head_id)
  store ptr %bucket, ptr %tag
  store ptr null, ptr %previous
  store ptr %head, ptr %next
  %has_head = icmp ne ptr %head, null
  br i1 %has_head, label %backlink, label %publish
backlink:
  %head_region = call ptr @RegionHeaderFromHandle(ptr %head)
  %head_previous = getelementptr %RegionHeader, ptr %head_region, i32 0, i32 6
  store ptr %handle, ptr %head_previous
  br label %publish
publish:
  %id = call i32 @RegionId(ptr %handle)
  store i32 %id, ptr %bucket, !tbaa !23
  br label %exit
exit:
  ret void
}

define hidden void @DetachRegion(ptr %handle) alwaysinline nounwind {
  %region = call ptr @RegionHeaderFromHandle(ptr %handle)
  %tag = getelementptr %RegionHeader, ptr %region, i32 0, i32 5
  %previous_slot = getelementptr %RegionHeader, ptr %region, i32 0, i32 6
  %next_slot = getelementptr %RegionHeader, ptr %region, i32 0, i32 7
  %boundary = load ptr, ptr %tag
  %unbound = icmp eq ptr %boundary, null
  br i1 %unbound, label %release, label %unlink
unlink:
  %previous = load ptr, ptr %previous_slot
  %next = load ptr, ptr %next_slot
  %has_previous = icmp ne ptr %previous, null
  br i1 %has_previous, label %middle, label %head
middle:
  %previous_region = call ptr @RegionHeaderFromHandle(ptr %previous)
  %previous_next = getelementptr %RegionHeader, ptr %previous_region, i32 0, i32 7
  store ptr %next, ptr %previous_next
  br label %backlink
head:
  %next_id = call i32 @RegionId(ptr %next)
  store i32 %next_id, ptr %boundary, !tbaa !23
  br label %backlink
backlink:
  %has_next = icmp ne ptr %next, null
  br i1 %has_next, label %update_next, label %clear
update_next:
  %next_region = call ptr @RegionHeaderFromHandle(ptr %next)
  %next_previous = getelementptr %RegionHeader, ptr %next_region, i32 0, i32 6
  store ptr %previous, ptr %next_previous
  br label %clear
clear:
  store ptr null, ptr %tag
  store ptr null, ptr %previous_slot
  store ptr null, ptr %next_slot
  br label %release
release:
  ret void
}

define void @RemoveBoundRegion(ptr allocptr %handle) noinline willreturn mustprogress nounwind allockind("free") "alloc-family"="region" {
  call void @DetachRegion(ptr %handle)
  call void @ReleaseRegion(ptr %handle)
  ret void
}

define void @RegionChanged(ptr nocapture %head) alwaysinline nofree nosync nounwind willreturn memory(argmem: write) {
  ; Reload registrations made along a nonlocal path before reaping the scope.
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture nofree %head) nofree nosync nounwind willreturn memory(argmem: write), !tbaa !23
  ret void
}

; Deferred output cells

define ptr @MaterializeRegion(ptr nocapture %cell, ptr %boundary) alwaysinline mustprogress nofree nounwind willreturn {
entry:
  ; Cells can contain ordinary lazy handles or fixed private coroutine handles.
  %handle = load ptr, ptr %cell, align 8, !tbaa !33
  %is_null = icmp eq ptr %handle, null
  br i1 %is_null, label %create, label %return

create:
  %created = call noalias nonnull ptr @CreateCellRegion(ptr %boundary, ptr %cell), !tbaa !33, !noalias !38
  store ptr %created, ptr %cell, align 8, !tbaa !35
  br label %return

return:
  %region = phi ptr [ %handle, %entry ], [ %created, %create ]
  ret ptr %region
}

define ptr @OutputRegion(i32 %index) alwaysinline mustprogress nofree nounwind willreturn memory(readwrite) {
  %slot = call ptr @OutputRegionSlot(i32 %index)
  %boundary_slot = getelementptr { ptr, ptr }, ptr %slot, i32 0, i32 1
  %boundary = load ptr, ptr %boundary_slot, !tbaa !25
  %region = call ptr @MaterializeRegion(ptr %slot, ptr %boundary)
  ret ptr %region
}

; Saved stacks and deferred calls use separate lists with the same layout.
; The first three words of idle storage hold the links and capacity. Visit
; one element per distinct size, regardless of the number of equal sizes.
%Idle = type { ptr, ptr, i64 }

define internal ptr @image_slot(ptr %owner, i64 %size) {
entry:
  %header = call ptr @RegionHeaderFromHandle(ptr %owner)
  %flag = getelementptr %RegionHeader, ptr %header, i32 0, i32 2
  %mode = load i32, ptr %flag
  %movable = icmp ne i32 %mode, 0
  %list = getelementptr %RegionHeader, ptr %header, i32 0, i32 12
  %block = load ptr, ptr %list
  %small = icmp eq ptr %block, null
  %skip = or i1 %small, %movable
  br i1 %skip, label %absent, label %start
absent:
  ret ptr null
start:
  %head = getelementptr %RegionBlock, ptr %block, i32 0, i32 3
  %result = call ptr @available(ptr %head, i64 %size)
  ret ptr %result
}

define internal ptr @available(ptr %head, i64 %size) alwaysinline {
start:
  br label %search
search:
  %slot = phi ptr [ %head, %start ], [ %node, %compare ]
  %node = load ptr, ptr %slot
  %empty = icmp eq ptr %node, null
  br i1 %empty, label %done, label %compare
compare:
  %length = getelementptr %Idle, ptr %node, i32 0, i32 2
  %capacity = load i64, ptr %length
  %short = icmp ult i64 %capacity, %size
  br i1 %short, label %search, label %done
done:
  ret ptr %slot
}

define hidden void @RecycleStackImage(ptr %owner, ptr %data, i64 %capacity) noinline {
entry:
  %small = icmp ult i64 %capacity, 24
  br i1 %small, label %done, label %locate
locate:
  %slot = call ptr @image_slot(ptr %owner, i64 %capacity)
  call void @give(ptr %slot, ptr %data, i64 %capacity)
  br label %done
done:
  ret void
}

define internal void @give(ptr %slot, ptr %data, i64 %capacity) alwaysinline {
  %absent = icmp eq ptr %slot, null
  br i1 %absent, label %done, label %lookup
lookup:
  %next = load ptr, ptr %slot
  %empty = icmp eq ptr %next, null
  br i1 %empty, label %insert, label %compare
compare:
  %length = getelementptr %Idle, ptr %next, i32 0, i32 2
  %stored = load i64, ptr %length
  %match = icmp eq i64 %stored, %capacity
  br i1 %match, label %push, label %insert
push:
  %link = getelementptr %Idle, ptr %next, i32 0, i32 1
  %previous = load ptr, ptr %link
  store ptr %previous, ptr %data
  store ptr %data, ptr %link
  ret void
insert:
  %chain = getelementptr %Idle, ptr %data, i32 0, i32 1
  %size = getelementptr %Idle, ptr %data, i32 0, i32 2
  store ptr %next, ptr %data
  store ptr null, ptr %chain
  store i64 %capacity, ptr %size
  store ptr %data, ptr %slot
  br label %done
done:
  ret void
}

define hidden void @ReserveStackImage(ptr %owner, ptr %copy, i64 %size) noinline {
entry:
  %cap = getelementptr i64, ptr %copy, i64 2
  %slot = call ptr @image_slot(ptr %owner, i64 %size)
  %data = call ptr @take(ptr %slot, ptr %cap)
  store ptr %data, ptr %copy
  ret void
}

define internal ptr @take(ptr %slot, ptr %cap) alwaysinline {
entry:
  %absent = icmp eq ptr %slot, null
  br i1 %absent, label %done, label %read
read:
  %head = load ptr, ptr %slot
  %missing = icmp eq ptr %head, null
  br i1 %missing, label %done, label %take
take:
  %length = getelementptr %Idle, ptr %head, i32 0, i32 2
  %capacity = load i64, ptr %length
  %chain = getelementptr %Idle, ptr %head, i32 0, i32 1
  %other = load ptr, ptr %chain
  %last = icmp eq ptr %other, null
  %data = select i1 %last, ptr %head, ptr %other
  %link = select i1 %last, ptr %slot, ptr %chain
  %next = load ptr, ptr %data
  store ptr %next, ptr %link
  %update = icmp ne ptr %cap, null
  br i1 %update, label %record, label %return
record:
  store i64 %capacity, ptr %cap
  br label %return
return:
  ret ptr %data
done:
  ret ptr null
}

; Created on demand. Only the first word is needed by the borrow runtime.
; The remaining words are the idle calls, spare bindings and first capture.
define hidden ptr @CoroStorage(ptr %owner) alwaysinline {
  %header = call ptr @RegionHeaderFromHandle(ptr %owner)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 10
  %storage = load ptr, ptr %slot
  %missing = icmp eq ptr %storage, null
  br i1 %missing, label %create, label %existing
existing:
  ret ptr %storage
create:
  %fresh = call ptr @AllocateFromRegion(ptr %header, i64 32)
  store ptr %fresh, ptr %slot
  ret ptr %fresh
}

define hidden ptr @TakeCall(ptr %storage, i64 %size) {
  %list = getelementptr ptr, ptr %storage, i64 1
  %slot = call ptr @available(ptr %list, i64 %size)
  %data = call ptr @take(ptr %slot, ptr null)
  ret ptr %data
}

define hidden void @GiveCall(ptr %storage, ptr %data) {
  %list = getelementptr ptr, ptr %storage, i64 1
  %length = getelementptr %Idle, ptr %data, i32 0, i32 2
  %size = load i64, ptr %length
  %slot = call ptr @available(ptr %list, i64 %size)
  call void @give(ptr %slot, ptr %data, i64 %size)
  ret void
}

; Stack backups and boundary cleanup

; Both lists are reclaimed together. Only the first can supply handler inputs.
define hidden noalias ptr @CreateBackupRegion(ptr %bucket) alwaysinline {
  ; probe backup
  %empty = icmp eq ptr %bucket, null
  %second = getelementptr i32, ptr %bucket, i64 1
  %head = select i1 %empty, ptr null, ptr %second
  %region = call noalias ptr @CreateBoundRegion(ptr %head)
  ret ptr %region
}

; Displaced callers overwrite every byte they read. Keep up to 256 KiB of
; scratch images in demand-zero storage alongside the region table. A loan
; ends when the backup region's generation changes, including on abort.
; A live collision or larger stack still uses the ordinary region allocator.
@caller_images = internal global [32 x [8192 x i8]] zeroinitializer, align 64
@image_owners = internal global [32 x { i32, i64 }] zeroinitializer

define hidden void @ReserveCallerImage(ptr %region, ptr %copy) alwaysinline {
  %next = call i32 @RegionId(ptr %region)
  %index = and i32 %next, 31
  %slot = getelementptr { i32, i64 }, ptr @image_owners, i32 %index
  %prior = load { i32, i64 }, ptr %slot
  %id = extractvalue { i32, i64 } %prior, 0
  %stamp = extractvalue { i32, i64 } %prior, 1
  %owner = call ptr @GetRegion(i32 %id)
  %current = call i64 @RegionGeneration(ptr %owner)
  %unused = icmp eq i32 %id, 0
  %released = icmp ne i64 %current, %stamp
  %available = or i1 %unused, %released
  br i1 %available, label %lend, label %done
lend:
  %generation = call i64 @RegionGeneration(ptr %region)
  %first = insertvalue { i32, i64 } poison, i32 %next, 0
  %loan = insertvalue { i32, i64 } %first, i64 %generation, 1
  store { i32, i64 } %loan, ptr %slot
  %image = getelementptr [8192 x i8], ptr @caller_images, i32 %index
  %capacity = getelementptr { ptr, i64, i64 }, ptr %copy, i32 0, i32 2
  store ptr %image, ptr %copy
  store i64 8192, ptr %capacity
  br label %done
done:
  ret void
}

define void @ReapRegions(ptr %boundary) alwaysinline nounwind {
entry:
  %missing = icmp eq ptr %boundary, null
  br i1 %missing, label %exit, label %check
check:
  ; Both heads fit in one word. Empty scopes need only this test.
  %heads = load i64, ptr %boundary, !tbaa !23
  %empty = icmp eq i64 %heads, 0
  br i1 %empty, label %exit, label %reap
reap:
  ; Both lists touch the same registration state as the tagged loads and
  ; TryRemoveRegion calls in reap_list. Keep that fact across the call.
  call void @reap_both(ptr %boundary), !tbaa !23
  br label %exit
exit:
  ret void
}

define internal void @reap_both(ptr nocapture %boundary) noinline nounwind {
  %backups = getelementptr i32, ptr %boundary, i64 1
  call void @reap_list(ptr %boundary)
  call void @reap_list(ptr %backups)
  ret void
}

define hidden void @ReapLocals(ptr %boundary) alwaysinline nounwind {
  %missing = icmp eq ptr %boundary, null
  br i1 %missing, label %exit, label %locals
locals:
  call void @reap_list(ptr %boundary)
  br label %exit
exit:
  ret void
}

define internal void @reap_list(ptr %boundary) alwaysinline nounwind {
  br label %loop
loop:
  %id = load i32, ptr %boundary, !tbaa !23
  %empty = icmp eq i32 %id, 0
  br i1 %empty, label %exit, label %remove
remove:
  %head = call ptr @GetRegion(i32 %id)
  call void @TryRemoveRegion(ptr %head), !tbaa !23
  br label %loop
exit:
  ret void
}

@empty_region_boundary = hidden constant { ptr, ptr } zeroinitializer
; Published boundary pointers are untagged, aligned record addresses.
@region_boundary = hidden thread_local global ptr @empty_region_boundary

define nonnull ptr @CurrentRegionBoundary() alwaysinline nounwind nofree willreturn memory(read) {
  %boundary = load ptr, ptr @region_boundary, !tbaa !28, !align !30
  ret ptr %boundary
}

define void @SetRegionBoundary(ptr %boundary) alwaysinline nounwind nofree willreturn memory(write) {
  store ptr %boundary, ptr @region_boundary, !tbaa !28
  ret void
}

define ptr @CurrentRegionBucket() alwaysinline {
  %boundary = load ptr, ptr @region_boundary, !tbaa !28, !align !30
  %reference = getelementptr i8, ptr %boundary, i64 2
  ret ptr %reference
}

; The program's two cleanup lists live across every continuation. Restoring
; an older image of main's stack must not undo a later region registration.
@program_regions = internal thread_local global i64 0, align 8

define void @EnterProgramBoundary(ptr %boundary) alwaysinline {
  %previous = call ptr @link_boundary(ptr %boundary, ptr @program_regions)
  ret void
}

define ptr @EnterRegionBoundary(ptr %boundary, ptr %bucket) alwaysinline {
  store i64 0, ptr %bucket, !tbaa !23
  %previous = call ptr @link_boundary(ptr %boundary, ptr %bucket)
  ret ptr %previous
}

define internal ptr @link_boundary(ptr %boundary, ptr %bucket) alwaysinline {
  %previous = load ptr, ptr @region_boundary, !tbaa !28, !align !30
  %parent = getelementptr { ptr, ptr }, ptr %boundary, i32 0, i32 1
  store ptr %bucket, ptr %boundary, !tbaa !20
  store ptr %previous, ptr %parent, !tbaa !20
  store ptr %boundary, ptr @region_boundary, !tbaa !28
  ret ptr %previous
}

define void @LeaveRegionBoundary(ptr %boundary) alwaysinline {
  %previous = call ptr @RegionBoundaryParent(ptr %boundary)
  store ptr %previous, ptr @region_boundary, !tbaa !28
  ret void
}

define hidden ptr @ReapBoundary(ptr %boundary) alwaysinline {
  %parent = call ptr @RegionBoundaryParent(ptr %boundary)
  %bucket = call ptr @PeekBucket(ptr %boundary)
  %slot = getelementptr ptr, ptr %boundary, i64 1
  %encoded = load ptr, ptr %slot, !tbaa !20
  %bits = ptrtoint ptr %encoded to i64
  %tag = and i64 %bits, 3
  ; Routes point only to installations with bodies. An untracked invocation
  ; has neither a route nor a borrowing record to retire.
  %invocation = icmp eq i64 %tag, 3
  %installation = icmp eq i64 %tag, 0
  %tracked = or i1 %invocation, %installation
  br i1 %tracked, label %abort, label %reap
abort:
  ; A borrowing handler can abort without ever acquiring a cleanup head.
  %key = load ptr, ptr %boundary, !tbaa !20
  call void @BorrowAbort(ptr %key), !tbaa !23
  br label %reap
reap:
  call void @ReapRegions(ptr %bucket)
  ret ptr %parent
}

define noalias nonnull ptr @CreateLocalRegion() alwaysinline willreturn mustprogress nofree nounwind allockind("alloc") "alloc-family"="region" {
  %bucket = call ptr @CurrentRegionBucket()
  %handle = call noalias nonnull ptr @CreateBoundRegion(ptr %bucket), !tbaa !33
  ret ptr %handle
}

define void @RemoveLocalRegion(ptr %handle) alwaysinline nounwind {
  %missing = icmp eq ptr %handle, null
  br i1 %missing, label %exit, label %remove
remove:
  call void @RemoveBoundRegion(ptr allocptr %handle), !tbaa !23
  br label %exit
exit:
  ret void
}

; Borrowing and deferred reclamation

; Records stay registered with their allocation region while pooled.
; Recycled records keep their input arrays. Both must remain at fixed addresses
; for as long as the region owns the record, including between suspensions.
define hidden noalias ptr @AllocatePinned(ptr %owner, i64 %bytes) alwaysinline {
  %header = call ptr @RegionHeaderFromHandle(ptr %owner)
  %inputs = call ptr @AllocateFromRegion(ptr %header, i64 %bytes)
  ret ptr %inputs
}

define hidden ptr @TakeBorrowRecord(ptr %owner) alwaysinline {
  %pool = call ptr @CoroStorage(ptr %owner)
  %node = load ptr, ptr %pool
  %empty = icmp eq ptr %node, null
  br i1 %empty, label %allocate, label %reuse
reuse:
  ; probe reuse
  %next_slot = getelementptr ptr, ptr %node, i64 3
  %next = load ptr, ptr %next_slot
  store ptr %next, ptr %pool
  ret ptr %node
allocate:
  ; probe borrow
  %fresh = call noalias ptr @AllocateBucket(ptr %owner, i64 96)
  store i64 0, ptr %fresh
  ret ptr %fresh
}

define hidden void @GiveBorrowRecord(ptr %owner, ptr %node) alwaysinline {
  %pool = call ptr @CoroStorage(ptr %owner)
  %next_slot = getelementptr ptr, ptr %node, i64 3
  %head = load ptr, ptr %pool
  store ptr %head, ptr %next_slot
  store ptr %node, ptr %pool
  ret void
}

; Input retention. Field 9 stores references plus a pending
; removal bit; field 11 stamps a region when an invocation first retains it.
@released_regions = hidden thread_local global ptr null
@collecting_regions = hidden thread_local global i1 false

define hidden ptr @ScopedRegionHead(ptr %bucket) alwaysinline {
  %id = load i32, ptr %bucket
  %handle = call ptr @GetRegion(i32 %id)
  ret ptr %handle
}

define hidden ptr @ScopedRegionNext(ptr %handle) alwaysinline {
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 7
  %next = load ptr, ptr %slot
  ret ptr %next
}

define internal void @retain_region(ptr %header) alwaysinline {
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 9
  %count = load i64, ptr %slot
  %next = add i64 %count, 1
  store i64 %next, ptr %slot
  ret void
}

; A suspended routine still owns its locals after the handler that received
; the continuation returns. Its cleanup record releases this reference.
define hidden void @HoldLocalRegion(ptr %handle) alwaysinline {
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  call void @retain_region(ptr %header)
  ret void
}

; The local reference keeps the region alive until this release. Only external
; borrowing records need to verify that their saved generation still matches.
define hidden void @DropLocalRegion(ptr %handle) noinline {
  call void @TryRemoveRegion(ptr %handle)
  call void @release_held_input(ptr %handle)
  call void @CollectInputs()
  ret void
}

; The abort still traverses handler storage owned by this routine. The target
; boundary was installed before the routine and will reap the region after the
; intervening boundaries. Other outstanding borrows keep their references.
define hidden void @AbandonLocalRegion(ptr %handle, ptr %bucket) alwaysinline {
  call void @DetachRegion(ptr %handle)
  call void @BindRegion(ptr %handle, ptr %bucket)
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %refs = getelementptr %RegionHeader, ptr %header, i32 0, i32 9
  %marked = load i64, ptr %refs
  %count = and i64 %marked, 9223372036854775807
  %left = sub i64 %count, 1
  store i64 %left, ptr %refs
  ret void
}

define hidden i1 @RetainInput(ptr %handle, i64 %epoch) alwaysinline {
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %stamp_slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 11
  %stamp = load i64, ptr %stamp_slot
  %seen = icmp eq i64 %stamp, %epoch
  br i1 %seen, label %old, label %fresh
fresh:
  ; probe retain
  store i64 %epoch, ptr %stamp_slot
  call void @retain_region(ptr %header)
  ret i1 true
old:
  ret i1 false
}

define hidden void @ReleaseInput(ptr %handle, i64 %expected) alwaysinline {
  %generation = call i64 @RegionGeneration(ptr %handle)
  %alive = icmp eq i64 %generation, %expected
  br i1 %alive, label %release, label %exit
release:
  call void @release_held_input(ptr %handle)
  br label %exit
exit:
  ret void
}

define internal void @release_held_input(ptr %handle) alwaysinline {
entry:
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 9
  %count = load i64, ptr %slot
  %next = sub i64 %count, 1
  store i64 %next, ptr %slot
  %finished = icmp eq i64 %next, -9223372036854775808
  br i1 %finished, label %queue, label %exit
queue:
  %head = load ptr, ptr @released_regions
  %link = getelementptr %RegionHeader, ptr %header, i32 0, i32 7
  store ptr %head, ptr %link
  store ptr %handle, ptr @released_regions
  br label %exit
exit:
  ret void
}

define hidden void @CollectInputs() noinline {
entry:
  %active = load i1, ptr @collecting_regions
  br i1 %active, label %exit, label %start
start:
  store i1 true, ptr @collecting_regions
  br label %loop
loop:
  %head = load ptr, ptr @released_regions
  %empty = icmp eq ptr %head, null
  br i1 %empty, label %done, label %release
release:
  %next = call ptr @ScopedRegionNext(ptr %head)
  store ptr %next, ptr @released_regions
  call void @RemoveBoundRegion(ptr %head)
  br label %loop
done:
  store i1 false, ptr @collecting_regions
  br label %exit
exit:
  ret void
}

define hidden void @TryRemoveRegion(ptr %handle) noinline nounwind {
entry:
  %absent = icmp eq ptr %handle, null
  br i1 %absent, label %exit, label %check
check:
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 9
  %count = load i64, ptr %slot
  %empty = icmp eq i64 %count, 0
  br i1 %empty, label %free, label %pending
pending:
  %marked = or i64 %count, -9223372036854775808
  store i64 %marked, ptr %slot
  call void @DetachRegion(ptr %handle)
  br label %exit
free:
  call void @RemoveBoundRegion(ptr %handle)
  br label %exit
exit:
  ret void
}

; Alias metadata

!1 = !{}
!2 = !{!"PaulTalk storage"}
!3 = !{!4, !4, i64 0}
!4 = !{!"PaulTalk region allocator state", !2, i64 0}
!20 = !{!21, !21, i64 0}
!21 = !{!"private", !27, i64 0}
!22 = !{!"coroutine memory"}
; Reclamation updates these lists and allocator state, never saved coroutine values.
!23 = !{!24, !24, i64 0}
!24 = !{!"region registration", !27, i64 0}
!25 = !{!26, !26, i64 0}
!26 = !{!"program", !27, i64 0}
!27 = !{!"published memory", !31, i64 0}
!28 = !{!29, !29, i64 0}
!29 = !{!"active frames", !22, i64 0}
!30 = !{i64 8}
!31 = !{!"data memory", !22, i64 0}
!32 = !{!31, !31, i64 0}
!33 = !{!27, !27, i64 0}
!34 = !{!"region cells", !26, i64 0}
!35 = !{!34, !34, i64 0}
!36 = !{!"PaulTalk storage classes"}
!37 = !{!"object fields", !36}
!38 = !{!37}
