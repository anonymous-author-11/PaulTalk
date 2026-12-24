@audit = internal constant i1 true
@resuming = internal constant i1 true
@with_outputs = internal constant i1 true
@failure = global i32 0
@seen = global [5 x ptr] zeroinitializer
@generations = global [5 x i64] zeroinitializer
@values = global i32 0
@format = private constant [7 x i8] c"%d %d\0A\00"

declare noalias nonnull ptr @CreateLocalRegion()
declare void @RemoveLocalRegion(ptr)
declare ptr @OutputRegion(i32)
declare i64 @RegionGeneration(ptr)
declare void @setup_landing_pad(i32, ptr)
declare i32 @printf(ptr, ...)
declare void @abort()

define void @remember(ptr %handle, i32 %index) noinline {
  %slot = getelementptr [5 x ptr], ptr @seen, i32 0, i32 %index
  %counter = getelementptr [5 x i64], ptr @generations, i32 0, i32 %index
  %generation = call i64 @RegionGeneration(ptr %handle)
  store ptr %handle, ptr %slot
  store i64 %generation, ptr %counter
  ret void
}

define void @record(ptr %handle, i32 %index) alwaysinline {
  %enabled = load i1, ptr @audit
  br i1 %enabled, label %observe, label %exit
observe:
  call void @remember(ptr %handle, i32 %index)
  br label %exit
exit:
  ret void
}

define void @check(i32 %index, i64 %increment) alwaysinline {
  %enabled = load i1, ptr @audit
  br i1 %enabled, label %observe, label %exit
observe:
  %slot = getelementptr [5 x ptr], ptr @seen, i32 0, i32 %index
  %counter = getelementptr [5 x i64], ptr @generations, i32 0, i32 %index
  %handle = load ptr, ptr %slot
  %before = load i64, ptr %counter
  %after = call i64 @RegionGeneration(ptr %handle)
  %expected = add i64 %before, %increment
  %bad = icmp ne i64 %after, %expected
  %old = load i32, ptr @failure
  %checkpoint = add i32 %index, 1
  %value = select i1 %bad, i32 %checkpoint, i32 %old
  store i32 %value, ptr @failure
  br label %exit
exit:
  ret void
}

define void @helper(ptr %coro) {
  %temporary = call noalias nonnull ptr @CreateLocalRegion()
  call void @record(ptr %temporary, i32 2)
  %with_outputs = load i1, ptr @with_outputs
  br i1 %with_outputs, label %outputs, label %transfer
outputs:
  %external = call ptr @OutputRegion(i32 0)
  %internal = call ptr @OutputRegion(i32 1)
  call void @record(ptr %external, i32 3)
  call void @record(ptr %internal, i32 4)
  br label %transfer
transfer:
  %go = load i1, ptr @resuming
  br i1 %go, label %resume, label %exit
resume:
  call void @EffectResume(ptr %coro)
  br label %exit
exit:
  call void @RemoveLocalRegion(ptr %temporary)
  ret void
}

define void @handler(ptr %coro) {
  %nested = alloca { ptr, ptr }
  %nested_bucket = alloca ptr
  %frame = alloca [2 x ptr]
  %scratch = call noalias nonnull ptr @CreateLocalRegion()
  call void @record(ptr %scratch, i32 1)
  %buffer = call noalias ptr @Allocate(ptr %scratch, i64 4)
  store i32 17, ptr %buffer
  call void @EffectMemory(ptr %buffer)
  %previous = call ptr @EnterRegionBoundary(ptr %nested, ptr %nested_bucket)
  %with_outputs = load i1, ptr @with_outputs
  br i1 %with_outputs, label %outputs, label %invoke
outputs:
  %outside = call ptr @OutputRegionSlot(i32 0)
  %inside = call ptr @OutputRegionSlot(i32 1)
  %second = getelementptr [2 x ptr], ptr %frame, i32 0, i32 1
  store ptr %outside, ptr %frame
  store ptr %inside, ptr %second
  %old_frame = call ptr @SetOutputRegionFrame(ptr %frame)
  br label %invoke
invoke:
  %saved_frame = phi ptr [ null, %0 ], [ %old_frame, %outputs ]
  call void @helper(ptr %coro)
  br i1 %with_outputs, label %restore, label %finish
restore:
  call void @RestoreOutputRegionFrame(ptr %saved_frame)
  br label %finish
finish:
  call void @LeaveRegionBoundary(ptr %nested)
  %value = load i32, ptr %buffer
  store i32 %value, ptr @values
  call void @RemoveLocalRegion(ptr %scratch)
  ret void
}

define void @work(ptr %binding, ptr %outside, ptr %inside) {
  ; Match the compiler's fixed-allocation prefix before calls introduce control flow.
  %value = alloca { ptr, ptr, i64, i32, i32 }
  %capture = alloca %handler_capture
  %resume_boundary = alloca { ptr, ptr }
  %region_cell = alloca { ptr, ptr }
  %frame = alloca [2 x ptr]
  %region = call noalias nonnull ptr @CreateLocalRegion()
  call void @record(ptr %region, i32 0)
  %buffer = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 42, ptr %buffer
  %coro = call ptr @EffectCreate(ptr %region, i1 false)
  call void @InitRegionCell(ptr %region_cell, ptr %region)
  %state_slot = getelementptr ptr, ptr %value, i64 1
  store ptr %coro, ptr %state_slot
  %with_outputs = load i1, ptr @with_outputs
  br i1 %with_outputs, label %destinations, label %capture_entry
destinations:
  %second = getelementptr [2 x ptr], ptr %frame, i32 0, i32 1
  store ptr %outside, ptr %frame
  store ptr %inside, ptr %second
  %old_frame = call ptr @SetOutputRegionFrame(ptr %frame)
  br label %capture_entry
capture_entry:
  %saved_frame = phi ptr [ null, %0 ], [ %old_frame, %destinations ]
  %entry = call { i1, ptr, ptr, ptr } @EffectCapture(ptr %value, ptr %capture, ptr %resume_boundary, ptr %region_cell)
  %initial = extractvalue { i1, ptr, ptr, ptr } %entry, 0
  %handlers = extractvalue { i1, ptr, ptr, ptr } %entry, 1
  %outputs = extractvalue { i1, ptr, ptr, ptr } %entry, 2
  %boundary = extractvalue { i1, ptr, ptr, ptr } %entry, 3
  br i1 %initial, label %invoke, label %resumed
invoke:
  br i1 %with_outputs, label %handler_outputs, label %dispatch
handler_outputs:
  call void @RestoreOutputRegionFrame(ptr %outputs)
  br label %dispatch
dispatch:
  call void @handler(ptr %coro)
  call void @EffectReturned(ptr %value, ptr %binding, i1 false)
  br label %resumed
resumed:
  call void @EffectContinue(ptr %value, ptr %handlers, ptr %outputs, ptr %boundary)
  call void @check(i32 0, i64 0)
  call void @check(i32 1, i64 1)
  call void @check(i32 2, i64 1)
  br i1 %with_outputs, label %finish_outputs, label %exit
finish_outputs:
  call void @EffectMemory(ptr %outside)
  call void @EffectMemory(ptr %inside)
  call void @RestoreOutputRegionFrame(ptr %saved_frame)
  call void @check(i32 3, i64 0)
  call void @check(i32 4, i64 0)
  %owned_output = load ptr, ptr %inside
  call void @RemoveLocalRegion(ptr %owned_output)
  br label %exit
exit:
  call void @EffectMemory(ptr %buffer)
  %result = load i32, ptr %buffer
  store i32 %result, ptr @values
  call void @RemoveLocalRegion(ptr %region)
  ret void
}

define i32 @main() "disable-tail-calls"="true" {
  %outside = alloca { ptr, ptr }
  %inside = alloca { ptr, ptr }
  %binding = alloca %handler_binding
  %capture = alloca %handler_capture
  %bucket = alloca ptr
  %frame = alloca ptr
  call void @setup_landing_pad(i32 0, ptr null)
  call void @EffectRoot()
  %with_outputs = load i1, ptr @with_outputs
  br i1 %with_outputs, label %outside_cell, label %install
outside_cell:
  call void @InitRegionCell(ptr %outside, ptr null)
  br label %install
install:
  store ptr %binding, ptr %frame
  %initial = call i1 @EffectEnter(ptr %binding, ptr @values, ptr null, ptr %capture, ptr %bucket, ptr null)
  br i1 %initial, label %body, label %exit
body:
  %previous = call ptr @SetEffectFrame(ptr %frame)
  br i1 %with_outputs, label %inside_cell, label %run
inside_cell:
  call void @InitRegionCell(ptr %inside, ptr null)
  br label %run
run:
  call void @work(ptr %binding, ptr %outside, ptr %inside)
  br label %exit
exit:
  call void @EffectLeave(ptr %binding)
  call void @check(i32 0, i64 1)
  call void @check(i32 1, i64 1)
  call void @check(i32 2, i64 1)
  br i1 %with_outputs, label %outputs, label %done
outputs:
  call void @EffectMemory(ptr %outside)
  call void @check(i32 3, i64 0)
  call void @check(i32 4, i64 1)
  %unbound_output = load ptr, ptr %outside
  call void @RemoveLocalRegion(ptr %unbound_output)
  br label %done
done:
  %failure = load i32, ptr @failure
  %value = load i32, ptr @values
  call i32 (ptr, ...) @printf(ptr @format, i32 %value, i32 %failure)
  ret i32 %failure
}

define void @report_exception({ ptr, ptr } %exception) {
  call void @abort()
  unreachable
}
