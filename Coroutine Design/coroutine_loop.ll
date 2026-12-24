; Unknown-count alternating call/yield control, using the production runtime.
%loop_state = type { %coroutine, i32 }
@loop_limit = linkonce dso_local global i32 4
@loop_total = internal global i32 0
@loop_failure = internal global i32 0
@loop_format = private constant [7 x i8] c"%d %d\0A\00"

declare noalias ptr @CreateRegion() allockind("alloc") "alloc-family"="region"
declare void @RemoveRegionExact(ptr allocptr) allockind("free") "alloc-family"="region"
declare void @setup_landing_pad(i32, ptr)
declare i32 @printf(ptr, ...)
declare void @abort() noreturn nounwind

define hidden i32 @loop_count() noinline {
  %limit = load i32, ptr @loop_limit
  ret i32 %limit
}

define internal void @loop_body(ptr %state) {
entry:
  %limit = call i32 @loop_count()
  %exchange = getelementptr %loop_state, ptr %state, i32 0, i32 1
  %any = icmp ne i32 %limit, 0
  br i1 %any, label %loop, label %exit
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %loop ]
  %next = add i32 %i, 1
  store i32 %next, ptr %exchange, !tbaa !5
  call void @coroutine_yield()
  %old = load i32, ptr @loop_total
  %value = mul i32 %next, 10
  %total = add i32 %old, %value
  store i32 %total, ptr @loop_total
  %more = icmp ult i32 %next, %limit
  br i1 %more, label %loop, label %exit
exit:
  ret void
}

define i32 @main() "disable-tail-calls"="true" {
entry:
  call void @setup_landing_pad(i32 0, ptr null)
  %region = call noalias ptr @CreateRegion()
  %state_size = ptrtoint ptr getelementptr (%loop_state, ptr null, i32 1) to i64
  %active_size = ptrtoint ptr getelementptr (%coroutine_active, ptr null, i32 1) to i64
  %state = call noalias ptr @Allocate(ptr %region, i64 %state_size)
  %active = call noalias ptr @Allocate(ptr %region, i64 %active_size)
  call void @coroutine_init(ptr %state, ptr %active, ptr %region, ptr null, ptr @loop_body, ptr null)
  %size_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 7
  store i64 %state_size, ptr %size_slot, !tbaa !4
  %exchange = getelementptr %loop_state, ptr %state, i32 0, i32 1
  %limit = call i32 @loop_count()
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %value ]
  %started = icmp ne i32 %i, 0
  call i1 @coroutine_call(ptr %state, ptr %active, i1 %started)
  %finished = icmp eq i32 %i, %limit
  br i1 %finished, label %exit, label %value
value:
  %next = add i32 %i, 1
  %yielded = load i32, ptr %exchange, !tbaa !5
  %bad = icmp ne i32 %yielded, %next
  %failure = zext i1 %bad to i32
  %old_failure = load i32, ptr @loop_failure
  %failures = or i32 %old_failure, %failure
  store i32 %failures, ptr @loop_failure
  %old = load i32, ptr @loop_total
  %total = add i32 %old, %yielded
  store i32 %total, ptr @loop_total
  br label %loop
exit:
  call void @RemoveRegionExact(ptr allocptr %region)
  %answer = load i32, ptr @loop_total
  %error = load i32, ptr @loop_failure
  call i32 (ptr, ...) @printf(ptr @loop_format, i32 %answer, i32 %error)
  ret i32 0
}

define void @report_exception({ptr, ptr} %exception) {
  call void @abort()
  unreachable
}
