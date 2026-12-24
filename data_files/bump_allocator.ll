declare noalias ptr @bump_malloc_inner(i64, ptr, ptr) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"

define void @KeepAlive(i64 %word) alwaysinline nounwind willreturn memory(none) {
  ret void
}

define noalias ptr @bump_malloc_wrapper(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) memory(none, argmem: readwrite, inaccessiblemem: readwrite) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
  %result = tail call noalias ptr @bump_malloc_inner(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
  ret ptr %result
}

define weak_odr hidden noalias ptr @type_malloc(i64 %size, ptr %current, ptr %committed) alwaysinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) memory(argmem: readwrite, inaccessiblemem: readwrite) {
  %result = call noalias ptr @bump_malloc_wrapper(i64 %size, ptr %current, ptr %committed)
  ret ptr %result
}
