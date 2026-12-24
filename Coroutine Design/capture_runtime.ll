; Experimental returning, handler-delimited runtime on the native Win64 stack.
; Loaded over the shared low-level coroutine support by tools/probe_capture.py.
;
; Body word 0: even values count resumed captures in steps of two; -1 is finished.
; Return environment: caller context, heap recovery record, outer tag, local tags,
; and stack-image head. The executing body pointer is separate from this record.
; A heap recovery record carries its body pointer in the final field.


%delim_task = type { i64, [3 x ptr], %stack_copy, ptr, ptr, ptr, ptr, ptr, ptr }

%stack_environment = type { ptr, ptr, i32, ptr, ptr }

%coroutine_active = type { %coroutine_saved, ptr, ptr }

@stack_environment = internal thread_local(localexec) global %stack_environment zeroinitializer

@current_body = internal thread_local(localexec) global ptr null

define internal void @save_context(ptr %buf, ptr %sp, ptr %fp) alwaysinline {
  %slot_0 = getelementptr [3 x ptr], ptr %buf, i32 0, i32 0
  %slot_2 = getelementptr [3 x ptr], ptr %buf, i32 0, i32 2
  store ptr %fp, ptr %slot_0
  store ptr %sp, ptr %slot_2
  ret void
}

; The saved PC doubles as the first-return flag. Reading then clearing it leaves
; null for a later nonlocal return to the same capture. Keep the existing unwind
; shape so LLVM preserves values needed on both return paths.
define internal i1 @save_effect_ip(ptr %context, ptr %capture) alwaysinline personality ptr @spill_personality {
  invoke void @capture_ip(ptr %capture) memory(argmem: write) willreturn
      to label %saved unwind label %dispatch
dispatch:
  %pad = cleanuppad within none []
  call void asm "", "r"(ptr nocapture nofree %capture) memory(none) [ "funclet"(token %pad) ]
  br label %saved
saved:
  %ip = load ptr, ptr %capture
  store volatile ptr null, ptr %capture
  %first = icmp ne ptr %ip, null
  br i1 %first, label %enter, label %exit
enter:
  %target = getelementptr ptr, ptr %context, i64 1
  store ptr %ip, ptr %target, !tbaa !4
  br label %exit
exit:
  ret i1 %first
}

define internal void @capture_ip(ptr nocapture %capture) noinline memory(argmem: write) willreturn {
  call void asm unwind "", ""() memory(none)
  %return_slot = call ptr @llvm.addressofreturnaddress()
  %ip = load ptr, ptr %return_slot
  store ptr %ip, ptr %capture
  ret void
}

define internal void @effect_jump_context(ptr %context) alwaysinline {
  call void @ObserveProgram(ptr null)
  %buffer = alloca [3 x ptr], align 8
  %ip_slot = getelementptr ptr, ptr %context, i64 1
  %sp_slot = getelementptr ptr, ptr %context, i64 2
  %fp = load ptr, ptr %context
  %ip = load ptr, ptr %ip_slot
  %sp = load ptr, ptr %sp_slot
  %target_ip = getelementptr ptr, ptr %buffer, i64 1
  %target_sp = getelementptr ptr, ptr %buffer, i64 2
  store ptr %fp, ptr %buffer
  store ptr %ip, ptr %target_ip
  store ptr %sp, ptr %target_sp
  ; Keep the buffer address independent of RBP, which longjmp restores first.
  %address = call ptr asm "", "=r,0"(ptr %buffer) nomerge memory(none)
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %address) nomerge memory(argmem: read, inaccessiblemem: readwrite), !tbaa !20
  unreachable
}

; Recovery carries its body explicitly. The temporary current_body TLS identity
; is not a source of recovery state after the frame has been replaced.
define hidden void @restore_coroutine(ptr %active) noinline memory(read, argmem: readwrite, inaccessiblemem: readwrite) {
  %task_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 2
  %state = load ptr, ptr %task_slot, !tbaa !27
  %buf = call ptr @callee_buf(ptr %active)
  %copy = call ptr @copy_slot(ptr %active)
  %source = load ptr, ptr %copy, !tbaa !4
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %snapshot_top = call ptr @top_slot(ptr %active)
  %top = load ptr, ptr %snapshot_top, !tbaa !4
  %negative_size = sub i64 0, %size
  %dest = getelementptr i8, ptr %top, i64 %negative_size
  %state_size_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 7
  %state_size = load i64, ptr %state_size_slot, !tbaa !4
  %state_end = getelementptr i8, ptr %state, i64 %state_size
  %active_end = getelementptr %coroutine_active, ptr %active, i32 1
  %displaced = call ptr @displaced_copy_slot(ptr %active)
  %backup = load ptr, ptr %displaced, !tbaa !4
  %bottom_slot = call ptr @displaced_bottom_slot(ptr %active)
  %bottom = load ptr, ptr %bottom_slot, !tbaa !4
  call void @llvm.memcpy.p0.p0.i64(ptr %dest, ptr %source, i64 %size, i1 false) memory(none, argmem: readwrite)
  ; Stack promotion can place these records inside the copied frame. Keep the
  ; current resume values and control state from the resumer's saved image.
  call void @copy_record(ptr %active, ptr %active_end, ptr %bottom, ptr %top, ptr %backup, i1 false)
  call void @copy_record(ptr %state, ptr %state_end, ptr %bottom, ptr %top, ptr %backup, i1 false)
  ; Restore this helper's saved registers and discard its frame without returning to the frame
  ; the copy may have overwritten.
  musttail call void @jump_after_copy(ptr %buf)
  ret void
}

define hidden void @recover_caller() noinline nounwind {
  %active = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 1), !tbaa !27
  %task_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 2
  %state = load ptr, ptr %task_slot, !tbaa !27
  %bottom_slot = call ptr @displaced_bottom_slot(ptr %active)
  %bottom = load ptr, ptr %bottom_slot, !tbaa !4
  %displaced_copy = call ptr @displaced_copy_slot(ptr %active)
  %displaced_buf_slot = getelementptr %stack_copy, ptr %displaced_copy, i32 0, i32 0
  %displaced_buf = load ptr, ptr %displaced_buf_slot, !tbaa !4
  %size_slot = getelementptr %stack_copy, ptr %displaced_copy, i32 0, i32 1
  %restore_size = load i64, ptr %size_slot, !tbaa !4
  %top = getelementptr i8, ptr %bottom, i64 %restore_size
  %state_size_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 7
  %state_size = load i64, ptr %state_size_slot, !tbaa !4
  %state_end = getelementptr i8, ptr %state, i64 %state_size
  %active_end = getelementptr %coroutine_active, ptr %active, i32 1
  store ptr null, ptr %bottom_slot, !tbaa !4
  ; Preserve the latest control state and yielded/result values in the image
  ; before restoring caller frames that might contain stack-promoted records.
  call void @copy_record(ptr %active, ptr %active_end, ptr %bottom, ptr %top, ptr %displaced_buf, i1 true)
  call void @copy_record(ptr %state, ptr %state_end, ptr %bottom, ptr %top, ptr %displaced_buf, i1 true)
  ; Keep memcpy's call frame below the destination, including its argument-home area.
  notail call void @llvm.memcpy.p0.p0.i64(ptr %bottom, ptr %displaced_buf, i64 %restore_size, i1 false) memory(none, argmem: readwrite)
  ret void
}

define internal i32 @delim_tag_value() alwaysinline {
  %local = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 3), !tbaa !27
  %present = icmp ne ptr %local, null
  br i1 %present, label %inner, label %outer
inner:
  %value = load i32, ptr %local
  ret i32 %value
outer:
  %base = load i32, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 2), !tbaa !27
  ret i32 %base
}

define internal ptr @delim_new(ptr %region) alwaysinline {
  %size = ptrtoint ptr getelementptr (%delim_task, ptr null, i32 1) to i64
  %task = call noalias ptr @Allocate(ptr %region, i64 %size)
  %region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  store ptr %region, ptr %region_slot, !tbaa !11
  ret ptr %task
}

define internal void @delim_resume(ptr %active, ptr %state, i1 %shared) alwaysinline {
entry:
  br i1 %shared, label %exit, label %copy
copy:
  %sp = call ptr @llvm.stacksave() memory(inaccessiblemem: read)
  call void @delim_prepare(ptr %active, ptr %state, ptr %sp)
  br label %exit
exit:
  ret void
}

define hidden void @delim_prepare(ptr %active, ptr %state, ptr %sp) noinline {
entry:
  %callee = getelementptr %delim_task, ptr %state, i32 0, i32 1
  %bottom = call ptr @load_context_sp(ptr %callee)
  %top_slot = getelementptr %delim_task, ptr %state, i32 0, i32 3
  %top = load ptr, ptr %top_slot, !tbaa !4
  %range = call i64 @section_size(ptr %top, ptr %bottom)
  call void @displace_range(ptr %active, ptr %bottom, i64 %range, ptr %sp, ptr @recover_caller)
  %snapshot = getelementptr %delim_task, ptr %state, i32 0, i32 2
  %size_slot = getelementptr %stack_copy, ptr %snapshot, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %saved = icmp ne i64 %size, 0
  br i1 %saved, label %restore, label %exit
restore:
  %saved_copy = load %stack_copy, ptr %snapshot, !tbaa !4
  %context = load [3 x ptr], ptr %callee, !tbaa !4
  %active_copy = call ptr @copy_slot(ptr %active)
  %active_callee = call ptr @callee_buf(ptr %active)
  %active_top = call ptr @top_slot(ptr %active)
  store %stack_copy %saved_copy, ptr %active_copy, !tbaa !4
  store [3 x ptr] %context, ptr %active_callee, !tbaa !4
  store ptr %top, ptr %active_top, !tbaa !4
  %below = icmp ult ptr %sp, %bottom
  %base = select i1 %below, ptr %sp, ptr %bottom
  %scratch = getelementptr i8, ptr %base, i64 -32
  call void @commit_stack(ptr %scratch)
  call void @llvm.stackrestore(ptr %scratch) memory(inaccessiblemem: readwrite)
  call void @restore_coroutine(ptr %active) memory(read, argmem: readwrite, inaccessiblemem: readwrite)
  unreachable
exit:
  ret void
}

define internal void @delim_run_common(ptr %task, ptr %body, i1 %on_stack) alwaysinline {
entry:
  %caller_context = alloca [3 x ptr], align 8
  %capture = alloca ptr, align 8
  %started = icmp eq ptr %body, null
  br i1 %started, label %enter, label %install
install:
  %return_slot = call ptr @llvm.addressofreturnaddress()
  %top = getelementptr i8, ptr %return_slot, i64 40
  %top_slot = getelementptr %delim_task, ptr %task, i32 0, i32 3
  store ptr %top, ptr %top_slot, !tbaa !4
  %home = call ptr @llvm.stacksave() memory(inaccessiblemem: read)
  %root_fp = call ptr @llvm.localaddress()
  %home_slot = getelementptr %delim_task, ptr %task, i32 0, i32 7
  %root_slot = getelementptr %delim_task, ptr %task, i32 0, i32 8
  store ptr %home, ptr %home_slot, !tbaa !4
  store ptr %root_fp, ptr %root_slot, !tbaa !4
  br label %enter
enter:
  %parent_env_body = load ptr, ptr @current_body, !tbaa !41
  %parent_env = load %stack_environment, ptr @stack_environment, !tbaa !27
  store ptr %caller_context, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  store ptr %task, ptr @current_body, !tbaa !41
  %base = call i32 @delim_tag_value()
  %task_local_slot = getelementptr %delim_task, ptr %task, i32 0, i32 6
  %task_local = load ptr, ptr %task_local_slot, !tbaa !4
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %flag = load ptr, ptr %flag_slot, !tbaa !4
  %resident = icmp ne ptr %flag, null
  br label %prepare
prepare:
  %sp = call ptr @llvm.stacksave() memory(inaccessiblemem: read)
  %fp = call ptr @llvm.localaddress() memory(none)
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %callee_sp = call ptr @load_context_sp(ptr %context)
  %same_sp = icmp eq ptr %callee_sp, %sp
  %same = or i1 %on_stack, false
  %different = xor i1 %same, true
  %needs_copy = and i1 %started, %different
  br i1 %needs_copy, label %allocate, label %call
allocate:
  %record = call ptr @new_backup(ptr %task)
  %created = call ptr @region_of(ptr %record)
  br label %call
call:
  %active = phi ptr [ %record, %allocate ], [ null, %prepare ]
  %region = phi ptr [ %created, %allocate ], [ null, %prepare ]
  store ptr %active, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 1), !tbaa !27
  store i32 %base, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 2), !tbaa !27
  store ptr %task_local, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 3), !tbaa !27
  %first = call i1 @save_effect_ip(ptr %caller_context, ptr %capture)
  br i1 %first, label %dispatch, label %after
dispatch:
  call void @save_context(ptr %caller_context, ptr %sp, ptr %fp)
  br i1 %started, label %resume, label %start
start:
  call void %body()
  br label %after
resume:
  %done_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  %progress = load i64, ptr %done_slot, !tbaa !32
  %done_byte = and i64 %progress, 1
  %done = icmp ne i64 %done_byte, 0
  br i1 %done, label %after, label %transfer
transfer:
  br i1 %on_stack, label %stack, label %heap
stack:
  call void @stack_call(ptr %task, ptr %sp, ptr %fp)
  br label %after
heap:
  %heap_context = call ptr @caller_buf(ptr %active)
  %saved_caller = load [3 x ptr], ptr %caller_context
  store [3 x ptr] %saved_caller, ptr %heap_context
  store ptr %heap_context, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  store ptr null, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 4), !tbaa !27
  call void @delim_observe(ptr %caller_context)
  call void @ObserveProgram(ptr null)
  %shared = xor i1 %needs_copy, true
  call void @delim_resume(ptr %active, ptr %task, i1 %shared)
  call void @coroutine_jump(ptr %context)
  br label %after
after:
  %progress_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  br i1 %needs_copy, label %preserve, label %leave
preserve:
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  br label %leave
leave:
  call void @task_changed(ptr %task)
  call void @EffectMemory(ptr null)
  store ptr %parent_env_body, ptr @current_body, !tbaa !41
  store %stack_environment %parent_env, ptr @stack_environment, !tbaa !27
  br i1 %needs_copy, label %remove, label %returned
remove:
  call void @RemoveRegionExact(ptr allocptr %region)
  br label %returned
returned:
  ret void
}

; If the preservation branch survives optimization, unwind.init affects the
; function's native prologue/epilogue. It is not a runtime-conditional spill.
define internal void @delim_enter(ptr %task, ptr %body) alwaysinline {
  %progress_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  store i64 0, ptr %progress_slot, !tbaa !32
  %fp = call ptr @llvm.localaddress()
  %frame_slot = getelementptr %delim_task, ptr %task, i32 0, i32 1, i32 0
  store ptr %fp, ptr %frame_slot, !tbaa !34
  call void @delim_run_common(ptr %task, ptr %body, i1 false)
  %last_frame = load ptr, ptr %frame_slot, !tbaa !34
  %different = icmp ne ptr %last_frame, %fp
  br i1 %different, label %preserve, label %exit
preserve:
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  br label %exit
exit:
  ret void
}

define internal void @delim_run(ptr %task) alwaysinline {
  %root_slot = getelementptr %delim_task, ptr %task, i32 0, i32 8
  %body_frame_slot = getelementptr %delim_task, ptr %task, i32 0, i32 1, i32 0
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %root = load ptr, ptr %root_slot, !tbaa !4
  %body_frame = load ptr, ptr %body_frame_slot, !tbaa !34
  %flag = load ptr, ptr %flag_slot, !tbaa !4
  %resident = icmp ne ptr %flag, null
  %fp = call ptr @llvm.localaddress()
  %same_root = icmp eq ptr %root, %fp
  %same_body = icmp eq ptr %body_frame, %fp
  %same = and i1 %same_root, %same_body
  %on_stack = and i1 %resident, %same
  br i1 %on_stack, label %stack, label %heap
stack:
  call void @delim_run_common(ptr %task, ptr null, i1 true)
  br label %returned
heap:
  call void @delim_run_common(ptr %task, ptr null, i1 false) noinline
  br label %returned
returned:
  br i1 %resident, label %mark, label %exit
mark:
  store i1 true, ptr %flag, !tbaa !25
  br label %exit
exit:
  ret void
}

define internal void @delim_finish() alwaysinline {
  %task = load ptr, ptr @current_body, !tbaa !41
  %done = getelementptr %delim_task, ptr %task, i32 0, i32 0
  store i64 -1, ptr %done, !tbaa !32
  %return_context = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  call void @coroutine_jump(ptr %return_context)
  ret void
}

define internal void @delim_invoke(i32 %argument, ptr %handler) alwaysinline {
entry:
  %capture = alloca ptr, align 8
  %resumed = alloca i1
  %task = load ptr, ptr @current_body, !tbaa !41
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %local_slot = getelementptr %delim_task, ptr %task, i32 0, i32 6
  %copy = getelementptr %delim_task, ptr %task, i32 0, i32 2
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %local = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 3), !tbaa !27
  %sp = call ptr @llvm.stacksave() memory(inaccessiblemem: read)
  %fp = call ptr @llvm.localaddress()
  %progress_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  %progress_bits = load i64, ptr %progress_slot, !tbaa !32
  %first = call i1 @save_effect_ip(ptr %context, ptr %capture)
  br i1 %first, label %invoke, label %resume
invoke:
  %done_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  call void @save_context(ptr %context, ptr %sp, ptr %fp)
  store i64 0, ptr %size_slot, !tbaa !4
  store i1 false, ptr %resumed, !tbaa !25
  store ptr %resumed, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr %local_slot, !tbaa !4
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
  %return_context = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  call void @coroutine_jump(ptr %return_context)
  br label %resume
resume:
  call void @EffectMemory(ptr null)
  call void @delim_control(ptr @stack_environment)
  ; Only the active invocation and the outer tag are supplied by the new caller.
  store i64 0, ptr %size_slot, !tbaa !4
  store ptr null, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 3), !tbaa !27
  %room = icmp ne i64 %progress_bits, -2
  %step = select i1 %room, i64 2, i64 0
  %next_progress = add i64 %progress_bits, %step
  store i64 %next_progress, ptr %progress_slot, !tbaa !32
  store ptr %task, ptr @current_body, !tbaa !41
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

define internal noalias ptr @stack_space(ptr %task, ptr %old_sp) noinline {
  %home_slot = getelementptr %delim_task, ptr %task, i32 0, i32 7
  %top_slot = getelementptr %delim_task, ptr %task, i32 0, i32 3
  %home = load ptr, ptr %home_slot, !tbaa !4
  %top = load ptr, ptr %top_slot, !tbaa !4
  %size = call i64 @section_size(ptr %top, ptr %home)
  %padded = add i64 %size, 15
  %frame_bytes = and i64 %padded, -16
  %header_size = ptrtoint ptr getelementptr (%stack_record, ptr null, i32 1) to i64
  %padded_header = add i64 %header_size, 15
  %header_bytes = and i64 %padded_header, -16
  %two_frames = mul i64 %frame_bytes, 2
  %content_bytes = add i64 %two_frames, %header_bytes
  %bytes = add i64 %content_bytes, 16
  %negative = sub i64 0, %bytes
  %bottom = getelementptr i8, ptr %old_sp, i64 %negative
  %floor = getelementptr i8, ptr %bottom, i64 16
  call void @commit_stack(ptr %bottom)
  ret ptr %floor
}

define internal ptr @stack_save(ptr %task, ptr %old_sp, ptr %floor, ptr %fp) alwaysinline {
  %home_slot = getelementptr %delim_task, ptr %task, i32 0, i32 7
  %top_slot = getelementptr %delim_task, ptr %task, i32 0, i32 3
  %home = load ptr, ptr %home_slot, !tbaa !4
  %top = load ptr, ptr %top_slot, !tbaa !4
  %size = call i64 @section_size(ptr %top, ptr %home)
  %padded = add i64 %size, 15
  %frame_bytes = and i64 %padded, -16
  %image = getelementptr i8, ptr %floor, i64 %frame_bytes
  %record = getelementptr i8, ptr %image, i64 %frame_bytes
  %parent = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 4), !tbaa !27
  %caller = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  %task_slot = getelementptr %stack_record, ptr %record, i32 0, i32 1
  %image_slot = getelementptr %stack_record, ptr %record, i32 0, i32 2
  %caller_slot = getelementptr %stack_record, ptr %record, i32 0, i32 3
  %hook = getelementptr %stack_record, ptr %record, i32 0, i32 4
  store ptr %parent, ptr %record
  store ptr %task, ptr %task_slot
  store ptr %image, ptr %image_slot
  store ptr %caller, ptr %caller_slot
  call void @llvm.memcpy.p0.p0.i64(ptr %image, ptr %home, i64 %size, i1 false)
  store ptr %record, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 4), !tbaa !27
  %return_sp = getelementptr i8, ptr %floor, i64 -8
  %saved_ip_slot = getelementptr [3 x ptr], ptr %caller, i32 0, i32 1
  %return_ip = load ptr, ptr %saved_ip_slot
  store ptr %fp, ptr %hook
  %caller_ip = getelementptr [3 x ptr], ptr %hook, i32 0, i32 1
  %caller_sp = getelementptr [3 x ptr], ptr %hook, i32 0, i32 2
  store ptr @stack_return, ptr %caller_ip
  store ptr %return_sp, ptr %caller_sp
  store ptr %hook, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %body_sp_slot = getelementptr [3 x ptr], ptr %context, i32 0, i32 2
  store ptr %floor, ptr %body_sp_slot
  ret ptr %return_ip
}

; The caller already checked residency and frame equality. A compile-time-known
; progress value permits the experimental no-copy path; other cases save a frame.
define internal void @stack_call(ptr %task, ptr %old_sp, ptr %fp) alwaysinline {
entry:
  %progress_slot = getelementptr %delim_task, ptr %task, i32 0, i32 0
  %progress_bits = load i64, ptr %progress_slot, !tbaa !32
  %room = icmp ne i64 %progress_bits, -2
  %known = call i1 @llvm.is.constant.i64(i64 %progress_bits)
  %can_skip = and i1 %known, %room
  br i1 %can_skip, label %jump, label %copy
copy:
  %floor = call noalias ptr @stack_space(ptr %task, ptr %old_sp)
  call void @llvm.stackrestore(ptr %floor) memory(inaccessiblemem: readwrite)
  %return_ip = call ptr @stack_save(ptr %task, ptr %old_sp, ptr %floor, ptr %fp)
  %return_sp = getelementptr i8, ptr %floor, i64 -8
  store ptr %return_ip, ptr %return_sp
  br label %jump
jump:
  %resume_sp = phi ptr [ %old_sp, %entry ], [ %floor, %copy ]
  %sp_slot = getelementptr %delim_task, ptr %task, i32 0, i32 1, i32 2
  store ptr %resume_sp, ptr %sp_slot, !tbaa !4
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  call void @coroutine_jump(ptr %context)
  ret void
}

define hidden void @stack_return() noinline {
  %record = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 4), !tbaa !27
  %task_slot = getelementptr %stack_record, ptr %record, i32 0, i32 1
  %image_slot = getelementptr %stack_record, ptr %record, i32 0, i32 2
  %caller_slot = getelementptr %stack_record, ptr %record, i32 0, i32 3
  %parent = load ptr, ptr %record
  %task = load ptr, ptr %task_slot
  %image = load ptr, ptr %image_slot
  %caller = load ptr, ptr %caller_slot
  %home_slot = getelementptr %delim_task, ptr %task, i32 0, i32 7
  %top_slot = getelementptr %delim_task, ptr %task, i32 0, i32 3
  %frame = load ptr, ptr %home_slot, !tbaa !4
  %top = load ptr, ptr %top_slot, !tbaa !4
  %size = call i64 @section_size(ptr %top, ptr %frame)
  %task_end = getelementptr %delim_task, ptr %task, i32 1
  call void @copy_record(ptr %task, ptr %task_end, ptr %frame, ptr %top, ptr %image, i1 true)
  call void @llvm.memcpy.p0.p0.i64(ptr %frame, ptr %image, i64 %size, i1 false)
  %floor_slot = getelementptr [3 x ptr], ptr %caller, i32 0, i32 2
  %floor = load ptr, ptr %floor_slot
  store ptr %parent, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 4), !tbaa !27
  store ptr %caller, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  musttail call void @stack_jump()
  ret void
}

define internal void @stack_jump() noinline {
  %jump = load i1, ptr @coroutine_always_one
  br i1 %jump, label %transfer, label %exit
transfer:
  %caller = load ptr, ptr getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 0), !tbaa !27
  call void @effect_jump_context(ptr %caller)
  unreachable
exit:
  ret void
}

define internal ptr @new_backup(ptr %task) noinline {
  %region = call noalias ptr @CreateRegion()
  %bytes = ptrtoint ptr getelementptr (%coroutine_active, ptr null, i32 1) to i64
  %active = call noalias ptr @Allocate(ptr %region, i64 %bytes)
  %region_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 1
  %size_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 7
  %state_size = ptrtoint ptr getelementptr (%delim_task, ptr null, i32 1) to i64
  store ptr %region, ptr %region_slot, !tbaa !11
  store i64 %state_size, ptr %size_slot, !tbaa !4
  %task_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 2
  store ptr %task, ptr %task_slot, !tbaa !27
  ret ptr %active
}

define hidden void @task_changed(ptr nocapture %value) alwaysinline nofree nosync nounwind willreturn {
  ; Reload changes made before transfer; observing preceding stores belongs at the departure point.
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture nofree %value) nofree nosync nounwind willreturn memory(argmem: write), !tbaa !32
  ret void
}

define hidden void @delim_control(ptr nocapture %value) alwaysinline nofree nosync nounwind willreturn {
  ; Reload changes made before transfer; observing preceding stores belongs at the departure point.
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture nofree %value) nofree nosync nounwind willreturn memory(argmem: write, inaccessiblemem: write), !tbaa !27
  ret void
}

; Publish program writes and recovery records before transfer. The separate
; current_body identity is excluded: resumption reconstructs it, while recovery
; reads the body pointer stored in its recovery record.
define internal void @ObserveProgram(ptr nocapture %value) alwaysinline nofree nosync nounwind willreturn {
  ; Reload changes made before transfer; observing preceding stores belongs at the departure point.
  call void asm sideeffect "", "r,~{memory}"(ptr nocapture nofree %value) nofree nosync nounwind willreturn memory(read, inaccessiblemem: readwrite), !tbaa !39
  ret void
}

!0 = !{}
!1 = !{!"coroutine memory"}
!2 = !{!"private", !38}
!3 = !{!"program", !38}
!4 = !{!2, !2, i64 0}
!5 = !{!3, !3, i64 0}
!6 = !{!"transfer control", !2}
!7 = !{!6, !6, i64 0}
!8 = !{!"same-SP token", !2}
!9 = !{!8, !8, i64 0}
!10 = !{!"region handle", !2}
!11 = !{!10, !10, i64 0}
!12 = !{!"coroutine state", !38, i64 0}
!13 = !{!12, !12, i64 0}
!14 = !{!15, !15, i64 0}
!15 = !{!"region frame", !12, i64 0}
!16 = !{!17, !17, i64 0}
!17 = !{!"region registration", !38}
!18 = !{!19, !19, i64 0}
!19 = !{!"transfer flag", !38}
!20 = !{!21, !21, i64 0}
!21 = !{!"effect jump buffer", !38}
!22 = !{!23, !23, i64 0}
!23 = !{!"stack state", !38}
!24 = !{!"delimiter resume status", !38}
!25 = !{!24, !24, i64 0}
!26 = !{!"return environment", !38}
!27 = !{!26, !26, i64 0}
!28 = !{!29, !29, i64 0}
!29 = !{!"stack return control", !38}
!30 = !{!31, !31, i64 0}
!31 = !{!"task completion", !38}
!32 = !{!33, !33, i64 0}
!33 = !{!"body progress", !38}
!34 = !{!35, !35, i64 0}
!35 = !{!"captured frame identity", !38}
!38 = !{!"published memory", !1}
!39 = !{!38, !38, i64 0}
!40 = !{!"current body identity", !1}
!41 = !{!40, !40, i64 0}
