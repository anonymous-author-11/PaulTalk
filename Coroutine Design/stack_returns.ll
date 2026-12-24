; Stack-resident snapshots for returning resumptions sharing the installation
; frame. The record contains runtime state only, never a list of user values.
%stack_record = type { ptr, ptr, ptr, ptr, [3 x ptr] }
@stack_head = internal thread_local(localexec) global ptr null
@stack_floor = internal thread_local(localexec) global ptr null

define internal void @delim_enter(ptr %task, ptr %body) alwaysinline {
  call void @delim_run_common(ptr %task, ptr %body, i1 false)
  ret void
}

define internal void @delim_run(ptr %task) alwaysinline {
  %root_slot = getelementptr %delim_task, ptr %task, i32 0, i32 8
  %body_frame_slot = getelementptr %delim_task, ptr %task, i32 0, i32 1, i32 0
  %flag_slot = getelementptr %delim_task, ptr %task, i32 0, i32 4
  %root = load ptr, ptr %root_slot, !tbaa !4
  %body_frame = load ptr, ptr %body_frame_slot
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

define internal void @stack_call(ptr %task, ptr %old_sp, ptr %fp) alwaysinline {
  %floor = call noalias ptr @stack_space(ptr %task, ptr %old_sp)
  call void @llvm.stackrestore(ptr %floor)
  %return_ip = call ptr @stack_save(ptr %task, ptr %old_sp, ptr %floor, ptr %fp)
  %return_sp = getelementptr i8, ptr %floor, i64 -8
  store ptr %return_ip, ptr %return_sp
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  call void @delim_observe(ptr @delim_caller)
  call void @stack_observe(ptr @stack_head)
  call void @stack_observe(ptr @stack_floor)
  call void @EffectMemory(ptr null) memory(read)
  call void @coroutine_jump(ptr %context)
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

; Runs after SP has moved below the reserved storage. Native calls made while
; copying use the work area below the image and header.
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
  %parent = load ptr, ptr @stack_head
  %caller = load ptr, ptr @delim_caller
  %task_slot = getelementptr %stack_record, ptr %record, i32 0, i32 1
  %image_slot = getelementptr %stack_record, ptr %record, i32 0, i32 2
  %caller_slot = getelementptr %stack_record, ptr %record, i32 0, i32 3
  %hook = getelementptr %stack_record, ptr %record, i32 0, i32 4
  store ptr %parent, ptr %record
  store ptr %task, ptr %task_slot
  store ptr %image, ptr %image_slot
  store ptr %caller, ptr %caller_slot
  call void @llvm.memcpy.p0.p0.i64(ptr %image, ptr %home, i64 %size, i1 false)
  store ptr %record, ptr @stack_head
  store ptr %floor, ptr @stack_floor
  %return_sp = getelementptr i8, ptr %floor, i64 -8
  %saved_ip_slot = getelementptr [3 x ptr], ptr %caller, i32 0, i32 1
  %return_ip = load ptr, ptr %saved_ip_slot
  store ptr %fp, ptr %hook
  %caller_ip = getelementptr [3 x ptr], ptr %hook, i32 0, i32 1
  %caller_sp = getelementptr [3 x ptr], ptr %hook, i32 0, i32 2
  store ptr @stack_return, ptr %caller_ip
  store ptr %return_sp, ptr %caller_sp
  store ptr %hook, ptr @delim_caller
  %context = getelementptr %delim_task, ptr %task, i32 0, i32 1
  %body_sp_slot = getelementptr [3 x ptr], ptr %context, i32 0, i32 2
  store ptr %floor, ptr %body_sp_slot
  ret ptr %return_ip
}

define hidden void @stack_return() noinline {
  %record = load ptr, ptr @stack_head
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
  store ptr %parent, ptr @stack_head
  store ptr %floor, ptr @stack_floor
  store ptr %caller, ptr @delim_caller
  musttail call void @stack_jump()
  ret void
}

; The tail call runs the restore helper's epilogue first. This leaf performs
; the final transfer without a call that needs a preserved register for context.
define internal void @stack_jump() noinline {
  %jump = load i1, ptr @coroutine_always_one
  br i1 %jump, label %transfer, label %exit
transfer:
  %caller = load ptr, ptr @delim_caller
  call void @effect_jump_context(ptr %caller)
  unreachable
exit:
  ret void
}

define internal void @stack_activate(ptr %task) alwaysinline {
  call void @stack_changed(ptr @stack_head)
  call void @stack_changed(ptr @stack_floor)
  %head = load ptr, ptr @stack_head
  %active = icmp ne ptr %head, null
  br i1 %active, label %restore, label %exit
restore:
  %floor = load ptr, ptr @stack_floor
  call void @llvm.stackrestore(ptr %floor)
  br label %exit
exit:
  ret void
}

define internal ptr @new_backup() noinline {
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

!28 = !{!29, !29, i64 0}
!29 = !{!"stack return control", !1}
