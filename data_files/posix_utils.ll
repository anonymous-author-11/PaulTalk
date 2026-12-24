; POSIX-specific utility functions

; Anonymous mappings use the target-specific flags in linux_utils or darwin_utils.
declare ptr @mmap(ptr, i64, i32, i32, i32, i64) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"

declare i32 @mprotect(ptr, i64, i32) mustprogress nocallback nofree nosync nounwind willreturn memory(argmem: readwrite)

declare i32 @madvise(ptr, i64, i32)
declare i32 @getpagesize() mustprogress nofree nounwind willreturn memory(none)
declare ptr @signal(i32, ptr)

declare void @free(ptr)
@anonymous_mmap_flags = external constant i32

define noalias ptr @virtual_reserve(i64 %size) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
  %flags = load i32, ptr @anonymous_mmap_flags
  %result = call noalias ptr @mmap(ptr null, i64 %size, i32 3, i32 %flags, i32 -1, i64 0) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
  ret ptr %result
}

; Anonymous reservations are already writable on POSIX.
define noalias ptr @map_pages(i64 %size) {
  %pages = call ptr @virtual_reserve(i64 %size)
  %failed = icmp eq ptr %pages, inttoptr (i64 -1 to ptr)
  %result = select i1 %failed, ptr null, ptr %pages
  ret ptr %result
}

; virtual_reserve already provides writable memory on POSIX.
define void @virtual_commit(ptr %allocation, i64 %size) {
  ret void
}

; MADV_DONTNEED = 4 (on Linux)
define i1 @virtual_reset(ptr %addr, i64 %size) {
  %result = call i32 @madvise(ptr %addr, i64 %size, i32 4)
  %succeeded = icmp eq i32 %result, 0
  ret i1 %succeeded
}

define void @anoint_trampoline(ptr nocapture %tramp) noinline mustprogress nofree nosync nounwind willreturn memory(argmem: write) {

  ; Calculate page start and adjusted length
  %page_size_32 = call i32 @getpagesize()
  %page_size = zext i32 %page_size_32 to i64
  %page_mask = sub i64 0, %page_size
  %tramp_int = ptrtoint ptr %tramp to i64
  %page_start_int = and i64 %tramp_int, %page_mask
  %offset_in_page = sub i64 %tramp_int, %page_start_int
  %mprotect_len = add i64 %offset_in_page, 24
  %page_start_ptr = inttoptr i64 %page_start_int to ptr

  ; Apply protection PROT_READ | PROT_WRITE | PROT_EXEC
  %result = call i32 @mprotect(ptr %page_start_ptr, i64 %mprotect_len, i32 7)
  ret void
}

define void @os_specific_setup() {
  %ignored = call ptr @signal(i32 13, ptr inttoptr (i64 1 to ptr))
  ret void
}

define void @restore_sigpipe() {
  %default = call ptr @signal(i32 13, ptr null)
  ret void
}

; Backtraces

declare i32 @backtrace(ptr, i32)
declare ptr @backtrace_symbols(ptr, i32)
declare ptr @strncpy(ptr, ptr, i64)
declare i64 @write(i32, ptr, i64)
declare ptr @getcwd(ptr, i64)
declare i32 @isatty(i32)

define void @trace_directory(ptr %data, i32 %length) {
  %size = zext i32 %length to i64
  %cwd = call ptr @getcwd(ptr %data, i64 %size)
  %missing = icmp eq ptr %cwd, null
  br i1 %missing, label %empty, label %done
empty:
  store i8 0, ptr %data
  br label %done
done:
  ret void
}

define i1 @trace_console() {
  %tty = call i32 @isatty(i32 2)
  %enabled = icmp ne i32 %tty, 0
  ret i1 %enabled
}

define i64 @capture_backtrace(i64 %max_frames, ptr %backtrace) {
  %max_frames_32 = trunc i64 %max_frames to i32
  %n_frames_32 = call i32 @backtrace(ptr %backtrace, i32 %max_frames_32)
  %n_frames = zext i32 %n_frames_32 to i64
  ret i64 %n_frames
}

define i32 @trace_stderr(ptr %data, i32 %length) {
  %size = zext i32 %length to i64
  %bytes = call i64 @write(i32 2, ptr %data, i64 %size)
  %n = trunc i64 %bytes to i32
  ret i32 %n
}

define i32 @resolve_frame(i64 %pc, ptr %name, ptr %file, i32 %capacity, i32 %depth) {
entry:
  %outer = icmp sgt i32 %depth, 0
  br i1 %outer, label %done, label %lookup
done:
  ret i32 -1
lookup:
  store i8 0, ptr %file
  store i8 0, ptr %name
  %slot = alloca i64, align 8
  store i64 %pc, ptr %slot
  %symbols = call ptr @backtrace_symbols(ptr %slot, i32 1)
  %failed = icmp eq ptr %symbols, null
  br i1 %failed, label %exit, label %copy
copy:
  %text = load ptr, ptr %symbols
  %size = zext i32 %capacity to i64
  %limit = sub i64 %size, 1
  %end = getelementptr i8, ptr %name, i64 %limit
  store i8 0, ptr %end
  call ptr @strncpy(ptr %name, ptr %text, i64 %limit)
  call void @free(ptr %symbols)
  br label %exit
exit:
  ret i32 0
}
