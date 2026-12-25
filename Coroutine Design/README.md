# Coroutines and handlers

There are two ways to suspend a computation in PaulTalk.

* [Coroutine.new](../test_modules/cases/coroutines/test_coro_result.ptalk)
  saves a function and its arguments. Calling `co.call()` starts it. A
  `yield(value)` returns a value to the caller and suspends the function.
  Calling the same `co` again continues the computation. The
  [counter in the introduction](../intro.ptalk) shows how a later
  `call(increment)` supplies the result of `yield`. After the function
  returns, `co.result()` provides its return value.
* A [handler](../test_modules/cases/handlers/handler_return.ptalk) can
  receive the rest of the computation up to the enclosing `begin … with`
  as a `Coro`. It can run that continuation immediately, save it for later
  or cancel it. Each suspension supplies a **one-shot** continuation.
  For a [typed continuation](../test_modules/cases/handlers/handler_input.ptalk)
  such as `Coro[i32]`, `continuation.call(42)` supplies the value of the
  interrupted call. Control can return to the handler after the resumed
  computation finishes.

For example, in [handler_return.ptalk](../test_modules/cases/handlers/handler_return.ptalk)
the handler prints 3, resumes the body and eventually prints 6. In between,
the body prints 11, calls the handler again with 5 and prints 13. The second
handler prints 10 on its way out. The entire output is `3 11 5 13 10 6 17`,
one number per line.

[Coro{work}](../test_modules/cases/coroutines/coro_new.ptalk) creates a
deferred call with its handlers bound at construction. This lets
[QueueScheduler](../lib/queue_scheduler.ptalk) queue fresh calls and suspended
continuations together. Calling a completed or cancelled `Coro` is a
programming error. Use explicit cancellation for suspended work that
owns resources. Dropping a reference does not run pending `release()` calls.

## Where the work happens

1. The compiler emits [coroutine entries](../compiler/coroutines/entry.ptalk),
   [call and yield operations](../compiler/coroutines/state.ptalk) and
   [handler continuations](../compiler/handlers/continuation.ptalk).
2. The [stack runtime](../data_files/coro_runtime.ll) uses LLVM's
   `llvm.eh.sjlj.setjmp` and `llvm.eh.sjlj.longjmp` intrinsics. A suspended
   computation can include intervening native calls. When the stack has to
   be saved, the runtime copies the slice back to the delimiter. To restore
   it, the runtime protects the part of the caller's stack that would be
   overwritten. An immediate resumption can avoid parking the slice.
3. The [borrowing runtime](../data_files/borrow_runtime.ll) keeps regions
   needed by suspended code alive. The [region runtime](../Region%20Runtime%20System.md)
   also owns reusable storage for saved stacks. Neither component decides
   which computation runs next.
4. The library supplies [scheduling](../lib/scheduler.ptalk). The default
   scheduler waits synchronously. The [event loop](../lib/io/README.md)
   can run other ready work while IO is pending.

Run `python tests.py --suite handlers` for behavior and lifetime checks.
The [codegen checks](../test_modules/suite/lib/codegen) examine what remains
after optimization. See also the [scheduler benchmarks](../test_modules/perf_cases/scheduler.md).

## Experiments

The documents below record the questions, implementations and measurements
at the time of each experiment. Old symbol names, build instructions and
test names in the logs belong to those versions.

* [Earlier jump implementation](jmping_stable_design.md)
* [Effect handlers](effect_proofs.md) and [returning resumptions](delimited_proofs.md)
* [Borrowing and reclamation](boundary_reclamation.md)
* [Deferred calls and scheduling](scheduler.md)
* [Stack slices and the comparison with save_ip](slices/README.md)

`basic_program.txt` and `basic_program_with_loop.txt` are early sketches.
The [coroutine cases](../test_modules/cases/coroutines) are runnable examples.
