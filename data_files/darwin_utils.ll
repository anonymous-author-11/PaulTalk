; Darwin definitions used by the shared POSIX utility layer.

; MAP_PRIVATE | MAP_ANON
@anonymous_mmap_flags = constant i32 4098
declare ptr @__error() mustprogress nofree nounwind willreturn memory(none)

define i32 @ptalk_errno() mustprogress nofree nounwind willreturn memory(read) {
  %location = call ptr @__error()
  %error = load i32, ptr %location, align 4
  ret i32 %error
}

define void @ptalk_clear_errno() mustprogress nofree nounwind willreturn memory(write) {
  %location = call ptr @__error()
  store i32 0, ptr %location, align 4
  ret void
}
