; Handler invocations keep their own typed state. Ordinary function signatures
; are unchanged; the locals packet models lowering at a coroutine-call expression.
%return_handler = type { ptr, ptr, [3 x ptr], i1 }
%return_entry = type { ptr, %return_handler }
%return_state = type { %return_handler, ptr, ptr, i32, ptr, ptr, [3 x ptr], i1 }
@return_handler = internal thread_local(localexec) global ptr null
@return_pending = internal thread_local(localexec) global ptr null
@return_top = internal thread_local(localexec) global ptr null
@return_resumed = internal thread_local(localexec) global i1 false

define internal i1 @return_claim(ptr %function) alwaysinline {
entry:
  %pending = load ptr, ptr @return_pending, !tbaa !28
  %present = icmp ne ptr %pending, null
  br i1 %present, label %check, label %none
check:
  %expected = load ptr, ptr %pending, !tbaa !28
  %matches = icmp eq ptr %expected, %function
  br i1 %matches, label %claim, label %none
claim:
  store ptr null, ptr @return_pending, !tbaa !28
  ret i1 true
none:
  ret i1 false
}

define internal ptr @return_call(ptr %task, i1 %claimed, ptr %locals, i64 %bytes) alwaysinline personality ptr @spill_personality {
entry:
  %done = load i8, ptr %task, !tbaa !5
  %complete = icmp ne i8 %done, 0
  br i1 %complete, label %finished, label %active
finished:
  ret ptr %locals
active:
  br i1 %claimed, label %check, label %slow
check:
  %owner = load ptr, ptr @return_handler, !tbaa !28
  %owner_task_slot = getelementptr %return_handler, ptr %owner, i32 0, i32 1
  %owner_task = load ptr, ptr %owner_task_slot, !tbaa !28
  %same_task = icmp eq ptr %task, %owner_task
  %sp = call ptr @llvm.stacksave() memory(none)
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %body_sp = call ptr @load_context_sp(ptr %context)
  %same_sp = icmp eq ptr %sp, %body_sp
  %fast = and i1 %same_task, %same_sp
  br i1 %fast, label %prepare, label %slow
slow:
  %slow_value = call ptr @return_slow(ptr %task, ptr %locals)
  ret ptr %slow_value
prepare:
  %region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  %region = load ptr, ptr %region_slot, !tbaa !11
  %header_size = ptrtoint ptr getelementptr (%return_state, ptr null, i32 1) to i64
  %size = add i64 %header_size, %bytes
  %state = call noalias ptr @Allocate(ptr %region, i64 %size)
  %header = load %return_handler, ptr %owner, !tbaa !28
  store %return_handler %header, ptr %state, !tbaa !28
  %previous = load ptr, ptr @return_top, !tbaa !28
  %old_task = load ptr, ptr @delim_current, !tbaa !4
  %old_backup = load ptr, ptr @delim_backup, !tbaa !27
  %old_base = load i32, ptr @delim_base
  %old_local = load ptr, ptr @delim_local
  %parent_slot = getelementptr %return_state, ptr %state, i32 0, i32 1
  %backup_slot = getelementptr %return_state, ptr %state, i32 0, i32 2
  %base_slot = getelementptr %return_state, ptr %state, i32 0, i32 3
  %local_slot = getelementptr %return_state, ptr %state, i32 0, i32 4
  %saved_task_slot = getelementptr %return_state, ptr %state, i32 0, i32 5
  %return_context = getelementptr %return_state, ptr %state, i32 0, i32 6
  %flag_slot = getelementptr %return_state, ptr %state, i32 0, i32 7
  %value_slot = getelementptr i8, ptr %state, i64 %header_size
  store ptr %previous, ptr %parent_slot, !tbaa !28
  store ptr %old_backup, ptr %backup_slot, !tbaa !28
  store i32 %old_base, ptr %base_slot, !tbaa !28
  store ptr %old_local, ptr %local_slot, !tbaa !28
  store ptr %old_task, ptr %saved_task_slot, !tbaa !28
  call void @llvm.memcpy.p0.p0.i64(ptr %value_slot, ptr %locals, i64 %bytes, i1 false)
  store ptr %state, ptr @return_top, !tbaa !28
  %ip_slot = getelementptr [3 x ptr], ptr %return_context, i32 0, i32 1
  invoke void @save_ip_inner(ptr %flag_slot, ptr %ip_slot) memory(argmem: write) willreturn
      to label %captured unwind label %unwind
unwind:
  %pad = cleanuppad within none []
  br label %captured
captured:
  ; No pre-capture SSA value is used on the returning edge.
  call void @return_changed(ptr @return_top)
  %frame = load ptr, ptr @return_top, !tbaa !28
  %frame_flag = getelementptr %return_state, ptr %frame, i32 0, i32 7
  %initial = load i1, ptr %frame_flag, !tbaa !28
  store i1 false, ptr %frame_flag, !tbaa !28
  br i1 %initial, label %transfer, label %returned
transfer:
  %fp = call ptr @llvm.localaddress() memory(none)
  call void @save_context(ptr %return_context, ptr %sp, ptr %fp)
  %saved = load [3 x ptr], ptr %return_context
  store [3 x ptr] %saved, ptr @delim_caller
  store i1 true, ptr @return_resumed, !tbaa !25
  store ptr null, ptr @return_handler, !tbaa !28
  call void @return_observe(ptr @return_top)
  call void @return_observe(ptr %state)
  call void @delim_observe(ptr @delim_caller)
  call void @return_program(ptr null)
  call void @coroutine_jump(ptr %context)
  br label %returned
returned:
  %result = call ptr @return_finish(ptr %frame)
  store i1 true, ptr @return_resumed, !tbaa !25
  ret ptr %result
}

define internal ptr @return_finish(ptr %frame) noinline {
  call void @EffectMemory(ptr null)
  %restore_parent = getelementptr %return_state, ptr %frame, i32 0, i32 1
  ; The handler header already contains its invocation's return destination.
  %restore_caller = getelementptr %return_handler, ptr %frame, i32 0, i32 2
  %restore_backup = getelementptr %return_state, ptr %frame, i32 0, i32 2
  %restore_base = getelementptr %return_state, ptr %frame, i32 0, i32 3
  %restore_local = getelementptr %return_state, ptr %frame, i32 0, i32 4
  %restore_task = getelementptr %return_state, ptr %frame, i32 0, i32 5
  %parent = load ptr, ptr %restore_parent, !tbaa !28
  %caller = load [3 x ptr], ptr %restore_caller
  %backup = load ptr, ptr %restore_backup, !tbaa !28
  %base = load i32, ptr %restore_base, !tbaa !28
  %local = load ptr, ptr %restore_local, !tbaa !28
  %caller_task = load ptr, ptr %restore_task, !tbaa !28
  store ptr %parent, ptr @return_top, !tbaa !28
  store ptr %frame, ptr @return_handler, !tbaa !28
  store [3 x ptr] %caller, ptr @delim_caller
  store ptr %backup, ptr @delim_backup, !tbaa !27
  store i32 %base, ptr @delim_base
  store ptr %local, ptr @delim_local
  store ptr %caller_task, ptr @delim_current, !tbaa !4
  %payload_size = ptrtoint ptr getelementptr (%return_state, ptr null, i32 1) to i64
  %result = getelementptr i8, ptr %frame, i64 %payload_size
  ret ptr %result
}

define internal ptr @return_slow(ptr %task, ptr %locals) noinline {
entry:
  %handler = load ptr, ptr @return_handler, !tbaa !28
  %has_handler = icmp ne ptr %handler, null
  br i1 %has_handler, label %check, label %call
check:
  %task_slot = getelementptr %return_handler, ptr %handler, i32 0, i32 1
  %handler_task = load ptr, ptr %task_slot, !tbaa !28
  %matches = icmp eq ptr %handler_task, %task
  br label %call
call:
  %resumes_handler = phi i1 [ false, %entry ], [ %matches, %check ]
  call void @delim_run(ptr %task, ptr null)
  br i1 %resumes_handler, label %mark, label %exit
mark:
  store i1 true, ptr @return_resumed, !tbaa !25
  br label %exit
exit:
  ret ptr %locals
}

define internal void @return_invoke(i32 %argument) alwaysinline {
entry:
  %capture = alloca %handler_capture, align 8
  %invocation = alloca %return_entry, align 8
  %header = getelementptr %return_entry, ptr %invocation, i32 0, i32 1
  %task = load ptr, ptr @delim_current, !tbaa !4
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %local_slot = getelementptr %delim_task, ptr %task, i32 0, i32 6
  %copy_size = getelementptr %delim_task, ptr %task, i32 0, i32 2, i32 1
  %local = load ptr, ptr @delim_local
  %sp = call ptr @llvm.stacksave() memory(none)
  %fp = call ptr @llvm.localaddress()
  %first = call i1 @save_effect_ip(ptr %context, ptr %capture)
  br i1 %first, label %invoke, label %resume
invoke:
  store i8 0, ptr %task, !tbaa !5
  call void @save_context(ptr %context, ptr %sp, ptr %fp)
  store i64 0, ptr %copy_size, !tbaa !4
  store ptr @return_resumed, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr %local_slot, !tbaa !4
  %previous = load ptr, ptr @return_handler, !tbaa !28
  %parent_flag = load i1, ptr @return_resumed, !tbaa !25
  %caller = load [3 x ptr], ptr @delim_caller
  %method = load ptr, ptr @delim_handler
  %previous_slot = getelementptr %return_handler, ptr %header, i32 0, i32 0
  %task_slot = getelementptr %return_handler, ptr %header, i32 0, i32 1
  %caller_slot = getelementptr %return_handler, ptr %header, i32 0, i32 2
  %parent_flag_slot = getelementptr %return_handler, ptr %header, i32 0, i32 3
  store ptr %method, ptr %invocation, !tbaa !28
  store ptr %previous, ptr %previous_slot, !tbaa !28
  store ptr %task, ptr %task_slot, !tbaa !28
  store [3 x ptr] %caller, ptr %caller_slot, !tbaa !28
  store i1 %parent_flag, ptr %parent_flag_slot, !tbaa !28
  store i1 false, ptr @return_resumed, !tbaa !25
  store ptr %header, ptr @return_handler, !tbaa !28
  store ptr %invocation, ptr @return_pending, !tbaa !28
  call void %method(i32 %argument, ptr %task)
  call void @return_changed(ptr @return_handler)
  %returned_header = load ptr, ptr @return_handler, !tbaa !28
  %was_resumed = load i1, ptr @return_resumed, !tbaa !25
  br i1 %was_resumed, label %leave, label %park
park:
  %returned_task_slot = getelementptr %return_handler, ptr %returned_header, i32 0, i32 1
  %returned_task = load ptr, ptr %returned_task_slot, !tbaa !28
  %parked_context = getelementptr %delim_task, ptr %returned_task, i32 0, i32 1
  %parked_sp = call ptr @load_context_sp(ptr %parked_context)
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  call void @delim_park(ptr %returned_task, ptr %parked_sp)
  %parked_flag = getelementptr %delim_task, ptr %returned_task, i32 0, i32 4
  store ptr null, ptr %parked_flag, !tbaa !4
  br label %leave
leave:
  %returned_previous_slot = getelementptr %return_handler, ptr %returned_header, i32 0, i32 0
  %returned_caller_slot = getelementptr %return_handler, ptr %returned_header, i32 0, i32 2
  %returned_flag_slot = getelementptr %return_handler, ptr %returned_header, i32 0, i32 3
  %returned_previous = load ptr, ptr %returned_previous_slot, !tbaa !28
  %returned_caller = load [3 x ptr], ptr %returned_caller_slot, !tbaa !28
  %returned_flag = load i1, ptr %returned_flag_slot, !tbaa !28
  store i1 %returned_flag, ptr @return_resumed, !tbaa !25
  store ptr %returned_previous, ptr @return_handler, !tbaa !28
  store ptr null, ptr @return_pending, !tbaa !28
  store [3 x ptr] %returned_caller, ptr @delim_caller
  call void @return_program(ptr null)
  call void @coroutine_jump(ptr @delim_caller)
  br label %resume
resume:
  call void @delim_control(ptr @delim_caller)
  call void @delim_control(ptr @delim_backup)
  call void @EffectMemory(ptr @delim_base) memory(argmem: write)
  store i64 0, ptr %copy_size, !tbaa !4
  store ptr null, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr @delim_local
  ret void
}

!28 = !{!29, !29, i64 0}
!29 = !{!"typed resumer state", !1}
