; Windows runtime services

; Virtual memory and process startup

declare ptr @VirtualAlloc(ptr, i64, i32, i32) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
declare i32 @VirtualFree(ptr nocapture noundef, i64, i32) mustprogress nounwind willreturn memory(inaccessiblemem: readwrite)
declare i32 @VirtualProtect(ptr nocapture, i64, i32, ptr nocapture writeonly) mustprogress nocallback nofree nosync nounwind willreturn memory(argmem: write, inaccessiblemem: readwrite)

; Allocate writable pages for the region table and slabs.
define noalias ptr @map_pages(i64 %size) {
  %pages = call ptr @VirtualAlloc(ptr null, i64 %size, i32 12288, i32 4)
  ret ptr %pages
}

; Reserve address space (MEM_RESERVE) for storage committed in increments.
define noalias ptr @virtual_reserve(i64 %size) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(0) "alloc-family"="malloc" {
  %result = call noalias ptr @VirtualAlloc(ptr null, i64 %size, i32 8192, i32 4) mustprogress nofree nounwind willreturn allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
  ret ptr %result
}

; Commit the pages as the cursor advances.
declare void @abort() noreturn nounwind
define void @virtual_commit(ptr %allocation, i64 %size) optnone noinline {
  %result = call ptr @VirtualAlloc(ptr %allocation, i64 %size, i32 4096, i32 4)
  %failed = icmp eq ptr %result, null
  br i1 %failed, label %abort, label %done
abort:
  call void @abort()
  unreachable
done:
  ret void
}

; Keep OS bookkeeping outlined so an unused trampoline setup can disappear.
define void @anoint_trampoline(ptr nocapture %tramp) noinline mustprogress nofree nosync nounwind willreturn memory(argmem: write) {
  %old_protection = alloca i32
  %result = call i32 @VirtualProtect(ptr %tramp, i64 24, i32 64, ptr %old_protection) memory(argmem: write, inaccessiblemem: readwrite)
  ret void
}

; MEM_DECOMMIT = 0x4000 = 16384
; For dwFreeType = MEM_DECOMMIT, the dwSize parameter is the size of the region to decommit.
define i1 @virtual_reset(ptr %addr, i64 %size) {
  %result = call i32 @VirtualFree(ptr %addr, i64 %size, i32 16384)
  %succeeded = icmp ne i32 %result, 0
  ret i1 %succeeded
}

%struct._EXCEPTION_RECORD = type { i32, i32, ptr, ptr, i32, [15 x i64] }
declare ptr @AddVectoredExceptionHandler(i32 noundef, ptr noundef)
@last_fault_addr = internal global ptr null

define void @os_specific_setup() {
  %registration = call ptr @AddVectoredExceptionHandler(i32 1, ptr @PageFaultHandler)
  ret void
}

define i32 @PageFaultHandler(ptr %exception) mustprogress optnone noinline uwtable {
entry:
  %record = load ptr, ptr %exception, align 8
  %code = load i32, ptr %record, align 8
  %access_violation = icmp eq i32 %code, -1073741819
  br i1 %access_violation, label %fault, label %unhandled
fault:
  ; ExceptionInformation[1] contains the address the instruction tried to access.
  %slot = getelementptr inbounds %struct._EXCEPTION_RECORD, ptr %record, i32 0, i32 5, i32 1
  %address = load ptr, ptr %slot, align 8
  %last = load ptr, ptr @last_fault_addr
  %repeated = icmp eq ptr %address, %last
  br i1 %repeated, label %unhandled, label %commit
commit:
  store ptr %address, ptr @last_fault_addr
  %page = call ptr @VirtualAlloc(ptr %address, i64 noundef 4096, i32 noundef 4096, i32 noundef 4)
  %failed = icmp eq ptr %page, null
  br i1 %failed, label %unhandled, label %retry
unhandled:
  ret i32 0
retry:
  ret i32 -1
}

define void @ptalk_set_startup_attributes(ptr %startup, ptr %attributes) alwaysinline mustprogress nofree nosync nounwind willreturn memory(argmem: write) {
  %slot = getelementptr i8, ptr %startup, i64 104
  store ptr %attributes, ptr %slot, align 8
  ret void
}

; Cancelled resolver work may still use Winsock providers after signalling completion.
; Keep one reference until process termination, initialized only on first resolver use.
@resolver_once = internal global ptr null, align 8
declare i32 @InitOnceExecuteOnce(ptr, ptr, ptr, ptr)
declare i32 @WSAStartup(i16, ptr)
declare i32 @GetLastError()

define internal i32 @resolver_initialize(ptr %once, ptr %status, ptr %context) nounwind {
  %data = alloca [408 x i8], align 8
  %code = call i32 @WSAStartup(i16 514, ptr %data)
  store i32 %code, ptr %status, align 4
  %ok = icmp eq i32 %code, 0
  %result = zext i1 %ok to i32
  ret i32 %result
}

define i32 @resolution_startup() nounwind {
entry:
  %status = alloca i32, align 4
  store i32 0, ptr %status, align 4
  %ok = call i32 @InitOnceExecuteOnce(ptr @resolver_once, ptr @resolver_initialize, ptr %status, ptr null)
  %succeeded = icmp ne i32 %ok, 0
  br i1 %succeeded, label %done, label %error
done:
  ret i32 0
error:
  %code = load i32, ptr %status, align 4
  %has_error = icmp ne i32 %code, 0
  br i1 %has_error, label %startup_error, label %once_error
startup_error:
  ret i32 %code
once_error:
  %last_error = call i32 @GetLastError()
  ret i32 %last_error
}

; Stack traces across native frames and suspended handlers

declare i32 @printf(ptr, ...) memory(argmem: readwrite, inaccessiblemem: readwrite)
declare ptr @GetCurrentProcess() local_unnamed_addr
declare i32 @SymInitialize(ptr noundef, ptr noundef, i32 noundef) local_unnamed_addr
declare void @llvm.memset.p0.i64(ptr nocapture writeonly, i8, i64, i1 immarg)
declare i32 @SymFromInlineContext(ptr, i64, i32, ptr, ptr)
declare i32 @SymGetLineFromInlineContext(ptr, i64, i32, i64, ptr, ptr)
declare i32 @SymAddrIncludeInlineTrace(ptr, i64)
declare i32 @SymQueryInlineTrace(ptr, i64, i32, i64, i64, ptr, ptr)
declare i32 @SymGetOptions()
declare i32 @SymSetOptions(i32)
declare ptr @strncpy(ptr, ptr, i64)
declare i32 @_write(i32, ptr, i32)
declare ptr @_getcwd(ptr, i32)
declare i64 @GetStdHandle(i32)
declare i32 @GetConsoleMode(i64, ptr)

declare void @RtlCaptureContext(ptr)
declare ptr @RtlLookupFunctionEntry(i64, ptr, ptr)

declare ptr @GetCurrentThread()
declare i32 @StackWalk64(i32, ptr, ptr, ptr, ptr, ptr, ptr, ptr, ptr)
declare void @AcquireSRWLockExclusive(ptr)
declare void @ReleaseSRWLockExclusive(ptr)

%native_frame = type { [5 x { i64, i16, i32 }], ptr, [4 x i64], i32, i32, [3 x i64], [112 x i8] }
@trace_lock = internal global ptr null, align 8

%struct._CONTEXT = type { i64, i64, i64, i64, i64, i64, i32, i32, i16, i16, i16, i16, i16, i16, i32, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, i64, %union.anon, [26 x %struct._M128A], i64, i64, i64, i64, i64, i64 }
%union.anon = type { %struct._XSAVE_FORMAT }
%struct._XSAVE_FORMAT = type { i16, i16, i8, i8, i16, i32, i16, i16, i32, i16, i16, i32, i32, [8 x %struct._M128A], [16 x %struct._M128A], [96 x i8] }
%struct._M128A = type { i64, i64 }

; SYMBOL_INFO has an 88-byte header including the first name byte. Reserve
; space for the full name in the same allocation required by DbgHelp.
%symbol_info = type { i32, i32, [2 x i64], i32, i32, i64, i32, i64, i64,
                      i32, i32, i32, i32, i32, [256 x i8] }
%source_line = type { i32, ptr, i32, ptr, i64 }
@symbols_ready = internal global i1 false

define void @trace_directory(ptr %data, i32 %length) {
  %cwd = call ptr @_getcwd(ptr %data, i32 %length)
  %missing = icmp eq ptr %cwd, null
  br i1 %missing, label %empty, label %done
empty:
  store i8 0, ptr %data
  br label %done
done:
  ret void
}

define i1 @trace_console() {
  %mode = alloca i32
  store i32 0, ptr %mode
  %stderr = call i64 @GetStdHandle(i32 -12)
  %ok = call i32 @GetConsoleMode(i64 %stderr, ptr %mode)
  %console = icmp ne i32 %ok, 0
  %flags = load i32, ptr %mode
  %vt = and i32 %flags, 5
  %ansi = icmp eq i32 %vt, 5
  %enabled = and i1 %console, %ansi
  ret i1 %enabled
}

define i32 @trace_stderr(ptr %data, i32 %length) {
  %n = call i32 @_write(i32 2, ptr %data, i32 %length)
  ret i32 %n
}

; Depth zero is the innermost call. The final level is the native function
; (INLINE_FRAME_CONTEXT_IGNORE). An explicit native trace asks for it directly.
define internal i32 @trace_context(ptr %process, i64 %pc, i32 %depth) {
entry:
  %first = icmp sle i32 %depth, 0
  br i1 %first, label %direct, label %outer
direct:
  ret i32 %depth
outer:
  %count = call i32 @SymAddrIncludeInlineTrace(ptr %process, i64 %pc)
  %invalid = icmp ugt i32 %depth, %count
  br i1 %invalid, label %end, label %check
check:
  %last = icmp eq i32 %depth, %count
  br i1 %last, label %native, label %query
native:
  ret i32 -1
query:
  %context = alloca i32
  %index = alloca i32
  %ok = call i32 @SymQueryInlineTrace(ptr %process, i64 %pc, i32 0, i64 %pc, i64 %pc, ptr %context, ptr %index)
  %valid = icmp ne i32 %ok, 0
  br i1 %valid, label %inline, label %end
inline:
  %base = load i32, ptr %context
  %result = add i32 %base, %depth
  ret i32 %result
end:
  ret i32 -2
}

; DbgHelp owns the strings it returns. Copy both before releasing its lock.
; Return zero for an unresolved address and -1 at the end of its inline chain.
define i32 @resolve_frame(i64 %pc, ptr %name, ptr %file, i32 %capacity, i32 %depth) {
entry:
  store i8 0, ptr %name
  store i8 0, ptr %file
  %limit = zext i32 %capacity to i64
  %max = sub i64 %limit, 1
  %name_end = getelementptr i8, ptr %name, i64 %max
  %file_end = getelementptr i8, ptr %file, i64 %max
  store i8 0, ptr %name_end
  store i8 0, ptr %file_end
  call void @AcquireSRWLockExclusive(ptr @trace_lock)
  %process = call ptr @GetCurrentProcess()
  %ready = load i1, ptr @symbols_ready
  br i1 %ready, label %select, label %init
init:
  %options = call i32 @SymGetOptions()
  %lines = or i32 %options, 16
  call i32 @SymSetOptions(i32 %lines)
  %initialized = call i32 @SymInitialize(ptr %process, ptr null, i32 1)
  %ok = icmp ne i32 %initialized, 0
  store i1 %ok, ptr @symbols_ready
  br i1 %ok, label %select, label %unavailable
unavailable:
  %later = icmp sgt i32 %depth, 0
  %failed = select i1 %later, i32 -1, i32 0
  br label %finish
select:
  %ctx = call i32 @trace_context(ptr %process, i64 %pc, i32 %depth)
  %done = icmp eq i32 %ctx, -2
  br i1 %done, label %finish, label %lookup
lookup:
  ; Only accept a name or line from the function that contains the call.
  ; Otherwise a private outlined helper inherits its neighbour's public name.
  %image = alloca i64, align 8
  %entry_ptr = call ptr @RtlLookupFunctionEntry(i64 %pc, ptr %image, ptr null)
  %known = icmp ne ptr %entry_ptr, null
  br i1 %known, label %function, label %symbolize
function:
  %base = load i64, ptr %image
  %rva = load i32, ptr %entry_ptr
  %offset = zext i32 %rva to i64
  %start = add i64 %base, %offset
  br label %symbolize
symbolize:
  %lower = phi i64 [ %start, %function ], [ %pc, %lookup ]
  %symbol = alloca %symbol_info, align 8
  %bytes = ptrtoint ptr getelementptr (%symbol_info, ptr null, i32 1) to i64
  call void @llvm.memset.p0.i64(ptr align 8 %symbol, i8 0, i64 %bytes, i1 false)
  %size = getelementptr %symbol_info, ptr %symbol, i32 0, i32 13
  store i32 255, ptr %size
  store i32 88, ptr %symbol
  %found = call i32 @SymFromInlineContext(ptr %process, i64 %pc, i32 %ctx, ptr null, ptr %symbol)
  %valid = icmp ne i32 %found, 0
  br i1 %valid, label %check_name, label %location
check_name:
  %address = getelementptr %symbol_info, ptr %symbol, i32 0, i32 8
  %value = load i64, ptr %address
  %inside = icmp uge i64 %value, %lower
  br i1 %inside, label %copy_name, label %location
copy_name:
  %label = getelementptr %symbol_info, ptr %symbol, i32 0, i32 14
  call ptr @strncpy(ptr %name, ptr %label, i64 %max)
  br label %location
location:
  %line = alloca %source_line, align 8
  %displacement = alloca i32, align 4
  store i32 40, ptr %line
  %located = call i32 @SymGetLineFromInlineContext(ptr %process, i64 %pc, i32 %ctx, i64 0, ptr %displacement, ptr %line)
  %has_line = icmp ne i32 %located, 0
  br i1 %has_line, label %check_line, label %finish
check_line:
  %where = getelementptr %source_line, ptr %line, i32 0, i32 4
  %at = load i64, ptr %where
  %same = icmp uge i64 %at, %lower
  br i1 %same, label %copy_line, label %finish
copy_line:
  %path = getelementptr %source_line, ptr %line, i32 0, i32 3
  %source = load ptr, ptr %path
  call ptr @strncpy(ptr %file, ptr %source, i64 %max)
  %number = getelementptr %source_line, ptr %line, i32 0, i32 2
  %row = load i32, ptr %number
  br label %finish
finish:
  %result = phi i32 [ %failed, %unavailable ], [ -1, %select ], [ 0, %location ], [ 0, %check_line ], [ %row, %copy_line ]
  call void @ReleaseSRWLockExclusive(ptr @trace_lock)
  ret i32 %result
}

define i64 @capture_backtrace(i64 %max_frames, ptr %backtrace) {
entry:
  %context = alloca %struct._CONTEXT, align 16
  %frame = alloca %native_frame, align 8
  %empty = icmp eq i64 %max_frames, 0
  br i1 %empty, label %exit, label %start
start:
  call void @RtlCaptureContext(ptr %context)
  %rip = getelementptr inbounds %struct._CONTEXT, ptr %context, i32 0, i32 37
  %rsp = getelementptr inbounds %struct._CONTEXT, ptr %context, i32 0, i32 25
  %rbp = getelementptr inbounds %struct._CONTEXT, ptr %context, i32 0, i32 26
  %ip = load i64, ptr %rip
  %sp = load i64, ptr %rsp
  %fp = load i64, ptr %rbp
  store %native_frame zeroinitializer, ptr %frame, align 8
  %pc = getelementptr %native_frame, ptr %frame, i32 0, i32 0, i32 0
  %stack = getelementptr %native_frame, ptr %frame, i32 0, i32 0, i32 3
  %base = getelementptr %native_frame, ptr %frame, i32 0, i32 0, i32 2
  %pc0 = insertvalue { i64, i16, i32 } zeroinitializer, i64 %ip, 0
  %pc1 = insertvalue { i64, i16, i32 } %pc0, i32 3, 2
  %stack0 = insertvalue { i64, i16, i32 } zeroinitializer, i64 %sp, 0
  %stack1 = insertvalue { i64, i16, i32 } %stack0, i32 3, 2
  %base0 = insertvalue { i64, i16, i32 } zeroinitializer, i64 %fp, 0
  %base1 = insertvalue { i64, i16, i32 } %base0, i32 3, 2
  store { i64, i16, i32 } %pc1, ptr %pc
  store { i64, i16, i32 } %stack1, ptr %stack
  store { i64, i16, i32 } %base1, ptr %base
  %process = call ptr @GetCurrentProcess()
  %thread = call ptr @GetCurrentThread()
  call void @AcquireSRWLockExclusive(ptr @trace_lock)
  br label %walk
walk:
  %count = phi i64 [ 0, %start ], [ %next, %advance ]
  %ok = call i32 @StackWalk64(i32 34404, ptr %process, ptr %thread, ptr %frame, ptr %context, ptr null, ptr @trace_function, ptr @trace_module, ptr null)
  %address = load i64, ptr %pc
  %failed = icmp eq i32 %ok, 0
  %end = icmp eq i64 %address, 0
  %done = or i1 %failed, %end
  br i1 %done, label %finish, label %record
record:
  %result = getelementptr i64, ptr %backtrace, i64 %count
  store i64 %address, ptr %result
  %next = add i64 %count, 1
  br label %advance
advance:
  %full = icmp eq i64 %next, %max_frames
  br i1 %full, label %incomplete, label %walk
incomplete:
  br label %finish
finish:
  %total = phi i64 [ %count, %walk ], [ %next, %incomplete ]
  call void @ReleaseSRWLockExclusive(ptr @trace_lock)
  br label %exit
exit:
  %returned = phi i64 [ 0, %entry ], [ %total, %finish ]
  ret i64 %returned
}

define internal ptr @trace_function(ptr %reader, i64 %address) {
  %base = alloca i64, align 8
  %function = call ptr @RtlLookupFunctionEntry(i64 %address, ptr %base, ptr null)
  ret ptr %function
}

define internal i64 @trace_module(ptr %reader, i64 %address) {
  %base = alloca i64, align 8
  store i64 0, ptr %base
  %function = call ptr @RtlLookupFunctionEntry(i64 %address, ptr %base, ptr null)
  %address_base = load i64, ptr %base
  ret i64 %address_base
}
