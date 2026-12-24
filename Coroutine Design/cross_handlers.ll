; Outer handlers install an inner body. Its handler resumes the outer body
; before resuming its own. Every callback keeps its normal (i32, ptr) signature.

@outer_task = internal global ptr null

define internal void @delim_immediate(i32 %argument, ptr %task) {
  %before = load i32, ptr @delim_total
  %next = add i32 %before, 100
  store i32 %next, ptr @delim_total
  %region = call noalias ptr @CreateRegion()
  %inner = call ptr @delim_new(ptr %region)
  call void @delim_enter(ptr %inner, ptr @inner_body)
  call void @RemoveRegionExact(ptr allocptr %region)
  %after = load i32, ptr @delim_total
  %sum = add i32 %after, %argument
  store i32 %sum, ptr @delim_total
  %returns = load i32, ptr @delim_returns
  %increment = add i32 %returns, 1
  store i32 %increment, ptr @delim_returns
  ret void
}

define internal void @inner_body() alwaysinline {
  call void @delim_invoke(i32 1, ptr @inner_handler)
  %old = load i32, ptr @delim_total
  %next = add i32 %old, 10
  store i32 %next, ptr @delim_total
  call void @delim_finish()
  ret void
}

define internal void @inner_handler(i32 %argument, ptr %task) {
  %outer = load ptr, ptr @outer_task
  call void @delim_run(ptr %outer)
  call void @delim_run(ptr %task)
  %old = load i32, ptr @delim_total
  %next = add i32 %old, 1000
  store i32 %next, ptr @delim_total
  %returns = load i32, ptr @delim_returns
  %increment = add i32 %returns, 1
  store i32 %increment, ptr @delim_returns
  ret void
}
