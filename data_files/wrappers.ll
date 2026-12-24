source_filename = "WrappersModule"

; These available_externally definitions are inlined into each compiled module.
; Keep the boxing and subtype operations in step with the runtime in utils.ll.

@__global_argc = external global i32
@__global_argv = external global ptr

declare ptr @llvm.threadlocal.address(ptr) speculatable memory(none) willreturn nounwind

@current_ptr = external dso_local thread_local global ptr
@committed_ptr = external dso_local thread_local global ptr

declare noalias ptr @Allocate(ptr, i64) allocsize(1)
declare i32 @RegionId(ptr)

declare noalias ptr @bump_malloc_wrapper(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) memory(none, argmem: readwrite, inaccessiblemem: readwrite) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
declare noalias ptr @AllocateType(ptr, i64, ptr, ptr) noinline mustprogress nofree nounwind willreturn allockind("alloc") memory(argmem: readwrite, inaccessiblemem: readwrite)

define available_externally noalias ptr @new_type(ptr %head, i64 %bytes) alwaysinline mustprogress nofree nounwind willreturn allockind("alloc") {
  %current = call ptr @llvm.threadlocal.address(ptr @current_ptr) memory(none) willreturn nounwind
  %committed = call ptr @llvm.threadlocal.address(ptr @committed_ptr) memory(none) willreturn nounwind
  %result = call noalias ptr @AllocateType(ptr %head, i64 %bytes, ptr %current, ptr %committed)
  ret ptr %result
}

define available_externally i32 @argc() alwaysinline {
  %argc = load i32, ptr @__global_argc
  ret i32 %argc
}

define available_externally { ptr } @argv() alwaysinline {
  %argv = load ptr, ptr @__global_argv
  %result = insertvalue { ptr } poison, ptr %argv, 0
  ret { ptr } %result
}

define available_externally ptr @adjust_trampoline(ptr %tramp) alwaysinline {
  %ret = call ptr @llvm.adjust.trampoline(ptr %tramp) mustprogress nocallback nofree nosync nounwind willreturn memory(argmem: read)
  ret ptr %ret
}

define available_externally noalias ptr @bump_malloc(i64 noundef %size) alwaysinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
  %current_ptr = call ptr @llvm.threadlocal.address(ptr @current_ptr) memory(none) willreturn nounwind
  %committed_ptr = call ptr @llvm.threadlocal.address(ptr @committed_ptr) memory(none) willreturn nounwind
  %result = call noalias ptr @bump_malloc_wrapper(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) memory(none, argmem: readwrite, inaccessiblemem: readwrite) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
  ret ptr %result
}

; Tuples up to sixteen bytes fit alongside the tag and region ID.
define available_externally ptr @TupleBoxStorage(ptr %box, i64 %bytes, ptr %region) alwaysinline {
entry:
  %payload = getelementptr ptr, ptr %box, i64 1
  %id_slot = getelementptr i32, ptr %box, i64 7
  %small = icmp ule i64 %bytes, 16
  br i1 %small, label %inline, label %allocate
inline:
  store i32 0, ptr %id_slot
  ret ptr %payload
allocate:
  %unscoped = icmp eq ptr %region, null
  br i1 %unscoped, label %bump, label %scoped
bump:
  %fresh = call ptr @bump_malloc(i64 %bytes)
  br label %indirect
scoped:
  %owned = call ptr @Allocate(ptr %region, i64 %bytes)
  %id = call i32 @RegionId(ptr %region)
  br label %indirect
indirect:
  %data = phi ptr [ %fresh, %bump ], [ %owned, %scoped ]
  %owner = phi i32 [ 0, %bump ], [ %id, %scoped ]
  store ptr %data, ptr %payload
  store i32 %owner, ptr %id_slot
  ret ptr %data
}

define available_externally ptr @TupleData(ptr %box, i64 %bytes) alwaysinline {
  %payload = getelementptr ptr, ptr %box, i64 1
  %small = icmp ule i64 %bytes, 16
  br i1 %small, label %inline, label %indirect
inline:
  ret ptr %payload
indirect:
  %data = load ptr, ptr %payload
  ret ptr %data
}

define available_externally i1 @subtype_test_wrapper(ptr %f, i64 %tbl_size, i64 %hash_coef, i64 %cand_id, i64 %candidate, ptr %supertype_tbl) alwaysinline mustprogress nofree norecurse nosync nounwind speculatable willreturn memory(argmem: read) {
  %result = call i1 %f(i64 %tbl_size, i64 %hash_coef, i64 %cand_id, i64 %candidate, ptr %supertype_tbl) mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read)
  ret i1 %result
}

define available_externally ptr @typegetter_wrapper(ptr %f, ptr nocapture nofree noundef nonnull readonly %data) alwaysinline speculatable mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read, inaccessiblemem: none) {
  %result = call ptr %f(ptr nocapture nofree noundef nonnull readonly %data) mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read, inaccessiblemem: none)
  ret ptr %result
}

define available_externally { i64, i64 } @size_wrapper(ptr %f, ptr nocapture nofree readonly %descriptor) alwaysinline speculatable mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read, inaccessiblemem: none) {
  %result = call { i64, i64 } %f(ptr nocapture nofree readonly %descriptor) mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read, inaccessiblemem: none)
  ret { i64, i64 } %result
}

define available_externally { ptr, i192 } @box_wrapper(ptr %f, ptr nocapture nofree readonly %value, ptr nocapture nofree readonly %descriptor) alwaysinline speculatable mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read, inaccessiblemem: none) {
  %result = call { ptr, i192 } %f(ptr nocapture nofree readonly %value, ptr nocapture nofree readonly %descriptor) mustprogress nofree norecurse nosync nounwind willreturn memory(argmem: read, inaccessiblemem: none)
  ret { ptr, i192 } %result
}

define available_externally void @unbox_wrapper(ptr %f, { ptr, i192 } %value, ptr nocapture nofree readonly %descriptor, ptr nocapture nofree writeonly %destination) alwaysinline speculatable mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: readwrite, inaccessiblemem: none) {
  call void %f({ ptr, i192 } %value, ptr nocapture nofree readonly %descriptor, ptr nocapture nofree writeonly %destination) mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: readwrite, inaccessiblemem: none), !tbaa !105
  ret void
}

; The byte map indexes the distinct definitions following it. Entry zero
; points to a null method, so empty slots need no separate branch.
; Slot numbers in the view include the ten-word vtable header.
define available_externally ptr @direct_method({ ptr, ptr, i64, i32, i32 } %receiver, i32 %slot) alwaysinline nounwind willreturn memory(read) {
  %table = extractvalue { ptr, ptr, i64, i32, i32 } %receiver, 0
  %view = extractvalue { ptr, ptr, i64, i32, i32 } %receiver, 3
  %size = getelementptr i64, ptr %table, i32 2
  %mask = load i64, ptr %size, !invariant.load !1
  %address = getelementptr ptr, ptr %table, i32 4
  %ancestors = load ptr, ptr %address, !invariant.load !1
  %start = add i64 %mask, 4
  %entries = getelementptr ptr, ptr %ancestors, i64 %start
  %index = load ptr, ptr %entries, !invariant.load !1
  %entry = add i32 %view, %slot
  %offset = sub i32 %entry, 10
  %position = getelementptr i8, ptr %index, i32 %offset
  %code = load i8, ptr %position, !invariant.load !1
  %id = zext i8 %code to i32
  %first = getelementptr ptr, ptr %entries, i32 1
  %field = getelementptr ptr, ptr %first, i32 %id
  %definition = load ptr, ptr %field, !invariant.load !1
  %method = load ptr, ptr %definition, !invariant.load !1
  ret ptr %method
}

define available_externally ptr @behavior_wrapper(ptr %f, { ptr, ptr, i64, i32, i32 } %receiver, ptr nocapture nofree noundef nonnull %arguments) alwaysinline speculatable mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: read, inaccessiblemem: none) {
  %result = call ptr %f({ ptr, ptr, i64, i32, i32 } %receiver, ptr nocapture nofree noundef nonnull %arguments) mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: read, inaccessiblemem: none)
  ret ptr %result
}

define available_externally ptr @class_behavior_wrapper(ptr %f, ptr nocapture nofree noundef nonnull %arguments) alwaysinline speculatable mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: read, inaccessiblemem: none) {
  %result = call ptr %f(ptr nocapture nofree noundef nonnull %arguments) mustprogress nofree norecurse nosync nounwind willreturn memory(read, argmem: read, inaccessiblemem: none)
  ret ptr %result
}

define available_externally { i64, i64 } @_size_Default(ptr %parameterization) alwaysinline {
  ret {i64, i64} { i64 32, i64 8 }
}

define available_externally { ptr, i192 } @_box_Default(ptr %fat_ptr, ptr %parameterization) alwaysinline {
  %vptr = load ptr, ptr %fat_ptr, align 8
  %tagged = insertvalue { ptr, i192 } undef, ptr %vptr, 0
  %payload = getelementptr i8, ptr %fat_ptr, i64 8
  %data = load i192, ptr %payload, align 8
  %box = insertvalue { ptr, i192 } %tagged, i192 %data, 1
  ret { ptr, i192 } %box
}

define available_externally void @_unbox_Default({ ptr, i192 } %fat_ptr, ptr %parameterization, ptr %destination) alwaysinline {
  %vptr = extractvalue { ptr, i192 } %fat_ptr, 0
  %data = extractvalue { ptr, i192 } %fat_ptr, 1
  %dest_data = getelementptr i8, ptr %destination, i64 8
  store ptr %vptr, ptr %destination
  store i192 %data, ptr %dest_data, align 8
  ret void
}

define available_externally i32 @get_offset(ptr %vptr, ptr %id_ptr) alwaysinline nounwind willreturn memory(read) {
  ; Type identities and cast tables are immutable, including across frame setup.
  %id = load i64, ptr %id_ptr, !invariant.load !1
  %hash_coef_ptr = getelementptr i64, ptr %vptr, i32 1
  %tbl_size_ptr = getelementptr i64, ptr %vptr, i32 2
  %offset_tbl_ptr = getelementptr ptr, ptr %vptr, i32 5
  %hash_coef = load i64, ptr %hash_coef_ptr, !invariant.load !1
  %tbl_size = load i64, ptr %tbl_size_ptr, !invariant.load !1
  %offset_tbl = load ptr, ptr %offset_tbl_ptr, !invariant.load !1
  %index = call i64 @hash_to_index(i64 %tbl_size, i64 %hash_coef, i64 %id)
  %offset_ptr = getelementptr i32, ptr %offset_tbl, i64 %index
  %offset = load i32, ptr %offset_ptr, !invariant.load !1
  ret i32 %offset
}

define available_externally ptr @field_entry(ptr %vtable, ptr %owner, i64 %slot) alwaysinline nounwind willreturn memory(read) {
  %offset = call i32 @get_offset(ptr %vtable, ptr %owner)
  %view = getelementptr ptr, ptr %vtable, i32 %offset
  %address = getelementptr ptr, ptr %view, i64 %slot
  %entry = load ptr, ptr %address, !invariant.load !1
  ret ptr %entry
}

define available_externally void @assume_offset(ptr %fat_ptr, ptr %id_ptr) alwaysinline {
  %vptr = load ptr, ptr %fat_ptr
  %offset = call i32 @get_offset(ptr %vptr, ptr %id_ptr)
  %destination = getelementptr { ptr, ptr, i64, i32, i32 }, ptr %fat_ptr, i32 0, i32 3
  %dest_value = load i32, ptr %destination
  %eq = icmp eq i32 %dest_value, %offset
  call void @llvm.assume(i1 %eq)
  ret void
}

define available_externally i64 @hash_to_index(i64 %tbl_size, i64 %hash_coef, i64 %cand_id) alwaysinline {
  %product = mul i64 %cand_id, %hash_coef
  %shifted = lshr i64 %product, 32
  %xored = xor i64 %product, %shifted
  %hash = and i64 %xored, %tbl_size
  ret i64 %hash
}

define available_externally i1 @subtype_test(i64 %tbl_size, i64 %hash_coef, i64 %cand_id, i64 %candidate, ptr %supertype_tbl) alwaysinline mustprogress nofree norecurse nosync nounwind speculatable willreturn memory(argmem: read) {
  %hash = call i64 @hash_to_index(i64 %tbl_size, i64 %hash_coef, i64 %cand_id)
  %gep = getelementptr i64, ptr %supertype_tbl, i64 %hash
  %stored_val = load i64, ptr %gep
  %eq = icmp eq i64 %stored_val, %candidate
  ret i1 %eq
}

define available_externally ptr @field_load(ptr nocapture readonly %field) alwaysinline nounwind willreturn memory(argmem: read) {
  %value = load ptr, ptr %field, align 8, !alias.scope !112, !tbaa !114
  ret ptr %value
}

; MLIR's load operation cannot express invariant.group in this LLVM version.
define available_externally ptr @buffer_region(ptr nocapture readonly %header) alwaysinline nounwind willreturn memory(argmem: read) {
  %region = load ptr, ptr %header, align 8, !invariant.group !115, !tbaa !117
  ret ptr %region
}

define available_externally void @buffer_unbox(ptr %f, { ptr, i192 } %value, ptr %type, ptr %destination) alwaysinline {
  ; Unboxing copies the value; it does not follow object references into fields.
  call void @unbox_wrapper(ptr %f, { ptr, i192 } %value, ptr %type, ptr %destination), !noalias !112
  ret void
}

!llvm.module.flags = !{!0}
!0 = !{i32 2, !"Debug Info Version", i32 3}
!1 = !{}

; Named alias scopes retain their identity across modules and inlining.
!110 = !{!"PaulTalk storage classes"}
!111 = !{!"object fields", !110}
!112 = !{!111}

!101 = !{!"coroutine memory"}
!102 = !{!"data memory", !101, i64 0}
!103 = !{!"published memory", !102, i64 0}
!104 = !{!"program", !103, i64 0}
!105 = !{!104, !104, i64 0}
!113 = !{!"object fields", !104, i64 0}
!114 = !{!113, !113, i64 0}
!115 = !{}
!116 = !{!"PaulTalk buffer header", !104, i64 0}
!117 = !{!116, !116, i64 0}
