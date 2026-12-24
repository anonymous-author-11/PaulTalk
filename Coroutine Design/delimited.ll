; Returning, handler-delimited continuations. The ordinary body and handler
; functions retain ordinary native signatures. Appended to a probe-only variant
; of coro_runtime.ll; production coroutine entry points are not changed.

%delim_task = type { i8, [3 x ptr], %stack_copy, ptr, ptr, ptr, ptr }
%delim_tag = type { i32, ptr }
@delim_caller = hidden thread_local(localexec) global [3 x ptr] zeroinitializer
@delim_current = internal thread_local(localexec) global ptr null
@delim_backup = internal thread_local(localexec) global ptr null
@delim_base = hidden thread_local(localexec) global i32 0
@delim_local = hidden thread_local(localexec) global ptr null
@delim_handler = internal global ptr null
@delim_total = internal global i32 0
@delim_pending = internal global ptr null
@delim_returns = internal global i32 0
@delim_failure = internal global i32 0
@delim_shared = internal global ptr null
@delim_iterations = linkonce dso_local global i32 4

declare noalias ptr @CreateRegion() allockind("alloc") "alloc-family"="region"
declare void @RemoveRegionExact(ptr allocptr) allockind("free") "alloc-family"="region"
declare void @setup_landing_pad(i32, ptr)
declare i32 @printf(ptr, ...)
declare void @abort() noreturn nounwind

define internal void @delim_check(i32 %actual, i32 %expected, i32 %where) alwaysinline {
  %bad = icmp ne i32 %actual, %expected
  %old = load i32, ptr @delim_failure
  %empty = icmp eq i32 %old, 0
  %first = and i1 %bad, %empty
  %result = select i1 %first, i32 %where, i32 %old
  store i32 %result, ptr @delim_failure
  ret void
}

define internal i32 @delim_tag_value() alwaysinline {
  %local = load ptr, ptr @delim_local
  %present = icmp ne ptr %local, null
  br i1 %present, label %inner, label %outer
inner:
  %value = load i32, ptr %local
  ret i32 %value
outer:
  %base = load i32, ptr @delim_base
  ret i32 %base
}

define internal ptr @delim_new(ptr %region) alwaysinline {
  %size = ptrtoint ptr getelementptr (%delim_task, ptr null, i32 1) to i64
  %task = call noalias ptr @Allocate(ptr %region, i64 %size)
  %region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  store ptr %region, ptr %region_slot, !tbaa !11
  ret ptr %task
}

define internal void @delim_run(ptr %task, ptr %body) alwaysinline {
entry:
  %capture = alloca %handler_capture, align 8
  %started = icmp eq ptr %body, null
  br i1 %started, label %enter, label %install
install:
  %return_slot = call ptr @llvm.addressofreturnaddress()
  %top = getelementptr ptr, ptr %return_slot, i64 1
  %top_slot = getelementptr %delim_task, ptr %task, i32 0, i32 3
  store ptr %top, ptr %top_slot, !tbaa !4
  br label %enter
enter:
  %parent_task = load ptr, ptr @delim_current, !tbaa !4
  store ptr %task, ptr @delim_current, !tbaa !4
  %parent_caller = load [3 x ptr], ptr @delim_caller
  %parent_backup = load ptr, ptr @delim_backup, !tbaa !27
  %old_base = load i32, ptr @delim_base
  %old_local = load ptr, ptr @delim_local
  %base = call i32 @delim_tag_value()
  %task_local_slot = getelementptr %delim_task, ptr %task, i32 0, i32 6
  %task_local = load ptr, ptr %task_local_slot, !tbaa !4
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %flag = load ptr, ptr %flag_slot, !tbaa !4
  %resident = icmp ne ptr %flag, null
  %mark = and i1 %started, %resident
  br i1 %mark, label %immediate, label %prepare
immediate:
  store i1 true, ptr %flag, !tbaa !25
  br label %prepare
prepare:
  %sp = call ptr @llvm.stacksave() memory(none)
  %fp = call ptr @llvm.localaddress() memory(none)
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %callee_sp = call ptr @load_context_sp(ptr %context)
  %same_sp = icmp eq ptr %callee_sp, %sp
  %same = and i1 %resident, %same_sp
  %different = xor i1 %same, true
  %needs_copy = and i1 %started, %different
  br i1 %needs_copy, label %allocate, label %call
allocate:
  %created = call noalias ptr @CreateRegion()
  %active_size = ptrtoint ptr getelementptr (%coroutine_active, ptr null, i32 1) to i64
  %record = call noalias ptr @Allocate(ptr %created, i64 %active_size)
  %region_slot = getelementptr %coroutine_active, ptr %record, i32 0, i32 1
  store ptr %created, ptr %region_slot, !tbaa !11
  %size_slot = getelementptr %coroutine_active, ptr %record, i32 0, i32 0, i32 7
  %state_size = ptrtoint ptr getelementptr (%delim_task, ptr null, i32 1) to i64
  store i64 %state_size, ptr %size_slot, !tbaa !4
  br label %call
call:
  %active = phi ptr [ %record, %allocate ], [ null, %prepare ]
  %region = phi ptr [ %created, %allocate ], [ null, %prepare ]
  store ptr %active, ptr @delim_backup, !tbaa !27
  store i32 %base, ptr @delim_base
  store ptr %task_local, ptr @delim_local
  %first = call i1 @save_effect_ip(ptr @delim_caller, ptr %capture)
  br i1 %first, label %dispatch, label %after
dispatch:
  call void @save_context(ptr @delim_caller, ptr %sp, ptr %fp)
  br i1 %started, label %resume, label %start
start:
  call void %body()
  br label %after
resume:
  %done_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  %done_byte = load i8, ptr %done_slot, !tbaa !5
  %done = icmp ne i8 %done_byte, 0
  br i1 %done, label %after, label %transfer
transfer:
  call void @delim_observe(ptr @delim_caller)
  call void @delim_observe(ptr @delim_backup)
  %shared = xor i1 %needs_copy, true
  call void @delim_resume(ptr %active, ptr %task, i1 %shared)
  call void @coroutine_jump(ptr %context)
  br label %after
after:
  br i1 %needs_copy, label %preserve, label %leave
preserve:
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  br label %leave
leave:
  call void @EffectMemory(ptr null)
  store ptr %parent_task, ptr @delim_current, !tbaa !4
  store [3 x ptr] %parent_caller, ptr @delim_caller
  store ptr %parent_backup, ptr @delim_backup, !tbaa !27
  store i32 %old_base, ptr @delim_base
  store ptr %old_local, ptr @delim_local
  br i1 %needs_copy, label %remove, label %returned
remove:
  call void @RemoveRegionExact(ptr allocptr %region)
  br label %returned
returned:
  ret void
}

define internal void @delim_finish() alwaysinline {
  %task = load ptr, ptr @delim_current, !tbaa !4
  %done = getelementptr %delim_task, ptr %task, i32 0, i32 0
  store i8 1, ptr %done, !tbaa !5
  call void @coroutine_jump(ptr @delim_caller)
  ret void
}

define internal void @delim_invoke(i32 %argument) alwaysinline {
entry:
  %capture = alloca %handler_capture, align 8
  %resumed = alloca i1
  %task = load ptr, ptr @delim_current, !tbaa !4
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %local_slot = getelementptr %delim_task, ptr %task, i32 0, i32 6
  %copy = getelementptr %delim_task, ptr %task, i32 0, i32 2
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %local = load ptr, ptr @delim_local
  %sp = call ptr @llvm.stacksave() memory(none)
  %fp = call ptr @llvm.localaddress()
  %first = call i1 @save_effect_ip(ptr %context, ptr %capture)
  br i1 %first, label %invoke, label %resume
invoke:
  %done_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  store i8 0, ptr %done_slot, !tbaa !5
  call void @save_context(ptr %context, ptr %sp, ptr %fp)
  store i64 0, ptr %size_slot, !tbaa !4
  store i1 false, ptr %resumed, !tbaa !25
  store ptr %resumed, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr %local_slot, !tbaa !4
  %handler = load ptr, ptr @delim_handler
  call void %handler(i32 %argument, ptr %task)
  %was_resumed = load i1, ptr %resumed, !tbaa !25
  br i1 %was_resumed, label %leave, label %park
park:
  ; A returning handler parks the task, never its current resumer's return path.
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  call void @delim_park(ptr %task, ptr %sp)
  store ptr null, ptr %flag_slot, !tbaa !4
  br label %leave
leave:
  call void @coroutine_jump(ptr @delim_caller)
  br label %resume
resume:
  ; Only the active invocation and the outer tag are supplied by the new caller.
  call void @delim_control(ptr @delim_caller)
  call void @delim_control(ptr @delim_backup)
  call void @EffectMemory(ptr @delim_base) memory(argmem: write)
  store i64 0, ptr %size_slot, !tbaa !4
  store ptr null, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr @delim_local
  ret void
}

define hidden void @delim_park(ptr %task, ptr %sp) noinline {
  %copy = getelementptr %delim_task, ptr %task, i32 0, i32 2
  %top_slot = getelementptr %delim_task, ptr %task, i32 0, i32 3
  %region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  %top = load ptr, ptr %top_slot, !tbaa !4
  %region = load ptr, ptr %region_slot, !tbaa !11
  call void @save_copy(ptr %copy, ptr %region, ptr %top, ptr %sp)
  ret void
}

define internal void @delim_immediate(i32 %argument, ptr %task) {
  %old = load i32, ptr @delim_total
  %value = add i32 %old, %argument
  store i32 %value, ptr @delim_total
  call void @delim_run(ptr %task, ptr null)
  %after = load i32, ptr @delim_total
  %result = add i32 %after, 100
  store i32 %result, ptr @delim_total
  %returns = load i32, ptr @delim_returns
  %next = add i32 %returns, 1
  store i32 %next, ptr @delim_returns
  ret void
}

define internal void @delim_queue(i32 %argument, ptr %task) {
  %old = load i32, ptr @delim_total
  %value = add i32 %old, %argument
  store i32 %value, ptr @delim_total
  store ptr %task, ptr @delim_pending
  ret void
}

define internal void @delim_helper(i32 %value) {
  call void @delim_invoke(i32 %value)
  ret void
}

define hidden i32 @delim_count() noinline {
  %count = load i32, ptr @delim_iterations
  ret i32 %count
}

define internal void @delim_work() {
  %old = load i32, ptr @delim_total
  %first = add i32 %old, 10
  store i32 %first, ptr @delim_total
  call void @delim_helper(i32 7)
  %middle = load i32, ptr @delim_total
  %second = add i32 %middle, 20
  store i32 %second, ptr @delim_total
  call void @delim_helper(i32 11)
  %last = load i32, ptr @delim_total
  %third = add i32 %last, 30
  store i32 %third, ptr @delim_total
  ret void
}

define hidden void @delim_install(ptr %task) noinline {
  call void @delim_run(ptr %task, ptr @delim_work)
  ret void
}

define hidden void @delim_clobber(i64 %seed) noinline {
entry:
  %storage = alloca [1024 x i64], align 16
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %next, %loop ]
  %address = getelementptr [1024 x i64], ptr %storage, i64 0, i64 %i
  %value = add i64 %seed, %i
  store volatile i64 %value, ptr %address
  %next = add i64 %i, 1
  %more = icmp ult i64 %next, 1024
  br i1 %more, label %loop, label %exit
exit:
  ret void
}

define hidden i64 @delim_pair(ptr %values) noinline {
  %second_slot = getelementptr i64, ptr %values, i64 1
  %first = load i64, ptr %values
  %second = load i64, ptr %second_slot
  %sum = add i64 %first, %second
  ret i64 %sum
}

define internal i32 @delim_read(ptr %values, i64 %index) noinline {
  %slot = getelementptr i32, ptr %values, i64 %index
  %value = load i32, ptr %slot
  ret i32 %value
}

define internal void @delim_write(ptr %values, i64 %index, i32 %value) noinline {
  %slot = getelementptr i32, ptr %values, i64 %index
  store i32 %value, ptr %slot
  ret void
}

define hidden void @delim_resume_later(ptr %task, i64 %seed) noinline {
  %values = alloca [2 x i64], align 8
  %second_slot = getelementptr [2 x i64], ptr %values, i64 0, i64 1
  %second = add i64 %seed, 11
  store i64 %seed, ptr %values
  store i64 %second, ptr %second_slot
  call void @delim_clobber(i64 %seed)
  call void @delim_run(ptr %task, ptr null)
  %actual = call i64 @delim_pair(ptr %values)
  %expected = add i64 %seed, %second
  %actual32 = trunc i64 %actual to i32
  %expected32 = trunc i64 %expected to i32
  call void @delim_check(i32 %actual32, i32 %expected32, i32 5)
  ret void
}

!24 = !{!"delimiter resume status", !1}
!25 = !{!24, !24, i64 0}
!26 = !{!"delimiter return context", !1}
!27 = !{!26, !26, i64 0}
