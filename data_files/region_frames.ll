; Positional destination groups. Cells retain their caller's cleanup policy.
; Bit 0 marks an aligned one-cell table that repeats its destination at every index.
; The three words hold the output group, input groups and continuation cell.
%region_frame = type { ptr, ptr, ptr }
@output_region_frame = external thread_local global ptr
@empty_region_frame = hidden constant [3 x ptr] zeroinitializer

declare ptr @SetOutputRegionFrame(ptr)
declare ptr @MaterializeRegion(ptr, ptr)

define ptr @InputRegionGroup(i32 %index) alwaysinline nounwind willreturn memory(read) {
  %frame = load ptr, ptr @output_region_frame, !tbaa !2
  %slot = getelementptr %region_frame, ptr %frame, i32 0, i32 1
  %inputs = load ptr, ptr %slot, !tbaa !4
  %absent = icmp eq ptr %inputs, null
  br i1 %absent, label %missing, label %read
read:
  %entry = getelementptr ptr, ptr %inputs, i32 %index
  %group = load ptr, ptr %entry, !tbaa !4
  ret ptr %group
missing:
  ret ptr null
}

define ptr @InputRegionCell(ptr %group, i64 %index, ptr %fallback) alwaysinline nounwind willreturn memory(read) {
  %absent = icmp eq ptr %group, null
  br i1 %absent, label %missing, label %read
read:
  %bits = ptrtoint ptr %group to i64
  %uniform = trunc i64 %bits to i1
  %raw = and i64 %bits, -2
  %table = inttoptr i64 %raw to ptr
  %position = select i1 %uniform, i64 0, i64 %index
  %entry = getelementptr ptr, ptr %table, i64 %position
  %cell = load ptr, ptr %entry, !tbaa !4
  %empty = icmp eq ptr %cell, null
  %result = select i1 %empty, ptr %fallback, ptr %cell
  ret ptr %result
missing:
  ret ptr %fallback
}

define ptr @SetRegionFrame(ptr %frame, ptr %outputs, ptr %inputs, ptr %cont) alwaysinline {
  store ptr %outputs, ptr %frame, !tbaa !4
  %input_slot = getelementptr %region_frame, ptr %frame, i32 0, i32 1
  store ptr %inputs, ptr %input_slot, !tbaa !4
  %cont_slot = getelementptr %region_frame, ptr %frame, i32 0, i32 2
  store ptr %cont, ptr %cont_slot, !tbaa !4
  %previous = call ptr @SetOutputRegionFrame(ptr %frame)
  ret ptr %previous
}

; Ordinary calls change the destination tables but inherit the continuation.
define ptr @EnterRegionFrame(ptr %frame, ptr %outputs, ptr %inputs) alwaysinline {
  %previous = load ptr, ptr @output_region_frame, !tbaa !2
  %slot = getelementptr %region_frame, ptr %previous, i32 0, i32 2
  %continuation = load ptr, ptr %slot, !tbaa !4
  %old = call ptr @SetRegionFrame(ptr %frame, ptr %outputs, ptr %inputs, ptr %continuation)
  ret ptr %old
}

define void @FillRegionCells(ptr %target, ptr %cell, i64 %count) alwaysinline {
entry:
  br label %loop
loop:
  %index = phi i64 [ 0, %entry ], [ %next, %fill ]
  %done = icmp eq i64 %index, %count
  br i1 %done, label %exit, label %fill
fill:
  %slot = getelementptr ptr, ptr %target, i64 %index
  store ptr %cell, ptr %slot, !tbaa !4
  %next = add i64 %index, 1
  br label %loop
exit:
  ret void
}

declare void @llvm.memcpy.p0.p0.i64(ptr nocapture writeonly, ptr nocapture readonly, i64, i1 immarg)

define void @CopyRegionCells(ptr %target, ptr %source, i64 %count) alwaysinline {
  %bits = ptrtoint ptr %source to i64
  %uniform = trunc i64 %bits to i1
  br i1 %uniform, label %fill, label %copy
fill:
  %raw = and i64 %bits, -2
  %table = inttoptr i64 %raw to ptr
  %cell = load ptr, ptr %table, align 8, !tbaa !4
  call void @FillRegionCells(ptr %target, ptr %cell, i64 %count)
  ret void
copy:
  %bytes = mul i64 %count, 8
  call void @llvm.memcpy.p0.p0.i64(ptr align 8 %target, ptr align 8 %source, i64 %bytes, i1 false), !tbaa !4
  ret void
}

define ptr @FreezeRegionGroup(ptr %table, ptr %source, i64 %count) alwaysinline {
entry:
  %absent = icmp eq ptr %source, null
  br i1 %absent, label %missing, label %prepare
missing:
  ret ptr null
prepare:
  %bits = ptrtoint ptr %source to i64
  %uniform = trunc i64 %bits to i1
  %raw = and i64 %bits, -2
  %source_table = inttoptr i64 %raw to ptr
  %table_bytes = mul i64 %count, 8
  %cells = getelementptr i8, ptr %table, i64 %table_bytes
  br label %loop
loop:
  %index = phi i64 [ 0, %prepare ], [ %next, %store ]
  %done = icmp eq i64 %index, %count
  br i1 %done, label %exit, label %read
read:
  %position = select i1 %uniform, i64 0, i64 %index
  %slot = getelementptr ptr, ptr %source_table, i64 %position
  %cell = load ptr, ptr %slot, !tbaa !4
  %empty = icmp eq ptr %cell, null
  br i1 %empty, label %store, label %copy
copy:
  %boundary_slot = getelementptr { ptr, ptr }, ptr %cell, i32 0, i32 1
  %boundary = load ptr, ptr %boundary_slot
  %handle = call ptr @MaterializeRegion(ptr %cell, ptr %boundary)
  %target = getelementptr { ptr, ptr }, ptr %cells, i64 %index
  store ptr %handle, ptr %target
  %target_boundary = getelementptr { ptr, ptr }, ptr %target, i32 0, i32 1
  store ptr null, ptr %target_boundary
  br label %store
store:
  %value = phi ptr [ null, %read ], [ %target, %copy ]
  %destination = getelementptr ptr, ptr %table, i64 %index
  store ptr %value, ptr %destination, !tbaa !4
  %next = add i64 %index, 1
  br label %loop
exit:
  ret ptr %table
}

; Build the caller's output cells from a stored value. ProjectStored in
; utils.ll chooses the projector for the static view of the value.

@nil_typ = external constant i8
declare void @InitRegionCell(ptr, ptr)
declare ptr @field_entry(ptr, ptr, i64)
declare i32 @get_offset(ptr, ptr)
declare ptr @RegionOf(ptr) speculatable willreturn mustprogress memory(none, argmem: read, inaccessiblemem: none)

define void @InitProjection(ptr %table, ptr %cells, ptr %groups, i64 %count) {
entry:
  %identity = icmp eq ptr %groups, null
  br label %loop
loop:
  %i = phi i64 [ 0, %entry ], [%next, %advance]
  %end = icmp eq i64 %i, %count
  br i1 %end, label %done, label %slot
slot:
  br i1 %identity, label %bind, label %lookup
lookup:
  %group = getelementptr i32, ptr %groups, i64 %i
  %index = load i32, ptr %group
  %root = zext i32 %index to i64
  br label %bind
bind:
  %at = phi i64 [ %i, %slot ], [ %root, %lookup ]
  %cell = getelementptr { ptr, ptr }, ptr %cells, i64 %at
  %dest = getelementptr ptr, ptr %table, i64 %i
  store ptr %cell, ptr %dest
  %first = icmp eq i64 %at, %i
  br i1 %first, label %init, label %advance
init:
  call void @InitRegionCell(ptr %cell, ptr null)
  br label %advance
advance:
  %next = add i64 %i, 1
  br label %loop
done:
  ret void
}

define void @BindProjected(ptr %table, i32 %i, ptr %handle) alwaysinline {
  %slot = getelementptr ptr, ptr %table, i32 %i
  %cell = load ptr, ptr %slot
  %prior = load ptr, ptr %cell
  %empty = icmp eq ptr %prior, null
  %supplied = icmp ne ptr %handle, null
  %bind = and i1 %empty, %supplied
  br i1 %bind, label %write, label %done
write:
  call void @InitRegionCell(ptr %cell, ptr %handle)
  br label %done
done:
  ret void
}

define void @ProjectLeaf(ptr %descriptor, ptr %value, ptr %table, ptr %cell) {
  %handle = call ptr @RegionOf(ptr %value)
  call void @InitRegionCell(ptr %cell, ptr %handle)
  store ptr %cell, ptr %table
  ret void
}

; ProjectionPlan in compiler/frames/plan.ptalk orders paths by common prefix.
; Depth selects the live prefix. A negative operation reads a field into the
; next path slot. Other operations bind an output cell to the object's own
; region (0), a buffer's storage (1 or 2) or a named region (3 + offset).
%projection_value = type { ptr, ptr, i64, i32, i32 }

define hidden void @ProjectFields(ptr %value, ptr %table, ptr %plan, ptr %owners) noinline {
entry:
  ; Negative counts encode one word per record. Wider layouts keep full
  ; signed operation codes and 32-bit indices.
  %header_count = load i32, ptr %plan
  %packed = icmp slt i32 %header_count, 0
  %size = sub i32 0, %header_count
  %count = select i1 %packed, i32 %size, i32 %header_count
  %height_slot = getelementptr i32, ptr %plan, i32 1
  %height = load i32, ptr %height_slot
  %path = alloca %projection_value, i32 %height, align 8
  %records = getelementptr i32, ptr %plan, i32 2
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %advance ]
  %finished = icmp eq i32 %i, %count
  br i1 %finished, label %done, label %read
read:
  br i1 %packed, label %unpack, label %wide
unpack:
  %item = getelementptr i32, ptr %records, i32 %i
  %bits = load i32, ptr %item
  %packed_depth = and i32 %bits, 31
  %shift_op = lshr i32 %bits, 5
  %code = and i32 %shift_op, 15
  %packed_op = sub i32 %code, 4
  %shift_owner = lshr i32 %bits, 9
  %packed_owner = and i32 %shift_owner, 127
  %packed_slot = lshr i32 %bits, 16
  br label %visit
wide:
  %record = getelementptr [4 x i32], ptr %records, i32 %i
  %row = load <4 x i32>, ptr %record, align 4
  %full_depth = extractelement <4 x i32> %row, i32 0
  %full_op = extractelement <4 x i32> %row, i32 1
  %full_owner = extractelement <4 x i32> %row, i32 2
  %full_slot = extractelement <4 x i32> %row, i32 3
  br label %visit
visit:
  %depth = phi i32 [ %packed_depth, %unpack ], [ %full_depth, %wide ]
  %op = phi i32 [ %packed_op, %unpack ], [ %full_op, %wide ]
  %owner = phi i32 [ %packed_owner, %unpack ], [ %full_owner, %wide ]
  %slot = phi i32 [ %packed_slot, %unpack ], [ %full_slot, %wide ]
  %child = getelementptr %projection_value, ptr %path, i32 %depth
  %parent = getelementptr %projection_value, ptr %child, i32 -1
  %root = icmp eq i32 %depth, 0
  %object = select i1 %root, ptr %value, ptr %parent
  %vtable = load ptr, ptr %object
  %empty = icmp eq ptr %vtable, null
  %tagged = icmp eq ptr %vtable, @nil_typ
  %nil = or i1 %empty, %tagged
  %field = icmp slt i32 %op, 0
  br i1 %field, label %descend, label %bind
descend:
  br i1 %nil, label %absent, label %access
absent:
  store %projection_value zeroinitializer, ptr %child
  br label %advance
access:
  %class_slot = getelementptr ptr, ptr %owners, i32 %owner
  %class = load ptr, ptr %class_slot
  %offset = zext i32 %slot to i64
  %pair = call ptr @field_entry(ptr %vtable, ptr %class, i64 %offset)
  %get = load ptr, ptr %pair
  %address = getelementptr ptr, ptr %object, i32 1
  %data = load ptr, ptr %address
  call void @read_projected_field(ptr %get, ptr %data, i32 %op, ptr %child)
  br label %advance
bind:
  ; Even a nil object can carry its own region. Its children are absent.
  %own = icmp eq i32 %op, 0
  br i1 %own, label %object_region, label %other
object_region:
  %region = call ptr @RegionOf(ptr %object)
  br label %publish
other:
  br i1 %nil, label %advance, label %present
present:
  switch i32 %op, label %named [
    i32 1, label %raw_buffer
    i32 2, label %boxed_buffer
  ]
boxed_buffer:
  %payload = getelementptr ptr, ptr %object, i32 1
  %boxed = load ptr, ptr %payload
  br label %raw_buffer
raw_buffer:
  %raw = phi ptr [ %vtable, %present ], [ %boxed, %boxed_buffer ]
  %header = getelementptr ptr, ptr %raw, i32 -1
  %backing = load ptr, ptr %header, align 8, !invariant.group !5
  br label %publish
named:
  %base_slot = getelementptr ptr, ptr %owners, i32 %owner
  %base = load ptr, ptr %base_slot
  %handle = call ptr @named_region(ptr %object, ptr %vtable, ptr %base, i32 %op)
  br label %publish
publish:
  %result = phi ptr [ %region, %object_region ], [ %backing, %raw_buffer ], [ %handle, %named ]
  call void @BindProjected(ptr %table, i32 %slot, ptr %result)
  br label %advance
advance:
  %next = add i32 %i, 1
  br label %loop
done:
  ret void
}

; A getter's return ABI comes from the declared field type. In particular a
; reference and an erased value can occupy the same space but use different registers.
define internal void @read_projected_field(ptr %get, ptr %data, i32 %op, ptr %child) alwaysinline {
  switch i32 %op, label %invalid [
    i32 -1, label %reference
    i32 -2, label %erased
    i32 -3, label %buffer
    i32 -4, label %nullable_buffer
  ]
reference:
  %ref = call { ptr, ptr, i64, i32, i32 } %get(ptr %data)
  store { ptr, ptr, i64, i32, i32 } %ref, ptr %child
  ret void
erased:
  %box = call { ptr, i192 } %get(ptr %data)
  ; PaulTalk's erased payload begins one word after the tag. The native
  ; aggregate store can align i192 to 16 even when its IR alignment is 8.
  %type = extractvalue { ptr, i192 } %box, 0
  %payload_bits = extractvalue { ptr, i192 } %box, 1
  %payload_slot = getelementptr ptr, ptr %child, i32 1
  store ptr %type, ptr %child
  store i192 %payload_bits, ptr %payload_slot, align 8
  ret void
buffer:
  %bytes = call { ptr } %get(ptr %data)
  store { ptr } %bytes, ptr %child
  ret void
nullable_buffer:
  %maybe = call { ptr, i64 } %get(ptr %data)
  store { ptr, i64 } %maybe, ptr %child
  ret void
invalid:
  unreachable
}

; Named region accessors receive the object as a view of the declaring class.
define internal ptr @named_region(ptr %object, ptr %vtable, ptr %base, i32 %op) alwaysinline {
  %start = call i32 @get_offset(ptr %vtable, ptr %base)
  %member = sub i32 %op, 3
  %index = add i32 %start, %member
  %accessor = getelementptr ptr, ptr %vtable, i32 %index
  %getter = load ptr, ptr %accessor
  %original = load { ptr, ptr, i64, i32, i32 }, ptr %object
  %view = insertvalue { ptr, ptr, i64, i32, i32 } %original, i32 %start, 3
  %handle = call ptr %getter({ ptr, ptr, i64, i32, i32 } %view)
  ret ptr %handle
}

!0 = !{!"coroutine memory"}
!1 = !{!"active frames", !0, i64 0}
!2 = !{!1, !1, i64 0}
!3 = !{!"region frame", !1, i64 0}
!4 = !{!3, !3, i64 0}
!5 = !{}
