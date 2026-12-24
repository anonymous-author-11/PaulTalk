; Appended only to an experimental copy of region_runtime.ll.
; The table variant uses { header, boundary, previous handle, next handle }.
; The runner can instead put the three links in the private RegionHeader.
; The existing 32-bit handle encoding and allocator annotations are unchanged.

@boundary_audit = external constant i1
@bound_live = global i32 0
@bound_reaped = global i32 0
@bound_skipped = global i32 0

define noalias nonnull ptr @BoundCreate(ptr %boundary) alwaysinline {
  %handle = call noalias nonnull ptr @CreateRegion()
  %slot = call ptr addrspace(272) @RegionSlotFromHandle(ptr %handle)
  %tag = getelementptr %RegionSlot, ptr addrspace(272) %slot, i32 0, i32 1
  %previous = getelementptr %RegionSlot, ptr addrspace(272) %slot, i32 0, i32 2
  %next = getelementptr %RegionSlot, ptr addrspace(272) %slot, i32 0, i32 3
  %registered = icmp ne ptr %boundary, null
  br i1 %registered, label %link, label %unregistered
unregistered:
  store ptr null, ptr addrspace(272) %tag
  store ptr null, ptr addrspace(272) %previous
  store ptr null, ptr addrspace(272) %next
  br label %count
link:
  %head = load ptr, ptr %boundary
  store ptr %boundary, ptr addrspace(272) %tag
  store ptr null, ptr addrspace(272) %previous
  store ptr %head, ptr addrspace(272) %next
  %has_head = icmp ne ptr %head, null
  br i1 %has_head, label %backlink, label %publish
backlink:
  %head_slot = call ptr addrspace(272) @RegionSlotFromHandle(ptr %head)
  %head_previous = getelementptr %RegionSlot, ptr addrspace(272) %head_slot, i32 0, i32 2
  store ptr %handle, ptr addrspace(272) %head_previous
  br label %publish
publish:
  store ptr %handle, ptr %boundary
  br label %count
count:
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %increment, label %exit
increment:
  %live = load i32, ptr @bound_live
  %more = add i32 %live, 1
  store i32 %more, ptr @bound_live
  br label %exit
exit:
  ret ptr %handle
}

define void @BoundRemove(ptr %handle) alwaysinline {
  %slot = call ptr addrspace(272) @RegionSlotFromHandle(ptr %handle)
  %tag = getelementptr %RegionSlot, ptr addrspace(272) %slot, i32 0, i32 1
  %previous_slot = getelementptr %RegionSlot, ptr addrspace(272) %slot, i32 0, i32 2
  %next_slot = getelementptr %RegionSlot, ptr addrspace(272) %slot, i32 0, i32 3
  %boundary = load ptr, ptr addrspace(272) %tag
  %registered = icmp ne ptr %boundary, null
  br i1 %registered, label %unlink, label %clear
unlink:
  %previous = load ptr, ptr addrspace(272) %previous_slot
  %next = load ptr, ptr addrspace(272) %next_slot
  %has_previous = icmp ne ptr %previous, null
  br i1 %has_previous, label %middle, label %head
middle:
  %previous_node = call ptr addrspace(272) @RegionSlotFromHandle(ptr %previous)
  %previous_next = getelementptr %RegionSlot, ptr addrspace(272) %previous_node, i32 0, i32 3
  store ptr %next, ptr addrspace(272) %previous_next
  br label %backlink
head:
  store ptr %next, ptr %boundary
  br label %backlink
backlink:
  %has_next = icmp ne ptr %next, null
  br i1 %has_next, label %update_next, label %clear
update_next:
  %next_node = call ptr addrspace(272) @RegionSlotFromHandle(ptr %next)
  %next_previous = getelementptr %RegionSlot, ptr addrspace(272) %next_node, i32 0, i32 2
  store ptr %previous, ptr addrspace(272) %next_previous
  br label %clear
clear:
  store ptr null, ptr addrspace(272) %tag
  store ptr null, ptr addrspace(272) %previous_slot
  store ptr null, ptr addrspace(272) %next_slot
  call void @RemoveRegionExact(ptr %handle)
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %decrement, label %exit
decrement:
  %live = load i32, ptr @bound_live
  %less = sub i32 %live, 1
  store i32 %less, ptr @bound_live
  br label %exit
exit:
  ret void
}

define void @BoundReap(ptr %boundary) alwaysinline {
entry:
  %active = icmp ne ptr %boundary, null
  br i1 %active, label %loop, label %exit
loop:
  %head = load ptr, ptr %boundary
  %empty = icmp eq ptr %head, null
  br i1 %empty, label %exit, label %remove
remove:
  call void @BoundRemove(ptr %head)
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %increment, label %loop
increment:
  %reaped = load i32, ptr @bound_reaped
  %more = add i32 %reaped, 1
  store i32 %more, ptr @bound_reaped
  br label %loop
exit:
  ret void
}

define void @BoundRemoveChecked(ptr %handle, i64 %expected) alwaysinline {
  %generation = call i64 @RegionGeneration(ptr %handle)
  %same = icmp eq i64 %generation, %expected
  br i1 %same, label %remove, label %skip
remove:
  call void @BoundRemove(ptr %handle)
  br label %exit
skip:
  %audit = load i1, ptr @boundary_audit
  br i1 %audit, label %increment, label %exit
increment:
  %skipped = load i32, ptr @bound_skipped
  %more = add i32 %skipped, 1
  store i32 %more, ptr @bound_skipped
  br label %exit
exit:
  ret void
}
