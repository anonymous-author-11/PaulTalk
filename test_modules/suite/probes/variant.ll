@__global_argc = external global i32
@__global_argv = external global ptr
declare i32 @atoi(ptr)
define i32 @borrow_variant() noinline {
  %count = load i32, ptr @__global_argc
  %has_argument = icmp sgt i32 %count, 1
  br i1 %has_argument, label %argument, label %default
argument:
  %arguments = load ptr, ptr @__global_argv
  %slot = getelementptr ptr, ptr %arguments, i64 1
  %text = load ptr, ptr %slot
  %value = call i32 @atoi(ptr %text)
  ret i32 %value
default:
  ret i32 0
}
