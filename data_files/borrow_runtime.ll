; A handler borrows the regions its suspended caller still owns. BorrowStart
; prepares the record. BorrowProtect publishes it before a stack switch or
; nested capture. A direct return can give the unpublished record back.

; Each record belongs to two doubly linked lists, one for the thread and one
; for its suspended body. The first two i32s form a cleanup bucket. A published
; bucket gets separate storage so the record can be reused.
; Fields 2..6: body, previous/next borrower, previous/next for this body.
; Fields 7..12: source boundary, input array, return route, bucket, length, capacity.
%borrow_node = type { i32, i32, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, i64, i64 }
%input_ref = type { ptr, i64 }

@borrowers = hidden thread_local global ptr null
@pending_inputs = hidden thread_local global ptr null
@borrow_epoch = external hidden thread_local global i64
@empty_region_boundary = external constant { ptr, ptr }

declare noalias ptr @AllocateBucket(ptr, i64)
declare ptr @TakeBorrowRecord(ptr)
declare void @GiveBorrowRecord(ptr, ptr)
declare i64 @RegionGeneration(ptr) alwaysinline willreturn mustprogress nofree nounwind memory(inaccessiblemem: read)
declare ptr @EffectBorrowers(ptr)
declare ptr @EffectRegion(ptr)
declare ptr @EffectRoute(ptr)
declare ptr @CurrentRegionBucket()
declare ptr @CurrentRegionBoundary()
declare ptr @RegionBoundaryBucket(ptr)
declare ptr @RegionBoundaryParent(ptr)
declare noalias ptr @AllocatePinned(ptr, i64)
declare noalias nonnull ptr @CreateBoundRegion(ptr)
declare ptr @ScopedRegionHead(ptr)
declare ptr @ScopedRegionNext(ptr)
declare i1 @RetainInput(ptr, i64)
declare void @ReleaseInput(ptr, i64)
declare void @CollectInputs()
declare void @TryRemoveRegion(ptr)
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1)
declare void @llvm.trap()

; Invocation lifetime

define hidden void @BorrowRoot() alwaysinline {
  store ptr null, ptr @borrowers
  store ptr null, ptr @pending_inputs, !tbaa !20
  ret void
}

define hidden ptr @SetPendingBorrow(ptr %node) alwaysinline {
  %previous = load ptr, ptr @pending_inputs, !tbaa !20
  store ptr %node, ptr @pending_inputs, !tbaa !20
  ret ptr %previous
}

define hidden ptr @BorrowStart(ptr %body, ptr %cell) noinline nounwind nofree {
entry:
  %owner = call ptr @EffectRegion(ptr %body)
  %node = call ptr @TakeBorrowRecord(ptr %owner)
  ; Until a handler creates a local region or saves a return route, its
  ; active record is a unique key. A published cleanup head must outlive reuse.
  %deferred = getelementptr i8, ptr %node, i64 3
  %bucket_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 10
  %saved = load ptr, ptr %bucket_slot
  %fresh = icmp eq ptr %saved, null
  %bucket = select i1 %fresh, ptr %deferred, ptr %saved
  store ptr %bucket, ptr %bucket_slot
  %body_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 2
  store ptr %body, ptr %body_slot
  %pending = getelementptr %borrow_node, ptr %node, i32 0, i32 7
  %origin = call ptr @CurrentRegionBoundary()
  store ptr %origin, ptr %pending
  store ptr %node, ptr @pending_inputs, !tbaa !20
  ret ptr %bucket
}

define hidden void @BorrowProtect() alwaysinline {
  %node = load ptr, ptr @pending_inputs, !tbaa !20
  %empty = icmp eq ptr %node, null
  br i1 %empty, label %exit, label %protect
protect:
  call void @capture_inputs(ptr %node)
  br label %exit
exit:
  ret void
}

define hidden void @BorrowReturned(i1 %tracking) alwaysinline {
  br i1 %tracking, label %close, label %exit
close:
  call void @BorrowCurrent()
  br label %exit
exit:
  ret void
}

define hidden void @BorrowCurrent() noinline {
  %node = load ptr, ptr @pending_inputs, !tbaa !20
  %published = icmp eq ptr %node, null
  br i1 %published, label %close, label %recycle
recycle:
  store ptr null, ptr @pending_inputs, !tbaa !20
  ; A direct return has no saved route. Keep the head with this record
  ; only if both the local and backup lists have drained.
  %slot = getelementptr %borrow_node, ptr %node, i32 0, i32 10
  %head = load ptr, ptr %slot
  %deferred = getelementptr i8, ptr %node, i64 3
  %unused = icmp eq ptr %head, %deferred
  br i1 %unused, label %give, label %inspect
inspect:
  %lists = load i64, ptr %head
  %empty = icmp eq i64 %lists, 0
  %spare = select i1 %empty, ptr %head, ptr null
  store ptr %spare, ptr %slot
  br label %give
give:
  %body_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 2
  %body = load ptr, ptr %body_slot
  %owner = call ptr @EffectRegion(ptr %body)
  store ptr null, ptr %body_slot
  call void @GiveBorrowRecord(ptr %owner, ptr %node)
  ret void
close:
  %boundary = call ptr @CurrentRegionBoundary()
  %bucket = load ptr, ptr %boundary
  call void @BorrowClose(ptr %bucket)
  ret void
}

define hidden ptr @BorrowBucket(ptr %encoded) noinline {
entry:
  %node = getelementptr i8, ptr %encoded, i64 -3
  %slot = getelementptr %borrow_node, ptr %node, i32 0, i32 10
  %saved = load ptr, ptr %slot
  %new = icmp eq ptr %saved, %encoded
  br i1 %new, label %create, label %known
known:
  ret ptr %saved
create:
  %body_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 2
  %body = load ptr, ptr %body_slot
  %owner = call ptr @EffectRegion(ptr %body)
  %bucket = call noalias ptr @AllocateBucket(ptr %owner, i64 8)
  store i64 0, ptr %bucket
  store ptr %bucket, ptr %slot
  ret ptr %bucket
}

; Active borrowers

define internal void @publish_borrow(ptr %body, ptr %node) alwaysinline {
  %previous = getelementptr %borrow_node, ptr %node, i32 0, i32 3
  %next_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 4
  %body_previous = getelementptr %borrow_node, ptr %node, i32 0, i32 5
  %body_next = getelementptr %borrow_node, ptr %node, i32 0, i32 6
  %route = getelementptr %borrow_node, ptr %node, i32 0, i32 9
  %body_head = call ptr @EffectBorrowers(ptr %body)
  %old_body_head = load ptr, ptr %body_head
  %head = load ptr, ptr @borrowers
  %old_epoch = load i64, ptr @borrow_epoch, !tbaa !7, !alias.scope !19
  %epoch = add i64 %old_epoch, 1
  store i64 %epoch, ptr @borrow_epoch, !tbaa !7, !alias.scope !19
  store ptr null, ptr %previous
  store ptr %head, ptr %next_slot
  store ptr null, ptr %body_previous
  store ptr %old_body_head, ptr %body_next
  %input_count = getelementptr %borrow_node, ptr %node, i32 0, i32 11
  store i64 0, ptr %input_count
  store ptr null, ptr %route
  %has_head = icmp ne ptr %head, null
  br i1 %has_head, label %global_link, label %body_check
global_link:
  %head_previous = getelementptr %borrow_node, ptr %head, i32 0, i32 3
  store ptr %node, ptr %head_previous
  br label %body_check
body_check:
  %has_body_head = icmp ne ptr %old_body_head, null
  br i1 %has_body_head, label %body_link, label %publish
body_link:
  %old_previous = getelementptr %borrow_node, ptr %old_body_head, i32 0, i32 5
  store ptr %node, ptr %old_previous
  br label %publish
publish:
  store ptr %node, ptr @borrowers
  store ptr %node, ptr %body_head
  ret void
}

; Closing a region can reach either the separately published bucket or
; the record's own bucket. A resumer always looks up the published key.
define internal ptr @find_borrow(ptr %first, ptr %key, i1 %closing) alwaysinline {
entry:
  br label %loop
loop:
  %node = phi ptr [ %first, %entry ], [ %next, %advance ]
  %empty = icmp eq ptr %node, null
  br i1 %empty, label %done, label %check
check:
  %slot = getelementptr %borrow_node, ptr %node, i32 0, i32 10
  %bucket = load ptr, ptr %slot
  %matches = icmp eq ptr %bucket, %key
  %record = icmp eq ptr %node, %key
  %closing_record = and i1 %closing, %record
  %found = or i1 %matches, %closing_record
  br i1 %found, label %done, label %advance
advance:
  %next_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 4
  %next = load ptr, ptr %next_slot
  br label %loop
done:
  ret ptr %node
}

define hidden void @BorrowClose(ptr nocapture %bucket) noinline {
  %head = load ptr, ptr @borrowers
  %node = call ptr @find_borrow(ptr %head, ptr %bucket, i1 true)
  %absent = icmp eq ptr %node, null
  br i1 %absent, label %exit, label %retire
retire:
  call void @BorrowRetire(ptr %node)
  br label %exit
exit:
  ret void
}

; Coroutine calls register at the same boundary as their saved caller state.
define hidden ptr @BorrowEnter(ptr %task) alwaysinline {
entry:
  %boundary = call ptr @CurrentRegionBoundary()
  %parent_slot = getelementptr ptr, ptr %boundary, i64 1
  %encoded = load ptr, ptr %parent_slot, !tbaa !3
  %bits = ptrtoint ptr %encoded to i64
  %tag = and i64 %bits, 3
  %untracked = icmp eq i64 %tag, 1
  br i1 %untracked, label %exit, label %active
active:
  call void @BorrowProtect()
  %first = load ptr, ptr @borrowers
  %none = icmp eq ptr %first, null
  br i1 %none, label %exit, label %lookup
lookup:
  %node = call ptr @borrow_enter(ptr %task, ptr %first)
  ret ptr %node
exit:
  ret ptr null
}

define hidden ptr @borrow_enter(ptr %task, ptr %first) noinline {
start:
  %top = call ptr @CurrentRegionBoundary()
  br label %boundary
boundary:
  %current = phi ptr [ %top, %start ], [ %parent, %advance_boundary ]
  %end = icmp eq ptr %current, @empty_region_boundary
  br i1 %end, label %exit, label %kind
kind:
  %parent_slot = getelementptr ptr, ptr %current, i64 1
  %encoded = load ptr, ptr %parent_slot, !tbaa !3
  %bits = ptrtoint ptr %encoded to i64
  %tag = and i64 %bits, 1
  %handler = icmp ne i64 %tag, 0
  br i1 %handler, label %lookup, label %advance_boundary
advance_boundary:
  %parent = call ptr @RegionBoundaryParent(ptr %current)
  br label %boundary
lookup:
  %tracked = and i64 %bits, 2
  %has_record = icmp ne i64 %tracked, 0
  br i1 %has_record, label %bucket_lookup, label %exit
bucket_lookup:
  %bucket = call ptr @RegionBoundaryBucket(ptr %current)
  %node = call ptr @find_borrow(ptr %first, ptr %bucket, i1 false)
  %absent = icmp eq ptr %node, null
  br i1 %absent, label %exit, label %record
record:
  %route = call ptr @EffectRoute(ptr %task)
  %destination = getelementptr %borrow_node, ptr %node, i32 0, i32 9
  store ptr %route, ptr %destination
  ret ptr %node
exit:
  ret ptr null
}

define hidden void @BorrowExit(ptr %node) alwaysinline {
  %present = icmp ne ptr %node, null
  br i1 %present, label %clear, label %exit
clear:
  %route = getelementptr %borrow_node, ptr %node, i32 0, i32 9
  store ptr null, ptr %route
  br label %exit
exit:
  ret void
}

; Aborting can discard several borrowers through the same return route.
; Retirement may unlink other records, so restart from the live head.
define hidden void @BorrowAbort(ptr nocapture %bucket) noinline {
entry:
  br label %restart
restart:
  %head = load ptr, ptr @borrowers
  br label %search
search:
  %node = phi ptr [ %head, %restart ], [ %next, %advance ]
  %empty = icmp eq ptr %node, null
  br i1 %empty, label %exit, label %check
check:
  %route_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 9
  %route = load ptr, ptr %route_slot
  %matches = icmp eq ptr %route, %bucket
  %has_route = icmp ne ptr %route, null
  %waiting = and i1 %matches, %has_route
  %bucket_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 10
  %captured = load ptr, ptr %bucket_slot
  %current = icmp eq ptr %captured, %bucket
  %abandoned = or i1 %waiting, %current
  br i1 %abandoned, label %retire, label %advance
advance:
  %slot = getelementptr %borrow_node, ptr %node, i32 0, i32 4
  %next = load ptr, ptr %slot
  br label %search
retire:
  call void @BorrowRetire(ptr %node)
  br label %restart
exit:
  ret void
}

define hidden void @BorrowRetire(ptr %node) alwaysinline {
entry:
  %body_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 2
  %body = load ptr, ptr %body_slot
  %active = icmp ne ptr %body, null
  br i1 %active, label %unlink, label %exit
unlink:
  %previous_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 3
  %next_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 4
  %previous = load ptr, ptr %previous_slot
  %next = load ptr, ptr %next_slot
  %first = icmp eq ptr %previous, null
  br i1 %first, label %global_head, label %global_middle
global_head:
  store ptr %next, ptr @borrowers
  br label %global_after
global_middle:
  %previous_next = getelementptr %borrow_node, ptr %previous, i32 0, i32 4
  store ptr %next, ptr %previous_next
  br label %global_after
global_after:
  %has_next = icmp ne ptr %next, null
  br i1 %has_next, label %global_back, label %body_unlink
global_back:
  %next_previous = getelementptr %borrow_node, ptr %next, i32 0, i32 3
  store ptr %previous, ptr %next_previous
  br label %body_unlink
body_unlink:
  %body_previous_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 5
  %body_next_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 6
  %body_previous = load ptr, ptr %body_previous_slot
  %body_next = load ptr, ptr %body_next_slot
  %body_first = icmp eq ptr %body_previous, null
  br i1 %body_first, label %body_head, label %body_middle
body_head:
  %head_slot = call ptr @EffectBorrowers(ptr %body)
  store ptr %body_next, ptr %head_slot
  br label %body_after
body_middle:
  %previous_body_next = getelementptr %borrow_node, ptr %body_previous, i32 0, i32 6
  store ptr %body_next, ptr %previous_body_next
  br label %body_after
body_after:
  %has_body_next = icmp ne ptr %body_next, null
  br i1 %has_body_next, label %body_back, label %drain
body_back:
  %next_body_previous = getelementptr %borrow_node, ptr %body_next, i32 0, i32 5
  store ptr %body_previous, ptr %next_body_previous
  br label %drain
drain:
  %owner = call ptr @EffectRegion(ptr %body)
  ; A saved return route can still identify this head after retirement.
  %bucket_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 10
  store ptr null, ptr %bucket_slot
  store ptr null, ptr %body_slot
  call void @release_inputs(ptr %node)
  call void @GiveBorrowRecord(ptr %owner, ptr %node)
  call void @CollectInputs()
  br label %exit
exit:
  ret void
}

; Input references

; A capture inventories live regions through cleanup metadata, never user data
; or native frame contents. The reference array is reused with its invocation.
define internal void @capture_inputs(ptr %node) noinline {
entry:
  store ptr null, ptr @pending_inputs, !tbaa !20
  %pending = getelementptr %borrow_node, ptr %node, i32 0, i32 7
  %top = load ptr, ptr %pending
  %body_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 2
  %body = load ptr, ptr %body_slot
  call void @publish_borrow(ptr %body, ptr %node)
  %owner = call ptr @EffectRegion(ptr %body)
  %epoch = load i64, ptr @borrow_epoch, !tbaa !7, !alias.scope !19
  %target = call ptr @EffectRoute(ptr %body)
  br label %scope
scope:
  %boundary = phi ptr [ %top, %entry ], [ %parent, %advance ]
  %empty = icmp eq ptr %boundary, @empty_region_boundary
  br i1 %empty, label %missing, label %bucket
bucket:
  %head = call ptr @RegionBoundaryBucket(ptr %boundary)
  %first = call ptr @ScopedRegionHead(ptr %head)
  br label %regions
regions:
  %region = phi ptr [ %first, %bucket ], [ %next, %retain ]
  %end = icmp eq ptr %region, null
  br i1 %end, label %invocation, label %retain
retain:
  %next = call ptr @ScopedRegionNext(ptr %region)
  call void @capture_input(ptr %node, ptr %region, ptr %owner, i64 %epoch)
  br label %regions
invocation:
  %encoded_slot = getelementptr ptr, ptr %boundary, i64 1
  %encoded = load ptr, ptr %encoded_slot
  %bits = ptrtoint ptr %encoded to i64
  %tag = and i64 %bits, 3
  %borrowed = icmp eq i64 %tag, 3
  br i1 %borrowed, label %head_node, label %done
head_node:
  %start = load ptr, ptr @borrowers
  %candidate = call ptr @find_borrow(ptr %start, ptr %head, i1 false)
  %absent = icmp eq ptr %candidate, null
  br i1 %absent, label %done, label %inherit
inherit:
  call void @inherit_inputs(ptr %node, ptr %candidate, ptr %owner, i64 %epoch)
  br label %done
done:
  %at_target = icmp eq ptr %head, %target
  br i1 %at_target, label %exit, label %advance
advance:
  %parent = call ptr @RegionBoundaryParent(ptr %boundary)
  br label %scope
missing:
  call void @llvm.trap()
  unreachable
exit:
  ret void
}

define internal void @capture_input(ptr %node, ptr %region, ptr %owner, i64 %epoch) alwaysinline {
entry:
  %same = icmp eq ptr %region, %owner
  %absent = icmp eq ptr %region, null
  %skip = or i1 %same, %absent
  br i1 %skip, label %exit, label %retain
retain:
  %fresh = call i1 @RetainInput(ptr %region, i64 %epoch)
  br i1 %fresh, label %append, label %exit
append:
  %array_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 8
  %count_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 11
  %capacity_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 12
  %array = load ptr, ptr %array_slot
  %count = load i64, ptr %count_slot
  %capacity = load i64, ptr %capacity_slot
  %full = icmp eq i64 %count, %capacity
  br i1 %full, label %grow, label %store
grow:
  %small = icmp eq i64 %capacity, 0
  %doubled = shl i64 %capacity, 1
  %larger = select i1 %small, i64 8, i64 %doubled
  %bytes = shl i64 %larger, 4
  %new_array = call noalias ptr @AllocatePinned(ptr %owner, i64 %bytes)
  %used = shl i64 %count, 4
  call void @llvm.memcpy.p0.p0.i64(ptr %new_array, ptr %array, i64 %used, i1 false)
  store ptr %new_array, ptr %array_slot
  store i64 %larger, ptr %capacity_slot
  br label %store
store:
  %storage = phi ptr [ %array, %append ], [ %new_array, %grow ]
  %element = getelementptr %input_ref, ptr %storage, i64 %count
  %generation_slot = getelementptr %input_ref, ptr %element, i32 0, i32 1
  %generation = call i64 @RegionGeneration(ptr %region)
  store ptr %region, ptr %element
  store i64 %generation, ptr %generation_slot
  %length = add i64 %count, 1
  store i64 %length, ptr %count_slot
  br label %exit
exit:
  ret void
}

define linkonce_odr hidden void @inherit_inputs(ptr %node, ptr %source, ptr %owner, i64 %epoch) noinline {
entry:
  %array_slot = getelementptr %borrow_node, ptr %source, i32 0, i32 8
  %count_slot = getelementptr %borrow_node, ptr %source, i32 0, i32 11
  %array = load ptr, ptr %array_slot
  %count = load i64, ptr %count_slot
  br label %loop
loop:
  %index = phi i64 [ 0, %entry ], [ %next, %advance ]
  %more = icmp ult i64 %index, %count
  br i1 %more, label %check, label %exit
check:
  %element = getelementptr %input_ref, ptr %array, i64 %index
  %generation_slot = getelementptr %input_ref, ptr %element, i32 0, i32 1
  %region = load ptr, ptr %element
  %expected = load i64, ptr %generation_slot
  %generation = call i64 @RegionGeneration(ptr %region)
  %alive = icmp eq i64 %generation, %expected
  br i1 %alive, label %copy, label %advance
copy:
  call void @capture_input(ptr %node, ptr %region, ptr %owner, i64 %epoch)
  br label %advance
advance:
  %next = add i64 %index, 1
  br label %loop
exit:
  ret void
}

define linkonce_odr hidden void @release_inputs(ptr %node) noinline {
entry:
  %array_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 8
  %count_slot = getelementptr %borrow_node, ptr %node, i32 0, i32 11
  %array = load ptr, ptr %array_slot
  %count = load i64, ptr %count_slot
  store i64 0, ptr %count_slot
  br label %loop
loop:
  %index = phi i64 [ 0, %entry ], [ %next, %release ]
  %more = icmp ult i64 %index, %count
  br i1 %more, label %release, label %exit
release:
  %element = getelementptr %input_ref, ptr %array, i64 %index
  %generation_slot = getelementptr %input_ref, ptr %element, i32 0, i32 1
  %region = load ptr, ptr %element
  %generation = load i64, ptr %generation_slot
  call void @ReleaseInput(ptr %region, i64 %generation)
  %next = add i64 %index, 1
  br label %loop
exit:
  ret void
}

; Region destinations supplied by compiled code

define hidden void @GuardRegionCell(ptr %cell, ptr %spec, ptr %bindings, i64 %length) alwaysinline {
  %destination_slot = getelementptr ptr, ptr %cell, i64 1
  %destination = load ptr, ptr %destination_slot
  store ptr %destination, ptr %spec, !tbaa !12
  ret void
}

; The spec already holds the destination. Retention happens at suspension.
define hidden void @GuardRegionCellFromSpec(ptr %cell, ptr %spec) alwaysinline {
  ret void
}

define hidden noalias nonnull ptr @CreateBorrowedRegion(ptr %spec, ptr %bindings, i64 %length) alwaysinline {
  call void @InitBorrowSpec(ptr %spec, ptr %bindings, i64 %length)
  %region = call ptr @CreateRegionFromSpec(ptr %spec)
  ret ptr %region
}

define hidden void @InitBorrowSpec(ptr %spec, ptr %bindings, i64 %length) alwaysinline {
  %boundary = call ptr @CurrentRegionBucket()
  store ptr %boundary, ptr %spec, !tbaa !12
  ret void
}

define hidden noalias nonnull ptr @CreateRegionFromSpec(ptr %spec) alwaysinline {
  %bucket = load ptr, ptr %spec, !tbaa !12
  %region = call noalias nonnull ptr @CreateBoundRegion(ptr %bucket), !tbaa !10
  ret ptr %region
}

; Empty allocations leave their private cleanup slots null. Keep this test visible
; to LLVM; surviving regions use the actual retention count in TryRemoveRegion.
define hidden void @RemoveBorrowedRegion(ptr %region, ptr nocapture readonly %spec) alwaysinline {
entry:
  %absent = icmp eq ptr %region, null
  br i1 %absent, label %exit, label %check
check:
  call void @TryRemoveRegion(ptr %region), !tbaa !16
  br label %exit
exit:
  ret void
}

; Alias metadata

!0 = !{!"coroutine memory"}
!1 = !{!"published memory", !4, i64 0}
!2 = !{!"private", !1, i64 0}
!3 = !{!2, !2, i64 0}
!4 = !{!"data memory", !0, i64 0}
!5 = !{!"active frames", !0, i64 0}
; Resumption fences clobber the clock; allocation and reclamation do not advance it.
!6 = !{!"borrow clock", !5, i64 0}
!7 = !{!6, !6, i64 0}
!8 = !{!4, !4, i64 0}
; Reclamation consults body cells and reader records, not the fixed installation identities.
!10 = !{!1, !1, i64 0}
!11 = !{!"borrow specification", !1, i64 0}
!12 = !{!11, !11, i64 0}
!15 = !{!"region registration", !1, i64 0}
!16 = !{!15, !15, i64 0}
; Buffer copies exclude this storage scope. Runtime counters, like object fields,
; are outside buffer payloads even when an allocation is promoted to the stack.
!17 = !{!"PaulTalk storage classes"}
!18 = !{!"object fields", !17}
!19 = !{!18}
!20 = !{!21, !21, i64 0}
; A pending capture lives only inside the current handler invocation. It is
; resolved before switching stacks, unlike the list of active borrowers.
!21 = !{!"pending inputs", !0, i64 0}
