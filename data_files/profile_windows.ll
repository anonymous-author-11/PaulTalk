source_filename = "profile_windows.ll"

declare i32 @GetCurrentProcessId()
declare i32 @QueryPerformanceCounter(ptr)
declare i32 @QueryPerformanceFrequency(ptr)

define hidden i32 @ProfileProcess() {
  %pid = call i32 @GetCurrentProcessId()
  ret i32 %pid
}

define hidden i64 @ProfileMicros() {
  %timer = alloca i64, align 8
  call i32 @QueryPerformanceCounter(ptr %timer)
  %ticks = load i64, ptr %timer
  call i32 @QueryPerformanceFrequency(ptr %timer)
  %frequency = load i64, ptr %timer
  %seconds = udiv i64 %ticks, %frequency
  %fraction = urem i64 %ticks, %frequency
  %base = mul i64 %seconds, 1000000
  %scaled = mul i64 %fraction, 1000000
  %part = udiv i64 %scaled, %frequency
  %total = add i64 %base, %part
  ret i64 %total
}
