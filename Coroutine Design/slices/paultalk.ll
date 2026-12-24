; The PaulTalk frontend represents both Buffer and function values as
; one-field structs. Match that signature in both directions across FFI.
declare ptr @bind_body(ptr, ptr, ptr, ptr, i64)
declare void @begin_body(ptr)
declare void @complete(ptr) noreturn
declare i64 @saved_bytes(ptr)
declare void @scope(ptr, ptr, ptr)
declare void @suspend(ptr, ptr, ptr, ptr, ptr, i64)
declare void @invoke(ptr, ptr)

; A deferred call keeps the original PaulTalk body alongside its inputs.
define {ptr} @deferred({ptr} %owner, {ptr} %body, {ptr} %input, i64 %bytes) alwaysinline {
  %region = extractvalue {ptr} %owner, 0
  %src = extractvalue {ptr} %input, 0
  %fn = extractvalue {ptr} %body, 0
  %task = call ptr @bind_body(ptr %region, ptr @start_body, ptr %fn, ptr %src, i64 %bytes)
  %result = insertvalue {ptr} poison, ptr %task, 0
  ret {ptr} %result
}

define internal preserve_nonecc void @start_body(ptr %task, ptr %args) noinline noreturn {
  call void @begin_body(ptr %task)
  %body = load ptr, ptr %args
  %data = getelementptr ptr, ptr %args, i32 1
  %self = insertvalue {ptr} poison, ptr %task, 0
  %input = insertvalue {ptr} poison, ptr %data, 0
  call void %body({ptr} %self, {ptr} %input)
  call void @complete(ptr %task)
  unreachable
}

; A scoped call borrows its inputs for the duration of the block.
define void @scoped({ptr} %owner, {ptr} %body, {ptr} %input) alwaysinline "frame-pointer"="all" {
  %region = extractvalue {ptr} %owner, 0
  %binding = alloca [2 x {ptr}]
  %args = getelementptr {ptr}, ptr %binding, i32 1
  store {ptr} %body, ptr %binding
  store {ptr} %input, ptr %args
  call void @scope(ptr %region, ptr @run_body, ptr %binding)
  ret void
}

define internal void @run_body(ptr %task, ptr %binding) alwaysinline {
  %body = load ptr, ptr %binding
  %args = getelementptr {ptr}, ptr %binding, i32 1
  %input = load {ptr}, ptr %args
  %self = insertvalue {ptr} poison, ptr %task, 0
  call void %body({ptr} %self, {ptr} %input) alwaysinline
  ret void
}

define void @ask({ptr} %task, {ptr} %handler, {ptr} %obj, {ptr} %arg, {ptr} %to, i64 %size) alwaysinline "frame-pointer"="all" {
  %prompt = extractvalue {ptr} %task, 0
  %fn = extractvalue {ptr} %handler, 0
  %result = extractvalue {ptr} %to, 0
  %pair = alloca [2 x {ptr}]
  %value = getelementptr {ptr}, ptr %pair, i32 1
  store {ptr} %obj, ptr %pair
  store {ptr} %arg, ptr %value
  call void @suspend(ptr %prompt, ptr @handle, ptr %fn, ptr %pair, ptr %result, i64 %size)
  ret void
}

define internal void @handle(ptr %fn, ptr %task, ptr %pair) alwaysinline {
  %receiver = load {ptr}, ptr %pair
  %value = getelementptr {ptr}, ptr %pair, i32 1
  %arg = load {ptr}, ptr %value
  %next = insertvalue {ptr} poison, ptr %task, 0
  call void %fn({ptr} %receiver, {ptr} %next, {ptr} %arg)
  ret void
}

define void @resume({ptr} %task, {ptr} %value) alwaysinline "frame-pointer"="all" {
  %prompt = extractvalue {ptr} %task, 0
  %input = extractvalue {ptr} %value, 0
  call void @invoke(ptr %prompt, ptr %input)
  ret void
}

define i64 @stack_size({ptr} %task) alwaysinline {
  %prompt = extractvalue {ptr} %task, 0
  %bytes = call i64 @saved_bytes(ptr %prompt)
  ret i64 %bytes
}
