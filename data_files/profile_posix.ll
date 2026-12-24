source_filename = "profile_posix.ll"

declare i32 @getpid()
declare i32 @gettimeofday(ptr, ptr)

define hidden i32 @ProfileProcess() {
  %pid = call i32 @getpid()
  ret i32 %pid
}

define hidden i64 @ProfileMicros() {
  %time = alloca [2 x i64], align 8
  %usec = getelementptr i64, ptr %time, i32 1
  store i64 0, ptr %usec
  call i32 @gettimeofday(ptr %time, ptr null)
  %seconds = load i64, ptr %time
  %part = load i64, ptr %usec
  %base = mul i64 %seconds, 1000000
  %total = add i64 %base, %part
  ret i64 %total
}
