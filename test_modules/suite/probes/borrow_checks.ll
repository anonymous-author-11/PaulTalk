; Diagnostic-only allocation registry. Never dereference an allocation after release.
declare i32 @printf(ptr, ...)
declare i32 @fflush(ptr)
declare void @llvm.trap() cold noreturn nounwind
@probe_regions = internal global [64 x ptr] zeroinitializer
@probe_generations = internal global [64 x i64] zeroinitializer
@probe_buffers = internal global [64 x ptr] zeroinitializer
@probe_size = internal global i32 0
@probe_bad_reads = internal global i32 0
@probe_format = private constant [41 x i8] c"LIFETIME %d allocated=%d live=%d bad=%d\0A\00"

define internal i64 @probe_generation(ptr %handle) alwaysinline {
  %header = call ptr @RegionHeaderFromHandle(ptr %handle)
  %slot = getelementptr %RegionHeader, ptr %header, i32 0, i32 1
  %value = load i64, ptr %slot
  ret i64 %value
}

define internal i1 @probe_alive(i32 %index) alwaysinline {
  %slot = getelementptr [64 x ptr], ptr @probe_regions, i32 0, i32 %index
  %region = load ptr, ptr %slot
  %generation_slot = getelementptr [64 x i64], ptr @probe_generations, i32 0, i32 %index
  %expected = load i64, ptr %generation_slot
  %actual = call i64 @probe_generation(ptr %region)
  %alive = icmp eq i64 %actual, %expected
  ret i1 %alive
}

define internal i32 @probe_live() noinline {
entry:
  %size = load i32, ptr @probe_size
  br label %loop
loop:
  %index = phi i32 [ 0, %entry ], [ %next, %body ]
  %count = phi i32 [ 0, %entry ], [ %added, %body ]
  %more = icmp ult i32 %index, %size
  br i1 %more, label %body, label %exit
body:
  %alive = call i1 @probe_alive(i32 %index)
  %wide = zext i1 %alive to i32
  %added = add i32 %count, %wide
  %next = add i32 %index, 1
  br label %loop
exit:
  ret i32 %count
}

define internal void @probe_allocation(ptr %handle, ptr %buffer, i64 %bytes) noinline {
  %watched = icmp eq i64 %bytes, 1048584
  br i1 %watched, label %record, label %exit
record:
  %index = load i32, ptr @probe_size
  %fits = icmp ult i32 %index, 64
  br i1 %fits, label %store, label %overflow
overflow:
  call void @llvm.trap()
  unreachable
store:
  %slot = getelementptr [64 x ptr], ptr @probe_regions, i32 0, i32 %index
  store ptr %handle, ptr %slot
  %generation = call i64 @probe_generation(ptr %handle)
  %generation_slot = getelementptr [64 x i64], ptr @probe_generations, i32 0, i32 %index
  store i64 %generation, ptr %generation_slot
  %buffer_slot = getelementptr [64 x ptr], ptr @probe_buffers, i32 0, i32 %index
  %data = getelementptr i8, ptr %buffer, i64 8
  store ptr %data, ptr %buffer_slot
  %size = add i32 %index, 1
  store i32 %size, ptr @probe_size
  br label %exit
exit:
  ret void
}

define i32 @checked_read({ ptr } %argument) noinline {
entry:
  %buffer = extractvalue { ptr } %argument, 0
  %size = load i32, ptr @probe_size
  br label %loop
loop:
  %index = phi i32 [ %size, %entry ], [ %previous, %body ]
  %more = icmp ne i32 %index, 0
  br i1 %more, label %body, label %dead
body:
  %previous = sub i32 %index, 1
  %slot = getelementptr [64 x ptr], ptr @probe_buffers, i32 0, i32 %previous
  %candidate = load ptr, ptr %slot
  %match = icmp eq ptr %candidate, %buffer
  br i1 %match, label %check, label %loop
check:
  %alive = call i1 @probe_alive(i32 %previous)
  br i1 %alive, label %read, label %dead
read:
  %value = load i32, ptr %buffer
  ret i32 %value
dead:
  %old = load i32, ptr @probe_bad_reads
  %next = add i32 %old, 1
  store i32 %next, ptr @probe_bad_reads
  ret i32 -1
}

define void @check_regions(i32 %stage) noinline {
  %size = load i32, ptr @probe_size
  %live = call i32 @probe_live()
  %bad = load i32, ptr @probe_bad_reads
  call i32 (ptr, ...) @printf(ptr @probe_format, i32 %stage, i32 %size, i32 %live, i32 %bad)
  call i32 @fflush(ptr null)
  ret void
}
