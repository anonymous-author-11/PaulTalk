declare noalias ptr @GC_malloc(i64) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
declare noalias ptr @GC_malloc_uncollectable(i64) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
declare void @GC_noop1(i64) nofree nounwind willreturn memory(inaccessiblemem: readwrite)

define void @KeepAlive(i64 %word) alwaysinline nofree nounwind willreturn memory(inaccessiblemem: readwrite) {
  call void @GC_noop1(i64 %word)
  ret void
}

define noalias ptr @bump_malloc_wrapper(i64 noundef %size, ptr %current_ptr, ptr %committed_ptr) memory(none, argmem: readwrite, inaccessiblemem: readwrite) noinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
  %result = tail call noalias ptr @GC_malloc(i64 noundef %size) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc"
  ret ptr %result
}

; Cache records remain live and keep any GC-managed child descriptors reachable.
define weak_odr hidden noalias ptr @type_malloc(i64 %size, ptr %current, ptr %committed) alwaysinline mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) memory(inaccessiblemem: readwrite) {
  %result = call noalias ptr @GC_malloc_uncollectable(i64 %size)
  ret ptr %result
}
