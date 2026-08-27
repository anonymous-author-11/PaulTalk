
; POSIX-specific utility functions

; For Linux/iOS - void* mmap(void *addr, size_t length, int prot, int flags, int fd, off_t offset);
; We'll use fd = -1 and offset = 0 for anonymous mapping.
; Pointers are i64 on x64/ARM64, size_t is i64.
declare ptr @mmap(ptr, i64, i32, i32, i32, i64) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"

; For Linux/iOS - int munmap(void *addr, size_t length);
declare i32 @munmap(ptr allocptr nocapture noundef, i64) mustprogress nounwind willreturn allockind("free") memory(argmem: readwrite, inaccessiblemem: readwrite)

; For Linux/iOS - int mprotect(void *addr, size_t len, int prot);
declare i32 @mprotect(ptr, i64, i32) mustprogress nocallback nofree nosync nounwind willreturn memory(argmem: readwrite)

declare i32 @madvise(ptr, i64, i32)
declare i32 @getpagesize() mustprogress nofree nounwind willreturn memory(none)
declare ptr @signal(i32, ptr)

declare void @free(ptr)
@anonymous_mmap_flags = external constant i32

; Define an OS-agnostic wrapper around mmap to reserve memory
define noalias ptr @virtual_reserve(i64 %size) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
	%flags = load i32, ptr @anonymous_mmap_flags
	%result = call noalias ptr @mmap(ptr null, i64 %size, i32 3, i32 %flags, i32 -1, i64 0) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
	ret ptr %result
}

; Define an OS-agnostic wrapper to commit memory
; On posix this is a no-op
define void @virtual_commit(ptr %allocation, i64 %size) {
  ret void
}

; MADV_DONTNEED = 4 (on Linux)
define i1 @virtual_reset(ptr %addr, i64 %size) {
  %result = call i32 @madvise(ptr %addr, i64 %size, i32 4)
  %succeeded = icmp eq i32 %result, 0
  ret i1 %succeeded
}

; Define an OS-agnostic wrapper around mprotect
define void @anoint_trampoline(ptr %tramp) mustprogress nofree nosync nounwind willreturn memory(argmem: readwrite) {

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

; Backtrace facilities

declare i32 @backtrace(ptr, i32)
declare ptr @backtrace_symbols(ptr, i32)
declare i32 @printf(ptr, ...)
@backtrace_string = constant [10 x i8] c"%lld: %s\0A\00"

define i64 @capture_backtrace(i64 %max_frames, ptr %backtrace) {
  %max_frames_32 = trunc i64 %max_frames to i32
  %n_frames_32 = call i32 @backtrace(ptr %backtrace, i32 %max_frames_32)
  %n_frames = zext i32 %n_frames_32 to i64
  ret i64 %n_frames
}

define void @print_backtrace(ptr %backtrace, i64 %n_frames) {
entry:
  %start_indvar = sub i64 %n_frames, 1
  %n_frames_32 = trunc i64 %n_frames to i32
  %symbols = call ptr @backtrace_symbols(ptr %backtrace, i32 %n_frames_32)
  %zero_frames = icmp eq i64 %n_frames, 0
  br i1 %zero_frames, label %exit, label %loop
loop:
  %indvars.iv = phi i64 [ %start_indvar, %entry ], [ %indvars.iv.next, %loop ]
  %gep = getelementptr inbounds ptr, ptr %symbols, i64 %indvars.iv
  %str = load ptr, ptr %gep
  %print = call i32 (ptr, ...) @printf(ptr @backtrace_string, i64 %indvars.iv, ptr %str)
  %indvars.iv.next = sub nsw i64 %indvars.iv, 1
  %exitcond.not = icmp slt i64 %indvars.iv.next, 0
  br i1 %exitcond.not, label %exit, label %loop
exit:
  call void @free(ptr %symbols)
  ret void
}
