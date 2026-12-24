; Experimental named-handler transfers. Appended to the committed coroutine
; runtime so its save_ip, jump, memory metadata, and stack-copy helpers are reused.

%effect_context = type { [3 x ptr] }
%effect_capture = type { ptr, i1 }
%effect_coro = type { %effect_context, %stack_copy, ptr, ptr }
%effect_binding = type { ptr, ptr, ptr, %effect_context }

; Slots 0 and 1 are sched and tag.
; Installations and invocations derive new views without changing captured ones.
@effect_frame = internal thread_local(localexec) global ptr null
@effect_running = internal thread_local(localexec) global ptr null
@effect_total = internal global i32 0
@effect_queued = internal global ptr null
@effect_stage = internal global i32 0
@effect_saves = internal global i32 0
@effect_restores = internal global i32 0
@effect_failure = internal global i32 0
@effect_cell = internal global ptr null
@effect_debug = internal constant i1 false
@effect_trace_format = private constant [17 x i8] c"E %d %p %p %lld\0A\00"
@effect_zero = internal constant i32 0
@effect_one = internal constant i32 1
@effect_two = internal constant i32 2
@effect_three = internal constant i32 3
@effect_four = internal constant i32 4
@effect_zero_binding = internal constant %effect_binding { ptr null, ptr @effect_zero, ptr null, %effect_context zeroinitializer }
@effect_empty = internal constant [2 x ptr] [ ptr null, ptr @effect_zero_binding ]
@effect_output_cells = internal global [4 x %region_cell] zeroinitializer
@effect_output_one = internal constant [1 x ptr] [ptr getelementptr ([4 x %region_cell], ptr @effect_output_cells, i32 0, i32 0)]
@effect_output_two = internal constant [1 x ptr] [ptr getelementptr ([4 x %region_cell], ptr @effect_output_cells, i32 0, i32 1)]
@effect_output_three = internal constant [1 x ptr] [ptr getelementptr ([4 x %region_cell], ptr @effect_output_cells, i32 0, i32 2)]
@effect_output_four = internal constant [1 x ptr] [ptr getelementptr ([4 x %region_cell], ptr @effect_output_cells, i32 0, i32 3)]

declare i32 @printf(ptr, ...)
declare i32 @fflush(ptr)

define internal void @effect_check(i32 %checkpoint, i32 %actual, i32 %expected) alwaysinline {
  %wrong = icmp ne i32 %actual, %expected
  %failure = load i32, ptr @effect_failure
  %none = icmp eq i32 %failure, 0
  %first = and i1 %wrong, %none
  %result = select i1 %first, i32 %checkpoint, i32 %failure
  store i32 %result, ptr @effect_failure
  ret void
}

define internal i32 @effect_tag() alwaysinline {
  %frame = load ptr, ptr @effect_frame, !tbaa !4
  %slot = getelementptr [2 x ptr], ptr %frame, i32 0, i32 1
  %binding = load ptr, ptr %slot, !invariant.load !0
  %value_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 1
  %value = load ptr, ptr %value_slot, !invariant.load !0
  %tag = load i32, ptr %value
  ret i32 %tag
}

define internal void @effect_observe(i32 %tag, ptr %output, i32 %checkpoint) alwaysinline {
  %actual_tag = call i32 @effect_tag()
  call void @effect_check(i32 %checkpoint, i32 %actual_tag, i32 %tag)
  %actual_output = load ptr, ptr @output_region_frame
  %matches = icmp eq ptr %actual_output, %output
  %matched = zext i1 %matches to i32
  %output_checkpoint = add i32 %checkpoint, 100
  call void @effect_check(i32 %output_checkpoint, i32 %matched, i32 1)
  ret void
}

define internal void @effect_view(ptr %view, ptr %previous, i32 %channel, ptr %binding) alwaysinline {
  ; Scalar loads retain their invariant metadata when the view is simplified.
  %old_tag = getelementptr [2 x ptr], ptr %previous, i32 0, i32 1
  %new_tag = getelementptr [2 x ptr], ptr %view, i32 0, i32 1
  %sched = load ptr, ptr %previous, !invariant.load !0
  %tag = load ptr, ptr %old_tag, !invariant.load !0
  store ptr %sched, ptr %view, !tbaa !4
  store ptr %tag, ptr %new_tag, !tbaa !4
  %slot = getelementptr [2 x ptr], ptr %view, i32 0, i32 %channel
  store ptr %binding, ptr %slot, !tbaa !4
  ret void
}

define internal ptr @effect_bind(ptr %view, ptr %binding, i32 %channel, ptr %method, ptr %value) alwaysinline {
  %previous = load ptr, ptr @effect_frame, !tbaa !4
  %slot = getelementptr [2 x ptr], ptr %previous, i32 0, i32 %channel
  %parent = load ptr, ptr %slot, !invariant.load !0
  ; Callable installations capture the jump context before entering their body.
  store ptr %method, ptr %binding
  %value_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 1
  %parent_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 2
  store ptr %value, ptr %value_slot
  store ptr %parent, ptr %parent_slot, !tbaa !4
  call void @effect_view(ptr %view, ptr %previous, i32 %channel, ptr %binding)
  ret ptr %previous
}

define internal void @effect_trace(i32 %event, ptr %a, ptr %b, i64 %size) alwaysinline {
  %enabled = load i1, ptr @effect_debug
  br i1 %enabled, label %print, label %exit
print:
  call i32 (ptr, ...) @printf(ptr @effect_trace_format, i32 %event, ptr %a, ptr %b, i64 %size)
  call i32 @fflush(ptr null)
  br label %exit
exit:
  ret void
}

declare noalias ptr @CreateRegion() allockind("alloc") "alloc-family"="region"
declare void @RemoveRegionExact(ptr allocptr) allockind("free") "alloc-family"="region"
declare void @setup_landing_pad(i32, ptr)
declare void @abort() noreturn nounwind

; The installation can remain active across multiple captures. Its flag and IP
; must not live in the helper's temporary slots. Capture storage belongs to the
; entire installation/invocation scope; only initial entry publishes its IP.
define internal i1 @effect_save_ip(ptr %context, ptr %capture) alwaysinline personality ptr @spill_personality {
  %flag = getelementptr %effect_capture, ptr %capture, i32 0, i32 1
  %ip = getelementptr %effect_capture, ptr %capture, i32 0, i32 0
  invoke void @save_ip_inner(ptr %flag, ptr %ip) memory(argmem: write) willreturn
      to label %saved unwind label %dispatch
dispatch:
  %pad = cleanuppad within none []
  call void asm "", "r,r"(ptr nocapture nofree %flag, ptr nocapture nofree %ip) memory(none) [ "funclet"(token %pad) ]
  br label %saved
saved:
  %initial = load i1, ptr %flag
  store volatile i1 false, ptr %flag
  br i1 %initial, label %first, label %exit
first:
  %saved_ip = load ptr, ptr %ip
  %ip_slot = getelementptr ptr, ptr %context, i64 1
  store ptr %saved_ip, ptr %ip_slot, !tbaa !4
  br label %exit
exit:
  ret i1 %initial
}

define internal void @effect_jump(ptr %context) alwaysinline {
  %buffer = alloca [3 x ptr], align 8
  %go = call i1 @coroutine_returns_one(), !tbaa !18
  br i1 %go, label %jump, label %exit
jump:
  ; Expose exactly what longjmp consumes. Passing the containing record through
  ; an opaque pointer identity prevents elimination of its unused fields.
  %ip_slot = getelementptr ptr, ptr %context, i64 1
  %sp_slot = getelementptr ptr, ptr %context, i64 2
  %fp = load ptr, ptr %context, !tbaa !4
  %ip = load ptr, ptr %ip_slot, !tbaa !4
  %sp = load ptr, ptr %sp_slot, !tbaa !4
  %target_ip = getelementptr ptr, ptr %buffer, i64 1
  %target_sp = getelementptr ptr, ptr %buffer, i64 2
  store ptr %fp, ptr %buffer
  store ptr %ip, ptr %target_ip
  store ptr %sp, ptr %target_sp
  ; A frame-index operand can become RBP-relative even though longjmp restores
  ; RBP before its other loads. Keep the address in a stable general register.
  ; This returns an alias of buffer, so its pointer input is not nocapture.
  %address = call ptr asm "", "=r,0"(ptr %buffer) nomerge memory(none)
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %address) nomerge memory(argmem: read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
exit:
  ret void
}

define internal void @effect_scope(i32 %channel, ptr %method, ptr %value, ptr %work) alwaysinline {
entry:
  %capture = alloca %effect_capture
  %view = alloca [2 x ptr]
  %binding = alloca %effect_binding
  %output = load ptr, ptr @output_region_frame
  %parent = call ptr @effect_bind(ptr %view, ptr %binding, i32 %channel, ptr %method, ptr %value)
  %exit = getelementptr %effect_binding, ptr %binding, i32 0, i32 3
  %sp = call ptr @llvm.stacksave()
  %fp = call ptr @llvm.localaddress()
  %initial = call i1 @effect_save_ip(ptr %exit, ptr %capture)
  call void @save_context(ptr %exit, ptr %sp, ptr %fp)
  br i1 %initial, label %body, label %after
body:
  store ptr %view, ptr @effect_frame, !tbaa !4
  call void %work()
  br label %after
after:
  call void asm sideeffect "", "~{memory}"() memory(readwrite), !tbaa !5
  store ptr %parent, ptr @effect_frame, !tbaa !4
  store ptr %output, ptr @output_region_frame
  ret void
}

define internal void @effect_invoke(i32 %channel, i32 %argument) alwaysinline {
entry:
  %capture = alloca %effect_capture
  %dispatch_frame = alloca [2 x ptr]
  %coro = load ptr, ptr @effect_running, !tbaa !4
  %frame = load ptr, ptr @effect_frame, !tbaa !4
  %slot = getelementptr [2 x ptr], ptr %frame, i32 0, i32 %channel
  %binding = load ptr, ptr %slot, !invariant.load !0
  %parent_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 2
  %parent = load ptr, ptr %parent_slot, !invariant.load !0
  %output = load ptr, ptr @output_region_frame
  %sp = call ptr @llvm.stacksave()
  %fp = call ptr @llvm.localaddress()
  %initial = call i1 @effect_save_ip(ptr %coro, ptr %capture)
  call void @save_context(ptr %coro, ptr %sp, ptr %fp)
  br i1 %initial, label %invoke, label %resumed

invoke:
  %fresh_copy = getelementptr %effect_coro, ptr %coro, i32 0, i32 1, i32 1
  store i64 0, ptr %fresh_copy, !tbaa !4
  call void @effect_view(ptr %dispatch_frame, ptr %frame, i32 %channel, ptr %parent)
  store ptr %dispatch_frame, ptr @effect_frame, !tbaa !4
  store ptr null, ptr @effect_running, !tbaa !4
  %method = load ptr, ptr %binding, !invariant.load !0
  %value_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 1
  %value = load ptr, ptr %value_slot, !invariant.load !0
  call void %method(ptr %value, i32 %argument, ptr %coro)
  ; resume has a nominal return to keep ordinary handler calls inlineable.
  ; Its transfer already reinstates this coroutine; that impossible return
  ; must not make LLVM retain the queue-and-abort copying path.
  %running = load ptr, ptr @effect_running, !tbaa !4
  %transferred = icmp eq ptr %running, %coro
  br i1 %transferred, label %resumed, label %returned

returned:
  %saves = load i32, ptr @effect_saves
  %more_saves = add i32 %saves, 1
  store i32 %more_saves, ptr @effect_saves
  ; The continuation becomes vulnerable to overwrite only when the handler
  ; returns and execution abandons this native stack section.
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  %copy = getelementptr %effect_coro, ptr %coro, i32 0, i32 1
  %top_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 2
  %top = load ptr, ptr %top_slot, !tbaa !4
  %region_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 3
  %region = load ptr, ptr %region_slot, !tbaa !11
  call void @effect_trace(i32 1, ptr %sp, ptr %top, i64 0)
  call void asm sideeffect "", "~{memory}"() memory(read), !tbaa !5
  call void @save_copy(ptr %copy, ptr %region, ptr %top, ptr %sp)
  %exit = getelementptr %effect_binding, ptr %binding, i32 0, i32 3
  call void @effect_trace(i32 2, ptr %coro, ptr %exit, i64 0)
  call void @effect_jump(ptr %exit)
  br label %resumed

resumed:
  call void asm sideeffect "", "~{memory}"() memory(readwrite), !tbaa !5
  store ptr %frame, ptr @effect_frame, !tbaa !4
  store ptr %coro, ptr @effect_running, !tbaa !4
  store ptr %output, ptr @output_region_frame
  call void @effect_trace(i32 3, ptr %coro, ptr %binding, i64 0)
  ret void
}

define hidden void @effect_restore(ptr %coro) noinline {
entry:
  %restores = load i32, ptr @effect_restores
  %more_restores = add i32 %restores, 1
  store i32 %more_restores, ptr @effect_restores
  %copy = getelementptr %effect_coro, ptr %coro, i32 0, i32 1
  %source = load ptr, ptr %copy, !tbaa !4
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %top_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 2
  %top = load ptr, ptr %top_slot, !tbaa !4
  %negative_size = sub i64 0, %size
  %bottom = getelementptr i8, ptr %top, i64 %negative_size
  call void @effect_trace(i32 4, ptr %bottom, ptr %source, i64 %size)
  store i64 0, ptr %size_slot, !tbaa !4
  call void @llvm.memcpy.p0.p0.i64(ptr %bottom, ptr %source, i64 %size, i1 false)
  musttail call void @jump_after_copy(ptr %coro)
  ret void
}

define internal void @effect_resume(ptr %coro) alwaysinline {
entry:
  store ptr %coro, ptr @effect_running, !tbaa !4
  %copy = getelementptr %effect_coro, ptr %coro, i32 0, i32 1
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %saved = icmp ne i64 %size, 0
  br i1 %saved, label %restore, label %jump

restore:
  %sp = call ptr @llvm.stacksave()
  %top_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 2
  %top = load ptr, ptr %top_slot, !tbaa !4
  %negative_size = sub i64 0, %size
  %bottom = getelementptr i8, ptr %top, i64 %negative_size
  %lower = icmp ult ptr %sp, %bottom
  %base = select i1 %lower, ptr %sp, ptr %bottom
  %scratch = getelementptr i8, ptr %base, i64 -32
  call void @commit_stack(ptr %scratch)
  call void @llvm.stackrestore(ptr %scratch)
  call void @effect_restore(ptr %coro)
  unreachable

jump:
  call void asm sideeffect "", "~{memory}"() memory(read), !tbaa !5
  call void @effect_jump(ptr %coro)
  ret void
}

define internal void @resume_handler(ptr %value, i32 %argument, ptr %coro) {
  %old = load i32, ptr %value
  %new = add i32 %old, %argument
  store i32 %new, ptr %value
  call void @effect_resume(ptr %coro)
  ret void
}

define internal void @outlined_handler(ptr %value, i32 %argument, ptr %coro) noinline {
  %old = load i32, ptr %value
  %new = add i32 %old, %argument
  store i32 %new, ptr %value
  call void @effect_resume(ptr %coro)
  ret void
}

define internal void @queue_handler(ptr %value, i32 %argument, ptr %coro) noinline {
  %old = load i32, ptr %value
  %new = add i32 %old, %argument
  store i32 %new, ptr %value
  store ptr %coro, ptr @effect_queued
  ret void
}

define internal void @effect_work() {
  call void @effect_invoke(i32 0, i32 7)
  call void @effect_invoke(i32 0, i32 11)
  ret void
}

define internal void @effect_work_outlined() noinline {
  call void @effect_invoke(i32 0, i32 7)
  call void @effect_invoke(i32 0, i32 11)
  ret void
}

define internal void @effect_loop() {
entry:
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %loop ]
  call void @effect_invoke(i32 0, i32 %i)
  %next = add i32 %i, 1
  %more = icmp ult i32 %next, 8
  br i1 %more, label %loop, label %exit
exit:
  ret void
}

define internal void @abort_handler(ptr %value, i32 %argument) {
  %old = load i32, ptr %value
  %new = add i32 %old, %argument
  store i32 %new, ptr %value
  ret void
}

define internal void @effect_abort(i32 %channel, i32 %argument) alwaysinline {
  %dispatch_frame = alloca [2 x ptr]
  %frame = load ptr, ptr @effect_frame, !tbaa !4
  %slot = getelementptr [2 x ptr], ptr %frame, i32 0, i32 %channel
  %binding = load ptr, ptr %slot, !invariant.load !0
  %parent_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 2
  %parent = load ptr, ptr %parent_slot, !invariant.load !0
  call void @effect_view(ptr %dispatch_frame, ptr %frame, i32 %channel, ptr %parent)
  store ptr %dispatch_frame, ptr @effect_frame, !tbaa !4
  %method = load ptr, ptr %binding, !invariant.load !0
  %value_slot = getelementptr %effect_binding, ptr %binding, i32 0, i32 1
  %value = load ptr, ptr %value_slot, !invariant.load !0
  call void %method(ptr %value, i32 %argument)
  %exit = getelementptr %effect_binding, ptr %binding, i32 0, i32 3
  call void @effect_jump(ptr %exit)
  ret void
}

define internal void @effect_abort_work() {
  ; The same implementation returns normally when called as an ordinary method.
  call void @abort_handler(ptr @effect_total, i32 3)
  call void @effect_abort(i32 0, i32 7)
  store i32 999, ptr @effect_total
  ret void
}

; Force intervening ordinary calls to reuse suspended stack bytes. Volatility
; belongs to this overwrite test, not to application data in the runtime.
define internal void @effect_clobber() noinline {
entry:
  %buffer = alloca [1024 x i64], align 16
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %next, %loop ]
  %slot = getelementptr i64, ptr %buffer, i64 %i
  store volatile i64 %i, ptr %slot
  %next = add i64 %i, 1
  %more = icmp ult i64 %next, 1024
  br i1 %more, label %loop, label %exit
exit:
  ret void
}

define internal void @effect_resume_later(ptr %coro) noinline {
  %view = alloca [2 x ptr]
  %binding = alloca %effect_binding
  %output = load ptr, ptr @output_region_frame
  %parent = call ptr @effect_bind(ptr %view, ptr %binding, i32 1, ptr null, ptr @effect_four)
  store ptr %view, ptr @effect_frame, !tbaa !4
  store ptr @effect_output_four, ptr @output_region_frame
  call void @effect_clobber()
  call void @effect_observe(i32 4, ptr @effect_output_four, i32 40)
  call void @effect_resume(ptr %coro)
  store ptr %parent, ptr @effect_frame, !tbaa !4
  store ptr %output, ptr @output_region_frame
  ret void
}

define internal void @tag_handler(ptr %value, i32 %argument, ptr %coro) {
  %view = alloca [2 x ptr]
  %binding = alloca %effect_binding
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 10)
  %parent = call ptr @effect_bind(ptr %view, ptr %binding, i32 1, ptr null, ptr @effect_two)
  store ptr %view, ptr @effect_frame, !tbaa !4
  store ptr @effect_output_two, ptr @output_region_frame
  call void @effect_observe(i32 2, ptr @effect_output_two, i32 11)
  call void @abort_handler(ptr %value, i32 %argument)
  ; This transfers out of the tag=2 scope. The resumed computation restores
  ; its own view; cleanup following this nominal return must not be needed.
  call void @effect_resume(ptr %coro)
  ret void
}

define internal void @tag_handler_outlined(ptr %value, i32 %argument, ptr %coro) noinline {
  call void @tag_handler(ptr %value, i32 %argument, ptr %coro)
  ret void
}

define internal void @tag_work() {
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 20)
  call void @effect_invoke(i32 0, i32 7)
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 21)
  call void @effect_invoke(i32 0, i32 11)
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 22)
  ret void
}

define internal void @tag_work_outlined() noinline {
  call void @tag_work()
  ret void
}

define internal void @tag_queue_handler(ptr %value, i32 %argument, ptr %coro) noinline {
  %view = alloca [2 x ptr]
  %binding = alloca %effect_binding
  %output = load ptr, ptr @output_region_frame
  call void @effect_observe(i32 3, ptr @effect_output_three, i32 30)
  %parent = call ptr @effect_bind(ptr %view, ptr %binding, i32 1, ptr null, ptr @effect_two)
  store ptr %view, ptr @effect_frame, !tbaa !4
  store ptr @effect_output_two, ptr @output_region_frame
  call void @effect_observe(i32 2, ptr @effect_output_two, i32 31)
  call void @queue_handler(ptr %value, i32 %argument, ptr %coro)
  store ptr %parent, ptr @effect_frame, !tbaa !4
  store ptr %output, ptr @output_region_frame
  ret void
}

define internal void @tag_queue_work() {
  %view = alloca [2 x ptr]
  %binding = alloca %effect_binding
  %output = load ptr, ptr @output_region_frame
  %parent = call ptr @effect_bind(ptr %view, ptr %binding, i32 1, ptr null, ptr @effect_three)
  store ptr %view, ptr @effect_frame, !tbaa !4
  store ptr @effect_output_three, ptr @output_region_frame
  call void @effect_invoke(i32 0, i32 7)
  call void @effect_observe(i32 3, ptr @effect_output_three, i32 32)
  call void @effect_invoke(i32 0, i32 11)
  call void @effect_observe(i32 3, ptr @effect_output_three, i32 33)
  store ptr %parent, ptr @effect_frame, !tbaa !4
  store ptr %output, ptr @output_region_frame
  ret void
}

define internal void @tag_queue_work_outlined() noinline {
  call void @tag_queue_work()
  ret void
}

define internal void @forward_base(ptr %value, i32 %argument) {
  call void @effect_observe(i32 3, ptr @effect_output_one, i32 50)
  call void @abort_handler(ptr %value, i32 %argument)
  ret void
}

define internal void @forward_handler(ptr %value, i32 %argument) {
  call void @effect_observe(i32 3, ptr @effect_output_one, i32 51)
  %next = add i32 %argument, 1
  call void @effect_abort(i32 0, i32 %next)
  ret void
}

define internal void @forward_call() {
  call void @effect_abort(i32 0, i32 5)
  store i32 999, ptr @effect_total
  ret void
}

define internal void @forward_inner() {
  call void @effect_scope(i32 0, ptr @forward_handler, ptr @effect_total, ptr @forward_call)
  store i32 999, ptr @effect_total
  ret void
}

define internal void @forward_work() {
  call void @effect_scope(i32 1, ptr null, ptr @effect_three, ptr @forward_inner)
  store i32 999, ptr @effect_total
  ret void
}

define internal void @nested_inner() {
  call void @effect_scope(i32 0, ptr @forward_base, ptr @effect_total, ptr @forward_call)
  call void @effect_observe(i32 3, ptr @effect_output_one, i32 60)
  ret void
}

define internal void @nested_work() {
  call void @effect_scope(i32 1, ptr null, ptr @effect_three, ptr @nested_inner)
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 61)
  call void @effect_invoke(i32 0, i32 7)
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 62)
  ret void
}

define internal void @memory_handler(ptr %value, i32 %argument, ptr %coro) {
  %cell = load ptr, ptr @effect_cell
  %old = load i32, ptr %cell
  %next = add i32 %old, %argument
  store i32 %next, ptr %cell
  call void @abort_handler(ptr %value, i32 %argument)
  call void @effect_resume(ptr %coro)
  ret void
}

define internal void @memory_handler_outlined(ptr %value, i32 %argument, ptr %coro) noinline {
  call void @memory_handler(ptr %value, i32 %argument, ptr %coro)
  ret void
}

define internal void @memory_work() {
  %coro = load ptr, ptr @effect_running, !tbaa !4
  %region_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 3
  %region = load ptr, ptr %region_slot, !tbaa !11
  %cell = call noalias ptr @Allocate(ptr %region, i64 4)
  store i32 17, ptr %cell
  store ptr %cell, ptr @effect_cell
  call void @effect_invoke(i32 0, i32 7)
  %first = load i32, ptr %cell
  call void @effect_check(i32 70, i32 %first, i32 24)
  call void @effect_invoke(i32 0, i32 11)
  %second = load i32, ptr %cell
  call void @effect_check(i32 71, i32 %second, i32 35)
  store ptr null, ptr @effect_cell
  ret void
}

define internal void @memory_work_outlined() noinline {
  call void @memory_work()
  ret void
}

define internal i32 @effect_case(ptr %method, ptr %work) {
entry:
  %capture = alloca %effect_capture
  %frame = alloca [2 x ptr]
  %tag_frame = alloca [2 x ptr]
  %tag_binding = alloca %effect_binding
  %ambient_output = load ptr, ptr @output_region_frame
  %region = call noalias ptr @CreateRegion()
  %coro = call noalias ptr @Allocate(ptr %region, i64 64)
  %binding = call noalias ptr @Allocate(ptr %region, i64 48)
  store %effect_coro zeroinitializer, ptr %coro
  %return_slot = call ptr @llvm.addressofreturnaddress()
  %top = getelementptr ptr, ptr %return_slot, i64 1
  %top_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 2
  %region_slot = getelementptr %effect_coro, ptr %coro, i32 0, i32 3
  store ptr %top, ptr %top_slot, !tbaa !4
  store ptr %region, ptr %region_slot, !tbaa !11
  store ptr @effect_empty, ptr @effect_frame, !tbaa !4
  %ambient = call ptr @effect_bind(ptr %tag_frame, ptr %tag_binding, i32 1, ptr null, ptr @effect_one)
  store ptr %tag_frame, ptr @effect_frame, !tbaa !4
  store ptr @effect_output_one, ptr @output_region_frame
  %parent_frame = call ptr @effect_bind(ptr %frame, ptr %binding, i32 0, ptr %method, ptr @effect_total)
  %exit = getelementptr %effect_binding, ptr %binding, i32 0, i32 3
  %sp = call ptr @llvm.stacksave()
  %fp = call ptr @llvm.localaddress()
  %initial = call i1 @effect_save_ip(ptr %exit, ptr %capture)
  call void @save_context(ptr %exit, ptr %sp, ptr %fp)
  br i1 %initial, label %body, label %after

body:
  store ptr %frame, ptr @effect_frame, !tbaa !4
  store ptr %coro, ptr @effect_running, !tbaa !4
  call void %work()
  br label %after

after:
  call void asm sideeffect "", "~{memory}"() memory(readwrite), !tbaa !5
  store ptr %parent_frame, ptr @effect_frame, !tbaa !4
  store ptr null, ptr @effect_running, !tbaa !4
  store ptr @effect_output_one, ptr @output_region_frame
  call void @effect_observe(i32 1, ptr @effect_output_one, i32 1)
  %after_sched = load ptr, ptr %parent_frame, !invariant.load !0
  %no_sched = icmp eq ptr %after_sched, null
  %empty_sched = zext i1 %no_sched to i32
  call void @effect_check(i32 2, i32 %empty_sched, i32 1)
  %stage = load i32, ptr @effect_stage
  %next_stage = add i32 %stage, 1
  store i32 %next_stage, ptr @effect_stage
  %queued = load ptr, ptr @effect_queued
  call void @effect_trace(i32 5, ptr %queued, ptr %coro, i64 0)
  %has_queue = icmp ne ptr %queued, null
  br i1 %has_queue, label %resume, label %done

resume:
  store ptr null, ptr @effect_queued
  call void @effect_resume_later(ptr %queued)
  br label %done

done:
  %total = load i32, ptr @effect_total
  %result = add i32 %total, %next_stage
  store ptr %ambient, ptr @effect_frame, !tbaa !4
  store ptr %ambient_output, ptr @output_region_frame
  call void @effect_observe(i32 0, ptr %ambient_output, i32 3)
  call void @RemoveRegionExact(ptr %region)
  ret i32 %result
}
