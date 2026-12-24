source_filename = "UtilsModule"

; Entry points and process state

@i32_string = constant [4 x i8] c"%d\0A\00"
@u32_string = constant [4 x i8] c"%u\0A\00"
@i64_string = constant [6 x i8] c"%lld\0A\00"
@u64_string = constant [6 x i8] c"%llu\0A\00"
@string_string = constant [4 x i8] c"%s\0A\00"
@float_string = constant [4 x i8] c"%f\0A\00"
@exception_message = constant [45 x i8] c"Error: uncaught exception. Program aborted.\0A\00"

@__global_argc = global i32 0
@__global_argv = global ptr null

; Let the target choose its TLS access: Windows must use the module's TLS index,
; whereas explicit localexec accesses slot zero regardless of the loaded module.
@current_ptr = dso_local thread_local global ptr null
@committed_ptr = dso_local thread_local global ptr null

declare i32 @printf(ptr, ...) memory(argmem: readwrite, inaccessiblemem: readwrite)
declare void @exit(i32) noreturn
declare void @report_exception({ ptr, ptr })
declare i32 @trace_stderr(ptr, i32)
declare void @EffectRoot()
declare void @os_specific_setup()
declare noalias ptr @virtual_reserve(i64) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
declare void @virtual_commit(ptr, i64)
declare ptr @get_current_coroutine()
declare void @coroutine_init_root()
declare void @runtime_init()

define void @setup_landing_pad(i32 %argc, ptr %argv) noinline {
  call void @os_specific_setup()
  call void @runtime_init()
  ; probe ready
  store i32 %argc, ptr @__global_argc
  store ptr %argv, ptr @__global_argv
  %region = call noalias ptr @virtual_reserve(i64 5368709120) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
  store ptr %region, ptr @current_ptr
  store ptr %region, ptr @committed_ptr
  call void @coroutine_init_root()
  call void @EffectRoot()
  ; probe startup
  ret void
}

; Only an uncaught yield reaches this terminal path; startup does not retain it.
define hidden void @report_uncaught() cold noinline noreturn {
  call void @EffectRoot()
  call i32 @trace_stderr(ptr @exception_message, i32 44)
  %state = call ptr @get_current_coroutine()
  %handle_state = insertvalue { ptr, ptr } poison, ptr %state, 0
  %handle = insertvalue { ptr, ptr } %handle_state, ptr null, 1
  call void @report_exception({ ptr, ptr } %handle)
  call void @exit(i32 1)
  unreachable
}

; A caller's saved PC points into the instruction following the call.
; Keep the actual PC in the native trace, including when lookup fails.
declare i32 @resolve_frame(i64, ptr, ptr, i32, i32)
declare i1 @trace_console()
declare ptr @getenv(ptr)
@no_color = private constant [9 x i8] c"NO_COLOR\00"

define i1 @trace_color() {
  %terminal = call i1 @trace_console()
  %value = call ptr @getenv(ptr @no_color)
  %unset = icmp eq ptr %value, null
  %color = and i1 %terminal, %unset
  ret i1 %color
}

@trace_number = private constant [17 x i8] c"%i: %s - 0x%llX\0A\00"
@trace_location = private constant [24 x i8] c"%i: %s - 0x%llX  %s:%u\0A\00"
@trace_unknown = private constant [10 x i8] c"<unknown>\00"

define void @print_backtrace(ptr %trace, i64 %count) {
entry:
  %name = alloca [1024 x i8]
  %file = alloca [1024 x i8]
  br label %next
next:
  %remaining = phi i64 [ %count, %entry ], [ %i, %print ]
  %done = icmp eq i64 %remaining, 0
  br i1 %done, label %exit, label %print
print:
  %i = sub i64 %remaining, 1
  %address = getelementptr i64, ptr %trace, i64 %i
  %pc = load i64, ptr %address
  %caller = icmp ne i64 %i, 0
  %adjust = zext i1 %caller to i64
  %at = sub i64 %pc, %adjust
  %line = call i32 @resolve_frame(i64 %at, ptr %name, ptr %file, i32 1024, i32 -1)
  %first = load i8, ptr %name
  %missing = icmp eq i8 %first, 0
  %symbol = select i1 %missing, ptr @trace_unknown, ptr %name
  %index = trunc i64 %i to i32
  %located = icmp ne i32 %line, 0
  %format = select i1 %located, ptr @trace_location, ptr @trace_number
  call i32 (ptr, ...) @printf(ptr %format, i32 %index, ptr %symbol, i64 %pc, ptr %file, i32 %line)
  br label %next
exit:
  ret void
}

; Memory and buffer operations

declare noalias ptr @calloc(i64, i64)
declare void @free(ptr allocptr nocapture noundef)
declare i64 @llvm.umax.i64(i64, i64) speculatable memory(none) willreturn nounwind
declare void @llvm.memcpy.inline.p0.p0.i64(ptr, ptr, i64, i1) memory(none, argmem: readwrite) willreturn nounwind
declare void @llvm.memmove.p0.p0.i64(ptr, ptr, i64, i1)
declare void @llvm.sideeffect()
declare i1 @llvm.is.constant.i64(i64)
declare i1 @llvm.is.constant.i1(i1)
declare i64 @llvm.objectsize.i64.p0(ptr, i1 immarg, i1 immarg, i1 immarg)
declare i64 @llvm.umin.i64(i64, i64)

; Preserve the cold-path hint through optimization without emitting instructions.
define void @Cold() alwaysinline cold {
  call void @llvm.sideeffect() cold
  ret void
}

@true_text = private unnamed_addr constant [5 x i8] c"true\00"
@false_text = private unnamed_addr constant [5 x i8] c"false"

define i32 @FormatBool(ptr nocapture writeonly %buffer, i1 %value) alwaysinline nounwind nofree nosync willreturn {
  %text = select i1 %value, ptr @true_text, ptr @false_text
  call void @llvm.memcpy.inline.p0.p0.i64(ptr %buffer, ptr %text, i64 5, i1 false)
  %length = select i1 %value, i32 4, i32 5
  ret i32 %length
}

; Write decimal digits backwards from the end of a caller-owned buffer.
; Signed minima are handled as unsigned magnitudes, including 2^127.
define i32 @FormatInteger(ptr nocapture writeonly %end, i64 %value, i1 %signed) nounwind nofree nosync willreturn memory(argmem: write) {
entry:
  %below = icmp slt i64 %value, 0
  %negative = and i1 %signed, %below
  %negated = sub i64 0, %value
  %magnitude = select i1 %negative, i64 %negated, i64 %value
  %count = call i32 @write_digits(ptr %end, i64 %magnitude, i1 %negative)
  ret i32 %count
}

define internal i32 @write_digits(ptr nocapture writeonly %end, i64 %value, i1 %negative) alwaysinline nounwind nofree nosync willreturn memory(argmem: write) {
entry:
  br label %digits
digits:
  %rest = phi i64 [ %value, %entry ], [ %quotient, %digits ]
  %cursor = phi ptr [ %end, %entry ], [ %next, %digits ]
  %count = phi i32 [ 1, %entry ], [ %more, %digits ]
  %quotient = udiv i64 %rest, 10
  %digit = urem i64 %rest, 10
  %byte = trunc i64 %digit to i8
  %ascii = add i8 %byte, 48
  %next = getelementptr i8, ptr %cursor, i64 -1
  store i8 %ascii, ptr %next
  %more = add i32 %count, 1
  %again = icmp uge i64 %rest, 10
  br i1 %again, label %digits, label %sign
sign:
  br i1 %negative, label %minus, label %done
minus:
  %first = getelementptr i8, ptr %next, i64 -1
  store i8 45, ptr %first
  ret i32 %more
done:
  ret i32 %count
}

define i32 @FormatWideInteger(ptr nocapture writeonly %end, i128 %value, i1 %signed) nounwind nofree nosync willreturn memory(argmem: write) {
entry:
  %below = icmp slt i128 %value, 0
  %negative = and i1 %signed, %below
  %negated = sub i128 0, %value
  %magnitude = select i1 %negative, i128 %negated, i128 %value
  br label %width
width:
  %rest = phi i128 [ %magnitude, %entry ], [ %quotient, %wide ]
  %cursor = phi ptr [ %end, %entry ], [ %next, %wide ]
  %count = phi i32 [ 0, %entry ], [ %more, %wide ]
  %fits = icmp ule i128 %rest, 18446744073709551615
  br i1 %fits, label %small, label %wide
wide:
  %quotient = udiv i128 %rest, 10
  %digit = urem i128 %rest, 10
  %byte = trunc i128 %digit to i8
  %ascii = add i8 %byte, 48
  %next = getelementptr i8, ptr %cursor, i64 -1
  store i8 %ascii, ptr %next
  %more = add i32 %count, 1
  br label %width
small:
  %word = trunc i128 %rest to i64
  %leading = call i32 @write_digits(ptr %cursor, i64 %word, i1 %negative)
  %length = add i32 %leading, %count
  ret i32 %length
}

; %f needs at most a sign, 309 integral digits, a point and six fractional
; digits in the C locale. Include room for the terminating zero.
@float_format = private unnamed_addr constant [3 x i8] c"%f\00"
declare i32 @snprintf(ptr, i64, ptr, ...)
define i32 @FormatFloat(ptr nocapture writeonly %buffer, double %value) {
  %size = call i32 (ptr, i64, ptr, ...) @snprintf(ptr %buffer, i64 320, ptr @float_format, double %value)
  %valid = icmp ult i32 %size, 320
  %length = select i1 %valid, i32 %size, i32 0
  ret i32 %length
}

; 17 significant decimal digits suffice to round-trip a finite binary64.
; Keep display formatting independent of data interchange.
@decimal_format = private unnamed_addr constant [6 x i8] c"%.17g\00"
define i32 @FormatDecimal(ptr nocapture writeonly %buffer, double %value) {
  %size = call i32 (ptr, i64, ptr, ...) @snprintf(ptr %buffer, i64 32, ptr @decimal_format, double %value)
  %valid = icmp ult i32 %size, 32
  %length = select i1 %valid, i32 %size, i32 0
  ret i32 %length
}

; Match forward element assignment, including propagation through positive overlap.
define void @copy_buffer(ptr nocapture %destination, ptr nocapture readonly %source, i64 %count, i64 %width) alwaysinline nofree nosync nounwind memory(argmem: readwrite) {
entry:
  %empty = icmp sle i64 %count, 0
  %zero = icmp eq i64 %width, 0
  %skip = or i1 %empty, %zero
  br i1 %skip, label %done, label %range
range:
  %size = mul i64 %count, %width
  ; When LLVM can see the whole transfer, ordinary loads and stores let it fold the
  ; copy without making either allocation's address observable. Unknown bounds yield zero.
  %from_bytes = call i64 @llvm.objectsize.i64.p0(ptr %source, i1 true, i1 true, i1 false)
  %to_bytes = call i64 @llvm.objectsize.i64.p0(ptr %destination, i1 true, i1 true, i1 false)
  %available = call i64 @llvm.umin.i64(i64 %from_bytes, i64 %to_bytes)
  %fits = icmp ule i64 %size, %available
  %fixed = call i1 @llvm.is.constant.i64(i64 %size)
  %expand = and i1 %fixed, %fits
  br i1 %expand, label %forward, label %check_overlap
check_overlap:
  %dst = ptrtoint ptr %destination to i64
  %src = ptrtoint ptr %source to i64
  %after = icmp ugt i64 %dst, %src
  %distance = sub i64 %dst, %src
  %inside = icmp ult i64 %distance, %size
  %overlap = and i1 %after, %inside
  br i1 %overlap, label %forward, label %bulk
bulk:
  call void @llvm.memmove.p0.p0.i64(ptr %destination, ptr %source, i64 %size, i1 false)
  br label %done
forward:
  %offset = phi i64 [ 0, %range ], [ 0, %check_overlap ], [ %next, %forward ]
  %from = getelementptr i8, ptr %source, i64 %offset
  %to = getelementptr i8, ptr %destination, i64 %offset
  call void @llvm.memmove.p0.p0.i64(ptr %to, ptr %from, i64 %width, i1 false)
  %next = add i64 %offset, %width
  %more = icmp ult i64 %next, %size
  br i1 %more, label %forward, label %done
done:
  ret void
}

; Explicit native resources have lifetimes independent of PaulTalk regions.
define i64 @native_alloc(i64 %size) alwaysinline {
  %memory = call ptr @calloc(i64 1, i64 %size)
  %address = ptrtoint ptr %memory to i64
  ; probe native_alloc %address
  ret i64 %address
}

define void @native_free(i64 %address) alwaysinline {
  ; probe native_free %address
  %memory = inttoptr i64 %address to ptr
  call void @free(ptr %memory)
  ret void
}

define ptr @native_words(i64 %address) alwaysinline nounwind willreturn memory(none) {
  %memory = inttoptr i64 %address to ptr
  ret ptr %memory
}

define ptr @native_bytes(i64 %address) alwaysinline nounwind willreturn memory(none) {
  %memory = inttoptr i64 %address to ptr
  ret ptr %memory
}

define i64 @native_address(ptr %memory) alwaysinline nounwind willreturn memory(none) {
  %address = ptrtoint ptr %memory to i64
  ret i64 %address
}

; Kernel-shared queue indices require ordering, including on weakly ordered targets.
define i64 @atomic_load32(i64 %address) alwaysinline nounwind willreturn {
  %memory = inttoptr i64 %address to ptr
  %word = load atomic i32, ptr %memory acquire, align 4
  %value = zext i32 %word to i64
  ret i64 %value
}

define void @atomic_store32(i64 %address, i64 %value) alwaysinline nounwind willreturn {
  %memory = inttoptr i64 %address to ptr
  %word = trunc i64 %value to i32
  store atomic i32 %word, ptr %memory release, align 4
  ret void
}

define ptr @invariant_load(ptr %ptr) alwaysinline {
  %result = load ptr, ptr %ptr, !invariant.load !1
  ret ptr %result
}

; The bump allocator commits 64 KiB at a time and aligns each allocation to 16 bytes.
define noalias ptr @bump_malloc_inner(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
  %size_plus_15 = add i64 %size, 15
  %aligned_size = and i64 %size_plus_15, -16
  %current = load ptr, ptr %current_ptr
  %new_ptr = getelementptr i8, ptr %current, i64 %aligned_size
  store ptr %new_ptr, ptr %current_ptr

  call void @commit_bump_pages(ptr %new_ptr, ptr %committed_ptr)
  ret ptr %current
}

define void @commit_bump_pages(ptr %needed_end, ptr %committed_ptr) {
entry:
  %committed = load ptr, ptr %committed_ptr
  %need = icmp ugt ptr %needed_end, %committed
  br i1 %need, label %commit, label %return

commit:
  %needed_i = ptrtoint ptr %needed_end to i64
  %end_tmp = add i64 %needed_i, 65535
  %end_i = and i64 %end_tmp, -65536
  %committed_i = ptrtoint ptr %committed to i64
  %n = sub i64 %end_i, %committed_i
  call void @virtual_commit(ptr %committed, i64 %n)
  %end_ptr = inttoptr i64 %end_i to ptr
  store ptr %end_ptr, ptr %committed_ptr
  br label %return

return:
  ret void
}

; Vtable operations and stored-region projection

@nil_typ = external constant i8
@any_typ = external constant i8
@union_typ = external constant i8
@type_wildcard = constant i8 0
@conditional_parent = constant i8 0

; The ancestry table has mask + 1 entries. The next two slots contain the
; type matcher and the stored-region projector, in that order.
define internal ptr @type_operations(ptr %vtable) alwaysinline {
  %mask_slot = getelementptr i64, ptr %vtable, i64 2
  %mask = load i64, ptr %mask_slot
  %count = add i64 %mask, 1
  %table_slot = getelementptr ptr, ptr %vtable, i64 4
  %table = load ptr, ptr %table_slot
  %operations = getelementptr ptr, ptr %table, i64 %count
  ret ptr %operations
}

; The descriptor names the static view of the stored value.
define void @ProjectStored(ptr %descriptor, ptr %value, ptr %table, ptr %cells) {
  %vtable = load ptr, ptr %descriptor
  %operations = call ptr @type_operations(ptr %vtable)
  %entry = getelementptr ptr, ptr %operations, i64 1
  %project = load ptr, ptr %entry
  call void %project(ptr %descriptor, ptr %value, ptr %table, ptr %cells)
  ret void
}

; Tuple and union layout, boxing and unboxing

@bool_typ = external constant i8
@i1_typ = external constant i8
@u1_typ = external constant i8
@i8_typ = external constant i8
@u8_typ = external constant i8
@i16_typ = external constant i8
@u16_typ = external constant i8
@i32_typ = external constant i8
@u32_typ = external constant i8
@f16_typ = external constant i8
@f32_typ = external constant i8
@i64_typ = external constant i8
@u64_typ = external constant i8
@f64_typ = external constant i8
@i128_typ = external constant i8
@u128_typ = external constant i8
@tuple_lanes = private constant [16 x ptr] [ptr @bool_typ, ptr @i1_typ, ptr @u1_typ, ptr @i8_typ, ptr @u8_typ, ptr @i16_typ, ptr @u16_typ, ptr @f16_typ, ptr @i32_typ, ptr @u32_typ, ptr @f32_typ, ptr @i64_typ, ptr @u64_typ, ptr @f64_typ, ptr @i128_typ, ptr @u128_typ]

declare i64 @llvm.ctlz.i64(i64, i1 immarg)

define internal i64 @tuple_lane_bits(ptr %type, i64 %bytes) {
entry:
  br label %find
find:
  %index = phi i64 [ 0, %entry ], [ %next, %miss ]
  %slot = getelementptr ptr, ptr @tuple_lanes, i64 %index
  %lane = load ptr, ptr %slot
  %matches = icmp eq ptr %lane, %type
  br i1 %matches, label %found, label %miss
miss:
  %next = add i64 %index, 1
  %end = icmp eq i64 %next, 16
  br i1 %end, label %other, label %find
found:
  %bit = icmp ult i64 %index, 3
  %width = shl i64 %bytes, 3
  %bits = select i1 %bit, i64 1, i64 %width
  ret i64 %bits
other:
  ret i64 0
}

define internal i64 @align_size(i64 %size, i64 %alignment) alwaysinline {
  %mask = sub i64 %alignment, 1
  %past = add i64 %size, %mask
  %negative = sub i64 0, %alignment
  %aligned = and i64 %past, %negative
  ret i64 %aligned
}

define { i64, i64 } @_data_size_tuple_typ(ptr %descriptor) {
entry:
  %args = getelementptr ptr, ptr %descriptor, i64 1
  %first = load ptr, ptr %args
  %empty = icmp eq ptr %first, null
  br i1 %empty, label %unit, label %members
unit:
  ret { i64, i64 } { i64 0, i64 1 }
members:
  %first_type = load ptr, ptr %first
  br label %loop
loop:
  %member = phi ptr [ %first, %members ], [ %next, %loop ]
  %index = phi i64 [ 0, %members ], [ %count, %loop ]
  %offset = phi i64 [ 0, %members ], [ %end, %loop ]
  %align = phi i64 [ 1, %members ], [ %max_align, %loop ]
  %same = phi i1 [ true, %members ], [ %uniform, %loop ]
  %type = load ptr, ptr %member
  %equals = icmp eq ptr %type, %first_type
  %uniform = and i1 %equals, %same
  %slot = getelementptr ptr, ptr %type, i64 9
  %size_fn = load ptr, ptr %slot
  %layout = call { i64, i64 } %size_fn(ptr %member)
  %bytes = extractvalue { i64, i64 } %layout, 0
  %alignment = extractvalue { i64, i64 } %layout, 1
  %at = call i64 @align_size(i64 %offset, i64 %alignment)
  %end = add i64 %at, %bytes
  %max_align = call i64 @llvm.umax.i64(i64 %align, i64 %alignment)
  %count = add i64 %index, 1
  %next_slot = getelementptr ptr, ptr %args, i64 %count
  %next = load ptr, ptr %next_slot
  %done = icmp eq ptr %next, null
  br i1 %done, label %shape, label %loop
shape:
  br i1 %uniform, label %lanes, label %finish
lanes:
  %width = call i64 @tuple_lane_bits(ptr %first_type, i64 %bytes)
  %numeric = icmp ne i64 %width, 0
  br i1 %numeric, label %vector, label %finish
vector:
  %bits = mul i64 %width, %count
  %rounded = add i64 %bits, 7
  %length = lshr i64 %rounded, 3
  %last = sub i64 %length, 1
  %leading = call i64 @llvm.ctlz.i64(i64 %last, i1 false)
  %shift = sub i64 64, %leading
  %natural = shl i64 1, %shift
  ; The supported targets differ on v128 alignment. LLVM lays out the field.
  %v128 = icmp eq i64 %bits, 128
  %abi128 = ptrtoint ptr getelementptr ({i8, <16 x i8>}, ptr null, i32 0, i32 1) to i64
  %vector_align = select i1 %v128, i64 %abi128, i64 %natural
  br label %finish
finish:
  %size = phi i64 [ %end, %shape ], [ %end, %lanes ], [ %length, %vector ]
  %boundary = phi i64 [ %max_align, %shape ], [ %max_align, %lanes ], [ %vector_align, %vector ]
  %stride = call i64 @align_size(i64 %size, i64 %boundary)
  %result = insertvalue { i64, i64 } poison, i64 %stride, 0
  %pair = insertvalue { i64, i64 } %result, i64 %boundary, 1
  ret { i64, i64 } %pair
}

define { i64, i64 } @_data_size_union_typ(ptr %descriptor) {
entry:
  %args = getelementptr ptr, ptr %descriptor, i64 1
  br label %scan
scan:
  %cursor = phi ptr [ %args, %entry ], [ %next, %member ]
  %largest = phi i64 [ 0, %entry ], [ %maximum, %member ]
  %argument = load ptr, ptr %cursor
  %done = icmp eq ptr %argument, null
  br i1 %done, label %layout, label %member
member:
  %type = load ptr, ptr %argument
  %slot = getelementptr ptr, ptr %type, i64 9
  %fn = load ptr, ptr %slot
  %info = call { i64, i64 } %fn(ptr %argument)
  %size = extractvalue { i64, i64 } %info, 0
  ; Reference boxing reuses the object's tag. A tuple needs every byte for its data.
  %box_slot = getelementptr ptr, ptr %type, i64 7
  %box = load ptr, ptr %box_slot
  %tagged = icmp eq ptr %box, @_box_Default
  %payload = select i1 %tagged, i64 24, i64 %size
  %maximum = call i64 @llvm.umax.i64(i64 %largest, i64 %payload)
  %next = getelementptr ptr, ptr %cursor, i64 1
  br label %scan
layout:
  ; Match { ptr, iN }. PaulTalk uses 8-byte alignment for integers wider than i128.
  %over64 = icmp ugt i64 %largest, 8
  %atmost128 = icmp ule i64 %largest, 16
  %wide = and i1 %over64, %atmost128
  %int_align = ptrtoint ptr getelementptr ({i8,i128}, ptr null, i32 0, i32 1) to i64
  %wide_align = call i64 @llvm.umax.i64(i64 8, i64 %int_align)
  %align = select i1 %wide, i64 %wide_align, i64 8
  %end = add i64 %align, %largest
  %stride = call i64 @align_size(i64 %end, i64 %align)
  %result = insertvalue { i64, i64 } poison, i64 %stride, 0
  %pair = insertvalue { i64, i64 } %result, i64 %align, 1
  ret { i64, i64 } %pair
}

define void @_unbox_union_typ({ ptr, i192 } %box, ptr %descriptor, ptr %dest) {
  ; Native aggregate layout can pad { ptr, i192 }; PaulTalk storage has no gap.
  %storage = alloca [4 x i64], align 8
  %tag = extractvalue { ptr, i192 } %box, 0
  %payload = extractvalue { ptr, i192 } %box, 1
  %payload_slot = getelementptr i8, ptr %storage, i64 8
  store ptr %tag, ptr %storage, align 8
  store i192 %payload, ptr %payload_slot, align 8
  %indirect = load ptr, ptr %payload_slot, align 8
  %layout = call { i64, i64 } @_data_size_union_typ(ptr %descriptor)
  %size = extractvalue { i64, i64 } %layout, 0
  %small = icmp sle i64 %size, 16
  %full_width = icmp eq i64 %size, 32
  ; A concrete scalar needs its tag; an already boxed union carries that tag in its payload.
  %union_tag = load ptr, ptr %descriptor, align 8
  %boxed_union = icmp eq ptr %tag, %union_tag
  %small_source = select i1 %boxed_union, ptr %payload_slot, ptr %storage
  %compact_source = select i1 %small, ptr %small_source, ptr %indirect
  %source = select i1 %full_width, ptr %storage, ptr %compact_source
  call void @llvm.memcpy.inline.p0.p0.i64(ptr %dest, ptr %source, i64 %size, i1 false)
  ret void
}

define { i64, i64 } @_size_Default(ptr %parameterization) alwaysinline {
  ret {i64, i64} { i64 32, i64 8 }
}

define { ptr, i192 } @_box_Default(ptr %fat_ptr, ptr %parameterization) alwaysinline {
  %vptr = load ptr, ptr %fat_ptr, align 8
  %tagged = insertvalue { ptr, i192 } undef, ptr %vptr, 0
  %payload = getelementptr i8, ptr %fat_ptr, i64 8
  %data = load i192, ptr %payload, align 8
  %box = insertvalue { ptr, i192 } %tagged, i192 %data, 1
  ret { ptr, i192 } %box
}

define void @_unbox_Default({ ptr, i192 } %fat_ptr, ptr %parameterization, ptr %destination) alwaysinline {
  %vptr = extractvalue { ptr, i192 } %fat_ptr, 0
  %data = extractvalue { ptr, i192 } %fat_ptr, 1
  %dest_data = getelementptr i8, ptr %destination, i64 8
  store ptr %vptr, ptr %destination
  store i192 %data, ptr %dest_data, align 8
  ret void
}

; Subtyping, generic arguments and overload ranking

define i64 @hash_to_index(i64 %tbl_size, i64 %hash_coef, i64 %cand_id) alwaysinline {
  %product = mul i64 %cand_id, %hash_coef
  %shifted = lshr i64 %product, 32
  %xored = xor i64 %product, %shifted
  %hash = and i64 %xored, %tbl_size
  ret i64 %hash
}

define i1 @subtype_test(i64 %tbl_size, i64 %hash_coef, i64 %cand_id, i64 %candidate, ptr %supertype_tbl) mustprogress nofree norecurse nosync nounwind speculatable willreturn memory(argmem: read) {
  %hash = call i64 @hash_to_index(i64 %tbl_size, i64 %hash_coef, i64 %cand_id)
  %gep = getelementptr i64, ptr %supertype_tbl, i64 %hash
  %stored_val = load i64, ptr %gep
  %eq = icmp eq i64 %stored_val, %candidate
  ret i1 %eq
}

; An unconditional entry holds the target vtable. A conditional entry sends
; the full test (including the target name, in case of a collision) to the matcher.
define internal ptr @ancestor_entry(ptr %source_type, ptr %target_type) alwaysinline {
  %mask_slot = getelementptr i64, ptr %source_type, i64 2
  %mask = load i64, ptr %mask_slot
  %prime_slot = getelementptr i64, ptr %source_type, i64 1
  %prime = load i64, ptr %prime_slot
  %table_slot = getelementptr ptr, ptr %source_type, i64 4
  %table = load ptr, ptr %table_slot
  %target_id = load i64, ptr %target_type
  %index = call i64 @hash_to_index(i64 %mask, i64 %prime, i64 %target_id)
  %slot = getelementptr ptr, ptr %table, i64 %index
  %entry = load ptr, ptr %slot
  ret ptr %entry
}

; A descriptor is a vtable followed by a null-terminated list of child descriptors.
; A wildcard carries its bound in the first child and relaxes exact matching.
; Specialize a generated comparison when its caller has chosen equality or
; subtyping. Generic matchers that still need both paths share the code with
; the recursive tuple and union walks below.
define i1 @type_match(ptr nocapture %source, ptr nocapture %target, i1 %exact) alwaysinline nofree nosync nounwind willreturn memory(read) {
entry:
  %known = call i1 @llvm.is.constant.i1(i1 %exact)
  br i1 %known, label %specialize, label %shared
specialize:
  %result = call i1 @match_descriptors(ptr %source, ptr %target, i1 %exact) alwaysinline
  ret i1 %result
shared:
  %match = call i1 @match_descriptors(ptr %source, ptr %target, i1 %exact) noinline
  ret i1 %match
}

; Only a union uses the union layout function (slot 9). Taking the address
; of the union vtable here would retain its boxing code and allocator in
; every program that compares type arguments, even one with no unions.
define internal i1 @union_descriptor(ptr %descriptor) alwaysinline {
  %tag = load ptr, ptr %descriptor
  %nil = icmp eq ptr %tag, null
  %type = select i1 %nil, ptr @nil_typ, ptr %tag
  %slot = getelementptr ptr, ptr %type, i64 9
  %layout = load ptr, ptr %slot
  %union = icmp eq ptr %layout, @_data_size_union_typ
  ret i1 %union
}

define linkonce_odr hidden i1 @match_descriptors(ptr %source, ptr %target, i1 %exact) nofree nosync nounwind willreturn memory(read) {
entry:
  %identical = icmp eq ptr %source, %target
  br i1 %identical, label %yes, label %resolve
yes:
  ret i1 true
resolve:
  ; Wildcards have a bound and unions have members. Two childless
  ; descriptors need only the ordinary nominal test.
  %target_slot = getelementptr ptr, ptr %target, i64 1
  %bound_target = load ptr, ptr %target_slot
  %source_slot = getelementptr ptr, ptr %source, i64 1
  %bound_source = load ptr, ptr %source_slot
  %empty_source = icmp eq ptr %bound_source, null
  %empty_target = icmp eq ptr %bound_target, null
  %simple = and i1 %empty_source, %empty_target
  br i1 %simple, label %plain, label %compound
plain:
  %value = call i1 @type_test(ptr %source, ptr %target, i1 %exact, i1 false)
  ret i1 %value
compound:
  %target_type = load ptr, ptr %target
  %target_wild = icmp eq ptr %target_type, @type_wildcard
  %source_type = load ptr, ptr %source
  %source_wild = icmp eq ptr %source_type, @type_wildcard
  %resolved_target = select i1 %target_wild, ptr %bound_target, ptr %target
  %resolved_source = select i1 %source_wild, ptr %bound_source, ptr %source
  %wild = or i1 %source_wild, %target_wild
  %resolved_exact = select i1 %wild, i1 false, i1 %exact
  br i1 %resolved_exact, label %ordinary, label %bounds
bounds:
  %from_union = call i1 @union_descriptor(ptr %resolved_source)
  %to_union = call i1 @union_descriptor(ptr %resolved_target)
  %union = or i1 %from_union, %to_union
  br i1 %union, label %members, label %ordinary
members:
  %matches = call i1 @union_bound(ptr %resolved_source, ptr %resolved_target, i1 %from_union)
  ret i1 %matches
ordinary:
  %result = call i1 @type_test(ptr %resolved_source, ptr %resolved_target, i1 %resolved_exact, i1 false)
  ret i1 %result
}

; S <: T holds for every member of S and for any matching member of T.
; Test the source first so different source members can match different targets.
define internal i1 @union_bound(ptr %source, ptr %target, i1 %all) noinline nofree nosync nounwind willreturn memory(read) {
entry:
  %list = select i1 %all, ptr %source, ptr %target
  br label %loop
loop:
  %i = phi i64 [1, %entry], [%next, %check]
  %slot = getelementptr ptr, ptr %list, i64 %i
  %member = load ptr, ptr %slot
  %end = icmp eq ptr %member, null
  br i1 %end, label %done, label %check
check:
  %left = select i1 %all, ptr %member, ptr %source
  %right = select i1 %all, ptr %target, ptr %member
  %match = call i1 @match_descriptors(ptr %left, ptr %right, i1 false) noinline
  %more = icmp eq i1 %match, %all
  %next = add i64 %i, 1
  br i1 %more, label %loop, label %decided
decided:
  ret i1 %match
done:
  ret i1 %all
}

define i1 @type_value(ptr nocapture %source, ptr nocapture %target) alwaysinline nofree nosync nounwind willreturn memory(read) {
entry:
  %tag = load ptr, ptr %target
  %union = icmp eq ptr %tag, @union_typ
  br i1 %union, label %members, label %nominal
members:
  %member = call i1 @type_union_value(ptr %source, ptr %target)
  ret i1 %member
nominal:
  %result = call i1 @type_test(ptr %source, ptr %target, i1 false, i1 true)
  ret i1 %result
}

define linkonce_odr hidden i1 @type_union_value(ptr nocapture %source, ptr nocapture %target) noinline nofree nosync nounwind willreturn memory(read) {
entry:
  br label %loop
loop:
  %index = phi i64 [1, %entry], [%next, %compare]
  %slot = getelementptr ptr, ptr %target, i64 %index
  %child = load ptr, ptr %slot
  %end = icmp eq ptr %child, null
  br i1 %end, label %no, label %compare
compare:
  %match = call i1 @type_value(ptr %source, ptr %child)
  %next = add i64 %index, 1
  br i1 %match, label %yes, label %loop
yes:
  ret i1 true
no:
  ret i1 false
}

define internal i1 @type_test(ptr nocapture %source, ptr nocapture %target, i1 %exact, i1 %value) alwaysinline nofree nosync nounwind willreturn memory(read) {
entry:
  %same_address = icmp eq ptr %source, %target
  %descriptor = xor i1 %value, true
  %same = and i1 %same_address, %descriptor
  br i1 %same, label %yes, label %heads
heads:
  %source_tag = load ptr, ptr %source
  %nil_tag = icmp eq ptr %source_tag, null
  %source_type = select i1 %nil_tag, ptr @nil_typ, ptr %source_tag
  %target_type = load ptr, ptr %target
  %same_type = icmp eq ptr %source_type, %target_type
  br i1 %same_type, label %arguments, label %different
different:
  br i1 %exact, label %no, label %ancestry
ancestry:
  %parent = call ptr @ancestor_entry(ptr %source_type, ptr %target_type)
  %subtype = icmp eq ptr %parent, %target_type
  br i1 %subtype, label %arguments, label %conditional
conditional:
  %guard = icmp eq ptr %parent, @conditional_parent
  br i1 %guard, label %source_shape, label %no
arguments:
  %target_child_slot = getelementptr ptr, ptr %target, i64 1
  %target_child = load ptr, ptr %target_child_slot
  %target_empty = icmp eq ptr %target_child, null
  br i1 %target_empty, label %yes, label %source_shape
source_shape:
  %source_child_slot = getelementptr ptr, ptr %source, i64 1
  %source_child = load ptr, ptr %source_child_slot
  %source_empty = icmp eq ptr %source_child, null
  %same_descriptor = and i1 %same_type, %descriptor
  %unrestricted = and i1 %same_descriptor, %source_empty
  br i1 %unrestricted, label %no, label %compare
compare:
  %rank = call i32 @type_compare(ptr %source, ptr %target, i1 %exact, i1 %value)
  %result = icmp sge i32 %rank, 0
  ret i1 %result
yes:
  ret i1 true
no:
  ret i1 false
}

; Keep recursive descriptor traversal out of the nominal/equality fast path.
define linkonce_odr hidden i32 @type_compare(ptr nocapture %source, ptr nocapture %target, i1 %exact, i1 %value) noinline nofree nosync nounwind willreturn memory(read) {
  %source_type = load ptr, ptr %source
  %operations = call ptr @type_operations(ptr %source_type)
  %match = load ptr, ptr %operations
  %rank = call i32 %match(ptr nocapture readonly %source, ptr nocapture readonly %target, i1 %exact, i1 %value) nofree nosync nounwind willreturn memory(read)
  ret i32 %rank
}

define i32 @type_leaf(ptr nocapture %source, ptr nocapture %target, i1 %exact, i1 %value) nofree nosync nounwind willreturn memory(read) {
entry:
  %source_type = load ptr, ptr %source
  %target_type = load ptr, ptr %target
  %same = icmp eq ptr %source_type, %target_type
  br i1 %same, label %same_type, label %parent
parent:
  %parent_rank = select i1 %exact, i32 -1, i32 1
  ret i32 %parent_rank
same_type:
  br i1 %value, label %no, label %loop
loop:
  %index = phi i64 [1, %same_type], [%next, %compare]
  %source_slot = getelementptr ptr, ptr %source, i64 %index
  %source_child = load ptr, ptr %source_slot
  %target_slot = getelementptr ptr, ptr %target, i64 %index
  %target_child = load ptr, ptr %target_slot
  %source_end = icmp eq ptr %source_child, null
  %target_end = icmp eq ptr %target_child, null
  %end = or i1 %source_end, %target_end
  br i1 %end, label %done, label %compare
compare:
  %equal = call i1 @match_descriptors(ptr %source_child, ptr %target_child, i1 true) noinline
  %next = add i64 %index, 1
  br i1 %equal, label %loop, label %no
done:
  %same_end = icmp eq i1 %source_end, %target_end
  %result = select i1 %same_end, i32 0, i32 -1
  ret i32 %result
no:
  ret i32 -1
}

define i32 @type_union(ptr nocapture %source, ptr nocapture %target, i1 %exact, i1 %value) nofree nosync nounwind willreturn memory(read) {
entry:
  %ordered = call i32 @type_leaf(ptr %source, ptr %target, i1 %exact, i1 %value)
  %matched = icmp sge i32 %ordered, 0
  %stop = or i1 %matched, %value
  br i1 %stop, label %finished, label %heads
finished:
  ret i32 %ordered
heads:
  %a = load ptr, ptr %source
  %b = load ptr, ptr %target
  %same = icmp eq ptr %a, %b
  br i1 %same, label %members, label %no
members:
  %subset = call i1 @union_subset(ptr %source, ptr %target)
  br i1 %subset, label %reverse, label %no
reverse:
  %superset = call i1 @union_subset(ptr %target, ptr %source)
  %result = select i1 %superset, i32 0, i32 -1
  ret i32 %result
no:
  ret i32 -1
}

; Union alternatives form a set, including after type arguments are substituted.
; Most equal descriptors have already matched by address or in the ordered scan.
define internal i1 @union_subset(ptr nocapture %source, ptr nocapture %target) noinline nofree nosync nounwind willreturn memory(read) {
entry:
  br label %outer
outer:
  %i = phi i64 [1, %entry], [%next_i, %advance]
  %left = getelementptr ptr, ptr %source, i64 %i
  %member = load ptr, ptr %left
  %done = icmp eq ptr %member, null
  br i1 %done, label %yes, label %inner
inner:
  %j = phi i64 [1, %outer], [%next_j, %compare]
  %right = getelementptr ptr, ptr %target, i64 %j
  %candidate = load ptr, ptr %right
  %end = icmp eq ptr %candidate, null
  br i1 %end, label %no, label %compare
compare:
  %match = call i1 @match_descriptors(ptr %member, ptr %candidate, i1 true) noinline
  %next_j = add i64 %j, 1
  br i1 %match, label %advance, label %inner
advance:
  %next_i = add i64 %i, 1
  br label %outer
yes:
  ret i1 true
no:
  ret i1 false
}

; Rank a dispatch candidate: -1 rejects it, 0 is an exact match, and larger
; values are less specific. Any sorts after every nominal match.
define i32 @type_rank(ptr nocapture %tag, ptr nocapture %value, ptr nocapture %declared, ptr nocapture %pattern) alwaysinline nofree nosync nounwind willreturn memory(read) {
entry:
  %pattern_type = load ptr, ptr %pattern
  %wild = icmp eq ptr %pattern_type, @type_wildcard
  %bound_slot = getelementptr ptr, ptr %pattern, i64 1
  %bound_type = load ptr, ptr %bound_slot
  %target = select i1 %wild, ptr %bound_type, ptr %pattern
  %target_type = load ptr, ptr %target
  %any = icmp eq ptr %target_type, @any_typ
  br i1 %any, label %last, label %nominal
nominal:
  %nil = icmp eq ptr %tag, null
  %source_type = select i1 %nil, ptr @nil_typ, ptr %tag
  ; A constraint on the receiver supplies the descriptor directly. There
  ; is no argument value to unbox or to recover more precise types from.
  %descriptor = icmp eq ptr %value, null
  %union = icmp eq ptr %source_type, @union_typ
  %members = and i1 %descriptor, %union
  br i1 %members, label %union_rank, label %head
union_rank:
  %holds = call i1 @type_match(ptr %declared, ptr %target, i1 false)
  %score = select i1 %holds, i32 1, i32 -1
  ret i32 %score
head:
  %same = icmp eq ptr %source_type, %target_type
  br i1 %same, label %arguments, label %ancestry
ancestry:
  %parent = call ptr @ancestor_entry(ptr %source_type, ptr %target_type)
  %subtype = icmp eq ptr %parent, %target_type
  %guard = icmp eq ptr %parent, @conditional_parent
  %possible = or i1 %subtype, %guard
  br i1 %possible, label %compare, label %no
arguments:
  %child_slot = getelementptr ptr, ptr %target, i64 1
  %child = load ptr, ptr %child_slot
  %empty = icmp eq ptr %child, null
  br i1 %empty, label %first, label %compare
compare:
  %operations = call ptr @type_operations(ptr %source_type)
  %match = load ptr, ptr %operations
  %declared_type = load ptr, ptr %declared
  ; Reference values retain their actual type arguments even after a covariant upcast.
  %leaf = icmp eq ptr %match, @type_leaf
  %declared_matches = icmp eq ptr %declared_type, %source_type
  %use_leaf = and i1 %leaf, %declared_matches
  %use_declared = or i1 %descriptor, %use_leaf
  %is_value = xor i1 %use_declared, true
  %source = select i1 %is_value, ptr %value, ptr %declared
  ; Once the vtable resolves, inline the matcher here so the selector can
  ; discard unrelated ancestors before choosing an overload. Its full cost
  ; includes the bounds of every conditional parent.
  %rank = call i32 %match(ptr nocapture readonly %source, ptr nocapture readonly %target, i1 false, i1 %is_value) alwaysinline nofree nosync nounwind willreturn memory(read)
  ret i32 %rank
first:
  ret i32 0
last:
  ret i32 2147483647
no:
  ret i32 -1
}

; Module flags

!llvm.module.flags = !{!0}
!0 = !{i32 2, !"Debug Info Version", i32 3}
!1 = !{}
