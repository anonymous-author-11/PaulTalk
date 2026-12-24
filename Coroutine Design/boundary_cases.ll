; Region-placement inputs below stand for alias/liveness facts supplied by the
; experiment. This file does not implement their inference in the compiler.

@boundary_audit = constant i1 true
@boundary_shared = internal constant i1 false
@boundary_output = internal constant i1 false
@boundary_independent = internal constant i1 false
@boundary_drop = internal constant i1 false
@boundary_pending = internal constant i1 false
@boundary_checked = internal constant i1 false
@boundary_touch = internal constant i1 false
@boundary_rounds = internal constant i32 1

@boundary_inner = internal global ptr null
@boundary_outer = internal global ptr null
@boundary_local = internal global ptr null
@boundary_replacement = internal global ptr null
@boundary_replacement_generation = internal global i64 0
@boundary_base = internal global ptr null
@boundary_base_generation = internal global i64 0
@boundary_raw_cut = internal global i32 -1
@boundary_observed = internal global i64 0
@boundary_calls = internal global i32 0

declare noalias nonnull ptr @BoundCreate(ptr)
declare void @BoundRemove(ptr)
declare void @BoundReap(ptr)
declare void @BoundRemoveChecked(ptr, i64)
declare i64 @RegionGeneration(ptr)
declare i32 @RegionId(ptr)
declare ptr @OutputRegion(i32)
@bound_live = external global i32
@bound_reaped = external global i32
@bound_skipped = external global i32

define internal ptr @boundary_current() alwaysinline {
  ret ptr @boundary_inner
}

define internal void @boundary_mixed_handler(ptr %value, i32 %argument, ptr %coro) {
  %calls = load i32, ptr @boundary_calls
  %next = add i32 %calls, 1
  store i32 %next, ptr @boundary_calls
  %odd = and i32 %calls, 1
  %queue = icmp ne i32 %odd, 0
  br i1 %queue, label %later, label %now
later:
  call void @queue_handler(ptr %value, i32 %argument, ptr %coro)
  ret void
now:
  call void @resume_handler(ptr %value, i32 %argument, ptr %coro)
  ret void
}

define internal void @boundary_observe(ptr %handle) alwaysinline {
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %observe, label %exit
observe:
  call void @boundary_observe_inner(ptr %handle)
  br label %exit
exit:
  ret void
}

define internal void @boundary_observe_inner(ptr %handle) noinline {
  %id = call i32 @RegionId(ptr %handle)
  %wide = zext i32 %id to i64
  %old = load i64, ptr @boundary_observed
  %scaled = mul i64 %old, 33
  %next = add i64 %scaled, %wide
  store i64 %next, ptr @boundary_observed
  ret void
}

define internal void @boundary_check(i32 %checkpoint, i1 %ok) alwaysinline {
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %check, label %exit
check:
  %actual = zext i1 %ok to i32
  call void @effect_check(i32 %checkpoint, i32 %actual, i32 1)
  br label %exit
exit:
  ret void
}

define internal ptr @boundary_base_region() alwaysinline {
  %coro = load ptr, ptr @effect_running
  %slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 3
  %region = load ptr, ptr %slot
  %generation = call i64 @RegionGeneration(ptr %region)
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %record, label %exit
record:
  store ptr %region, ptr @boundary_base
  store i64 %generation, ptr @boundary_base_generation
  br label %exit
exit:
  ret ptr %region
}

define internal void @boundary_abort_helper(i32 %value) {
  call void @effect_abort(i32 0, i32 %value)
  ret void
}

define internal void @boundary_abort_work() {
  %base = call ptr @boundary_base_region()
  %frame = load ptr, ptr @effect_frame
  %binding = load ptr, ptr %frame
  %sp_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 3, i32 0, i32 2
  %target_sp = load ptr, ptr %sp_slot
  %sp = call ptr @llvm.stacksave()
  %below = icmp ult ptr %sp, %target_sp
  %raw = zext i1 %below to i32
  store i32 %raw, ptr @boundary_raw_cut
  %bucket = call ptr @boundary_current()
  %region = call noalias ptr @BoundCreate(ptr %bucket)
  %data = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 9, ptr %data
  %touch = load i1, ptr @boundary_touch
  br i1 %touch, label %opaque_use, label %invoke
opaque_use:
  call void @EffectMemory(ptr %data)
  br label %invoke
invoke:
  %value = load i32, ptr %data
  call void @boundary_abort_helper(i32 %value)
  call void @BoundRemove(ptr %region)
  ret void
}

define internal void @boundary_pair_work() {
  %base = call ptr @boundary_base_region()
  %bucket = call ptr @boundary_current()
  %region = call noalias ptr @BoundCreate(ptr %bucket)
  %data = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 9, ptr %data
  %value = load i32, ptr %data
  call void @abort_handler(ptr @effect_total, i32 %value)
  call void @BoundRemove(ptr %region)
  call void @BoundReap(ptr %bucket)
  ret void
}

define internal void @boundary_nested_work() {
  %base = call ptr @boundary_base_region()
  %bucket = call ptr @boundary_current()
  %outer = call noalias ptr @BoundCreate(ptr @boundary_outer)
  %outer_generation = call i64 @RegionGeneration(ptr %outer)
  %first = call noalias ptr @BoundCreate(ptr %bucket)
  %middle = call noalias ptr @BoundCreate(ptr %bucket)
  %last = call noalias ptr @BoundCreate(ptr %bucket)
  call void @BoundRemove(ptr %middle)
  call void @BoundReap(ptr %bucket)
  %after = call i64 @RegionGeneration(ptr %outer)
  %survived = icmp eq i64 %outer_generation, %after
  call void @boundary_check(i32 100, i1 %survived)
  call void @BoundRemove(ptr %outer)
  call void @BoundReap(ptr @boundary_outer)
  ret void
}

define internal void @boundary_capture_work() {
entry:
  %base = call ptr @boundary_base_region()
  %shared = load i1, ptr @boundary_shared
  %output = load i1, ptr @boundary_output
  %provided = or i1 %shared, %output
  br i1 %shared, label %ready, label %destination
destination:
  br i1 %output, label %caller_slot, label %local
caller_slot:
  %supplied = call ptr @OutputRegion(i32 0)
  br label %ready
local:
  %independent = load i1, ptr @boundary_independent
  %bucket = call ptr @boundary_current()
  %boundary = select i1 %independent, ptr null, ptr %bucket
  %created = call noalias ptr @BoundCreate(ptr %boundary)
  br label %ready
ready:
  %region = phi ptr [ %base, %entry ], [ %supplied, %caller_slot ], [ %created, %local ]
  %generation = call i64 @RegionGeneration(ptr %region)
  %data = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 17, ptr %data
  br label %loop
loop:
  %iteration = phi i32 [ 0, %ready ], [ %next_iteration, %advance ]
  %expected_value = add i32 %iteration, 17
  call void @effect_invoke(i32 0, i32 7)
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %check, label %read
check:
  %now = call i64 @RegionGeneration(ptr %region)
  %live = icmp eq i64 %now, %generation
  call void @boundary_check(i32 101, i1 %live)
  ; Negative controls report the premature removal without dereferencing freed data.
  br i1 %live, label %read, label %exit
read:
  %actual = load i32, ptr %data
  %correct = icmp eq i32 %actual, %expected_value
  call void @boundary_check(i32 102, i1 %correct)
  br label %advance
advance:
  %next_value = add i32 %actual, 1
  store i32 %next_value, ptr %data
  %next_iteration = add i32 %iteration, 1
  %rounds = load i32, ptr @boundary_rounds
  %more = icmp ult i32 %next_iteration, %rounds
  br i1 %more, label %loop, label %done
done:
  br i1 %provided, label %exit, label %remove
remove:
  call void @BoundRemove(ptr %region)
  br label %exit
exit:
  ret void
}

define internal void @boundary_pending_helper(ptr %data) {
  %value = load i32, ptr %data
  call void @effect_invoke(i32 0, i32 %value)
  ret void
}

define internal void @boundary_pending_work() {
  %base = call ptr @boundary_base_region()
  %bucket = call ptr @boundary_current()
  %region = call noalias ptr @BoundCreate(ptr %bucket)
  store ptr %region, ptr @boundary_local
  %generation = call i64 @RegionGeneration(ptr %region)
  %data = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 17, ptr %data
  call void @boundary_pending_helper(ptr %data)
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %check_bucket, label %cleanup
check_bucket:
  %head = load volatile ptr, ptr %bucket
  %empty = icmp eq ptr %head, null
  call void @boundary_check(i32 107, i1 %empty)
  br label %cleanup
cleanup:
  %checked = load i1, ptr @boundary_checked
  br i1 %checked, label %guarded, label %plain
guarded:
  call void @BoundRemoveChecked(ptr %region, i64 %generation)
  br label %exit
plain:
  call void @BoundRemove(ptr %region)
  br label %exit
exit:
  ret void
}

define internal void @boundary_interference() noinline {
  %pending = load i1, ptr @boundary_pending
  %bucket = select i1 %pending, ptr @boundary_outer, ptr @boundary_inner
  %region = call noalias ptr @BoundCreate(ptr %bucket)
  %data = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 888, ptr %data
  br i1 %pending, label %keep, label %remove
keep:
  %generation = call i64 @RegionGeneration(ptr %region)
  store ptr %region, ptr @boundary_replacement
  store i64 %generation, ptr @boundary_replacement_generation
  %old = load ptr, ptr @boundary_local
  %reused = icmp eq ptr %old, %region
  call void @boundary_check(i32 103, i1 %reused)
  br label %exit
remove:
  call void @BoundReap(ptr @boundary_inner)
  br label %exit
exit:
  ret void
}

define internal void @boundary_finish() {
  %pending = load i1, ptr @boundary_pending
  br i1 %pending, label %replacement, label %base
replacement:
  %region = load ptr, ptr @boundary_replacement
  %expected = load i64, ptr @boundary_replacement_generation
  %actual = call i64 @RegionGeneration(ptr %region)
  %preserved = icmp eq i64 %expected, %actual
  call void @boundary_check(i32 104, i1 %preserved)
  call void @BoundReap(ptr @boundary_outer)
  br label %base
base:
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %check_base, label %exit
check_base:
  %root = load ptr, ptr @boundary_base
  %before = load i64, ptr @boundary_base_generation
  %after = call i64 @RegionGeneration(ptr %root)
  %expected_after = add i64 %before, 1
  %removed = icmp eq i64 %after, %expected_after
  call void @boundary_check(i32 105, i1 %removed)
  br label %exit
exit:
  ret void
}
