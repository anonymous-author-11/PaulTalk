# Stack slice experiment

> **Historical experiment.** The stack-slice design is now integrated. This folder preserves the standalone experiment and its comparisons with the previous runtime.
> See the [current coroutine guide](../README.md).

The question is how much of a stackful, returning continuation can disappear
when LLVM sees the body and its handler together. [runtime.ll](runtime.ll)
uses `llvm.eh.sjlj.setjmp` and `llvm.eh.sjlj.longjmp` for transfers.
The compiler supplies the outgoing argument area size in `coroutine_home`.

From the repository root run `python -m "Coroutine Design.slices.verify"`.
[verify.py](verify.py) runs the existing toolchain and checks the output
in a temporary directory. It uses the project's region allocator and
compiles the recursive C code as a separate object. It runs five samples
of each PaulTalk timing loop. The runtime itself is LLVM IR.

The PaulTalk programs use explicit extern declarations. [paultalk.ll](paultalk.ll)
matches the frontend's one-field representation for pointer and function
values in both directions. [entries.ll](entries.ll) contains two hand-written
examples of the entry adapters the frontend would need to emit for named
functions. Ordinary `Coro` and `begin` expressions still use the installed
implementation.

## What has to survive

Suppose a function calls C, C calls back into PaulTalk, and the callback
yields. The C frames can contain pointers to their own locals. Saving the
slice and restoring it at the same addresses preserves those pointers.

There are two return points. One belongs to the suspended computation.
The other belongs to the caller currently waiting for it. If one function
starts a computation and another resumes it, the next yield or completion
returns to the second function. Each caller saves its own registers
outside the suspended slice.

The handler may call its continuation immediately and do more work after
that call returns. Each suspension supplies a one-shot continuation. If
the computation yields again during the call, the second handler gets a
new continuation. The first handler has already consumed its own.

## What the prototype stores

`defer` allocates a record called a prompt in the owner's region. It
identifies the delimiter for one running computation. On this 64-bit
build the header is 144 bytes. A checkpoint uses 48 of those bytes,
three words for the frame, instruction and stack pointers and three for
the saved image's address, length and capacity. The rest holds the
caller, reply, ownership and cleanup information. The copied arguments
and handler values follow the header.

The handler runs while the suspended frames are still present. If a
continuation can be retained and the handler returns without consuming it,
the runtime copies the slice. A later resumption can displace live frames
of the resumer. In that case the caller needs a backup for the duration of
the call. A scoped call whose handler cannot retain its continuation keeps
the prompt on the stack. Declining that continuation needs no copy.

The upper bound of the slice and the stack pointer inside its entry
function have different purposes. The first bounds a copy. The second
lets LLVM recognize an immediate reply inside the same frame. The word
holding the initial function pointer is available for its stack address
once the function starts. The upper bound is null until launch.

Cancellation consumes the continuation. It relinks the original cleanup
records in the saved image onto the cancelling side's cleanup list. It
translates both record and payload addresses that point inside the saved
slice. Each release runs after its record is popped. The list takes
constant additional stack space even when many resources are pending.
Dropping a continuation runs no release actions. Calling a consumed
continuation is a programmer error. Successive one-shot continuations
can reuse the same address.

## Baseline

The preceding runtime used 2,032 bytes per parked coroutine in the
queue benchmark (local input `artifacts/stack_lifetime22/waves.ptalk`), excluding
queue storage. Of those, 512 bytes were records and 1,520 were copied
stack. The user function occupied 144 bytes of the slice. The
disassembly (local output `artifacts/once23/waves-frames.asm`) shows where the
remaining frames came from.

## Checks

[check.c](check.c) passed at runtime optimization levels `-O0` through
`-O3` on Windows x86-64. The harness and [recursive C function](../../test_modules/cases/coroutines/coro_frames.c)
were compiled separately at `-O2`. The checks cover two suspensions through
up to 64 levels of recursion, resumption through 52 levels of recursion
in the caller, and a handler that continues after an immediate resumption.

[lifetime.c](lifetime.c) covers nested delimiters, multiple resumptions
inside a handler, a wide reply containing a reference, borrowing across
cancellation, 8,192 pending releases and release actions that suspend or
abort. It passed at the same four optimization levels.

[typed.ptalk](typed.ptalk) exercises independent argument capture and a
borrowed argument in a scoped call. The expected lines are 42, 43, 0,
52, 53 and 53. [exchange.ptalk](exchange.ptalk) checks an accumulated
result after modifying shared state on both sides of each resumption.
[waves.ptalk](waves.ptalk) checks the number of completions for each slot.
The queue and timing loop are part of the test program.

## What LLVM removes

For a fixed PaulTalk frame the stack-pointer reads use `memory(none)`.
The stack restoration helper separately reads its stack position before
its dynamic allocation. The foreign-call tests cross ordinary separately
compiled C frames. Inlining the runtime itself into a C function that
changes its own stack size would violate the fixed-frame assumption.

The initial setjmp writes the instruction pointer. The resumed edge
accounts for changes to program memory. Private prompt fields share
PaulTalk's alias metadata root so ordinary element stores can be distinguished
from changes to the prompt. Each landing restores its own cleanup head.
The outgoing jump keeps writes to the shared program data visible.

A resumed checkpoint takes each edge once. Equal branch weights stop
LLVM from treating the path to the handler as cold just because it ends
in a jump. In the optimized scoped exchange, LLVM inlines the body and
handler, moves the addition of 14 across the suspension, and eliminates
stack copying on the executed path. Three checkpoints and three indirect
jumps execute. There are still spills, stores, and a conditional branch
to the restoration helper. The compiler reloads shared mutable values.

[verify.py](verify.py) takes the full program bitcode saved by the
installed PaulTalk compiler, runs LLVM's standard pre-link O3 pipeline,
links the experimental runtime, and runs standard O3. It keeps frame
pointers and uses the project's register and stack-slot settings.
Skipping pre-link optimization left the request function out of line.

## Measurements

Windows x86-64, two sets of eleven runs after warmup with the full library
linked. The second set used one million iterations for every exchange.
The first set used two million scoped exchanges with pre-link optimization,
one million named calls and half a million for each remaining exchange. The timer
includes creating and calling the deferred value where applicable. The
queue timer starts after all bodies have first suspended and includes
the final completions. Both sets used 1,048,576 queue operations.

| PaulTalk workload | First median | Second median |
| --- | ---: | ---: |
| Scoped exchange without pre-link optimization | 69.9 ns | 103.9 ns |
| Scoped exchange with pre-link optimization | 13.6 ns | 23.6 ns |
| Deferred call to a named function, same reply and return | 48.0 ns | 64.3 ns |
| Deferred call through a function pointer, same reply and return | 101.0 ns | 140.4 ns |
| Resume and yield, 32 named bodies | 34.9 ns | 49.5 ns |
| Resume and yield, 32 indirect bodies | 40.0 ns | 53.7 ns |
| Resume and yield, 2,048 named bodies | 34.2 ns | 52.4 ns |

The loop calls `dispatch` on every deferred start and resume. Only the
first call enters the body through its entry function. Subsequent calls
restore the suspended stack and jump into it. The scoped exchange
inlines the body directly and bypasses the deferred entry.

`preserve_nonecc` makes the caller responsible for values needed after
the transfer. In both builds below, `dispatch` saves eight general
registers and ten vector registers on entry and restores them on exit.
Its six additional spills before setjmp also appear in both builds.
The named entry jumps back to that dispatcher on yield or completion.
With the ordinary convention, the entry saves a second set of registers
which ends up in the copied stack. The indirect case still calls an
ordinary user function with its own frame.

| Entry | Copied stack per body | Peak private commit, one million bodies |
| --- | ---: | ---: |
| Function pointer, ordinary convention | 448 B | 612.6 MiB |
| Function pointer, preserve_nonecc | 432 B | 596.6 MiB |
| Named body, ordinary convention | 384 B | 551.3 MiB |
| Named body, preserve_nonecc | 160 B | 336.0 MiB |

The convention comparison compiled the same PaulTalk source with both
entry conventions and used the same debug library objects. The original named
entry saved eight general registers and ten vector registers. The new
entry saved just the frame pointer. Including the change in frame
alignment, the slice was 224 bytes smaller. A second
wave of a million named bodies in the same region peaked at 336.0 MiB.
The memory numbers include the slot array, argument records, stack
images and the rest of the process. They exclude network resources.

### Register traffic in the caller

I also tried `preserve_nonecc` on `dispatch` itself. Its prologue then
saved just the frame pointer. In the inner loop of [waves.ptalk](waves.ptalk#L50),
LLVM spilled two 32-bit counters before each call and reloaded them
afterward. Two pointers previously kept in registers also required a
load each iteration. The parked named slice stayed at 160 bytes.

Medians in ns per operation over 36 runs, cycling through all six orders.
Each run used 1,048,576 operations. The queue used 32 bodies.

| Work | Ordinary throughout | Entry only | Entry and dispatch |
| --- | ---: | ---: | ---: |
| Named resume and yield | 37.50 | 33.52 | 34.76 |
| Indirect resume and yield | 39.86 | 39.00 | 37.41 |
| Named deferred exchange | 49.66 | 45.93 | 45.58 |
| Indirect deferred exchange | 102.70 | 101.48 | 95.31 |

The prototype uses the entry-only variant. With the extra convention
change, the named queue won 22 of 36 paired comparisons and the named
exchange won 16. The extra caller spills depend on what the particular
loop needs across a call.

## Comparing capture mechanisms

The runtime used as the baseline here used `save_ip` for coroutines
and `save_effect_ip` for handlers. Both capture the return address of a small helper. The first
uses an additional flag to distinguish initial entry from resumption.
The second clears the capture word and tests that word on return.

For the comparison, `llvm-extract --recursive` supplied each helper and
its spill personality directly from the installed runtime source. All
variants used the same saved PaulTalk bitcode, LLVM pipelines, frame
pointers and `llvm.eh.sjlj.longjmp`. The helper variants retained
`unwind.init` in the shared dispatcher and guarded it at native frame
crossings. An empty memory barrier on return exposed both shared writes
and the waiting caller's checkpoint to LLVM.

Medians in nanoseconds over 18 interleaved runs after warmup, with the
order rotated and reversed. Compare across each row. The earlier timing
table came from a different session.

| Work per iteration | SJLJ intrinsic | save_ip | save_effect_ip |
| --- | ---: | ---: | ---: |
| Scoped typed exchange | 16.08 | 22.56 | 24.18 |
| Named deferred exchange | 48.07 | 58.18 | 50.07 |
| Indirect deferred exchange | 106.25 | 119.16 | 118.37 |
| Resume and yield, 32 named bodies | 37.50 | 45.35 | 43.31 |
| Resume and yield, 32 indirect bodies | 32.36 | 44.30 | 47.06 |

The named entry already used `preserve_nonecc`. All three captured
160 bytes there. The indirect entry captured 432, 448 and 432 bytes
respectively. The main function also contained two unrelated
`unwind.init` calls from the surrounding PaulTalk program, so all three
versions saved the same nonvolatile registers in its prologue.

In a separate control, keeping `run` in [immediate.c](immediate.c) out
of line made each iteration pay for the prologue. Both helpers reduced
that frame from 584 to 392 bytes and eliminated all ten vector-register
saves. Each exchange still executed three calls to the capture helper.
Over 30 runs the medians in the same column order were 16.33, 17.23
and 16.80 ns. Disabling frame pointers on leaf functions shortened
`capture_ip` to three instructions. Neither helper won the repeated
PaulTalk comparison. The intrinsic version requires frame pointers at
the checkpoint sites on this host.

One correctness trap affected the first helper comparison. A displaced
caller receives its backup through a pointer stored after capture.
LLVM removed the call that recycles that backup when the incoming
memory barrier omitted the checkpoint address. Passing that address as
an operand restored the recycle call. At 250,000 indirect exchanges,
peak private commit fell from 206–210 MiB to 1.67 MiB. The table above
uses the corrected variants. The prototype keeps the intrinsic.

## Testing save_ip without forced register saves

The comparison above kept a separate dispatcher. A caller that returns
normally has to preserve its own caller's nonvolatile registers. Calling
a `preserve_nonecc` entry made the dispatcher save eight general and ten
vector registers even after I removed `unwind.init` from its checkpoint.

With ordinary conventions on both sides and `save_ip`, the dispatcher
saved four general registers and zero vector registers. The indirect
exchange crashed. In [immediate.c](immediate.c) the loop kept its counter
in r15 across the call. The coroutine used r15 for a pointer and jumped
out before the ordinary return sequence could restore the counter.

I then inlined dispatch into the calling function. All three builds below
used ordinary calling conventions throughout the slice runtime. They
used the same saved PaulTalk input, frame pointers and LLVM passes.
Every resumption used a memory barrier with the checkpoint address as
an operand. All outgoing transfers used `llvm.eh.sjlj.longjmp`.

* **Intrinsic** used `llvm.eh.sjlj.setjmp` with no `unwind.init`.
* **Live only** called the installed `save_ip` instead. No site in the
  prototype requested `unwind.init`. The synthetic unwind edge spilled
  values live in the function containing the checkpoint.
* **Protected** used `save_ip` with `unwind.init` at the scope boundary,
  when resuming across frames and when LLVM couldn't prove that a
  suspension shared the body's entry frame. The saves occur in the
  enclosing function's prologue. In the queue that function contains
  the whole loop.

Medians in ns per operation over 24 interleaved samples for each build
and workload. Each of the six possible orders ran four times.

| Work | Intrinsic | Live only | Protected |
| --- | ---: | ---: | ---: |
| Isolated C caller, scoped | 18.16 | 16.62 | 18.98 |
| PaulTalk scoped exchange | 19.46 | 24.50 | 25.53 |
| Named deferred exchange | 41.14 | 52.23 | 49.96 |
| Indirect deferred exchange | 82.76 | 88.61 | 92.52 |
| Named resume and yield | 29.61 | 25.85 | 37.59 |
| Indirect resume and yield | 26.81 | 34.22 | 29.00 |

In the isolated C control, `run` stayed out of line and received only
scoped calls. Its live-only prologue saved rbp and reserved 368 bytes.
The other two saved eight general and ten vector registers. The
live-only version still called `save_ip_inner` three times per exchange.
In the full PaulTalk program the loop was inside main, which already
saved those registers once on entry. Named parked slices measured
384, 192 and 400 bytes in column order.

The live-only version passed the PaulTalk checks and failed the
separate recursive C caller in [check.c](check.c) at O1, O2 and O3.
Inlining exposed the loop's live values to LLVM, but a C frame farther
up the stack could still own registers invisible to that loop. The
intrinsic and protected versions passed the native checks with a
separately compiled runtime at O0 through O3 and the PaulTalk checks.
These measurements are experimental. The runnable prototype retains
the original intrinsic and separate dispatcher.

## Backend support

Only the Windows build was executed. [cost.ll](cost.ll) isolates the
register saves caused by setjmp alone and with unwind.init. On this host
both controls saved the same registers. LLVM's
[calling convention reference](https://releases.llvm.org/20.1.0/docs/LangRef.html#calling-conventions)
limits preserve_nonecc to x86-64 and AArch64 and only specifies its effect
on general registers. The vector-register saving above is an observation
of this LLVM build.

In the initial transfer experiment the installed LLVM 20 backend generated
the jumps for x86-64 Windows, Linux and Darwin. On AArch64 Linux and Darwin
it omitted the transfers. Those targets cannot run this prototype with
that LLVM build.

An allocator-only optimization experiment left RegionGeneration marked
`memory(none)`. A second optimization after linking it into the C lifetime
harness then made the final generation assertion fail unconditionally.
Separate native objects and optimizing the linked C harness together
with the original allocator IR both passed that check.
