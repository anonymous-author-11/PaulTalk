; Ordinary test code. Neither local is described to the continuation runtime.
define internal void @stack_locals(i32 %argument, ptr %task) {
  %values = alloca [2 x i32], align 16
  %extra_slot = getelementptr inbounds [2 x i32], ptr %values, i32 0, i32 1
  %product = mul i32 %argument, 7
  %extra = add i32 %product, 3
  store i32 %argument, ptr %values
  store i32 %extra, ptr %extra_slot
  %old = load i32, ptr @delim_total
  %before = add i32 %old, %argument
  store i32 %before, ptr @delim_total
  call void @delim_run(ptr %task, ptr null)
  call void @delim_clobber(i64 42)
  %sum = call i32 @stack_read(ptr %values, i64 10, i64 20, i64 30, i64 40, i64 50, i64 60, i64 70, i64 80, i64 90, i64 100)
  %after = load i32, ptr @delim_total
  %result = add i32 %after, %sum
  store i32 %result, ptr @delim_total
  %returns = load i32, ptr @delim_returns
  %next = add i32 %returns, 1
  store i32 %next, ptr @delim_returns
  ret void
}

; Interposable to preserve native pointer/argument accesses in the caller.
define weak i32 @stack_read(ptr %values, i64 %a, i64 %b, i64 %c, i64 %d, i64 %e, i64 %f, i64 %g, i64 %h, i64 %i, i64 %j) noinline {
  %other = getelementptr i32, ptr %values, i64 1
  %first = load i32, ptr %values
  %second = load i32, ptr %other
  %sum = add i32 %first, %second
  %ab = add i64 %a, %b
  %cd = add i64 %c, %d
  %ef = add i64 %e, %f
  %gh = add i64 %g, %h
  %ij = add i64 %i, %j
  %abcd = add i64 %ab, %cd
  %efgh = add i64 %ef, %gh
  %abcdefgh = add i64 %abcd, %efgh
  %all = add i64 %abcdefgh, %ij
  %difference = sub i64 %all, 550
  %difference32 = trunc i64 %difference to i32
  %answer = add i32 %sum, %difference32
  ret i32 %answer
}
