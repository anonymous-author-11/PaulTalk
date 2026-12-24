declare noalias ptr @type_malloc(i64, ptr, ptr) nounwind willreturn allockind("alloc,zeroed") allocsize(0) memory(argmem: readwrite, inaccessiblemem: readwrite)

define weak_odr hidden noalias ptr @AllocateType(ptr %head, i64 %bytes, ptr %current, ptr %committed) noinline mustprogress nofree nounwind willreturn allockind("alloc") memory(argmem: readwrite, inaccessiblemem: readwrite) {
  %first = load ptr, ptr %head, align 8
  %allocation = call noalias ptr @type_malloc(i64 %bytes, ptr %current, ptr %committed)
  store ptr %first, ptr %allocation, align 8
  store ptr %allocation, ptr %head, align 8
  %result = getelementptr i8, ptr %allocation, i64 8
  ret ptr %result
}
