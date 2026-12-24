; Test-only shutdown audit. Bound traversal so a duplicate free cannot hang it.
@g_next_region_id = external global i32
@g_region_free_list_head = external global ptr
declare ptr @CreateRegionFromSpec(ptr)
declare ptr @MaterializeRegion(ptr, ptr) alwaysinline mustprogress nofree nounwind willreturn
declare i32 @RegionId(ptr) speculatable willreturn mustprogress memory(none)
declare void @RemoveBoundRegion(ptr)

; Keep the allocations observable through their IDs. An argmem-only write hidden
; behind the specification incorrectly folds either bucket load to its old value.
define internal i1 @test_guard_bucket() alwaysinline {
  %bucket = alloca i32, align 8
  %binding = alloca [6 x ptr], align 8
  %bindings = alloca ptr
  %spec = alloca { ptr, ptr, i64, i64 }, align 8
  %cell = alloca { ptr, ptr }, align 8
  store i32 0, ptr %bucket
  store [6 x ptr] zeroinitializer, ptr %binding
  store ptr %binding, ptr %bindings
  %array_slot = getelementptr { ptr, ptr, i64, i64 }, ptr %spec, i32 0, i32 1
  %count_slot = getelementptr { ptr, ptr, i64, i64 }, ptr %spec, i32 0, i32 2
  %epoch_slot = getelementptr { ptr, ptr, i64, i64 }, ptr %spec, i32 0, i32 3
  store ptr %bucket, ptr %spec
  store ptr %bindings, ptr %array_slot
  store i64 1, ptr %count_slot
  store i64 0, ptr %epoch_slot
  %first = call ptr @CreateRegionFromSpec(ptr %spec)
  %first_id = call i32 @RegionId(ptr %first)
  %first_head = load i32, ptr %bucket
  %first_linked = icmp eq i32 %first_id, %first_head
  call void @RemoveBoundRegion(ptr %first)
  %first_tail = load i32, ptr %bucket
  %first_removed = icmp eq i32 %first_tail, 0
  %destination = getelementptr { ptr, ptr }, ptr %cell, i32 0, i32 1
  store ptr null, ptr %cell
  store ptr %bucket, ptr %destination
  %second = call ptr @MaterializeRegion(ptr %cell, ptr %bucket)
  %second_id = call i32 @RegionId(ptr %second)
  %second_head = load i32, ptr %bucket
  %second_linked = icmp eq i32 %second_id, %second_head
  call void @RemoveBoundRegion(ptr %second)
  %second_tail = load i32, ptr %bucket
  %second_removed = icmp eq i32 %second_tail, 0
  %linked = and i1 %first_linked, %second_linked
  %removed = and i1 %first_removed, %second_removed
  %valid = and i1 %linked, %removed
  ret i1 %valid
}

define { i64, i64 } @test_region_audit() noinline {
entry:
  %guards_valid = call i1 @test_guard_bucket()
  br i1 %guards_valid, label %audit, label %bad
audit:
  %next_id = load i32, ptr @g_next_region_id
  %total = sub i32 %next_id, 1
  %head = load ptr, ptr @g_region_free_list_head
  br label %loop
loop:
  %current = phi ptr [ %head, %audit ], [ %next, %advance ]
  %count = phi i32 [ 0, %audit ], [ %increment, %advance ]
  %empty = icmp eq ptr %current, null
  br i1 %empty, label %finish, label %check
check:
  %bounded = icmp ult i32 %count, %total
  br i1 %bounded, label %advance, label %bad
advance:
  %next = load ptr, ptr %current
  %increment = add i32 %count, 1
  br label %loop
finish:
  %remaining = sub i32 %total, %count
  %live = zext i32 %remaining to i64
  %result = insertvalue { i64, i64 } { i64 0, i64 1 }, i64 %live, 0
  ret { i64, i64 } %result
bad:
  ret { i64, i64 } { i64 -1, i64 0 }
}
