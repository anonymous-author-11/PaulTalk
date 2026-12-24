; Production allocator/handler audit. Compose with data_files/coro_runtime.ll.
; Captured handles keep reclamation observable through generation checks.
@seen = global [3 x ptr] zeroinitializer
@generations = global [3 x i64] zeroinitializer
@keeper = global ptr null
@keeper_generation = global i64 0
@environments_ok = global i1 false
@other_handlers = global ptr null
@other_outputs = global ptr null
@stack_size = global i64 4097
@format = private constant [10 x i8] c"%d %d %d\0A\00"

declare void @RemoveBoundRegion(ptr)
declare noalias nonnull ptr @CreateLocalRegion()
declare void @RemoveLocalRegion(ptr)
declare i64 @RegionGeneration(ptr)
declare noalias nonnull ptr @CreateRegion()
declare void @RemoveRegionExact(ptr)
declare void @setup_landing_pad(i32, ptr)
declare i32 @printf(ptr, ...)
declare void @abort() noreturn nounwind

define i1 @stack_order(i64 %size) noinline {
  %before = call ptr @llvm.stacksave(), !tbaa !22
  %storage = alloca i8, i64 %size, align 16
  store volatile i8 17, ptr %storage
  %after = call ptr @llvm.stacksave(), !tbaa !22
  %top = ptrtoint ptr %before to i64
  %bottom = ptrtoint ptr %after to i64
  %address = ptrtoint ptr %storage to i64
  %end = add i64 %address, %size
  %extent = sub i64 %top, %bottom
  %enough = icmp uge i64 %extent, %size
  %inside_bottom = icmp uge i64 %address, %bottom
  %inside_top = icmp ule i64 %end, %top
  %inside = and i1 %inside_bottom, %inside_top
  %ok = and i1 %enough, %inside
  call void @llvm.stackrestore(ptr %before)
  ret i1 %ok
}

define void @remember(ptr %handle, i32 %index) noinline {
  %slot = getelementptr [3 x ptr], ptr @seen, i32 0, i32 %index
  %counter = getelementptr [3 x i64], ptr @generations, i32 0, i32 %index
  %generation = call i64 @RegionGeneration(ptr %handle)
  store ptr %handle, ptr %slot
  store i64 %generation, ptr %counter
  ret void
}

define i1 @was_removed(i32 %index) noinline {
  %slot = getelementptr [3 x ptr], ptr @seen, i32 0, i32 %index
  %counter = getelementptr [3 x i64], ptr @generations, i32 0, i32 %index
  %handle = load ptr, ptr %slot
  %before = load i64, ptr %counter
  %after = call i64 @RegionGeneration(ptr %handle)
  %expected = add i64 %before, 1
  %removed = icmp eq i64 %after, %expected
  ret i1 %removed
}

define i32 @check() noinline {
  %first = call i1 @was_removed(i32 0)
  %middle = call i1 @was_removed(i32 1)
  %last = call i1 @was_removed(i32 2)
  %head_tail = and i1 %first, %last
  %all = and i1 %head_tail, %middle
  %result = zext i1 %all to i32
  ret i32 %result
}

define void @helper(i1 %stop, ptr %region) noinline {
  %binding = call ptr @EffectBinding(i32 0)
  br i1 %stop, label %abort, label %capture
abort:
  call void @EffectAbort(ptr %binding)
  br label %exit
capture:
  %coro = call ptr @EffectCreate(ptr %region, i1 false)
  %value = alloca { ptr, ptr, i64, i32, i32 }
  %capture_slots = alloca %handler_capture
  %resume_boundary = alloca { ptr, ptr }
  %region_cell = alloca { ptr, ptr }
  call void @InitRegionCell(ptr %region_cell, ptr %region)
  %state_slot = getelementptr ptr, ptr %value, i64 1
  store ptr %coro, ptr %state_slot
  %entry = call { i1, ptr, ptr, ptr } @EffectCapture(ptr %value, ptr %capture_slots, ptr %resume_boundary, ptr %region_cell)
  %initial = extractvalue { i1, ptr, ptr, ptr } %entry, 0
  %handlers = extractvalue { i1, ptr, ptr, ptr } %entry, 1
  %outputs = extractvalue { i1, ptr, ptr, ptr } %entry, 2
  %boundary = extractvalue { i1, ptr, ptr, ptr } %entry, 3
  br i1 %initial, label %invoke, label %resumed
invoke:
  store ptr @other_handlers, ptr @handler_frame
  store ptr @other_outputs, ptr @output_region_frame
  call void @EffectResume(ptr %coro)
  br label %resumed
resumed:
  call void @EffectContinue(ptr %value, ptr %handlers, ptr %outputs, ptr %boundary)
  %actual_handlers = load ptr, ptr @handler_frame
  %actual_outputs = load ptr, ptr @output_region_frame
  %handlers_ok = icmp eq ptr %handlers, %actual_handlers
  %outputs_ok = icmp eq ptr %outputs, %actual_outputs
  %ok = and i1 %handlers_ok, %outputs_ok
  store i1 %ok, ptr @environments_ok
  br label %exit
exit:
  ret void
}

define void @work(i1 %stop) noinline {
  %first = call noalias nonnull ptr @CreateLocalRegion()
  %middle = call noalias nonnull ptr @CreateLocalRegion()
  %last = call noalias nonnull ptr @CreateLocalRegion()
  call void @remember(ptr %first, i32 0)
  call void @remember(ptr %middle, i32 1)
  call void @remember(ptr %last, i32 2)
  call void @RemoveBoundRegion(ptr %middle)
  %data = call noalias ptr @Allocate(ptr %first, i64 4)
  store i32 17, ptr %data
  call void @helper(i1 %stop, ptr %first)
  call void @EffectMemory(ptr %data)
  call void @RemoveBoundRegion(ptr %first)
  call void @RemoveBoundRegion(ptr %last)
  ret void
}

define i32 @main() "disable-tail-calls"="true" {
  call void @setup_landing_pad(i32 0, ptr null)
  call void @EffectRoot()
  %size = load volatile i64, ptr @stack_size
  %ordered = call i1 @stack_order(i64 %size)
  br i1 %ordered, label %run, label %bad_stack
bad_stack:
  ret i32 2
run:
  %outer = alloca { ptr, ptr }
  %outer_bucket = alloca ptr
  %previous_boundary = call ptr @EnterRegionBoundary(ptr %outer, ptr %outer_bucket)
  %keep = call noalias nonnull ptr @CreateRegion()
  store ptr %keep, ptr @keeper
  %generation = call i64 @RegionGeneration(ptr %keep)
  store i64 %generation, ptr @keeper_generation
  %data = call noalias ptr @Allocate(ptr %keep, i64 4)
  store i32 42, ptr %data
  %binding = alloca %handler_binding
  %capture = alloca %handler_capture
  %cell = alloca { ptr, ptr }
  call void @InitRegionCell(ptr %cell, ptr null)
  %frame = alloca ptr
  store ptr %binding, ptr %frame
  %initial = call i1 @EffectEnter(ptr %binding, ptr %data, ptr null, ptr %capture, ptr null, ptr %cell)
  br i1 %initial, label %body, label %exit
body:
  %previous = call ptr @SetEffectFrame(ptr %frame)
  call void @work(i1 false)
  %normal = call i32 @check()
  %environments = load i1, ptr @environments_ok
  %environments_int = zext i1 %environments to i32
  %ignored = call i32 (ptr, ...) @printf(ptr @format, i32 %normal, i32 %environments_int, i32 0)
  br i1 %environments, label %aborting, label %failed
failed:
  ret i32 1
aborting:
  call void @work(i1 true)
  br label %exit
exit:
  call void @EffectLeave(ptr %binding)
  call void @EffectMemory(ptr %cell)
  %actual_boundary = call ptr @CurrentRegionBoundary()
  %restored = icmp eq ptr %actual_boundary, %outer
  call void @EffectMemory(ptr %data)
  %removed = call i32 @check()
  %kept = load ptr, ptr @keeper
  %before = load i64, ptr @keeper_generation
  %after = call i64 @RegionGeneration(ptr %kept)
  %unchanged = icmp eq i64 %before, %after
  %live = and i1 %unchanged, %restored
  %live_integer = zext i1 %live to i32
  %value = load i32, ptr %data
  %printed = call i32 (ptr, ...) @printf(ptr @format, i32 %removed, i32 %live_integer, i32 %value)
  %backing = load ptr, ptr %cell
  call void @RemoveLocalRegion(ptr %backing)
  call void @RemoveRegionExact(ptr %kept)
  call void @LeaveRegionBoundary(ptr %outer)
  ret i32 0
}

define void @report_exception({ ptr, ptr } %exception) {
  call void @abort()
  unreachable
}
