; This probe is linked only into performance fixtures. Keep process elapsed
; time separately, including startup, pipe draining and teardown.
@benchmark_start = internal global i64 0
@benchmark_format = private constant [16 x i8] c"\0APTALK_US %lld\0A\00"
declare i32 @atexit(ptr)

define internal void @start_benchmark() {
  call i32 @atexit(ptr @finish_benchmark)
  %now = call i64 @ProfileMicros()
  store i64 %now, ptr @benchmark_start
  ret void
}

define internal void @finish_benchmark() {
  %end = call i64 @ProfileMicros()
  %begin = load i64, ptr @benchmark_start
  %us = sub i64 %end, %begin
  call i32 (ptr, ...) @printf(ptr @benchmark_format, i64 %us)
  ret void
}
