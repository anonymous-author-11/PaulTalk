; Two examples of what CoroEntry would emit for a named function. The
; adapter calls the function directly, so only its arguments need storage.
declare ptr @prepare(ptr, ptr, i64)
declare ptr @arguments(ptr)
declare void @begin_body(ptr)
declare void @complete(ptr) noreturn
declare void @llvm.memcpy.p0.p0.i64(ptr, ptr, i64, i1 immarg)
declare void @slices.waves.park({ptr}, {ptr})
declare void @slices.exchange.request({ptr}, {ptr})

define internal {ptr} @capture({ptr} %owner, ptr %entry, {ptr} %input, i64 %bytes) alwaysinline {
  %region = extractvalue {ptr} %owner, 0
  %source = extractvalue {ptr} %input, 0
  %task = call ptr @prepare(ptr %region, ptr %entry, i64 %bytes)
  %dest = call ptr @arguments(ptr %task)
  call void @llvm.memcpy.p0.p0.i64(ptr %dest, ptr %source, i64 %bytes, i1 false)
  %result = insertvalue {ptr} poison, ptr %task, 0
  ret {ptr} %result
}

define {ptr} @defer_park({ptr} %owner, {ptr} %input, i64 %bytes) alwaysinline {
  %task = call {ptr} @capture({ptr} %owner, ptr @park_entry, {ptr} %input, i64 %bytes)
  ret {ptr} %task
}

define internal preserve_nonecc void @park_entry(ptr %task, ptr %args) noinline noreturn "frame-pointer"="all" {
  call void @begin_body(ptr %task)
  %self = insertvalue {ptr} poison, ptr %task, 0
  %input = insertvalue {ptr} poison, ptr %args, 0
  call void @slices.waves.park({ptr} %self, {ptr} %input) alwaysinline
  call void @complete(ptr %task)
  unreachable
}

define {ptr} @defer_request({ptr} %owner, {ptr} %input, i64 %bytes) alwaysinline {
  %task = call {ptr} @capture({ptr} %owner, ptr @request_entry, {ptr} %input, i64 %bytes)
  ret {ptr} %task
}

define internal preserve_nonecc void @request_entry(ptr %task, ptr %args) noinline noreturn "frame-pointer"="all" {
  call void @begin_body(ptr %task)
  %self = insertvalue {ptr} poison, ptr %task, 0
  %input = insertvalue {ptr} poison, ptr %args, 0
  call void @slices.exchange.request({ptr} %self, {ptr} %input) alwaysinline
  call void @complete(ptr %task)
  unreachable
}
