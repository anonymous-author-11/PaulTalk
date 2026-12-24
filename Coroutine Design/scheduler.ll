; Deferred function entry using the production effect runtime. The queue contains
; one-shot handles represented here by job descriptors; there is no native stack
; address in a descriptor before its first call. All handlers remain outlined.
%scheduled_job = type { %effect_body, ptr, %region_cell, i32, i32, i32 }

declare void @setup_landing_pad(i32, ptr)
declare i32 @printf(ptr, ...)
declare void @abort() noreturn

@ready = internal global [16 x ptr] zeroinitializer
@queue_head = internal global i32 0
@queue_tail = internal global i32 0
@job_steps = internal global i64 0
@job_done = internal global i64 0
@job_checksum = internal global i64 0
@body_saves = internal global i64 0
@body_saved_bytes = internal global i64 0
@body_restores = internal global i64 0
@body_restored_bytes = internal global i64 0
@caller_saves = internal global i64 0
@caller_saved_bytes = internal global i64 0
@caller_restores = internal global i64 0
@caller_restored_bytes = internal global i64 0
@caller_regions = internal global i64 0

define internal void @enqueue(ptr %job) noinline {
  %tail = load i32, ptr @queue_tail
  %index = and i32 %tail, 15
  %slot = getelementptr [16 x ptr], ptr @ready, i32 0, i32 %index
  store ptr %job, ptr %slot
  %next = add i32 %tail, 1
  store i32 %next, ptr @queue_tail
  ret void
}

define internal void @pause_handler(ptr %continuation, ptr %data) noinline {
  %old = load i64, ptr %data, !tbaa !5
  %changed = add i64 %old, 7
  store i64 %changed, ptr %data, !tbaa !5
  %steps = load i64, ptr @job_steps
  %next = add i64 %steps, 1
  store i64 %next, ptr @job_steps
  call void @enqueue(ptr %continuation)
  ret void
}

define internal void @job_pause(ptr %job, ptr %data) noinline {
lookup:
  %value = alloca { ptr, ptr }, align 8
  %capture = alloca %handler_capture, align 8
  %boundary = alloca { ptr, ptr, ptr }, align 8
  %handlers = alloca [1 x ptr], align 8
  %binding = call ptr @EffectBinding(i32 0)
  %installed = call ptr @EffectValue(ptr %binding)
  %correct = icmp eq ptr %installed, %job
  br i1 %correct, label %capture_body, label %bad
bad:
  call void @abort()
  unreachable
capture_body:
  %cell = getelementptr %scheduled_job, ptr %job, i32 0, i32 2
  %region = load ptr, ptr %cell
  %body = call ptr @EffectCreate(ptr %region, ptr %binding)
  %state_slot = getelementptr { ptr, ptr }, ptr %value, i32 0, i32 1
  store ptr null, ptr %value
  store ptr %body, ptr %state_slot
  %entry = call { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } @EffectCapture(ptr %value, ptr %capture, ptr %boundary, ptr %cell)
  %initial = extractvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %entry, 0
  %frame = extractvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %entry, 1
  %output = extractvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %entry, 2
  %parent = extractvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %entry, 3
  %progress = extractvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %entry, 4
  %environment = extractvalue { i1, ptr, ptr, ptr, i64, { ptr, ptr, ptr } } %entry, 5
  br i1 %initial, label %invoke, label %resumed
invoke:
  %outer = call ptr @EffectParent(ptr %binding)
  call void @InitEffectSlot(ptr %handlers, i32 0, ptr %outer)
  %previous = call ptr @SetEffectFrame(ptr %handlers)
  call void @pause_handler(ptr %body, ptr %data)
  call void @EffectReturned(ptr %value, ptr %capture, { ptr, ptr, ptr } %environment)
  br label %resumed
resumed:
  call void @EffectContinue(ptr %value, i64 %progress, ptr %frame, ptr %output, ptr %parent)
  call void @EffectMemory(ptr %data)
  ret void
}

define internal void @observe(ptr %data) noinline {
entry:
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %loop ]
  %sum = phi i64 [ 0, %entry ], [ %added, %loop ]
  %slot = getelementptr i64, ptr %data, i32 %i
  %value = load i64, ptr %slot, !tbaa !5
  %added = add i64 %sum, %value
  %next = add i32 %i, 1
  %more = icmp ult i32 %next, 64
  br i1 %more, label %loop, label %exit
exit:
  %old = load i64, ptr @job_checksum
  %total = add i64 %old, %added
  store i64 %total, ptr @job_checksum
  ret void
}

define internal void @job_depth(ptr %job, i32 %depth) noinline {
entry:
  %data = alloca [64 x i64], align 16
  %id_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 3
  %id = load i32, ptr %id_slot
  %base = mul i32 %id, 100
  %seed = add i32 %base, %depth
  br label %fill
fill:
  %i = phi i32 [ 0, %entry ], [ %next, %fill ]
  %number = add i32 %seed, %i
  %wide = zext i32 %number to i64
  %slot = getelementptr [64 x i64], ptr %data, i32 0, i32 %i
  store i64 %wide, ptr %slot, !tbaa !5
  %next = add i32 %i, 1
  %more = icmp ult i32 %next, 64
  br i1 %more, label %fill, label %work
work:
  call void @observe(ptr %data)
  %leaf = icmp eq i32 %depth, 0
  br i1 %leaf, label %pause, label %child
pause:
  call void @job_pause(ptr %job, ptr %data)
  br label %finish
child:
  %smaller = sub i32 %depth, 1
  call void @job_depth(ptr %job, i32 %smaller)
  br label %finish
finish:
  call void @observe(ptr %data)
  ret void
}

define internal void @job_work(ptr %job) noinline {
entry:
  %rounds_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 4
  %depth_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 5
  %rounds = load i32, ptr %rounds_slot
  %depth = load i32, ptr %depth_slot
  %empty = icmp eq i32 %rounds, 0
  br i1 %empty, label %finish, label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %loop ]
  %extra = and i32 %i, 3
  %current = add i32 %depth, %extra
  call void @job_depth(ptr %job, i32 %current)
  %next = add i32 %i, 1
  %more = icmp ult i32 %next, %rounds
  br i1 %more, label %loop, label %finish
finish:
  %id_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 3
  %id = load i32, ptr %id_slot
  %wide = zext i32 %id to i64
  %old = load i64, ptr @job_done
  %prefix = mul i64 %old, 10
  %done = add i64 %prefix, %wide
  store i64 %done, ptr @job_done
  ret void
}

; First entry establishes the delimiter below the dispatching scheduler. This
; frame is included in the job image; the caller's live frame must remain above it.
define internal void @job_start(ptr %job) alwaysinline {
  %binding = alloca %handler_binding, align 8
  %context = alloca [3 x ptr], align 8
  %capture = alloca ptr, align 8
  %handlers = alloca [1 x ptr], align 8
  %cell = getelementptr %scheduled_job, ptr %job, i32 0, i32 2
  %entry = call { i1, ptr, ptr, { ptr, ptr, ptr } } @EffectEnter(ptr %binding, ptr %job, ptr null, ptr %context, ptr %capture, ptr null, ptr %cell)
  %initial = extractvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %entry, 0
  %frame = extractvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %entry, 1
  %output = extractvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %entry, 2
  %environment = extractvalue { i1, ptr, ptr, { ptr, ptr, ptr } } %entry, 3
  br i1 %initial, label %run, label %exit
run:
  ; Constructor storage already has the effect-body prefix. Bind its native
  ; context on first entry instead of allocating a second control object.
  %body_slot = getelementptr %handler_binding, ptr %binding, i32 0, i32 5
  %top_slot = getelementptr %handler_binding, ptr %binding, i32 0, i32 6
  %top = load ptr, ptr %top_slot, !tbaa !45
  %sp = call ptr @load_context_sp(ptr %context)
  %fp = load ptr, ptr %context, !tbaa !34
  %body_top = getelementptr %effect_body, ptr %job, i32 0, i32 3
  %body_home = getelementptr %effect_body, ptr %job, i32 0, i32 6
  %body_root = getelementptr %effect_body, ptr %job, i32 0, i32 7
  %body_frame = getelementptr %effect_body, ptr %job, i32 0, i32 1, i32 0
  %body_environment = getelementptr %effect_body, ptr %job, i32 0, i32 8
  store ptr %top, ptr %body_top, !tbaa !4
  store ptr %sp, ptr %body_home, !tbaa !4
  store ptr %fp, ptr %body_root, !tbaa !4
  store ptr %fp, ptr %body_frame, !tbaa !34
  store ptr %context, ptr %body_environment, !tbaa !27
  store ptr %job, ptr %body_slot, !tbaa !4
  call void @InitEffectSlot(ptr %handlers, i32 0, ptr %binding)
  %previous = call ptr @SetEffectFrame(ptr %handlers)
  %function_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 1
  %function = load ptr, ptr %function_slot
  call void %function(ptr %job)
  call void @EffectFinish(ptr %binding)
  br label %exit
exit:
  call void @EffectLeave(ptr %binding, i1 false, ptr %frame, ptr %output, { ptr, ptr, ptr } %environment)
  ret void
}

define internal void @job_call(ptr %job) alwaysinline {
  %home_slot = getelementptr %effect_body, ptr %job, i32 0, i32 6
  %home = load ptr, ptr %home_slot, !tbaa !4
  %fresh = icmp eq ptr %home, null
  ; Query before branching: inside the start branch, fresh is trivially true.
  %known = call i1 @llvm.is.constant.i1(i1 %fresh)
  br i1 %fresh, label %start, label %resume
start:
  br i1 %known, label %inline, label %outlined
inline:
  call void @job_start(ptr %job)
  br label %exit
outlined:
  ; The dispatch frame must also exist on first entry. A tail call here places
  ; the delimiter above the frame that will be needed for later resumptions.
  notail call void @job_start(ptr %job) noinline
  br label %exit
resume:
  call void @EffectResume(ptr %job)
  br label %exit
exit:
  ret void
}

define internal void @scheduler_run() noinline {
entry:
  br label %loop
loop:
  %head = load i32, ptr @queue_head
  %tail = load i32, ptr @queue_tail
  %empty = icmp eq i32 %head, %tail
  br i1 %empty, label %exit, label %run
run:
  %index = and i32 %head, 15
  %slot = getelementptr [16 x ptr], ptr @ready, i32 0, i32 %index
  %job = load ptr, ptr %slot
  store ptr null, ptr %slot
  %next = add i32 %head, 1
  store i32 %next, ptr @queue_head
  call void @job_call(ptr %job) noinline
  br label %loop
exit:
  ret void
}

define internal ptr @job_new(ptr %region, i32 %id, i32 %rounds, i32 %depth) alwaysinline {
  %size = ptrtoint ptr getelementptr (%scheduled_job, ptr null, i32 1) to i64
  %job = call noalias ptr @Allocate(ptr %region, i64 %size)
  %function = getelementptr %scheduled_job, ptr %job, i32 0, i32 1
  store ptr @job_work, ptr %function
  %body_region = getelementptr %effect_body, ptr %job, i32 0, i32 5
  %cell = getelementptr %scheduled_job, ptr %job, i32 0, i32 2
  %id_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 3
  %rounds_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 4
  %depth_slot = getelementptr %scheduled_job, ptr %job, i32 0, i32 5
  store ptr %region, ptr %body_region, !tbaa !11
  call void @InitRegionCell(ptr %cell, ptr %region)
  store i32 %id, ptr %id_slot
  store i32 %rounds, ptr %rounds_slot
  store i32 %depth, ptr %depth_slot
  ret ptr %job
}

define void @report_exception({ ptr, ptr } %exception) {
  call void @abort()
  unreachable
}
