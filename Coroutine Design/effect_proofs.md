# Effect handler runtime proofs

> **Historical experiment.** The current compiler implements handler calls in [compiler/handlers](../compiler/handlers).
> See the [current coroutine guide](README.md).

This document starts with the isolated experiments for
`Design Docs/Effect System.txt`, then describes their source integration.
Suspension in the new interface happens by invoking a handler. The older typed
`Coroutine` and `yield()` implementation still coexist with it.

The separate [delimited returning-resumption probes](delimited_proofs.md) evaluate
the proposed semantic alternative. They do not change the source implementation
described here.

## Run

From the repository root:

```text
python -m tools.probe_effects all
python -m tools.probe_effects immediate --backend region
python -m tools.probe_effects channels_queued_outlined --debug --backend bump
```

`all` runs fifteen fixtures in debug and release with both allocators, sequentially.
It builds LLVM directly; it does not compile PaulTalk or rebuild the stdlib.
Generated LLVM, bitcode, objects, executables, and JSON results go into the
existing `temp_coroutine_design` directory. `--trace` adds diagnostic output and
disables the uninstrumented quality checks.

The runner appends `effects.ll` to the committed coroutine runtime so the probe
can reuse its save, copy, and post-copy jump helpers without modifying their visibility
in production. It links the actual region or bump runtime and Windows utilities.
The debug path runs always-inline and alloca hoisting. Release uses the driver's
full-LTO command, its current optimization settings, and alloca hoisting. Native
generation retains WinEH, no-stack-slot-sharing, and join-liveintervals=false.
The probe main also carries the disable-tail-calls attribute used by generated
PaulTalk functions. Unused fixture/runtime definitions are removed after these
optimizations, with no subsequent optimization pass.

The raw linked target is explicitly set to the host before optimization. Merely
overriding the triple at native code generation would be too late.

## Control flow

An installation has a handler method/value, a previous binding, and an FP/IP/SP
jump target. The fixed method/value fields stand in for one selected handler
behavior in these fixtures. They are not a decision that a language-level
handler may have only one method.

A resumable invocation saves its continuation, exposes the previous binding,
and calls the selected handler as an ordinary function with a final continuation
argument. The handler executes below the suspended computation on the native
stack. An immediate continuation call can therefore jump directly back without
copying a snapshot. It does not create a return continuation for the handler.

If the handler queues the continuation and returns, the invocation saves the
stack section and jumps to the installation. The queue tests subsequently make
an ordinary call that overwrites 8 KiB of stack storage, then resume the queued
continuation. The restore helper moves below the destination, restores the
snapshot, and uses the committed musttail jump bridge instead of returning into
the overwritten frames.

The continuation advances. The loop fixture queues the same record eight times,
each time continuing with the next iteration's state. It does not replay the
first captured state. Code after the installation runs once per handler return
and again when the computation finishes its body normally.

The nonresuming fixture calls one implementation normally, observes its ordinary
return, then invokes that same implementation as a handler. Its return triggers
the installation jump and skips the rest of the body. No continuation argument
or snapshot is involved in that second invocation.

## Handler views

The current view is a TLS pointer to two binding-head slots: `sched` and `tag`.
The integer-valued `tag` makes cross-channel restoration directly observable.
Installing a binding copies the previous heads into new scope-local storage and
changes the selected head there. Invoking a handler similarly makes a dispatch
view with just that channel popped. Neither operation modifies an earlier view.

`effect_bind` builds a binding and view without publishing it. Callable scopes
capture the installation's jump target next, then publish the view on entry to
the body. Value-only tag bindings publish after their fixed fields are written;
these fixtures read those bindings as values and do not invoke methods on them.
The binding helper does not clear the entire record: its fixed fields are always
assigned, and a callable scope initializes its jump context before use. Required
snapshot-buffer initialization remains in place.

The resumed block restores its saved view pointer. Scope exit restores its
parent view, including when reached through the installation jump. The output-
region frame is also saved and restored at these boundaries. It is tested with
distinct frame addresses, without interpreting their unused output slots.

The `channels` fixture starts its computation with `tag=1`. Its scheduler handler
temporarily installs `tag=2`, changes its output-region frame, and resumes without
executing scope cleanup. Both resumed observations must see `tag=1` and the
original output frame. A second invocation checks that the scheduler binding was
reinstated too. `channels_outlined` retains ordinary native call boundaries.

The queued versions install `tag=3` within the suspended computation. The handler
uses `tag=2` while queuing, then returns. At the scheduler installation's exit the
enclosing `tag=1` must be visible. Another ordinary function installs `tag=4`,
overwrites 8 KiB of stack storage, and resumes. The captured computation must
recover `tag=3` and its output frame. The outlined version puts this captured tag
binding in a separate native function frame. Final exit from the enclosing tag
scope checks `tag=0` and the original ambient output frame.

`forward` invokes a nested scheduler handler, which invokes the same channel
again. It must reach the outer scheduler while still observing the caller's
`tag=3`; popping sched must leave tag alone. The outer handler's return jumps over
the inner installation to the outer installation. Sentinel writes after the
aborted invocations must not execute. `nested` instead aborts only the inner
installation, leaves the tag scope normally, then invokes the restored outer
scheduler.

## Capture storage

The continuation record contains its FP/IP/SP context, snapshot buffer/size/
capacity, stack top, and allocator region. Installation records have their own
jump contexts. The root continuation and scheduler binding are explicitly
region-allocated, so their heap-to-stack promotion is tested rather than assumed.
Frame views and nested bindings use scope-local stack storage. The queued tests
exercise preservation of this storage in snapshots; they do not claim heap-to-
stack promotion for objects that started as allocas.

There is also scope-local `{ ptr, i1 }` capture storage for the saved IP and entry
flag. Its lifetime covers the whole installation or invocation. The existing
noinline `save_ip_inner` writes it, through the existing synthetic
invoke/cleanuppad spill-forcing mechanism. Only initial entry publishes the IP
into the persistent context. The flag clear remains volatile. IP publication is
now an ordinary store in this probe, paired with the explicit context loads in
`effect_jump` described below. The committed coroutine runtime still uses its
original volatile IP publication. Application values do not use volatile
exchange loads/stores.

This matters for repeated handler returns. The first experiment put the flag/IP
temporaries inside the small save helper. After inlining, their lifetimes ended
before the installation body ran. LLVM reused their stack slots for subsequent
captures. Jumping back to the installation then reread another capture's IP and
overwrote the installation target, causing a loop. Giving each scope lasting
capture storage and publishing its target only on initial entry fixes that
specific error.

For a returned handler, `llvm.eh.unwind.init` on the snapshot path makes the
containing function preserve nonvolatile registers owned by suspended callers.
That path disappears in the proven inlined immediate-resume cases. It is not an
additional global function-entry hook.

## Jump lowering

`effect_jump` reads exactly FP, IP, and SP from the saved context, puts those
three words in a stack-local jump buffer, and passes that buffer to the existing
LLVM longjmp intrinsic. The rest of the coroutine or binding record is not an
operand of the opaque register-identity operation. LLVM can therefore remove
unused record fields and their region handles while keeping the transfer data.
This is also why ordinary IP stores are sufficient here; simply removing the
volatile IP store with the old opaque-record transfer was unsuccessful.

The small buffer needs a stable general-purpose-register address. An initial
direct-alloca version passed release tests but crashed in queued debug execution:
the emitted code restored RBP from an RBP-relative buffer, then tried to load IP
and SP relative to the newly restored RBP. The working version uses the existing
empty register-identity technique on the small buffer's pointer. Its input is
not marked nocapture, since the operation returns an alias of that pointer.
Using the pointer directly also avoids temporary ptrtoint/inttoptr conversions.

The inspected debug sequence now has the form:

```text
lea rcx, [rbp + buffer_offset]
mov rbp, [rcx]
mov rax, [rcx + 8]
mov rsp, [rcx + 16]
jmp rax
```

Changing RBP cannot change the subsequent buffer addresses. The existing
nominal-return guard and nomerge behavior remain. No extra spill-all operation,
calling convention, or backend flag was added.

The three-word buffer still entails small fixed stack stores at a transfer. It
is distinct from saving/restoring the potentially large suspended stack section.
The buffer itself never requires a heap allocation, and its stores replace the
larger-record materialization in optimized inlined cases. Out-of-line paths can
still copy those three words from a retained record. The post-snapshot-copy
musttail bridge remains the committed runtime helper.

## LLVM visibility

The probe retains the runtime's nominal-return technique around its physical
jump. Making the resuming handler visibly noreturn obstructed inlining in an
early pipeline experiment. After the handler call, the invocation checks whether
the current coroutine has already been reinstated. That makes the nominal return
from a resume bypass queue-and-abort snapshot work. In the inlined case LLVM
folds this check and deletes that work. The actual jump does not return.

This does not prune the captured continuation or assume a bound on how often it
will run. Both the resumed control-flow path and its existing program-memory
barriers remain.

The resumed block restores the handler and output-region environment from saved
locals. Duplicating these pointers in the coroutine record and restoring them
both before and after the jump unnecessarily kept the installation allocation
alive. Removing that duplicate representation allowed both local records to
promote.

Invariant-load metadata applies to the installation's fixed method/value/parent
pointers and the binding slots in published views. It does not apply to the
mutable TLS pointer, jump contexts, or the handler object's mutable fields. View
construction completes before publication; rebinding constructs another view.
Empty spill and register markers use the committed mechanism. Program-memory
barriers retain their read or read/write effects and program-memory TBAA tag,
but no longer take dummy pointers to private coroutine/binding records. Those
operands kept otherwise dead private storage observable and obstructed its
elimination. This change does not remove the barriers or weaken their memory
effects. No new machine instructions in inline assembly were introduced.

Adding the extra view indirection initially prevented elimination of a local
coroutine allocation. A reduced comparison reproduced it by adding only a view
to the previous single-head probe. Supplying invariant-load metadata for the
unchanging binding slots recovered the optimization. Extra TLS memory tags, a
per-continuation transfer flag, and moving the active-coroutine pointer into the
view did not solve that regression and were removed. The retained representation
has two binding slots, the original separate current-coroutine TLS slot, and no
additional continuation-record field.

The next nested-scope obstacle was metadata loss during aggregate splitting:
an invariant `[2 x ptr]` frame load became scalar loads without invariant
metadata. One of those loads fed an unresolved handler call after scope exit.
`effect_view` now emits scalar invariant loads directly. This resolves the call
and allows its unused snapshot path to disappear.

The remaining record/region retention required exposing only the consumed jump
words, dropping the redundant private-record operands from memory barriers, and
removing whole-binding zeroing. The forwarding fixture additionally benefited
from capturing its installation target before publication: its record was no
longer reachable through TLS while that target was still being initialized.
No publication/unpublication workaround was retained; construction and activation
are separate steps.

## Results and checks

All 60 fixture/mode/backend combinations passed on the current x86-64 Windows
host. Each executable reports its result, the number of snapshot saves and
restores, and a failed-checkpoint field. The runner checks all four values.
Environment observations record a failure rather than injecting a printf/exit
branch into every observation. The failed-checkpoint field is zero in every
passing run.

| Fixture | Result | Saves | Restores |
| --- | ---: | ---: | ---: |
| immediate | 19 | 0 | 0 |
| outlined | 19 | 0 | 0 |
| queued | 21 | 2 | 2 |
| queued_outlined | 21 | 2 | 2 |
| loop | 29 | 0 | 0 |
| queued_loop | 37 | 8 | 8 |
| abort | 11 | 0 | 0 |
| channels | 19 | 0 | 0 |
| channels_outlined | 19 | 0 | 0 |
| channels_queued | 21 | 2 | 2 |
| channels_queued_outlined | 21 | 2 | 2 |
| forward | 7 | 0 | 0 |
| nested | 13 | 0 | 0 |
| memory | 19 | 0 | 0 |
| memory_outlined | 19 | 0 | 0 |

The immediate, loop, abort, channels, forward, nested, and memory release fixtures
eliminate their local heap allocations, region create/remove pairs, initialization
calls, and unused snapshot paths. Their quality checks reject those calls, buffer
growth, stack probes, non-inlined transfer helpers, and indirect calls in main.
These properties hold for both region and bump allocation.

The memory fixtures allocate a mutable cell, let the handler change it from 17
to 24 and then 35, and check both values immediately after resumption. The inlined
fixture also eliminates that cell's heap allocation. The outlined version keeps
ordinary native call boundaries. These checks establish the observed mutations;
they are not a proof that a program-memory barrier can be omitted.

For the region release builds, main non-terminator lines changed as follows
during this optimization round:

| Fixture | Before | After |
| --- | ---: | ---: |
| immediate | 121 | 94 |
| loop | 268 | 213 |
| abort | 53 | 46 |
| channels | 166 | 145 |
| forward | 186 | 134 |
| nested | 271 | 165 |

The corresponding optimized bump builds have the same final main line counts.
These are IR-size measurements, not execution-time benchmarks.

Two diagnostic negative controls omitted the frame restoration and output-frame
restoration from the resumed block, separately. An earlier version reported
checkpoint failures 22 and 121. With the optimized lowering, the missing frame
restore faults through the stale view; the missing output-frame restore still
reports checkpoint 121. Both intentionally broken variants fail. These controls
do not change the maintained source, and the affected passing artifact was
regenerated afterward.

The earlier unsuccessful attempt to store a 32-bit region ID in the record was
not needed and remains reverted. The formerly retained region pair and indirect
call in the nested fixture are gone. Queued paths still allocate and copy where
needed. Forced out-of-line fixtures are correctness checks; they are not required
to attain the fully inlined fixtures' allocation-elimination result.

The runner reports optimized main non-terminator lines using the existing
codegen-quality helper, plus binary size. Debug main is a small wrapper around
uninlined fixture functions, so its line count is not a debug/release performance
comparison.

## First source slice

[handler.ptalk](../test_modules/cases/handlers/handler.ptalk) now exercises a complete path through the compiler.
It installs a `Stopper` on the `stop` channel, calls `work` through the ordinary
function ABI, and invokes `stop.stop(value)` there. A normal call to the same
method returns normally. Copying `stop` into the local `ordinary` also produces
an ordinary method call. The channel invocation transfers to the end of `do`.
The program prints `3` followed by `12`; neither `999` nor `998` is printed.

The grammar currently accepts explicit `uses (...)` on top-level function
definitions and `do { ... } with name value;`. Required names are checked at a
function call, and their types must be compatible with the installed values.
Slot order is canonicalized by channel name. The call prepares a TLS view only
when its required slots differ from the current layout; no native parameters
were added. Function-variant conformance includes the requirements.

Installation copies the handler value into scope-local storage. That copy is
immutable for its lifetime; the object it refers to is still mutable. Reading
the copy uses scalar invariant loads so LLVM's aggregate scalarization does not
discard the information needed for method devirtualization. The binding and
the writable IP/flag capture storage are separate allocations, as in the runtime
proof. Both the handler view and the output-region frame are restored at exit.

Source integration exposed a memory case the global-cell runtime fixture had
not covered. With only an operand-free memory barrier, LLVM promoted a local
handler's state to SSA and selected its pre-installation value on the resumed
edge. The handler's update was lost. The exit now explicitly exposes its mutable
storage to the read/write barrier: object data for a fat pointer, buffer data for
a buffer. The copied handler descriptor itself is not made mutable by that
barrier. The barrier is empty machine code, with `nocapture` and `nofree`
information; there are no volatile loads or stores of application data.

The source quality test checks that dispatch and transfer helpers inline, that
no indirect calls remain in main, and that no memcpy/memset, snapshot-growth,
or stack-probe calls remain. The mutable handler object's allocation still
survives the production pipeline. An additional diagnostic Attributor run can
promote it, but that pass was not added to the compiler. Allocation elimination
for this source example remains an integration optimization to finish.

This is deliberately a narrow implementation. Functions with handler
requirements need an explicit region contract, such as the example's
`~> no_alias`; default and whole-call alias inference involving channels is not
implemented. Handler parameters participate in input-region checking and their
values/region handles are retrieved lazily. No broader default alias policy
has been chosen.

Region lifetimes inside installed scopes, reassignment of outer locals across an installation, and
return/break/continue within an installed scope currently produce unsupported-
feature diagnostics. They need abandonment cleanup and boundary state handling.
These restrictions describe the implemented slice, not proposed language rules.
Object-method invocation is the implemented invocation form; function-valued
handlers and method requirements are not integrated. Immediate implicit `Coro`
invocation is described below. A function with requirements cannot yet be converted
to a function value. Existing `yield()` and coroutine APIs are unchanged.

## Immediate Source Resumption

[handler_resume.ptalk](../test_modules/cases/handlers/handler_resume.ptalk) exercises two immediate resumptions through
ordinary function calls. Its one-argument `Stepper.step` is called normally.
When invoked through the `step` channel, the two-argument overload is preferred
and receives an implicit trailing `Coro`. That method updates its object and
passes the continuation to the ordinary `resume` function, which calls it.
Control returns to the point after the channel invocation in `helper`, then
continues through `work` and beyond the installation. Neither the 998 after
`Coro.call()` nor the handler's following 999 executes. Output is 10, 17, 21, 21,
42. The local buffer and the caller's buffer remain usable.

Bare `Coro` is a new builtin, distinct from the existing typed `Coroutine`.
Its native value uses the 32-byte fat-pointer layout
`{ ptr, ptr, i64, i32, i32 }`: type pointer, continuation-record pointer,
unused word, type offset, and region ID. Typed `Coroutine` still has its
existing two-pointer representation and returning `.call()`.
The new `.call()` takes no arguments, produces no value, and transfers control
without returning to its invoker. Existing ordinary function signatures have
not gained hidden parameters. A method taking `Coro` has the explicit parameter
written in its signature.

The continuation record is allocated with `Allocate` in a region supplied by
the normal lifetime plan. It contains the three-word FP/IP/SP context, its
region handle, a resumed bit, and a pointer to its invocation boundary. Retained
execution adds a stack-copy descriptor and upper stack bound, bringing the
record to 80 bytes. The invocation boundary is separate stack storage containing
a bucket pointer and parent boundary. The mutable bucket itself
is allocated separately when needed. Embedding that mutable list in a saved
stack image would restore obsolete registrations. The
separate stack-local capture storage contains the IP and flag used by
`save_ip_inner`. Only that capture flag is volatile; application data and the
resumed bit are not. Ordinary region retrieval reads the descriptor's region
ID through the same `RegionOf` path as class values, without loading the record.
The record also retains its allocation-region handle.

`Coro?` and generic storage use the existing `{ ptr, i192 }` representation.
The 192 bits are the payload after the type pointer, not the size of the entire
value. Boxing preserves the full descriptor rather than allocating a second
box. A nullable field initialized to `nil` receives its region ID through the
existing nullable-reference assignment path, so retrieving its region does
not require a non-null continuation record. Narrowing it to `Coro` keeps that
same descriptor, including the region ID.

`EffectCapture` uses the same synthetic invoke/cleanuppad mechanism as the
installation capture. It returns the initial-entry flag together with the
previous handler, output-region frame, and active-boundary pointers. Those pointers
stay as values in the invoking activation, as in the original proofs. They do
not need fields in the continuation object for this immediate case.

On initial entry the compiler pops the selected channel and emits the ordinary
method call. `EffectResume` marks the continuation resumed, reaps abandoned
handler/helper regions through the invocation boundary, then transfers to its
saved context. `effect_jump_context` shares the existing scalar FP/IP/SP
loads, local three-word jump buffer, and stable-register pointer identity with
the nonresuming abort path. There is no new assembly instruction sequence,
returns-twice annotation, exception unwinding, or stack snapshot in this slice.

The nominal return needed to preserve ordinary inlining is still present in
the LLVM model. `EffectReturned` checks the resumed bit before entering the
abort-and-reap path, so a handler which resumed does not retain that fallback
solely because LLVM models a possible return. A handler which returns without
resuming takes the existing installation-exit path.

After capture resumes, `EffectContinue` restores both TLS frames and the active
boundary. The compiler
also exposes the evaluated handler object and non-value arguments to the
existing write memory fence. This keeps updates visible after transfer
when LLVM promotes application storage; the immutable descriptor itself is
not treated as mutable. Output cells also receive address-bearing fences at
transfer targets so a handle materialized before transfer cannot be replaced
with the cell's earlier null value. Incoming bindings and immutable descriptors are
retrieved lazily and cached per scope. Shadowing an installation clears those
caches. The handler-view entries also use invariant loads, as in the proofs.

`Coro.call()` used as a statement desugars to a return-like `Resume` statement.
It reuses return-value liveness and evaluates the continuation pointer before
emitting local removals. It then performs the transfer. This handles direct
early resumption inside a branch without leaving removals after an unreachable
ordinary return. The invoking `work` regions are not reaped during resumption;
they remain live and are removed at their ordinary points afterward.

Capture dependencies and coalescing are described under Continuation Contracts
below. Boxing and nullable-field storage are supported. Ordinary forwarding
with local regions is now integrated using
installation/invocation boundaries and write-through output cells; see
[Forwarding Integration](boundary_reclamation.md#forwarding-integration).
Passing bare `Coro` into the older typed `Coroutine` remains unsupported.

The initial source slice confined each implicit continuation to its invocation.
The retained source extension below adds the advancing continuation identity
demonstrated by the queueing probes. That requires capture facts and persistent
region/bucket placement before source code may store a continuation for later.

### Optimization And Tests

The single-resumption source quality test retains the buffer/work/helper shape.
Before the retained extension, at the production inlining threshold of 1000 it removed the continuation
allocation, its region operations, the work/helper calls, indirect dispatch,
and memcpy/memset calls. It allows the existing handler-object allocation and
region pair, and checks a 130-line non-terminator main budget. The larger two-resumption example
is behavior coverage; its `work` can remain outlined at this threshold, keeping
continuation machinery in that function. A diagnostic run at 2000 eliminated
that machinery, but the production threshold was deliberately left unchanged.

Experiments outlining the nonresuming fallback and passing the bucket explicitly
to registered removal did not recover that larger case at 1000 and were removed.
The original registered-removal API and 64-byte region header remain. Registration
creation now describes its bucket argument and private allocator-state accesses
with `memory(argmem: readwrite, inaccessiblemem: readwrite)`; removal retains
its broader effects because it discovers the bucket through the header.

The behavior tests cover repeated resumption, an ordinary forwarding function,
mutable handler state, live caller/local buffers, and a handler that either
resumes early or returns normally. Negative cases cover retention contracts
and wrong `.call()` arity. The new forwarding case includes nested installations,
deferred scratch allocation, and an ordinary helper that may resume or return.
Forwarding and typed-coroutine output/alias tests pass in debug and release with
region, bump, and GC backends. These are focused tests, not a full-suite claim.

## Continuation Contracts

Functions declaring `uses` have an implicit region parameter `cont`. Their region
annotations can name it, for example `~> { step.saved == cont }` when a helper may
store the continuation in that field. `cont` is reserved as a parameter/local name
in those functions; a normal parameter named `cont` in a function without `uses`
retains its ordinary meaning.

The continuation's fixed input relationships include the reference parameters
and handler environment. A preliminary backward-liveness walk adds dependencies
on the local regions needed across effectful calls and handler invocations.
It includes call arguments so pending caller-side removal also remains valid.
The normal graph compatibility check and hidden-region coalescing then run on
those facts; this does not weaken the callable's declared region contract.

The caller supplies a pointer to a `{ handle, destination_bucket }` cell for
`cont` after the ordinary return cells in the TLS frame. All entries now use
the same representation and retrieval path. Forwarding a cell does not require
creating its region; the first allocation materializes it and writes the handle
back into that original cell. Removal reads the handle without materializing it,
so an unused cell can stay null. Ordinary native function arguments are unchanged.
Existing bitcodes for functions using `uses` must be regenerated: the final entry
previously contained the handle itself. Functions without it keep their frame layout.

Handler scopes keep their locally supplied context region live through either
scope-exit path. This prevents a handler transfer from skipping its ordinary
removal. Incoming context handles continue to be reclaimed by their caller.

The contract layer is implemented. Bare, boxed, and nullable `Coro` share
fat-pointer-shaped storage; the storage/resumption test exercises a nullable
field, generic field, and `Object` conversion.

## Retained Source Execution

[handler_retained.ptalk](../test_modules/cases/handlers/handler_retained.ptalk) stores a continuation in `Stepper.pending`,
returns from its handler, and retrieves it after the installation exits. Calling
it resumes through an ordinary helper, preserving a buffer across two queued
suspensions. It also allocates a temporary after restoration, before reading the
captured buffer, to expose premature reclamation that retained allocator pages
could otherwise mask. It prints `99`, `41`, `42`, `18`, and `17`. The discard test omits those
resumptions and expects only `7` and `17`.

`EffectCreate` reuses the currently advancing retained record. An invocation
clears its saved-copy length because its new FP/IP/SP supersede the previous
suspension. It also temporarily clears the active record while the handler
runs. `EffectContinue` reinstates the captured record and the saved handler,
output, and boundary environments. Immediate-only records need not be published
in TLS, since their contracts do not permit retaining a reference to them.

When a retaining handler actually returns, `EffectReturned` preserves the
nonvolatile registers with `llvm.eh.unwind.init` and calls the existing `save_copy`
in the continuation's region. Boundary setup has already allocated stable buckets. The snapshot
runs from the captured SP through the program-entry frame. A root marker records
that upper bound for compilations using handlers; it is omitted from programs
without them. The marker adds no parameters to ordinary functions.

Only after saving does a normally returning cleanup helper reap the invocation
and installation boundaries. The helper returns before the nonlocal jump, so
its register saves are restored normally. Immediate resumption takes none of
this snapshot/return-cleanup path.

A later `EffectResume` moves SP below the destination slice, commits stack pages
if needed, and calls the outlined restore helper. That helper copies the saved
bytes and musttail-calls `jump_after_copy`. It does not return to the resumer.
Resume liveness preserves the destination region and its pointed-to regions;
treating it as an ordinary return would remove locally held continuation
storage before restoration. Other locally dead regions are still removed.

The PDL allocation hoister now puts constant-count LLVM allocas before calls,
including allocas already in the entry block. It does not hoist heap-allocation
calls. Otherwise inlining the
conditional continuation factory splits that block and leaves capture slots
in a non-entry block. LLVM then rejects ordinary helper inlining for a dynamic
alloca. This changes the existing lowering rule, not the LLVM pass order.

The transfer flag's TBAA category is separate from other private state. Effect
jumps describe their prepared jump-buffer accesses separately too. The resumed
entry explicitly restores the required TLS state; application-memory fences
are retained. Ordinary typed-coroutine jumps keep their existing category.

Effect `stacksave` calls have a separate `stack state` alias category. LLVM gives
this intrinsic broad memory effects to preserve its ordering with allocas. With
no alias metadata, MemorySSA also treated it as overwriting an initialized region
cell and bucket, losing the known handle and empty-head facts. The new category
retains the intrinsic's memory effects while separating stack state from those
contents. The native handler audit includes a dynamic alloca between two tagged
stack saves and checks that the second SP covers the allocation. No new memory
invariants or register spills are introduced.

The source codegen targets are restored in the production pipeline. Bucket setup
now belongs to boundary installation; ordinary cell initialization only copies a
destination pointer. The frontend records the context handle before capture, and
the stack-state metadata preserves that known value. The immediate-resumption
fixture removes continuation and bucket allocation, their region operations,
work/helper calls, and stack copying. Its one remaining allocation/region pair
belongs to the handler object, as permitted by the original test.

Measured release results with the region backend before the handler-body lifetime
extension described below:

| Fixture | Main non-terminator lines | Executable bytes |
| --- | ---: | ---: |
| helloworld | 6 | 36864 |
| optimization | 2 | 36864 |
| handler | 63 | 37888 |
| handler_buffer | 58 | 38400 |
| handler_resume | 81 | 38400 |
| typed coro | 157 | 39936 |

At that point all six codegen tests passed without changing their limits. LTO internalization
remains disabled, pruning remains the existing extract/link operation, and the
inlining threshold remains 1000. No stdlib annotations were changed.

The quiet native forwarding fixture is a separate remaining optimization target:
its work/helper calls now inline, but a nested reaping loop still keeps a bucket
allocation and region pair alive. The assertion remains enabled. Broader resumer
cleanup and nested escaping-continuation cases also need coverage before claiming
general retained-continuation support.
Handler scopes whose capture contexts map to distinct regions are explicitly
rejected for now; choosing an arbitrary backing region could free their buckets
while another captured continuation still needs them.

## Handler-Body Lifetimes

`handler_locals.ptalk` exercises allocations directly in nested `do` bodies. It
covers ordinary completion, abandonment, immediate resume, retained resume, and
discard. It also checks an enclosing buffer whose removal may be skipped or may
already have happened, and a new buffer read after the scopes through a separate
reference even after the continuation is discarded.

The existing liveness walk determines placement. A body-created region live at
the body's exit gets a deferred cell initialized in the enclosing scope. Its
allocating expression still materializes the region inside the body. The cell's
saved destination keeps that region out of a shorter-lived handler bucket and
makes its handle accessible for later removal. Regions dead within the body keep
their ordinary creation/removal points and current-boundary registration.

An enclosing region can be removed in the body before a subsequent transfer skips
to the scope exit. Such a region uses a shared cell: body removal clears the cell,
and scope-exit cleanup reloads it instead of using the cached entry handle. If the
transfer happened before that removal, the cell still holds the handle to remove.
This avoids both missed cleanup and double removal without new aliasing rules.

The after-scope reference case exposed a memory-model gap. LLVM promoted the
enclosing buffer's element to SSA and selected its pre-scope null value on the
handler-exit edge, losing a store made before the nonlocal transfer. Address-bearing
exit fences now include live outer references as well as the handler and region
cells. The new behavior test passes in debug/release, and a temporary allocator
audit found all regions returned to the free list without cycles at process exit.

The address-bearing destination fence now has `memory(write)`: changes made
before a transfer must invalidate later loads, but the destination does not also
need to observe the old contents. The departure read markers remain unchanged.
This lets LLVM eliminate unused buffer-header stores and their region pairs;
`handler_resume` again passes its original codegen checks. The mutation fixture
also checks a write through an ordinary helper, untouched and zero-initialized
buffer elements, and mutation of a separate outer object.

`handler_buffer` still retains its whole-buffer memset. The same initialization
survives in a minimal LLVM example which
zeroes an alloca, overwrites its first used element, passes the element's address
to a write-only operation, and reads the element afterward. The opaque address
use blocks scalar replacement, and dead-store elimination does not discard the
remaining initialization. An extra diagnostic O3 run did not remove it either;
the production pipeline is unchanged.

The buffer codegen target now permits at most one zero initialization of at most
24 bytes, and only when its destination is an alloca. Its 65-line budget, single
handler allocation/region-pair allowance, and prohibition on copying/reaping
calls remain. This is an explicit target adjustment, not recovery of the former
constant-folded buffer read. The destination marker still conservatively
invalidates read-only objects. `no_alias` is a region relationship contract and
cannot be used as a read-only guarantee. This precision issue remains unresolved.

## Returned Installer

`handler_returned.ptalk` installs a retaining handler inside `install`, queues a
continuation, and returns from `install`. Main then retrieves the continuation
and calls `dispatch`, which allocates a scratch buffer and resumes through the
ordinary function `relay`. The captured computation yields twice. Each transfer
continues the saved computation and eventually returns from `install` again;
it does not return to `dispatch`. The fixture therefore prints the installation
and caller markers three times, and never prints the resumer's final `1091`.

The source behavior test passes in debug and release. In debug the functions
remain ordinary call boundaries, so this covers restoration after the installing
activation returned. The captured buffer remains usable through both resumptions.

Reclamation is incomplete. The temporary allocator shutdown audit reports
`free=1 total=3` in debug: the two `dispatch` scratch regions remain allocated.
Each is created after the installation exited, under the empty root boundary,
whose bucket is null. Its ordinary removal is after `relay`; resumption skips
that removal along with the rest of `dispatch`. The retained restore path has
no registration from which to recover those regions. The release audit passes
because optimization removes these allocations, so release success alone does
not establish correct resumer cleanup.

The fixture is kept unchanged. No implicit handler was added around the resumer,
and no ordinary-call instrumentation, root registry, or reclamation-rule change
was introduced to conceal this gap. Completing the slice requires deciding how
regions belonging to an abandoned ordinary resumer are identified without
reclaiming regions still needed by the destination continuation.

## Remaining integration

Boundary-based region reclamation and retained-continuation experiments are
documented separately in [boundary_reclamation.md](boundary_reclamation.md).
Nonresuming transfers, immediate resumption, ordinary forwarding, and the first
retained source case are integrated. See the validation status above for the
remaining optimization and coverage work.
See that document's source-integration section for the exact limits.

This now exercises two fixed-order channel slots, nested binding stacks, and
restoration of scope-local views after suspension. It does not yet prove
per-call slot rearrangement for different `uses` layouts, resumption after the
root fixture's native activation has returned, or cross-thread resumption. The
root stack top is still known explicitly. The bare pointer passed to the handler
in this probe is not a finalized source-level Coro representation.

The register-sensitive cases and promotion of records into snapshots need
broader stress coverage before this could replace the production coroutine
engine. The current queue fixtures keep their continuation record on the heap;
they do not establish that arbitrary promoted records survive every restore.
The mutable-cell fixtures cover immediate transfers, not later mutations to
arbitrary program objects promoted into saved stack images.

Region placement, continuation capture facts through ordinary callers, and
reclamation on abandoned paths remain compiler-integration work. The shared
fixture creates one region explicitly and removes it after the final continuation
use; it is not a proposed runtime ownership policy or coroutine destructor.

Finally, the first runner used the driver's still-defined but inactive
`opt_pipeline`. That was corrected to the production full-LTO path before the
matrix above was collected. A first full-LTO attempt also omitted the generated
function's disable-tail-calls attribute and crashed after heap-to-stack promotion.
The passing results include that existing attribute; they do not rely on changing
the compiler's pass order or adding a new backend flag.
