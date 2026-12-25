# Passing PaulTalk references by address

Run `./prototypes/addresses/check.ps1` from the repository root with the project's LLVM SDK on PATH.
It builds the PaulTalk rewriter, runs the same LLVM example with each convention, and leaves the
before and after IR in `artifacts/addresses`. The printed size spans the caller up to the next
function, including alignment. Compare `original.optimized.ll` and `views.optimized.ll`.

In [the example](example.ll), a factory produces one reference. Three calls use it. The last
call sees two different vtable offsets on the same underlying reference. The program also checks
that evaluating a second argument can replace a field or local without changing the value
already read for the first argument.

## Representation

The five fields in memory occupy 32 bytes on x86-64. The caller can lend their address for the
duration of a call. Both receivers still travel independently. A borrowed slot is read-only,
although the method can mutate the object it refers to. A caller-provided result slot is separate
from the inputs. A function returning another call's result can give that call its own output slot.

[Locals](locals.ptalk) checks the original slot's uses. It can reuse a private local between a read
and a call if there is no intervening write. A local initialized once in the entry block can also
reuse its input or result address. For a field, an array element or an exposed local, a snapshot
at evaluation time preserves the old value. [References](references.ptalk) tracks those addresses.
When the only difference between two values is the offset into the vtable, the offset can travel
as an independent integer instead of forcing another copy.

## Running on bitcode

`lower.exe views input.bc output.bc` rewrites one module and runs LLVM's verifier. The program
also accepts more input and output pairs on the same command line. Use the bitcode produced by
the debug compiler immediately after MLIR translation, before linking runtime helpers. Every
unit must use the same mode. The last four modes also require rewriting `wrappers.bc` with that
mode before linking it into each unit. See [Convention](convention.ptalk) for the runtime callback
signatures kept by value and [Routine](calls.ptalk) for the matching caller and callee rewrites.

This is an experiment on PaulTalk's generated IR. It identifies direct object arguments by the
literal LLVM struct type. The frontend knows more, including when a tuple has the same layout,
which function types are used for callbacks, and which signatures belong to external code.
An implementation in the compiler would make those distinctions before erasing the source types.

## Frozen compiler workload

Each row adds a change to the previous one. The third column counts LLVM instructions across
568 modules after the debug passes. The fourth is linked x86-64 `.text`, including runtime and
alignment. The workload uses the same frozen sources for all versions.

| Mode | Change | LLVM instructions | Machine bytes |
| --- | --- | ---: | ---: |
| original | Pass references by value | 2,573,796 | 24,072,902 |
| inputs | Borrow input addresses where available | 3,696,768 | 23,540,454 |
| both | Caller supplies result storage | 3,674,403 | 22,365,302 |
| split | Separate vtable offsets for both receivers | 3,496,814 | 22,161,078 |
| slots | Apply the convention to method selectors too | 3,400,940 | 21,467,254 |
| reuse | Reuse immutable local initializers and copy between addresses when needed | 3,171,890 | 21,122,806 |
| direct | Delay loading fields until consumers are known | 3,126,425 | 20,999,350 |
| views | Pass offsets separately for all eligible references | 3,075,558 | 20,819,126 |

For comparison, the earlier receiver-only experiment still copied each receiver at each call.
It produced 3,010,960 LLVM instructions and 23,691,814 machine bytes.

## Cost and verification

The inputs came from the frozen debug21 compiler and its dependencies. Each measurement
replayed the same 568 modules through the installed MLIR DLL's LLVM backend. Five workers
rotated the order of the variants per module. The control reproduced all original object
code sections. Each of the seven rewritten executables produced identical MLIR for all
308 compiler modules, using the saved project catalog.

| Summed CPU seconds | Original | Views | Original, repeat | Views, repeat |
| --- | ---: | ---: | ---: | ---: |
| Link helpers, verify and optimize | 27.06 | 33.28 | 28.03 | 35.20 |
| Generate object code | 90.22 | 81.92 | 95.91 | 86.94 |
| Combined | 117.28 | 115.20 | 123.94 | 122.14 |

These intervals exclude the experimental rewriter. Its debug executable used another 19.4
CPU seconds on the repeat, including starting the tool, reading bitcode, rewriting, verifying
and saving bitcode. The first 568 modules also still cost the frontend their original MLIR.
Generating the convention directly would avoid the offline round trip.

The final executables also ran the frontend in 20 sequential batches with alternating order.
With the saved import catalog, the original took 70.62 s and `views` took 72.38 s in total.
The latter won 12 batches. These timings cover source to MLIR with discovery already done.
