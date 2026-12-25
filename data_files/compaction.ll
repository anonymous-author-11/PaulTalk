source_filename = "compaction.ll"

; Compact one private allocation region at a statement boundary. Work starts
; at the slots supplied by the compiler. The old graph stays readable until
; every copy has been scanned. Only the size words become forwarding links.
;
; %Space and %Segment mirror region_runtime.ll. A work item names the new
; payload, the field layout to scan and the source of type arguments.
; A null argument source selects a class layout. Otherwise this is a buffer.
%Space = type { ptr, ptr, ptr }
%Segment = type { ptr, ptr, i64 }
%Move = type { ptr, ptr, ptr }
%Pass = type { %Space, ptr, ptr, ptr, i64, i64, i64 }

declare ptr @MovableSpace(ptr, i32)
declare i1 @MovableStart(ptr, ptr, i1)
declare i64 @MovableStride(i64)
declare noalias ptr @AllocateMovable(ptr, i64)
declare void @DropMovable(ptr)
declare noalias ptr @calloc(i64, i64)
declare ptr @realloc(ptr, i64)
declare void @free(ptr)
declare void @abort() noreturn nounwind
declare void @llvm.memcpy.p0.p0.i64(ptr noalias nocapture writeonly, ptr noalias nocapture readonly, i64, i1 immarg)
declare {i64, i64} @_size_Default(ptr)
@buffer_typ = external constant i8
@tuple_typ = external constant i8
@union_typ = external constant i8
@any_typ = external constant i8
@function_typ = external constant i8
@coro_typ = external constant i8
@coroutine_typ = external constant i8

define void @CompactRegion(ptr %handle, ptr %roots, i32 %count, i32 %local_holds) {
entry:
  %old = call ptr @MovableSpace(ptr %handle, i32 %local_holds)
  %pinned = icmp eq ptr %old, null
  br i1 %pinned, label %done, label %begin
begin:
  %head = load ptr, ptr %old
  %empty = icmp eq ptr %head, null
  br i1 %empty, label %done, label %start
start:
  %cursor = getelementptr %Space, ptr %old, i32 0, i32 1
  %end = load ptr, ptr %cursor
  %used = getelementptr %Segment, ptr %head, i32 0, i32 1
  store ptr %end, ptr %used
  %pass = alloca %Pass, align 8
  store %Pass zeroinitializer, ptr %pass
  %source = getelementptr %Pass, ptr %pass, i32 0, i32 1
  store ptr %head, ptr %source
  %lookup = getelementptr %Pass, ptr %pass, i32 0, i32 2
  ; A single segment needs just one cache entry (mask zero).
  %entry_slot = alloca ptr, align 8
  store ptr null, ptr %entry_slot
  %older = load ptr, ptr %head
  %single = icmp eq ptr %older, null
  br i1 %single, label %scan, label %allocate
allocate:
  ; Until growth reaches the 1 MiB cap, each segment at least doubles
  ; the previous capacity. The whole chain spans less than 2 MiB of data.
  %capacity = getelementptr %Segment, ptr %head, i32 0, i32 2
  %size = load i64, ptr %capacity
  %small = icmp ult i64 %size, 1048576
  %slots = select i1 %small, i64 64, i64 8192
  %mask = sub i64 %slots, 1
  %mask_slot = getelementptr %Pass, ptr %pass, i32 0, i32 6
  store i64 %mask, ptr %mask_slot
  %cache = call ptr @calloc(i64 %slots, i64 8)
  %failed = icmp eq ptr %cache, null
  br i1 %failed, label %done, label %scan
scan:
  %heap = phi ptr [ null, %start ], [ %cache, %allocate ]
  %table = phi ptr [ %entry_slot, %start ], [ %cache, %allocate ]
  store ptr %table, ptr %lookup
  %ready = call i1 @trace_roots(ptr %pass, ptr %roots, i32 %count, i1 false)
  br i1 %ready, label %next, label %pinned_graph
next:
  %length = getelementptr %Pass, ptr %pass, i32 0, i32 4
  %limit = load i64, ptr %length
  %complete = icmp eq i64 %limit, 0
  br i1 %complete, label %commit, label %visit
visit:
  ; Pop before scanning. Children reuse these slots, so the stack stores
  ; only pending scans, even for linked lists with millions of objects.
  %i = sub i64 %limit, 1
  store i64 %i, ptr %length
  %tasks = getelementptr %Pass, ptr %pass, i32 0, i32 3
  %items = load ptr, ptr %tasks
  %item = getelementptr %Move, ptr %items, i64 %i
  %ok = call i1 @trace_move(ptr %pass, ptr %item)
  br i1 %ok, label %next, label %pinned_graph
commit:
  call i1 @trace_roots(ptr %pass, ptr %roots, i32 %count, i1 true)
  ; probe compact
  call void @DropMovable(ptr %old)
  call void @llvm.memcpy.p0.p0.i64(ptr %old, ptr %pass, i64 24, i1 false)
  br label %finish
pinned_graph:
  ; A live coroutine or an unavailable layout prevents moving this graph.
  ; Restore the old allocation sizes so a later statement can retry.
  call void @undo_moves(ptr %head)
  call void @DropMovable(ptr %pass)
  br label %finish
finish:
  %stack = getelementptr %Pass, ptr %pass, i32 0, i32 3
  %data = load ptr, ptr %stack
  call void @free(ptr %data)
  call void @free(ptr %heap)
  br label %done
done:
  ret void
}

; Each segment's bitmap already reserves the first two bits for its header.
; Use bit zero during a pass to remember which segments could contain links.
define internal ptr @segment_map(ptr %block) alwaysinline {
  %slot = getelementptr %Segment, ptr %block, i32 0, i32 2
  %bytes = load i64, ptr %slot
  %map = getelementptr i8, ptr %block, i64 %bytes
  ret ptr %map
}

define internal void @undo_moves(ptr %head) {
entry:
  br label %segment
segment:
  %block = phi ptr [ %head, %entry ], [ %older, %advance ]
  %map = call ptr @segment_map(ptr %block)
  %bits = load i8, ptr %map
  %visited = trunc i8 %bits to i1
  br i1 %visited, label %scan, label %advance
scan:
  %clean = and i8 %bits, -2
  store i8 %clean, ptr %map
  %first = getelementptr %Segment, ptr %block, i64 1
  %cursor = getelementptr %Segment, ptr %block, i32 0, i32 1
  %end = load ptr, ptr %cursor
  br label %loop
loop:
  %header = phi ptr [ %first, %scan ], [ %next, %step ]
  %done = icmp eq ptr %header, %end
  br i1 %done, label %advance, label %read
read:
  %word = load i64, ptr %header
  %forwarded = trunc i64 %word to i1
  br i1 %forwarded, label %undo, label %step
undo:
  %address = and i64 %word, -2
  %to = inttoptr i64 %address to ptr
  %copy = getelementptr i64, ptr %to, i64 -1
  %bytes = load i64, ptr %copy
  store i64 %bytes, ptr %header
  br label %step
step:
  %length = phi i64 [ %word, %read ], [ %bytes, %undo ]
  %size = lshr i64 %length, 1
  %stride = call i64 @MovableStride(i64 %size)
  %next = getelementptr i8, ptr %header, i64 %stride
  br label %loop
advance:
  %older = load ptr, ptr %block
  %last = icmp eq ptr %older, null
  br i1 %last, label %exit, label %segment
exit:
  ret void
}

; Check membership before reading any allocation header. A buffer can have
; come from another region or directly from foreign code. Cache the most
; recently seen segment per 64 KiB range, checking both bounds on every hit.
define internal i1 @in_segment(ptr %segment, ptr %object) alwaysinline {
  %first = getelementptr i8, ptr %segment, i64 32
  %end = getelementptr %Segment, ptr %segment, i32 0, i32 1
  %past = load ptr, ptr %end
  %lo = icmp uge ptr %object, %first
  %hi = icmp ult ptr %object, %past
  %ok = and i1 %lo, %hi
  ret i1 %ok
}

define internal ptr @segment_for(ptr %pass, ptr %object) {
entry:
  %address = ptrtoint ptr %object to i64
  %page = lshr i64 %address, 16
  %mask_slot = getelementptr %Pass, ptr %pass, i32 0, i32 6
  %mask = load i64, ptr %mask_slot
  %index = and i64 %page, %mask
  %lookup = getelementptr %Pass, ptr %pass, i32 0, i32 2
  %cache = load ptr, ptr %lookup
  %slot = getelementptr ptr, ptr %cache, i64 %index
  %last = load ptr, ptr %slot
  %empty = icmp eq ptr %last, null
  br i1 %empty, label %start, label %check
check:
  %hit = call i1 @in_segment(ptr %last, ptr %object)
  br i1 %hit, label %inside, label %start
start:
  %source = getelementptr %Pass, ptr %pass, i32 0, i32 1
  %head = load ptr, ptr %source
  br label %search
search:
  %block = phi ptr [ %head, %start ], [ %previous, %miss ]
  %found = call i1 @in_segment(ptr %block, ptr %object)
  br i1 %found, label %save, label %miss
miss:
  %previous = load ptr, ptr %block
  %done = icmp eq ptr %previous, null
  br i1 %done, label %outside, label %search
save:
  ; Every forwarded allocation passes through this cache. Mark on a miss
  ; so later evictions cannot hide a segment from rollback.
  %map = call ptr @segment_map(ptr %block)
  %bits = load i8, ptr %map
  %visited = or i8 %bits, 1
  store i8 %visited, ptr %map
  store ptr %block, ptr %slot
  br label %inside
inside:
  %owner = phi ptr [ %last, %check ], [ %block, %save ]
  ret ptr %owner
outside:
  ret ptr null
}

define internal void @push_move(ptr %pass, ptr %to, ptr %format, ptr %params) {
entry:
  %stack = getelementptr %Pass, ptr %pass, i32 0, i32 3
  %length = getelementptr %Pass, ptr %pass, i32 0, i32 4
  %capacity = getelementptr %Pass, ptr %pass, i32 0, i32 5
  %base = load ptr, ptr %stack
  %count = load i64, ptr %length
  %slots = load i64, ptr %capacity
  %full = icmp eq i64 %count, %slots
  br i1 %full, label %grow, label %add
grow:
  %twice = shl i64 %slots, 1
  %first = icmp eq i64 %slots, 0
  %size = select i1 %first, i64 128, i64 %twice
  %bytes = mul i64 %size, 24
  %new = call ptr @realloc(ptr %base, i64 %bytes)
  %failed = icmp eq ptr %new, null
  br i1 %failed, label %abort, label %resize
abort:
  call void @abort()
  unreachable
resize:
  store ptr %new, ptr %stack
  store i64 %size, ptr %capacity
  br label %add
add:
  %items = phi ptr [ %base, %entry ], [ %new, %resize ]
  %item = getelementptr %Move, ptr %items, i64 %count
  %layout = getelementptr %Move, ptr %item, i64 0, i32 1
  %arguments = getelementptr %Move, ptr %item, i64 0, i32 2
  store ptr %to, ptr %item
  store ptr %format, ptr %layout
  store ptr %params, ptr %arguments
  %next = add i64 %count, 1
  store i64 %next, ptr %length
  ret void
}

; Forward before following children, so aliases and cycles share one copy.
define internal ptr @forward(ptr %pass, ptr %from, ptr %format, ptr %params) {
entry:
  %header = getelementptr i64, ptr %from, i64 -1
  %word = load i64, ptr %header
  %moved = trunc i64 %word to i1
  br i1 %moved, label %seen, label %copy
seen:
  %address = and i64 %word, -2
  %prior = inttoptr i64 %address to ptr
  ret ptr %prior
copy:
  %size = lshr i64 %word, 1
  %to = call ptr @AllocateMovable(ptr %pass, i64 %size)
  call void @llvm.memcpy.p0.p0.i64(ptr %to, ptr %from, i64 %size, i1 false)
  %bits = ptrtoint ptr %to to i64
  %link = or i64 %bits, 1
  store i64 %link, ptr %header
  call void @push_move(ptr %pass, ptr %to, ptr %format, ptr %params)
  ret ptr %to
}

; Objects use their dynamic vtable, including through interface and inherited
; views. The last hash bucket is followed by the matcher, projection and layout.
define internal ptr @class_layout(ptr %table) alwaysinline {
  %mask_slot = getelementptr i64, ptr %table, i64 2
  %mask = load i64, ptr %mask_slot
  %slot = getelementptr ptr, ptr %table, i64 4
  %hashes = load ptr, ptr %slot
  %index = add i64 %mask, 3
  %layout_slot = getelementptr ptr, ptr %hashes, i64 %index
  %layout = load ptr, ptr %layout_slot
  ret ptr %layout
}

define internal i1 @trace_roots(ptr %pass, ptr %roots, i32 %count, i1 %publish) {
entry:
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %visit ]
  %done = icmp eq i32 %i, %count
  br i1 %done, label %exit, label %visit
visit:
  %slot = getelementptr [2 x ptr], ptr %roots, i32 %i, i32 0
  %root = load ptr, ptr %slot
  %type = getelementptr ptr, ptr %slot, i32 1
  %desc = load ptr, ptr %type
  %ok = call i1 @trace_root(ptr %pass, ptr %root, ptr %desc, i1 %publish)
  %next = add i32 %i, 1
  br i1 %ok, label %loop, label %fail
fail:
  ret i1 false
exit:
  ret i1 true
}

; During discovery rewrite a temporary copy of an unboxed root. The commit
; traversal encounters only forwarding links and can update the actual slot.
define internal i1 @trace_root(ptr %pass, ptr %root, ptr %desc, i1 %publish) {
entry:
  %object = icmp eq ptr %desc, null
  br i1 %object, label %direct, label %typed
direct:
  %done = call i1 @trace_object(ptr %pass, ptr %root, i1 %publish)
  ret i1 %done
typed:
  br i1 %publish, label %commit, label %prepare
commit:
  %updated = call i1 @trace_applied(ptr %pass, ptr %root, ptr %desc)
  ret i1 %updated
prepare:
  %shape = call {i64, i64} @applied_size(ptr %desc)
  %size = extractvalue {i64, i64} %shape, 0
  %scratch = call ptr @calloc(i64 1, i64 %size)
  %empty = icmp eq ptr %scratch, null
  br i1 %empty, label %fail, label %visit
visit:
  call void @llvm.memcpy.p0.p0.i64(ptr %scratch, ptr %root, i64 %size, i1 false)
  %ok = call i1 @trace_applied(ptr %pass, ptr %scratch, ptr %desc)
  call void @free(ptr %scratch)
  ret i1 %ok
fail:
  ret i1 false
}

define internal i1 @trace_object(ptr %pass, ptr %value, i1 %publish) {
entry:
  %table = load ptr, ptr %value, align 1
  %empty = icmp eq ptr %table, null
  br i1 %empty, label %exit, label %check
check:
  %slot = getelementptr ptr, ptr %table, i32 9
  %size = load ptr, ptr %slot
  %object = icmp eq ptr %size, @_size_Default
  br i1 %object, label %read, label %exit
read:
  %data = getelementptr ptr, ptr %value, i32 1
  %p = load ptr, ptr %data, align 1
  %block = call ptr @segment_for(ptr %pass, ptr %p)
  %local = icmp ne ptr %block, null
  br i1 %local, label %copy, label %exit
copy:
  %layout = call ptr @class_layout(ptr %table)
  %unknown = icmp eq ptr %layout, null
  br i1 %unknown, label %fail, label %forward
forward:
  %moved = call ptr @forward(ptr %pass, ptr %p, ptr %layout, ptr null)
  br i1 %publish, label %update, label %exit
update:
  store ptr %moved, ptr %data, align 1
  br label %exit
fail:
  ret i1 false
exit:
  ret i1 true
}

; Buffer pointers skip the region word, which travels with the allocation.
; The element's layout follows the buffer entry, or comes from the next
; descriptor in a dynamically applied Buffer[T].
define internal i1 @trace_buffer(ptr %pass, ptr %field, ptr %element, ptr %params) {
entry:
  %data = load ptr, ptr %field, align 1
  %empty = icmp eq ptr %data, null
  br i1 %empty, label %exit, label %check
check:
  %base = getelementptr i8, ptr %data, i64 -8
  %block = call ptr @segment_for(ptr %pass, ptr %base)
  %local = icmp ne ptr %block, null
  br i1 %local, label %copy, label %exit
copy:
  %start = call i1 @MovableStart(ptr %block, ptr %base, i1 false)
  %known = icmp ne ptr %params, null
  %ready = and i1 %start, %known
  br i1 %ready, label %forward, label %fail
forward:
  %new = call ptr @forward(ptr %pass, ptr %base, ptr %element, ptr %params)
  %payload = getelementptr i8, ptr %new, i64 8
  store ptr %payload, ptr %field, align 1
  br label %exit
fail:
  ret i1 false
exit:
  ret i1 true
}

; A type argument names its applied type. Its size callback supplies the
; actual unboxed stride and alignment, exactly as for the field accessors.
define internal {i64, i64} @applied_size(ptr %descriptor) alwaysinline {
  %table = load ptr, ptr %descriptor
  %slot = getelementptr ptr, ptr %table, i64 9
  %size = load ptr, ptr %slot
  %info = call {i64, i64} %size(ptr %descriptor)
  ret {i64, i64} %info
}

define internal ptr @field_parameter(ptr %layout, ptr %params) alwaysinline {
  %offset = getelementptr i32, ptr %layout, i32 1
  %index = load i32, ptr %offset
  %slot = getelementptr ptr, ptr %params, i32 %index
  %descriptor = load ptr, ptr %slot, align 1
  ret ptr %descriptor
}

define internal {i64, i64} @field_size(ptr %layout, ptr %params) {
entry:
  %dynamic = icmp eq ptr %layout, null
  br i1 %dynamic, label %applied, label %check
check:
  %kind = load i32, ptr %layout
  %generic = icmp eq i32 %kind, 4
  br i1 %generic, label %parameter, label %fixed
parameter:
  %type = call ptr @field_parameter(ptr %layout, ptr %params)
  br label %applied
applied:
  %desc = phi ptr [ %params, %entry ], [ %type, %parameter ]
  %info = call {i64, i64} @applied_size(ptr %desc)
  ret {i64, i64} %info
fixed:
  %length = getelementptr i32, ptr %layout, i32 1
  %boundary = getelementptr i32, ptr %layout, i32 2
  %n = load i32, ptr %length
  %a = load i32, ptr %boundary
  %size = zext i32 %n to i64
  %alignment = zext i32 %a to i64
  %first = insertvalue {i64, i64} poison, i64 %size, 0
  %pair = insertvalue {i64, i64} %first, i64 %alignment, 1
  ret {i64, i64} %pair
}

; Read the complete item before scanning. The scan can reuse its slot.
define internal i1 @trace_move(ptr %pass, ptr %item) {
entry:
  %format = getelementptr %Move, ptr %item, i32 0, i32 1
  %arguments = getelementptr %Move, ptr %item, i32 0, i32 2
  %data = load ptr, ptr %item
  %layout = load ptr, ptr %format
  %params = load ptr, ptr %arguments
  %header = getelementptr i64, ptr %data, i64 -1
  %word = load i64, ptr %header
  %size = lshr i64 %word, 1
  %object = icmp eq ptr %params, null
  br i1 %object, label %fields, label %buffer
fields:
  %prefix = load i32, ptr %layout
  %start = zext i32 %prefix to i64
  %first = getelementptr i32, ptr %layout, i32 1
  %done = call i1 @trace_fields(ptr %pass, ptr %data, i64 %size, i64 %start, ptr %first, ptr %data)
  ret i1 %done
buffer:
  %ok = call i1 @trace_elements(ptr %pass, ptr %data, i64 %size, ptr %layout, ptr %params)
  ret i1 %ok
}

define internal i64 @align_field(i64 %offset, i64 %align) alwaysinline {
  %mask = sub i64 %align, 1
  %past = add i64 %offset, %mask
  %negative = sub i64 0, %align
  %aligned = and i64 %past, %negative
  ret i64 %aligned
}

define internal ptr @next_field(ptr %layout) alwaysinline {
  %length = getelementptr i32, ptr %layout, i32 3
  %words = load i32, ptr %length
  %next = getelementptr i32, ptr %layout, i32 %words
  ret ptr %next
}

define internal i1 @trace_fields(ptr %pass, ptr %data, i64 %size, i64 %start, ptr %first, ptr %params) {
entry:
  br label %loop
loop:
  %cursor = phi i64 [ %start, %entry ], [ %end, %visit ]
  %layout = phi ptr [ %first, %entry ], [ %next, %visit ]
  %op = load i32, ptr %layout
  %done = icmp eq i32 %op, 0
  br i1 %done, label %exit, label %field
field:
  %shape = call {i64, i64} @field_size(ptr %layout, ptr %params)
  %bytes = extractvalue {i64, i64} %shape, 0
  %align = extractvalue {i64, i64} %shape, 1
  %at = call i64 @align_field(i64 %cursor, i64 %align)
  %end = add i64 %at, %bytes
  %fits = icmp ule i64 %end, %size
  br i1 %fits, label %visit, label %fail
visit:
  %p = getelementptr i8, ptr %data, i64 %at
  %ok = call i1 @trace_value(ptr %pass, ptr %p, ptr %layout, ptr %params)
  %next = call ptr @next_field(ptr %layout)
  br i1 %ok, label %loop, label %fail
exit:
  ret i1 true
fail:
  ret i1 false
}

define internal i1 @trace_elements(ptr %pass, ptr %data, i64 %size, ptr %layout, ptr %params) {
entry:
  %dynamic = icmp eq ptr %layout, null
  br i1 %dynamic, label %applied, label %check
check:
  %op = load i32, ptr %layout
  switch i32 %op, label %fixed [ i32 1, label %exit
                                 i32 4, label %parameter ]
parameter:
  %arg = call ptr @field_parameter(ptr %layout, ptr %params)
  br label %applied
applied:
  %desc = phi ptr [ %params, %entry ], [ %arg, %parameter ]
  %table = load ptr, ptr %desc
  %skip = call i1 @scalar_type(ptr %table)
  br i1 %skip, label %exit, label %fixed
fixed:
  %shape = call {i64, i64} @field_size(ptr %layout, ptr %params)
  %stride = extractvalue {i64, i64} %shape, 0
  %empty = icmp eq i64 %stride, 0
  br i1 %empty, label %exit, label %loop
loop:
  %at = phi i64 [ 8, %fixed ], [ %next, %visit ]
  %done = icmp eq i64 %at, %size
  br i1 %done, label %exit, label %bound
bound:
  %next = add i64 %at, %stride
  %fits = icmp ule i64 %next, %size
  br i1 %fits, label %visit, label %fail
visit:
  %p = getelementptr i8, ptr %data, i64 %at
  %ok = call i1 @trace_value(ptr %pass, ptr %p, ptr %layout, ptr %params)
  br i1 %ok, label %loop, label %fail
exit:
  ret i1 true
fail:
  ret i1 false
}

; Match the field records in classes/tracing.ptalk. If a buffer's element
; type comes from its parent's applied descriptor there is no static record.
define internal i1 @trace_value(ptr %pass, ptr %value, ptr %layout, ptr %params) {
entry:
  %dynamic = icmp eq ptr %layout, null
  br i1 %dynamic, label %applied, label %read
read:
  %op = load i32, ptr %layout
  %child = getelementptr i32, ptr %layout, i32 4
  switch i32 %op, label %pin [ i32 1, label %scalar
                                i32 2, label %object
                                i32 3, label %buffer
                                i32 4, label %parameter
                                i32 5, label %tuple
                                i32 6, label %tagged
                                i32 7, label %callback
                                i32 9, label %continuation ]
scalar:
  ret i1 true
object:
  %a = call i1 @trace_object(ptr %pass, ptr %value, i1 true)
  ret i1 %a
buffer:
  %b = call i1 @trace_buffer(ptr %pass, ptr %value, ptr %child, ptr %params)
  ret i1 %b
parameter:
  %type = call ptr @field_parameter(ptr %layout, ptr %params)
  br label %applied
applied:
  %desc = phi ptr [ %type, %parameter ], [ %params, %entry ]
  %c = call i1 @trace_applied(ptr %pass, ptr %value, ptr %desc)
  ret i1 %c
tuple:
  %length = getelementptr i32, ptr %layout, i32 1
  %n = load i32, ptr %length
  %size = zext i32 %n to i64
  %d = call i1 @trace_fields(ptr %pass, ptr %value, i64 %size, i64 0, ptr %child, ptr %params)
  ret i1 %d
tagged:
  %e = call i1 @trace_tagged(ptr %pass, ptr %value, ptr %layout, ptr %params)
  ret i1 %e
callback:
  %f = call i1 @stable_callback(ptr %pass, ptr %value)
  ret i1 %f
continuation:
  %vacant = call i1 @empty_continuation(ptr %value)
  ret i1 %vacant
pin:
  ret i1 false
}

; The first word is the Coro tag or the Coroutine state pointer. Unused
; capacity is zeroed. A populated slot may conceal references on a saved stack.
define internal i1 @empty_continuation(ptr %value) alwaysinline {
  %first = load ptr, ptr %value, align 1
  %empty = icmp eq ptr %first, null
  ret i1 %empty
}

; A trampoline in this space can contain addresses in its machine code.
; A function in the executable is independent of the moved storage.
define internal i1 @stable_callback(ptr %pass, ptr %value) {
  %fn = load ptr, ptr %value, align 1
  %block = call ptr @segment_for(ptr %pass, ptr %fn)
  %stable = icmp eq ptr %block, null
  ret i1 %stable
}

define internal i1 @scalar_type(ptr %table) alwaysinline {
  %slot = getelementptr ptr, ptr %table, i64 9
  %size = load ptr, ptr %slot
  %object = icmp eq ptr %size, @_size_Default
  %tuple = icmp eq ptr %table, @tuple_typ
  %buffer = icmp eq ptr %table, @buffer_typ
  %union = icmp eq ptr %table, @union_typ
  %any = icmp eq ptr %table, @any_typ
  %fn = icmp eq ptr %table, @function_typ
  %coro = icmp eq ptr %table, @coro_typ
  %stack = icmp eq ptr %table, @coroutine_typ
  %pair = or i1 %object, %tuple
  %aggregate = or i1 %buffer, %union
  %erased = or i1 %any, %fn
  %suspended = or i1 %coro, %stack
  %first = or i1 %pair, %aggregate
  %second = or i1 %erased, %suspended
  %ref = or i1 %first, %second
  %scalar = xor i1 %ref, true
  ret i1 %scalar
}

define internal i1 @trace_applied(ptr %pass, ptr %value, ptr %desc) {
entry:
  %table = load ptr, ptr %desc
  %slot = getelementptr ptr, ptr %table, i64 9
  %size = load ptr, ptr %slot
  %ordinary = icmp eq ptr %size, @_size_Default
  br i1 %ordinary, label %object, label %other
object:
  %a = call i1 @trace_object(ptr %pass, ptr %value, i1 true)
  ret i1 %a
other:
  %is_buffer = icmp eq ptr %table, @buffer_typ
  %args = getelementptr ptr, ptr %desc, i64 1
  br i1 %is_buffer, label %buffer, label %aggregate
buffer:
  %element = load ptr, ptr %args
  %b = call i1 @trace_buffer(ptr %pass, ptr %value, ptr null, ptr %element)
  ret i1 %b
aggregate:
  %is_tuple = icmp eq ptr %table, @tuple_typ
  br i1 %is_tuple, label %tuple, label %other_tags
tuple:
  %c = call i1 @trace_tuple(ptr %pass, ptr %value, ptr %args)
  ret i1 %c
other_tags:
  %union = icmp eq ptr %table, @union_typ
  %any = icmp eq ptr %table, @any_typ
  %boxed = or i1 %union, %any
  br i1 %boxed, label %tagged, label %function
tagged:
  %d = call i1 @trace_tagged(ptr %pass, ptr %value, ptr null, ptr %desc)
  ret i1 %d
function:
  %fn = icmp eq ptr %table, @function_typ
  br i1 %fn, label %callback, label %other_type
callback:
  %e = call i1 @stable_callback(ptr %pass, ptr %value)
  ret i1 %e
other_type:
  %coro = icmp eq ptr %table, @coro_typ
  %stack = icmp eq ptr %table, @coroutine_typ
  %suspended = or i1 %coro, %stack
  br i1 %suspended, label %continuation, label %plain
continuation:
  %vacant = call i1 @empty_continuation(ptr %value)
  ret i1 %vacant
plain:
  %scalar = call i1 @scalar_type(ptr %table)
  ret i1 %scalar
}

define internal i1 @trace_tuple(ptr %pass, ptr %data, ptr %members) {
entry:
  br label %loop
loop:
  %cursor = phi i64 [ 0, %entry ], [ %end, %next ]
  %slot = phi ptr [ %members, %entry ], [ %after, %next ]
  %desc = load ptr, ptr %slot
  %done = icmp eq ptr %desc, null
  br i1 %done, label %exit, label %field
field:
  %shape = call {i64, i64} @applied_size(ptr %desc)
  %bytes = extractvalue {i64, i64} %shape, 0
  %align = extractvalue {i64, i64} %shape, 1
  %at = call i64 @align_field(i64 %cursor, i64 %align)
  %end = add i64 %at, %bytes
  %table = load ptr, ptr %desc
  %scalar = call i1 @scalar_type(ptr %table)
  br i1 %scalar, label %next, label %visit
visit:
  %p = getelementptr i8, ptr %data, i64 %at
  %ok = call i1 @trace_applied(ptr %pass, ptr %p, ptr %desc)
  br i1 %ok, label %next, label %fail
next:
  %after = getelementptr ptr, ptr %slot, i64 1
  br label %loop
exit:
  ret i1 true
fail:
  ret i1 false
}

; A union carrying an object uses the object's own vtable as its tag.
; A bare buffer tag needs the declared element layout as well. Pin an
; erased aggregate whose representation cannot be recovered from the tag.
define internal i1 @trace_tagged(ptr %pass, ptr %value, ptr %layout, ptr %params) {
entry:
  %tag = load ptr, ptr %value, align 1
  %empty = icmp eq ptr %tag, null
  br i1 %empty, label %exit, label %read
read:
  %slot = getelementptr ptr, ptr %tag, i64 9
  %size = load ptr, ptr %slot
  %ordinary = icmp eq ptr %size, @_size_Default
  br i1 %ordinary, label %object, label %other
object:
  %a = call i1 @trace_object(ptr %pass, ptr %value, i1 true)
  ret i1 %a
other:
  %is_buffer = icmp eq ptr %tag, @buffer_typ
  %known = icmp ne ptr %layout, null
  %typed = and i1 %known, %is_buffer
  br i1 %typed, label %buffer, label %scalar
buffer:
  %span = getelementptr i32, ptr %layout, i32 3
  %words = load i32, ptr %span
  %arm = icmp ugt i32 %words, 4
  br i1 %arm, label %check, label %fail
check:
  %child = getelementptr i32, ptr %layout, i32 4
  %kind = load i32, ptr %child
  %direct = icmp eq i32 %kind, 3
  %arg = icmp eq i32 %kind, 4
  %buffer_type = or i1 %direct, %arg
  %end = call ptr @next_field(ptr %layout)
  %after = call ptr @next_field(ptr %child)
  %single = icmp eq ptr %end, %after
  %valid = and i1 %single, %buffer_type
  br i1 %valid, label %visit, label %fail
visit:
  %payload = getelementptr ptr, ptr %value, i32 1
  %ok = call i1 @trace_value(ptr %pass, ptr %payload, ptr %child, ptr %params)
  ret i1 %ok
scalar:
  %plain = call i1 @scalar_type(ptr %tag)
  ret i1 %plain
exit:
  ret i1 true
fail:
  ret i1 false
}
