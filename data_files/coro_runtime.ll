source_filename = "CoroRuntimeModule"

%stack_copy = type { ptr, i64, i64 }
%coroutine_saved = type { [3 x ptr], [3 x ptr], %stack_copy, ptr, %stack_copy, ptr, ptr, i64, i64 }
%coroutine_handle = type { ptr, ptr }
%coroutine_active = type { %coroutine_saved, ptr }
%coroutine = type { ptr, ptr, i8, i8, ptr }
%exception_value = type { ptr, ptr, i64, i32, i32 }
%exception_state = type { %coroutine, %exception_value, %exception_value, [1 x ptr] }

@coroutine_always_one = linkonce dso_local global i1 true

@output_region_frame = dso_local thread_local(localexec) global ptr null, align 8
@current_coroutine = dso_local hidden thread_local(localexec) global %coroutine_handle zeroinitializer
@exception_coroutine_state = dso_local hidden thread_local(localexec) global %exception_state zeroinitializer
@exception_handler = dso_local hidden thread_local(localexec) global ptr null

declare noalias ptr @Allocate(ptr nocapture nofree, i64) memory(none, argmem: readwrite, inaccessiblemem: readwrite) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
declare ptr @RegionOf(ptr) speculatable willreturn mustprogress memory(none, argmem: read, inaccessiblemem: none)
declare ptr @llvm.addressofreturnaddress() speculatable mustprogress nocallback nofree nosync nounwind willreturn memory(none)
declare void @llvm.eh.unwind.init()
declare ptr @llvm.stacksave() speculatable mustprogress nocallback nofree nosync nounwind willreturn memory(none)
declare void @llvm.stackrestore(ptr)
declare ptr @llvm.localaddress() speculatable mustprogress nocallback nofree nosync nounwind willreturn memory(none)
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1) memory(none, argmem: readwrite)
declare void @llvm.eh.sjlj.longjmp(ptr) noreturn nounwind memory(read, inaccessiblemem: readwrite)
declare ptr @llvm.threadlocal.address(ptr) speculatable nounwind willreturn memory(none)
declare void @llvm.assume(i1)
declare i1 @llvm.is.constant.i1(i1)

define hidden i1 @coroutine_returns_one() noinline {
  %retval = load i1, ptr @coroutine_always_one, align 1, !tbaa !7
  ret i1 %retval
}

; Stupid inliner won't inline a call in a block terminated by unreachable
; So we trick it and pretend that it might be reachable
; This enables inlining of *other* calls leading up to @coroutine_jump
define hidden void @coroutine_jump(ptr %buf) alwaysinline {
  %true = call i1 @coroutine_returns_one(), !tbaa !7
  br i1 %true, label %do_jmp, label %exit
do_jmp:
  call void @coroutine_jump_nomerge(ptr %buf)
  unreachable
exit:
  ret void
}

; Avoid tail-merging longjmp-terminated blocks for better branch prediction
define hidden void @coroutine_jump_nomerge(ptr %buf) alwaysinline {
  %buf_reg = call ptr asm "", "=r,0"(ptr nocapture nofree %buf) nomerge memory(none)
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg) noreturn nounwind memory(argmem: read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}

define hidden i32 @spill_personality(...) {
  ret i32 1
}

define internal i1 @save_ip(ptr %buf) alwaysinline personality ptr @spill_personality {
  %flag = alloca i1
  %local_ip_slot = alloca ptr
  %buf_ip_slot = getelementptr ptr, ptr %buf, i64 1

  ; spill all live registers before saving instruction ptr (program counter)
  invoke void @save_ip_inner(ptr %flag, ptr %local_ip_slot) memory(none, argmem: write) willreturn
      to label %after_save unwind label %dispatch

dispatch:
  %pad = cleanuppad within none []
  call void asm "", "r,r"(ptr %flag, ptr %local_ip_slot) memory(none) [ "funclet"(token %pad) ]
  ; this continuation branch is critical to force the spill of live registers
  br label %after_save

after_save:
  %ip = load ptr, ptr %local_ip_slot
  store volatile ptr %ip, ptr %buf_ip_slot, !tbaa !4
  %flag_val = load i1, ptr %flag
  store volatile i1 false, ptr %flag
  ret i1 %flag_val
}

define hidden void @save_ip_inner(ptr %flag, ptr %slot) noinline memory(none, argmem: write) willreturn {
  ; don't infer nounwind on this function!
  call void asm unwind "", ""() memory(none)
  %raddr = call ptr @llvm.addressofreturnaddress()
  %ip = load ptr, ptr %raddr
  store i1 true, ptr %flag
  store ptr %ip, ptr %slot
  ret void
}



define internal ptr @fn_slot(ptr %state) alwaysinline {
  %slot = getelementptr %coroutine, ptr %state, i32 0, i32 0
  ret ptr %slot
}

define internal ptr @tramp_slot(ptr %state) alwaysinline {
  %slot = getelementptr %coroutine, ptr %state, i32 0, i32 1
  ret ptr %slot
}

define internal ptr @started_slot(ptr %state) alwaysinline {
  %slot = getelementptr %coroutine, ptr %state, i32 0, i32 2
  ret ptr %slot
}

define internal ptr @done_slot(ptr %state) alwaysinline {
  %slot = getelementptr %coroutine, ptr %state, i32 0, i32 3
  ret ptr %slot
}

define internal ptr @tramp_of(ptr %state) alwaysinline {
  %slot = call ptr @tramp_slot(ptr %state)
  %tramp = load ptr, ptr %slot, !invariant.load !0
  ret ptr %tramp
}

define internal ptr @caller_buf(ptr %active) alwaysinline {
  %buf = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 0
  ret ptr %buf
}

define internal ptr @callee_buf(ptr %active) alwaysinline {
  %buf = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 1
  ret ptr %buf
}

define internal ptr @copy_slot(ptr %active) alwaysinline {
  %copy = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 2
  ret ptr %copy
}

define internal ptr @top_slot(ptr %active) alwaysinline {
  %slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 3
  ret ptr %slot
}

define internal ptr @displaced_copy_slot(ptr %active) alwaysinline {
  %slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 4
  ret ptr %slot
}

define internal ptr @displaced_bottom_slot(ptr %active) alwaysinline {
  %slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 5
  ret ptr %slot
}

define internal ptr @same_sp_sink_slot(ptr %active) alwaysinline {
  %slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 8
  ret ptr %slot
}

define internal ptr @home_slot(ptr %active) alwaysinline {
  %slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 6
  ret ptr %slot
}

define internal ptr @region_of(ptr %active) alwaysinline {
  %slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 1
  %region = load ptr, ptr %slot, !tbaa !11
  ret ptr %region
}

define internal i64 @section_size(ptr %top_sp, ptr %bottom_sp) alwaysinline {
  %top_i = ptrtoint ptr %top_sp to i64
  %bottom_i = ptrtoint ptr %bottom_sp to i64
  %size = sub i64 %top_i, %bottom_i
  ret i64 %size
}

define internal ptr @load_context_sp(ptr %buf) alwaysinline {
  %slot = getelementptr [3 x ptr], ptr %buf, i32 0, i32 2
  %sp = load ptr, ptr %slot, !tbaa !4
  ret ptr %sp
}

define internal void @save_context(ptr %buf, ptr %sp, ptr %fp) alwaysinline {
  %slot_0 = getelementptr [3 x ptr], ptr %buf, i32 0, i32 0
  %slot_2 = getelementptr [3 x ptr], ptr %buf, i32 0, i32 2
  store ptr %fp, ptr %slot_0, !tbaa !4
  store ptr %sp, ptr %slot_2, !tbaa !4
  ret void
}

define void @coroutine_init(ptr nocapture nofree %state, ptr nocapture nofree %active, ptr %region, ptr %fn, ptr %tramp, ptr %output_frame) alwaysinline {
  store %coroutine zeroinitializer, ptr %state
  store %coroutine_active zeroinitializer, ptr %active, !tbaa !4
  %fn_ptr = call ptr @fn_slot(ptr %state)
  %tramp_ptr = call ptr @tramp_slot(ptr %state)
  %region_ptr = getelementptr %coroutine_active, ptr %active, i32 0, i32 1
  %output_frame_ptr = getelementptr %coroutine, ptr %state, i32 0, i32 4
  store ptr %fn, ptr %fn_ptr
  store ptr %tramp, ptr %tramp_ptr
  store ptr %region, ptr %region_ptr, !tbaa !11
  store ptr %output_frame, ptr %output_frame_ptr, !tbaa !13
  ret void
}





define internal void @enter_coroutine(ptr %state, ptr %active_record, ptr %current) alwaysinline {
  %state_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 0
  %active_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  %frame_tls = call ptr @llvm.threadlocal.address(ptr @output_region_frame) memory(none)
  %frame_slot = getelementptr %coroutine, ptr %state, i32 0, i32 4
  %frame = load ptr, ptr %frame_slot, !tbaa !13
  store ptr %frame, ptr %frame_tls, align 8
  store ptr %active_record, ptr %active_slot, !tbaa !4
  store ptr %state, ptr %state_slot, !tbaa !4
  ret void
}

define hidden void @complete_coroutine() alwaysinline {
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %state_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 0
  %active_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  %state = load ptr, ptr %state_slot, !tbaa !4
  %active_record = load ptr, ptr %active_slot, !tbaa !4
  %done = call ptr @done_slot(ptr %state)
  store i8 1, ptr %done, !tbaa !5
  call void @suspend_coroutine(ptr %state)
  %caller = call ptr @caller_buf(ptr %active_record)
  call void @coroutine_jump(ptr %caller)
  store i8 0, ptr %done, !tbaa !5
  ret void
}

define internal void @suspend_coroutine(ptr %state) alwaysinline {
  %frame_tls = call ptr @llvm.threadlocal.address(ptr @output_region_frame) memory(none)
  %frame = load ptr, ptr %frame_tls, align 8
  %frame_slot = getelementptr %coroutine, ptr %state, i32 0, i32 4
  store ptr %frame, ptr %frame_slot, !tbaa !13
  ret void
}

define hidden ptr @require_buf(ptr %copy, ptr %region, i64 %size) noinline memory(none, argmem: readwrite) {
entry:
  %nonzero_size = icmp ne i64 %size, 0
  %buf_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 0
  %buf = load ptr, ptr %buf_slot, !tbaa !4
  %capacity_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 2
  %capacity = load i64, ptr %capacity_slot, !tbaa !4
  %missing = icmp eq ptr %buf, null
  %not_enough = icmp ult i64 %capacity, %size
  %would_need_alloc = or i1 %missing, %not_enough
  %need_alloc = and i1 %would_need_alloc, %nonzero_size
  br i1 %need_alloc, label %alloc, label %done

alloc:
  %new_buf = call noalias ptr @Allocate(ptr %region, i64 %size)
  store ptr %new_buf, ptr %buf_slot, !tbaa !4
  store i64 %size, ptr %capacity_slot, !tbaa !4
  br label %done

done:
  %result = phi ptr [ %new_buf, %alloc ], [ %buf, %entry ]
  ret ptr %result
}

define internal void @save_copy(ptr %copy, ptr %region, ptr %top_sp, ptr %bottom_sp) alwaysinline {
  %size = call i64 @section_size(ptr %top_sp, ptr %bottom_sp)
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  store i64 %size, ptr %size_slot, !tbaa !4

  %buf = call ptr @require_buf(ptr %copy, ptr %region, i64 %size) memory(none, argmem: readwrite), !tbaa !4
  call void @llvm.memcpy.p0.p0.i64(ptr %buf, ptr %bottom_sp, i64 %size, i1 false) memory(none, argmem: readwrite)
  ret void
}

define internal void @save_frame_copy(ptr %copy, ptr %bottom_sp, i64 %size) alwaysinline {
  %buf_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 0
  %buf = load ptr, ptr %buf_slot, !tbaa !4
  call void @llvm.memcpy.p0.p0.i64(ptr %buf, ptr %bottom_sp, i64 %size, i1 false) memory(none, argmem: readwrite)
  ret void
}

define hidden i64 @save_same_sp_frame(ptr %active, ptr %copy, ptr %frame_top, ptr %sp) noinline nounwind willreturn memory(none) {
  %frame_size = call i64 @section_size(ptr %frame_top, ptr %sp)
  %region = call ptr @region_of(ptr %active)
  call void @save_copy(ptr %copy, ptr %region, ptr %frame_top, ptr %sp) memory(none, argmem: readwrite)
  %top_slot = call ptr @top_slot(ptr %active)
  store ptr %frame_top, ptr %top_slot, !tbaa !4
  ret i64 %frame_size
}

define hidden void @commit_stack(ptr nocapture %bottom) noinline nounwind memory(inaccessiblemem: readwrite) {
  %top = call ptr @llvm.stacksave()
  %needed = icmp ult ptr %bottom, %top
  br i1 %needed, label %probe, label %exit
probe:
  ; Let the backend probe a normal stack allocation, preserving native guard-page handling.
  %size = call i64 @section_size(ptr %top, ptr %bottom)
  %space = alloca i8, i64 %size, align 16
  %touch = load volatile i8, ptr %space
  call void @llvm.stackrestore(ptr %top)
  br label %exit
exit:
  ret void
}

define internal void @displace_range(ptr %active, ptr %range_bottom, i64 %range_size, ptr %caller_sp) alwaysinline {
entry:
  %range_top = getelementptr i8, ptr %range_bottom, i64 %range_size
  %zero_size = icmp eq i64 %range_size, 0
  %no_overlap = icmp uge ptr %caller_sp, %range_top
  %skip = or i1 %zero_size, %no_overlap
  br i1 %skip, label %exit, label %slow

slow:
  call void @displace_range_inner(ptr %active, ptr %range_bottom, i64 %range_size, ptr %caller_sp) memory(none, argmem: readwrite) willreturn
  br label %exit

exit:
  ret void
}

define hidden void @displace_range_inner(ptr %active, ptr %range_bottom, i64 %range_size, ptr %caller_sp) willreturn memory(none, argmem: readwrite) noinline {
entry:
  %range_top = getelementptr i8, ptr %range_bottom, i64 %range_size
  ; Coroutine calls can grow below the stored snapshot. Preserve all live
  ; resumer frames in that direction, not just the initially overwritten bytes.
  %displaced_copy = call ptr @displaced_copy_slot(ptr %active)
  %region = call ptr @region_of(ptr %active)
  %caller = call ptr @caller_buf(ptr %active)
  %ip_slot = getelementptr ptr, ptr %caller, i64 1
  %sp_slot = getelementptr ptr, ptr %caller, i64 2
  %ip = load ptr, ptr %ip_slot, !tbaa !4
  ; Enter recovery with a Win64 callee-entry SP. Its ret uses this saved
  ; continuation after restoring the image, before caller spills are read.
  %bottom = getelementptr i8, ptr %caller_sp, i64 -8
  %bottom_slot = call ptr @displaced_bottom_slot(ptr %active)
  store ptr %bottom, ptr %bottom_slot, !tbaa !4
  store ptr @recover_caller, ptr %ip_slot, !tbaa !4
  store ptr %bottom, ptr %sp_slot, !tbaa !4
  call void @save_copy(ptr %displaced_copy, ptr %region, ptr %range_top, ptr %bottom)
  %image = load ptr, ptr %displaced_copy, !tbaa !4
  store ptr %ip, ptr %image
  ret void
}

; Entered through the caller context, never called from its unrestored frame.
define hidden void @recover_caller() noinline nounwind {
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %active_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  %active = load ptr, ptr %active_slot, !tbaa !4
  %bottom_slot = call ptr @displaced_bottom_slot(ptr %active)
  %bottom = load ptr, ptr %bottom_slot, !tbaa !4
  %displaced_copy = call ptr @displaced_copy_slot(ptr %active)
  %displaced_buf_slot = getelementptr %stack_copy, ptr %displaced_copy, i32 0, i32 0
  %displaced_buf = load ptr, ptr %displaced_buf_slot, !tbaa !4
  %size_slot = getelementptr %stack_copy, ptr %displaced_copy, i32 0, i32 1
  %restore_size = load i64, ptr %size_slot, !tbaa !4
  %top = getelementptr i8, ptr %bottom, i64 %restore_size
  %state = load ptr, ptr %current, !tbaa !4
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

define hidden void @jump_after_copy(ptr %buf) noinline {
  ; A nominal return keeps LLVM from replacing the musttail caller's ret
  ; with unreachable. The actual transfer remains in coroutine_jump.
  call void @coroutine_jump(ptr %buf)
  ret void
}

define hidden void @restore_coroutine(ptr %active) noinline memory(read, argmem: readwrite, inaccessiblemem: readwrite) {
  %buf = call ptr @callee_buf(ptr %active)
  %copy = call ptr @copy_slot(ptr %active)
  %source = load ptr, ptr %copy, !tbaa !4
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %snapshot_top = call ptr @top_slot(ptr %active)
  %top = load ptr, ptr %snapshot_top, !tbaa !4
  %negative_size = sub i64 0, %size
  %dest = getelementptr i8, ptr %top, i64 %negative_size
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %state = load ptr, ptr %current, !tbaa !4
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

define internal void @copy_record(ptr %record, ptr %end, ptr %bottom, ptr %top, ptr %backup, i1 %save) alwaysinline {
  %after_bottom = icmp ugt ptr %record, %bottom
  %lo = select i1 %after_bottom, ptr %record, ptr %bottom
  %before_top = icmp ult ptr %end, %top
  %hi = select i1 %before_top, ptr %end, ptr %top
  %overlaps = icmp ult ptr %lo, %hi
  %has_backup = icmp ne ptr %backup, null
  %copy_needed = and i1 %overlaps, %has_backup
  br i1 %copy_needed, label %copy, label %exit

copy:
  %offset = call i64 @section_size(ptr %lo, ptr %bottom)
  %image = getelementptr i8, ptr %backup, i64 %offset
  %source = select i1 %save, ptr %lo, ptr %image
  %dest = select i1 %save, ptr %image, ptr %lo
  %size = call i64 @section_size(ptr %hi, ptr %lo)
  call void @llvm.memcpy.p0.p0.i64(ptr %dest, ptr %source, i64 %size, i1 false) memory(none, argmem: readwrite)
  br label %exit

exit:
  ret void
}

define internal void @prepare_resume(ptr %active, i1 %shared) alwaysinline {
entry:
  %copy = call ptr @copy_slot(ptr %active)
  %size_slot = getelementptr %stack_copy, ptr %copy, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %slot = call ptr @top_slot(ptr %active)
  %top_sp = load ptr, ptr %slot, !tbaa !4
  %negative_size = sub i64 0, %size
  %bottom = getelementptr i8, ptr %top_sp, i64 %negative_size
  %caller_buf = call ptr @caller_buf(ptr %active)
  %caller_sp = call ptr @load_context_sp(ptr %caller_buf)
  %same_sp = icmp eq ptr %caller_sp, %bottom
  %same_active_frame = and i1 %shared, %same_sp
  %zero_size = icmp eq i64 %size, 0
  br i1 %zero_size, label %exit, label %have_copy

have_copy:
  br i1 %same_active_frame, label %exit, label %do_copy

do_copy:
  %current_sp = call ptr @llvm.stacksave() memory(none)
  %current_below_bottom = icmp ult ptr %current_sp, %bottom
  %scratch_base = select i1 %current_below_bottom, ptr %current_sp, ptr %bottom
  %copy_sp = getelementptr i8, ptr %scratch_base, i64 -32
  call void @commit_stack(ptr %copy_sp)
  call void @displace_range(ptr %active, ptr %bottom, i64 %size, ptr %current_sp)

  call void @llvm.stackrestore(ptr %copy_sp)
  call void @restore_coroutine(ptr %active) memory(read, argmem: readwrite, inaccessiblemem: readwrite)
  unreachable

exit:
  ret void
}

define i1 @coroutine_call(ptr nocapture nofree %state, ptr nocapture nofree %active_record, i1 %started) alwaysinline {
entry:
  %caller_buf = call ptr @caller_buf(ptr %active_record)
  %sp = call ptr @llvm.stacksave() memory(none)
  %fp = call ptr @llvm.localaddress() memory(none)
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %parent_state_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 0
  %parent_active_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  %parent_state = load ptr, ptr %parent_state_slot, !tbaa !4
  %parent_active = load ptr, ptr %parent_active_slot, !tbaa !4
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %parent_active, ptr %active_record) ]
  %frame_tls = call ptr @llvm.threadlocal.address(ptr @output_region_frame) memory(none)
  %parent_frame = load ptr, ptr %frame_tls
  %home_ptr = call ptr @home_slot(ptr %active_record)
  %old_home = load ptr, ptr %home_ptr, !tbaa !4
  %home = select i1 %started, ptr %old_home, ptr %sp
  store ptr %home, ptr %home_ptr, !tbaa !4
  %callee = call ptr @callee_buf(ptr %active_record)
  %callee_sp = call ptr @load_context_sp(ptr %callee)
  %is_shared = icmp eq ptr %callee_sp, %sp
  %saved_copy = call ptr @copy_slot(ptr %active_record)
  %saved_size_slot = getelementptr %stack_copy, ptr %saved_copy, i32 0, i32 1
  %saved_size = load i64, ptr %saved_size_slot, !tbaa !4
  %empty_copy = icmp eq i64 %saved_size, 0
  %no_call = xor i1 %started, true
  %no_frame_copy = or i1 %is_shared, %empty_copy
  %no_copy = or i1 %no_frame_copy, %no_call
  ; Address equality alone cannot identify an old frame after its stack space
  ; has been reused. Only a compile-time proof may omit shared-frame restoration.
  %known_shared = call i1 @llvm.is.constant.i1(i1 %no_copy)
  %shared = and i1 %known_shared, %no_copy
  %do_call = call i1 @save_ip(ptr %caller_buf)
  call void @save_context(ptr %caller_buf, ptr %sp, ptr %fp), !tbaa !4
  %started_slot_in = call ptr @started_slot(ptr %state)
  store i8 1, ptr %started_slot_in
  br i1 %do_call, label %dispatch, label %exit

dispatch:
  br i1 %started, label %resume, label %start

start:
  call void @enter_coroutine(ptr %state, ptr %active_record, ptr %current)
  %tramp = call ptr @tramp_of(ptr %state)
  call void %tramp(ptr nocapture nofree %state)
  ; The body may return after this frame has expired. Fold this proof before
  ; codegen: an unproven case must not even reload the old handle to check it.
  %completion_sp = call ptr @llvm.stacksave() memory(none)
  %last_callee = call ptr @callee_buf(ptr %active_record)
  %last_sp = call ptr @load_context_sp(ptr %last_callee)
  %same_frame = icmp eq ptr %last_sp, %completion_sp
  %no_yield = icmp eq ptr %last_sp, null
  %frame_saved = or i1 %same_frame, %no_yield
  %known_frame = call i1 @llvm.is.constant.i1(i1 %frame_saved)
  %inline_completion = and i1 %known_frame, %frame_saved
  br i1 %inline_completion, label %finish_inline, label %finish_fresh

finish_inline:
  call void @complete_coroutine()
  br label %finish

finish_fresh:
  ; Recompute TLS in a fresh frame, without a TLS-base spill across the body.
  call void @complete_coroutine() noinline
  br label %finish

finish:
  br label %exit

resume:
  %done_slot = call ptr @done_slot(ptr %state)
  %done_byte = load i8, ptr %done_slot
  %done = icmp ne i8 %done_byte, 0
  br i1 %done, label %exit, label %resume_go

resume_go:
  ; Check before restoring any stack bytes that this call could overwrite.
  %resume_jump = call i1 @coroutine_returns_one(), !tbaa !7
  br i1 %resume_jump, label %restore_resume, label %exit

restore_resume:
  call void @enter_coroutine(ptr %state, ptr %active_record, ptr %current)
  call void @prepare_resume(ptr %active_record, i1 %shared), !tbaa !4
  %buf = call ptr @callee_buf(ptr %active_record)
  call void asm sideeffect "", "r,~{memory}"(ptr %state) memory(read), !tbaa !5
  call void @coroutine_jump_nomerge(ptr %buf)
  unreachable

exit:
  store ptr %parent_state, ptr %parent_state_slot, !tbaa !4
  store ptr %parent_active, ptr %parent_active_slot, !tbaa !4
  store ptr %parent_frame, ptr %frame_tls
  %returned_callee = call ptr @callee_buf(ptr %active_record)
  %returned_sp = call ptr @load_context_sp(ptr %returned_callee)
  %local_sp = icmp eq ptr %returned_sp, %sp
  %never_yielded = icmp eq ptr %returned_sp, null
  %local = or i1 %local_sp, %never_yielded
  %known_local = call i1 @llvm.is.constant.i1(i1 %local)
  %same_home = icmp eq ptr %home, %sp
  %local_home = and i1 %same_home, %local
  %safe_local = and i1 %known_local, %local_home
  br i1 %safe_local, label %return, label %preserve

preserve:
  ; Also preserve registers owned by a parent that this resumer does not use.
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  br label %return

return:
  call void asm sideeffect "", "r,~{memory}"(ptr %state) memory(readwrite), !tbaa !5
  %started_slot_out = call ptr @started_slot(ptr %state)
  store i8 1, ptr %started_slot_out
  ret i1 true
}

define hidden void @coroutine_yield_slow(ptr %sp, ptr %active, ptr %callee_copy, ptr %home_sp) nounwind willreturn memory(none, argmem: readwrite) noinline {
entry:
  %size_slot = getelementptr %stack_copy, ptr %callee_copy, i32 0, i32 1
  %old_size = load i64, ptr %size_slot, !tbaa !4
  %top_slot = call ptr @top_slot(ptr %active)
  %old_top = load ptr, ptr %top_slot, !tbaa !4
  %first_save = icmp eq ptr %old_top, null
  %top = select i1 %first_save, ptr %home_sp, ptr %old_top
  %size = call i64 @section_size(ptr %top, ptr %sp)
  %same_size = icmp eq i64 %old_size, %size
  %same_top = icmp eq ptr %old_top, %top
  %same_section = and i1 %same_size, %same_top
  br i1 %same_section, label %reuse, label %resize

reuse:
  call void @save_frame_copy(ptr %callee_copy, ptr %sp, i64 %size)
  br label %exit

resize:
  %region = call ptr @region_of(ptr %active)
  call void @save_copy(ptr %callee_copy, ptr %region, ptr %top, ptr %sp)
  store ptr %top, ptr %top_slot, !tbaa !4
  br label %exit

exit:
  ret void
}

define void @coroutine_yield() alwaysinline {
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %state = load ptr, ptr %current, !tbaa !4
  %active = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  %active_record = load ptr, ptr %active, !tbaa !4
  %sp = call ptr @llvm.stacksave() memory(none)
  %frame_top = call ptr @llvm.addressofreturnaddress() memory(none)
  %frame_top_above_sp = icmp ugt ptr %frame_top, %sp
  call void @llvm.assume(i1 %frame_top_above_sp)
  %fp = call ptr @llvm.localaddress() memory(none)
  %callee_buf = call ptr @callee_buf(ptr %active_record)
  %do_yield = call i1 @save_ip(ptr %callee_buf) memory(none, argmem: write) willreturn, !tbaa !4
  br i1 %do_yield, label %yield, label %resume

yield:
  call void @save_context(ptr %callee_buf, ptr %sp, ptr %fp), !tbaa !4
  %caller_buf = call ptr @caller_buf(ptr %active_record)
  %callee_copy = call ptr @copy_slot(ptr %active_record)
  %home_ptr = call ptr @home_slot(ptr %active_record)
  %home_sp = load ptr, ptr %home_ptr, !tbaa !4
  %same_sp = icmp eq ptr %home_sp, %sp
  br i1 %same_sp, label %same, label %slow

same:
  %same_sp_token = call i64 @save_same_sp_frame(ptr %active_record, ptr %callee_copy, ptr %frame_top, ptr %sp) nounwind memory(none) willreturn, !tbaa !4
  %same_sink = call ptr @same_sp_sink_slot(ptr %active_record)
  br label %leave_coro

slow:
  ; Preserve nonvolatile registers that are live only in an ordinary caller.
  call void @llvm.eh.unwind.init() nounwind nofree nosync nocallback willreturn memory(inaccessiblemem: readwrite)
  call void @coroutine_yield_slow(ptr %sp, ptr %active_record, ptr %callee_copy, ptr %home_sp) nounwind willreturn memory(none, argmem: readwrite), !tbaa !4
  br label %leave_coro

leave_coro:
  %same_token_out = phi i64 [ %same_sp_token, %same ], [ 0, %slow ]
  %same_sink_out = phi ptr [ %same_sink, %same ], [ null, %slow ]
  call void @suspend_coroutine(ptr %state)
  br i1 %same_sp, label %store_token, label %jump

store_token:
  store i64 %same_token_out, ptr %same_sink_out, !tbaa !9
  br label %jump

jump:
  call void asm sideeffect "", "r,~{memory}"(ptr %state) memory(read), !tbaa !5
  call void @coroutine_jump_nomerge(ptr %caller_buf)
  unreachable

resume:
  call void asm sideeffect "", "r,~{memory}"(ptr %state) memory(readwrite), !tbaa !5
  ret void
}

define ptr @get_current_coroutine() alwaysinline nounwind {
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %state_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 0
  %state = load ptr, ptr %state_slot, !tbaa !4
  ret ptr %state
}

define ptr @SetOutputRegionFrame(ptr %frame) alwaysinline mustprogress nofree nosync nounwind willreturn memory(readwrite) {
  %slot = call ptr @llvm.threadlocal.address(ptr @output_region_frame) memory(none)
  %previous = load ptr, ptr %slot, align 8
  store ptr %frame, ptr %slot, align 8
  ret ptr %previous
}

define void @RestoreOutputRegionFrame(ptr %previous) alwaysinline mustprogress nofree nosync nounwind willreturn memory(write) {
  %slot = call ptr @llvm.threadlocal.address(ptr @output_region_frame) memory(none)
  store ptr %previous, ptr %slot, align 8
  ret void
}

define ptr @OutputRegionSlot(i32 %index) alwaysinline mustprogress nofree nosync nounwind willreturn memory(read) {
  %frame_slot = call ptr @llvm.threadlocal.address(ptr @output_region_frame) memory(none)
  %frame = load ptr, ptr %frame_slot, align 8
  %slot = getelementptr inbounds ptr, ptr %frame, i32 %index
  ret ptr %slot
}

define void @coroutine_set_exception_handler(ptr %handler) nounwind {
  %handler_slot = call ptr @llvm.threadlocal.address(ptr @exception_handler) memory(none)
  store ptr %handler, ptr %handler_slot, !tbaa !4
  %state = call ptr @llvm.threadlocal.address(ptr @exception_coroutine_state) memory(none)
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %state_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 0
  %active_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  store ptr %state, ptr %state_slot, !tbaa !4
  store ptr null, ptr %active_slot, !tbaa !4
  ret void
}

define void @coroutine_yield_cold() cold noinline {
entry:
  %current = call ptr @llvm.threadlocal.address(ptr @current_coroutine) memory(none)
  %active_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 1
  %active = load ptr, ptr %active_slot, !tbaa !4
  %is_exception_root = icmp eq ptr %active, null
  br i1 %is_exception_root, label %uncaught, label %yield

yield:
  call void @coroutine_yield()
  ret void

uncaught:
  %state_slot = getelementptr %coroutine_handle, ptr %current, i32 0, i32 0
  %state = load ptr, ptr %state_slot, !tbaa !4
  %exchange_slot = getelementptr %exception_state, ptr %state, i32 0, i32 1
  %result_slot = getelementptr %exception_state, ptr %state, i32 0, i32 2
  %exception = load %exception_value, ptr %exchange_slot
  store %exception_value %exception, ptr %result_slot
  %region = call ptr @RegionOf(ptr %result_slot)
  %region_slot = getelementptr %exception_state, ptr %state, i32 0, i32 3, i32 0
  store ptr %region, ptr %region_slot
  %handler_slot = call ptr @llvm.threadlocal.address(ptr @exception_handler) memory(none)
  %handler = load ptr, ptr %handler_slot, !tbaa !4
  call void asm sideeffect "", "r,~{memory}"(ptr %state) memory(read), !tbaa !5
  call void @coroutine_jump_nomerge(ptr %handler)
  unreachable
}

!0 = !{}
!1 = !{!"coroutine memory"}
!2 = !{!"private", !1}
!3 = !{!"program", !1}
!4 = !{!2, !2, i64 0}
!5 = !{!3, !3, i64 0}
!6 = !{!"transfer control", !2}
!7 = !{!6, !6, i64 0}
!8 = !{!"same-SP token", !2}
!9 = !{!8, !8, i64 0}
!10 = !{!"region handle", !2}
!11 = !{!10, !10, i64 0}
!12 = !{!"coroutine state", !1}
!13 = !{!12, !12, i64 0}
