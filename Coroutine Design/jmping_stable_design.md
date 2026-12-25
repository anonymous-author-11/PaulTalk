# How the Coroutine Runtime Works

> **Historical experiment.** This describes the earlier jump implementation. The current [runtime](../data_files/coro_runtime.ll) uses LLVM SJLJ intrinsics and saves stack slices.
> See the [current coroutine guide](README.md).

PaulTalk's coroutine implementation tries to make a stackful coroutine disappear
when the optimizer can see that its machinery is unnecessary. That goal determines
how continuations are represented, where pointers are stored, which functions
inline, and even which register-allocation optimizations are enabled.

This document explains those choices from the beginning. It assumes familiarity
with functions, pointers, and basic compiler terminology, but not with the
coroutine experiments or LLVM's exception-handling intrinsics.

The implementation is experimental. Local allocation/copy elimination and focused
escaped-coroutine, nested-call, and bidirectional-exchange cases pass. General
typed-layout conversions and reference-valued exchange relationships remain
incomplete. A demonstrated transformation is not a general correctness proof.

The current implementation is `data_files/coro_runtime.ll`, together with the
compiler lowering and tests listed below. `jmping_stable.ll` and
`jmping_stable_opt.ll` are historical probes. They retain partial-copy and
dead-resume-pruning experiments that are absent from production. Their optimized
output must not be used as evidence for the current runtime.

The unusual parts are an ordinary call used to capture IP, a synthetic exception
edge used to obtain spills, a nominal return path used to preserve inlining, and
memory/token annotations used to make hidden transfers optimizable. None is a
standalone solution. The walkthrough builds up their interaction before giving
the layout and source reference.

| Reading path | What it establishes |
| --- | --- |
| Sections 1-6 | Source behavior, the missing native edge, IP capture, and jump tricks |
| Sections 7-10 | Memory visibility, removable copies, retained continuations, and allocation elimination |
| Sections 11-13 | Native spill hazards and safe full-section restoration |
| Sections 14-16 | Compiler integration, exact layouts, tests, and unresolved cases |

## 1. Start with a program we want to optimize

This is the coroutine codegen-quality fixture, with formatting adjusted:

```text
import io;

def count(n : i32) -> i32 {
    IO.print(n);
    yield();
    n = n + 1;
    IO.print(n);
    yield();
    IO.print(12345);
    return n;
}

def pass(n : i32) -> i32 { return count(n); }

n = 5;
co = Coroutine.new(pass, n);
co.call();
n = n + 10;
IO.print(n);
co.call();
n = n + 20;
IO.print(n);
```

It prints 5, 15, 6, 35, each on its own line.

The first call starts `pass`, which calls `count`. Its first yield transfers
back to the caller without returning from either function. The second call
resumes after that yield. There is no third call, so the `12345` print and
final return are never reached at runtime.

The caller's `n` and `count`'s `n` are separate values. The caller's arithmetic
can fold to 15 and 35 independently of the coroutine's copy of its argument.

`pass` is deliberately ordinary. It has no coroutine-specific hidden parameters
or instrumentation around its call to `count`. Yield must work through such
calls, including calls the optimizer leaves out of line.

For the local region-backend fixture, the desired transformation is:

```text
initially:
    create region
    allocate coroutine state and execution record
    initialize them
    start/resume through coroutine runtime
    save/restore stack sections where necessary
    remove region

after optimization:
    observable prints and the remaining continuation machinery
    no CreateRegion/Allocate/RemoveRegion calls in main
    no snapshot-copy calls in main
    constant-folded caller arithmetic
```

The result still contains IP-save calls, jumps, and stack storage. "No region
allocation in main" does not mean "no runtime startup allocation anywhere":
`setup_landing_pad` and other retained functions have their own work.

The unresumed tail never executes in this program, but can remain in optimized IR.
Dead-resume pruning was removed because it incorrectly deleted reachable
continuations in escaping-coroutine cases. The codegen test requires allocation
and copy elimination, not deletion of that tail.

## 2. The native state that a yield interrupts

On the investigated x86-64 Windows target:

| Term | Meaning here |
| --- | --- |
| SP | Current stack pointer, normally RSP. The stack grows toward lower addresses. |
| IP | Address of the instruction at which execution should resume. |
| Frame/local address | Backend frame base obtained with `llvm.localaddress`; distinct from a portable parent-frame chain. |

An ordinary native call establishes a return address and a callee frame, then
eventually restores its caller's stack state. Yield interrupts that nesting.
The caller runs while the callee has not finished, and later calls can overwrite
addresses the suspended callee was using.

This implementation uses the thread's existing stack, rather than reserving an
independent native stack per coroutine. It saves stack bytes to region-allocated
buffers and restores them to their original addresses.

A continuation needs both **where to continue** and **the memory/register state
that makes continuing there meaningful**.

Several similarly named objects have different roles:

| Object | Contents |
| --- | --- |
| Coroutine handle | Two pointers: stable state and active execution record |
| Context buffer | Three pointers: frame/local address, IP, SP |
| Snapshot buffer | Copy of native stack bytes |
| Region handle | Opaque allocator handle, unrelated to a context buffer |
| Output-region frame | Array of region handles used by the compiler's return-region ABI; not a native stack frame |

Each active record holds a caller context and a callee context. A call saves
the caller context; a yield saves the callee context. Each transfer uses the other.

`llvm.eh.sjlj.longjmp` supplies the low-level restore. Its selected x86 lowering
restores frame state, loads IP, restores SP, and jumps. It does not copy stack
bytes or restore an entire general-purpose/vector register file for us.

## 3. There are two control-flow graphs

LLVM sees an ordinary helper call followed by a branch:

```text
                         normal return
invoke save_ip_inner --------------------------+
          |                                    |
          +--> exception cleanup --------------+--> after_save
                                                       |
                                                    load flag
                                                       |
                                             true -----+----- false
                                               |                |
                                            suspend           resume
```

Native execution also has an edge LLVM does not see:

```text
a later co.call()
    -> restore the suspended stack/context
    -> longjmp(saved IP)
    ----------------------------------------> after the earlier helper call
```

The second arrival does not execute `save_ip_inner` again. It lands at the
instruction address saved by the first invocation.

Without additional modeling, LLVM can believe that memory after yield retains
its old value, that stores have no readers, or that registers/spill slots can be
reused because their visible lifetimes are disjoint. Conversely, some paths
visible in the IR never execute because the caller never resumes that yield.

A memory marker, an IP-save flag, and a same-SP snapshot-retention token serve
different purposes. They are not interchangeable barriers. The runtime does not
use yield-site tokens to declare resume paths impossible.

## 4. Capturing IP while preserving inlining

In the LLVM snippets, `%name` denotes an SSA value and `@name` a function or
global. SSA values have a single definition, although the eventual native
registers and spill slots can be reused. `!tbaa !N` attaches compile-time alias
metadata; those numbers identify nodes in the runtime source, not runtime values.

### Read the small helper's return address

The essential helper is:

```llvm
define hidden void @save_ip_inner(ptr %flag, ptr %slot)
    noinline memory(none, argmem: write) willreturn {
  call void asm unwind "", ""() memory(none)
  %raddr = call ptr @llvm.addressofreturnaddress()
  %ip = load ptr, ptr %raddr
  store i1 true, ptr %flag
  store ptr %ip, ptr %slot
  ret void
}
```

`llvm.addressofreturnaddress` returns the **address of the stack location
holding the return address**. The load obtains the code address itself.
Because the helper is `noinline`, that address is the continuation after
its call in the enclosing function.

The source function's basic blocks have not had their addresses taken.
Putting `blockaddress(@source_function, %resume)` in the record would instead
obstruct the ordinary inlining needed by the investigated LLVM pipeline.

There are two layers: `save_ip` inlines into the yielding/resuming function;
`save_ip_inner` remains a native call. Inlining the inner helper would make it
read the wrong function's return-address location.

### Use a synthetic exceptional edge to force local spills

The surrounding helper is:

```llvm
define internal i1 @save_ip(ptr %buf)
    alwaysinline personality ptr @spill_personality {
  %flag = alloca i1
  %local_ip_slot = alloca ptr
  %buf_ip_slot = getelementptr ptr, ptr %buf, i64 1

  invoke void @save_ip_inner(ptr %flag, ptr %local_ip_slot)
      memory(none, argmem: write) willreturn
      to label %after_save unwind label %dispatch

dispatch:
  %pad = cleanuppad within none []
  call void asm "", "r,r"(ptr %flag, ptr %local_ip_slot)
      memory(none) [ "funclet"(token %pad) ]
  br label %after_save

after_save:
  %ip = load ptr, ptr %local_ip_slot
  store volatile ptr %ip, ptr %buf_ip_slot, !tbaa !4
  %flag_val = load i1, ptr %flag
  store volatile i1 false, ptr %flag
  ret i1 %flag_val
}
```

An `invoke` has normal and exceptional successors. `cleanuppad` marks a
Windows exception-handling cleanup; the `"funclet"` bundle associates the asm
with that cleanup.

The cleanup deliberately branches to the same continuation as the normal return.
This makes the backend preserve live continuation values across an exceptional
edge, obtaining the spill/reload shape needed by native resumption. The empty
asm references the local-slot addresses on that edge.

No exception is thrown to yield. The exceptional edge shapes code generation.
The `spill_personality` stub, which returns 1, does not implement general
source-language exception handling.

The empty `asm unwind` in the inner helper emits no instruction but prevents
LLVM from inferring that the helper cannot unwind. If it acquires `nounwind`,
LLVM can collapse the edge that was being used to obtain spills.

The flag timeline is:

| Event | Flag in stack memory | Returned by `save_ip` |
| --- | --- | --- |
| Inner helper executes | Writes true | Not returned yet |
| `after_save` first executes | Reads true, then writes false | true |
| Stack snapshot is taken, if required | Saved bytes contain false | Already returned true |
| Later longjmp reaches the saved IP | Helper is skipped; flag remains/is restored false | false |

The true path suspends or dispatches; the false path is the resumed continuation.
The false store must survive even though LLVM cannot see its later reader.
It and the IP store are volatile.

On the resumer side, a snapshot may have displaced the very frame containing
these slots. Recovery must finish before this continuation executes at all.
Putting a call to `recover_caller` first in the LLVM block was insufficient:
native code reloaded a TLS base from an unrestored spill and kept derived pointers
in RSI/RDI across that call. Restoring memory afterward left those bad register
values intact.

The resumer now redirects its saved context to the no-argument `recover_caller`
only when it actually displaces caller bytes. Recovery enters with a normal
Win64 callee-entry SP, restores an image that includes the original return-address
word, and returns directly to the original `save_ip_inner` continuation. No caller
instructions execute before recovery. Section 13 describes the image and context
changes. Ordinary, undisplaced returns still jump directly to the saved IP.

Both helpers retain the ordinary C calling convention. No extra spill-all step
or `preserve_nonecc` call is used.

Volatile does not restore registers, prevent all spill reuse, or describe the
hidden edge. It is only one piece of the construction.

### Why the conventional returns-twice route is not used

A `returns_twice` capture would give the backend relevant information, but the
investigated inliner rejects functions exposing it. That loses the ordinary
inlining needed for shared-frame and allocation elimination.

The current construction combines the synthetic exceptional edge, explicit memory
modeling, a snapshot-retention token, and backend restrictions instead. It contains
no builtin setjmp.

## 5. Follow a call, yield, resume, and completion

Let C be the caller and Y the coroutine.

**First call.** `coroutine_call` saves C's parent coroutine pointers and output-region
frame in ordinary local values, then captures C's IP/SP/frame address in the caller
context. It records the original caller SP as Y's `home`, marks Y started, installs
Y in TLS, and invokes its entry trampoline. The trampoline builds the output-frame
table on its native stack and calls the source function with its ordinary
parameters. Creating the coroutine alone does not
choose its home stack location; its first call does.

**Yield.** `coroutine_yield` saves Y's IP/SP/frame address in the callee context.
It saves the required bytes and Y's current output-region frame, then jumps
through C's context. That context either reaches C directly or enters recovery,
which restores C's image before returning to the saved continuation. C reads its
false save flag. Its exit path restores the parent TLS values saved by this
particular call.

**Resume.** A later call saves a new C continuation into the caller context.
It leaves Y's home SP unchanged, installs Y's TLS state, preserves any threatened
C frames, redirects C's return context if recovery will be needed, restores Y's
bytes where required, and jumps through the callee context.
Y's old save flag reads false. Execution continues after yield and can read a new
resume value from the exchange slot.

**Completion.** The trampoline stores the source function's final result.
`complete_coroutine` marks Y done, saves its output-region frame, and transfers
through the latest caller context, using the same recovery route when needed.
Later calls do not invoke Y again.

The original call that entered the trampoline may already have returned. Unless
LLVM proves the completion frame is safe, the entire completion helper remains
out of line and obtains state and active pointers afresh from TLS. Merely outlining
a final jump would still leave preceding accesses dependent on expired spills.
The proven local case can inline completion and eliminate its bookkeeping.

## 6. Keeping code inlineable despite the jump

### A returnability gate supplies a nominal fallthrough

Calls leading into an unreachable-terminated jump path could be left out of
line. The wrapper supplies a syntactically possible return:

```llvm
@coroutine_always_one = linkonce dso_local global i1 true

define hidden i1 @coroutine_returns_one() noinline {
  %retval = load i1, ptr @coroutine_always_one, align 1, !tbaa !7
  ret i1 %retval
}

define hidden void @coroutine_jump(ptr %buf) alwaysinline {
  %true = call i1 @coroutine_returns_one(), !tbaa !7
  br i1 %true, label %do_jmp, label %exit
do_jmp:
  call void @coroutine_jump_nomerge(ptr %buf)
  unreachable
exit:
  ret void
}
```

At runtime the global is true and the call jumps. The writable link-once global
and noinline load keep the gate from becoming a literal true in the tested
pipeline. LLVM sees the nominal return path and can inline surrounding code.

This gate is separate from `save_ip`'s flag. The gate's false branch is an
optimizer-facing fallthrough; actual resumption uses the saved stack flag.

The completion path also stores `done = 0` after its nominally returning jump.
That instruction does not execute during the native completion jump. On the
artificial IR fallthrough, it prevents the path from proving that every later
call must see a completed coroutine. Removing it as pointless cleanup changes
the optimizer-facing state model.

The no-copy resume path evaluates its gate **before** `prepare_resume` and uses
the raw jump afterward. The copying path transfers inside `restore_coroutine`:
it tail-calls a jump-only helper from below the restored section. Ordinary calls
from the restored frame would overwrite its newly restored slots; section 13
explains why that separate transfer frame matters.

### Keep the jump buffer's base independent of RBP

```llvm
define hidden void @coroutine_jump_nomerge(ptr %buf) alwaysinline {
  %buf_reg = call ptr asm "", "=r,0"(ptr nocapture nofree %buf)
      nomerge memory(none)
  call void @llvm.eh.sjlj.longjmp(
      ptr nocapture readonly dereferenceable(24) %buf_reg)
      noreturn nounwind
      memory(argmem: read, inaccessiblemem: readwrite), !tbaa !7
  unreachable
}
```

The assembly template contains no instructions. `"=r,0"` requests a register
output with the input tied to it. Native code preserves the buffer address in a
register; LLVM does not simplify it as an ordinary pointer identity.

Without that opacity, an observed lowering used RBP-relative context loads:

```text
load the saved RBP using the old RBP
replace RBP
load the saved IP using what is now a different RBP
load the saved SP using that different RBP
jump
```

Holding the buffer base independently avoids changing it halfway through the loads.
An ordinary identity function would inline away, exposing the original pointer
again. The empty asm keeps the identity opaque until its register constraints
are handled by native code generation.

`nomerge` discourages merging these sites; the prototype also used it to keep
jump sites distinct for branch prediction. `memory(none)` accurately describes
the register-only operation. Without it, the identity looked like a memory clobber.
The argument capture/free annotations matter to how context addresses are analyzed.

Do not confuse this empty asm with the memory-marker asm below. Their templates
are empty, but their declared effects serve opposite purposes.

### Hidden linkage preserves a particular Attributor behavior

`noinline` does not make a function opaque to interprocedural analysis.

LLVM 20's Attributor deliberately discards argument-only memory restrictions at
positions inside `internal` functions when allowing for interprocedural constant
propagation. The internal jump wrapper's narrow longjmp effect became
`memory(readwrite)` in optimized output.

The jump wrappers have **hidden, non-local linkage** and remain `alwaysinline`.
They still inline and are analyzed; the linkage avoids that particular rule.
Their coroutine-specific names avoid replacing the C runtime's `longjmp` symbol.

This is an installed-LLVM dependency. Hidden functions are not generally immune
to attribute rewriting: inspect the post-LTO effects.


## 7. Making memory changes across yield visible

Consider bidirectional exchange with union/tag handling omitted:

```llvm
store i32 %yielded, ptr %exchange
call void @coroutine_yield()
%reply = load i32, ptr %exchange
```

The caller can overwrite the exchange slot before resuming, so `%reply` can differ
from `%yielded`. But `coroutine_yield` is alwaysinline. After inlining, a narrowly
annotated longjmp only reads its context buffer; it does not tell LLVM that the
exchange slot changed. LLVM could forward the old value into `%reply` or remove
a store whose only observer runs through the hidden edge.

Two different markers expose those observations:

```llvm
; Before transferring away:
call void asm sideeffect "", "r,~{memory}"(ptr %state)
    memory(read), !tbaa !5

; At the resumed continuation:
call void asm sideeffect "", "r,~{memory}"(ptr %state)
    memory(readwrite), !tbaa !5
```

The outgoing read preserves stores the other side may observe. The incoming
read/write prevents stale loads from being reused after the other side has run.
The state pointer is an operand, explicitly involving that storage in the
otherwise opaque transfer.

`sideeffect` prevents deleting the marker as an unused pure expression.
`~{memory}` is a compiler memory clobber, not a CPU fence or cross-thread
synchronization primitive. The `memory(...)` attribute specifies the effects
being exposed at each site. These markers generate no machine instruction.

Exchange and ordinary program fields consequently need not become volatile.
Making just the exchange slot volatile would leave the same problem for all
other memory that the caller and coroutine can modify.

### What the memory attributes mean

| Attribute | Optimizer-visible promise |
| --- | --- |
| `memory(none)` | No externally observable memory effects; local allocas and reads of constants are allowed |
| `memory(read)` | May read, but not write, memory |
| `memory(argmem: read)` | Reads are restricted to memory based on pointer arguments |
| `memory(argmem: read, inaccessiblemem: readwrite)` | Reads argument memory and may read/write inaccessible state |
| `memory(readwrite)` | No restriction on reads/writes |

Inaccessible memory means memory not accessible to the calling module before
return, and is also used to model intrinsic control dependencies. It is not a
synonym for every global or for anything inconvenient to model.

These are contracts, not optimization-strength settings. Call-site attributes
also matter; checking only the function declaration misses important restrictions.

Control and pointer attributes are separate promises:

| Attribute | Meaning relevant to this runtime |
| --- | --- |
| `alwaysinline` | Expand the helper where legal; does not guarantee every resulting operation disappears |
| `noinline` | Keep a call boundary; does not prevent attribute inference, motion, or CSE |
| `noreturn` | No normal return to the next instruction; a jump elsewhere is possible |
| `nounwind` | Does not propagate an exception through LLVM's unwind mechanism; distinct from not jumping |
| `willreturn` | Must return control to the existing call stack or exhibit undefined behavior; does not imply `nounwind` |
| `mustprogress` | Requires return, unwind, or observable progress; an unobservable infinite loop is not generally permitted |
| `speculatable` | Permits speculative execution under LLVM's conditions; not a claim that all surrounding state is unchanged |
| `nocapture` | Restricts capture of that particular pointer argument, not all aliases to the allocation |
| `nofree` | Restricts freeing; does not imply immutability or non-escape |

For example, adding `nounwind` to the IP-saving helper could destroy its synthetic
exceptional edge while leaving all its memory attributes unchanged.

### Private facts must survive program-memory markers

An indiscriminate barrier also destroys the runtime facts used to eliminate
snapshots and allocations. The runtime uses type-based alias analysis, TBAA:

```text
coroutine memory
    private
        transfer control
        same-SP retention token
        region handle
    program
    coroutine state
```

Program memory includes exchange/result storage and source-accessible memory.
Context buffers, bookkeeping, and private TLS are implementation storage.
Transfer markers use the program tag. The saved output-region-frame field uses
the separate coroutine-state tag (`!13`), so switching that field does not
appear to overwrite active-record snapshot metadata.

The private parent aliases all its children. Whole-record initialization uses
that parent because it writes several categories. A jump's read uses the
transfer-control tag and does not alias the retention token or region handle.

A tag asserts which storage an access can touch. It does not make an unsafe
access safe. Relabeling a user-visible field private to preserve a load would
violate the model.

### A precise read can release an entire region

`coroutine_returns_one` reads only its global boolean. Without call-site TBAA,
LLVM nevertheless treats the opaque call as a possible reader of the region
handle stored in the active record:

```text
CreateRegion -> store handle in active.region -> possible opaque reader
      |
      +-------------------------------------------------> RemoveRegion
```

The boolean load and both helper call sites now use the transfer-control tag.
LLVM can delete the unused handle store, then eliminate the create/remove pair
when no other use of the handle remains.

This removed a previously retained create/remove pair in the compiler fixture
without adding an optimizer pass. Broadening the longjmp itself to clobber all
memory would obstruct this kind of reasoning again. Current measurements are
recorded in section 16 rather than mixed into this historical explanation.

## 8. Making a physical stack save removable

### Same SP creates the opportunity

When yielding code inlines into its caller, their `llvm.stacksave` values can
become the same SSA value:

```llvm
%same_sp = icmp eq ptr %home_sp, %yield_sp
```

The comparison then folds true. The coroutine and resumer occupy the same native
frame, which can remain in place across local resumes. Copying it out and back in
would accomplish nothing useful.

Equal SPs do not mean that this frame has no bytes in it. Locals and spills still
occupy addresses above SP. When a same-frame snapshot is retained, its range is
`[SP, llvm.addressofreturnaddress())`, covering the area below the return-address
slot. The different-SP range `[yield_sp, home_sp)` would be empty here.
This boundary must not be described as including incoming arguments above the
return-address slot or every object reachable from the frame.

A suspended coroutine might instead escape and be resumed after that frame has
gone away. Its frame may then need a snapshot. The frontend does not select a
special "non-escaping coroutine" runtime; the representation must retain the
necessary effects while letting the optimizer remove the local case.

### Retain the save through an integer token

The same-SP path has this shape:

```llvm
%keep = call i64 @save_same_sp_frame(
    ptr %active, ptr %copy, ptr %frame_top, ptr %sp)
    nounwind memory(none) willreturn
store i64 %keep, ptr %same_sp_sink, !tbaa !9
```

The helper physically obtains/reuses a buffer, copies frame bytes, and updates
snapshot bookkeeping. It returns the frame size. The sink is an active-record
field, not a user-visible result.

LLVM sees a memory-none call producing a value stored in a record. When the sink
store is dead, the result is unused and the call can disappear. An escaping
active record can keep its stored state observable and retain the call.

For the successful local case, the dependency chain is:

```text
local handle does not escape
    -> active allocation can be promoted to stack storage
    -> the sink is a local store with no remaining observer before its lifetime ends
    -> DSE removes that store
    -> the memory-none call has no live result use
    -> the snapshot call disappears
```

The no-reader step relies on the access classification below. Merely allocating
the record on the stack does not make every store to it dead.

The copy body stays `noinline`. Expanding it would expose ordinary writes and
memcpy operations instead of the token-shaped abstraction. The sink address/value
are obtained on the same-SP path. After saving the output-region frame, the runtime
stores the token before jumping through the caller context. The resumer has already
selected whether that context goes directly to its continuation or through recovery.

`willreturn` and `nounwind` matter to deletion too. A call with no memory effects
could otherwise still change the program by never returning or by unwinding.
The combined promises let LLVM remove the call when its result has no use.
`noinline` preserves a boundary for analysis but does not force a useless call
to execute.

### This is a deliberate modeling assumption

The body physically writes snapshot storage. `memory(none)` does not mean
"the function is small" or "the writes are probably irrelevant". It says no
memory effects are observed outside the call; noinline does not weaken that
contract.

The design deliberately represents the required save through its token use
while the copied bytes participate in the hidden-continuation mechanism. That is
stronger than a literal description of the body. It is a central optimizer-facing
assumption, not a generally reusable way to mark memcpy pure.

Memory-none calls may be moved or reused as well as deleted. Changes to the token,
sink, outlining, or observers must be checked in local and escaped cases. The
escaping-coroutine regressions now pass, including resumers deeper than the
original caller. Those cases do not establish correctness for arbitrary programs.

### Why the sink needs its own TBAA category

If the context read performed by longjmp appears to read the sink, LLVM must
retain its store and hence the save. Distinct transfer-control and retention-token
tags say that jumping does not read that token.

This removes an unwanted private dependency. The program-memory markers solve
the opposite problem: preserving necessary dependencies across a hidden edge.

## 9. Retaining reachable continuations

The historical prototype tried to prune dead continuations with a different
kind of token: each yield had an address identity, stored in the active record.
A resume asserted that the stored token matched that yield's identity. A mutable
TLS seed attempted to prevent incorrect reasoning from the initial token value.

That scheme could remove unresumed work in a local fixture, but also removed
reachable continuations when a coroutine escaped. The visible IR paths did not
account for all token updates made across hidden native transfers. An incorrect
`llvm.assume` makes a reachable path undefined; it cannot be used as a runtime
dispatch check or repaired by relying on the observed local optimization alone.

Production has no resume seed, token-identity function, yield-site address token,
or equality assumption for pruning resumes. A continuation can consequently
remain in IR even when the worked source program never resumes it. The native IP
and saved flag still implement the transfer correctly.

This removal does not disable ordinary constant folding, inlining, allocation
elimination, or same-SP snapshot elimination. The integer retention token from
section 8 remains, and serves only to retain a required snapshot call.

### Keep the four notions of state separate

| Value | Purpose |
| --- | --- |
| IP-save stack flag | Distinguishes the normal helper return from native resumption |
| Started/done bytes | Persistent coroutine execution state |
| Returnability global | Supplies a nominal fallthrough for inlining |
| Same-SP integer token | Keeps a required snapshot call alive |

## 10. Two allocations are an optimization boundary

The public value contains independent pointers:

```llvm
%coroutine_handle = type { ptr, ptr }
```

Stable state holds the source function, trampoline, flags, exchange, result,
arguments, region cells, and saved output-frame pointer. Active state holds contexts, snapshots,
the home SP, state size, retention token, and allocation region.

Neither record permanently points to its partner. TLS temporarily holds both.
Each resumer keeps its own parent handle and output-frame pointer in local values
that survive through caller recovery, rather than in the active record.

A permanent active pointer in stable state would make active storage reachable
whenever the stable pointer is given to a program-memory marker or otherwise
escapes. Separating them lets capture analysis and scalar replacement reason
about active storage independently.

Local lowering exposes both allocation results before packaging the handle.
This listing abbreviates the allocator attributes:

```llvm
%region = call ptr @CreateRegion()
%state = call ptr @Allocate(ptr %region, i64 88)
%active = call ptr @Allocate(ptr %region, i64 144)
call void @coroutine_init(
    ptr %state, ptr %active, ptr %region,
    ptr %source_fn, ptr %trampoline, ptr null)
%size_slot = getelementptr %coroutine_active, ptr %active, i32 0, i32 0, i32 7
store i64 88, ptr %size_slot
; ... coroutine calls ...
call void @RemoveRegionExact(ptr %region)
```

The state size belongs to the worked fixture and varies with the types. The active
record has a fixed 144-byte layout on this target. Its state-size field allows
snapshot recovery to preserve the full typed state if it was stack-promoted. A
temporary stack slot holding the public two-pointer value is not a third region
allocation.

### What the allocation attributes contribute

| Attribute | Information supplied to LLVM |
| --- | --- |
| `noalias` result | Independent storage for alias analysis |
| `allocsize(1)` on Allocate | Its second argument supplies the allocation size |
| `allockind("alloc,zeroed")` | Allocation with zero-initialized storage |
| `"alloc-family"="malloc"` | Allocation family for object/buffer allocations |
| `allockind("alloc")`, family `region` | Region-handle creation is an allocation operation |
| `allockind("free")`, `allocptr`, matching family | Identifies removal and its freed handle |
| Appropriate `nocapture` / `nofree` arguments | Bound escape and freeing at that call boundary |

These are semantic promises, not requests to optimize regardless of behavior.
Complete declarations also describe memory effects, termination, and unwinding.

For example, the runtime's Allocate declaration is:

```llvm
declare noalias ptr @Allocate(ptr nocapture nofree, i64)
    memory(none, argmem: readwrite, inaccessiblemem: readwrite)
    noinline mustprogress nofree nounwind willreturn
    allockind("alloc,zeroed") allocsize(1) "alloc-family"="malloc"
```

The body can remain outlined while these attributes expose allocation semantics.
Inlining an allocator is not required for LLVM to recognize a replaceable
allocation call. Conversely, an unannotated opaque call with a malloc-like name
does not provide all these facts.

The Attributor promotes suitable Allocate results to allocas when size/capture
facts are available. SROA, scalar replacement of aggregates, can split record
fields into scalar values. GVN forwards values; DSE removes unused stores.
Once no handle escapes through a record field, a redundant region pair can vanish.

A constructor returning an aggregate does not automatically expose independent
pointer-field alias/capture facts early enough for heap-to-stack analysis.
This is why local lowering exposes the allocations directly.

Backend selection remains at link time. Region and bump consume the same generated
bitcode. Both currently eliminate the local fixture's object allocations and
snapshot copies. The codegen test checks both against the same forbidden
allocation calls; passing one backend's IR bound does not establish the other.

### Invariant loads describe values, not just addresses

The stored source-function and trampoline pointers are initialized once, so their
loads can be invariant. This helps devirtualize the stored call target and expose
the ordinary call chain to inlining.

`!invariant.load` means the loaded memory is invariant, not merely that its
address is fixed. It does not apply to arbitrary mutable callback fields in objects.

Nor is the state pointer inside a public coroutine handle invariant. Branch merging
can overwrite that handle with another coroutine. Marking the pointer load in
`LowerCoroutineRegionSlot` invariant made a later `result()` read the old coroutine
after such a replacement. That load is ordinary; `test_coro_reassign` covers the
branch-merge case in debug and release.

An experiment adding invariant-load metadata to every captured scalar argument
produced undef values for several packed i32 arguments in the recursive test.
Those loads remain ordinary. The function-pointer case does not establish that
the generalized annotation is safe.

## 11. Same SP does not mean unchanged spills

LLVM can reuse locations that its visible graph considers dead. Two different
backend transformations mattered.

**Stack-slot sharing** merges spill homes with nonoverlapping visible live ranges.
`--no-stack-slot-sharing` disables that sharing. Disabling ordinary alloca
coloring alone did not protect register spills.

**Register coalescing** can merge different values into one virtual register
before spill slots exist. In an earlier bump fixture using the old 168-byte active
layout, the record base and a derived pointer acquired one spill home:

| Native event | Spill-home value |
| --- | --- |
| Record allocation | A, the active-record base |
| First yield computes snapshot-metadata address | A + 64 overwrites A |
| Next resume computes callee context as spill value + 40 | A + 104 instead of A + 40 |

The wrong context words were zero, so native code restored invalid context and
jumped to zero. The passing region version avoided this destructive calculation:
its promoted record used fixed frame offsets.

Disabling slot sharing could not help because there was only one home for one
already-coalesced virtual register. Recompiling the same bump IR with
`--join-liveintervals=false` produced the correct output.

Both options now apply to debug and release. They are global backend settings:
extra moves, different spilling, and frame/code-size changes are possible.
Their performance cost is deferred to the perf suite. The IR pipeline is unchanged.

This is a concrete consequence of the hidden edge. Fixing one spill-reuse mechanism
does not prove every remaining backend transformation safe for all coroutine programs.


## 12. Preserving registers live only in an ordinary caller

The synthetic exceptional edge preserves locally live values. It does not cover
a nonvolatile register which is unused by the yielding function but live in its caller:

```text
caller keeps pointer P in R12
    helper does not use R12
        helper yields
caller runs and uses R12 for Q
    helper resumes and eventually returns
caller expects R12 still to contain P
```

An ordinary helper that does not use R12 has no reason to save/restore it in its
prologue and epilogue. Saving IP, SP, and the frame address cannot restore P.

On the different-SP branch the runtime emits:

```llvm
call void @llvm.eh.unwind.init()
    nounwind nofree nosync nocallback willreturn
    memory(inaccessiblemem: readwrite)
```

This makes the backend preserve additional nonvolatile state. Those saves belong
to the frame being copied, and its eventual epilogue restores the caller's values.

The guard matters. If inlining proves same SP, optimization removes the other
branch before instruction selection, so the intrinsic cannot force those saves.
If it survives, saves/restores can appear in the enclosing function's prologue
and epilogue. An IR branch around the intrinsic does not promise conditional
machine spills.

This is separate from register coalescing. Saving more physical registers does
not prevent destructive reuse of a spill home.

The resumer also needs to preserve registers owned by its ordinary callers. Its
exit path emits the same intrinsic unless the compile-time frame proof establishes
a local, original-home case. Keeping a register unused in the resumer does not
make it safe to lose that register while the coroutine executes. Fully inlined
local code removes this preservation path before native code generation.

## 13. Restoring bytes without overwriting the resumer

On the first different-SP save, the range is:

```text
higher addresses
    older caller storage, outside this section
T:  original caller SP, recorded on first resume as home
    ordinary callee frames, stack arguments, spills, locals
B:  SP at yield
lower addresses

saved bytes = [B, T), size = T - B
```

A later resumer can be deeper than the coroutine. Its SP must not replace T:
subtracting the coroutine SP from that lower address can underflow the size.
Subsequent saves reuse the established snapshot top. A retained same-SP save
establishes a top at the frame's return-address slot, which later saves retain.

Snapshot destination is always `saved_top - saved_size`. It is not necessarily
the SP in the latest callee context: an elided same-SP save can leave the stored
snapshot associated with an earlier section.

The complete section is restored before source code resumes. There is no
one-frame prefix with older bytes deferred until later.

Restoring original addresses preserves pointers into the section. Such pointers
can exist after heap-to-stack promotion even when the frontend did not explicitly
pass pointers to native stack locals. Relocating the frames elsewhere would require
fixing those pointers too.

### Displace live resumer bytes first

A later caller may use addresses in the destination range. Restoring over them
would corrupt the caller that must receive the next yield.

There are two snapshots with different purposes:

```text
coroutine snapshot: bytes needed to resume Y
displaced snapshot: C's bytes threatened by restoring and running Y
```

When C's SP is below the snapshot top, `displace_range` preserves the whole range
from C's SP to that top. Restricting it to the immediate memcpy overlap failed:
Y's subsequent ordinary calls grow below its stored snapshot and can overwrite
additional live resumer frames. The record contains a buffer, size, capacity, and
destination. There is one displaced slice for the active resume, with reused
capacity, rather than an accumulated collection of partial slices.

### Select the recovery landing before transfer

The resumer knows when it saves displaced bytes. At that point,
`displace_range_inner` retains the original caller IP, extends the saved image by
one pointer word below the caller SP, and changes the caller context:

```text
original caller context:  { caller FP, original IP, caller SP }
temporary return context: { caller FP, recover_caller, caller SP - 8 }

saved image:
    offset 0: original IP
    offset 8: caller bytes beginning at caller SP
```

The destination and redirected context are written before taking the image, so
stack-promoted records inside it include the new routing. The image's first word
is then replaced with the original IP. The live resumer's return-address word is
not changed while `displace_range_inner` is executing.

On Win64, SP is 16-byte aligned at a call site. A normal call pushes an eight-byte
return address. Entering `recover_caller` at `caller SP - 8` gives it that same
callee-entry alignment. Its prologue and locals are below the image destination.
It takes no arguments, retrieves the current coroutine through TLS, preserves the
latest records in the image, clears the displacement marker, and restores the
image, including its own return-address word. Its ordinary `ret` then returns to
the original IP with the original caller SP.

The final memcpy is marked `notail`. A tail jump to the library's memcpy would
discard the recovery frame first, placing memcpy's incoming Win64 argument-home
area inside the bytes being restored. Keeping an ordinary call leaves that area
below the destination. Recovery performs its own epilogue and return after copying.

The caller's spilled values are consequently valid before its continuation begins,
including any reloads the backend places ahead of the flag test. The normal C
calling convention and existing preservation scheme suffice. No recovery call
remains in the caller's LLVM continuation, and no pending-recovery TLS variable
is needed. The image costs one extra pointer word only when displacement occurs;
no active-record field was added.

Putting the recovery decision in yielding code allowed LLVM to forward the
record's initial null displacement value across an invisible resume edge. The
current resumer makes the decision where displacement is visible in IR. Yield
and completion keep using their existing late context loads through longjmp.

This landing sequence relies on the investigated Win64 call/return stack layout.
It is not a general calling-convention guarantee for every LLVM target.

### Run the copy below the destination

A memcpy call executed from the area being overwritten can overwrite its own
return address or other live state. `prepare_resume` chooses:

```text
copy_sp = min(current_sp, restored_section_bottom) - 32
```

The 32-byte allowance belongs to the current Win64 calling setup. It is not a
portable rule for every target ABI.

The abbreviated sequence is:

```llvm
call void @commit_stack(ptr %copy_sp)
call void @displace_range(
    ptr %active, ptr %bottom, i64 %size, ptr %current_sp, ptr @recover_caller)

call void @llvm.stackrestore(ptr %copy_sp)
call void @restore_coroutine(ptr %active)
unreachable
```

`restore_coroutine` is noinline. Its frame lies below both the resumer and the
destination. It copies the snapshot and preserves the current records as described
below, then transfers with:

```llvm
musttail call void @jump_after_copy(ptr %callee_context)
ret void
```

The mandatory tail call makes LLVM restore the copying helper's saved registers
and discard that helper's frame without returning into the frame it just
overwrote. `jump_after_copy` remains a separate noinline, jump-only helper. The
existing returnability gate gives it a nominal return: if it becomes visibly
`noreturn`, LLVM can replace the preceding `ret` with `unreachable`, violating
the structural requirement of `musttail`.

There is no post-copy return through the old resumer code. On the no-copy path,
`prepare_resume` returns normally and its caller performs the direct jump.

The documented stacksave/stackrestore API saves and restores an opaque stack
state, commonly around variable-sized allocas. Using a computed address to
position SP is an additional assumption about the selected backend's lowering.
It is not a target-independent guarantee of that API.

Do not move this transfer back into the restored frame or add calls from that
frame before the jump. The separate helper boundaries are part of the native
stack discipline, not merely code organization.

### Shared stack machinery

Coroutines and returning effect continuations use the same `%coroutine_saved`
prefix in their active records. Its accessors, snapshot allocation, displacement,
and record-preserving copies are shared. `displace_range` receives the recovery
entry address to install: `recover_caller` for coroutines, `effect_recover` for
effects. It stores that address in the saved context; this adds no indirect
ordinary call.

The two native recovery entries obtain their state through their respective TLS
records and inline `recover_stack`. The two restoration entries similarly inline
`restore_stack`, then tail-transfer through their existing jump helpers. Keeping
these thin entries preserves the native frame and `musttail` requirements above,
while the copying and promoted-record preservation each have one implementation.

### Preserve stack-promoted coroutine records

The two records are logically heap allocations, but LLVM can promote them into
a frame also included in a snapshot. Restoring that frame verbatim would roll
back the current caller continuation, resume input, or result to old values.
One mixed inlining case repeated a caller step for exactly this reason.

`copy_record` copies only the intersection of a record's bytes with the displaced
stack range. It is alwaysinline and uses the existing snapshot buffers:

```text
resume Y:
    save C's threatened frames, including any promoted records
    restore Y's snapshot
    recover the current state/active records from C's saved image
    tail-transfer to Y

return to C:
    enter recover_caller through the redirected context, if displaced
    preserve Y's latest state/active records in C's saved image
    restore C's frames from that image
    return normally to the original saved IP
    read C's saved flag and continue
```

The reverse direction matters too: restoring C without first updating its image
could discard a newly yielded value or final result. The active record's size is
fixed; the constructor records the typed state size so this covers exchange,
result, output slots, and captured arguments. Neither record permanently stores
a pointer to the other, preserving their independent capture-analysis properties.

This is preservation of the coroutine records, not a general mechanism for merging
arbitrary heap-to-stack-promoted program objects. The captured-buffer mutation probe
passes but keeps its buffer on the heap; it does not prove that broader case.

### Grow committed stack space through normal probing

`commit_stack` compares its SP with the target, temporarily allocates enough
stack space to reach it, performs a volatile byte read, then restores its SP.
It remains an outlined helper.

On x86-64 Windows the dynamic alloca lowers through `__chkstk`. Successive probes
let Windows grow the committed stack and maintain its guard page and stack limit.
The runtime does not manually manipulate the thread's stack metadata.

The otherwise-unused alloca needs the volatile read to survive. That volatility
is local to probing, not a reason to make exchange/result fields volatile.

Inlining the helper's dynamic alloca into the resumer changed the frame/codegen
shape and produced a crash. Keep it outlined. Exceeding the native stack reservation
still causes stack overflow; this is not an unlimited stack.

### Intrinsics: what they supply, and what they do not

| Intrinsic | Role here | Important limit |
| --- | --- | --- |
| `llvm.addressofreturnaddress` | Locate the helper's return-address slot; also bound the same-frame snapshot | Returns a slot address, not IP; follows the function remaining after inlining |
| `llvm.localaddress` | Obtain backend frame/local address for context word 0 | Does not supply a portable parent-frame chain |
| `llvm.stacksave` | Obtain current stack state for context capture/comparison | Its documented result is opaque; native SP interpretation is target-dependent |
| `llvm.stackrestore` | Restore saved SP and position the copy stack | Arbitrary computed-address use relies on native lowering |
| `llvm.eh.sjlj.longjmp` | Restore context and transfer control | Does not copy stack bytes or restore every register |
| `llvm.eh.unwind.init` | Require preservation of additional nonvolatile registers | Can impose function-wide prologue/epilogue saves |
| `llvm.assume` | Express known stack ordering and parent/child storage separation | A false condition is not a recoverable check; no resume-pruning assumptions remain |
| `llvm.is.constant` | Gate shared-frame copy omission, inline completion, and register preservation on compile-time proofs | Runtime address equality alone cannot establish frame identity |
| `llvm.threadlocal.address` | Address per-thread current-coroutine and output-frame storage | TLS does not make cross-thread resumption safe |

## 14. Compiler and region plumbing

The transfer runtime is generic. The compiler supplies a typed trampoline and
typed storage accesses:

```text
Coroutine.new
    allocate state and active records in the selected region
    initialize runtime prefixes and captured arguments
    produce {state, active}

entry trampoline, first entry only
    prepare shared output handles if needed
    load captured function and arguments
    call the ordinary source function
    store final result

co.call(value)          yield(value)             co.result()
    write exchange        write exchange            read final result
    transfer              transfer
    read exchange         read exchange
```

The exchange type is the declared yield type unioned with `Nil`. The final result
occupies a separate slot. For a declared return type `T`, `co.result()` has type `T | Nil`.

The existing return-region ABI uses a TLS pointer to an output-handle array.
Coroutine switching must switch it too, including when a nested ordinary function
has installed its own frame.

Runtime TLS definitions and declarations leave the TLS model to the target.
In LLVM's x86-64 Windows lowering, explicitly requesting `localexec` accesses
TLS array slot zero without loading the executable's `_tls_index`. That can
write into another module's storage: even the allocator's first `current_ptr`
store caused native environment calls to fail and could corrupt the process
heap. Normal target-selected TLS lowering uses the assigned module index.
This changes native TLS addressing, not the function ABI or continuation model.
There was also an accidental linking dependency: the old `always_one` flag used
ordinary TLS and brought in the executable's TLS support. After its removal,
an all-`localexec` build could have an empty PE TLS directory. A native link
probe confirms that ordinary TLS, or the old-style TLS anchor, restores that
directory. Actual runtime variables must request valid TLS addressing themselves
rather than depend on an unrelated flag to make slot-zero accesses work.

Entry saves the caller's output-frame pointer and parent coroutine handle in
ordinary local values, then installs the coroutine's saved frame. Leaving saves
the current pointer in stable state and jumps through the caller context. After
any recovery, the resumer restores its own saved TLS values. This keeps those
values attached to the particular call, including when later calls originate in
different frames, without permanent parent links in either coroutine record.

The deferred region cells remain in stable state, but the table of pointers to
them is execution-frame data. The trampoline builds that table on first resume;
stack snapshots preserve it across yields. Stable state therefore starts with a
null frame pointer and acquires its suspended frame when yielding. Embedding
the pointer table in stable state created a self-reference and blocked stack
promotion after the default handler requirements added a continuation slot.

That continuation slot still exists for every callable with handler requirements.
It is seeded with the coroutine's region when the requirements can capture, the
contract relates `cont` to anything, or the function contract is unknown. With a
known noncapturing, unrelated contract it stays a valid deferred cell; storing
the unused coroutine-region handle there would keep a create/remove pair alive.
The output-frame TLS accesses use the same active-frame alias category in both
the legacy coroutine path and the effect runtime.

The current frontend conservatively equates captured argument regions and final
output regions using scoped alias expansion. Holding them in the coroutine does
not itself equate them with the coroutine record's region.

Existing output handles seed the slots. New shared outputs use slot zero as their
deferred cell. With multiple slots, the entry trampoline materializes slot zero
and populates the other slots before calling the function. A single slot can stay
lazy. Explicit retrieval before first resume may materialize slot zero; first
entry then reuses it.

`Scope` owns these bindings. `RegionCell.transient` identifies cells embedded in
storage that can die before the region whose handle they contain. Reading such
a cell through `region_operand` discards its stored address; removal must not clear
it afterward. Ordinary cells can be cleared. This is compiler bookkeeping, not a
new language ownership feature.
Removal retrieves all required handles before removing any containing storage.

### The root exception handler is a separate use of the machinery

A source-level Exception yield is distinct from the synthetic native exceptional
edge used to spill registers. In an ordinary coroutine, the cold yield path can
transfer that value to the caller using the normal coroutine mechanism.

At the root, the current handle contains a static exception state and a null
active pointer. `coroutine_yield_cold` recognizes that case, copies exchange into
the root result slot, stores the exception's existing region handle in the root
output slot, and calls the no-argument, noinline `report_uncaught` directly.
That terminal helper resets the effect environment, prints the header, retrieves
the current state from TLS, and passes the root's two-pointer handle to
`report_exception`, which dispatches its reporting method. It then calls C's
`exit(i32 1)`. The test checks status 1 as well as the report text in debug and
release, so a crash after printing cannot pass.

`setup_landing_pad` in `utils.ll` retains its historical name but only initializes
runtime state, including this root coroutine handle. There is no saved startup
context: uncaught reporting terminates the process and needs no return jump.
Keeping the call to `report_uncaught` on the uncaught-yield path also lets LLVM
discard the reporter and the class metadata it references in programs that never
yield an exception. A startup landing block would retain that code unconditionally.

## 15. Layout and source map

### Stable prefix

```llvm
%coroutine = type { ptr, ptr, i8, i8, ptr }
```

| Byte offset | Field |
| --- | --- |
| 0 | Source function |
| 8 | Entry trampoline |
| 16 | Started byte, 0 or 1 |
| 17 | Done byte, 0 or 1 |
| 24 | Saved output-region frame |

Its size is 32 bytes on the investigated target. The typed allocation is:

```text
{ prefix, exchange, final_result, { [N x { handle, destination_bucket }] }, captured_arguments... }
```

`CoroLayout` describes that allocation; `TypeEnvironment.coroutine_layout`
supplies the types and output count. Consistent byte flag stores/loads avoid a
late i1-store/i8-load mismatch that blocked forwarding. This does not change
PaulTalk's Bool type.

The exception-root instance has physical 32-byte fat pointers for exchange/result.
Its result starts at 64, its output cell at 96, and total size is 112.
A different boxed representation previously disagreed with the generated reporter.

### Active record

| Byte offset | Field |
| --- | --- |
| 0, 8, 16 | Caller frame/local address, IP, SP |
| 24, 32, 40 | Callee frame/local address, IP, SP |
| 48, 56, 64 | Coroutine snapshot buffer, size, capacity |
| 72 | Saved section top |
| 80, 88, 96 | Displaced buffer, size, capacity |
| 104 | Displaced image destination, including the saved return-address word; null when empty |
| 112 | Original caller SP, initialized on first resume |
| 120 | Typed state size in bytes |
| 128 | Same-SP retention token |
| 136 | Allocation region handle |

The saved subrecord is 136 bytes; full active size is 144. The obsolete previous
handle pair and caller-output-frame word were removed, saving 24 bytes per active
record. The public two-pointer handle is unchanged.

A snapshot grows when a save requires more capacity. The runtime allocates another
buffer in the same region; old allocations remain until normal region removal.
There is no independent snapshot destructor or geometric-growth policy.

### Source map

| Concern | Source |
| --- | --- |
| IP capture, jumps, recovery, copies, TLS, retention token, attributes | `data_files/coro_runtime.ll` |
| Expression typing/codegen | `AST.py`: `CoCreate`, `CoroutineCall`, `CoYield` |
| Typed storage and middle-level ops | `mid.py`: `CoroLayout`, coroutine ops |
| Allocation/trampoline/access lowering | `lower.py`: `LowerCoro*` |
| Region layouts and bindings | `scope.py`: `TypeEnvironment`, `RegionCell`, `Scope` |
| Allocation backends | `data_files/region_runtime.ll`, `no_region_runtime.ll`, `bump_allocator.ll` |
| Root exception setup | `data_files/utils.ll` and coroutine runtime |
| LTO/backend options | `ptalk_compile.py`: `CompilationJob`, `OptimizationSettings` |

LLVM and xDSL both describe private layouts. Physical changes must stay synchronized
and require rebuilding affected cached bitcode. Constructors embed the active size
and state-size store, and coroutine-region retrieval embeds the region-field offset.
Re-linking old constructor bitcode does not update those operations. Runtime-only
edits can otherwise be picked up at link time without regenerating source bitcode.

Old argument-passer/buffer-filler and coroutine PDL/C++ paths have been removed.
Do not update an inactive lowering while assuming it controls the generated code.

Release uses the existing LTO optimization pipeline. Debug applies always-inline
after linking so IP capture occurs in the enclosing continuation, then hoists
constant allocas. Runtime-helper inlining is required even in debug mode; ordinary
source functions need not all inline.

## 16. Verification, evidence, and limits

### Verify all four levels

| Level | Required evidence |
| --- | --- |
| LLVM structure | Verifier succeeds; attributes/metadata survive linking and LTO |
| Optimized IR | Eligible allocations/copies disappear and caller arithmetic folds; dead-resume pruning is not required |
| Native code | Correct captured IP, independent jump-buffer base, preserved spills, safe SP movement |
| Runtime behavior | Correct exchange/results, memory mutations, ordinary call boundaries, escape behavior |

An IR line count does not prove native correctness. Native success does not prove
copy elimination. A fixture that inlined away an ordinary call boundary does not
test register preservation across that boundary.

For IP/register changes, inspect instructions around the actual helper return
address. For allocator/copy changes, test a path where copying survives too.

Useful focused commands:

```powershell
python tests.py tests.CompilerCodegenQualityTests.test_coro --build-dir temp_build
python tests.py tests.CompilerTests.test_coro_stack --build-dir temp_build
python tests.py tests.CompilerTests.test_coro_alias tests.CompilerTests.test_coro_object --build-dir temp_build
python tests.py tests.CompilerTests.test_coro_escape --build-dir temp_build
python tests.py tests.CompilerTests.test_coro_mixed tests.CompilerTests.test_coro_reassign --build-dir temp_build
python tests.py tests.CompilerTests.test_coro_uncaught --build-dir temp_build
```

Repeat relevant cases with `--backend bump`. Reuse the cache, rebuilding when
implementation/layout changes require it. Performance effects of the global backend
restrictions belong in the perf suite.

The driver writes optimized IR to `temp_build/out_optimized.ll`. Each compilation
overwrites it, so inspect it before running the next case. Count main's instructions
and calls separately from the definitions retained elsewhere in the module.
For the codegen fixture, the object file can be inspected without running it:

```powershell
llvm-objdump --disassemble --x86-asm-syntax=intel --disassemble-symbols=main temp_build/codegen_coro.obj
```

When narrowing an optimizer problem, diagnostics such as MemorySSA and alias
analysis help identify the actual clobber. An extra diagnostic optimization pass
which makes a problem disappear does not establish that the production pipeline
already performs that transformation.

### Current evidence

The maintained codegen fixture executes correctly on region and bump backends,
with no object-allocation, region-removal, snapshot-copy, recovery-helper, or
stack-probe calls in `main`. Caller arithmetic folds to 15 and 35. The same
allocation prohibition applies to bump mode; it is not exempted from checking
`bump_malloc`. The unresumed `12345` tail may remain in IR.

Measured with the 144-byte active record and the installed Windows LLVM pipeline:

| Backend | Non-terminator `main` lines | Allocation/copy checks | Expected output |
| --- | ---: | --- | --- |
| region | 160 | Pass | 5, 15, 6, 35 |
| bump | 160 | Pass | 5, 15, 6, 35 |

Focused behavior checks cover recursive stack arguments, later resumers at
different depths, mixed inline/out-of-line yields, caller-local values,
bidirectional scalar exchange, returned buffers, fresh object results, and
uncaught-exception reporting. The maintained escaping-coroutine test varies creator
depth and ten resumer depths from 0 through 64 using executable arguments, compiling
once per mode. A separate probe checks returning after another yield at the same
depths. Both run in debug and release. Stack commitment
also passed a separate 128 KiB native growth probe.

`test_coro_reassign` replaces a coroutine in a conditional branch and checks that
`result()` reads the replacement. It reproduced a release miscompile caused by an
invalid invariant load. `test_coro_uncaught` now requires status 1, rather than
accepting any termination after report text is printed.

These are focused checks, not a full-suite or performance-suite result. Line counts
describe a particular compiler build and are subordinate to the checked allocation,
copy, and execution properties. Historical malloc-backed and region-backed probe
results must remain associated with their original source and pipeline.

### Outstanding work

General conversions between coroutine types can produce different exchange/result
layouts. Reinterpreting two pointers does not adapt offsets. That issue is deferred.

Reference-valued yield/resume region relationships are incomplete. The final-result
path has explicit region facts; successful scalar exchange and object-return tests
do not establish the missing exchange case.

TLS and native stack addresses tie execution to a thread. This document does not
establish cross-thread resumption or arbitrary foreign-frame support.

Preservation of arbitrary program objects promoted into a copied frame remains
less well covered than preservation of the two coroutine records. The global
register-allocation restrictions also await the broader performance comparison.

### The historical partial-copy optimization

`jmping_stable.ll` and `jmping_stable_opt.ll` retain the earlier prototype, including
its discarded resume-token pruning. They are labeled historical at the top of each
file and are not alternate implementations of the production runtime.
Its different-SP path restored a prefix and deferred older bytes. A post-loop helper
could then make repeated copy-rest work sink out of the loop.

The key shape was a second token-producing operation:

```text
helper():
    yield()
    token = copy_rest_inner(active)  // outlined, modeled as memory(none)
    sink = token

helper()
while condition:
    helper()
helper()                            // overwrites the earlier sink values
```

After inlining, a later sink store with no intervening observer makes earlier
stores dead. Because copying was exposed as a memory-none token call, its dead
result use could disappear with them. The desired optimized shape kept the final
copy-rest operation after the loop. The post-loop helper was important: this did
not establish the same sinking when no such call existed.

This is why the prototype kept copy extents and tokens in ordinary SSA/memory
operations instead of an opaque stack-switch routine. GVN, DSE, and loop
optimization could see the relationships. But moving actual restoration past
an intervening access to unrestored bytes is unsafe; the appealing optimized
shape alone was insufficient evidence of correctness.

That path was abandoned. Stack arguments can extend above a frame's return-address
slot, and pointers can reach older storage, including heap-to-stack allocations.
The investigated bounds and deferred-read ordering did not establish a safe
general partial restore under the project's constraints.

Same-SP elimination remains. It is distinct from that abandoned partial-copy path.

### Maintenance questions

Before changing a mechanism, be able to answer:

- Where does its native continuation enter, and which helper instructions are skipped?
- Which memory must retain its old value, and which must be treated as changed?
- Is the attribute an ordinary physical fact or part of the hidden-transfer abstraction?
- What keeps a required snapshot alive when the handle escapes?
- What lets that snapshot disappear in the local fixture?
- Could the change affect inlining, capture, TBAA, or spill reuse elsewhere?
- Which test will still exercise the mechanism after optimization?

Treating an intrinsic, attribute, or empty asm as an isolated magic incantation
is how earlier regressions were introduced. The implementation depends on their
combination.
