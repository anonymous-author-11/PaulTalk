; Experimental bounded resumer storage. Eligibility is checked using the saved
; upper bound and the actual caller SP and alloca addresses. Larger overlaps
; retain the production region-backed path; no job-frame size is assumed here.
define internal { ptr, ptr, i1 } @scheduler_backup(ptr %body, ptr %active, ptr %image, ptr %sp) alwaysinline {
entry:
  %top_slot = getelementptr %effect_body, ptr %body, i32 0, i32 3
  %top = load ptr, ptr %top_slot, !tbaa !4
  ; The image includes the recovery return word at SP-8 and at most 32 bytes
  ; above SP. Both local records must lie beyond the overwritten range.
  %limit = getelementptr i8, ptr %sp, i64 32
  %fits = icmp ule ptr %top, %limit
  %active_safe = icmp uge ptr %active, %top
  %image_safe = icmp uge ptr %image, %top
  %storage_safe = and i1 %active_safe, %image_safe
  %local = and i1 %fits, %storage_safe
  br i1 %local, label %stack, label %heap
stack:
  store %coroutine_saved zeroinitializer, ptr %active, !tbaa !4
  %region_slot = getelementptr %effect_body, ptr %body, i32 0, i32 5
  %region = load ptr, ptr %region_slot, !tbaa !11
  %active_region = getelementptr %effect_active, ptr %active, i32 0, i32 1
  %active_body = getelementptr %effect_active, ptr %active, i32 0, i32 2
  %state_size = getelementptr %coroutine_saved, ptr %active, i32 0, i32 7
  %body_size = ptrtoint ptr getelementptr (%effect_body, ptr null, i32 1) to i64
  store ptr %region, ptr %active_region, !tbaa !11
  store ptr %body, ptr %active_body, !tbaa !27
  store i64 %body_size, ptr %state_size, !tbaa !4
  %copy = call ptr @displaced_copy_slot(ptr %active)
  %capacity = getelementptr %stack_copy, ptr %copy, i32 0, i32 2
  store ptr %image, ptr %copy, !tbaa !4
  store i64 40, ptr %capacity, !tbaa !4
  br label %exit
heap:
  %created = call ptr @effect_backup(ptr %body)
  %created_region = call ptr @region_of(ptr %created)
  br label %exit
exit:
  %record = phi ptr [ %active, %stack ], [ %created, %heap ]
  %handle = phi ptr [ %region, %stack ], [ %created_region, %heap ]
  %release = phi i1 [ false, %stack ], [ true, %heap ]
  %result0 = insertvalue { ptr, ptr, i1 } poison, ptr %record, 0
  %result1 = insertvalue { ptr, ptr, i1 } %result0, ptr %handle, 1
  %result2 = insertvalue { ptr, ptr, i1 } %result1, i1 %release, 2
  ret { ptr, ptr, i1 } %result2
}
