; The parent measures its native resources. A subprocess writing to a pipe
; must emit just its ordinary output.
declare i32 @strcmp(ptr, ptr)
@probe_child = private constant [6 x i8] c"child\00"

define internal void @finish_tests() {
  %argc = load i32, ptr @__global_argc
  %has_args = icmp sgt i32 %argc, 1
  br i1 %has_args, label %argument, label %report
argument:
  %argv = load ptr, ptr @__global_argv
  %slot = getelementptr ptr, ptr %argv, i64 1
  %first = load ptr, ptr %slot
  %cmp = call i32 @strcmp(ptr %first, ptr @probe_child)
  %child = icmp eq i32 %cmp, 0
  br i1 %child, label %done, label %report
report:
  call void @print_counters()
  br label %done
done:
  ret void
}
