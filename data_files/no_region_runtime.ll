define void @runtime_init() alwaysinline {
  ret void
}

; Compaction selects region storage. The GC and bump backends own their heaps.
define void @EnableCompaction(ptr %handle) alwaysinline {
  ret void
}

define void @CompactRegion(ptr %handle, ptr %roots, i32 %count, i32 %local_holds) alwaysinline {
  ret void
}

declare ptr @llvm.threadlocal.address(ptr) speculatable memory(none) willreturn nounwind
declare noalias ptr @bump_malloc_wrapper(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) memory(none, argmem: readwrite, inaccessiblemem: readwrite) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
declare ptr @OutputRegionSlot(i32) alwaysinline mustprogress nofree nosync nounwind willreturn memory(read)
declare ptr @RegionBoundaryParent(ptr)

@current_ptr = external dso_local thread_local global ptr
@committed_ptr = external dso_local thread_local global ptr
define ptr @MaterializeRegion(ptr nocapture %cell, ptr %boundary) alwaysinline mustprogress nofree nosync nounwind willreturn memory(argmem: readwrite) {
  %handle = load ptr, ptr %cell, align 8
  %is_null = icmp eq ptr %handle, null
  %region = select i1 %is_null, ptr inttoptr (i64 1 to ptr), ptr %handle
  store ptr %region, ptr %cell, align 8
  ret ptr %region
}

define ptr @OutputRegion(i32 %index) alwaysinline mustprogress nofree nosync nounwind willreturn memory(readwrite) {
  %slot = call ptr @OutputRegionSlot(i32 %index)
  %region = call ptr @MaterializeRegion(ptr %slot, ptr null)
  ret ptr %region
}

define noalias nonnull ptr @CreateRegion() alwaysinline willreturn mustprogress nofree nounwind memory(none, argmem: none, inaccessiblemem: readwrite) allockind("alloc") "alloc-family"="region" {
  ret ptr inttoptr (i64 1 to ptr)
}

define void @RemoveRegionExact(ptr %region) alwaysinline willreturn mustprogress nounwind memory(none) {
  ret void
}

define noalias nonnull ptr @CreateBoundRegion(ptr %boundary) alwaysinline willreturn mustprogress nofree nounwind memory(none) allockind("alloc") "alloc-family"="region" {
  ret ptr inttoptr (i64 1 to ptr)
}

define hidden noalias nonnull ptr @CreateBackupRegion(ptr %boundary) alwaysinline nounwind willreturn memory(none) {
  ret ptr inttoptr (i64 1 to ptr)
}

define hidden void @ReserveCallerImage(ptr %region, ptr %copy) alwaysinline nounwind memory(none) {
  ret void
}

; GC owns deferred calls. No region-local free lists are needed.
define hidden ptr @CoroStorage(ptr %owner) alwaysinline {
  ret ptr null
}

define hidden ptr @TakeCall(ptr %storage, i64 %size) alwaysinline {
  ret ptr null
}

define hidden void @GiveCall(ptr %storage, ptr %data) alwaysinline {
  ret void
}

define hidden noalias ptr @AllocatePinned(ptr %owner, i64 %size) alwaysinline {
  %data = call ptr @Allocate(ptr %owner, i64 %size)
  ret ptr %data
}

define hidden void @ReserveStackImage(ptr %owner, ptr %copy, i64 %size) alwaysinline memory(none) {
  ret void
}

define hidden void @RecycleStackImage(ptr %owner, ptr %data, i64 %capacity) alwaysinline memory(none) {
  ret void
}

define void @RemoveBoundRegion(ptr %region) alwaysinline willreturn mustprogress nounwind memory(none) {
  ret void
}

define hidden void @ReapLocals(ptr %boundary) alwaysinline willreturn mustprogress nounwind memory(none) {
  ret void
}

define void @ReapRegions(ptr %boundary) alwaysinline willreturn mustprogress nounwind memory(none) {
  ret void
}

@empty_region_boundary = hidden constant { ptr, ptr } zeroinitializer
; Published boundaries are aligned records. Only their stored parent links carry tags.
@region_boundary = hidden thread_local global ptr @empty_region_boundary

define ptr @CurrentRegionBoundary() alwaysinline nounwind nofree willreturn memory(read) {
  %boundary = load ptr, ptr @region_boundary, !tbaa !28, !align !30
  ret ptr %boundary
}

define void @SetRegionBoundary(ptr %boundary) alwaysinline nounwind nofree willreturn memory(write) {
  store ptr %boundary, ptr @region_boundary, !tbaa !28
  ret void
}

define ptr @CurrentRegionBucket() alwaysinline nounwind willreturn memory(none) {
  ret ptr null
}

define ptr @RegionBucket(ptr %bucket, ptr %cell) alwaysinline nounwind willreturn memory(none) {
  ret ptr %bucket
}

define ptr @CaptureBucket(ptr %bucket, ptr %cell) alwaysinline nounwind willreturn memory(none) {
  ret ptr %bucket
}

define ptr @PeekBucket(ptr %boundary) alwaysinline nounwind willreturn memory(none) {
  ret ptr null
}

define hidden align 8 ptr @RegionBoundaryBucket(ptr nocapture readonly %boundary) alwaysinline nounwind willreturn memory(argmem: read) {
  %bucket = load ptr, ptr %boundary, !tbaa !20
  ret ptr %bucket
}

define void @EnterProgramBoundary(ptr %boundary) alwaysinline nounwind nofree willreturn {
  %previous = call ptr @EnterRegionBoundary(ptr %boundary, ptr null)
  ret void
}

define ptr @EnterRegionBoundary(ptr %boundary, ptr %bucket) alwaysinline nounwind nofree willreturn {
  %previous = load ptr, ptr @region_boundary, !tbaa !28, !align !30
  %parent = getelementptr ptr, ptr %boundary, i64 1
  store ptr %previous, ptr %parent, !tbaa !20
  store ptr %boundary, ptr @region_boundary, !tbaa !28
  ret ptr %previous
}

define void @LeaveRegionBoundary(ptr %boundary) alwaysinline nounwind nofree willreturn {
  %previous = call ptr @RegionBoundaryParent(ptr %boundary)
  store ptr %previous, ptr @region_boundary, !tbaa !28
  ret void
}

define void @RegionChanged(ptr %head) alwaysinline nounwind willreturn memory(none) {
  ret void
}

define hidden ptr @ReapBoundary(ptr %boundary) alwaysinline nounwind nofree willreturn {
  %parent = call ptr @RegionBoundaryParent(ptr %boundary)
  ret ptr %parent
}

define noalias nonnull ptr @CreateLocalRegion() alwaysinline willreturn mustprogress nofree nounwind memory(none) allockind("alloc") "alloc-family"="region" {
  ret ptr inttoptr (i64 1 to ptr)
}

define void @RemoveLocalRegion(ptr %handle) alwaysinline nounwind willreturn memory(none) {
  ret void
}

; Bump and GC never reclaim regions at a handler boundary.
define hidden void @BorrowRoot() alwaysinline nounwind memory(none) {
  ret void
}

define hidden ptr @SetPendingBorrow(ptr %node) alwaysinline nounwind memory(none) {
  ret ptr null
}

define hidden ptr @BorrowStart(ptr %body, ptr %cell) alwaysinline nounwind memory(none) {
  ret ptr null
}

define hidden void @BorrowProtect() alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @BorrowReturned(i1 %tracking) alwaysinline nounwind memory(none) {
  ret void
}

define hidden ptr @BorrowEnter(ptr %body) alwaysinline nounwind memory(none) {
  ret ptr null
}

define hidden void @BorrowExit(ptr %record) alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @GuardRegionCell(ptr %cell, ptr %spec, ptr %bindings, i64 %length) alwaysinline nounwind memory(none) {
  ret void
}

define hidden ptr @CreateBorrowedRegion(ptr %spec, ptr %bindings, i64 %length) alwaysinline nounwind memory(none) {
  ret ptr inttoptr (i64 1 to ptr)
}

define hidden void @InitBorrowSpec(ptr %spec, ptr %bindings, i64 %length) alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @GuardRegionCellFromSpec(ptr %cell, ptr %spec) alwaysinline nounwind memory(none) {
  ret void
}

define hidden ptr @CreateRegionFromSpec(ptr %spec) alwaysinline nounwind memory(none) {
  ret ptr inttoptr (i64 1 to ptr)
}

define hidden ptr @CreateTrackedRegion(ptr %bucket, ptr %slot) alwaysinline nounwind {
  ; The handle satisfies the common allocation ABI. These backends have
  ; no region to release or retain across a suspension.
  store ptr null, ptr %slot
  ret ptr inttoptr (i64 1 to ptr)
}

define hidden ptr @TrackRegionCell(ptr %cell, ptr %spec) alwaysinline nounwind {
  %destination = getelementptr ptr, ptr %cell, i64 2
  %cleanup = getelementptr ptr, ptr %cell, i64 3
  store ptr null, ptr %destination
  store ptr null, ptr %cleanup
  ret ptr %cleanup
}

define hidden void @RemoveBorrowedRegion(ptr %region, ptr %spec) alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @HoldLocalRegion(ptr %region) alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @DropLocalRegion(ptr %region) alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @AbandonLocalRegion(ptr %region, ptr %bucket) alwaysinline nounwind memory(none) {
  ret void
}

define hidden void @TryRemoveRegion(ptr %region) alwaysinline nounwind memory(none) {
  ret void
}

define hidden noalias ptr @AllocateBucket(ptr %region, i64 %size) alwaysinline {
  %bucket = call ptr @Allocate(ptr %region, i64 %size)
  ret ptr %bucket
}

define noalias ptr @Allocate(ptr %region, i64 %size) alwaysinline allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc" {
  %current_ptr = call ptr @llvm.threadlocal.address(ptr @current_ptr) memory(none) willreturn nounwind
  %committed_ptr = call ptr @llvm.threadlocal.address(ptr @committed_ptr) memory(none) willreturn nounwind
  %allocation = call noalias ptr @bump_malloc_wrapper(i64 %size, ptr %current_ptr, ptr %committed_ptr) memory(none, argmem: readwrite, inaccessiblemem: readwrite) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
  ret ptr %allocation
}

define i32 @RegionId(ptr %region) alwaysinline speculatable willreturn mustprogress memory(none) {
  ret i32 0
}

define ptr @RegionOf(ptr %fat_ptr) alwaysinline speculatable willreturn mustprogress memory(none, argmem: read, inaccessiblemem: none) {
  ret ptr null
}

!20 = !{!21, !21, i64 0}
!21 = !{!"private", !27, i64 0}
!22 = !{!"coroutine memory"}
!27 = !{!"published memory", !31, i64 0}
!28 = !{!29, !29, i64 0}
!29 = !{!"active frames", !22, i64 0}
!31 = !{!"data memory", !22, i64 0}
!30 = !{i64 8}
