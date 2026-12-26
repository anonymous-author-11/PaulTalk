; Stack slices. Each side owns its return point. A parked computation
; saves the bytes from its SP up to the delimiter. Its caller saves only
; the part of its own stack displaced by restoring those bytes.
source_filename = "runtime/coro_runtime.ll"

%Block = type { ptr, i64, i64 }
%Checkpoint = type { ptr, ptr, ptr, %Block }
; A displaced caller adds one pointer to its list of live return links.
%Caller = type { %Checkpoint, ptr }
; point, limit, owner, caller, offer, cleanup head and limit, boundary,
; borrowers, launch mode / binding / typed state, start, entry / home / parent boundary,
; captured bindings / enclosing task (self for a recyclable root)
%Task = type { %Checkpoint, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr }
; value, parent, return point, boundary, task, cleanup limit
%Binding = type { ptr, ptr, ptr, ptr, ptr, ptr }
; Deferred calls have a prefix before the checkpoint. The idle list uses
; the first two words as links and preserves the argument capacity.
%Call = type { ptr, ptr, i64, ptr }
; An immutable handler path has one cached extension per prefix. Each live
; call and each extension owns a reference to its prefix. Cache links are weak.
%Capture = type { ptr, ptr, i64, i32, i1, { ptr, ptr, i64, i32, i32 } }
; A registered cleanup head followed by the capacity and private bindings.
%Route = type { i64, i64, [0 x %Binding] }
%Resource = type { ptr, ptr, ptr, ptr, ptr, i64, i32, i32 }
%State = type { ptr, ptr, i8, i8, ptr }

@coroutine_home = weak hidden constant i64 0
@empty_region_boundary = external constant { ptr, ptr }
@empty_region_frame = external constant [3 x ptr]
@output_region_frame = dso_local thread_local global ptr @empty_region_frame
@borrow_epoch = hidden thread_local global i64 0
@slice_handlers = hidden thread_local global ptr null
@slice_resources = hidden thread_local global ptr null
@slice_current = hidden thread_local global ptr null
@slice_uncaught = hidden thread_local global { %State, { ptr, ptr, i64, i32, i32 }, { ptr, ptr, i64, i32, i32 }, ptr, ptr } zeroinitializer
@resuming = hidden thread_local global ptr null
@unwind_to = hidden thread_local global ptr null
@offered = hidden thread_local global ptr null
@tail_method = hidden thread_local global ptr null
@slice_landing = hidden thread_local global ptr null
@slice_reply = hidden thread_local global { ptr, i192 } zeroinitializer
@slice_absent = hidden constant %Binding zeroinitializer, align 8
@defaults = internal constant [2 x ptr] [ptr @slice_absent, ptr @slice_absent]

declare ptr @llvm.localaddress()
declare ptr @llvm.addressofreturnaddress()
declare ptr @llvm.stacksave.p0()
declare ptr @llvm.ptrmask.p0.i64(ptr, i64)
declare i32 @llvm.eh.sjlj.setjmp(ptr nocapture) nounwind
declare void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24)) noreturn nounwind
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1 immarg)
declare void @report_uncaught() noreturn
declare void @exit(i32) noreturn
declare noalias ptr @Allocate(ptr nocapture nofree, i64) nofree nounwind willreturn
    memory(argmem: readwrite, inaccessiblemem: readwrite)
    allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
declare noalias nonnull ptr @CreateTrackedRegion(ptr, ptr nocapture writeonly)
declare void @ReserveStackImage(ptr, ptr, i64)
declare void @RecycleStackImage(ptr, ptr, i64)
declare ptr @CoroStorage(ptr)
declare ptr @TakeCall(ptr, i64)
declare void @GiveCall(ptr, ptr)
declare noalias ptr @AllocatePinned(ptr, i64)
declare ptr @CurrentRegionBoundary()
declare ptr @CurrentRegionBucket()
declare ptr @RegionBoundaryBucket(ptr)
declare ptr @MaterializeRegion(ptr, ptr)
declare ptr @RegionBucket(ptr, ptr)
declare noalias ptr @AllocateBucket(ptr, i64)
declare ptr @CaptureBucket(ptr, ptr)
declare ptr @ReapBoundary(ptr)
declare void @ReapRegions(ptr)
declare void @SetRegionBoundary(ptr)
declare void @EnterProgramBoundary(ptr)
declare ptr @EnterRegionBoundary(ptr, ptr)
declare void @LeaveRegionBoundary(ptr)
declare void @TryRemoveRegion(ptr)
declare void @DropLocalRegion(ptr)
declare void @AbandonLocalRegion(ptr, ptr)
declare ptr @BorrowStart(ptr, ptr)
declare void @BorrowReturned(i1)
declare void @BorrowProtect()
declare ptr @SetPendingBorrow(ptr)
declare ptr @BorrowEnter(ptr)
declare void @BorrowExit(ptr)
declare void @KeepAlive(i64)

define internal ptr @reserve(ptr %owner, ptr %block, i64 %bytes) alwaysinline {
  %capacity = getelementptr %Block, ptr %block, i32 0, i32 2
  %room = load i64, ptr %capacity
  %fits = icmp ule i64 %bytes, %room
  br i1 %fits, label %ready, label %grow
grow:
  call void @recycle(ptr %owner, ptr %block)
  store %Block zeroinitializer, ptr %block
  call void @ReserveStackImage(ptr %owner, ptr %block, i64 %bytes)
  %reuse = load ptr, ptr %block
  %empty = icmp eq ptr %reuse, null
  br i1 %empty, label %allocate, label %ready
allocate:
  ; probe snapshot %bytes
  %new = call ptr @Allocate(ptr %owner, i64 %bytes)
  store i64 %bytes, ptr %capacity
  store ptr %new, ptr %block
  br label %ready
ready:
  %result = load ptr, ptr %block
  ret ptr %result
}

define internal void @recycle(ptr %owner, ptr %block) alwaysinline {
  %data = load ptr, ptr %block
  %empty = icmp eq ptr %data, null
  br i1 %empty, label %done, label %give
give:
  %slot = getelementptr %Block, ptr %block, i32 0, i32 2
  %size = load i64, ptr %slot
  call void @RecycleStackImage(ptr %owner, ptr %data, i64 %size)
  br label %done
done:
  ret void
}

define internal i1 @checkpoint(ptr %point, ptr %sp) alwaysinline "frame-pointer"="all" {
  %frame = call ptr @llvm.localaddress()
  %stack = getelementptr %Checkpoint, ptr %point, i32 0, i32 2
  store ptr %frame, ptr %point, !tbaa !4
  store ptr %sp, ptr %stack, !tbaa !4
  %code = call i32 @llvm.eh.sjlj.setjmp(ptr nocapture %point) memory(argmem: write), !tbaa !3
  %first = icmp eq i32 %code, 0
  br i1 %first, label %initial, label %resumed, !prof !5
initial:
  ret i1 true
resumed:
  ; The other side writes the waiting checkpoint before jumping back.
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture %point) memory(argmem: write), !tbaa !7
  ; A transfer clears the active frames. The resumed edge must reinstall
  ; them even if the saved pointers matched the globals before setjmp.
  call void asm sideeffect "", "~{memory}"() memory(write), !tbaa !12
  ret i1 false
}

define internal i64 @distance(ptr %end, ptr %start) alwaysinline nounwind willreturn memory(none) {
  %a = ptrtoint ptr %end to i64
  %b = ptrtoint ptr %start to i64
  %bytes = sub i64 %a, %b
  ret i64 %bytes
}

define internal void @copy_out(ptr %point, ptr %image, i64 %bytes) alwaysinline {
  %stack = getelementptr %Checkpoint, ptr %point, i32 0, i32 2
  %sp = load ptr, ptr %stack
  %data = getelementptr %Checkpoint, ptr %point, i32 0, i32 3
  %length = getelementptr %Block, ptr %data, i32 0, i32 1
  store ptr %image, ptr %data
  store i64 %bytes, ptr %length
  ; probe stack_save %bytes
  call void @llvm.memcpy.p0.p0.i64(ptr %image, ptr %sp, i64 %bytes, i1 false)
  ret void
}

define hidden void @slice_restore(ptr %point) noinline noreturn {
  %stack = getelementptr %Checkpoint, ptr %point, i32 0, i32 2
  %sp = load ptr, ptr %stack
  %here = call ptr @llvm.stacksave.p0()
  %gap = call i64 @distance(ptr %here, ptr %sp)
  %below = icmp ult ptr %sp, %here
  %space = select i1 %below, i64 %gap, i64 0
  %extent = add i64 %space, 1
  %floor = alloca i8, i64 %extent
  store volatile i8 0, ptr %floor
  notail call void @copy_in(ptr %point, ptr %sp)
  unreachable
}

define internal void @copy_in(ptr %point, ptr %sp) noinline noreturn {
  %data = getelementptr %Checkpoint, ptr %point, i32 0, i32 3
  %length = getelementptr %Block, ptr %data, i32 0, i32 1
  %image = load ptr, ptr %data
  %bytes = load i64, ptr %length
  ; A resident checkpoint can itself lie in the saved slice. Its caller
  ; was installed after suspension, so retain that link across restoration.
  %offset = call i64 @distance(ptr %point, ptr %sp)
  %inside = icmp ult i64 %offset, %bytes
  br i1 %inside, label %update, label %restore
update:
  %slot = getelementptr %Task, ptr %point, i32 0, i32 3
  %caller = load ptr, ptr %slot
  %saved = getelementptr i8, ptr %image, i64 %offset
  %dest = getelementptr %Task, ptr %saved, i32 0, i32 3
  store ptr %caller, ptr %dest
  br label %restore
restore:
  ; probe stack_restore %bytes
  call void @llvm.memcpy.p0.p0.i64(ptr %sp, ptr %image, i64 %bytes, i1 false)
  call void @llvm.eh.sjlj.longjmp(ptr nocapture %point) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}

; An outer handler can be resumed again while the inner handler is waiting.
; Its latest return address must survive the stack restore. Link just those
; slots through the bytes in the saved copy which we will replace anyway.
define internal ptr @return_links(ptr %floor, ptr %high, ptr %own, ptr %sp, ptr %image) noinline {
  %first = call ptr @CurrentRegionBoundary()
  br label %next
next:
  %link = phi ptr [ %first, %0 ], [ %parent, %advance ]
  %head = phi ptr [ null, %0 ], [ %list, %advance ]
  %done = icmp eq ptr %link, @empty_region_boundary
  %nil = icmp eq ptr %link, null
  %end = or i1 %done, %nil
  br i1 %end, label %exit, label %step
step:
  %slot = getelementptr ptr, ptr %link, i64 1
  %raw = load ptr, ptr %slot
  %bits = ptrtoint ptr %raw to i64
  %tag = and i64 %bits, 4
  %stack = icmp ne i64 %tag, 0
  %task = call ptr @llvm.ptrmask.p0.i64(ptr %raw, i64 -8)
  %within = icmp uge ptr %task, %floor
  %address = getelementptr %Task, ptr %task, i32 0, i32 3
  %below = icmp ult ptr %address, %high
  %inside = and i1 %within, %below
  %other = icmp ne ptr %task, %own
  %outer = and i1 %stack, %other
  %live = and i1 %outer, %inside
  br i1 %live, label %save, label %advance
save:
  %offset = call i64 @distance(ptr %address, ptr %sp)
  %copy = getelementptr i8, ptr %image, i64 %offset
  store ptr %head, ptr %copy
  br label %advance
advance:
  %list = phi ptr [ %head, %step ], [ %address, %save ]
  %parent = call ptr @RegionBoundaryParent(ptr %link)
  br label %next
exit:
  ret ptr %head
}

define hidden void @restore_caller(ptr %saved) noinline noreturn {
  %start = getelementptr %Checkpoint, ptr %saved, i32 0, i32 2
  %sp = load ptr, ptr %start
  %image = getelementptr %Caller, ptr %saved, i32 1
  %head = getelementptr %Caller, ptr %saved, i32 0, i32 1
  %first = load ptr, ptr %head
  br label %next
next:
  %slot = phi ptr [ %first, %0 ], [ %previous, %copy ]
  %done = icmp eq ptr %slot, null
  br i1 %done, label %restore, label %copy
copy:
  %offset = call i64 @distance(ptr %slot, ptr %sp)
  %dest = getelementptr i8, ptr %image, i64 %offset
  %previous = load ptr, ptr %dest
  %current = load ptr, ptr %slot
  store ptr %current, ptr %dest
  br label %next
restore:
  ; measure %length_ptr = getelementptr %Checkpoint, ptr %saved, i32 0, i32 3, i32 1
  ; measure %length_read = load i64, ptr %length_ptr
  ; probe caller_restore %length_read
  call void @slice_restore(ptr %saved), !tbaa !7
  unreachable
}

define hidden ptr @slice_protect(ptr %caller, ptr %sp, ptr %top, ptr %region, ptr %floor, ptr %task) noinline {
  %bytes = call i64 @distance(ptr %top, ptr %sp)
  %header = ptrtoint ptr getelementptr (%Checkpoint, ptr null, i32 1) to i64
  %size = ptrtoint ptr getelementptr (%Caller, ptr null, i32 1) to i64
  %total = add i64 %size, %bytes
  %slot = getelementptr %Checkpoint, ptr %caller, i32 0, i32 3
  store %Block zeroinitializer, ptr %slot
  %backup = call ptr @reserve(ptr %region, ptr %slot, i64 %total)
  %image = getelementptr %Caller, ptr %backup, i32 1
  call void @llvm.memcpy.p0.p0.i64(ptr %backup, ptr %caller, i64 %header, i1 false)
  ; probe caller_save %bytes
  call void @copy_out(ptr %backup, ptr %image, i64 %bytes)
  %links = call ptr @return_links(ptr %floor, ptr %top, ptr %task, ptr %sp, ptr %image)
  %head = getelementptr %Caller, ptr %backup, i32 0, i32 1
  store ptr %links, ptr %head
  ret ptr %backup
}

define internal ptr @limit(ptr %sp) alwaysinline nounwind willreturn memory(none) {
  %home = load i64, ptr @coroutine_home
  %end = getelementptr i8, ptr %sp, i64 %home
  ret ptr %end
}

; The low bit marks a checkpoint stored beside a displaced caller image.
; A lexical delimiter has just the three native words.
define internal void @detach() alwaysinline {
  store ptr null, ptr @slice_handlers, !tbaa !12
  store ptr @empty_region_frame, ptr @output_region_frame, !tbaa !12
  call void @SetRegionBoundary(ptr @empty_region_boundary)
  ret void
}

define internal void @jump(ptr %point) alwaysinline noreturn {
  call void @detach()
  %terminal = icmp eq ptr %point, null
  br i1 %terminal, label %exit, label %resume
exit:
  call void @exit(i32 0)
  unreachable
resume:
  %bits = ptrtoint ptr %point to i64
  %copied = trunc i64 %bits to i1
  br i1 %copied, label %copy, label %direct
copy:
  %saved = getelementptr i8, ptr %point, i64 -1
  call void @restore_caller(ptr %saved), !tbaa !7
  unreachable
direct:
  call void @llvm.eh.sjlj.longjmp(ptr nocapture %point) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}

define hidden void @slice_park(ptr %task) noinline {
  call void @BorrowProtect()
  %limit = getelementptr %Task, ptr %task, i32 0, i32 1
  %top = load ptr, ptr %limit, !tbaa !17
  %start = getelementptr ptr, ptr %task, i64 2
  %sp = load ptr, ptr %start
  %size = call i64 @distance(ptr %top, ptr %sp)
  %owner = call ptr @EffectRegion(ptr %task)
  %slot = getelementptr %Checkpoint, ptr %task, i32 0, i32 3
  %image = call ptr @reserve(ptr %owner, ptr %slot, i64 %size)
  ; probe job_save %size
  call void @copy_out(ptr %task, ptr %image, i64 %size)
  ret void
}

; A scope can return while its own frame is parked. Include incoming
; arguments in the caller's outgoing argument area.
define internal ptr @frame_end() alwaysinline {
  %return = call ptr @llvm.addressofreturnaddress() memory(none)
  %above = getelementptr ptr, ptr %return, i64 1
  %limit = call ptr @limit(ptr %above)
  ret ptr %limit
}

; The two frontends pass the same binding and allocation frames.
define ptr @SetOutputRegionFrame(ptr %frame) alwaysinline {
  %previous = load ptr, ptr @output_region_frame, !tbaa !12
  store ptr %frame, ptr @output_region_frame, !tbaa !12
  ret ptr %previous
}

define void @RestoreOutputRegionFrame(ptr %frame) alwaysinline {
  store ptr %frame, ptr @output_region_frame, !tbaa !12
  ret void
}

define ptr @OutputRegionSlot(i32 %index) alwaysinline {
  %frame = load ptr, ptr @output_region_frame, !tbaa !12
  %array = load ptr, ptr %frame
  %bits = ptrtoint ptr %array to i64
  %uniform = trunc i64 %bits to i1
  %table = call ptr @llvm.ptrmask.p0.i64(ptr %array, i64 -2)
  %i = select i1 %uniform, i32 0, i32 %index
  %slot = getelementptr ptr, ptr %table, i32 %i
  %value = load ptr, ptr %slot
  ret ptr %value
}

define void @InitRegionCell(ptr %cell, ptr %handle) alwaysinline {
  %missing = icmp eq ptr %handle, null
  br i1 %missing, label %lazy, label %ready
lazy:
  %bucket = call ptr @CurrentRegionBucket()
  br label %ready
ready:
  %owner = phi ptr [ null, %0 ], [ %bucket, %lazy ]
  %slot = getelementptr ptr, ptr %cell, i64 1
  store ptr %handle, ptr %cell
  store ptr %owner, ptr %slot
  ret void
}

define hidden void @InitEffectSlot(ptr %frame, i32 %i, ptr %binding) alwaysinline {
  %slot = getelementptr ptr, ptr %frame, i32 %i
  %empty = icmp eq ptr %binding, null
  %value = select i1 %empty, ptr @slice_absent, ptr %binding
  store ptr %value, ptr %slot
  ret void
}

define hidden ptr @SetEffectFrame(ptr %frame) alwaysinline {
  %old = load ptr, ptr @slice_handlers, !tbaa !12
  store ptr %frame, ptr @slice_handlers, !tbaa !12
  ret ptr %old
}

define hidden ptr @EffectBinding(i32 %i) alwaysinline {
  %frame = load ptr, ptr @slice_handlers, !tbaa !12
  %slot = getelementptr ptr, ptr %frame, i32 %i
  %binding = load ptr, ptr %slot
  ret ptr %binding
}

define hidden ptr @EffectValue(ptr %binding) alwaysinline {
  %value = load ptr, ptr %binding, !tbaa !17
  ret ptr %value
}

define hidden ptr @EffectParent(ptr %binding) alwaysinline {
  %slot = getelementptr ptr, ptr %binding, i64 1
  %raw = load ptr, ptr %slot, !tbaa !17
  %bits = ptrtoint ptr %raw to i64
  %base = and i64 %bits, -2
  %parent = inttoptr i64 %base to ptr
  %absent = icmp eq ptr %parent, @slice_absent
  %result = select i1 %absent, ptr null, ptr %parent
  ret ptr %result
}

define hidden ptr @EffectBoundary(ptr %binding) alwaysinline {
  %slot = getelementptr ptr, ptr %binding, i64 3
  %link = load ptr, ptr %slot, !tbaa !17
  ret ptr %link
}

define hidden i1 @BorrowBinding(ptr %binding) alwaysinline {
  %missing = icmp eq ptr %binding, null
  %base = select i1 %missing, ptr @slice_absent, ptr %binding
  %slot = getelementptr ptr, ptr %base, i64 1
  %value = load ptr, ptr %slot, !tbaa !17
  %bits = ptrtoint ptr %value to i64
  %tag = trunc i64 %bits to i1
  %exists = icmp ne ptr %value, @slice_absent
  %borrow = and i1 %exists, %tag
  ret i1 %borrow
}

define hidden i1 @BorrowScope(ptr %binding) alwaysinline {
  %here = call ptr @CurrentRegionBoundary()
  %there = call ptr @EffectBoundary(ptr %binding)
  %crosses = icmp ne ptr %here, %there
  ret i1 %crosses
}

; Bits 0 and 1 distinguish installations and handler calls. Bit 2 marks a
; stack-resident handler. Its parent link goes through the task so the copy
; can exclude the return record without changing the size of the boundary.
define hidden ptr @RegionBoundaryParent(ptr %link) alwaysinline {
  %slot = getelementptr ptr, ptr %link, i64 1
  %raw = load ptr, ptr %slot
  %parent = call ptr @llvm.ptrmask.p0.i64(ptr %raw, i64 -8)
  %bits = ptrtoint ptr %raw to i64
  %tag = and i64 %bits, 4
  %direct = icmp eq i64 %tag, 0
  br i1 %direct, label %done, label %stack
stack:
  %prior = getelementptr %Task, ptr %parent, i32 0, i32 11
  %outer = load ptr, ptr %prior, !tbaa !17
  ret ptr %outer
done:
  ret ptr %parent
}

define void @ReapToBoundary(ptr %limit) noinline {
  %start = call ptr @CurrentRegionBoundary()
  br label %test
test:
  %link = phi ptr [ %start, %0 ], [ %next, %step ]
  %done = icmp eq ptr %link, %limit
  br i1 %done, label %end, label %step
step:
  %next = call ptr @ReapBoundary(ptr %link)
  br label %test
end:
  call void @SetRegionBoundary(ptr %link)
  ret void
}

define hidden void @EnterHandlerBoundary(ptr %link) alwaysinline {
  %bucket = getelementptr ptr, ptr %link, i64 2
  %outer = call ptr @EnterRegionBoundary(ptr %link, ptr %bucket)
  %tag = getelementptr i8, ptr %outer, i64 1
  %slot = getelementptr ptr, ptr %link, i64 1
  store ptr %tag, ptr %slot
  ret void
}

define hidden ptr @EffectRegion(ptr %task) alwaysinline {
  %slot = getelementptr %Task, ptr %task, i32 0, i32 2
  %owner = load ptr, ptr %slot, !tbaa !17
  ret ptr %owner
}

define hidden ptr @EffectBorrowers(ptr %task) alwaysinline {
  %slot = getelementptr %Task, ptr %task, i32 0, i32 8
  ret ptr %slot
}

define hidden ptr @EffectRoute(ptr %task) alwaysinline {
  %slot = getelementptr %Task, ptr %task, i32 0, i32 7
  %bucket = load ptr, ptr %slot, !tbaa !17
  ret ptr %bucket
}

define internal ptr @bound(ptr %binding) alwaysinline {
  %slot = getelementptr ptr, ptr %binding, i64 4
  %body = load ptr, ptr %slot, !tbaa !17
  ret ptr %body
}

define hidden ptr @EffectOwner(ptr %binding) alwaysinline {
  %body = call ptr @bound(ptr %binding)
  %owner = call ptr @EffectRegion(ptr %body)
  ret ptr %owner
}

define internal noalias ptr @new(ptr %owner, i64 %bytes) alwaysinline {
  %header = ptrtoint ptr getelementptr (%Task, ptr null, i32 1) to i64
  %size = add i64 %header, %bytes
  %task = call ptr @Allocate(ptr %owner, i64 %size), !tbaa !4
  %slot = getelementptr %Task, ptr %task, i32 0, i32 2
  store ptr %owner, ptr %slot, !tbaa !17
  ret ptr %task
}

define internal ptr @nested_offer(ptr %owner, ptr %task) noinline {
  ; Both suspensions can still refer to the original bindings. Leave their
  ; shared storage to the region, even if one continuation finishes early.
  %root = getelementptr %Task, ptr %task, i32 0, i32 12
  %prior = load ptr, ptr %root
  %own = icmp eq ptr %prior, %task
  %shared = select i1 %own, ptr null, ptr %prior
  store ptr %shared, ptr %root
  ; Forwarding to an outer binding can suspend the handler itself.
  %other = call ptr @new(ptr %owner, i64 0)
  %first = getelementptr %Task, ptr %task, i32 0, i32 1
  %copy = getelementptr %Task, ptr %other, i32 0, i32 1
  call void @llvm.memcpy.p0.p0.i64(ptr %copy, ptr %first, i64 24, i1 false)
  %anchor = getelementptr %Task, ptr %other, i32 0, i32 12
  store ptr %task, ptr %anchor, !tbaa !17
  %route = getelementptr %Task, ptr %other, i32 0, i32 7
  %route_head = call ptr @EffectRoute(ptr %task)
  store ptr %route_head, ptr %route, !tbaa !17
  ret ptr %other
}

define hidden ptr @EffectCreate(ptr %owner, ptr %binding) alwaysinline {
  %task = call ptr @bound(ptr %binding)
  %offer = getelementptr %Task, ptr %task, i32 0, i32 4
  %pending = load ptr, ptr %offer, !tbaa !4
  %busy = icmp ne ptr %pending, null
  br i1 %busy, label %nested, label %ready
nested:
  %other = call ptr @nested_offer(ptr %owner, ptr %task)
  br label %ready
ready:
  %body = phi ptr [ %task, %0 ], [ %other, %nested ]
  %channel = getelementptr %Task, ptr %body, i32 0, i32 9
  store ptr %binding, ptr %channel, !tbaa !4
  ret ptr %body
}

; A group installs distinct values at one return point.
define internal void @bind(ptr %b, ptr %value, ptr %parent, ptr %context, ptr %link, ptr %task) alwaysinline {
  %p = getelementptr ptr, ptr %b, i64 1
  %c = getelementptr ptr, ptr %b, i64 2
  %l = getelementptr ptr, ptr %b, i64 3
  %t = getelementptr ptr, ptr %b, i64 4
  %r = getelementptr ptr, ptr %b, i64 5
  %head = load ptr, ptr @slice_resources, !tbaa !8
  store ptr %value, ptr %b, !tbaa !17
  store ptr %parent, ptr %p, !tbaa !17
  store ptr %context, ptr %c, !tbaa !17
  store ptr %link, ptr %l, !tbaa !17
  store ptr %task, ptr %t, !tbaa !17
  store ptr %head, ptr %r, !tbaa !17
  ret void
}

; Initialize the live checkpoint, on the stack or in its owning region.
define internal void @init_active(ptr %body, ptr %owner, ptr %route, ptr %context, ptr %top) alwaysinline {
  %refs = call ptr @EffectBorrowers(ptr %body)
  %image = getelementptr %Checkpoint, ptr %body, i32 0, i32 3
  store ptr null, ptr %refs, !tbaa !4
  store ptr null, ptr %image, !tbaa !4
  %capacity = getelementptr %Block, ptr %image, i32 0, i32 2
  store i64 0, ptr %capacity, !tbaa !4
  %region = getelementptr %Task, ptr %body, i32 0, i32 2
  %head_slot = getelementptr %Task, ptr %body, i32 0, i32 7
  store ptr %owner, ptr %region, !tbaa !17
  store ptr %route, ptr %head_slot, !tbaa !17
  %live = getelementptr %Task, ptr %body, i32 0, i32 4
  %start = getelementptr %Task, ptr %body, i32 0, i32 10
  %anchor = getelementptr %Task, ptr %body, i32 0, i32 12
  store ptr null, ptr %live, !tbaa !4
  store ptr null, ptr %start, !tbaa !17
  store ptr null, ptr %anchor, !tbaa !17
  %limit = getelementptr %Task, ptr %body, i32 0, i32 1
  store ptr %top, ptr %limit, !tbaa !17
  %caller = getelementptr %Task, ptr %body, i32 0, i32 3
  store ptr %context, ptr %caller, !tbaa !4
  %base = getelementptr %Task, ptr %body, i32 0, i32 6
  %floor = load ptr, ptr @slice_resources, !tbaa !8
  store ptr %floor, ptr %base, !tbaa !17
  ret void
}

define internal void @install(ptr %b, ptr %value, ptr %parent, ptr %context, ptr %bucket, ptr %cell, ptr %link, ptr %outer, ptr %scratch, i1 %root) alwaysinline {
  %up = getelementptr ptr, ptr %link, i64 1
  %terminal = icmp eq ptr %cell, null
  %tag = select i1 %terminal, i64 2, i64 0
  %previous = getelementptr i8, ptr %outer, i64 %tag
  store ptr %previous, ptr %up
  br i1 %terminal, label %ready, label %create
create:
  %where = getelementptr ptr, ptr %cell, i64 1
  %location = load ptr, ptr %where
  %owner = call ptr @MaterializeRegion(ptr %cell, ptr %location)
  %local = icmp ne ptr %scratch, null
  br i1 %local, label %transient, label %retained
transient:
  ; A local handler has neither a deferred entry nor a typed coroutine home.
  %prior = getelementptr %Task, ptr %scratch, i32 0, i32 11
  store ptr %outer, ptr %prior, !tbaa !17
  %tagged_task = getelementptr i8, ptr %scratch, i64 4
  store ptr %tagged_task, ptr %up
  br label %init
retained:
  %bytes = ptrtoint ptr getelementptr ({ i64, %Task }, ptr null, i32 1) to i64
  %record = call ptr @AllocateBucket(ptr %owner, i64 %bytes), !tbaa !16
  %allocated = getelementptr { i64, %Task }, ptr %record, i32 0, i32 1
  br label %init
init:
  %body = phi ptr [ %scratch, %transient ], [ %allocated, %retained ]
  %route = phi ptr [ %bucket, %transient ], [ %record, %retained ]
  ; Include incoming arguments passed in the enclosing stack frame.
  %end = call ptr @frame_end()
  %scope = call ptr @CurrentRegionBoundary()
  %above = icmp ugt ptr %scope, %end
  %scoped = icmp ne ptr %scope, @empty_region_boundary
  %enclosing = and i1 %above, %scoped
  %top = select i1 %enclosing, ptr %scope, ptr %end
  call void @init_active(ptr %body, ptr %owner, ptr %route, ptr %context, ptr %top)
  br label %ready
ready:
  %task = phi ptr [ null, %0 ], [ %body, %init ]
  %head = phi ptr [ %bucket, %0 ], [ %route, %init ]
  store ptr %head, ptr %link
  %tagged = getelementptr i8, ptr %parent, i64 1
  %raw = select i1 %root, ptr %parent, ptr %tagged
  call void @bind(ptr %b, ptr %value, ptr %raw, ptr %context, ptr %link, ptr %task)
  ret void
}

define hidden void @EffectPrepareGroup(ptr %b, ptr %value, ptr %parent, ptr %ctx, ptr %bucket, ptr %cell, ptr %link, ptr %previous) alwaysinline {
  %first = icmp eq ptr %previous, null
  %here = call ptr @CurrentRegionBoundary()
  %outer = select i1 %first, ptr %here, ptr %previous
  call void @install(ptr %b, ptr %value, ptr %parent, ptr %ctx, ptr %bucket, ptr %cell, ptr %link, ptr %outer, ptr null, i1 false)
  %slot = getelementptr ptr, ptr %b, i64 5
  %head = load ptr, ptr %slot, !tbaa !17
  %group = getelementptr i8, ptr %head, i64 2
  store ptr %group, ptr %slot, !tbaa !17
  ret void
}

define hidden { i1, ptr, ptr, { ptr, ptr, ptr } } @EffectBegin(ptr %context, ptr %link, ptr %group) alwaysinline "frame-pointer"="all" {
  %outer = load ptr, ptr @slice_handlers, !tbaa !12
  %out = load ptr, ptr @output_region_frame, !tbaa !12
  %head = load ptr, ptr @slice_resources, !tbaa !8
  %terminal = icmp eq ptr %context, null
  br i1 %terminal, label %enter, label %capture
capture:
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %initial = call i1 @checkpoint(ptr %context, ptr %sp)
  br i1 %initial, label %enter, label %back, !prof !5
enter:
  %solo = icmp eq ptr %group, null
  %active = select i1 %solo, ptr %outer, ptr %group
  store ptr %active, ptr @slice_handlers, !tbaa !12
  call void @SetRegionBoundary(ptr %link)
  br label %end
back:
  store ptr %head, ptr @slice_resources, !tbaa !8
  br label %end
end:
  %first = phi i1 [ true, %enter ], [ false, %back ]
  %a = insertvalue { i1, ptr, ptr, { ptr, ptr, ptr } } poison, i1 %first, 0
  %b = insertvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %a, ptr %outer, 1
  %c = insertvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %b, ptr %out, 2
  %d = insertvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %c, { ptr, ptr, ptr } zeroinitializer, 3
  ret { i1, ptr, ptr, { ptr, ptr, ptr } } %d
}

define hidden { i1, ptr, ptr, { ptr, ptr, ptr } } @EffectEnter(ptr %b, ptr %value, ptr %parent, ptr %ctx, ptr %capture, ptr %bucket, ptr %cell, ptr %link) alwaysinline "frame-pointer"="all" {
  %outer = call ptr @CurrentRegionBoundary()
  call void @install(ptr %b, ptr %value, ptr %parent, ptr %ctx, ptr %bucket, ptr %cell, ptr %link, ptr %outer, ptr %capture, i1 false)
  %state = call { i1, ptr, ptr, { ptr, ptr, ptr } } @EffectBegin(ptr %ctx, ptr %link, ptr null)
  %local = icmp ne ptr %capture, null
  %saved = select i1 %local, ptr %outer, ptr null
  %final = insertvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %state, ptr %saved, 3, 0
  ret { i1, ptr, ptr, { ptr, ptr, ptr } } %final
}

define hidden { i1, ptr, ptr, { ptr, ptr, ptr } } @EffectEnterRoot(ptr %b, ptr %value, ptr %parent, ptr %ctx, ptr %capture, ptr %bucket, ptr %cell, ptr %link) alwaysinline "frame-pointer"="all" {
  %outer = call ptr @CurrentRegionBoundary()
  %missing = icmp eq ptr %parent, null
  %enclosing = select i1 %missing, ptr @slice_absent, ptr %parent
  call void @install(ptr %b, ptr %value, ptr %enclosing, ptr %ctx, ptr %bucket, ptr %cell, ptr %link, ptr %outer, ptr %capture, i1 true)
  %state = call { i1, ptr, ptr, { ptr, ptr, ptr } } @EffectBegin(ptr null, ptr %link, ptr null)
  ret { i1, ptr, ptr, { ptr, ptr, ptr } } %state
}

define hidden i1 @EffectInitial(ptr %b) alwaysinline {
  %slot = getelementptr ptr, ptr %b, i64 5
  %head = load ptr, ptr %slot, !tbaa !17
  %bits = ptrtoint ptr %head to i64
  %active = trunc i64 %bits to i1
  %first = xor i1 %active, true
  ret i1 %first
}

define hidden ptr @EffectGroupTarget(ptr %last, i1 %first) alwaysinline {
  %landing = load ptr, ptr @slice_landing, !tbaa !22
  %current = select i1 %first, ptr %last, ptr %landing
  ret ptr %current
}

define hidden void @EffectFinish(ptr %b) alwaysinline {
  call void @EffectFinishShared(ptr %b)
  ret void
}

define hidden void @EffectFinishShared(ptr %b) alwaysinline {
  ; Peers share one saved stack. A restored copy of the group can
  ; predate another peer's resumption, so consult its waiting caller.
  %task = call ptr @bound(ptr %b)
  %terminal = icmp eq ptr %task, null
  br i1 %terminal, label %leave, label %check
check:
  %root = getelementptr ptr, ptr %b, i64 2
  %context = load ptr, ptr %root, !tbaa !17
  %slot = getelementptr %Task, ptr %task, i32 0, i32 3
  %caller = load ptr, ptr %slot, !tbaa !4
  %first = icmp eq ptr %caller, %context
  %inactive = icmp eq ptr %caller, null
  %local = or i1 %first, %inactive
  br i1 %local, label %leave, label %resume
resume:
  call void @jump(ptr %caller)
  unreachable
leave:
  ret void
}

define hidden void @EffectFinishRoot(ptr %b, ptr %capture) alwaysinline {
  call void @EffectFinish(ptr %b)
  ret void
}

define hidden void @EffectLeave(ptr %b, i1 %discard, ptr %frame, ptr %out, { ptr, ptr, ptr } %env) alwaysinline {
  %link = call ptr @EffectBoundary(ptr %b)
  br i1 %discard, label %reap, label %leave
reap:
  %bucket = call ptr @RegionBoundaryBucket(ptr %link)
  call void @ReapRegions(ptr %bucket)
  br label %leave
leave:
  ; Stack installations pass their original parent directly. Groups and
  ; other bindings still restore each boundary through its own parent link.
  %original = extractvalue { ptr, ptr, ptr } %env, 0
  %stored = icmp ne ptr %original, null
  br i1 %stored, label %saved, label %read
read:
  call void @LeaveRegionBoundary(ptr %link)
  br label %restored
saved:
  call void @SetRegionBoundary(ptr %original)
  br label %restored
restored:
  store ptr %out, ptr @output_region_frame, !tbaa !12
  store ptr %frame, ptr @slice_handlers, !tbaa !12
  ret void
}

define hidden void @EffectLeaveRoot(ptr %b, ptr %boundary, ptr %frame, { ptr, ptr, ptr } %env) alwaysinline {
  call void @SetRegionBoundary(ptr %boundary)
  store ptr %frame, ptr @slice_handlers, !tbaa !12
  ret void
}

; A suspension offers one return to the handler. The handler keeps the
; caller it found on entry even if a nested call suspends again.

define hidden i1 @EffectInline(ptr %b) alwaysinline {
  %slot = getelementptr ptr, ptr %b, i64 2
  %ctx = load ptr, ptr %slot, !tbaa !4
  %none = icmp eq ptr %ctx, null
  %addr = select i1 %none, ptr @slice_absent, ptr %ctx
  %fp = load ptr, ptr %addr, !tbaa !4
  %frame = call ptr @llvm.localaddress()
  %same = icmp eq ptr %fp, %frame
  ret i1 %same
}

define hidden { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } @EffectCapture(ptr %task, ptr %flag, ptr %link, ptr %cell, i1 %borrow) alwaysinline "frame-pointer"="all" {
  %frame = load ptr, ptr @slice_handlers, !tbaa !12
  %out = load ptr, ptr @output_region_frame, !tbaa !12
  %boundary = call ptr @CurrentRegionBoundary()
  %head = load ptr, ptr @slice_resources, !tbaa !8
  %caller = getelementptr %Task, ptr %task, i32 0, i32 3
  %waiting = load ptr, ptr %caller, !tbaa !4
  %saved_offer = load ptr, ptr @offered, !tbaa !22
  %channel = getelementptr %Task, ptr %task, i32 0, i32 9
  %binding = load ptr, ptr %channel, !tbaa !4
  %may_hold = icmp ne ptr %cell, null
  %keep = select i1 %may_hold, ptr %binding, ptr null
  store ptr %keep, ptr %channel, !tbaa !4
  %before = insertvalue { ptr, ptr, ptr } zeroinitializer, ptr %waiting, 0
  %prior = insertvalue { ptr, ptr, ptr } %before, ptr %saved_offer, 1
  %mark = getelementptr ptr, ptr %binding, i64 5
  %old = load ptr, ptr %mark, !tbaa !17
  %bits = ptrtoint ptr %old to i64
  %group = and i64 %bits, 2
  %single = icmp eq i64 %group, 0
  %choice = select i1 %single, ptr null, ptr %binding
  %env = insertvalue { ptr, ptr, ptr } %prior, ptr %choice, 2
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %first = call i1 @checkpoint(ptr %task, ptr %sp)
  br i1 %first, label %offer, label %back, !prof !5
offer:
  %position = getelementptr %Task, ptr %task, i32 0, i32 4
  %saved = getelementptr %Task, ptr %task, i32 0, i32 5
  %base = getelementptr %Task, ptr %task, i32 0, i32 6
  %limit = load ptr, ptr %base, !tbaa !17
  store ptr %head, ptr %saved, !tbaa !4
  store ptr %limit, ptr @slice_resources, !tbaa !8
  store ptr %flag, ptr %position, !tbaa !4
  %offer_status = select i1 %may_hold, i8 1, i8 3
  store i8 %offer_status, ptr %flag, !tbaa !4
  %published = select i1 %may_hold, ptr %task, ptr null
  store ptr %published, ptr @offered, !tbaa !22
  br i1 %borrow, label %held, label %private
held:
  call void @BorrowProtect()
  %ref = call ptr @BorrowStart(ptr %task, ptr %cell)
  br label %install
private:
  %local = getelementptr ptr, ptr %link, i64 2
  store ptr null, ptr %local
  %bucket = select i1 %may_hold, ptr null, ptr %local
  %own = call ptr @CaptureBucket(ptr %bucket, ptr %cell)
  br label %install
install:
  %selected = phi ptr [ %ref, %held ], [ %own, %private ]
  %tag = select i1 %borrow, i64 3, i64 1
  %parent = getelementptr i8, ptr %boundary, i64 %tag
  %up = getelementptr ptr, ptr %link, i64 1
  store ptr %selected, ptr %link
  store ptr %parent, ptr %up
  call void @SetRegionBoundary(ptr %link)
  br label %exit
back:
  ; The resuming call consumed this offer before it transferred control.
  call void asm sideeffect "", "~{memory}"() memory(write), !tbaa !8
  %open = getelementptr %Task, ptr %task, i32 0, i32 4
  store ptr null, ptr %open, !tbaa !4
  %marked = or i64 %bits, 1
  %current = inttoptr i64 %marked to ptr
  store ptr %current, ptr %mark, !tbaa !17
  store ptr %head, ptr @slice_resources, !tbaa !8
  br label %exit
exit:
  %a = insertvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } zeroinitializer, i1 %first, 0
  %b = insertvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %a, ptr %frame, 1
  %c = insertvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %b, ptr %out, 2
  %d = insertvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %c, ptr %boundary, 3
  %result = insertvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %d, { ptr, ptr, ptr } %env, 5
  ret { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %result
}

define internal void @decline(ptr %task) noinline {
  ; Declining an unretained offer ends its local region holds. Only
  ; explicit cancellation invokes user release methods.
  %held = getelementptr %Task, ptr %task, i32 0, i32 5
  %first = load ptr, ptr %held, !tbaa !4
  %base = getelementptr %Task, ptr %task, i32 0, i32 6
  %limit = load ptr, ptr %base, !tbaa !17
  br label %next
next:
  %node = phi ptr [ %first, %0 ], [ %prev, %advance ]
  %end = icmp eq ptr %node, %limit
  br i1 %end, label %leave, label %visit
visit:
  %prev = load ptr, ptr %node
  %action = getelementptr ptr, ptr %node, i64 2
  %release = load ptr, ptr %action
  %local = icmp eq ptr %release, @ReleaseLocalScope
  br i1 %local, label %free, label %advance
free:
  call void @ReleaseLocalScope(ptr %node)
  br label %advance
advance:
  br label %next
leave:
  ret void
}

define hidden void @EffectReturned(ptr %task, ptr %flag, { ptr, ptr, ptr } %env, i1 %borrow) alwaysinline {
  %outer = extractvalue { ptr, ptr, ptr } %env, 1
  store ptr %outer, ptr @offered, !tbaa !22
  call void @BorrowReturned(i1 %borrow)
  %status = load i8, ptr %flag, !tbaa !4
  switch i8 %status, label %leave [i8 1, label %park i8 2, label %tail i8 3, label %drop]
drop:
  call void @decline(ptr %task)
  br label %leave
tail:
  %slot = getelementptr %Task, ptr %task, i32 0, i32 5
  %head = load ptr, ptr %slot, !tbaa !4
  store ptr %head, ptr @slice_resources, !tbaa !8
  ret void
park:
  %position = getelementptr %Task, ptr %task, i32 0, i32 4
  store ptr null, ptr %position, !tbaa !4
  call void @slice_park(ptr %task)
  br label %leave
leave:
  %caller = extractvalue { ptr, ptr, ptr } %env, 0
  %b = extractvalue { ptr, ptr, ptr } %env, 2
  store ptr %b, ptr @slice_landing, !tbaa !22
  call void @jump(ptr %caller)
  unreachable
}

define hidden void @EffectContinue(ptr %task, i64 %index, ptr %frame, ptr %out, ptr %boundary) alwaysinline {
  store ptr %frame, ptr @slice_handlers, !tbaa !12
  store ptr %out, ptr @output_region_frame, !tbaa !12
  call void @SetRegionBoundary(ptr %boundary)
  ret void
}

define hidden void @EffectSend(ptr %task, { ptr, i192 } %input) alwaysinline "frame-pointer"="all" {
  store volatile { ptr, i192 } %input, ptr @slice_reply
  call void @EffectResume(ptr %task)
  %payload = extractvalue { ptr, i192 } %input, 1
  %bits = trunc i192 %payload to i64
  call void @KeepAlive(i64 %bits)
  ret void
}

define hidden { ptr, i192 } @EffectInput() alwaysinline {
  %value = load volatile { ptr, i192 }, ptr @slice_reply
  store { ptr, i192 } zeroinitializer, ptr @slice_reply
  ret { ptr, i192 } %value
}

define internal void @complete(ptr %task) alwaysinline noreturn {
  store ptr null, ptr %task, !tbaa !4
  %slot = getelementptr %Task, ptr %task, i32 0, i32 3
  %caller = load ptr, ptr %slot, !tbaa !4
  call void @jump(ptr %caller)
  unreachable
}

; Before first use the channel word selects the local launch path.
; A parked call always enters through slice_run's own frame.
define hidden void @EffectResume(ptr %task) alwaysinline "frame-pointer"="all" {
  %entry = getelementptr %Task, ptr %task, i32 0, i32 10
  %start = load ptr, ptr %entry, !tbaa !17
  %fresh = icmp ne ptr %start, null
  br i1 %fresh, label %mode, label %check
mode:
  %tag = getelementptr %Task, ptr %task, i32 0, i32 9
  %scoped = load i1, ptr %tag, !tbaa !4
  br i1 %scoped, label %launch, label %dynamic
launch:
  call void @slice_run(ptr %task, ptr %start, ptr null, i1 false) alwaysinline
  ret void
check:
  %stack = getelementptr ptr, ptr %task, i64 2
  %saved = load ptr, ptr %stack, !tbaa !4
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %same = icmp eq ptr %saved, %sp
  %offer = getelementptr %Task, ptr %task, i32 0, i32 4
  %live = load ptr, ptr %offer, !tbaa !4
  %resident = icmp ne ptr %live, null
  %floor = getelementptr %Task, ptr %task, i32 0, i32 6
  %base = load ptr, ptr %floor, !tbaa !17
  %head = load ptr, ptr @slice_resources, !tbaa !8
  %clean = icmp eq ptr %head, %base
  %here = and i1 %same, %resident
  %local = and i1 %here, %clean
  br i1 %local, label %reply, label %dynamic
reply:
  call void @slice_run(ptr %task, ptr null, ptr null, i1 true) alwaysinline
  ret void
dynamic:
  call void @run_continuation(ptr %task, ptr %start)
  ret void
}

; Check for completion only after returning to the caller of a deferred computation.
; Immediate replies and typed coroutines never need it.
define hidden void @run_continuation(ptr %task, ptr %start) noinline {
  call void @slice_run(ptr %task, ptr %start, ptr null, i1 false) alwaysinline
  %point = load ptr, ptr %task
  %finished = icmp eq ptr %point, null
  br i1 %finished, label %retire, label %done
retire:
  call void @retire_call(ptr %task)
  br label %done
done:
  ret void
}

; The waiting side owns its checkpoint until a yield, completion or abort.
define hidden void @slice_launch(ptr %task, ptr %start, ptr %arg, i1 %typed) noreturn {
  call void %start(ptr %arg)
  br i1 %typed, label %finished, label %leave
finished:
  %done = getelementptr %State, ptr %arg, i32 0, i32 3
  store i8 1, ptr %done, !tbaa !4
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture %arg) memory(argmem: read, inaccessiblemem: write), !tbaa !7
  store ptr null, ptr @slice_current, !tbaa !22
  br label %leave
leave:
  call void @complete(ptr %task)
  unreachable
}

define internal void @discard(ptr %task) alwaysinline {
  %slot = getelementptr %Checkpoint, ptr %task, i32 0, i32 3
  %owner = call ptr @EffectRegion(ptr %task)
  call void @recycle(ptr %owner, ptr %slot)
  store ptr null, ptr %slot
  ret void
}

define hidden void @slice_run(ptr %task, ptr %start, ptr %typed, i1 %inline_reply) "frame-pointer"="all" {
  %wait = alloca %Checkpoint, align 16
  %frame = load ptr, ptr @slice_handlers, !tbaa !12
  %out = load ptr, ptr @output_region_frame, !tbaa !12
  %link = call ptr @CurrentRegionBoundary()
  %head = load ptr, ptr @slice_resources, !tbaa !8
  %active = load ptr, ptr @slice_current, !tbaa !22
  %outer = load ptr, ptr @offered, !tbaa !22
  %parent = load ptr, ptr @resuming, !tbaa !22
  %legacy = icmp ne ptr %typed, null
  %fresh = icmp ne ptr %start, null
  %resume = icmp eq ptr %start, null
  %effect = icmp eq ptr %typed, null
  %confined = and i1 %inline_reply, %legacy
  %track = and i1 %effect, %resume
  br i1 %track, label %enter, label %capture
enter:
  %node = call ptr @BorrowEnter(ptr %task)
  br label %capture
capture:
  %borrow = phi ptr [ null, %0 ], [ %node, %enter ]
  %data = getelementptr %Checkpoint, ptr %wait, i32 0, i32 3
  store ptr null, ptr %data, !tbaa !4
  ; A handler can suspend while another offer on the same computation
  ; is still open. Both return through the latest resumer of that computation.
  %anchor = getelementptr %Task, ptr %task, i32 0, i32 12
  %original = load ptr, ptr %anchor, !tbaa !17
  %nested = icmp ne ptr %original, null
  %redirect = and i1 %nested, %track
  %root = select i1 %redirect, ptr %original, ptr %task
  %slot = getelementptr %Task, ptr %root, i32 0, i32 3
  %previous = load ptr, ptr %slot, !tbaa !4
  %limit = getelementptr %Task, ptr %task, i32 0, i32 1
  %offer = getelementptr %Task, ptr %task, i32 0, i32 4
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %flag = load ptr, ptr %offer, !tbaa !4
  %floor_slot = getelementptr %Task, ptr %task, i32 0, i32 6
  %floor = load ptr, ptr %floor_slot, !tbaa !17
  %same_head = icmp eq ptr %head, %floor
  %root_call = icmp eq ptr %parent, null
  %unlinked = and i1 %same_head, %root_call
  %plain = or i1 %inline_reply, %unlinked
  %pending = select i1 %plain, ptr %parent, ptr %task
  %first = call i1 @checkpoint(ptr %wait, ptr %sp)
  br i1 %first, label %prepare, label %back, !prof !5
prepare:
  %running = select i1 %legacy, ptr %task, ptr %active
  store ptr %running, ptr @slice_current, !tbaa !22
  br i1 %fresh, label %launch, label %send
launch:
  store ptr %wait, ptr %slot, !tbaa !4
  %top = call ptr @limit(ptr %sp)
  store ptr %top, ptr %limit, !tbaa !17
  %base = getelementptr %Task, ptr %task, i32 0, i32 6
  store ptr %head, ptr %base, !tbaa !17
  %init = getelementptr %Task, ptr %task, i32 0, i32 10
  store ptr null, ptr %init, !tbaa !17
  %arg = select i1 %legacy, ptr %typed, ptr %task
  %indirect = xor i1 %inline_reply, true
  %external = and i1 %legacy, %indirect
  br i1 %external, label %outside, label %inside
outside:
  call void @slice_launch(ptr %task, ptr %start, ptr %arg, i1 true) noinline
  unreachable
inside:
  call void @slice_launch(ptr %task, ptr %start, ptr %arg, i1 %legacy) alwaysinline
  unreachable
send:
  store ptr %pending, ptr @resuming, !tbaa !22
  store ptr null, ptr @offered, !tbaa !22
  %live = load ptr, ptr %offer, !tbaa !4
  %available = icmp ne ptr %live, null
  %immediate = and i1 %effect, %available
  %suspended = getelementptr ptr, ptr %task, i64 2
  %where = load ptr, ptr %suspended, !tbaa !4
  %exact = icmp eq ptr %where, %sp
  %here = and i1 %exact, %confined
  %resident = or i1 %immediate, %here
  %high = load ptr, ptr %limit, !tbaa !17
  %home = call ptr @limit(ptr %sp)
  %below = icmp ugt ptr %high, %home
  %overlap = select i1 %inline_reply, i1 false, i1 %below ; probe overlap %overlap = or i1 %below, false
  br i1 %immediate, label %consume, label %choose
consume:
  store i8 0, ptr %live, !tbaa !4
  ; probe park call void @slice_park(ptr %task)
  store ptr null, ptr %offer, !tbaa !4
  br label %choose
choose:
  br i1 %overlap, label %backup, label %transfer
backup:
  %region = call ptr @EffectRegion(ptr %task)
  %shared = select i1 %immediate, ptr %where, ptr %high
  %saved = call ptr @slice_protect(ptr %wait, ptr %sp, ptr %high, ptr %region, ptr %shared, ptr %root)
  %tagged = getelementptr i8, ptr %saved, i64 1
  br label %transfer
transfer:
  %caller = phi ptr [ %wait, %choose ], [ %tagged, %backup ]
  store ptr %caller, ptr %slot, !tbaa !4
  br i1 %resident, label %jump, label %restore ; probe restore br label %restore
jump:
  call void @detach()
  call void @llvm.eh.sjlj.longjmp(ptr nocapture %task) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
restore:
  call void @detach()
  ; measure %length_ptr = getelementptr %Checkpoint, ptr %task, i32 0, i32 3, i32 1
  ; measure %length_read = load i64, ptr %length_ptr
  ; probe job_restore %length_read
  call void @slice_restore(ptr %task), !tbaa !7
  unreachable
back:
  %simple = or i1 %inline_reply, %fresh
  br i1 %simple, label %reset, label %refresh
refresh:
  call void asm sideeffect "", "r,~{memory}"(ptr %task) memory(readwrite)
  br label %reset
reset:
  store ptr %parent, ptr @resuming, !tbaa !22
  store ptr %previous, ptr %slot, !tbaa !4
  store ptr %outer, ptr @offered, !tbaa !22
  store ptr %active, ptr @slice_current, !tbaa !22
  store ptr %frame, ptr @slice_handlers, !tbaa !12
  store ptr %out, ptr @output_region_frame, !tbaa !12
  store ptr %head, ptr @slice_resources, !tbaa !8
  call void @SetRegionBoundary(ptr %link)
  call void @BorrowExit(ptr %borrow)
  %target = load ptr, ptr @unwind_to
  %requested = icmp ne ptr %target, null
  %unwind = select i1 %plain, i1 false, i1 %requested
  br i1 %unwind, label %cleanup, label %returned
cleanup:
  store ptr null, ptr @unwind_to
  call void @ResourceAbort(ptr %target) noinline
  notail call void @slice_restore(ptr %task)
  unreachable
returned:
  %once = and i1 %fresh, %effect
  %fast = or i1 %once, %confined
  br i1 %fast, label %initial_back, label %continued
initial_back:
  br i1 %confined, label %typed_back, label %leave
typed_back:
  ; The coroutine can write through references in its arguments.
  call void asm sideeffect "", "~{memory}"() memory(write), !tbaa !19
  call void asm sideeffect "", "r,r,~{memory}"(ptr nocapture %task, ptr nocapture %typed) memory(argmem: write), !tbaa !7
  br label %leave
leave:
  ret void
continued:
  br i1 %inline_reply, label %local_back, label %distant
local_back:
  store i8 0, ptr %flag, !tbaa !4
  ret void
distant:
  %point = load ptr, ptr %task, !tbaa !4
  %finished = icmp eq ptr %point, null
  br i1 %finished, label %discard, label %check
discard:
  call void @discard(ptr %task)
  br label %check
check:
  %owner = call ptr @EffectRegion(ptr %task)
  call void @recycle(ptr %owner, ptr %data)
  ret void
}

; Deferred functions capture values at construction. No pointers into the
; installing function's binding table survive in the captured list.
define hidden ptr @EffectArgs(ptr %task) alwaysinline {
  %data = getelementptr %Task, ptr %task, i32 1
  ret ptr %data
}

; A local call that cannot yield a retained continuation needs no pool.
; Keeping the allocation private lets LLVM scalarize it after inlining.
define hidden noalias ptr @EffectLocalBound(ptr %owner, ptr %entry, ptr %start, i64 %size) alwaysinline {
  %task = call ptr @new(ptr %owner, i64 %size)
  %mode = getelementptr %Task, ptr %task, i32 0, i32 9
  store i1 true, ptr %mode, !tbaa !4
  call void @prepare_call(ptr %task, ptr %entry, ptr %start)
  ret ptr %task
}

define hidden ptr @EffectNewBound(ptr %owner, ptr %entry, ptr %start, i64 %size) alwaysinline {
  %storage = call ptr @CoroStorage(ptr %owner)
  %idle = call ptr @TakeCall(ptr %storage, i64 %size)
  %missing = icmp eq ptr %idle, null
  br i1 %missing, label %allocate, label %reuse
allocate:
  %header = ptrtoint ptr getelementptr ({ %Call, %Task }, ptr null, i32 1) to i64
  %bytes = add i64 %header, %size
  %record = call ptr @AllocatePinned(ptr %owner, i64 %bytes)
  %capacity = getelementptr %Call, ptr %record, i32 0, i32 2
  store i64 %size, ptr %capacity
  %pool = getelementptr %Call, ptr %record, i32 0, i32 3
  store ptr %storage, ptr %pool
  %created = getelementptr %Call, ptr %record, i32 1
  %region = getelementptr %Task, ptr %created, i32 0, i32 2
  store ptr %owner, ptr %region, !tbaa !17
  br label %init
reuse:
  store ptr null, ptr %idle
  %reused = getelementptr %Call, ptr %idle, i32 1
  store %Checkpoint zeroinitializer, ptr %reused
  %mode = getelementptr %Task, ptr %reused, i32 0, i32 9
  store ptr null, ptr %mode
  %offer = getelementptr %Task, ptr %reused, i32 0, i32 4
  store ptr null, ptr %offer
  br label %init
init:
  %task = phi ptr [ %created, %allocate ], [ %reused, %reuse ]
  call void @prepare_call(ptr %task, ptr %entry, ptr %start)
  ret ptr %task
}

define internal void @prepare_call(ptr %task, ptr %entry, ptr %start) alwaysinline {
  %start_slot = getelementptr %Task, ptr %task, i32 0, i32 10
  %fn = getelementptr %Task, ptr %task, i32 0, i32 11
  %captures = getelementptr %Task, ptr %task, i32 0, i32 12
  store ptr null, ptr %captures, !tbaa !17
  store ptr %start, ptr %start_slot, !tbaa !17
  store ptr %entry, ptr %fn, !tbaa !4
  ret void
}

define hidden noalias ptr @EffectLocal(ptr %owner, ptr %fn, ptr %start) alwaysinline {
  %task = call ptr @EffectLocalBound(ptr %owner, ptr @plain, ptr %start, i64 8)
  %args = call ptr @EffectArgs(ptr %task)
  store ptr %fn, ptr %args
  ret ptr %task
}

define hidden ptr @EffectNew(ptr %owner, ptr %fn, ptr %start) alwaysinline {
  %task = call ptr @EffectNewBound(ptr %owner, ptr @plain, ptr %start, i64 8)
  %args = call ptr @EffectArgs(ptr %task)
  store ptr %fn, ptr %args
  ret ptr %task
}

define internal void @plain(ptr %task) alwaysinline {
  %args = call ptr @EffectArgs(ptr %task)
  %fn = load ptr, ptr %args
  call void %fn()
  ret void
}

; Captures are recycled after the last user of their handler path returns.
define internal ptr @binding_node(ptr %storage, ptr %owner) alwaysinline {
  %private = icmp eq ptr %storage, null
  %bytes = ptrtoint ptr getelementptr (%Capture, ptr null, i32 1) to i64
  br i1 %private, label %local, label %lookup
local:
  %single = call ptr @Allocate(ptr %owner, i64 %bytes)
  ret ptr %single
lookup:
  %free = getelementptr ptr, ptr %storage, i64 2
  %node = load ptr, ptr %free
  %empty = icmp eq ptr %node, null
  br i1 %empty, label %fresh, label %take
take:
  %next = load ptr, ptr %node
  store ptr %next, ptr %free
  ret ptr %node
fresh:
  %new = call ptr @AllocatePinned(ptr %owner, i64 %bytes)
  ret ptr %new
}

define internal ptr @extension(ptr %storage, ptr %parent) alwaysinline {
  %root = getelementptr ptr, ptr %storage, i64 3
  %child = getelementptr %Capture, ptr %parent, i32 0, i32 1
  %first = icmp eq ptr %parent, null
  %slot = select i1 %first, ptr %root, ptr %child
  ret ptr %slot
}

; Only compare against the last extension of this exact prefix. Never use
; the address of the original binding as a key: its stack slot can be reused.
define internal ptr @capture_binding(ptr %task, i32 %index, ptr %b, ptr %storage) alwaysinline {
  %list = getelementptr %Task, ptr %task, i32 0, i32 12
  %prefix = load ptr, ptr %list, !tbaa !17
  %borrow = call i1 @BorrowBinding(ptr %b)
  %from = call ptr @EffectValue(ptr %b)
  %private = icmp eq ptr %storage, null
  br i1 %private, label %create, label %lookup
lookup:
  %slot = call ptr @extension(ptr %storage, ptr %prefix)
  %cached = load ptr, ptr %slot
  %empty = icmp eq ptr %cached, null
  br i1 %empty, label %create, label %check
check:
  %key = getelementptr %Capture, ptr %cached, i32 0, i32 3
  %policy = getelementptr %Capture, ptr %cached, i32 0, i32 4
  %address = getelementptr %Capture, ptr %cached, i32 0, i32 5
  %prior = load i256, ptr %address, align 8
  %value = load i256, ptr %from, align 8
  %position = load i32, ptr %key
  %held = load i1, ptr %policy
  %same = icmp eq i256 %prior, %value
  %placed = icmp eq i32 %position, %index
  %equal = icmp eq i1 %borrow, %held
  %both = and i1 %equal, %placed
  %match = and i1 %both, %same
  br i1 %match, label %share, label %create
share:
  %count = getelementptr %Capture, ptr %cached, i32 0, i32 2
  %users = load i64, ptr %count
  %more = add i64 %users, 1
  store i64 %more, ptr %count
  %first = icmp eq ptr %prefix, null
  br i1 %first, label %done, label %transfer
transfer:
  ; The existing extension already owns the prefix.
  %refs = getelementptr %Capture, ptr %prefix, i32 0, i32 2
  %total = load i64, ptr %refs
  %less = sub i64 %total, 1
  store i64 %less, ptr %refs
  br label %done
create:
  %owner = call ptr @EffectRegion(ptr %task)
  %node = call ptr @binding_node(ptr %storage, ptr %owner)
  %child = getelementptr %Capture, ptr %node, i32 0, i32 1
  %initial = getelementptr %Capture, ptr %node, i32 0, i32 2
  %number = getelementptr %Capture, ptr %node, i32 0, i32 3
  %mode = getelementptr %Capture, ptr %node, i32 0, i32 4
  %dest = getelementptr %Capture, ptr %node, i32 0, i32 5
  store ptr %prefix, ptr %node, !tbaa !17
  store ptr null, ptr %child
  store i64 1, ptr %initial
  store i32 %index, ptr %number, !tbaa !17
  store i1 %borrow, ptr %mode, !tbaa !4
  %object = load { ptr, ptr, i64, i32, i32 }, ptr %from
  store { ptr, ptr, i64, i32, i32 } %object, ptr %dest
  br i1 %private, label %done, label %cache
cache:
  %link = call ptr @extension(ptr %storage, ptr %prefix)
  store ptr %node, ptr %link
  br label %done
done:
  %saved = phi ptr [ %cached, %share ], [ %cached, %transfer ], [ %node, %cache ], [ %node, %create ]
  store ptr %saved, ptr %list, !tbaa !17
  %parent = call ptr @EffectParent(ptr %b)
  ret ptr %parent
}

define internal ptr @call_storage(ptr %task) alwaysinline {
  %mode = getelementptr %Task, ptr %task, i32 0, i32 9
  %local = load i1, ptr %mode, !tbaa !4
  br i1 %local, label %private, label %shared
private:
  ret ptr null
shared:
  %record = getelementptr %Call, ptr %task, i64 -1
  %pool = getelementptr %Call, ptr %record, i32 0, i32 3
  %storage = load ptr, ptr %pool
  ret ptr %storage
}

define hidden void @EffectBind(ptr %task, i32 %index, ptr %binding) alwaysinline {
  %storage = call ptr @call_storage(ptr %task)
  %first = call ptr @capture_binding(ptr %task, i32 %index, ptr %binding, ptr %storage)
  br label %test
test:
  %parent = phi ptr [ %first, %0 ], [ %next, %copy ]
  %done = icmp eq ptr %parent, null
  br i1 %done, label %exit, label %copy
copy:
  %next = call ptr @capture_binding(ptr %task, i32 %index, ptr %parent, ptr %storage)
  br label %test
exit:
  ret void
}

define internal ptr @install_binding(ptr %task, ptr %frame, ptr %link, ptr %saved, ptr %b) alwaysinline {
  %key = getelementptr %Capture, ptr %saved, i32 0, i32 3
  %value = getelementptr %Capture, ptr %saved, i32 0, i32 5
  %index = load i32, ptr %key, !tbaa !17
  %slot = getelementptr ptr, ptr %frame, i32 %index
  %parent = load ptr, ptr %slot
  %policy = getelementptr %Capture, ptr %saved, i32 0, i32 4
  %borrow = load i1, ptr %policy, !tbaa !4
  %tagged = getelementptr i8, ptr %parent, i64 1
  %raw = select i1 %borrow, ptr %tagged, ptr %parent
  call void @bind(ptr %b, ptr %value, ptr %raw, ptr null, ptr %link, ptr %task)
  store ptr %b, ptr %slot
  %next = load ptr, ptr %saved, !tbaa !17
  ret ptr %next
}

; After launch this word identifies the root of a suspended computation.
; Keep its capture path until the last handler has returned.
define internal void @consume_call(ptr %task) alwaysinline {
  %call = getelementptr %Call, ptr %task, i64 -1
  %capture = getelementptr %Task, ptr %task, i32 0, i32 12
  %head = load ptr, ptr %capture, !tbaa !17
  store ptr %head, ptr %call
  store ptr %task, ptr %capture, !tbaa !17
  ret void
}

; Only the outermost caller can release a deferred call. A handler that
; resumed it synchronously may still need its bindings after it returns.
define hidden void @retire_call(ptr %task) noinline {
  %anchor = getelementptr %Task, ptr %task, i32 0, i32 12
  %root = load ptr, ptr %anchor
  %deferred = icmp eq ptr %root, %task
  br i1 %deferred, label %check, label %done
check:
  %caller = getelementptr %Task, ptr %task, i32 0, i32 3
  %waiting = load ptr, ptr %caller
  %outer = icmp eq ptr %waiting, null
  %borrowers = call ptr @EffectBorrowers(ptr %task)
  %first = load ptr, ptr %borrowers
  %released = icmp eq ptr %first, null
  %alone = and i1 %outer, %released
  br i1 %alone, label %route, label %done
route:
  %head = call ptr @EffectRoute(ptr %task)
  %unused = icmp eq ptr %head, null
  br i1 %unused, label %ready, label %inspect
inspect:
  %lists = load i64, ptr %head
  %clear = icmp eq i64 %lists, 0
  br i1 %clear, label %ready, label %done
ready:
  %call = getelementptr %Call, ptr %task, i64 -1
  %pool = getelementptr %Call, ptr %call, i32 0, i32 3
  %storage = load ptr, ptr %pool
  %private = icmp eq ptr %storage, null
  br i1 %private, label %done, label %release
release:
  %free = getelementptr ptr, ptr %storage, i64 2
  %saved = load ptr, ptr %call
  br label %captures
captures:
  %node = phi ptr [ %saved, %release ], [ %parent, %unlink ]
  %end = icmp eq ptr %node, null
  br i1 %end, label %give, label %drop
drop:
  %count = getelementptr %Capture, ptr %node, i32 0, i32 2
  %users = load i64, ptr %count
  %less = sub i64 %users, 1
  store i64 %less, ptr %count
  %last = icmp eq i64 %less, 0
  br i1 %last, label %unlink, label %give
unlink:
  %parent = load ptr, ptr %node
  %slot = call ptr @extension(ptr %storage, ptr %parent)
  %cached = load ptr, ptr %slot
  %latest = icmp eq ptr %cached, %node
  %other = select i1 %latest, ptr null, ptr %cached
  store ptr %other, ptr %slot
  %spare = load ptr, ptr %free
  store ptr %spare, ptr %node
  store ptr %node, ptr %free
  br label %captures
give:
  call void @GiveCall(ptr %storage, ptr %call)
  br label %done
done:
  ret void
}

; The saved arguments always belong to the deferred call. Only a handler
; that can retain its continuation needs a persistent running checkpoint.
define hidden void @EffectStartLocal(ptr %task, ptr %frame) alwaysinline {
  %active = alloca %Task, align 16
  %mode = getelementptr %Task, ptr %task, i32 0, i32 9
  %local = load i1, ptr %mode, !tbaa !4
  br i1 %local, label %launch, label %shared
shared:
  call void @EffectStart(ptr %task, ptr %frame) noinline
  unreachable
launch:
  %owner = call ptr @EffectRegion(ptr %task)
  %from = getelementptr %Task, ptr %task, i32 0, i32 3
  %caller = load ptr, ptr %from, !tbaa !4
  %end = call ptr @frame_end()
  %bucket = call ptr @AllocateBucket(ptr %owner, i64 8), !tbaa !16
  call void @init_active(ptr %active, ptr %owner, ptr %bucket, ptr %caller, ptr %end)
  call void @start(ptr %task, ptr %active, ptr %frame, ptr %bucket)
  call void @complete(ptr %active)
  unreachable
}

; The first binding is on the stack. Allocate the rest together, beside
; the cleanup head. Reuse both across calls with different arguments.
define internal ptr @call_bucket(ptr %task) alwaysinline {
  %saved = getelementptr %Task, ptr %task, i32 0, i32 12
  %head = load ptr, ptr %saved, !tbaa !17
  br label %count
count:
  %node = phi ptr [ %head, %0 ], [ %next, %step ]
  %n = phi i64 [ 0, %0 ], [ %inc, %step ]
  %end = icmp eq ptr %node, null
  br i1 %end, label %lookup, label %step
step:
  %next = load ptr, ptr %node
  %inc = add i64 %n, 1
  br label %count
lookup:
  %route = getelementptr %Task, ptr %task, i32 0, i32 7
  %prior = load ptr, ptr %route, !tbaa !17
  %missing = icmp eq ptr %prior, null
  br i1 %missing, label %register, label %check
check:
  %length = getelementptr %Route, ptr %prior, i32 0, i32 1
  %capacity = load i64, ptr %length
  %fits = icmp ule i64 %n, %capacity
  br i1 %fits, label %reuse, label %register
reuse:
  ret ptr %prior
register:
  %owner = call ptr @EffectRegion(ptr %task)
  %none = icmp eq i64 %n, 0
  %more = sub i64 %n, 1
  %extra = select i1 %none, i64 0, i64 %more
  %bytes = getelementptr %Route, ptr null, i32 0, i32 2, i64 %extra
  %size = ptrtoint ptr %bytes to i64
  %fresh = call ptr @AllocateBucket(ptr %owner, i64 %size)
  %room = getelementptr %Route, ptr %fresh, i32 0, i32 1
  store i64 %n, ptr %room
  store ptr %fresh, ptr %route, !tbaa !17
  ret ptr %fresh
}

define hidden void @EffectStart(ptr %task, ptr %frame) alwaysinline {
  %bucket = call ptr @call_bucket(ptr %task)
  call void @start(ptr %task, ptr %task, ptr %frame, ptr %bucket)
  call void @complete(ptr %task)
  unreachable
}

define internal void @start(ptr %task, ptr %active, ptr %frame, ptr %bucket) alwaysinline {
  %owner = call ptr @EffectRegion(ptr %task)
  %cell = alloca [2 x ptr]
  %link = alloca [2 x ptr]
  %output = alloca [3 x ptr]
  %binding = alloca %Binding
  store ptr %owner, ptr %cell
  %tail = getelementptr ptr, ptr %cell, i64 1
  store ptr null, ptr %tail
  %previous = call ptr @CurrentRegionBoundary()
  store ptr %bucket, ptr %link
  %up = getelementptr ptr, ptr %link, i64 1
  store ptr %previous, ptr %up
  call void @SetRegionBoundary(ptr %link)
  %capture = getelementptr %Task, ptr %task, i32 0, i32 12
  %head = load ptr, ptr %capture, !tbaa !17
  %private = icmp ne ptr %task, %active
  br i1 %private, label %setup, label %save
save:
  call void @consume_call(ptr %task)
  br label %setup
setup:
  %any = icmp ne ptr %head, null
  br i1 %any, label %first, label %run
first:
  %slots = getelementptr %Route, ptr %bucket, i32 0, i32 2
  %second = call ptr @install_binding(ptr %active, ptr %frame, ptr %link, ptr %head, ptr %binding)
  br label %test
test:
  %cursor = phi ptr [ %slots, %first ], [ %after, %bind ]
  %saved = phi ptr [ %second, %first ], [ %next, %bind ]
  %empty = icmp eq ptr %saved, null
  br i1 %empty, label %run, label %install
install:
  br i1 %private, label %local, label %bind
local:
  %width = ptrtoint ptr getelementptr (%Binding, ptr null, i32 1) to i64
  %single = call ptr @Allocate(ptr %owner, i64 %width)
  br label %bind
bind:
  %b = phi ptr [ %single, %local ], [ %cursor, %install ]
  %after = getelementptr %Binding, ptr %b, i32 1
  %next = call ptr @install_binding(ptr %active, ptr %frame, ptr %link, ptr %saved, ptr %b)
  br label %test
run:
  store ptr %frame, ptr @slice_handlers, !tbaa !12
  store [3 x ptr] zeroinitializer, ptr %output
  %cont = getelementptr ptr, ptr %output, i64 2
  store ptr %cell, ptr %cont
  store ptr %output, ptr @output_region_frame, !tbaa !12
  %slot_fn = getelementptr %Task, ptr %task, i32 0, i32 11
  %entry = load ptr, ptr %slot_fn, !tbaa !4
  call void %entry(ptr %task)
  ret void
}

; Typed Coroutine.new keeps the exchange and result in its existing state.
define void @coroutine_init_root() {
  store ptr null, ptr @slice_current, !tbaa !22
  ret void
}

define void @coroutine_init(ptr %state, ptr %task, ptr %owner, ptr %fn, ptr %start, ptr %output) alwaysinline {
  store ptr %fn, ptr %state
  %entry = getelementptr ptr, ptr %state, i64 1
  store ptr %start, ptr %entry
  %region = getelementptr %Task, ptr %task, i32 0, i32 2
  store ptr %owner, ptr %region, !tbaa !17
  %saved = getelementptr %Task, ptr %task, i32 0, i32 12
  store ptr %state, ptr %saved, !tbaa !4
  %home = getelementptr %Task, ptr %task, i32 0, i32 11
  store ptr null, ptr %home, !tbaa !17
  ret void
}

define void @coroutine_local(ptr %state, ptr %task, ptr %cell, ptr %start) alwaysinline {
  %slot = getelementptr %State, ptr %state, i32 0, i32 4
  store ptr %cell, ptr %slot, !tbaa !17
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  call void @init_active(ptr %task, ptr null, ptr null, ptr null, ptr null)
  %home = getelementptr %Task, ptr %task, i32 0, i32 11
  store ptr %sp, ptr %home, !tbaa !17
  %entry = getelementptr ptr, ptr %state, i64 1
  store ptr %start, ptr %entry
  ret void
}

; A scoped call needs a stack image only when it crosses a native frame.
define internal void @ensure_owner(ptr %task) alwaysinline {
  %home = getelementptr %Task, ptr %task, i32 0, i32 11
  %address = load ptr, ptr %home, !tbaa !17
  %local = icmp ne ptr %address, null
  br i1 %local, label %create, label %done
create:
  %state_slot = getelementptr %Task, ptr %task, i32 0, i32 9
  %state = load ptr, ptr %state_slot, !tbaa !17
  %slot = getelementptr %State, ptr %state, i32 0, i32 4
  %cell = load ptr, ptr %slot, !tbaa !17
  %where = getelementptr ptr, ptr %cell, i64 1
  %dest = load ptr, ptr %where
  %owner = call ptr @MaterializeRegion(ptr %cell, ptr %dest)
  %region = getelementptr %Task, ptr %task, i32 0, i32 2
  store ptr %owner, ptr %region, !tbaa !17
  br label %done
done:
  ret void
}

define ptr @get_current_coroutine() alwaysinline {
  %task = load ptr, ptr @slice_current, !tbaa !22
  %root = icmp eq ptr %task, null
  br i1 %root, label %exception, label %current
exception:
  ret ptr @slice_uncaught
current:
  %slot = getelementptr %Task, ptr %task, i32 0, i32 9
  %state = load ptr, ptr %slot, !tbaa !17
  ret ptr %state
}

define i1 @coroutine_call(ptr %state, ptr %task, i1 %started) alwaysinline "frame-pointer"="all" {
  %flag = getelementptr %State, ptr %state, i32 0, i32 2
  %status = getelementptr %State, ptr %state, i32 0, i32 3
  %done = load i8, ptr %status, !tbaa !4
  %active = icmp eq i8 %done, 0
  br i1 %active, label %invoke, label %exit
invoke:
  %entry = getelementptr ptr, ptr %state, i64 1
  %fn = load ptr, ptr %entry
  store ptr null, ptr %entry
  %start = select i1 %started, ptr null, ptr %fn
  store i8 1, ptr %flag, !tbaa !4
  %saved = getelementptr %Task, ptr %task, i32 0, i32 9
  store ptr %state, ptr %saved, !tbaa !17
  %home = getelementptr %Task, ptr %task, i32 0, i32 11
  %address = load ptr, ptr %home, !tbaa !17
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %local = icmp eq ptr %address, %sp
  br i1 %local, label %confined, label %other
confined:
  call void @slice_run(ptr %task, ptr %start, ptr %state, i1 true) alwaysinline
  store i8 1, ptr %flag, !tbaa !4
  br label %exit
other:
  call void @ensure_owner(ptr %task)
  call void @slice_run(ptr %task, ptr %start, ptr %state, i1 false) noinline
  br label %exit
exit:
  ret i1 %active
}

define void @coroutine_yield() alwaysinline "frame-pointer"="all" {
  %task = load ptr, ptr @slice_current, !tbaa !22
  %frame = load ptr, ptr @slice_handlers, !tbaa !12
  %out = load ptr, ptr @output_region_frame, !tbaa !12
  %boundary = call ptr @CurrentRegionBoundary()
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %first = call i1 @checkpoint(ptr %task, ptr %sp)
  br i1 %first, label %leave, label %back, !prof !5
leave:
  %home = getelementptr %Task, ptr %task, i32 0, i32 11
  %bound = load ptr, ptr %home, !tbaa !17
  %resident = icmp eq ptr %bound, %sp
  br i1 %resident, label %transfer, label %copy
copy:
  call void @ensure_owner(ptr %task)
  call void @slice_park(ptr %task)
  br label %transfer
transfer:
  %slot = getelementptr %Task, ptr %task, i32 0, i32 3
  %caller = load ptr, ptr %slot, !tbaa !4
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture %task) memory(argmem: read, inaccessiblemem: write), !tbaa !4
  store ptr null, ptr @slice_current, !tbaa !22
  call void @jump(ptr %caller)
  unreachable
back:
  ; Its caller can change shared objects before resuming this yield.
  call void asm sideeffect "", "~{memory}"() memory(write), !tbaa !19
  call void @EffectContinue(ptr %task, i64 0, ptr %frame, ptr %out, ptr %boundary)
  ret void
}

define void @coroutine_yield_cold() cold noinline {
  %task = load ptr, ptr @slice_current, !tbaa !22
  %unhandled = icmp eq ptr %task, null
  br i1 %unhandled, label %fail, label %yield
fail:
  %value = getelementptr %State, ptr @slice_uncaught, i32 1
  %error = load { ptr, ptr, i64, i32, i32 }, ptr %value
  %result = getelementptr { ptr, ptr, i64, i32, i32 }, ptr %value, i32 1
  store { ptr, ptr, i64, i32, i32 } %error, ptr %result
  call void @report_uncaught()
  unreachable
yield:
  call void @coroutine_yield()
  ret void
}

; Resources are intrusive stack records. Pop before calling user code,
; since a release can itself perform an effect or abort.
define hidden { ptr, ptr, ptr } @ResourceRoot() alwaysinline {
  %caller = load ptr, ptr @resuming, !tbaa !22
  %offer = load ptr, ptr @offered, !tbaa !22
  %head = load ptr, ptr @slice_resources, !tbaa !8
  store ptr null, ptr @resuming, !tbaa !22
  store ptr null, ptr @offered, !tbaa !22
  store ptr null, ptr @slice_resources, !tbaa !8
  %a = insertvalue { ptr, ptr, ptr } poison, ptr %head, 0
  %b = insertvalue { ptr, ptr, ptr } %a, ptr %offer, 1
  %state = insertvalue { ptr, ptr, ptr } %b, ptr %caller, 2
  ret { ptr, ptr, ptr } %state
}

define hidden void @ResourceRootEnd(ptr %head, ptr %offer, ptr %caller) alwaysinline {
  store ptr %head, ptr @slice_resources, !tbaa !8
  store ptr %offer, ptr @offered, !tbaa !22
  store ptr %caller, ptr @resuming, !tbaa !22
  ret void
}

define hidden void @ResourceEnter(ptr %node, ptr %fn, ptr %frame) alwaysinline {
  %prev = load ptr, ptr @slice_resources, !tbaa !8
  %out = load ptr, ptr @output_region_frame, !tbaa !12
  %action = getelementptr ptr, ptr %node, i64 2
  %env = getelementptr ptr, ptr %node, i64 3
  %result = getelementptr ptr, ptr %node, i64 4
  store ptr %prev, ptr %node
  store ptr %fn, ptr %action
  store ptr %frame, ptr %env
  store ptr %out, ptr %result
  store ptr %node, ptr @slice_resources, !tbaa !8
  ret void
}

define hidden void @ReleaseResource(ptr %node, ptr %fn) alwaysinline {
  %prev = load ptr, ptr %node
  store ptr %prev, ptr @slice_resources, !tbaa !8
  %env = getelementptr ptr, ptr %node, i64 3
  %result = getelementptr ptr, ptr %node, i64 4
  %frame = load ptr, ptr %env
  %out = load ptr, ptr %result
  %old = call ptr @SetEffectFrame(ptr %frame)
  %was = call ptr @SetOutputRegionFrame(ptr %out)
  call void %fn(ptr %node)
  call void @RestoreOutputRegionFrame(ptr %was)
  store ptr %old, ptr @slice_handlers, !tbaa !12
  ret void
}

define hidden void @ResourceLeave(ptr %node) alwaysinline {
  %slot = getelementptr ptr, ptr %node, i64 2
  %fn = load ptr, ptr %slot
  call void @ReleaseResource(ptr %node, ptr %fn)
  ret void
}

define hidden void @ReleaseLocalScope(ptr %node) {
  %value = getelementptr %Resource, ptr %node, i32 1
  %region = load ptr, ptr %value
  call void @DropLocalRegion(ptr %region)
  ret void
}

define internal void @drain(ptr %limit, ptr %target) {
  br label %check
check:
  %node = load ptr, ptr @slice_resources, !tbaa !8
  %done = icmp eq ptr %node, %limit
  %empty = icmp eq ptr %node, null
  %stop = or i1 %done, %empty
  br i1 %stop, label %exit, label %release
release:
  %slot = getelementptr ptr, ptr %node, i64 2
  %fn = load ptr, ptr %slot
  %local = icmp eq ptr %fn, @ReleaseLocalScope
  %abort = icmp ne ptr %target, null
  %pending = and i1 %local, %abort
  br i1 %pending, label %defer, label %drop
defer:
  ; The handler can still read the argument. Retire its storage after the call.
  %prev = load ptr, ptr %node
  store ptr %prev, ptr @slice_resources, !tbaa !8
  %value = getelementptr %Resource, ptr %node, i32 1
  %region = load ptr, ptr %value
  %bucket = call ptr @RegionBoundaryBucket(ptr %target)
  call void @AbandonLocalRegion(ptr %region, ptr %bucket)
  br label %check
drop:
  call void @ReleaseResource(ptr %node, ptr %fn)
  br label %check
exit:
  ret void
}

; An abort can leave a suspended caller's taking block. Run its cleanup
; with that caller's native frames resident, then return to the handler.
define internal i1 @crosses(ptr %task, ptr %target) alwaysinline {
  %route = call ptr @EffectRoute(ptr %task)
  %here = call ptr @CurrentRegionBoundary()
  br label %find
find:
  %link = phi ptr [ %here, %0 ], [ %parent, %check ]
  %reached = icmp eq ptr %target, %link
  %end = icmp eq ptr %link, @empty_region_boundary
  %stop = or i1 %reached, %end
  br i1 %stop, label %exit, label %check
check:
  %parent = call ptr @RegionBoundaryParent(ptr %link)
  %bucket = load ptr, ptr %link
  %outside = icmp eq ptr %bucket, %route
  br i1 %outside, label %cross, label %find
cross:
  ret i1 true
exit:
  ret i1 false
}

define hidden void @release_callers(ptr %task, ptr %b, ptr %target) noinline "frame-pointer"="all" {
  %outside = call i1 @crosses(ptr %task, ptr %target)
  br i1 %outside, label %cross, label %exit
cross:
  %here = call ptr @CurrentRegionBoundary()
  %frame = load ptr, ptr @slice_handlers
  %output = load ptr, ptr @output_region_frame
  %resources = load ptr, ptr @slice_resources
  %slot = getelementptr %Task, ptr %task, i32 0, i32 3
  %caller = load ptr, ptr %slot
  %sp = call ptr @llvm.stacksave.p0() memory(none)
  %first = call i1 @checkpoint(ptr %task, ptr %sp)
  br i1 %first, label %unwind, label %returned
unwind:
  call void @slice_park(ptr %task)
  store ptr %b, ptr @unwind_to
  call void @jump(ptr %caller)
  unreachable
returned:
  ; A release method can itself suspend. The returning stack can have
  ; different cleanup and handler chains from the one we just unwound.
  call void asm sideeffect "", "~{memory}"() memory(readwrite)
  store ptr %frame, ptr @slice_handlers
  store ptr %output, ptr @output_region_frame
  store ptr %resources, ptr @slice_resources
  call void @SetRegionBoundary(ptr %here)
  br label %exit
exit:
  ret void
}

define hidden void @ResourceAbort(ptr %b) alwaysinline {
  call void @BorrowProtect()
  %current = load ptr, ptr @slice_resources, !tbaa !8
  %slot = getelementptr ptr, ptr %b, i64 5
  %base = load ptr, ptr %slot, !tbaa !17
  %limit = call ptr @llvm.ptrmask.p0.i64(ptr %base, i64 -4)
  %plain = icmp eq ptr %current, %limit
  %task = load ptr, ptr @offered, !tbaa !22
  %resumer = load ptr, ptr @resuming, !tbaa !22
  %outside = icmp eq ptr %task, null
  %initial = icmp eq ptr %resumer, null
  %alone = and i1 %outside, %initial
  %clean = and i1 %alone, %plain
  br i1 %clean, label %done, label %unwind
unwind:
  call void @unwind(ptr %b, ptr %task, ptr %limit)
  br label %done
done:
  ret void
}

define internal void @unwind(ptr %b, ptr %task, ptr %limit) noinline {
  ; A handler may retain its continuation and leave through an outer handler
  ; without ever reaching the ordinary return from the call.
  %present = icmp ne ptr %task, null
  %target = call ptr @EffectBoundary(ptr %b)
  br i1 %present, label %crossing, label %release
crossing:
  %leaves = call i1 @crosses(ptr %task, ptr %target)
  br i1 %leaves, label %check, label %release
check:
  %slot_offer = getelementptr %Task, ptr %task, i32 0, i32 4
  %offer = load ptr, ptr %slot_offer
  %live = icmp ne ptr %offer, null
  br i1 %live, label %pending, label %release
pending:
  %status = load i8, ptr %offer
  %saved = icmp eq i8 %status, 1
  br i1 %saved, label %park, label %release
park:
  store ptr null, ptr %slot_offer
  store ptr null, ptr @offered, !tbaa !22
  call void @slice_park(ptr %task)
  %active_link = call ptr @CurrentRegionBoundary()
  %outside = call ptr @ReapBoundary(ptr %active_link)
  %channel = getelementptr %Task, ptr %task, i32 0, i32 9
  %binding = load ptr, ptr %channel
  %link = call ptr @EffectBoundary(ptr %binding)
  call void @LeaveRegionBoundary(ptr %link)
  br label %release
release:
  call void @drain(ptr %limit, ptr %target)
  %resumer = load ptr, ptr @resuming, !tbaa !22
  %more = icmp ne ptr %resumer, null
  br i1 %more, label %cross, label %done
cross:
  call void @release_callers(ptr %resumer, ptr %b, ptr %target)
  br label %done
done:
  ret void
}

define hidden void @EffectAbort(ptr %b) alwaysinline noreturn {
  ; EnterHandlerBoundary pushed a private untracked head for the call.
  %here = call ptr @CurrentRegionBoundary()
  %head = load ptr, ptr %here, !tbaa !4
  call void @ReapRegions(ptr %head)
  %link = call ptr @EffectBoundary(ptr %b)
  %outer = call ptr @RegionBoundaryParent(ptr %here)
  %same = icmp eq ptr %link, %outer
  br i1 %same, label %finish, label %cleanup
cleanup:
  call void @SetRegionBoundary(ptr %outer)
  call void @ReapToBoundary(ptr %link)
  br label %finish
finish:
  %slot = getelementptr ptr, ptr %b, i64 2
  %ctx = load ptr, ptr %slot, !tbaa !17
  %root = icmp eq ptr %ctx, null
  br i1 %root, label %complete, label %return
complete:
  call void @end_root(ptr %b)
  unreachable
return:
  %mark = getelementptr ptr, ptr %b, i64 5
  %tag = load ptr, ptr %mark, !tbaa !17
  %bits = ptrtoint ptr %tag to i64
  %test = and i64 %bits, 2
  %solo = icmp eq i64 %test, 0
  %landing = select i1 %solo, ptr null, ptr %b
  store ptr %landing, ptr @slice_landing
  call void @detach()
  call void @llvm.eh.sjlj.longjmp(ptr nocapture %ctx) nomerge memory(read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}

define internal void @end_root(ptr %b) noinline noreturn {
  %task = call ptr @bound(ptr %b)
  %absent = icmp eq ptr %task, null
  br i1 %absent, label %exit, label %finish
finish:
  call void @complete(ptr %task)
  unreachable
exit:
  call void @exit(i32 0)
  unreachable
}

; A release method may leave via an outer handler. Put the stack image
; behind its resources so even that path returns the storage once.
define internal void @release_cancelled(ptr %node) {
  %slot = getelementptr %Resource, ptr %node, i32 1
  %task = load ptr, ptr %slot
  call void @discard(ptr %task)
  store ptr null, ptr %task, !tbaa !4
  call void @retire_call(ptr %task)
  ret void
}

define hidden void @EffectCancel(ptr %task, ptr %frame) {
  %guard = alloca { %Resource, ptr }, align 8
  %slot = getelementptr %Task, ptr %task, i32 0, i32 10
  %start = load ptr, ptr %slot
  %unused = icmp ne ptr %start, null
  br i1 %unused, label %fresh, label %cancel
fresh:
  %storage = call ptr @call_storage(ptr %task)
  %local = icmp eq ptr %storage, null
  br i1 %local, label %leave, label %save
save:
  call void @consume_call(ptr %task)
  call void @retire_call(ptr %task)
  br label %leave
cancel:
  call void @BorrowProtect()
  %offer = getelementptr %Task, ptr %task, i32 0, i32 4
  %flag = load ptr, ptr %offer
  %live = icmp ne ptr %flag, null
  br i1 %live, label %consume, label %attach
consume:
  store i8 0, ptr %flag
  br label %attach
attach:
  %head = getelementptr %Task, ptr %task, i32 0, i32 5
  %base = getelementptr %Task, ptr %task, i32 0, i32 6
  %first = load ptr, ptr %head
  %floor = load ptr, ptr %base
  %sp = getelementptr ptr, ptr %task, i64 2
  %low = load ptr, ptr %sp
  %image = getelementptr %Checkpoint, ptr %task, i32 0, i32 3
  %data = load ptr, ptr %image
  %origin = select i1 %live, ptr %low, ptr %data
  %delta = call i64 @distance(ptr %origin, ptr %low)
  %value = getelementptr %Resource, ptr %guard, i32 1
  store ptr %task, ptr %value
  call void @ResourceEnter(ptr %guard, ptr @release_cancelled, ptr %frame)
  %out = load ptr, ptr @output_region_frame, !tbaa !12
  br label %link
link:
  %cursor = phi ptr [ %first, %attach ], [ %next, %translate ]
  %tail = phi ptr [ @slice_resources, %attach ], [ %node, %translate ]
  %done = icmp eq ptr %cursor, %floor
  br i1 %done, label %release, label %translate
translate:
  %node = getelementptr i8, ptr %cursor, i64 %delta
  %next = load ptr, ptr %node
  store ptr %node, ptr %tail
  %env = getelementptr ptr, ptr %node, i64 3
  %dest = getelementptr ptr, ptr %node, i64 4
  store ptr %frame, ptr %env
  store ptr %out, ptr %dest
  br label %link
release:
  store ptr %guard, ptr %tail
  call void @drain(ptr %guard, ptr null)
  %route = call ptr @EffectRoute(ptr %task)
  call void @ReapRegions(ptr %route)
  call void @ResourceLeave(ptr %guard)
  br label %leave
leave:
  ret void
}

; Program entry. Default handlers live until their nested program returns.
define hidden void @EffectRoot() alwaysinline {
  store ptr @defaults, ptr @slice_handlers
  store ptr @empty_region_frame, ptr @output_region_frame
  store ptr null, ptr @slice_resources
  call void @SetRegionBoundary(ptr @empty_region_boundary)
  ret void
}

define hidden void @ProgramRoot(ptr %entry) alwaysinline {
  %head = call { ptr, ptr, ptr } @ResourceRoot()
  %pending = call ptr @SetPendingBorrow(ptr null)
  %link = alloca [2 x ptr]
  %frame = alloca [3 x ptr]
  %table = alloca ptr
  %cell = alloca [2 x ptr]
  %cont = alloca [2 x ptr]
  call void @EnterProgramBoundary(ptr %link)
  call void @InitRegionCell(ptr %cell, ptr null)
  call void @InitRegionCell(ptr %cont, ptr null)
  store ptr %cell, ptr %table, !tbaa !12
  %uniform = getelementptr i8, ptr %table, i64 1
  store [3 x ptr] zeroinitializer, ptr %frame
  store ptr %uniform, ptr %frame, !tbaa !12
  %slot = getelementptr ptr, ptr %frame, i64 2
  store ptr %cont, ptr %slot, !tbaa !12
  %old = call ptr @SetOutputRegionFrame(ptr %frame)
  %outer = call ptr @SetEffectFrame(ptr @defaults)
  call void %entry()
  store ptr %outer, ptr @slice_handlers, !tbaa !12
  call void @RestoreOutputRegionFrame(ptr %old)
  call void @release_cell(ptr %cont)
  call void @release_cell(ptr %cell)
  call void @LeaveRegionBoundary(ptr %link)
  %list = extractvalue { ptr, ptr, ptr } %head, 0
  %offer = extractvalue { ptr, ptr, ptr } %head, 1
  %caller = extractvalue { ptr, ptr, ptr } %head, 2
  %unused = call ptr @SetPendingBorrow(ptr %pending)
  call void @ResourceRootEnd(ptr %list, ptr %offer, ptr %caller)
  ret void
}

define internal void @release_cell(ptr %cell) alwaysinline {
  %region = load ptr, ptr %cell, !tbaa !19
  %empty = icmp eq ptr %region, null
  br i1 %empty, label %done, label %release
release:
  call void @TryRemoveRegion(ptr %region), !tbaa !24
  br label %done
done:
  ret void
}

define hidden void @ProgramHandler(ptr %factory, ptr %body, i32 %index, i1 %terminal) alwaysinline {
  %b = alloca %Binding
  %link = alloca [2 x ptr]
  %bucket = alloca ptr
  %value = alloca { ptr, ptr, i64, i32, i32 }
  %frame = alloca [2 x ptr]
  %storage = alloca [2 x ptr]
  %task = alloca %Task
  %cleanup = alloca ptr
  store ptr null, ptr %cleanup
  %ambient = call ptr @CurrentRegionBucket()
  %region = call ptr @CreateTrackedRegion(ptr %ambient, ptr %cleanup)
  call void @InitRegionCell(ptr %storage, ptr %region)
  %object = call { ptr, ptr, i64, i32, i32 } %factory(ptr %storage)
  store { ptr, ptr, i64, i32, i32 } %object, ptr %value
  %other = xor i32 %index, 1
  %peer = call ptr @EffectBinding(i32 %other)
  call void @InitEffectSlot(ptr %frame, i32 %other, ptr %peer)
  call void @InitEffectSlot(ptr %frame, i32 %index, ptr %b)
  %outer = call ptr @EnterRegionBoundary(ptr %link, ptr %bucket)
  store %Task zeroinitializer, ptr %task
  %owned = getelementptr %Task, ptr %task, i32 0, i32 2
  store ptr %region, ptr %owned, !tbaa !4
  %top = getelementptr %Task, ptr %task, i32 0, i32 1
  %end = call ptr @frame_end()
  store ptr %end, ptr %top
  %where = getelementptr %Task, ptr %task, i32 0, i32 7
  store ptr %bucket, ptr %where
  %target = select i1 %terminal, ptr null, ptr %task
  call void @bind(ptr %b, ptr %value, ptr @slice_absent, ptr null, ptr %link, ptr %target)
  %old = call ptr @SetEffectFrame(ptr %frame)
  call void %body()
  br i1 %terminal, label %leave, label %finish
finish:
  call void @EffectFinish(ptr %b)
  br label %leave
leave:
  store ptr %old, ptr @slice_handlers, !tbaa !12
  ; A projected output can acquire a region lazily without a local cleanup slot.
  call void @ReapRegions(ptr %bucket)
  call void @SetRegionBoundary(ptr %outer)
  call void @release_cell(ptr %cleanup)
  ret void
}

declare i64 @llvm.objectsize.i64.p0(ptr, i1 immarg, i1 immarg, i1 immarg)

; A fieldless receiver has no writes to carry across a jump.
define internal void @observe(ptr %address, i1 %returning) alwaysinline nounwind willreturn {
  %size = call i64 @llvm.objectsize.i64.p0(ptr %address, i1 false, i1 true, i1 false)
  %empty = icmp eq i64 %size, 0
  br i1 %empty, label %done, label %barrier
barrier:
  br i1 %returning, label %reload, label %publish
reload:
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture nofree %address) nofree nosync nounwind willreturn memory(write), !tbaa !19
  ret void
publish:
  call void asm sideeffect "", "r,~{memory}"(ptr nofree %address) nofree nosync nounwind willreturn memory(inaccessiblemem: write)
  ret void
done:
  ret void
}

define hidden void @EffectMemory(ptr nocapture %address) alwaysinline nounwind willreturn {
  call void @observe(ptr %address, i1 true)
  ret void
}

define hidden void @EffectPublish(ptr %address) alwaysinline nounwind willreturn {
  call void @observe(ptr %address, i1 false)
  ret void
}

define hidden void @ObserveProgram(ptr %value) alwaysinline {
  call void asm sideeffect "", "r,~{memory}"(ptr %value) memory(readwrite)
  ret void
}

define hidden void @EffectObjectMemory(ptr %object, ptr %type, ptr %empty) alwaysinline {
  %same = icmp eq ptr %type, %empty
  br i1 %same, label %done, label %observe
observe:
  %slot = getelementptr ptr, ptr %object, i64 1
  %data = load ptr, ptr %slot
  call void @EffectMemory(ptr %data)
  br label %done
done:
  ret void
}

define hidden void @EffectTypeBound(ptr %binding, ptr %types, i64 %count) alwaysinline {
  %task = call ptr @bound(ptr %binding)
  %none = icmp eq ptr %task, null
  br i1 %none, label %done, label %check
check:
  %slot = getelementptr %Task, ptr %task, i32 0, i32 1
  %end = getelementptr ptr, ptr %types, i64 %count
  %top = load ptr, ptr %slot
  %larger = icmp ugt ptr %end, %top
  %limit = select i1 %larger, ptr %end, ptr %top
  store ptr %limit, ptr %slot
  br label %done
done:
  ret void
}

define hidden void @EffectTailTarget(ptr %method) alwaysinline {
  store ptr %method, ptr @tail_method, !tbaa !22
  ret void
}

; A final call of the offered continuation can fall through to the
; suspended body. Ordinary calls of the handler still return normally.
define hidden { ptr, ptr } @EffectTailEnter(ptr %method, ptr %body) alwaysinline {
  %expected = load ptr, ptr @tail_method, !tbaa !22
  store ptr null, ptr @tail_method, !tbaa !22
  %match = icmp eq ptr %method, %expected
  %candidate = select i1 %match, ptr %body, ptr null
  %boundary = call ptr @CurrentRegionBoundary()
  %a = insertvalue { ptr, ptr } poison, ptr %candidate, 0
  %token = insertvalue { ptr, ptr } %a, ptr %boundary, 1
  ret { ptr, ptr } %token
}

define hidden void @EffectTailResume(ptr %body, { ptr, ptr } %token) alwaysinline {
  %task = extractvalue { ptr, ptr } %token, 0
  %saved = extractvalue { ptr, ptr } %token, 1
  %link = call ptr @CurrentRegionBoundary()
  %same = icmp eq ptr %saved, %link
  %matches = icmp eq ptr %body, %task
  %direct = and i1 %same, %matches
  br i1 %direct, label %continue, label %call
continue:
  %slot = getelementptr %Task, ptr %body, i32 0, i32 4
  %flag = load ptr, ptr %slot, !tbaa !4
  store i8 2, ptr %flag, !tbaa !4
  store ptr null, ptr %slot, !tbaa !4
  ret void
call:
  call void @EffectResume(ptr %body)
  ret void
}

!0 = !{!"coroutine memory"}
!1 = !{!"instruction pointer", !0, i64 0}
!2 = !{!"private", !14, i64 0}
!14 = !{!"published memory", !15, i64 0}
!15 = !{!"data memory", !0, i64 0}
!3 = !{!1, !1, i64 0}
!4 = !{!2, !2, i64 0}
; The paths ending in a jump are the ordinary first visits. A resumed
; checkpoint takes each edge once.
!5 = !{!"branch_weights", i32 1, i32 1}
; Every landing restores its own cleanup head before running user code.
; A transfer can observe the records but never the outgoing TLS pointer.
; Keep this distinction independent of all other PaulTalk memory classes.
!7 = !{!15, !15, i64 0}
!17 = !{!18, !18, i64 0}
!18 = !{!"binding identities", !0, i64 0}
!19 = !{!20, !20, i64 0}
!20 = !{!"program", !14, i64 0}
!8 = !{!9, !9, i64 0}
!9 = !{!"cleanup head", !0, i64 0}
!12 = !{!13, !13, i64 0}
!13 = !{!"active frames", !0, i64 0}
!16 = !{!14, !14, i64 0}

!22 = !{!23, !23, i64 0}
!23 = !{!"resumption state", !0, i64 0}

!24 = !{!25, !25, i64 0}
!25 = !{!"region registration", !14, i64 0}
