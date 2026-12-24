; Linux definitions used by the shared POSIX utility layer.

; MAP_PRIVATE | MAP_ANONYMOUS
@anonymous_mmap_flags = constant i32 34
@environ = external global ptr

declare ptr @opendir(ptr nocapture readonly) nounwind
declare ptr @readdir(ptr) nounwind

define hidden ptr @ptalk_opendir(ptr nocapture readonly %path) alwaysinline nounwind {
  %result = call ptr @opendir(ptr %path)
  ret ptr %result
}

define hidden ptr @ptalk_readdir(ptr %directory) alwaysinline nounwind {
  %result = call ptr @readdir(ptr %directory)
  ret ptr %result
}

define ptr @ptalk_environ() nounwind willreturn memory(read) {
  %values = load ptr, ptr @environ, align 8
  ret ptr %values
}

declare ptr @__errno_location() mustprogress nofree nounwind willreturn memory(none)

define i32 @ptalk_errno() mustprogress nofree nounwind willreturn memory(read) {
  %location = call ptr @__errno_location()
  %error = load i32, ptr %location, align 4
  ret i32 %error
}

define void @ptalk_clear_errno() mustprogress nofree nounwind willreturn memory(write) {
  %location = call ptr @__errno_location()
  store i32 0, ptr %location, align 4
  ret void
}

; One process-lifetime wake channel. Resolver callbacks never retain query storage.
@resolver_fd = internal global i32 -1, align 4
@resolver_epoch = internal global i64 0, align 8
declare i32 @eventfd(i32, i32)
declare i32 @eventfd_write(i32, i64)
declare i32 @eventfd_read(i32, ptr)
declare i32 @close(i32)

define i32 @resolution_channel() nounwind {
entry:
  %old = load atomic i32, ptr @resolver_fd acquire, align 4
  %exists = icmp sge i32 %old, 0
  br i1 %exists, label %existing, label %create
existing:
  ret i32 %old
create:
  %fd = call i32 @eventfd(i32 0, i32 526336)
  %failed = icmp slt i32 %fd, 0
  br i1 %failed, label %failure, label %publish
failure:
  ret i32 -1
publish:
  %pair = cmpxchg ptr @resolver_fd, i32 -1, i32 %fd acq_rel acquire, align 4
  %won = extractvalue { i32, i1 } %pair, 1
  br i1 %won, label %created, label %discard
created:
  ret i32 %fd
discard:
  %winner = extractvalue { i32, i1 } %pair, 0
  %ignored = call i32 @close(i32 %fd)
  ret i32 %winner
}

; sigval occupies one unused machine word on the supported 64-bit callback ABIs.
define internal void @resolver_notify(i64 %unused) nounwind {
entry:
  %fd = load atomic i32, ptr @resolver_fd acquire, align 4
  br label %notify
notify:
  %status = call i32 @eventfd_write(i32 %fd, i64 1)
  %ok = icmp eq i32 %status, 0
  br i1 %ok, label %done, label %error
error:
  %code = call i32 @ptalk_errno()
  %interrupted = icmp eq i32 %code, 4
  br i1 %interrupted, label %notify, label %done
done:
  ret void
}

define i64 @resolution_notifier() alwaysinline nounwind willreturn memory(none) {
  ret i64 ptrtoint (ptr @resolver_notify to i64)
}

; Only the event-loop thread reads/drains the counter or changes this epoch.
define i64 @resolution_epoch() alwaysinline nounwind willreturn memory(read) {
  %epoch = load i64, ptr @resolver_epoch, align 8
  ret i64 %epoch
}

define i64 @resolution_drain() nounwind {
entry:
  %count = alloca i64, align 8
  %fd = load atomic i32, ptr @resolver_fd acquire, align 4
  br label %read
read:
  %status = call i32 @eventfd_read(i32 %fd, ptr %count)
  %ok = icmp eq i32 %status, 0
  br i1 %ok, label %advance, label %error
advance:
  %old = load i64, ptr @resolver_epoch, align 8
  %next = add i64 %old, 1
  %epoch = and i64 %next, 9223372036854775807
  store i64 %epoch, ptr @resolver_epoch, align 8
  ret i64 %epoch
error:
  %code = call i32 @ptalk_errno()
  %interrupted = icmp eq i32 %code, 4
  br i1 %interrupted, label %read, label %check_empty
check_empty:
  %empty = icmp eq i32 %code, 11
  br i1 %empty, label %current, label %failure
current:
  %same = load i64, ptr @resolver_epoch, align 8
  ret i64 %same
failure:
  ret i64 -1
}
