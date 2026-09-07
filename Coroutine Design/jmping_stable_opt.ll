; Historical optimized probe, corresponding to jmping_stable.ll, not production.
; Partial-copy and dead-resume-pruning results here do not describe the current runtime.
; ModuleID = 'Coroutine Design/jmping_stable.ll'
source_filename = "Coroutine Design\\jmping_stable.ll"
target datalayout = "e-m:w-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128"
target triple = "x86_64-pc-windows-msvc"

%coroutine_handle = type { ptr, ptr }

@print_i32_fmt = private unnamed_addr constant [4 x i8] c"%d\0A\00"
@always_one = linkonce dso_local local_unnamed_addr global i1 true
@current_coroutine = internal thread_local(localexec) unnamed_addr global %coroutine_handle zeroinitializer
@sink = internal thread_local(localexec) unnamed_addr global i64 0
@resume_seed = internal thread_local(localexec) global ptr null
@llvm.used = appending global [1 x ptr] [ptr @resume_seed], section "llvm.metadata"

; Function Attrs: nofree nounwind
declare noundef i32 @printf(ptr nocapture noundef readonly, ...) local_unnamed_addr #0

; Function Attrs: nofree nounwind
declare noundef i32 @fflush(ptr nocapture noundef) local_unnamed_addr #0

; Function Attrs: mustprogress nofree nounwind willreturn allockind("alloc,uninitialized") allocsize(0) memory(inaccessiblemem: readwrite)
declare noalias noundef ptr @malloc(i64 noundef) local_unnamed_addr #1

; Function Attrs: mustprogress nounwind willreturn allockind("free") memory(argmem: readwrite, inaccessiblemem: readwrite)
declare void @free(ptr allocptr nocapture noundef) local_unnamed_addr #2

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn memory(none)
declare ptr @llvm.localaddress() #3

; Function Attrs: mustprogress nocallback nofree nounwind willreturn memory(argmem: readwrite)
declare void @llvm.memcpy.p0.p0.i64(ptr noalias nocapture writeonly, ptr noalias nocapture readonly, i64, i1 immarg) #4

; Function Attrs: noreturn nounwind
declare void @llvm.eh.sjlj.longjmp(ptr) #5

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: write)
declare void @llvm.assume(i1 noundef) #6

; Function Attrs: mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: none, inaccessiblemem: none)
define i64 @observe_sink() local_unnamed_addr #7 {
  %value = load i64, ptr @sink, align 8, !tbaa !0
  ret i64 %value
}

; Function Attrs: mustprogress nofree noinline norecurse nosync nounwind willreturn memory(read, argmem: none, inaccessiblemem: none)
define internal fastcc i1 @returns_one() unnamed_addr #8 {
  %retval = load i1, ptr @always_one, align 1, !tbaa !3
  ret i1 %retval
}

; Function Attrs: alwaysinline mustprogress nofree norecurse nosync nounwind willreturn memory(none)
define internal ptr @token_identity(ptr readnone returned %token) #9 {
  ret ptr %token
}

define internal i32 @spill_personality(...) {
  ret i32 1
}

; Function Attrs: mustprogress noinline willreturn memory(argmem: write)
define internal fastcc void @save_ip_inner(ptr nocapture nonnull writeonly %flag, ptr nocapture nonnull writeonly %slot) unnamed_addr #10 {
  tail call void asm unwind "", ""() #22
  %raddr = tail call ptr @llvm.addressofreturnaddress.p0()
  %ip = load ptr, ptr %raddr, align 8
  store i1 true, ptr %flag, align 1
  store ptr %ip, ptr %slot, align 8
  ret void
}

; Function Attrs: alwaysinline mustprogress nofree nounwind willreturn memory(readwrite, argmem: none)
define %coroutine_handle @new_i32_coroutine(i32 %n) local_unnamed_addr #11 {
  %state = tail call noalias dereferenceable_or_null(32) ptr @malloc(i64 noundef 32) #1
  %calloc = tail call dereferenceable_or_null(192) ptr @calloc(i64 1, i64 192)
  %1 = getelementptr inbounds i8, ptr %state, i64 16
  store i64 0, ptr %1, align 8
  %active.repack1.repack13.i = getelementptr inbounds i8, ptr %calloc, i64 168
  %active.repack1.repack14.i = getelementptr inbounds i8, ptr %calloc, i64 176
  %slot.i.i = getelementptr i8, ptr %state, i64 8
  %seed_addr.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @resume_seed) #22
  %seed.i = load ptr, ptr %seed_addr.i, align 8, !tbaa !3
  store ptr @passthru_fn, ptr %state, align 8
  store ptr @i32_i32_tramp, ptr %slot.i.i, align 8
  store ptr @token_identity, ptr %active.repack1.repack13.i, align 8, !tbaa !3
  store ptr %seed.i, ptr %active.repack1.repack14.i, align 8, !tbaa !3
  %args = getelementptr i8, ptr %state, i64 24
  store i32 %n, ptr %args, align 4
  %handle_state = insertvalue %coroutine_handle poison, ptr %state, 0
  %handle = insertvalue %coroutine_handle %handle_state, ptr %calloc, 1
  ret %coroutine_handle %handle
}

; Function Attrs: alwaysinline mustprogress nounwind willreturn
define void @destroy_i32_coroutine(%coroutine_handle %handle) local_unnamed_addr #12 {
  %state = extractvalue %coroutine_handle %handle, 0
  %active = extractvalue %coroutine_handle %handle, 1
  tail call void @free(ptr allocptr nocapture noundef %active) #2
  tail call void @free(ptr allocptr nocapture noundef %state) #2
  ret void
}

; Function Attrs: mustprogress nofree noinline nounwind willreturn memory(argmem: readwrite)
define internal fastcc ptr @require_buf(ptr nocapture %copy, i64 %size) unnamed_addr #13 {
entry:
  %nonzero_size = icmp ne i64 %size, 0
  %buf = load ptr, ptr %copy, align 8, !tbaa !3
  %capacity_slot = getelementptr i8, ptr %copy, i64 16
  %capacity = load i64, ptr %capacity_slot, align 8, !tbaa !3
  %missing = icmp eq ptr %buf, null
  %not_enough = icmp ult i64 %capacity, %size
  %would_need_alloc = or i1 %missing, %not_enough
  %need_alloc = and i1 %nonzero_size, %would_need_alloc
  br i1 %need_alloc, label %alloc, label %done

alloc:                                            ; preds = %entry
  %new_buf = tail call noalias ptr @malloc(i64 noundef %size) #1
  store ptr %new_buf, ptr %copy, align 8, !tbaa !3
  store i64 %size, ptr %capacity_slot, align 8, !tbaa !3
  br label %done

done:                                             ; preds = %alloc, %entry
  %result = phi ptr [ %new_buf, %alloc ], [ %buf, %entry ]
  ret ptr %result
}

; Function Attrs: mustprogress nofree noinline nosync nounwind willreturn memory(none)
define internal fastcc i64 @save_same_sp_frame(ptr nocapture writeonly %active, ptr nocapture %copy, ptr %frame_top, ptr %sp) unnamed_addr #14 {
  %top_i.i = ptrtoint ptr %frame_top to i64
  %bottom_i.i = ptrtoint ptr %sp to i64
  %size.i = sub i64 %top_i.i, %bottom_i.i
  %size_slot.i = getelementptr i8, ptr %copy, i64 8
  store i64 %size.i, ptr %size_slot.i, align 8, !tbaa !3
  %buf.i = tail call fastcc ptr @require_buf(ptr %copy, i64 %size.i) #23, !tbaa !3
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %buf.i, ptr align 1 %sp, i64 %size.i, i1 false) #24
  %slot.i = getelementptr i8, ptr %active, i64 88
  %slot.i1 = getelementptr i8, ptr %active, i64 96
  store ptr %frame_top, ptr %slot.i, align 8, !tbaa !3
  store i64 %size.i, ptr %slot.i1, align 8, !tbaa !3
  ret i64 %size.i
}

; Function Attrs: mustprogress nofree noinline nounwind willreturn memory(argmem: readwrite)
define internal fastcc void @displace_range_inner(ptr nocapture %active, ptr %range_bottom, i64 range(i64 1, 0) %range_size, ptr %caller_sp) unnamed_addr #13 {
entry:
  %range_top = getelementptr i8, ptr %range_bottom, i64 %range_size
  %caller_above_bottom = icmp ugt ptr %caller_sp, %range_bottom
  %overlap_bottom = select i1 %caller_above_bottom, ptr %caller_sp, ptr %range_bottom
  %top_i.i4 = ptrtoint ptr %range_top to i64
  %bottom_i.i5 = ptrtoint ptr %overlap_bottom to i64
  %size.i6 = sub i64 %top_i.i4, %bottom_i.i5
  %size_slot = getelementptr i8, ptr %active, i64 72
  %section_size = load i64, ptr %size_slot, align 8, !tbaa !3
  %slot.i = getelementptr i8, ptr %active, i64 88
  %section_top = load ptr, ptr %slot.i, align 8, !tbaa !3
  %negative_section_size = sub i64 0, %section_size
  %section_bottom = getelementptr i8, ptr %section_top, i64 %negative_section_size
  %slot.i1 = getelementptr i8, ptr %active, i64 120
  %displaced_buf = tail call fastcc ptr @require_buf(ptr %slot.i1, i64 %section_size) #24, !tbaa !3
  %bottom_i.i = ptrtoint ptr %section_bottom to i64
  %size.i = sub i64 %bottom_i.i5, %bottom_i.i
  %displaced_dest = getelementptr i8, ptr %displaced_buf, i64 %size.i
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %displaced_dest, ptr align 1 %overlap_bottom, i64 %size.i6, i1 false) #24
  %slot.i2 = getelementptr i8, ptr %active, i64 152
  %slot.i3 = getelementptr i8, ptr %active, i64 160
  %old_bottom = load ptr, ptr %slot.i2, align 8, !tbaa !3
  %old_top = load ptr, ptr %slot.i3, align 8, !tbaa !3
  %old_empty = icmp eq ptr %old_top, null
  %use_new_bottom = icmp ult ptr %overlap_bottom, %old_bottom
  %0 = select i1 %old_empty, i1 true, i1 %use_new_bottom
  %new_bottom = select i1 %0, ptr %overlap_bottom, ptr %old_bottom
  %use_new_top = icmp ugt ptr %range_top, %old_top
  %1 = select i1 %old_empty, i1 true, i1 %use_new_top
  %new_top = select i1 %1, ptr %range_top, ptr %old_top
  store ptr %new_bottom, ptr %slot.i2, align 8, !tbaa !3
  store ptr %new_top, ptr %slot.i3, align 8, !tbaa !3
  ret void
}

; Function Attrs: mustprogress nofree noinline norecurse nosync nounwind willreturn memory(argmem: readwrite)
define internal fastcc void @restore_displaced_inner(ptr nocapture %active) unnamed_addr #15 {
entry:
  %slot.i2 = getelementptr i8, ptr %active, i64 152
  %slot.i3 = getelementptr i8, ptr %active, i64 160
  %bottom = load ptr, ptr %slot.i2, align 8, !tbaa !3
  %top = load ptr, ptr %slot.i3, align 8, !tbaa !3
  %size_slot = getelementptr i8, ptr %active, i64 72
  %section_size = load i64, ptr %size_slot, align 8, !tbaa !3
  %slot.i = getelementptr i8, ptr %active, i64 88
  %section_top = load ptr, ptr %slot.i, align 8, !tbaa !3
  %negative_section_size = sub i64 0, %section_size
  %section_bottom = getelementptr i8, ptr %section_top, i64 %negative_section_size
  %slot.i1 = getelementptr i8, ptr %active, i64 120
  %displaced_buf = load ptr, ptr %slot.i1, align 8, !tbaa !3
  %top_i.i4 = ptrtoint ptr %bottom to i64
  %bottom_i.i5 = ptrtoint ptr %section_bottom to i64
  %size.i6 = sub i64 %top_i.i4, %bottom_i.i5
  %source = getelementptr i8, ptr %displaced_buf, i64 %size.i6
  %top_i.i = ptrtoint ptr %top to i64
  %size.i = sub i64 %top_i.i, %top_i.i4
  tail call void @llvm.memset.p0.i64(ptr noundef nonnull align 8 dereferenceable(16) %slot.i2, i8 0, i64 16, i1 false)
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %bottom, ptr align 1 %source, i64 %size.i, i1 false) #24
  ret void
}

; Function Attrs: mustprogress nofree noinline nosync nounwind willreturn memory(none)
define internal fastcc range(i64 0, -1) i64 @copy_rest_inner(ptr nocapture %active) unnamed_addr #14 {
entry:
  %size_slot = getelementptr i8, ptr %active, i64 72
  %size = load i64, ptr %size_slot, align 8, !tbaa !3
  %slot.i1 = getelementptr i8, ptr %active, i64 96
  %frame_size = load i64, ptr %slot.i1, align 8, !tbaa !3
  %zero_frame = icmp eq i64 %frame_size, 0
  %full_frame = icmp uge i64 %frame_size, %size
  %skip = or i1 %full_frame, %zero_frame
  br i1 %skip, label %exit, label %do_copy

do_copy:                                          ; preds = %entry
  %slot.i = getelementptr i8, ptr %active, i64 88
  %copy.i = getelementptr i8, ptr %active, i64 64
  %top_sp = load ptr, ptr %slot.i, align 8, !tbaa !3
  %saved = load ptr, ptr %copy.i, align 8, !tbaa !3
  %src = getelementptr i8, ptr %saved, i64 %frame_size
  %rest_size = sub nuw i64 %size, %frame_size
  %rest_offset = sub i64 %frame_size, %size
  %rest_bottom = getelementptr i8, ptr %top_sp, i64 %rest_offset
  %slot.i3 = getelementptr i8, ptr %active, i64 144
  %displace_sp = load ptr, ptr %slot.i3, align 8, !tbaa !3
  %no_overlap.i.not = icmp ult ptr %displace_sp, %top_sp
  br i1 %no_overlap.i.not, label %slow.i, label %displace_range.exit

slow.i:                                           ; preds = %do_copy
  tail call fastcc void @displace_range_inner(ptr nonnull %active, ptr %rest_bottom, i64 %rest_size, ptr %displace_sp) #25
  br label %displace_range.exit

displace_range.exit:                              ; preds = %do_copy, %slow.i
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %rest_bottom, ptr align 1 %src, i64 %rest_size, i1 false) #24
  %slot.i2 = getelementptr i8, ptr %active, i64 112
  store ptr %top_sp, ptr %slot.i2, align 8, !tbaa !3
  br label %exit

exit:                                             ; preds = %displace_range.exit, %entry
  %token = phi i64 [ 0, %entry ], [ %rest_size, %displace_range.exit ]
  ret i64 %token
}

; Function Attrs: mustprogress nofree noinline norecurse nosync nounwind willreturn memory(argmem: readwrite)
define internal fastcc void @memcpy_preserve(ptr nocapture writeonly %dest, ptr nocapture readonly %source, i64 %size) unnamed_addr #15 {
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %dest, ptr align 1 %source, i64 %size, i1 false) #24
  ret void
}

; Function Attrs: mustprogress nofree noinline nounwind willreturn memory(argmem: readwrite)
define internal fastcc void @coro_yield_slow(ptr %sp, ptr nocapture %active, ptr %frame_top, ptr nocapture %callee_copy, ptr %caller_sp) unnamed_addr #13 {
entry:
  %top_i.i = ptrtoint ptr %frame_top to i64
  %bottom_i.i = ptrtoint ptr %sp to i64
  %size.i = sub i64 %top_i.i, %bottom_i.i
  %slot.i2 = getelementptr i8, ptr %active, i64 104
  %slot.i3 = getelementptr i8, ptr %active, i64 112
  %copy_in_bottom = load ptr, ptr %slot.i2, align 8, !tbaa !3
  %copy_in_top = load ptr, ptr %slot.i3, align 8, !tbaa !3
  %same_bottom = icmp eq ptr %copy_in_bottom, %sp
  %same_top = icmp eq ptr %copy_in_top, %frame_top
  %same_frame = and i1 %same_bottom, %same_top
  br i1 %same_frame, label %do_frame_copy, label %do_full_copy

do_frame_copy:                                    ; preds = %entry
  %buf.i4 = load ptr, ptr %callee_copy, align 8, !tbaa !3
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %buf.i4, ptr align 1 %sp, i64 %size.i, i1 false) #24
  br label %exit

do_full_copy:                                     ; preds = %entry
  %top_i.i.i = ptrtoint ptr %caller_sp to i64
  %size.i.i = sub i64 %top_i.i.i, %bottom_i.i
  %size_slot.i = getelementptr i8, ptr %callee_copy, i64 8
  store i64 %size.i.i, ptr %size_slot.i, align 8, !tbaa !3
  %buf.i = tail call fastcc ptr @require_buf(ptr %callee_copy, i64 %size.i.i) #23, !tbaa !3
  tail call void @llvm.memcpy.p0.p0.i64(ptr align 1 %buf.i, ptr align 1 %sp, i64 %size.i.i, i1 false) #24
  %slot.i1 = getelementptr i8, ptr %active, i64 96
  %slot.i = getelementptr i8, ptr %active, i64 88
  store ptr %caller_sp, ptr %slot.i, align 8, !tbaa !3
  store i64 %size.i, ptr %slot.i1, align 8, !tbaa !3
  br label %exit

exit:                                             ; preds = %do_full_copy, %do_frame_copy
  ret void
}

define i32 @yielding_fn(i32 %n) local_unnamed_addr personality ptr @spill_personality {
  %flag.i.i.i85 = alloca i1, align 1
  %local_ip_slot.i.i.i86 = alloca ptr, align 8
  %raw_token.i.i87 = alloca i8, align 1
  %flag.i.i.i7 = alloca i1, align 1
  %local_ip_slot.i.i.i8 = alloca ptr, align 8
  %raw_token.i.i9 = alloca i8, align 1
  %flag.i.i.i = alloca i1, align 1
  %local_ip_slot.i.i.i = alloca ptr, align 8
  %raw_token.i.i = alloca i8, align 1
  %print.i5 = tail call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n) #26
  %flush.i6 = tail call i32 @fflush(ptr null) #27
  %current.i88 = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %state.i89 = load ptr, ptr %current.i88, align 8, !tbaa !3
  %exchange.i90 = getelementptr i8, ptr %state.i89, i64 28
  store i32 %n, ptr %exchange.i90, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i87)
  %active.i.i93 = getelementptr i8, ptr %current.i88, i64 8
  %active_record.i.i94 = load ptr, ptr %active.i.i93, align 8, !tbaa !3
  %sp.i.i95 = tail call ptr @llvm.stacksave.p0() #22
  %frame_top.i.i96 = tail call ptr @llvm.addressofreturnaddress.p0() #22
  %frame_top_above_sp.i.i97 = icmp ugt ptr %frame_top.i.i96, %sp.i.i95
  tail call void @llvm.assume(i1 %frame_top_above_sp.i.i97)
  %buf.i1.i.i98 = getelementptr i8, ptr %active_record.i.i94, i64 40
  %slot.i4.i.i99 = getelementptr i8, ptr %active_record.i.i94, i64 168
  %token_fn.i.i100 = load ptr, ptr %slot.i4.i.i99, align 8, !tbaa !3, !invariant.load !5
  %token.i.i101 = call nonnull ptr %token_fn.i.i100(ptr nonnull %raw_token.i.i87) #28
  %slot.i6.i.i102 = getelementptr i8, ptr %active_record.i.i94, i64 176
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i85)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i86)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i85, ptr %local_ip_slot.i.i.i86) #29
          to label %save_ip.exit.i.i105 unwind label %dispatch.i.i.i103

dispatch.i.i.i103:                                ; preds = %0
  %pad.i.i.i104 = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i85, ptr nonnull %local_ip_slot.i.i.i86) #30 [ "funclet"(token %pad.i.i.i104) ]
  br label %save_ip.exit.i.i105

save_ip.exit.i.i105:                              ; preds = %dispatch.i.i.i103, %0
  %buf_ip_slot.i.i.i106 = getelementptr i8, ptr %active_record.i.i94, i64 48
  %ip.i.i.i107 = load ptr, ptr %local_ip_slot.i.i.i86, align 8
  store volatile ptr %ip.i.i.i107, ptr %buf_ip_slot.i.i.i106, align 8, !tbaa !3
  %flag_val.i.i.i108 = load i1, ptr %flag.i.i.i85, align 1
  store volatile i1 false, ptr %flag.i.i.i85, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i85)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i86)
  br i1 %flag_val.i.i.i108, label %yield.i.i134, label %resume.i.i109

yield.i.i134:                                     ; preds = %save_ip.exit.i.i105
  %fp.i.i135 = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i101, ptr %slot.i6.i.i102, align 8, !tbaa !3
  %slot_2.i.i.i136 = getelementptr i8, ptr %active_record.i.i94, i64 56
  store ptr %fp.i.i135, ptr %buf.i1.i.i98, align 8, !tbaa !3
  store ptr %sp.i.i95, ptr %slot_2.i.i.i136, align 8, !tbaa !3
  %copy.i.i.i138 = getelementptr i8, ptr %active_record.i.i94, i64 64
  %slot.i8.i.i139 = getelementptr i8, ptr %active_record.i.i94, i64 32
  %sp.i.i.i140 = load ptr, ptr %slot.i8.i.i139, align 8, !tbaa !3
  %same_sp.i.i141 = icmp eq ptr %sp.i.i.i140, %sp.i.i95
  br i1 %same_sp.i.i141, label %same.i.i159, label %slow.i.i142

same.i.i159:                                      ; preds = %yield.i.i134
  %same_sp_token.i.i160 = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i94, ptr %copy.i.i.i138, ptr nonnull %frame_top.i.i96, ptr %sp.i.i95) #28, !tbaa !3
  %slot.i7.i.i161 = getelementptr i8, ptr %active_record.i.i94, i64 184
  br label %leave_coro.i.i143

slow.i.i142:                                      ; preds = %yield.i.i134
  call fastcc void @coro_yield_slow(ptr %sp.i.i95, ptr nonnull %active_record.i.i94, ptr nonnull %frame_top.i.i96, ptr %copy.i.i.i138, ptr %sp.i.i.i140) #25, !tbaa !3
  br label %leave_coro.i.i143

leave_coro.i.i143:                                ; preds = %slow.i.i142, %same.i.i159
  %same_token_out.i.i144 = phi i64 [ %same_sp_token.i.i160, %same.i.i159 ], [ 0, %slow.i.i142 ]
  %same_sink_out.i.i145 = phi ptr [ %slot.i7.i.i161, %same.i.i159 ], [ null, %slow.i.i142 ]
  %1 = load <2 x ptr>, ptr %active_record.i.i94, align 8, !tbaa !3
  store <2 x ptr> %1, ptr %current.i88, align 8, !tbaa !3
  %slot.i.i9.i.i151 = getelementptr i8, ptr %active_record.i.i94, i64 152
  %bottom.i.i.i152 = load ptr, ptr %slot.i.i9.i.i151, align 8, !tbaa !3
  %skip.i.i.i153 = icmp eq ptr %bottom.i.i.i152, null
  br i1 %skip.i.i.i153, label %restore_displaced.exit.i.i155, label %copy.i10.i.i154

copy.i10.i.i154:                                  ; preds = %leave_coro.i.i143
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i94) #31
  br label %restore_displaced.exit.i.i155

restore_displaced.exit.i.i155:                    ; preds = %copy.i10.i.i154, %leave_coro.i.i143
  br i1 %same_sp.i.i141, label %store_token.i.i158, label %jump.i.i156

store_token.i.i158:                               ; preds = %restore_displaced.exit.i.i155
  store i64 %same_token_out.i.i144, ptr %same_sink_out.i.i145, align 8, !tbaa !3
  br label %jump.i.i156

jump.i.i156:                                      ; preds = %store_token.i.i158, %restore_displaced.exit.i.i155
  %buf.i.i.i137 = getelementptr i8, ptr %active_record.i.i94, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i89) #32, !tbaa !6
  %buf_reg.i.i.i157 = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i137) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i157) #34
  unreachable

resume.i.i109:                                    ; preds = %save_ip.exit.i.i105
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i89) #35, !tbaa !6
  %resume_token.i.i111 = load ptr, ptr %slot.i6.i.i102, align 8, !tbaa !3
  %same_token.i.i112 = icmp eq ptr %resume_token.i.i111, %token.i.i101
  call void @llvm.assume(i1 %same_token.i.i112)
  %slot.i2.i.i113 = getelementptr i8, ptr %active_record.i.i94, i64 104
  %slot.i3.i.i114 = getelementptr i8, ptr %active_record.i.i94, i64 112
  %copy_in_bottom_out.i.i115 = load ptr, ptr %slot.i2.i.i113, align 8, !tbaa !3
  %copy_in_top_out.i.i116 = load ptr, ptr %slot.i3.i.i114, align 8, !tbaa !3
  %same_bottom_out.i.i117 = icmp eq ptr %copy_in_bottom_out.i.i115, %sp.i.i95
  %same_top_out.i.i118 = icmp eq ptr %copy_in_top_out.i.i116, %frame_top.i.i96
  %same_frame_out.i.i119 = and i1 %same_bottom_out.i.i117, %same_top_out.i.i118
  br i1 %same_frame_out.i.i119, label %i32_coro_yield.exit162, label %record_copy_in.i.i120

record_copy_in.i.i120:                            ; preds = %resume.i.i109
  %slot.i.i.i121 = getelementptr i8, ptr %active_record.i.i94, i64 96
  %top_i.i.i.i122 = ptrtoint ptr %frame_top.i.i96 to i64
  %bottom_i.i.i.i123 = ptrtoint ptr %sp.i.i95 to i64
  %size.i.i.i124 = sub i64 %top_i.i.i.i122, %bottom_i.i.i.i123
  store ptr %sp.i.i95, ptr %slot.i2.i.i113, align 8, !tbaa !3
  store ptr %frame_top.i.i96, ptr %slot.i3.i.i114, align 8, !tbaa !3
  store i64 %size.i.i.i124, ptr %slot.i.i.i121, align 8, !tbaa !3
  br label %i32_coro_yield.exit162

i32_coro_yield.exit162:                           ; preds = %resume.i.i109, %record_copy_in.i.i120
  %copy.i.i.i.i125 = getelementptr i8, ptr %active_record.i.i94, i64 64
  %slot.i1.i.i.i128 = getelementptr i8, ptr %active_record.i.i94, i64 96
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i87)
  %resume_value.i133 = load i32, ptr %exchange.i90, align 4
  %n1 = add i32 %resume_value.i133, %n
  %print.i3 = call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n1) #26
  %flush.i4 = call i32 @fflush(ptr null) #27
  store i32 %n1, ptr %exchange.i90, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i9)
  %token.i.i23 = call nonnull ptr %token_fn.i.i100(ptr nonnull %raw_token.i.i9) #28
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i7)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i8)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i7, ptr %local_ip_slot.i.i.i8) #29
          to label %save_ip.exit.i.i27 unwind label %dispatch.i.i.i25

dispatch.i.i.i25:                                 ; preds = %i32_coro_yield.exit162
  %pad.i.i.i26 = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i7, ptr nonnull %local_ip_slot.i.i.i8) #30 [ "funclet"(token %pad.i.i.i26) ]
  br label %save_ip.exit.i.i27

save_ip.exit.i.i27:                               ; preds = %dispatch.i.i.i25, %i32_coro_yield.exit162
  %ip.i.i.i29 = load ptr, ptr %local_ip_slot.i.i.i8, align 8
  store volatile ptr %ip.i.i.i29, ptr %buf_ip_slot.i.i.i106, align 8, !tbaa !3
  %flag_val.i.i.i30 = load i1, ptr %flag.i.i.i7, align 1
  store volatile i1 false, ptr %flag.i.i.i7, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i7)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i8)
  br i1 %flag_val.i.i.i30, label %yield.i.i56, label %resume.i.i31

yield.i.i56:                                      ; preds = %save_ip.exit.i.i27
  %fp.i.i57 = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i23, ptr %slot.i6.i.i102, align 8, !tbaa !3
  %slot_2.i.i.i58 = getelementptr i8, ptr %active_record.i.i94, i64 56
  store ptr %fp.i.i57, ptr %buf.i1.i.i98, align 8, !tbaa !3
  store ptr %sp.i.i95, ptr %slot_2.i.i.i58, align 8, !tbaa !3
  %slot.i8.i.i61 = getelementptr i8, ptr %active_record.i.i94, i64 32
  %sp.i.i.i62 = load ptr, ptr %slot.i8.i.i61, align 8, !tbaa !3
  %same_sp.i.i63 = icmp eq ptr %sp.i.i.i62, %sp.i.i95
  br i1 %same_sp.i.i63, label %same.i.i81, label %slow.i.i64

same.i.i81:                                       ; preds = %yield.i.i56
  %same_sp_token.i.i82 = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i94, ptr %copy.i.i.i.i125, ptr nonnull %frame_top.i.i96, ptr %sp.i.i95) #28, !tbaa !3
  %slot.i7.i.i83 = getelementptr i8, ptr %active_record.i.i94, i64 184
  br label %leave_coro.i.i65

slow.i.i64:                                       ; preds = %yield.i.i56
  call fastcc void @coro_yield_slow(ptr %sp.i.i95, ptr nonnull %active_record.i.i94, ptr nonnull %frame_top.i.i96, ptr %copy.i.i.i.i125, ptr %sp.i.i.i62) #25, !tbaa !3
  br label %leave_coro.i.i65

leave_coro.i.i65:                                 ; preds = %slow.i.i64, %same.i.i81
  %same_token_out.i.i66 = phi i64 [ %same_sp_token.i.i82, %same.i.i81 ], [ 0, %slow.i.i64 ]
  %same_sink_out.i.i67 = phi ptr [ %slot.i7.i.i83, %same.i.i81 ], [ null, %slow.i.i64 ]
  %2 = load <2 x ptr>, ptr %active_record.i.i94, align 8, !tbaa !3
  store <2 x ptr> %2, ptr %current.i88, align 8, !tbaa !3
  %slot.i.i9.i.i73 = getelementptr i8, ptr %active_record.i.i94, i64 152
  %bottom.i.i.i74 = load ptr, ptr %slot.i.i9.i.i73, align 8, !tbaa !3
  %skip.i.i.i75 = icmp eq ptr %bottom.i.i.i74, null
  br i1 %skip.i.i.i75, label %restore_displaced.exit.i.i77, label %copy.i10.i.i76

copy.i10.i.i76:                                   ; preds = %leave_coro.i.i65
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i94) #31
  br label %restore_displaced.exit.i.i77

restore_displaced.exit.i.i77:                     ; preds = %copy.i10.i.i76, %leave_coro.i.i65
  br i1 %same_sp.i.i63, label %store_token.i.i80, label %jump.i.i78

store_token.i.i80:                                ; preds = %restore_displaced.exit.i.i77
  store i64 %same_token_out.i.i66, ptr %same_sink_out.i.i67, align 8, !tbaa !3
  br label %jump.i.i78

jump.i.i78:                                       ; preds = %store_token.i.i80, %restore_displaced.exit.i.i77
  %buf.i.i.i59 = getelementptr i8, ptr %active_record.i.i94, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i89) #32, !tbaa !6
  %buf_reg.i.i.i79 = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i59) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i79) #34
  unreachable

resume.i.i31:                                     ; preds = %save_ip.exit.i.i27
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i89) #35, !tbaa !6
  %resume_token.i.i33 = load ptr, ptr %slot.i6.i.i102, align 8, !tbaa !3
  %same_token.i.i34 = icmp eq ptr %resume_token.i.i33, %token.i.i23
  call void @llvm.assume(i1 %same_token.i.i34)
  %copy_in_bottom_out.i.i37 = load ptr, ptr %slot.i2.i.i113, align 8, !tbaa !3
  %copy_in_top_out.i.i38 = load ptr, ptr %slot.i3.i.i114, align 8, !tbaa !3
  %same_bottom_out.i.i39 = icmp eq ptr %copy_in_bottom_out.i.i37, %sp.i.i95
  %same_top_out.i.i40 = icmp eq ptr %copy_in_top_out.i.i38, %frame_top.i.i96
  %same_frame_out.i.i41 = and i1 %same_bottom_out.i.i39, %same_top_out.i.i40
  br i1 %same_frame_out.i.i41, label %i32_coro_yield.exit84, label %record_copy_in.i.i42

record_copy_in.i.i42:                             ; preds = %resume.i.i31
  %top_i.i.i.i44 = ptrtoint ptr %frame_top.i.i96 to i64
  %bottom_i.i.i.i45 = ptrtoint ptr %sp.i.i95 to i64
  %size.i.i.i46 = sub i64 %top_i.i.i.i44, %bottom_i.i.i.i45
  store ptr %sp.i.i95, ptr %slot.i2.i.i113, align 8, !tbaa !3
  store ptr %frame_top.i.i96, ptr %slot.i3.i.i114, align 8, !tbaa !3
  store i64 %size.i.i.i46, ptr %slot.i1.i.i.i128, align 8, !tbaa !3
  br label %i32_coro_yield.exit84

i32_coro_yield.exit84:                            ; preds = %resume.i.i31, %record_copy_in.i.i42
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i9)
  %resume_value.i55 = load i32, ptr %exchange.i90, align 4
  %n2 = add i32 %resume_value.i55, %n1
  %print.i1 = call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n2) #26
  %flush.i2 = call i32 @fflush(ptr null) #27
  store i32 %n2, ptr %exchange.i90, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i)
  %token.i.i = call nonnull ptr %token_fn.i.i100(ptr nonnull %raw_token.i.i) #28
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i, ptr %local_ip_slot.i.i.i) #29
          to label %save_ip.exit.i.i unwind label %dispatch.i.i.i

dispatch.i.i.i:                                   ; preds = %i32_coro_yield.exit84
  %pad.i.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i, ptr nonnull %local_ip_slot.i.i.i) #30 [ "funclet"(token %pad.i.i.i) ]
  br label %save_ip.exit.i.i

save_ip.exit.i.i:                                 ; preds = %dispatch.i.i.i, %i32_coro_yield.exit84
  %ip.i.i.i = load ptr, ptr %local_ip_slot.i.i.i, align 8
  store volatile ptr %ip.i.i.i, ptr %buf_ip_slot.i.i.i106, align 8, !tbaa !3
  %flag_val.i.i.i = load i1, ptr %flag.i.i.i, align 1
  store volatile i1 false, ptr %flag.i.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  br i1 %flag_val.i.i.i, label %yield.i.i, label %resume.i.i

yield.i.i:                                        ; preds = %save_ip.exit.i.i
  %fp.i.i = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i, ptr %slot.i6.i.i102, align 8, !tbaa !3
  %slot_2.i.i.i = getelementptr i8, ptr %active_record.i.i94, i64 56
  store ptr %fp.i.i, ptr %buf.i1.i.i98, align 8, !tbaa !3
  store ptr %sp.i.i95, ptr %slot_2.i.i.i, align 8, !tbaa !3
  %slot.i8.i.i = getelementptr i8, ptr %active_record.i.i94, i64 32
  %sp.i.i.i = load ptr, ptr %slot.i8.i.i, align 8, !tbaa !3
  %same_sp.i.i = icmp eq ptr %sp.i.i.i, %sp.i.i95
  br i1 %same_sp.i.i, label %same.i.i, label %slow.i.i

same.i.i:                                         ; preds = %yield.i.i
  %same_sp_token.i.i = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i94, ptr %copy.i.i.i.i125, ptr nonnull %frame_top.i.i96, ptr %sp.i.i95) #28, !tbaa !3
  %slot.i7.i.i = getelementptr i8, ptr %active_record.i.i94, i64 184
  br label %leave_coro.i.i

slow.i.i:                                         ; preds = %yield.i.i
  call fastcc void @coro_yield_slow(ptr %sp.i.i95, ptr nonnull %active_record.i.i94, ptr nonnull %frame_top.i.i96, ptr %copy.i.i.i.i125, ptr %sp.i.i.i) #25, !tbaa !3
  br label %leave_coro.i.i

leave_coro.i.i:                                   ; preds = %slow.i.i, %same.i.i
  %same_token_out.i.i = phi i64 [ %same_sp_token.i.i, %same.i.i ], [ 0, %slow.i.i ]
  %same_sink_out.i.i = phi ptr [ %slot.i7.i.i, %same.i.i ], [ null, %slow.i.i ]
  %3 = load <2 x ptr>, ptr %active_record.i.i94, align 8, !tbaa !3
  store <2 x ptr> %3, ptr %current.i88, align 8, !tbaa !3
  %slot.i.i9.i.i = getelementptr i8, ptr %active_record.i.i94, i64 152
  %bottom.i.i.i = load ptr, ptr %slot.i.i9.i.i, align 8, !tbaa !3
  %skip.i.i.i = icmp eq ptr %bottom.i.i.i, null
  br i1 %skip.i.i.i, label %restore_displaced.exit.i.i, label %copy.i10.i.i

copy.i10.i.i:                                     ; preds = %leave_coro.i.i
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i94) #31
  br label %restore_displaced.exit.i.i

restore_displaced.exit.i.i:                       ; preds = %copy.i10.i.i, %leave_coro.i.i
  br i1 %same_sp.i.i, label %store_token.i.i, label %jump.i.i

store_token.i.i:                                  ; preds = %restore_displaced.exit.i.i
  store i64 %same_token_out.i.i, ptr %same_sink_out.i.i, align 8, !tbaa !3
  br label %jump.i.i

jump.i.i:                                         ; preds = %store_token.i.i, %restore_displaced.exit.i.i
  %buf.i.i.i = getelementptr i8, ptr %active_record.i.i94, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i89) #32, !tbaa !6
  %buf_reg.i.i.i = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i) #34
  unreachable

resume.i.i:                                       ; preds = %save_ip.exit.i.i
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i89) #35, !tbaa !6
  %resume_token.i.i = load ptr, ptr %slot.i6.i.i102, align 8, !tbaa !3
  %same_token.i.i = icmp eq ptr %resume_token.i.i, %token.i.i
  call void @llvm.assume(i1 %same_token.i.i)
  %copy_in_bottom_out.i.i = load ptr, ptr %slot.i2.i.i113, align 8, !tbaa !3
  %copy_in_top_out.i.i = load ptr, ptr %slot.i3.i.i114, align 8, !tbaa !3
  %same_bottom_out.i.i = icmp eq ptr %copy_in_bottom_out.i.i, %sp.i.i95
  %same_top_out.i.i = icmp eq ptr %copy_in_top_out.i.i, %frame_top.i.i96
  %same_frame_out.i.i = and i1 %same_bottom_out.i.i, %same_top_out.i.i
  br i1 %same_frame_out.i.i, label %resume.i.i.i32_coro_yield.exit_crit_edge, label %record_copy_in.i.i

resume.i.i.i32_coro_yield.exit_crit_edge:         ; preds = %resume.i.i
  %frame_size.i.i.i.pre = load i64, ptr %slot.i1.i.i.i128, align 8, !tbaa !3
  br label %i32_coro_yield.exit

record_copy_in.i.i:                               ; preds = %resume.i.i
  %top_i.i.i.i = ptrtoint ptr %frame_top.i.i96 to i64
  %bottom_i.i.i.i = ptrtoint ptr %sp.i.i95 to i64
  %size.i.i.i = sub i64 %top_i.i.i.i, %bottom_i.i.i.i
  store ptr %sp.i.i95, ptr %slot.i2.i.i113, align 8, !tbaa !3
  store ptr %frame_top.i.i96, ptr %slot.i3.i.i114, align 8, !tbaa !3
  store i64 %size.i.i.i, ptr %slot.i1.i.i.i128, align 8, !tbaa !3
  br label %i32_coro_yield.exit

i32_coro_yield.exit:                              ; preds = %resume.i.i.i32_coro_yield.exit_crit_edge, %record_copy_in.i.i
  %frame_size.i.i.i = phi i64 [ %frame_size.i.i.i.pre, %resume.i.i.i32_coro_yield.exit_crit_edge ], [ %size.i.i.i, %record_copy_in.i.i ]
  %slot.i.i12.i.i130 = getelementptr i8, ptr %active_record.i.i94, i64 88
  %size_slot.i.i.i126 = getelementptr i8, ptr %active_record.i.i94, i64 72
  %size.i11.i.i = load i64, ptr %size_slot.i.i.i126, align 8, !tbaa !3
  %top_sp.i.i.i = load ptr, ptr %slot.i.i12.i.i130, align 8, !tbaa !3
  %copy_rest_token.i.i.i = call fastcc i64 @copy_rest_inner(ptr nonnull %active_record.i.i94) #28 [ "copy_rest"(ptr %copy.i.i.i.i125, ptr %top_sp.i.i.i, i64 %frame_size.i.i.i, i64 %size.i11.i.i) ]
  store i64 %copy_rest_token.i.i.i, ptr @sink, align 8, !tbaa !0
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i)
  %resume_value.i = load i32, ptr %exchange.i90, align 4
  %n3 = add i32 %resume_value.i, %n2
  %print.i = call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n3) #26
  %flush.i = call i32 @fflush(ptr null) #27
  ret i32 %n3
}

define void @helper() local_unnamed_addr personality ptr @spill_personality {
  %flag.i.i = alloca i1, align 1
  %local_ip_slot.i.i = alloca ptr, align 8
  %raw_token.i = alloca i8, align 1
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i)
  %current.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %state.i = load ptr, ptr %current.i, align 8, !tbaa !3
  %active.i = getelementptr i8, ptr %current.i, i64 8
  %active_record.i = load ptr, ptr %active.i, align 8, !tbaa !3
  %sp.i = tail call ptr @llvm.stacksave.p0() #22
  %frame_top.i = tail call ptr @llvm.addressofreturnaddress.p0() #22
  %frame_top_above_sp.i = icmp ugt ptr %frame_top.i, %sp.i
  tail call void @llvm.assume(i1 %frame_top_above_sp.i)
  %buf.i1.i = getelementptr i8, ptr %active_record.i, i64 40
  %slot.i4.i = getelementptr i8, ptr %active_record.i, i64 168
  %token_fn.i = load ptr, ptr %slot.i4.i, align 8, !tbaa !3, !invariant.load !5
  %token.i = call nonnull ptr %token_fn.i(ptr nonnull %raw_token.i) #28
  %slot.i6.i = getelementptr i8, ptr %active_record.i, i64 176
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i, ptr %local_ip_slot.i.i) #29
          to label %save_ip.exit.i unwind label %dispatch.i.i

dispatch.i.i:                                     ; preds = %0
  %pad.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i, ptr nonnull %local_ip_slot.i.i) #30 [ "funclet"(token %pad.i.i) ]
  br label %save_ip.exit.i

save_ip.exit.i:                                   ; preds = %dispatch.i.i, %0
  %buf_ip_slot.i.i = getelementptr i8, ptr %active_record.i, i64 48
  %ip.i.i = load ptr, ptr %local_ip_slot.i.i, align 8
  store volatile ptr %ip.i.i, ptr %buf_ip_slot.i.i, align 8, !tbaa !3
  %flag_val.i.i = load i1, ptr %flag.i.i, align 1
  store volatile i1 false, ptr %flag.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i)
  br i1 %flag_val.i.i, label %yield.i, label %resume.i

yield.i:                                          ; preds = %save_ip.exit.i
  %fp.i = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i, ptr %slot.i6.i, align 8, !tbaa !3
  %slot_2.i.i = getelementptr i8, ptr %active_record.i, i64 56
  store ptr %fp.i, ptr %buf.i1.i, align 8, !tbaa !3
  store ptr %sp.i, ptr %slot_2.i.i, align 8, !tbaa !3
  %copy.i.i = getelementptr i8, ptr %active_record.i, i64 64
  %slot.i8.i = getelementptr i8, ptr %active_record.i, i64 32
  %sp.i.i = load ptr, ptr %slot.i8.i, align 8, !tbaa !3
  %same_sp.i = icmp eq ptr %sp.i.i, %sp.i
  br i1 %same_sp.i, label %same.i, label %slow.i

same.i:                                           ; preds = %yield.i
  %same_sp_token.i = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i, ptr %copy.i.i, ptr nonnull %frame_top.i, ptr %sp.i) #28, !tbaa !3
  %slot.i7.i = getelementptr i8, ptr %active_record.i, i64 184
  br label %leave_coro.i

slow.i:                                           ; preds = %yield.i
  call fastcc void @coro_yield_slow(ptr %sp.i, ptr nonnull %active_record.i, ptr nonnull %frame_top.i, ptr %copy.i.i, ptr %sp.i.i) #25, !tbaa !3
  br label %leave_coro.i

leave_coro.i:                                     ; preds = %slow.i, %same.i
  %same_token_out.i = phi i64 [ %same_sp_token.i, %same.i ], [ 0, %slow.i ]
  %same_sink_out.i = phi ptr [ %slot.i7.i, %same.i ], [ null, %slow.i ]
  %1 = load <2 x ptr>, ptr %active_record.i, align 8, !tbaa !3
  store <2 x ptr> %1, ptr %current.i, align 8, !tbaa !3
  %slot.i.i9.i = getelementptr i8, ptr %active_record.i, i64 152
  %bottom.i.i = load ptr, ptr %slot.i.i9.i, align 8, !tbaa !3
  %skip.i.i = icmp eq ptr %bottom.i.i, null
  br i1 %skip.i.i, label %restore_displaced.exit.i, label %copy.i10.i

copy.i10.i:                                       ; preds = %leave_coro.i
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i) #31
  br label %restore_displaced.exit.i

restore_displaced.exit.i:                         ; preds = %copy.i10.i, %leave_coro.i
  br i1 %same_sp.i, label %store_token.i, label %jump.i

store_token.i:                                    ; preds = %restore_displaced.exit.i
  store i64 %same_token_out.i, ptr %same_sink_out.i, align 8, !tbaa !3
  br label %jump.i

jump.i:                                           ; preds = %store_token.i, %restore_displaced.exit.i
  %buf.i.i = getelementptr i8, ptr %active_record.i, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr %state.i) #32, !tbaa !6
  %buf_reg.i.i = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i) #34
  unreachable

resume.i:                                         ; preds = %save_ip.exit.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr %state.i) #35, !tbaa !6
  %resume_token.i = load ptr, ptr %slot.i6.i, align 8, !tbaa !3
  %same_token.i = icmp eq ptr %resume_token.i, %token.i
  call void @llvm.assume(i1 %same_token.i)
  %slot.i2.i = getelementptr i8, ptr %active_record.i, i64 104
  %slot.i3.i = getelementptr i8, ptr %active_record.i, i64 112
  %copy_in_bottom_out.i = load ptr, ptr %slot.i2.i, align 8, !tbaa !3
  %copy_in_top_out.i = load ptr, ptr %slot.i3.i, align 8, !tbaa !3
  %same_bottom_out.i = icmp eq ptr %copy_in_bottom_out.i, %sp.i
  %same_top_out.i = icmp eq ptr %copy_in_top_out.i, %frame_top.i
  %same_frame_out.i = and i1 %same_bottom_out.i, %same_top_out.i
  %slot.i1.i.i.phi.trans.insert = getelementptr i8, ptr %active_record.i, i64 96
  br i1 %same_frame_out.i, label %resume.i.coro_yield.exit_crit_edge, label %record_copy_in.i

resume.i.coro_yield.exit_crit_edge:               ; preds = %resume.i
  %frame_size.i.i.pre = load i64, ptr %slot.i1.i.i.phi.trans.insert, align 8, !tbaa !3
  br label %coro_yield.exit

record_copy_in.i:                                 ; preds = %resume.i
  %top_i.i.i = ptrtoint ptr %frame_top.i to i64
  %bottom_i.i.i = ptrtoint ptr %sp.i to i64
  %size.i.i = sub i64 %top_i.i.i, %bottom_i.i.i
  store ptr %sp.i, ptr %slot.i2.i, align 8, !tbaa !3
  store ptr %frame_top.i, ptr %slot.i3.i, align 8, !tbaa !3
  store i64 %size.i.i, ptr %slot.i1.i.i.phi.trans.insert, align 8, !tbaa !3
  br label %coro_yield.exit

coro_yield.exit:                                  ; preds = %resume.i.coro_yield.exit_crit_edge, %record_copy_in.i
  %frame_size.i.i = phi i64 [ %frame_size.i.i.pre, %resume.i.coro_yield.exit_crit_edge ], [ %size.i.i, %record_copy_in.i ]
  %copy.i.i.i = getelementptr i8, ptr %active_record.i, i64 64
  %size_slot.i.i = getelementptr i8, ptr %active_record.i, i64 72
  %size.i11.i = load i64, ptr %size_slot.i.i, align 8, !tbaa !3
  %slot.i.i12.i = getelementptr i8, ptr %active_record.i, i64 88
  %top_sp.i.i = load ptr, ptr %slot.i.i12.i, align 8, !tbaa !3
  %copy_rest_token.i.i = call fastcc i64 @copy_rest_inner(ptr nonnull %active_record.i) #28 [ "copy_rest"(ptr %copy.i.i.i, ptr %top_sp.i.i, i64 %frame_size.i.i, i64 %size.i11.i) ]
  store i64 %copy_rest_token.i.i, ptr @sink, align 8, !tbaa !0
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i)
  ret void
}

define void @yielding_callee_in_loop(i32 %k) local_unnamed_addr personality ptr @spill_personality {
entry:
  %flag.i.i.i73 = alloca i1, align 1
  %local_ip_slot.i.i.i74 = alloca ptr, align 8
  %raw_token.i.i75 = alloca i8, align 1
  %flag.i.i.i1 = alloca i1, align 1
  %local_ip_slot.i.i.i2 = alloca ptr, align 8
  %raw_token.i.i3 = alloca i8, align 1
  %flag.i.i.i = alloca i1, align 1
  %local_ip_slot.i.i.i = alloca ptr, align 8
  %raw_token.i.i = alloca i8, align 1
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i)
  %current.i.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %state.i.i = load ptr, ptr %current.i.i, align 8, !tbaa !3
  %active.i.i = getelementptr i8, ptr %current.i.i, i64 8
  %active_record.i.i = load ptr, ptr %active.i.i, align 8, !tbaa !3
  %sp.i.i = tail call ptr @llvm.stacksave.p0() #22
  %frame_top.i.i = tail call ptr @llvm.addressofreturnaddress.p0() #22
  %frame_top_above_sp.i.i = icmp ugt ptr %frame_top.i.i, %sp.i.i
  tail call void @llvm.assume(i1 %frame_top_above_sp.i.i)
  %buf.i1.i.i = getelementptr i8, ptr %active_record.i.i, i64 40
  %slot.i4.i.i = getelementptr i8, ptr %active_record.i.i, i64 168
  %token_fn.i.i = load ptr, ptr %slot.i4.i.i, align 8, !tbaa !3, !invariant.load !5
  %token.i.i = call nonnull ptr %token_fn.i.i(ptr nonnull %raw_token.i.i) #28
  %slot.i6.i.i = getelementptr i8, ptr %active_record.i.i, i64 176
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i, ptr %local_ip_slot.i.i.i) #29
          to label %save_ip.exit.i.i unwind label %dispatch.i.i.i

dispatch.i.i.i:                                   ; preds = %entry
  %pad.i.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i, ptr nonnull %local_ip_slot.i.i.i) #30 [ "funclet"(token %pad.i.i.i) ]
  br label %save_ip.exit.i.i

save_ip.exit.i.i:                                 ; preds = %dispatch.i.i.i, %entry
  %buf_ip_slot.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 48
  %ip.i.i.i = load ptr, ptr %local_ip_slot.i.i.i, align 8
  store volatile ptr %ip.i.i.i, ptr %buf_ip_slot.i.i.i, align 8, !tbaa !3
  %flag_val.i.i.i = load i1, ptr %flag.i.i.i, align 1
  store volatile i1 false, ptr %flag.i.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  br i1 %flag_val.i.i.i, label %yield.i.i, label %resume.i.i

yield.i.i:                                        ; preds = %save_ip.exit.i.i
  %fp.i.i = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i, ptr %slot.i6.i.i, align 8, !tbaa !3
  %slot_2.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 56
  store ptr %fp.i.i, ptr %buf.i1.i.i, align 8, !tbaa !3
  store ptr %sp.i.i, ptr %slot_2.i.i.i, align 8, !tbaa !3
  %copy.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 64
  %slot.i8.i.i = getelementptr i8, ptr %active_record.i.i, i64 32
  %sp.i.i.i = load ptr, ptr %slot.i8.i.i, align 8, !tbaa !3
  %same_sp.i.i = icmp eq ptr %sp.i.i.i, %sp.i.i
  br i1 %same_sp.i.i, label %same.i.i, label %slow.i.i

same.i.i:                                         ; preds = %yield.i.i
  %same_sp_token.i.i = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i, ptr %copy.i.i.i, ptr nonnull %frame_top.i.i, ptr %sp.i.i) #28, !tbaa !3
  %slot.i7.i.i = getelementptr i8, ptr %active_record.i.i, i64 184
  br label %leave_coro.i.i

slow.i.i:                                         ; preds = %yield.i.i
  call fastcc void @coro_yield_slow(ptr %sp.i.i, ptr nonnull %active_record.i.i, ptr nonnull %frame_top.i.i, ptr %copy.i.i.i, ptr %sp.i.i.i) #25, !tbaa !3
  br label %leave_coro.i.i

leave_coro.i.i:                                   ; preds = %slow.i.i, %same.i.i
  %same_token_out.i.i = phi i64 [ %same_sp_token.i.i, %same.i.i ], [ 0, %slow.i.i ]
  %same_sink_out.i.i = phi ptr [ %slot.i7.i.i, %same.i.i ], [ null, %slow.i.i ]
  %0 = load <2 x ptr>, ptr %active_record.i.i, align 8, !tbaa !3
  store <2 x ptr> %0, ptr %current.i.i, align 8, !tbaa !3
  %slot.i.i9.i.i = getelementptr i8, ptr %active_record.i.i, i64 152
  %bottom.i.i.i = load ptr, ptr %slot.i.i9.i.i, align 8, !tbaa !3
  %skip.i.i.i = icmp eq ptr %bottom.i.i.i, null
  br i1 %skip.i.i.i, label %restore_displaced.exit.i.i, label %copy.i10.i.i

copy.i10.i.i:                                     ; preds = %leave_coro.i.i
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i) #31
  br label %restore_displaced.exit.i.i

restore_displaced.exit.i.i:                       ; preds = %copy.i10.i.i, %leave_coro.i.i
  br i1 %same_sp.i.i, label %store_token.i.i, label %jump.i.i

store_token.i.i:                                  ; preds = %restore_displaced.exit.i.i
  store i64 %same_token_out.i.i, ptr %same_sink_out.i.i, align 8, !tbaa !3
  br label %jump.i.i

jump.i.i:                                         ; preds = %store_token.i.i, %restore_displaced.exit.i.i
  %buf.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr %state.i.i) #32, !tbaa !6
  %buf_reg.i.i.i = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i) #34
  unreachable

resume.i.i:                                       ; preds = %save_ip.exit.i.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr %state.i.i) #35, !tbaa !6
  %resume_token.i.i = load ptr, ptr %slot.i6.i.i, align 8, !tbaa !3
  %same_token.i.i = icmp eq ptr %resume_token.i.i, %token.i.i
  call void @llvm.assume(i1 %same_token.i.i)
  %slot.i2.i.i = getelementptr i8, ptr %active_record.i.i, i64 104
  %slot.i3.i.i = getelementptr i8, ptr %active_record.i.i, i64 112
  %copy_in_bottom_out.i.i = load ptr, ptr %slot.i2.i.i, align 8, !tbaa !3
  %copy_in_top_out.i.i = load ptr, ptr %slot.i3.i.i, align 8, !tbaa !3
  %same_bottom_out.i.i = icmp eq ptr %copy_in_bottom_out.i.i, %sp.i.i
  %same_top_out.i.i = icmp eq ptr %copy_in_top_out.i.i, %frame_top.i.i
  %same_frame_out.i.i = and i1 %same_bottom_out.i.i, %same_top_out.i.i
  %slot.i1.i.i.phi.trans.insert.i = getelementptr i8, ptr %active_record.i.i, i64 96
  br i1 %same_frame_out.i.i, label %resume.i.coro_yield.exit_crit_edge.i, label %record_copy_in.i.i

resume.i.coro_yield.exit_crit_edge.i:             ; preds = %resume.i.i
  %frame_size.i.i.pre.i = load i64, ptr %slot.i1.i.i.phi.trans.insert.i, align 8, !tbaa !3
  br label %helper.exit

record_copy_in.i.i:                               ; preds = %resume.i.i
  %top_i.i.i.i = ptrtoint ptr %frame_top.i.i to i64
  %bottom_i.i.i.i = ptrtoint ptr %sp.i.i to i64
  %size.i.i.i = sub i64 %top_i.i.i.i, %bottom_i.i.i.i
  store ptr %sp.i.i, ptr %slot.i2.i.i, align 8, !tbaa !3
  store ptr %frame_top.i.i, ptr %slot.i3.i.i, align 8, !tbaa !3
  store i64 %size.i.i.i, ptr %slot.i1.i.i.phi.trans.insert.i, align 8, !tbaa !3
  br label %helper.exit

helper.exit:                                      ; preds = %resume.i.coro_yield.exit_crit_edge.i, %record_copy_in.i.i
  %frame_size.i.i.pre.i117 = phi i64 [ %frame_size.i.i.pre.i, %resume.i.coro_yield.exit_crit_edge.i ], [ %size.i.i.i, %record_copy_in.i.i ]
  %copy.i.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 64
  %size_slot.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 72
  %size.i11.i.i = load i64, ptr %size_slot.i.i.i, align 8, !tbaa !3
  %slot.i.i12.i.i = getelementptr i8, ptr %active_record.i.i, i64 88
  %top_sp.i.i.i = load ptr, ptr %slot.i.i12.i.i, align 8, !tbaa !3
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i)
  %lt_ten145 = icmp ult i32 %k, 10
  br i1 %lt_ten145, label %loop.lr.ph, label %exit

loop.lr.ph:                                       ; preds = %helper.exit
  %token.i.i14 = call nonnull ptr %token_fn.i.i(ptr nonnull %raw_token.i.i3) #28
  %same_token.i.i24 = icmp eq ptr %token.i.i, %token.i.i14
  br label %loop

loop:                                             ; preds = %loop.lr.ph, %helper.exit72
  %n146 = phi i32 [ %k, %loop.lr.ph ], [ %new_n, %helper.exit72 ]
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i3)
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i1)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i2)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i1, ptr %local_ip_slot.i.i.i2) #29
          to label %save_ip.exit.i.i18 unwind label %dispatch.i.i.i16

dispatch.i.i.i16:                                 ; preds = %loop
  %pad.i.i.i17 = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i1, ptr nonnull %local_ip_slot.i.i.i2) #30 [ "funclet"(token %pad.i.i.i17) ]
  br label %save_ip.exit.i.i18

save_ip.exit.i.i18:                               ; preds = %dispatch.i.i.i16, %loop
  %ip.i.i.i20 = load ptr, ptr %local_ip_slot.i.i.i2, align 8
  store volatile ptr %ip.i.i.i20, ptr %buf_ip_slot.i.i.i, align 8, !tbaa !3
  %flag_val.i.i.i21 = load i1, ptr %flag.i.i.i1, align 1
  store volatile i1 false, ptr %flag.i.i.i1, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i1)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i2)
  br i1 %flag_val.i.i.i21, label %yield.i.i46, label %helper.exit72

yield.i.i46:                                      ; preds = %save_ip.exit.i.i18
  %fp.i.i47 = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i14, ptr %slot.i6.i.i, align 8, !tbaa !3
  %slot_2.i.i.i48 = getelementptr i8, ptr %active_record.i.i, i64 56
  store ptr %fp.i.i47, ptr %buf.i1.i.i, align 8, !tbaa !3
  store ptr %sp.i.i, ptr %slot_2.i.i.i48, align 8, !tbaa !3
  %slot.i8.i.i50 = getelementptr i8, ptr %active_record.i.i, i64 32
  %sp.i.i.i51 = load ptr, ptr %slot.i8.i.i50, align 8, !tbaa !3
  %same_sp.i.i52 = icmp eq ptr %sp.i.i.i51, %sp.i.i
  br i1 %same_sp.i.i52, label %same.i.i69, label %slow.i.i53

same.i.i69:                                       ; preds = %yield.i.i46
  %same_sp_token.i.i70 = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i, ptr %copy.i.i.i.i, ptr nonnull %frame_top.i.i, ptr %sp.i.i) #28, !tbaa !3
  %slot.i7.i.i71 = getelementptr i8, ptr %active_record.i.i, i64 184
  br label %leave_coro.i.i54

slow.i.i53:                                       ; preds = %yield.i.i46
  call fastcc void @coro_yield_slow(ptr %sp.i.i, ptr nonnull %active_record.i.i, ptr nonnull %frame_top.i.i, ptr %copy.i.i.i.i, ptr %sp.i.i.i51) #25, !tbaa !3
  br label %leave_coro.i.i54

leave_coro.i.i54:                                 ; preds = %slow.i.i53, %same.i.i69
  %same_token_out.i.i55 = phi i64 [ %same_sp_token.i.i70, %same.i.i69 ], [ 0, %slow.i.i53 ]
  %same_sink_out.i.i56 = phi ptr [ %slot.i7.i.i71, %same.i.i69 ], [ null, %slow.i.i53 ]
  %1 = load <2 x ptr>, ptr %active_record.i.i, align 8, !tbaa !3
  store <2 x ptr> %1, ptr %current.i.i, align 8, !tbaa !3
  %slot.i.i9.i.i60 = getelementptr i8, ptr %active_record.i.i, i64 152
  %bottom.i.i.i61 = load ptr, ptr %slot.i.i9.i.i60, align 8, !tbaa !3
  %skip.i.i.i62 = icmp eq ptr %bottom.i.i.i61, null
  br i1 %skip.i.i.i62, label %restore_displaced.exit.i.i64, label %copy.i10.i.i63

copy.i10.i.i63:                                   ; preds = %leave_coro.i.i54
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i) #31
  br label %restore_displaced.exit.i.i64

restore_displaced.exit.i.i64:                     ; preds = %copy.i10.i.i63, %leave_coro.i.i54
  br i1 %same_sp.i.i52, label %store_token.i.i68, label %jump.i.i65

store_token.i.i68:                                ; preds = %restore_displaced.exit.i.i64
  store i64 %same_token_out.i.i55, ptr %same_sink_out.i.i56, align 8, !tbaa !3
  br label %jump.i.i65

jump.i.i65:                                       ; preds = %store_token.i.i68, %restore_displaced.exit.i.i64
  %buf.i.i.i66 = getelementptr i8, ptr %active_record.i.i, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr %state.i.i) #32, !tbaa !6
  %buf_reg.i.i.i67 = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i66) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i67) #34
  unreachable

helper.exit72:                                    ; preds = %save_ip.exit.i.i18
  call void asm sideeffect "", "r,~{memory}"(ptr %state.i.i) #35, !tbaa !6
  call void @llvm.assume(i1 %same_token.i.i24)
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i3)
  %new_n = add nuw nsw i32 %n146, 1
  %exitcond.not = icmp eq i32 %new_n, 10
  br i1 %exitcond.not, label %exit, label %loop

exit:                                             ; preds = %helper.exit72, %helper.exit
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i75)
  %token.i.i86 = call nonnull ptr %token_fn.i.i(ptr nonnull %raw_token.i.i75) #28
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i73)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i74)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i73, ptr %local_ip_slot.i.i.i74) #29
          to label %save_ip.exit.i.i90 unwind label %dispatch.i.i.i88

dispatch.i.i.i88:                                 ; preds = %exit
  %pad.i.i.i89 = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i73, ptr nonnull %local_ip_slot.i.i.i74) #30 [ "funclet"(token %pad.i.i.i89) ]
  br label %save_ip.exit.i.i90

save_ip.exit.i.i90:                               ; preds = %dispatch.i.i.i88, %exit
  %ip.i.i.i92 = load ptr, ptr %local_ip_slot.i.i.i74, align 8
  store volatile ptr %ip.i.i.i92, ptr %buf_ip_slot.i.i.i, align 8, !tbaa !3
  %flag_val.i.i.i93 = load i1, ptr %flag.i.i.i73, align 1
  store volatile i1 false, ptr %flag.i.i.i73, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i73)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i74)
  br i1 %flag_val.i.i.i93, label %yield.i.i118, label %helper.exit144

yield.i.i118:                                     ; preds = %save_ip.exit.i.i90
  %fp.i.i119 = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i86, ptr %slot.i6.i.i, align 8, !tbaa !3
  %slot_2.i.i.i120 = getelementptr i8, ptr %active_record.i.i, i64 56
  store ptr %fp.i.i119, ptr %buf.i1.i.i, align 8, !tbaa !3
  store ptr %sp.i.i, ptr %slot_2.i.i.i120, align 8, !tbaa !3
  %slot.i8.i.i122 = getelementptr i8, ptr %active_record.i.i, i64 32
  %sp.i.i.i123 = load ptr, ptr %slot.i8.i.i122, align 8, !tbaa !3
  %same_sp.i.i124 = icmp eq ptr %sp.i.i.i123, %sp.i.i
  br i1 %same_sp.i.i124, label %same.i.i141, label %slow.i.i125

same.i.i141:                                      ; preds = %yield.i.i118
  %same_sp_token.i.i142 = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i, ptr %copy.i.i.i.i, ptr nonnull %frame_top.i.i, ptr %sp.i.i) #28, !tbaa !3
  %slot.i7.i.i143 = getelementptr i8, ptr %active_record.i.i, i64 184
  br label %leave_coro.i.i126

slow.i.i125:                                      ; preds = %yield.i.i118
  call fastcc void @coro_yield_slow(ptr %sp.i.i, ptr nonnull %active_record.i.i, ptr nonnull %frame_top.i.i, ptr %copy.i.i.i.i, ptr %sp.i.i.i123) #25, !tbaa !3
  br label %leave_coro.i.i126

leave_coro.i.i126:                                ; preds = %slow.i.i125, %same.i.i141
  %same_token_out.i.i127 = phi i64 [ %same_sp_token.i.i142, %same.i.i141 ], [ 0, %slow.i.i125 ]
  %same_sink_out.i.i128 = phi ptr [ %slot.i7.i.i143, %same.i.i141 ], [ null, %slow.i.i125 ]
  %2 = load <2 x ptr>, ptr %active_record.i.i, align 8, !tbaa !3
  store <2 x ptr> %2, ptr %current.i.i, align 8, !tbaa !3
  %slot.i.i9.i.i132 = getelementptr i8, ptr %active_record.i.i, i64 152
  %bottom.i.i.i133 = load ptr, ptr %slot.i.i9.i.i132, align 8, !tbaa !3
  %skip.i.i.i134 = icmp eq ptr %bottom.i.i.i133, null
  br i1 %skip.i.i.i134, label %restore_displaced.exit.i.i136, label %copy.i10.i.i135

copy.i10.i.i135:                                  ; preds = %leave_coro.i.i126
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i) #31
  br label %restore_displaced.exit.i.i136

restore_displaced.exit.i.i136:                    ; preds = %copy.i10.i.i135, %leave_coro.i.i126
  br i1 %same_sp.i.i124, label %store_token.i.i140, label %jump.i.i137

store_token.i.i140:                               ; preds = %restore_displaced.exit.i.i136
  store i64 %same_token_out.i.i127, ptr %same_sink_out.i.i128, align 8, !tbaa !3
  br label %jump.i.i137

jump.i.i137:                                      ; preds = %store_token.i.i140, %restore_displaced.exit.i.i136
  %buf.i.i.i138 = getelementptr i8, ptr %active_record.i.i, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr %state.i.i) #32, !tbaa !6
  %buf_reg.i.i.i139 = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i138) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i139) #34
  unreachable

helper.exit144:                                   ; preds = %save_ip.exit.i.i90
  %copy_rest_token.i.i.i = call fastcc i64 @copy_rest_inner(ptr nonnull %active_record.i.i) #28 [ "copy_rest"(ptr %copy.i.i.i.i, ptr %top_sp.i.i.i, i64 %frame_size.i.i.pre.i117, i64 %size.i11.i.i) ]
  call void asm sideeffect "", "r,~{memory}"(ptr %state.i.i) #35, !tbaa !6
  %same_token.i.i96 = icmp eq ptr %token.i.i, %token.i.i86
  call void @llvm.assume(i1 %same_token.i.i96)
  store i64 %copy_rest_token.i.i.i, ptr @sink, align 8, !tbaa !0
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i75)
  ret void
}

define i32 @passthru_fn(i32 %n) {
  %result = tail call i32 @yielding_fn(i32 %n)
  ret i32 %result
}

define internal void @i32_i32_tramp(ptr nocapture nofree %state) {
  %fn.i = load ptr, ptr %state, align 8, !invariant.load !5
  %args = getelementptr i8, ptr %state, i64 24
  %arg1 = load i32, ptr %args, align 4, !invariant.load !5
  %result = tail call i32 %fn.i(i32 %arg1)
  %exchange = getelementptr i8, ptr %state, i64 28
  store i32 %result, ptr %exchange, align 4
  ret void
}

define void @calling_fn(i32 %n) local_unnamed_addr personality ptr @spill_personality {
  %flag.i.i4 = alloca i1, align 1
  %local_ip_slot.i.i5 = alloca ptr, align 8
  %flag.i.i = alloca i1, align 1
  %local_ip_slot.i.i = alloca ptr, align 8
  %state = tail call noalias dereferenceable_or_null(32) ptr @malloc(i64 noundef 32) #1
  %calloc = tail call dereferenceable_or_null(192) ptr @calloc(i64 1, i64 192)
  %1 = getelementptr inbounds i8, ptr %state, i64 16
  store i64 0, ptr %1, align 8
  %active.repack1.i = getelementptr inbounds i8, ptr %calloc, i64 16
  %active.repack1.repack16.i = getelementptr i8, ptr %calloc, i64 24
  %active.repack1.repack17.i = getelementptr i8, ptr %calloc, i64 32
  %active.repack1.repack3.repack19.i = getelementptr i8, ptr %calloc, i64 56
  %active.repack1.repack4.i = getelementptr inbounds i8, ptr %calloc, i64 64
  %active.repack1.repack4.repack20.i = getelementptr i8, ptr %calloc, i64 72
  %active.repack1.repack5.i = getelementptr inbounds i8, ptr %calloc, i64 88
  %active.repack1.repack6.i = getelementptr inbounds i8, ptr %calloc, i64 96
  %active.repack1.repack7.i = getelementptr inbounds i8, ptr %calloc, i64 104
  %active.repack1.repack8.i = getelementptr inbounds i8, ptr %calloc, i64 112
  %active.repack1.repack10.i = getelementptr inbounds i8, ptr %calloc, i64 144
  %active.repack1.repack11.i = getelementptr inbounds i8, ptr %calloc, i64 152
  %active.repack1.repack13.i = getelementptr inbounds i8, ptr %calloc, i64 168
  %active.repack1.repack14.i = getelementptr inbounds i8, ptr %calloc, i64 176
  %slot.i.i = getelementptr i8, ptr %state, i64 8
  %seed_addr.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @resume_seed) #22
  %seed.i = load ptr, ptr %seed_addr.i, align 8, !tbaa !3
  store ptr @passthru_fn, ptr %state, align 8
  store ptr @i32_i32_tramp, ptr %slot.i.i, align 8
  store ptr @token_identity, ptr %active.repack1.repack13.i, align 8, !tbaa !3
  store ptr %seed.i, ptr %active.repack1.repack14.i, align 8, !tbaa !3
  %args = getelementptr i8, ptr %state, i64 24
  store i32 %n, ptr %args, align 4
  %exchange = getelementptr i8, ptr %state, i64 28
  %sp.i7 = tail call ptr @llvm.stacksave.p0() #22
  %fp.i8 = tail call ptr @llvm.localaddress() #22
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i4)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i5)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i4, ptr %local_ip_slot.i.i5) #29
          to label %save_ip.exit.i11 unwind label %dispatch.i.i9

dispatch.i.i9:                                    ; preds = %0
  %pad.i.i10 = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i4, ptr nonnull %local_ip_slot.i.i5) #30 [ "funclet"(token %pad.i.i10) ]
  br label %save_ip.exit.i11

save_ip.exit.i11:                                 ; preds = %dispatch.i.i9, %0
  %ip.i.i13 = load ptr, ptr %local_ip_slot.i.i5, align 8
  store volatile ptr %ip.i.i13, ptr %active.repack1.repack16.i, align 8, !tbaa !3
  %flag_val.i.i14 = load i1, ptr %flag.i.i4, align 1
  store volatile i1 false, ptr %flag.i.i4, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i4)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i5)
  store ptr %fp.i8, ptr %active.repack1.i, align 8, !tbaa !3
  store ptr %sp.i7, ptr %active.repack1.repack17.i, align 8, !tbaa !3
  store i1 true, ptr %1, align 1
  br i1 %flag_val.i.i14, label %start.i, label %coro_call.exit72

start.i:                                          ; preds = %save_ip.exit.i11
  %current_start.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %active_slot.i11.i = getelementptr i8, ptr %current_start.i, i64 8
  %2 = load <2 x ptr>, ptr %current_start.i, align 8, !tbaa !3
  %3 = extractelement <2 x ptr> %2, i64 1
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %3, ptr %calloc) ]
  store <2 x ptr> %2, ptr %calloc, align 8, !tbaa !3
  store ptr %calloc, ptr %active_slot.i11.i, align 8, !tbaa !3
  store ptr %state, ptr %current_start.i, align 8, !tbaa !3
  %result.i73 = tail call i32 @yielding_fn(i32 %n)
  store i32 %result.i73, ptr %exchange, align 4
  %active_record.i.i = load ptr, ptr %active_slot.i11.i, align 8, !tbaa !3
  %4 = load <2 x ptr>, ptr %active_record.i.i, align 8, !tbaa !3
  store <2 x ptr> %4, ptr %current_start.i, align 8, !tbaa !3
  %slot.i8.i = getelementptr i8, ptr %state, i64 17
  store i1 true, ptr %slot.i8.i, align 1
  %bottom.i.i = load ptr, ptr %active.repack1.repack11.i, align 8, !tbaa !3
  %skip.i.i = icmp eq ptr %bottom.i.i, null
  br i1 %skip.i.i, label %restore_displaced.exit.i, label %copy.i.i

copy.i.i:                                         ; preds = %start.i
  tail call fastcc void @restore_displaced_inner(ptr nonnull %calloc) #31
  br label %restore_displaced.exit.i

restore_displaced.exit.i:                         ; preds = %copy.i.i, %start.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state) #32, !tbaa !6
  %true.i1.i = tail call fastcc i1 @returns_one(), !tbaa !3
  br i1 %true.i1.i, label %do_jmp.i2.i, label %longjmp.exit3.i

do_jmp.i2.i:                                      ; preds = %restore_displaced.exit.i
  %buf_reg.i.i = tail call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.i) #33
  tail call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i) #34
  unreachable

longjmp.exit3.i:                                  ; preds = %restore_displaced.exit.i
  store i1 false, ptr %slot.i8.i, align 1
  br label %coro_call.exit72

coro_call.exit72:                                 ; preds = %save_ip.exit.i11, %longjmp.exit3.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state) #35, !tbaa !6
  %yielded_1 = load i32, ptr %exchange, align 4
  %n1 = add i32 %yielded_1, 10
  %print.i1 = tail call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n1) #26
  %flush.i2 = tail call i32 @fflush(ptr null) #27
  store i32 1, ptr %exchange, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i, ptr %local_ip_slot.i.i) #29
          to label %save_ip.exit.i unwind label %dispatch.i.i

dispatch.i.i:                                     ; preds = %coro_call.exit72
  %pad.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i, ptr nonnull %local_ip_slot.i.i) #30 [ "funclet"(token %pad.i.i) ]
  br label %save_ip.exit.i

save_ip.exit.i:                                   ; preds = %dispatch.i.i, %coro_call.exit72
  %ip.i.i = load ptr, ptr %local_ip_slot.i.i, align 8
  store volatile ptr %ip.i.i, ptr %active.repack1.repack16.i, align 8, !tbaa !3
  %flag_val.i.i = load i1, ptr %flag.i.i, align 1
  store volatile i1 false, ptr %flag.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i)
  store ptr %fp.i8, ptr %active.repack1.i, align 8, !tbaa !3
  store ptr %sp.i7, ptr %active.repack1.repack17.i, align 8, !tbaa !3
  store i1 true, ptr %1, align 1
  br i1 %flag_val.i.i, label %dispatch.i, label %coro_call.exit

dispatch.i:                                       ; preds = %save_ip.exit.i
  %slot.i7.i = getelementptr i8, ptr %state, i64 17
  %done.i = load i1, ptr %slot.i7.i, align 1
  br i1 %done.i, label %coro_call.exit, label %resume_go.i

resume_go.i:                                      ; preds = %dispatch.i
  %current_resume.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %active_slot.i.i = getelementptr i8, ptr %current_resume.i, i64 8
  %5 = load <2 x ptr>, ptr %current_resume.i, align 8, !tbaa !3
  %6 = extractelement <2 x ptr> %5, i64 1
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %6, ptr %calloc) ]
  store <2 x ptr> %5, ptr %calloc, align 8, !tbaa !3
  store ptr %calloc, ptr %active_slot.i.i, align 8, !tbaa !3
  store ptr %state, ptr %current_resume.i, align 8, !tbaa !3
  %size.i.i = load i64, ptr %active.repack1.repack4.repack20.i, align 8, !tbaa !3
  %top_sp.i.i = load ptr, ptr %active.repack1.repack5.i, align 8, !tbaa !3
  %negative_size.i.i = sub i64 0, %size.i.i
  %bottom.i21.i = getelementptr i8, ptr %top_sp.i.i, i64 %negative_size.i.i
  %zero_size.i.i = icmp eq i64 %size.i.i, 0
  br i1 %zero_size.i.i, label %prepare_resume.exit.i, label %have_copy.i.i

have_copy.i.i:                                    ; preds = %resume_go.i
  %frame_size.i.i = load i64, ptr %active.repack1.repack6.i, align 8, !tbaa !3
  %same_active_frame.i.i = icmp eq ptr %sp.i7, %bottom.i21.i
  %zero_frame.i.i = icmp eq i64 %frame_size.i.i, 0
  store ptr %bottom.i21.i, ptr %active.repack1.repack3.repack19.i, align 8, !tbaa !3
  %7 = tail call i64 @llvm.umin.i64(i64 %frame_size.i.i, i64 %size.i.i)
  %memcpy_size.i.i = select i1 %zero_frame.i.i, i64 %size.i.i, i64 %7
  %copy_top.i.i = getelementptr i8, ptr %bottom.i21.i, i64 %memcpy_size.i.i
  store ptr %bottom.i21.i, ptr %active.repack1.repack7.i, align 8, !tbaa !3
  store ptr %copy_top.i.i, ptr %active.repack1.repack8.i, align 8, !tbaa !3
  store i64 %memcpy_size.i.i, ptr %active.repack1.repack6.i, align 8, !tbaa !3
  br i1 %same_active_frame.i.i, label %prepare_resume.exit.i, label %do_copy.i.i

do_copy.i.i:                                      ; preds = %have_copy.i.i
  store ptr %sp.i7, ptr %active.repack1.repack10.i, align 8, !tbaa !3
  %current_below_bottom.i.i = icmp ult ptr %sp.i7, %bottom.i21.i
  %scratch_base.i.i = select i1 %current_below_bottom.i.i, ptr %sp.i7, ptr %bottom.i21.i
  %copy_sp.i.i = getelementptr i8, ptr %scratch_base.i.i, i64 -32
  %saved.i.i = load ptr, ptr %active.repack1.repack4.i, align 8, !tbaa !3
  %zero_size.i.i.i = icmp eq i64 %memcpy_size.i.i, 0
  %no_overlap.i.i.i = icmp uge ptr %sp.i7, %copy_top.i.i
  %skip.i.i.i = or i1 %zero_size.i.i.i, %no_overlap.i.i.i
  br i1 %skip.i.i.i, label %displace_range.exit.i.i, label %slow.i.i.i

slow.i.i.i:                                       ; preds = %do_copy.i.i
  tail call fastcc void @displace_range_inner(ptr nonnull %calloc, ptr %bottom.i21.i, i64 %memcpy_size.i.i, ptr %sp.i7) #31
  br label %displace_range.exit.i.i

displace_range.exit.i.i:                          ; preds = %slow.i.i.i, %do_copy.i.i
  call void @llvm.stackrestore.p0(ptr %copy_sp.i.i)
  tail call fastcc void @memcpy_preserve(ptr %bottom.i21.i, ptr %saved.i.i, i64 %memcpy_size.i.i) #24
  call void @llvm.stackrestore.p0(ptr %sp.i7)
  br label %prepare_resume.exit.i

prepare_resume.exit.i:                            ; preds = %displace_range.exit.i.i, %have_copy.i.i, %resume_go.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state) #32, !tbaa !6
  %true.i.i = tail call fastcc i1 @returns_one(), !tbaa !3
  br i1 %true.i.i, label %do_jmp.i.i, label %coro_call.exit

do_jmp.i.i:                                       ; preds = %prepare_resume.exit.i
  %active.repack1.repack3.i = getelementptr inbounds i8, ptr %calloc, i64 40
  %buf_reg.i4.i = tail call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.repack3.i) #33
  tail call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i4.i) #34
  unreachable

coro_call.exit:                                   ; preds = %prepare_resume.exit.i, %save_ip.exit.i, %dispatch.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state) #35, !tbaa !6
  %yielded_2 = load i32, ptr %exchange, align 4
  %n2 = add i32 %yielded_2, 29
  %print.i = tail call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n2) #26
  %flush.i = tail call i32 @fflush(ptr null) #27
  tail call void @free(ptr allocptr nocapture noundef nonnull %calloc) #2
  tail call void @free(ptr allocptr nocapture noundef nonnull %state) #2
  ret void
}

define internal i32 @yield_return_fn(i32 %n) personality ptr @spill_personality {
  %flag.i.i.i = alloca i1, align 1
  %local_ip_slot.i.i.i = alloca ptr, align 8
  %raw_token.i.i = alloca i8, align 1
  %current.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %state.i = load ptr, ptr %current.i, align 8, !tbaa !3
  %exchange.i = getelementptr i8, ptr %state.i, i64 28
  store i32 %n, ptr %exchange.i, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i)
  %active.i.i = getelementptr i8, ptr %current.i, i64 8
  %active_record.i.i = load ptr, ptr %active.i.i, align 8, !tbaa !3
  %sp.i.i = tail call ptr @llvm.stacksave.p0() #22
  %frame_top.i.i = tail call ptr @llvm.addressofreturnaddress.p0() #22
  %frame_top_above_sp.i.i = icmp ugt ptr %frame_top.i.i, %sp.i.i
  tail call void @llvm.assume(i1 %frame_top_above_sp.i.i)
  %buf.i1.i.i = getelementptr i8, ptr %active_record.i.i, i64 40
  %slot.i4.i.i = getelementptr i8, ptr %active_record.i.i, i64 168
  %token_fn.i.i = load ptr, ptr %slot.i4.i.i, align 8, !tbaa !3, !invariant.load !5
  %token.i.i = call nonnull ptr %token_fn.i.i(ptr nonnull %raw_token.i.i) #28
  %slot.i6.i.i = getelementptr i8, ptr %active_record.i.i, i64 176
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i, ptr %local_ip_slot.i.i.i) #29
          to label %save_ip.exit.i.i unwind label %dispatch.i.i.i

dispatch.i.i.i:                                   ; preds = %0
  %pad.i.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i, ptr nonnull %local_ip_slot.i.i.i) #30 [ "funclet"(token %pad.i.i.i) ]
  br label %save_ip.exit.i.i

save_ip.exit.i.i:                                 ; preds = %dispatch.i.i.i, %0
  %buf_ip_slot.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 48
  %ip.i.i.i = load ptr, ptr %local_ip_slot.i.i.i, align 8
  store volatile ptr %ip.i.i.i, ptr %buf_ip_slot.i.i.i, align 8, !tbaa !3
  %flag_val.i.i.i = load i1, ptr %flag.i.i.i, align 1
  store volatile i1 false, ptr %flag.i.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  br i1 %flag_val.i.i.i, label %yield.i.i, label %resume.i.i

yield.i.i:                                        ; preds = %save_ip.exit.i.i
  %fp.i.i = tail call ptr @llvm.localaddress() #22
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %token.i.i, ptr %slot.i6.i.i, align 8, !tbaa !3
  %slot_2.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 56
  store ptr %fp.i.i, ptr %buf.i1.i.i, align 8, !tbaa !3
  store ptr %sp.i.i, ptr %slot_2.i.i.i, align 8, !tbaa !3
  %copy.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 64
  %slot.i8.i.i = getelementptr i8, ptr %active_record.i.i, i64 32
  %sp.i.i.i = load ptr, ptr %slot.i8.i.i, align 8, !tbaa !3
  %same_sp.i.i = icmp eq ptr %sp.i.i.i, %sp.i.i
  br i1 %same_sp.i.i, label %same.i.i, label %slow.i.i

same.i.i:                                         ; preds = %yield.i.i
  %same_sp_token.i.i = call fastcc i64 @save_same_sp_frame(ptr nonnull %active_record.i.i, ptr %copy.i.i.i, ptr nonnull %frame_top.i.i, ptr %sp.i.i) #28, !tbaa !3
  %slot.i7.i.i = getelementptr i8, ptr %active_record.i.i, i64 184
  br label %leave_coro.i.i

slow.i.i:                                         ; preds = %yield.i.i
  call fastcc void @coro_yield_slow(ptr %sp.i.i, ptr nonnull %active_record.i.i, ptr nonnull %frame_top.i.i, ptr %copy.i.i.i, ptr %sp.i.i.i) #25, !tbaa !3
  br label %leave_coro.i.i

leave_coro.i.i:                                   ; preds = %slow.i.i, %same.i.i
  %same_token_out.i.i = phi i64 [ %same_sp_token.i.i, %same.i.i ], [ 0, %slow.i.i ]
  %same_sink_out.i.i = phi ptr [ %slot.i7.i.i, %same.i.i ], [ null, %slow.i.i ]
  %1 = load <2 x ptr>, ptr %active_record.i.i, align 8, !tbaa !3
  store <2 x ptr> %1, ptr %current.i, align 8, !tbaa !3
  %slot.i.i9.i.i = getelementptr i8, ptr %active_record.i.i, i64 152
  %bottom.i.i.i = load ptr, ptr %slot.i.i9.i.i, align 8, !tbaa !3
  %skip.i.i.i = icmp eq ptr %bottom.i.i.i, null
  br i1 %skip.i.i.i, label %restore_displaced.exit.i.i, label %copy.i10.i.i

copy.i10.i.i:                                     ; preds = %leave_coro.i.i
  call fastcc void @restore_displaced_inner(ptr nonnull %active_record.i.i) #31
  br label %restore_displaced.exit.i.i

restore_displaced.exit.i.i:                       ; preds = %copy.i10.i.i, %leave_coro.i.i
  br i1 %same_sp.i.i, label %store_token.i.i, label %jump.i.i

store_token.i.i:                                  ; preds = %restore_displaced.exit.i.i
  store i64 %same_token_out.i.i, ptr %same_sink_out.i.i, align 8, !tbaa !3
  br label %jump.i.i

jump.i.i:                                         ; preds = %store_token.i.i, %restore_displaced.exit.i.i
  %buf.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 16
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i) #32, !tbaa !6
  %buf_reg.i.i.i = call ptr asm "", "=r,0"(ptr nocapture nofree %buf.i.i.i) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i) #34
  unreachable

resume.i.i:                                       ; preds = %save_ip.exit.i.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i) #35, !tbaa !6
  %resume_token.i.i = load ptr, ptr %slot.i6.i.i, align 8, !tbaa !3
  %same_token.i.i = icmp eq ptr %resume_token.i.i, %token.i.i
  call void @llvm.assume(i1 %same_token.i.i)
  %slot.i2.i.i = getelementptr i8, ptr %active_record.i.i, i64 104
  %slot.i3.i.i = getelementptr i8, ptr %active_record.i.i, i64 112
  %copy_in_bottom_out.i.i = load ptr, ptr %slot.i2.i.i, align 8, !tbaa !3
  %copy_in_top_out.i.i = load ptr, ptr %slot.i3.i.i, align 8, !tbaa !3
  %same_bottom_out.i.i = icmp eq ptr %copy_in_bottom_out.i.i, %sp.i.i
  %same_top_out.i.i = icmp eq ptr %copy_in_top_out.i.i, %frame_top.i.i
  %same_frame_out.i.i = and i1 %same_bottom_out.i.i, %same_top_out.i.i
  %slot.i1.i.i.i.phi.trans.insert = getelementptr i8, ptr %active_record.i.i, i64 96
  br i1 %same_frame_out.i.i, label %resume.i.i.i32_coro_yield.exit_crit_edge, label %record_copy_in.i.i

resume.i.i.i32_coro_yield.exit_crit_edge:         ; preds = %resume.i.i
  %frame_size.i.i.i.pre = load i64, ptr %slot.i1.i.i.i.phi.trans.insert, align 8, !tbaa !3
  br label %i32_coro_yield.exit

record_copy_in.i.i:                               ; preds = %resume.i.i
  %top_i.i.i.i = ptrtoint ptr %frame_top.i.i to i64
  %bottom_i.i.i.i = ptrtoint ptr %sp.i.i to i64
  %size.i.i.i = sub i64 %top_i.i.i.i, %bottom_i.i.i.i
  store ptr %sp.i.i, ptr %slot.i2.i.i, align 8, !tbaa !3
  store ptr %frame_top.i.i, ptr %slot.i3.i.i, align 8, !tbaa !3
  store i64 %size.i.i.i, ptr %slot.i1.i.i.i.phi.trans.insert, align 8, !tbaa !3
  br label %i32_coro_yield.exit

i32_coro_yield.exit:                              ; preds = %resume.i.i.i32_coro_yield.exit_crit_edge, %record_copy_in.i.i
  %frame_size.i.i.i = phi i64 [ %frame_size.i.i.i.pre, %resume.i.i.i32_coro_yield.exit_crit_edge ], [ %size.i.i.i, %record_copy_in.i.i ]
  %copy.i.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 64
  %size_slot.i.i.i = getelementptr i8, ptr %active_record.i.i, i64 72
  %size.i11.i.i = load i64, ptr %size_slot.i.i.i, align 8, !tbaa !3
  %slot.i.i12.i.i = getelementptr i8, ptr %active_record.i.i, i64 88
  %top_sp.i.i.i = load ptr, ptr %slot.i.i12.i.i, align 8, !tbaa !3
  %copy_rest_token.i.i.i = call fastcc i64 @copy_rest_inner(ptr nonnull %active_record.i.i) #28 [ "copy_rest"(ptr %copy.i.i.i.i, ptr %top_sp.i.i.i, i64 %frame_size.i.i.i, i64 %size.i11.i.i) ]
  store i64 %copy_rest_token.i.i.i, ptr @sink, align 8, !tbaa !0
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i)
  %resume_value.i = load i32, ptr %exchange.i, align 4
  ret i32 %resume_value.i
}

define range(i32 0, 2) i32 @main() local_unnamed_addr personality ptr @spill_personality {
  %flag.i.i.i.i.i = alloca i1, align 1
  %local_ip_slot.i.i.i.i.i = alloca ptr, align 8
  %raw_token.i.i.i.i = alloca i8, align 1
  %flag.i.i2.i = alloca i1, align 1
  %local_ip_slot.i.i3.i = alloca ptr, align 8
  %flag.i.i.i1 = alloca i1, align 1
  %local_ip_slot.i.i.i2 = alloca ptr, align 8
  %flag.i.i4.i = alloca i1, align 1
  %local_ip_slot.i.i5.i = alloca ptr, align 8
  %flag.i.i.i = alloca i1, align 1
  %local_ip_slot.i.i.i = alloca ptr, align 8
  %state.i = tail call noalias dereferenceable_or_null(32) ptr @malloc(i64 noundef 32) #1
  %calloc.i = tail call dereferenceable_or_null(192) ptr @calloc(i64 1, i64 192)
  %1 = getelementptr inbounds i8, ptr %state.i, i64 16
  store i64 0, ptr %1, align 8
  %active.repack1.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 16
  %active.repack1.repack16.i.i = getelementptr i8, ptr %calloc.i, i64 24
  %active.repack1.repack17.i.i = getelementptr i8, ptr %calloc.i, i64 32
  %active.repack1.repack3.repack19.i.i = getelementptr i8, ptr %calloc.i, i64 56
  %active.repack1.repack4.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 64
  %active.repack1.repack4.repack20.i.i = getelementptr i8, ptr %calloc.i, i64 72
  %active.repack1.repack5.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 88
  %active.repack1.repack6.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 96
  %active.repack1.repack7.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 104
  %active.repack1.repack8.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 112
  %active.repack1.repack10.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 144
  %active.repack1.repack11.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 152
  %active.repack1.repack13.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 168
  %active.repack1.repack14.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 176
  %slot.i.i.i = getelementptr i8, ptr %state.i, i64 8
  %seed_addr.i.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @resume_seed) #22
  %seed.i.i = load ptr, ptr %seed_addr.i.i, align 8, !tbaa !3
  store ptr @passthru_fn, ptr %state.i, align 8
  store ptr @i32_i32_tramp, ptr %slot.i.i.i, align 8
  store ptr @token_identity, ptr %active.repack1.repack13.i.i, align 8, !tbaa !3
  store ptr %seed.i.i, ptr %active.repack1.repack14.i.i, align 8, !tbaa !3
  %args.i = getelementptr i8, ptr %state.i, i64 24
  store i32 5, ptr %args.i, align 4
  %exchange.i = getelementptr i8, ptr %state.i, i64 28
  %sp.i7.i = tail call ptr @llvm.stacksave.p0() #22
  %fp.i8.i = tail call ptr @llvm.localaddress() #22
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i4.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i5.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i4.i, ptr %local_ip_slot.i.i5.i) #29
          to label %save_ip.exit.i11.i unwind label %dispatch.i.i9.i

dispatch.i.i9.i:                                  ; preds = %0
  %pad.i.i10.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i4.i, ptr nonnull %local_ip_slot.i.i5.i) #30 [ "funclet"(token %pad.i.i10.i) ]
  br label %save_ip.exit.i11.i

save_ip.exit.i11.i:                               ; preds = %dispatch.i.i9.i, %0
  %ip.i.i13.i = load ptr, ptr %local_ip_slot.i.i5.i, align 8
  store volatile ptr %ip.i.i13.i, ptr %active.repack1.repack16.i.i, align 8, !tbaa !3
  %flag_val.i.i14.i = load i1, ptr %flag.i.i4.i, align 1
  store volatile i1 false, ptr %flag.i.i4.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i4.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i5.i)
  store ptr %fp.i8.i, ptr %active.repack1.i.i, align 8, !tbaa !3
  store ptr %sp.i7.i, ptr %active.repack1.repack17.i.i, align 8, !tbaa !3
  store i1 true, ptr %1, align 1
  br i1 %flag_val.i.i14.i, label %start.i.i, label %coro_call.exit72.i

start.i.i:                                        ; preds = %save_ip.exit.i11.i
  %current_start.i.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %active_slot.i11.i.i = getelementptr i8, ptr %current_start.i.i, i64 8
  %2 = load <2 x ptr>, ptr %current_start.i.i, align 8, !tbaa !3
  %3 = extractelement <2 x ptr> %2, i64 1
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %3, ptr %calloc.i) ]
  store <2 x ptr> %2, ptr %calloc.i, align 8, !tbaa !3
  store ptr %calloc.i, ptr %active_slot.i11.i.i, align 8, !tbaa !3
  store ptr %state.i, ptr %current_start.i.i, align 8, !tbaa !3
  %result.i73.i = tail call i32 @yielding_fn(i32 5)
  store i32 %result.i73.i, ptr %exchange.i, align 4
  %active_record.i.i.i = load ptr, ptr %active_slot.i11.i.i, align 8, !tbaa !3
  %4 = load <2 x ptr>, ptr %active_record.i.i.i, align 8, !tbaa !3
  store <2 x ptr> %4, ptr %current_start.i.i, align 8, !tbaa !3
  %slot.i8.i.i = getelementptr i8, ptr %state.i, i64 17
  store i1 true, ptr %slot.i8.i.i, align 1
  %bottom.i.i.i = load ptr, ptr %active.repack1.repack11.i.i, align 8, !tbaa !3
  %skip.i.i.i = icmp eq ptr %bottom.i.i.i, null
  br i1 %skip.i.i.i, label %restore_displaced.exit.i.i, label %copy.i.i.i

copy.i.i.i:                                       ; preds = %start.i.i
  tail call fastcc void @restore_displaced_inner(ptr nonnull %calloc.i) #31
  br label %restore_displaced.exit.i.i

restore_displaced.exit.i.i:                       ; preds = %copy.i.i.i, %start.i.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i) #32, !tbaa !6
  %true.i1.i.i = tail call fastcc i1 @returns_one(), !tbaa !3
  br i1 %true.i1.i.i, label %do_jmp.i2.i.i, label %longjmp.exit3.i.i

do_jmp.i2.i.i:                                    ; preds = %restore_displaced.exit.i.i
  %buf_reg.i.i.i = tail call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.i.i) #33
  tail call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i) #34
  unreachable

longjmp.exit3.i.i:                                ; preds = %restore_displaced.exit.i.i
  store i1 false, ptr %slot.i8.i.i, align 1
  br label %coro_call.exit72.i

coro_call.exit72.i:                               ; preds = %longjmp.exit3.i.i, %save_ip.exit.i11.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i) #35, !tbaa !6
  %yielded_1.i = load i32, ptr %exchange.i, align 4
  %n1.i = add i32 %yielded_1.i, 10
  %print.i1.i = tail call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n1.i) #26
  %flush.i2.i = tail call i32 @fflush(ptr null) #27
  store i32 1, ptr %exchange.i, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i, ptr %local_ip_slot.i.i.i) #29
          to label %save_ip.exit.i.i unwind label %dispatch.i.i.i

dispatch.i.i.i:                                   ; preds = %coro_call.exit72.i
  %pad.i.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i, ptr nonnull %local_ip_slot.i.i.i) #30 [ "funclet"(token %pad.i.i.i) ]
  br label %save_ip.exit.i.i

save_ip.exit.i.i:                                 ; preds = %dispatch.i.i.i, %coro_call.exit72.i
  %ip.i.i.i = load ptr, ptr %local_ip_slot.i.i.i, align 8
  store volatile ptr %ip.i.i.i, ptr %active.repack1.repack16.i.i, align 8, !tbaa !3
  %flag_val.i.i.i = load i1, ptr %flag.i.i.i, align 1
  store volatile i1 false, ptr %flag.i.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i)
  store ptr %fp.i8.i, ptr %active.repack1.i.i, align 8, !tbaa !3
  store ptr %sp.i7.i, ptr %active.repack1.repack17.i.i, align 8, !tbaa !3
  store i1 true, ptr %1, align 1
  br i1 %flag_val.i.i.i, label %dispatch.i.i, label %calling_fn.exit

dispatch.i.i:                                     ; preds = %save_ip.exit.i.i
  %slot.i7.i.i = getelementptr i8, ptr %state.i, i64 17
  %done.i.i = load i1, ptr %slot.i7.i.i, align 1
  br i1 %done.i.i, label %calling_fn.exit, label %resume_go.i.i

resume_go.i.i:                                    ; preds = %dispatch.i.i
  %current_resume.i.i = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %active_slot.i.i.i = getelementptr i8, ptr %current_resume.i.i, i64 8
  %5 = load <2 x ptr>, ptr %current_resume.i.i, align 8, !tbaa !3
  %6 = extractelement <2 x ptr> %5, i64 1
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %6, ptr %calloc.i) ]
  store <2 x ptr> %5, ptr %calloc.i, align 8, !tbaa !3
  store ptr %calloc.i, ptr %active_slot.i.i.i, align 8, !tbaa !3
  store ptr %state.i, ptr %current_resume.i.i, align 8, !tbaa !3
  %size.i.i.i = load i64, ptr %active.repack1.repack4.repack20.i.i, align 8, !tbaa !3
  %top_sp.i.i.i = load ptr, ptr %active.repack1.repack5.i.i, align 8, !tbaa !3
  %negative_size.i.i.i = sub i64 0, %size.i.i.i
  %bottom.i21.i.i = getelementptr i8, ptr %top_sp.i.i.i, i64 %negative_size.i.i.i
  %zero_size.i.i.i = icmp eq i64 %size.i.i.i, 0
  br i1 %zero_size.i.i.i, label %prepare_resume.exit.i.i, label %have_copy.i.i.i

have_copy.i.i.i:                                  ; preds = %resume_go.i.i
  %frame_size.i.i.i = load i64, ptr %active.repack1.repack6.i.i, align 8, !tbaa !3
  %same_active_frame.i.i.i = icmp eq ptr %sp.i7.i, %bottom.i21.i.i
  %zero_frame.i.i.i = icmp eq i64 %frame_size.i.i.i, 0
  store ptr %bottom.i21.i.i, ptr %active.repack1.repack3.repack19.i.i, align 8, !tbaa !3
  %7 = tail call i64 @llvm.umin.i64(i64 %frame_size.i.i.i, i64 %size.i.i.i)
  %memcpy_size.i.i.i = select i1 %zero_frame.i.i.i, i64 %size.i.i.i, i64 %7
  %copy_top.i.i.i = getelementptr i8, ptr %bottom.i21.i.i, i64 %memcpy_size.i.i.i
  store ptr %bottom.i21.i.i, ptr %active.repack1.repack7.i.i, align 8, !tbaa !3
  store ptr %copy_top.i.i.i, ptr %active.repack1.repack8.i.i, align 8, !tbaa !3
  store i64 %memcpy_size.i.i.i, ptr %active.repack1.repack6.i.i, align 8, !tbaa !3
  br i1 %same_active_frame.i.i.i, label %prepare_resume.exit.i.i, label %do_copy.i.i.i

do_copy.i.i.i:                                    ; preds = %have_copy.i.i.i
  store ptr %sp.i7.i, ptr %active.repack1.repack10.i.i, align 8, !tbaa !3
  %current_below_bottom.i.i.i = icmp ult ptr %sp.i7.i, %bottom.i21.i.i
  %scratch_base.i.i.i = select i1 %current_below_bottom.i.i.i, ptr %sp.i7.i, ptr %bottom.i21.i.i
  %copy_sp.i.i.i = getelementptr i8, ptr %scratch_base.i.i.i, i64 -32
  %saved.i.i.i = load ptr, ptr %active.repack1.repack4.i.i, align 8, !tbaa !3
  %zero_size.i.i.i.i = icmp eq i64 %memcpy_size.i.i.i, 0
  %no_overlap.i.i.i.i = icmp uge ptr %sp.i7.i, %copy_top.i.i.i
  %skip.i.i.i.i = or i1 %zero_size.i.i.i.i, %no_overlap.i.i.i.i
  br i1 %skip.i.i.i.i, label %displace_range.exit.i.i.i, label %slow.i.i.i.i

slow.i.i.i.i:                                     ; preds = %do_copy.i.i.i
  tail call fastcc void @displace_range_inner(ptr nonnull %calloc.i, ptr %bottom.i21.i.i, i64 %memcpy_size.i.i.i, ptr %sp.i7.i) #31
  br label %displace_range.exit.i.i.i

displace_range.exit.i.i.i:                        ; preds = %slow.i.i.i.i, %do_copy.i.i.i
  call void @llvm.stackrestore.p0(ptr %copy_sp.i.i.i)
  tail call fastcc void @memcpy_preserve(ptr %bottom.i21.i.i, ptr %saved.i.i.i, i64 %memcpy_size.i.i.i) #24
  call void @llvm.stackrestore.p0(ptr %sp.i7.i)
  br label %prepare_resume.exit.i.i

prepare_resume.exit.i.i:                          ; preds = %displace_range.exit.i.i.i, %have_copy.i.i.i, %resume_go.i.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i) #32, !tbaa !6
  %true.i.i.i = tail call fastcc i1 @returns_one(), !tbaa !3
  br i1 %true.i.i.i, label %do_jmp.i.i.i, label %calling_fn.exit

do_jmp.i.i.i:                                     ; preds = %prepare_resume.exit.i.i
  %active.repack1.repack3.i.i = getelementptr inbounds i8, ptr %calloc.i, i64 40
  %buf_reg.i4.i.i = tail call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.repack3.i.i) #33
  tail call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i4.i.i) #34
  unreachable

calling_fn.exit:                                  ; preds = %save_ip.exit.i.i, %dispatch.i.i, %prepare_resume.exit.i.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i) #35, !tbaa !6
  %yielded_2.i = load i32, ptr %exchange.i, align 4
  %n2.i = add i32 %yielded_2.i, 29
  %print.i.i = tail call i32 (ptr, ...) @printf(ptr nonnull dereferenceable(1) @print_i32_fmt, i32 %n2.i) #26
  %flush.i.i = tail call i32 @fflush(ptr null) #27
  tail call void @free(ptr allocptr nocapture noundef nonnull %calloc.i) #2
  tail call void @free(ptr allocptr nocapture noundef nonnull %state.i) #2
  %state.i3 = tail call noalias dereferenceable_or_null(32) ptr @malloc(i64 noundef 32) #1
  %calloc.i4 = tail call dereferenceable_or_null(192) ptr @calloc(i64 1, i64 192)
  %8 = getelementptr inbounds i8, ptr %state.i3, i64 16
  store i64 0, ptr %8, align 8
  %active.repack1.i.i6 = getelementptr i8, ptr %calloc.i4, i64 16
  %active.repack1.repack16.i.i7 = getelementptr i8, ptr %calloc.i4, i64 24
  %active.repack1.repack17.i.i8 = getelementptr i8, ptr %calloc.i4, i64 32
  %active.repack1.repack4.i.i9 = getelementptr i8, ptr %calloc.i4, i64 64
  %active.repack1.repack6.i.i10 = getelementptr i8, ptr %calloc.i4, i64 96
  %active.repack1.repack7.i.i11 = getelementptr i8, ptr %calloc.i4, i64 104
  %active.repack1.repack8.i.i12 = getelementptr i8, ptr %calloc.i4, i64 112
  %active.repack1.repack13.i.i13 = getelementptr inbounds i8, ptr %calloc.i4, i64 168
  %active.repack1.repack14.i.i14 = getelementptr inbounds i8, ptr %calloc.i4, i64 176
  %slot.i.i.i15 = getelementptr i8, ptr %state.i3, i64 8
  %seed.i.i17 = load ptr, ptr %seed_addr.i.i, align 8, !tbaa !3
  store ptr @yield_return_fn, ptr %state.i3, align 8
  store ptr @i32_i32_tramp, ptr %slot.i.i.i15, align 8
  store ptr @token_identity, ptr %active.repack1.repack13.i.i13, align 8, !tbaa !3
  store ptr %seed.i.i17, ptr %active.repack1.repack14.i.i14, align 8, !tbaa !3
  %args.i18 = getelementptr i8, ptr %state.i3, i64 24
  store i32 8, ptr %args.i18, align 4
  %exchange.i19 = getelementptr i8, ptr %state.i3, i64 28
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i2.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i3.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i2.i, ptr %local_ip_slot.i.i3.i) #29
          to label %save_ip.exit.i9.i unwind label %dispatch.i.i7.i

dispatch.i.i7.i:                                  ; preds = %calling_fn.exit
  %pad.i.i8.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i2.i, ptr nonnull %local_ip_slot.i.i3.i) #30 [ "funclet"(token %pad.i.i8.i) ]
  br label %save_ip.exit.i9.i

save_ip.exit.i9.i:                                ; preds = %dispatch.i.i7.i, %calling_fn.exit
  %ip.i.i11.i = load ptr, ptr %local_ip_slot.i.i3.i, align 8
  store volatile ptr %ip.i.i11.i, ptr %active.repack1.repack16.i.i7, align 8, !tbaa !3
  %flag_val.i.i12.i = load i1, ptr %flag.i.i2.i, align 1
  store volatile i1 false, ptr %flag.i.i2.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i2.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i3.i)
  store ptr %fp.i8.i, ptr %active.repack1.i.i6, align 8, !tbaa !3
  store ptr %sp.i7.i, ptr %active.repack1.repack17.i.i8, align 8, !tbaa !3
  store i1 true, ptr %8, align 1
  br i1 %flag_val.i.i12.i, label %start.i.i37, label %coro_call.exit70.i

start.i.i37:                                      ; preds = %save_ip.exit.i9.i
  %current_start.i.i38 = tail call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %9 = load <2 x ptr>, ptr %current_start.i.i38, align 8, !tbaa !3
  %10 = extractelement <2 x ptr> %9, i64 1
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %10, ptr %calloc.i4) ]
  store <2 x ptr> %9, ptr %calloc.i4, align 8, !tbaa !3
  store i32 8, ptr %exchange.i19, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %raw_token.i.i.i.i)
  %frame_top.i.i.i.i = tail call ptr @llvm.addressofreturnaddress.p0() #22
  %frame_top_above_sp.i.i.i.i = icmp ugt ptr %frame_top.i.i.i.i, %sp.i7.i
  tail call void @llvm.assume(i1 %frame_top_above_sp.i.i.i.i)
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i.i.i)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i.i.i)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i.i.i, ptr %local_ip_slot.i.i.i.i.i) #29
          to label %save_ip.exit.i.i.i.i unwind label %dispatch.i.i.i.i.i

dispatch.i.i.i.i.i:                               ; preds = %start.i.i37
  %pad.i.i.i.i.i = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i.i.i, ptr nonnull %local_ip_slot.i.i.i.i.i) #30 [ "funclet"(token %pad.i.i.i.i.i) ]
  br label %save_ip.exit.i.i.i.i

save_ip.exit.i.i.i.i:                             ; preds = %dispatch.i.i.i.i.i, %start.i.i37
  %buf_ip_slot.i.i.i.i.i = getelementptr i8, ptr %calloc.i4, i64 48
  %ip.i.i.i.i.i = load ptr, ptr %local_ip_slot.i.i.i.i.i, align 8
  store volatile ptr %ip.i.i.i.i.i, ptr %buf_ip_slot.i.i.i.i.i, align 8, !tbaa !3
  %flag_val.i.i.i.i.i = load i1, ptr %flag.i.i.i.i.i, align 1
  store volatile i1 false, ptr %flag.i.i.i.i.i, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i.i.i)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i.i.i)
  br i1 %flag_val.i.i.i.i.i, label %jump.i.i.i.i, label %restore_displaced.exit.i.i42

jump.i.i.i.i:                                     ; preds = %save_ip.exit.i.i.i.i
  %buf.i1.i.i.i.i = getelementptr i8, ptr %calloc.i4, i64 40
  %active.repack1.repack3.repack19.i.i48 = getelementptr i8, ptr %calloc.i4, i64 56
  store i64 0, ptr @sink, align 8, !tbaa !0
  store ptr %raw_token.i.i.i.i, ptr %active.repack1.repack14.i.i14, align 8, !tbaa !3
  store ptr %fp.i8.i, ptr %buf.i1.i.i.i.i, align 8, !tbaa !3
  store ptr %sp.i7.i, ptr %active.repack1.repack3.repack19.i.i48, align 8, !tbaa !3
  %slot.i7.i.i.i.i = getelementptr i8, ptr %calloc.i4, i64 184
  %same_sp_token.i.i.i.i = call fastcc i64 @save_same_sp_frame(ptr nonnull %calloc.i4, ptr %active.repack1.repack4.i.i9, ptr nonnull %frame_top.i.i.i.i, ptr %sp.i7.i) #28, !tbaa !3
  store i64 %same_sp_token.i.i.i.i, ptr %slot.i7.i.i.i.i, align 8, !tbaa !3
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i3) #32, !tbaa !6
  %buf_reg.i.i.i.i.i = call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.i.i6) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i.i.i) #34
  unreachable

restore_displaced.exit.i.i42:                     ; preds = %save_ip.exit.i.i.i.i
  tail call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i3) #35, !tbaa !6
  %same_token.i.i.i.i = icmp eq ptr %seed.i.i17, %raw_token.i.i.i.i
  call void @llvm.assume(i1 %same_token.i.i.i.i)
  %top_i.i.i.i.i.i = ptrtoint ptr %frame_top.i.i.i.i to i64
  %bottom_i.i.i.i.i.i = ptrtoint ptr %sp.i7.i to i64
  %size.i.i.i.i.i = sub i64 %top_i.i.i.i.i.i, %bottom_i.i.i.i.i.i
  store ptr %sp.i7.i, ptr %active.repack1.repack7.i.i11, align 8, !tbaa !3
  store ptr %frame_top.i.i.i.i, ptr %active.repack1.repack8.i.i12, align 8, !tbaa !3
  store i64 %size.i.i.i.i.i, ptr %active.repack1.repack6.i.i10, align 8, !tbaa !3
  %copy_rest_token.i.i.i.i.i = call fastcc i64 @copy_rest_inner(ptr nonnull %calloc.i4) #28 [ "copy_rest"(ptr %active.repack1.repack4.i.i9, ptr null, i64 %size.i.i.i.i.i, i64 0) ]
  store i64 %copy_rest_token.i.i.i.i.i, ptr @sink, align 8, !tbaa !0
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %raw_token.i.i.i.i)
  %slot.i8.i.i43 = getelementptr i8, ptr %state.i3, i64 17
  store i1 true, ptr %slot.i8.i.i43, align 1
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i3) #32, !tbaa !6
  %true.i1.i.i44 = call fastcc i1 @returns_one(), !tbaa !3
  br i1 %true.i1.i.i44, label %do_jmp.i2.i.i46, label %longjmp.exit3.i.i45

do_jmp.i2.i.i46:                                  ; preds = %restore_displaced.exit.i.i42
  %buf_reg.i.i.i47 = call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.i.i6) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i.i.i47) #34
  unreachable

longjmp.exit3.i.i45:                              ; preds = %restore_displaced.exit.i.i42
  store i1 false, ptr %slot.i8.i.i43, align 1
  br label %coro_call.exit70.i

coro_call.exit70.i:                               ; preds = %longjmp.exit3.i.i45, %save_ip.exit.i9.i
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i3) #35, !tbaa !6
  %yielded.i = load i32, ptr %exchange.i19, align 4
  store i32 9, ptr %exchange.i19, align 4
  call void @llvm.lifetime.start.p0(i64 1, ptr nonnull %flag.i.i.i1)
  call void @llvm.lifetime.start.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i2)
  invoke fastcc void @save_ip_inner(ptr %flag.i.i.i1, ptr %local_ip_slot.i.i.i2) #29
          to label %save_ip.exit.i.i22 unwind label %dispatch.i.i.i20

dispatch.i.i.i20:                                 ; preds = %coro_call.exit70.i
  %pad.i.i.i21 = cleanuppad within none []
  call void asm "", "r,r"(ptr nonnull %flag.i.i.i1, ptr nonnull %local_ip_slot.i.i.i2) #30 [ "funclet"(token %pad.i.i.i21) ]
  br label %save_ip.exit.i.i22

save_ip.exit.i.i22:                               ; preds = %dispatch.i.i.i20, %coro_call.exit70.i
  %ip.i.i.i23 = load ptr, ptr %local_ip_slot.i.i.i2, align 8
  store volatile ptr %ip.i.i.i23, ptr %active.repack1.repack16.i.i7, align 8, !tbaa !3
  %flag_val.i.i.i24 = load i1, ptr %flag.i.i.i1, align 1
  store volatile i1 false, ptr %flag.i.i.i1, align 1
  call void @llvm.lifetime.end.p0(i64 1, ptr nonnull %flag.i.i.i1)
  call void @llvm.lifetime.end.p0(i64 8, ptr nonnull %local_ip_slot.i.i.i2)
  store ptr %fp.i8.i, ptr %active.repack1.i.i6, align 8, !tbaa !3
  store ptr %sp.i7.i, ptr %active.repack1.repack17.i.i8, align 8, !tbaa !3
  store i1 true, ptr %8, align 1
  br i1 %flag_val.i.i.i24, label %dispatch.i.i25, label %exchange_result_probe.exit

dispatch.i.i25:                                   ; preds = %save_ip.exit.i.i22
  %slot.i7.i.i26 = getelementptr i8, ptr %state.i3, i64 17
  %done.i.i27 = load i1, ptr %slot.i7.i.i26, align 1
  br i1 %done.i.i27, label %exchange_result_probe.exit, label %prepare_resume.exit.i.i28

prepare_resume.exit.i.i28:                        ; preds = %dispatch.i.i25
  %current_resume.i.i29 = call align 8 ptr @llvm.threadlocal.address.p0(ptr @current_coroutine) #22
  %active_slot.i.i.i30 = getelementptr i8, ptr %current_resume.i.i29, i64 8
  %11 = load <2 x ptr>, ptr %current_resume.i.i29, align 8, !tbaa !3
  %12 = extractelement <2 x ptr> %11, i64 1
  call void @llvm.assume(i1 true) [ "separate_storage"(ptr %12, ptr %calloc.i4) ]
  store <2 x ptr> %11, ptr %calloc.i4, align 8, !tbaa !3
  store ptr %calloc.i4, ptr %active_slot.i.i.i30, align 8, !tbaa !3
  store ptr %state.i3, ptr %current_resume.i.i29, align 8, !tbaa !3
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i3) #32, !tbaa !6
  %true.i.i.i33 = call fastcc i1 @returns_one(), !tbaa !3
  br i1 %true.i.i.i33, label %do_jmp.i.i.i34, label %exchange_result_probe.exit

do_jmp.i.i.i34:                                   ; preds = %prepare_resume.exit.i.i28
  %active.repack1.repack3.i.i35 = getelementptr inbounds i8, ptr %calloc.i4, i64 40
  %buf_reg.i4.i.i36 = call ptr asm "", "=r,0"(ptr nocapture nofree nonnull %active.repack1.repack3.i.i35) #33
  call void @llvm.eh.sjlj.longjmp(ptr nocapture readonly dereferenceable(24) %buf_reg.i4.i.i36) #34
  unreachable

exchange_result_probe.exit:                       ; preds = %save_ip.exit.i.i22, %dispatch.i.i25, %prepare_resume.exit.i.i28
  %yielded_ok.i = icmp eq i32 %yielded.i, 8
  call void asm sideeffect "", "r,~{memory}"(ptr nonnull %state.i3) #35, !tbaa !6
  store i1 true, ptr %8, align 1
  %result.i = load i32, ptr %exchange.i19, align 4
  %result_ok.i = icmp eq i32 %result.i, 9
  %done_slot.i = getelementptr i8, ptr %state.i3, i64 17
  %done.i = load i1, ptr %done_slot.i, align 1
  %values_ok.i = and i1 %yielded_ok.i, %result_ok.i
  %ok.i = and i1 %done.i, %values_ok.i
  %failed.i = xor i1 %ok.i, true
  %status.i = zext i1 %failed.i to i32
  call void @free(ptr allocptr nocapture noundef nonnull %calloc.i4) #2
  call void @free(ptr allocptr nocapture noundef nonnull %state.i3) #2
  ret i32 %status.i
}

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn memory(none)
declare ptr @llvm.addressofreturnaddress.p0() #3

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn
declare ptr @llvm.stacksave.p0() #16

; Function Attrs: mustprogress nocallback nofree nosync nounwind willreturn
declare void @llvm.stackrestore.p0(ptr) #16

; Function Attrs: mustprogress nocallback nofree nosync nounwind speculatable willreturn memory(none)
declare nonnull ptr @llvm.threadlocal.address.p0(ptr nonnull) #17

; Function Attrs: nocallback nofree nosync nounwind speculatable willreturn memory(none)
declare i64 @llvm.umin.i64(i64, i64) #18

; Function Attrs: nocallback nofree nosync nounwind willreturn memory(argmem: readwrite)
declare void @llvm.lifetime.start.p0(i64 immarg, ptr nocapture) #19

; Function Attrs: nocallback nofree nosync nounwind willreturn memory(argmem: readwrite)
declare void @llvm.lifetime.end.p0(i64 immarg, ptr nocapture) #19

; Function Attrs: nocallback nofree nounwind willreturn memory(argmem: write)
declare void @llvm.memset.p0.i64(ptr nocapture writeonly, i8, i64, i1 immarg) #20

; Function Attrs: nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0,1) memory(inaccessiblemem: readwrite)
declare noalias noundef ptr @calloc(i64 noundef, i64 noundef) local_unnamed_addr #21

attributes #0 = { nofree nounwind }
attributes #1 = { mustprogress nofree nounwind willreturn allockind("alloc,uninitialized") allocsize(0) memory(inaccessiblemem: readwrite) "alloc-family"="malloc" }
attributes #2 = { mustprogress nounwind willreturn allockind("free") memory(argmem: readwrite, inaccessiblemem: readwrite) "alloc-family"="malloc" }
attributes #3 = { mustprogress nocallback nofree nosync nounwind willreturn memory(none) }
attributes #4 = { mustprogress nocallback nofree nounwind willreturn memory(argmem: readwrite) }
attributes #5 = { noreturn nounwind }
attributes #6 = { mustprogress nocallback nofree nosync nounwind willreturn memory(inaccessiblemem: write) }
attributes #7 = { mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: none, inaccessiblemem: none) }
attributes #8 = { mustprogress nofree noinline norecurse nosync nounwind willreturn memory(read, argmem: none, inaccessiblemem: none) }
attributes #9 = { alwaysinline mustprogress nofree norecurse nosync nounwind willreturn memory(none) }
attributes #10 = { mustprogress noinline willreturn memory(argmem: write) }
attributes #11 = { alwaysinline mustprogress nofree nounwind willreturn memory(readwrite, argmem: none) }
attributes #12 = { alwaysinline mustprogress nounwind willreturn }
attributes #13 = { mustprogress nofree noinline nounwind willreturn memory(argmem: readwrite) }
attributes #14 = { mustprogress nofree noinline nosync nounwind willreturn memory(none) }
attributes #15 = { mustprogress nofree noinline norecurse nosync nounwind willreturn memory(argmem: readwrite) }
attributes #16 = { mustprogress nocallback nofree nosync nounwind willreturn }
attributes #17 = { mustprogress nocallback nofree nosync nounwind speculatable willreturn memory(none) }
attributes #18 = { nocallback nofree nosync nounwind speculatable willreturn memory(none) }
attributes #19 = { nocallback nofree nosync nounwind willreturn memory(argmem: readwrite) }
attributes #20 = { nocallback nofree nounwind willreturn memory(argmem: write) }
attributes #21 = { nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0,1) memory(inaccessiblemem: readwrite) "alloc-family"="malloc" }
attributes #22 = { memory(none) }
attributes #23 = { nounwind memory(argmem: readwrite) }
attributes #24 = { memory(argmem: readwrite) }
attributes #25 = { nounwind willreturn memory(argmem: readwrite) }
attributes #26 = { mustprogress nocallback nofree nounwind willreturn memory(argmem: read, inaccessiblemem: readwrite) }
attributes #27 = { mustprogress nocallback nofree nounwind willreturn memory(inaccessiblemem: readwrite) }
attributes #28 = { nounwind willreturn memory(none) }
attributes #29 = { willreturn memory(argmem: write) }
attributes #30 = { nounwind memory(none) }
attributes #31 = { willreturn memory(argmem: readwrite) }
attributes #32 = { nounwind memory(read) }
attributes #33 = { nomerge nounwind }
attributes #34 = { noreturn nounwind memory(argmem: read, inaccessiblemem: readwrite) }
attributes #35 = { nounwind memory(readwrite) }

!0 = !{!1, !1, i64 0}
!1 = !{!"sink", !2}
!2 = !{!"coroutine memory"}
!3 = !{!4, !4, i64 0}
!4 = !{!"private", !2}
!5 = !{}
!6 = !{!7, !7, i64 0}
!7 = !{!"program", !2}
