; Experimental handler frames. Only effect operands and runtime control state
; are materialized; handler locals retain their ordinary generated code.
%fresh_record = type { ptr, ptr, i32, i1 }
@fresh_top = internal thread_local(localexec) global ptr null
@fresh_phase = internal thread_local(localexec) global i1 false
@fresh_ip = internal thread_local(localexec) global ptr null
@fresh_flag = internal thread_local(localexec) global i1 false

define internal void @fresh_invoke(i32 %argument) alwaysinline personality ptr @spill_personality {
entry:
  %capture = alloca %handler_capture, align 8
  %dispatch_context = alloca [3 x ptr], align 8
  %task = load ptr, ptr @delim_current, !tbaa !4
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %local_slot = getelementptr %delim_task, ptr %task, i32 0, i32 6
  %size_slot = getelementptr %delim_task, ptr %task, i32 0, i32 2, i32 1
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %sp = call ptr @llvm.stacksave() memory(none)
  %fp = call ptr @llvm.localaddress() memory(none)
  %local = load ptr, ptr @delim_local
  %first = call i1 @save_effect_ip(ptr %context, ptr %capture)
  br i1 %first, label %prepare, label %resume
prepare:
  store i8 0, ptr %task, !tbaa !5
  call void @save_context(ptr %context, ptr %sp, ptr %fp)
  store ptr %local, ptr %local_slot, !tbaa !4
  store i64 0, ptr %size_slot, !tbaa !4
  invoke void @save_ip_inner(ptr @fresh_flag, ptr @fresh_ip) memory(argmem: write) willreturn
      to label %dispatch unwind label %unwind
unwind:
  %pad = cleanuppad within none []
  br label %dispatch
dispatch:
  call void @EffectMemory(ptr @fresh_phase) memory(argmem: write)
  %entered = load i1, ptr @fresh_phase
  br i1 %entered, label %handler, label %allocate
allocate:
  %top_slot = call ptr @llvm.addressofreturnaddress()
  %top = getelementptr i8, ptr %top_slot, i64 8
  call void @fresh_prepare(ptr %task, i32 %argument, ptr %sp, ptr %fp, ptr %top, ptr %dispatch_context)
  store i1 true, ptr @fresh_phase
  call void @coroutine_jump(ptr %dispatch_context)
  unreachable
handler:
  store i1 false, ptr @fresh_phase
  call void @EffectMemory(ptr @fresh_top) memory(argmem: write)
  %current = load ptr, ptr @fresh_top
  %current_task_slot = getelementptr inbounds %fresh_record, ptr %current, i32 0, i32 1
  %current_argument_slot = getelementptr inbounds %fresh_record, ptr %current, i32 0, i32 2
  %current_task = load ptr, ptr %current_task_slot
  %current_argument = load i32, ptr %current_argument_slot
  %current_resumed = getelementptr inbounds %fresh_record, ptr %current, i32 0, i32 3
  %current_flag = getelementptr %delim_task, ptr %current_task, i32 0, i32 4
  store ptr %current_resumed, ptr %current_flag, !tbaa !4
  %method = load ptr, ptr @delim_handler
  call void %method(i32 %current_argument, ptr %current_task)
  call void @EffectMemory(ptr @fresh_top) memory(argmem: write)
  %leaving = load ptr, ptr @fresh_top
  %parent = load ptr, ptr %leaving
  store ptr %parent, ptr @fresh_top
  call void @coroutine_jump(ptr @delim_caller)
  unreachable
resume:
  call void @delim_control(ptr @delim_caller)
  call void @delim_control(ptr @delim_backup)
  call void @EffectMemory(ptr @delim_base) memory(argmem: write)
  store i64 0, ptr %size_slot, !tbaa !4
  store ptr null, ptr %flag_slot, !tbaa !4
  store ptr %local, ptr @delim_local
  ret void
}

define internal void @fresh_prepare(ptr %task, i32 %argument, ptr %sp, ptr %fp, ptr %top, ptr %dispatch_context) noinline {
  %frame_size = call i64 @section_size(ptr %top, ptr %sp)
  ; Fixed headroom is a probe bound, not an adopted language stack limit.
  %bytes = add i64 %frame_size, 65551
  %region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  %region = load ptr, ptr %region_slot, !tbaa !11
  %space = call noalias ptr @Allocate(ptr %region, i64 %bytes)
  %unaligned_sp = getelementptr i8, ptr %space, i64 65551
  %unaligned_int = ptrtoint ptr %unaligned_sp to i64
  %aligned_int = and i64 %unaligned_int, -16
  %new_sp = inttoptr i64 %aligned_int to ptr
  %old_sp_int = ptrtoint ptr %sp to i64
  %old_fp_int = ptrtoint ptr %fp to i64
  %fp_offset = sub i64 %old_fp_int, %old_sp_int
  %new_fp = getelementptr i8, ptr %new_sp, i64 %fp_offset
  %record_size = ptrtoint ptr getelementptr (%fresh_record, ptr null, i32 1) to i64
  %record = call noalias ptr @Allocate(ptr %region, i64 %record_size)
  %previous = load ptr, ptr @fresh_top
  %record_task = getelementptr %fresh_record, ptr %record, i32 0, i32 1
  %record_argument = getelementptr %fresh_record, ptr %record, i32 0, i32 2
  %record_resumed = getelementptr %fresh_record, ptr %record, i32 0, i32 3
  store ptr %previous, ptr %record
  store ptr %task, ptr %record_task
  store i32 %argument, ptr %record_argument
  store i1 false, ptr %record_resumed
  store ptr %record, ptr @fresh_top
  %ip = load ptr, ptr @fresh_ip
  %ip_slot = getelementptr [3 x ptr], ptr %dispatch_context, i32 0, i32 1
  store ptr %ip, ptr %ip_slot
  call void @save_context(ptr %dispatch_context, ptr %new_sp, ptr %new_fp)
  ret void
}

define internal ptr @fresh_backup() noinline {
  %region = call noalias ptr @CreateRegion()
  %bytes = ptrtoint ptr getelementptr (%coroutine_active, ptr null, i32 1) to i64
  %active = call noalias ptr @Allocate(ptr %region, i64 %bytes)
  %region_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 1
  %size_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 7
  %state_size = ptrtoint ptr getelementptr (%delim_task, ptr null, i32 1) to i64
  store ptr %region, ptr %region_slot, !tbaa !11
  store i64 %state_size, ptr %size_slot, !tbaa !4
  ret ptr %active
}
