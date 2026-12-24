; Darwin definitions used by the shared POSIX utility layer.

; MAP_PRIVATE | MAP_ANON
@anonymous_mmap_flags = constant i32 4098
declare ptr @_NSGetEnviron() nounwind

define ptr @ptalk_environ() nounwind {
  %location = call ptr @_NSGetEnviron()
  %values = load ptr, ptr %location, align 8
  ret ptr %values
}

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

; Called by libinfo while the event-loop thread handles the reply message.
define internal void @resolver_reply(i32 %error, ptr %result, ptr nocapture %context) nounwind {
  %result_slot = getelementptr i64, ptr %context, i64 1
  store ptr %result, ptr %result_slot, align 8
  %error_slot = getelementptr i64, ptr %context, i64 2
  %wide = sext i32 %error to i64
  store i64 %wide, ptr %error_slot, align 8
  %done = getelementptr i64, ptr %context, i64 3
  store i64 1, ptr %done, align 8
  ret void
}

define i64 @resolution_receiver() alwaysinline nounwind willreturn memory(none) {
  ret i64 ptrtoint (ptr @resolver_reply to i64)
}
