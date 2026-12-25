# Delimited Returning-Resumption Probes

> **Historical experiment.** For runnable examples of returning continuations, see [the handler cases](../test_modules/cases/handlers).
> See the [current coroutine guide](README.md).

These native LLVM experiments investigate returning, handler-delimited
continuations. A first compiler slice now uses the native-stack design described
under **Current Candidate**. The earlier experiments remain as comparison records.
The layout sizes in the first compiler slice below describe that revision. See
[Production Borrowing](boundary_reclamation.md#production-borrowing) for the
current binding, boundary, body, and capture storage.

## Compiler Slice

[handler_return.ptalk](../test_modules/cases/handlers/handler_return.ptalk) exercises two captures from one installation.
Each handler resumes the body and then continues after `.call()`. The resulting
order is `3, 11, 5, 13, 10, 6, 17`. `ResumeCall` is now an ordinary returning
expression for typeflow and backward liveness; it no longer lowers through a
return statement. No ordinary function arguments or entry instrumentation were
added. Installation, capture, resumption, and body completion call the effect
runtime in `data_files/coro_runtime.ll`.

The runtime's 120-byte body record stores progress, FP/IP/SP, a snapshot, the
installation bounds, a resident-invocation flag, its region handle, and its
current resumer's environment. Resume inputs use the TLS handoff described below. Recovery
records use the existing coroutine snapshot prefix but add a body pointer; the
ordinary coroutine record and its ABI are unchanged. Installation and resumer
return contexts are separate stack allocations. A back-pointer from body to
binding was unnecessary and prevented allocation elimination by forming a cycle.
The obsolete `current_effect` TLS identity and its saved binding field have also
been removed; they were only saved/restored and no longer selected any behavior.
The binding is now 56 bytes. The installer's previous handler/output frames and
return environment are SSA results of `EffectEnter`, rather than binding fields.
Initial SP/FP are read from the existing saved context. `EffectLeave` restores
the supplied SSA values, and generated typed fences handle program-memory
invalidation after control restoration.

The implicit outermost default handler is a terminal binding when its interface
has no continuation-taking methods. Its context pointer is null: after its method
returns, `EffectAbort` reclaims the body's regions and the enclosing boundary
that covers construction of the handler value, then exits with status 0. The
standard error callback exits with status 1 itself. This preserves the behavior
of reaching the end of `main` without saving a context solely to jump there.
Ordinary completion still runs the usual removals. Explicit `do` scopes and
resumable default handlers retain their return contexts and re-entry fences.

Handler TLS initialization is part of the non-inlined `setup_landing_pad` startup
routine. A terminal scope needs no re-entry invalidation: its normal exit can
only be reached by normal control flow. Consequently an unused default handler's
construction, region boundaries, and save/restore operations can disappear from
optimized `main`, without changing LTO internalization or pruning.

Capture returns its saved progress as an SSA result. It must not share storage
with the PC scratch passed to `capture_ip`: that call's argument-memory write
effect otherwise destroys LLVM's knowledge of the progress value. Runtime-only
state is carried here, never a frontend list of live program variables. The
capture result also carries that invocation's return environment. This is a
literal three-pointer LLVM struct, matching the generated call signature exactly;
a named struct with identical fields is a different LLVM type and blocks inlining
across that interface.

Routing is independent of the innermost active installation. For example, if an
outer handler is invoked inside an inner `do`, returning from that handler must
reach the outer installation or the outer body's waiting resumer. Jumping to the
inner installation instead falsely runs the outer body's completion path. Each
new body starts with its own installation's return context. Resuming it updates
its environment from the incoming transfer state, so a later inner-scope exit
cannot overwrite its completion destination.

A handler's return destination is captured separately. Successive captures and
resumptions can replace the body's current route; the handler itself must still
return through its original captured route. This
avoids maintaining and restoring a separate route stack around `.call()`.

Transfer publishes program writes and recovery records. It clears the outgoing
active-frame TLS identities; the destination explicitly restores them before
program code resumes. These identity slots have a separate alias category from
published memory. The region runtime uses the same metadata tree. A handler
that returns without resuming saves the body for a retained handle. Reusing an
already-resumed handle is outside the supported one-shot usage.
When returning, `llvm.is.constant` tests whether LLVM has proved both the heap
recovery pointer and stack-image pointer null. Such a return needs only its saved
context and can omit the TLS update. Unknown cases publish the full environment
without adding a runtime branch. This is separate from the progress-counter
test used to select the no-copy resumption path.

Non-escaping region-list heads stay on the stack; escaping heads remain in the
continuation region. Leaving an installation with no escaping continuation also
reaps its remaining list. Resumer locals use normal post-call liveness/removal.

The compiler now enables `--no-stack-coloring`, in addition to
`--no-stack-slot-sharing` and `--join-liveintervals=false`. LTO ordering,
internalization, pruning, and the inlining threshold are unchanged. The scalar
codegen check requires no continuation allocation/region pair, snapshot copy,
or additional `eh.unwind.init`; it permits the existing handler-object allocation.
The integrated two-capture example has 207 non-terminator `main` lines. Region
and bump builds pass the scalar, buffer-preservation, and repeated-resume checks
in debug and release. An allocator-list audit also passes after normal completion
and after discarding a suspended body. No full suite or stdlib rebuild was run.

`test_handler_locals` now passes with its original expectation. `test_handler_nested`
also checks interleaved inner/outer resumptions and handler buffers that remain
live across those returns. Both run in debug and release with region and bump
backends, and allocator-list audits pass for both examples. The older
buffer/helper codegen case's quality assertions are unchanged. Its allocation
retention was caused by DSE's default 90-step MemorySSA walk limit: the analysis
stopped before it could eliminate enough dead stores for the allocations to
disappear. The compiler now uses `--dse-memoryssa-walklimit=128` in LTO, with the
user's approval. This changes an analysis budget, not the pass pipeline or memory
semantics. All allocations and region pairs disappear from this example, along
with snapshot copies and broad register spills. Its output is correct and its
131-line region-backend result passes the limit raised from 130 to 131 with the
user's approval. Bump mode produces 132 lines and still fails that limit. The
132-line bump result also reproduces with the 120-byte runtime without the typed
exchange field or its accessors; enlarging the record does not account for it.

### Keeping Bookkeeping Removable

The stack-copy machinery is shared with the older coroutine implementation.
`displace_range` accepts the appropriate recovery entry address; `restore_stack`
and `recover_stack` contain the common snapshot and promoted-record copying.
`effect_restore` and `effect_recover` remain thin native entry points, because
their frame placement and tail transfers are required for safe restoration.
The shared accessors use the `%coroutine_saved` prefix of both active records.

The binding's value, parent, context, and top pointers describe a fixed
installation. They and the entries in handler-frame arrays use the separate
`binding identities` alias category. The handler object's fields remain ordinary
mutable program memory. Saved FP/IP/SP accesses are private runtime accesses;
leaving them untyped makes a dynamically selected return context appear able to
read unrelated objects and prevents their allocations from disappearing.

An installation invalidates active-frame TLS identities on `EffectEnter`'s
nonlocal-return branch; ordinary scope completion needs no such TLS fence.
Other transfers retain their invalidation in `EffectContinue` and the returning
part of `effect_call`. Typed program-memory fences still execute at scope exit,
including the ordinary-return route LLVM sees through the transfer helpers.
Those fences and the following reads currently keep updates to enclosing stack
locals observable in LLVM's control-flow graph.
Conditioning those fences solely on nonlocal return deletes the initial store
of 7 in `handler_assign`, producing 0 at the final print instead of 7.

The pre-abort program-read marker also needs an inaccessible-memory effect,
like `ObserveProgram`. With only `memory(read)`, LTO removes the marker and can
then remove object-field writes needed after the jump. The inaccessible effect
keeps the publication observable without claiming writes to program memory.
The marker receives the handler's data pointer, so publishing its fields does
not require retaining the fat pointer's type and region metadata.
Normal scope completion already executes ordinary region removals.
Supplemental reaping is needed for abandoned bodies; a non-resuming
abort has already reaped its boundary before it jumps back, so its list head is
known empty at the destination.

Boundary access goes through `CurrentRegionBoundary` and `SetRegionBoundary`.
The region backend supplies mutable TLS; the no-region backend supplies an empty
boundary and a no-op setter. Direct stores from the effect runtime would keep
otherwise unnecessary boundary records alive in bump/GC builds.

Deferred region cells are distinct from the objects whose handles they contain.
Scope exits retain repair markers for incoming output cells, cells exposed to
the body, and shared removals. An unrelated locally created cell does not need
to become arbitrarily writable merely because another handler was invoked.
Likewise, the implicit continuation slot stays in the call frame, but needs no
repair when the required handlers cannot capture and it has no nontrivial region
relationship. This does not remove actual return-region slots.

`EffectObjectMemory` omits a marker only when LLVM proves the dynamic type is
exactly a known zero-storage class. Stored type parameters and hidden region
handles count as storage. `llvm.is.constant` prevents this from becoming a
runtime type test: an unknown type, or a stateful subclass, keeps the marker.
Only the type word of a compiler-owned handler-value copy is read as invariant;
the pointed-to handler data, including function-valued fields, stays mutable.

Returning transfers can use an existing return-context record directly.
`llvm.ptrmask` applies an all-ones mask obtained through the existing empty
register barrier. The mask is -1 at runtime, but opaque to LLVM, so the address
must be computed in a register while retaining its pointer provenance. On the
checked Win64 output this is an AND into RCX before longjmp restores RBP; the
remaining IP/SP loads continue to use RCX. Contexts embedded in coroutine state
still use the small copied jump record, allowing the rest of that state to
disappear. This changes neither stack snapshot boundaries nor ordinary function
arguments.

The nominal-return branches remain. Removing them produced stale handler fields
and stale outer locals in the focused controls, despite retaining the capture
points. The implementation does not revive dead-resume pruning or assume that a
continuation will never be called.

### Nonresuming Errors

`handler_error.ptalk` uses the existing `Exception` payload and `Exception.report()`
without changing the legacy exception mechanism or installing default handlers.
Its local `Reporter.raise(error : Exception)` has no continuation parameter.
Invoking it through the explicitly installed `err` channel reports the exception
and abandons the installation body when the method returns. Calling the same
method ordinarily through `reporter.raise(...)` returns normally.

The `checked` helper accepts `i32?`. Its nil branch invokes `err.raise`, so the
remaining path narrows to `i32` and can return the value. `work` keeps a scratch
buffer live across its ordinary call to `checked`; failure can therefore abandon
an ordinary caller frame with pending region removals. The example checks one
successful call, three failures, and an ordinary reporting call. The reports use
the existing message, location, and stacktrace formatting; the test ignores
variable stacktrace addresses while checking the reports and control-flow markers.
The regression passes in debug and release with region, bump, and GC. The nearby
call/FFI tests and the six selected codegen-quality checks also pass unchanged.

This exposed missing conversion in ordinary function argument codegen. Calls
were unwrapping the argument's own representation, passing raw `i32` or zero-sized
`Nil` to a function whose declared `i32?` ABI is `{ptr, i32}`. `FunctionCall`
now casts to the declared parameter type before unwrapping. The existing extern
nil-to-buffer conversion remains a raw null pointer. No callee ABI changed.

The temporary `error_audit.py` diagnostic queries the region free list before
each failing scope and checks that its live-region count is restored afterward.
It also requires zero live regions at program exit. Both debug and release pass;
these counters are diagnostic instrumentation, not a new language or stdlib API.

### Cleanup After Transfer

The local region-list head is initialized before `save_effect_ip`, so that the
initial and nonlocal-return paths both have a defined initialization in LLVM's
control-flow graph. Initializing it only on the initial-return branch allowed
LLVM to feed `undef` into cleanup after a nonlocal return.

Initialization alone does not expose registrations made after the saved point.
`HandleScope` uses its existing region-creation plan to determine whether the
body can create local regions. Before reaping such a nonescaping scope, it emits
`RegionChanged` for the list head. This is the established empty compiler memory
marker, restricted to the region-registration alias category. It emits no native
instruction itself. The bump/GC-linked definition is a no-op. Scopes with no
local creations and scopes whose continuation escapes do not emit it.

The same liveness check that creates a temporary continuation region when no
caller-visible value retains it now also schedules its removal after the scope.
That region is created before entry and therefore is outside the scope's own
cleanup list; reaping the list alone does not remove it.

Scope merging also invalidates cached handles and cells for regions removed on
every branch. Previously, both branches could free a region while the parent
scope retained its old SSA handle, allowing a later scope to remove it again.

The temporary `cleanup_probe.py` control returns an allocated buffer from a
handler without resuming, bypassing the caller's ordinary post-call removal.
A native observer keeps the allocation observable to the optimizer. Region-list
audits at program exit pass in debug and release, checking both this abandoned
return allocation and the separate continuation region.

### Loop Control

`break` and `continue` can cross nonresuming handler installations. Such a `do`
body preserves the enclosing loop target. Its exits carry the existing leave
cleanup, with private-region reaping enabled because the rest of the body is
skipped. Nested exits clean up from the innermost installation outward, after
the loop has written back changed variables. Handler bindings are restored to
their enclosing views in the exit's type and value snapshots as well as in TLS.

An installation whose handler type has continuation-taking methods still hides
enclosing loop targets. A loop wholly inside it establishes its usual target,
so local loop jumps remain supported even after resumption. Crossing a resumable
delimiter, returning out of an installation, and jumping across a function
boundary remain unsupported.

`handler_loop.ptalk` checks nested `for`/`while` loops, jumps before and after an
immediate resumption, and a nonresuming handler abandoning a loop with a live
buffer. An outer loop repeats the error case and checks that its own jump target
is unaffected by entering and leaving the installation. Handler methods print
after `.call()` to check that the resumer still returns in the expected order.
The same fixture covers exits through nested nonresuming installations, restored
bindings, skipped buffer cleanup, and values kept alive after a jump. The negative
checks cover resumable boundaries, union-typed handlers, and function boundaries.
No effect-runtime or optimization-setting changes are needed.

### Local Assignments

Outer-local assignment uses snapshot-local bindings, not shared mutable cells.
The original execution of a `do` body writes through to its enclosing execution,
including before a nonresuming handler aborts it. Once resumed, the body changes
its own version of those bindings. For example, a body suspended with `value = 0`
still sees zero after outer code assigns 42; assigning one in the resumed body
leaves the resumer's 42 intact. Object-reference rebinding follows the same rule,
while mutations of the referenced object remain shared.

`HandleScope` makes ordinary stack-backed copies of the outer locals assigned
by its body. Assignment writes back through enclosing installations only while
`EffectInitial` reports their original execution. That predicate reads the
existing body progress, without new runtime fields. Its branches fold when
LLVM knows the progress. Existing program-memory fences reload write-back after
an abort. Normal branch type joins include assignments preceding an abort;
resumed bindings keep their own types even if the resumer later rebinds a name
to a different type. No locals move to the heap or region storage, and no
ordinary calls or function signatures acquire coroutine machinery.

`handler_assign.ptalk` covers normal completion, abort, immediate and delayed
resumption, nested installations, repeated capture, object-reference rebinding,
type changes, and resumption after the installing function has returned. The
small immediate-resumption codegen check preserves allocation, snapshot-copy,
and broad-spill elimination.

### Typed Resume Inputs

`Coro[T]` accepts one resume argument of type `T`; bare `Coro` still accepts only
`.call()`. A handler invocation derives its expression type from that trailing
parameter, independently of the method's ordinary return type. For example,
`ask(continuation : Coro[i32]) -> Bool` produces an `i32` when invoked as a
handler: the value supplied to `continuation.call(value)`. Its Boolean return
is still an ordinary method return and is not the invocation's expression value.
The existing preference for an implicit trailing continuation over an overload
without one is preserved. Ambiguous continuation input types are rejected.

A handle identifies the suspension at which it was captured and may be resumed
only once. Calling it again is currently user error; no diagnostic or defined
failure behavior is promised. Successive captures may reuse the body's native
context and snapshot storage because the previous handle has already been used.
They do not acquire permission to resume each other's suspension.

The input uses the existing `{ptr, i192}` boxed-value layout; the inline payload
threshold remains 16 bytes. It lives in `@effect_input`, a single
`thread_local(localexec)` handoff slot, rather than in the body record. The
public `Coro` value remains fat-pointer shaped, and ordinary method/function
arguments are unchanged. No list of live source variables is introduced.

`EffectSend(body, value)` publishes the input and calls `EffectResume`. After
the control transfer, `EffectContinue` restores the control environment, then
`EffectInput()` consumes the input before any resumed source code runs. The
received value is thereafter an ordinary local. A later invocation can reuse the
TLS slot while earlier values survive in registers, spills, and stack snapshots.
There are no source-language calls between publication and consumption: the
intervening operations perform capture, allocation, copying, and transfer in the
runtime. This relies on the existing same-thread execution model, not on a new
cross-thread or asynchronous-signal guarantee.

TLS is outside the restored native-stack range, so restoring an older snapshot
cannot overwrite the newly supplied value. Neither a separate exchange allocation
nor extra snapshot-preservation code is needed. `EffectInput` clears the slot
after loading it, and `EffectSend` clears it on return as well. The current runtime
can return without consuming the value on its finished-body path; that behavior
does not make repeated calls through a handle valid. These clears avoid leaving
stale boxed values in the handoff slot. The experimental typed-input
helpers now have the signatures `EffectSend(body, value)` and `EffectInput()`;
bitcode using the earlier `EffectSupply` interface must be rebuilt.

The input-specific write marker remains at consumption. Outgoing transfer
publication observes the corresponding store. This represents the nonlocal
memory change; no mutable input is marked invariant. It still prevents constant
propagation of the supplied scalar. In particular, the nominal LLVM path through
the returning sender can clear the slot before reaching the input expression,
whereas native resumption reaches that expression before the sender returns.
Removing the marker would permit a stale or cleared value to be forwarded.

The release/region immediate example falls from 177 to 135 non-terminator `main`
lines. It has no heap allocations, region creation/removal pairs, snapshot copies,
broad register spills, or per-continuation exchange initialization. Two 32-byte
TLS clears remain. The codegen check enforces the attained allocation/copy
properties and a 140-line ceiling. Constant-folding `42 + 1` to `43` remains
unfinished and is not claimed by that check.

`handler_input.ptalk` checks the distinction between the method return and resume
input, as well as an ordinary call to the no-continuation overload. The retained
test supplies two integers on separate resumptions, keeps the first across the
second suspension, and then resumes a Boolean invocation in the same installation.
It also nests further integer resumptions while waiting handlers retain their own
dynamic arguments. Each captured handle is called once.
Both tests pass in debug/release with region and bump. Negative cases cover
missing inputs, mismatched types, and ambiguous trailing continuation types.

Capture still requires a concrete input type. Generic handler methods may forward
their boxed `T`, as described below. Concrete heap-boxed value inputs and object
inputs are covered below.

### Heap-Boxed Inputs

`handler_box.ptalk` passes a `Tuple[i64, i64, i32]`, whose layout occupies 24 bytes
and exceeds the unchanged 16-byte inline payload threshold. It exercises immediate
resumption and two retained resumptions, keeping the first tuple across later
suspensions. Its output is `10, 150, 30, 17` in debug and release with region,
bump, and GC backends.

The resume call already supplied the continuation's region to the boxing cast.
`LowerCast` dropped that operand while constructing `mid.box`, and the active
PDL boxing rule then constructed `mid.malloc` without a region. `BoxOp` now
carries the optional region, and the PDL rule forwards it to `mid.malloc`.
The small-box rule accepts the same operand but needs no heap allocation. The
disabled Python boxing implementation is kept consistent; it is not enabled
or substituted for PDL lowering. Boxing paths without a supplied region retain
their previous behavior. There are no new region equalities or ownership rules.

The emitted region build has three 24-byte `Allocate` calls using handles
retrieved from the corresponding `Coro` values. Debug and release free-list audits
confirm that all created regions have been returned at the end of the example.

The bundled Windows collector does not trace an object held only by the TLS
handoff slot. A native reachability control allocates an object on a worker,
stores its sole remaining reference in the main thread's TLS, terminates the
worker, and forces collection. The object is finalized despite the TLS reference.
`GC_is_visible` was not sufficient to diagnose this: it also accepted an ordinary
unregistered `malloc` address. Keeping the payload pointer in an ordinary live
frame makes the reachability control retain the object, and clearing that
reference allows it to be finalized.

`EffectSend` therefore keeps the payload's first word live until `EffectResume`
returns. For an out-of-line value box, that word is the allocation pointer.
The allocator-selected `KeepAlive` hook is an empty, inlineable function for
region/bump, and calls the collector's native `GC_noop1` for GC. This gives GC
an ordinary register/stack reference across runtime allocations and collection,
including while the sender's frame is saved. It does not depend on TLS scanning,
persistent root registrations, or thread-exit cleanup. GC pays one native
keep-alive call per typed send; region/bump erase the hook. `llvm.fake.use` was
tested but did not preserve this root in the installed backend's machine code,
so it is not used for correctness.

In addition to the normal tuple tests, a diagnostic runtime forced `GC_gcollect`
between input publication and resumption. The tuple example passed in both debug
and release. The earlier scalar codegen checks remain applicable: region/bump
retain no keep-alive call, and the immediate region example remains at 135 main
lines.

### Object Inputs

`Coro[T]`, for a concrete object type `T`, exposes `continuation$input` and the
pointed-to regions declared by `T`. For example, `Coro[String]` has a string region
and its buffer region; they are not automatically equated. Calling
`continuation.call(object)` equates that input with `object`. The receiving handler
invocation expression denotes the same input. These facts participate in ordinary
callable contract checks, including `no_alias`; they are not exempt callback facts.

For example, a handler which supplies `@item` advertises
`~> { continuation$input == @item }`. A handler that constructs a fresh `Item`
and supplies it may be `no_alias`: the allocation goes into the already provided
input region and does not equate independent caller-visible regions. If resumed
code stores the input in another object, its enclosing callable must advertise
that relationship as usual. Retaining the continuation is not the only way for
an input to stay live.

Delayed sends through an initially nil `Coro[T]?` field remain incomplete. Such
a field exposes input regions in its type, but its nil value has no input-region
array from which capture can retrieve the handles. The diagnostic example
`temp_coroutine_design/handler_delayed.ptalk` reaches this missing-handle error.
The field's input-region metadata needs to exist before its first continuation is
assigned; bypassing the field or equating the input with the continuation would
not implement the declared regions faithfully.

The generated continuation carries an array of input-region handles. The array
is allocated in the continuation's region; its pointer occupies the previously
unused 64-bit data word in the existing 32-byte `Coro` representation. This is
region metadata, not an additional value exchange buffer. Scalar inputs carry
no array. Region retrieval uses the static input layout to select an array slot,
including when the handler allocates a new object to send. The input object itself
still travels through the TLS handoff, with its existing fat-pointer metadata.
Ordinary function and method arguments have not changed.

Captures sharing body storage use the existing region-coallocation relation
instead of object-path equality. Their storage can therefore be freed together
without equating distinct suspensions' input fields. The ordinary return from
the handler method also has a separate analysis name from the invocation's input
value; its return contract must not be applied to the value sent with `.call()`.

`handler_object.ptalk` supplies an existing `Item`, a `String` with its buffer, and
a newly allocated `Item`. The resumed body suspends again with all three live,
then reads them. It also stores the first item in a `Box` and reads it after the
continuation finishes. A negative contract case rejects sending an independent
object under `no_alias` without the necessary input relationship.
The example passes in debug and release with region, bump, and GC, including
forced GC between publication and consumption. Region free-list audits return
every created region in both modes. The existing scalar-input, returning-handler,
coroutine, helloworld, and optimization codegen checks also pass in region mode;
their limits and forbidden-call assertions have not been weakened.

The handoff maps every region exposed by the input type to the receiving
expression, using the same mapping as reference assignment. Mapping only the
root missed relationships involving the received object's fields. In particular,
the existing conservative `IO.print(String)` contract equates the root and buffer
regions. The object example now advertises that equality in its `work` contract;
the standard-library contract has not been changed.

### Generic Handlers

`Provider[T].get(continuation : Coro[T])` can pass its stored `T` to `.call()`.
The method is compiled with the existing boxed `{ptr, i192}` representation;
forwarding that value to `EffectSend` needs no reboxing or new runtime format.
The capture site still knows the concrete input type and constructs its region
metadata from that type. Capturing with unresolved `T`, or retrieving an input
region through an unresolved input layout, remains explicitly unsupported.

Handler selection first applies the receiver class's inherited bindings and
specializes candidate continuation types from the receiver and explicit
arguments. It then runs the normal applicability checks. Previously it tested
the unresolved `Coro[T]` against a concrete receiver, prematurely rejecting the
continuation overload. Ordinary function and method signatures are unchanged.

`handler_generic.ptalk` exercises class-level `T`, method-level `U`, forwarding
through an ordinary generic method, an integer, a string, and a 24-byte tuple.
A `no_alias` function reads the string's length through the generic handler,
checking that the handoff does not itself require root/buffer coalescing. Negative
cases check a receiver/type mismatch and unrelated type parameters.

The explicit-argument example also exposed temporary-definition bookkeeping:
the deferred call wrapper must forward the resolved call's temporary names,
assignment kills them when calculating liveness before the expression, and
creation planning cannot use a newly defined temporary as an existing handle
source. Otherwise the compiler assumes that a new continuation already provides
its own input-region handle and omits the required creation. This does not change
the flow-insensitive aliasing rules.

The inherited `Fixed extends Provider[i32]` control exposed a field-accessor ABI
mismatch. Parent methods expected boxed `{ptr, i192}` getters and setters, while
the subclass replaced their slots with accessors exchanging raw `i32`. Both
signatures are now generated: the child's own field slot uses the native pair,
and the parent-view slot uses a boxed pair. The complete generic-handler example
passes debug and release with region, bump, and GC, including the inherited case.

`Field` still describes the single stored field and its native accessors.
`FieldView` is a vtable-only adapter for an ancestor's accessor signature. It
uses the existing casts to convert the native getter's result and the boxed
setter's argument. Views are shared by matching accessor ABI, so an intermediate
generic superclass does not create another equivalent pair. No stored field is
duplicated, and the existing child/ancestor vtable slots retain their positions.
Child-defined field reads and writes continue to select their native slot.

`test_field_views` checks inherited construction, child-defined reads/writes,
parent-typed reads/writes, multilevel inheritance, shifted storage offsets, and
a reference-valued field in debug and release with all three backends. The
existing six selected codegen-quality checks retain their limits and pass.
The standalone control in
`temp_coroutine_design/generic_inheritance.ptalk` imports its generic parent from
`field_base.ptalk`, exercising separate-module linkage. Previously cached affected
subclasses must be recompiled to acquire the corrected parent-view entries;
the parent accessor ABI itself is unchanged.

### Input Optimization Probes

The optimization experiments rejected several more complicated alternatives.
A candidate based only on the handler's normal return path misses values supplied
on paths that never return. `llvm.is.constant` also returns true for `undef` and
`poison` in the installed LLVM, so neither is a safe marker for an unknown input.
Private-global hints worked in small standalone examples but retained bookkeeping
and encountered linkage/pruning problems in the full compiler; none were adopted.
Splitting the exchange into a separate same-region allocation reduced main to
138 lines but left a heap allocation, regressing the existing promotion check.
Exact memory operands and an initialization-range annotation on the original
reload fence left its 177-line result unchanged. A separate `callbr` address
probe did permit inlining a function whose block address passed through an empty
assembly identity. It did not establish a usable resumption entry: optimization
merged the addressed block into an exit with a PHI, whose incoming-value setup
a native jump would bypass. That result was not used in the runtime.
The retained change uses only the TLS handoff; it adds no optimizer passes,
flags, cloned functions, or hints.

There are several experimental representations. The original shared-frame shortcut
fails on overlapping dynamic invocations. The `--states` alternative gives
waiting handlers explicit return records and typed live values. It runs the
dynamic inlined case without native stack snapshots, but has remaining storage
and integration costs. Explicit live-value tracking has since been rejected for
compiler integration; that variant remains only as a historical POC. A separate
runtime-only frame experiment is described below. The newer native-stack image
experiment keeps the working frame at its original address and saves waiting
handlers below it. It passes the dynamic shared-frame case but retains copying
and exposes an installation-register gap in an outlined control. None establishes
arbitrary returning handlers. The probes deliberately retain the counterexamples.

The retained version is described under **Current Candidate**. It now removes
the body allocation and region pair in the scalar ideal cases and passes the
corrected cross-task control. Earlier sections document the comparison variants.

## Running

From the repository root:

```text
python -m tools.probe_delimited single
python -m tools.probe_delimited loop
python -m tools.probe_delimited dynamic
python -m tools.probe_delimited dynamic --copy
python -m tools.probe_delimited dynamic --states --count 10000 --audit
python -m tools.probe_delimited dynamic_values --states --count 64
python -m tools.probe_delimited dynamic_pointer --states --count 64
python -m tools.probe_delimited dynamic_mixed --states --count 64 --audit
python -m tools.probe_delimited dynamic_wrap --states
python -m tools.probe_delimited shared_heap --copy
python -m tools.probe_delimited shared_input --copy
python -m tools.probe_delimited shared_tree --copy --audit
python -m tools.probe_delimited all --copy
```

The default tests the original shared-frame shortcut. `--states` selects
`return_states.ll`. `--copy` disables either shortcut to provide a copying
control. `--count` changes a weak global read at runtime; it does not turn the
dynamic loop into a compile-time constant. None changes production policy.
`all` runs debug/release and region/bump serially; `--audit` selects region
only. Failed configurations are recorded and the command exits nonzero.
In particular, `all` is expected to report the known counterexamples below.

The existing `temp_coroutine_design` directory receives inputs, linked and
optimized IR, bitcode, objects, executables, and JSON reports. Each executable
has a bounded run. No stdlib compilation is involved.

The runner uses the production LTO options, threshold 1000, extract-main/
link-only-needed pruning, existing alloca hoisting, WinEH, and
join-liveintervals=false. It does not enable LTO internalization. Private
fixture definitions become linkable after optimization, solely for pruning.

## Representation

The persistent task is 88 bytes on the tested Windows x86-64 target: a done
byte, saved FP/IP/SP, snapshot descriptor, upper bound, resident-handler flag
address, region handle, and local handler-binding prefix.

The earlier typed-coroutine function pointer, trampoline, and unused header
fields are gone. Initial installation receives the body directly. A later
resumption uses the saved execution point. The generated do-body is inlineable
as a lexical block; ordinary handlers and helpers retain ordinary signatures.
The outlined fixtures explicitly preserve ordinary call boundaries.

Completion is emitted at the end of the do-body. It does not return into the
retired installing activation in order to discover where completion should go.

The current return destination is a three-pointer TLS context. Each invocation
saves and restores the previous context and handler view. When a resumption
needs displacement, it creates a separate region and a 144-byte recovery record
using the existing native recovery layout. That region also holds the resumer
backup and is removed when the invocation returns. A parked body's snapshot
belongs to the persistent task region. No recovery record is allocated for the
shared-frame fast path.

Publication of the return context and recovery-record pointer occurs before
the transfer. A private read marker keeps these stores observable even when
the copying path ends in a jump. A matching write marker at the resumed point
requires reading the new return context. Application-memory invalidation is
separate. A read-only marker without an inaccessible-memory effect disappeared
under optimization, so it was insufficient to publish this control state.

Jumps reuse the existing helper that loads FP/IP/SP into a small jump buffer.
Passing an entire task through the opaque jump-buffer identity obscured its
unused fields. The existing register-stable identity remains necessary because
the native jump restores RBP before finishing its context loads.

## Physical Boundary

There is no longer a root bound obtained in main. Installation records the end
of the native frame containing the installation, using the return-address slot
plus one pointer. A parked body is copied from its captured SP to this bound.

Using the raw SP at installation was insufficient: inlining and alloca hoisting
put do-block locals in the installing frame, above that SP. A zero-length
range then omitted live state. Residency is now represented independently of
snapshot size.

Before activating a stored body, the displaced resumer range extends from its
current SP minus the recovery return slot to the installation-frame bound.
Recovery restores this backup before returning to the resumer. The existing
fresh-frame recovery and stack-commit helpers are reused.

The frame boundary excludes older frames when the installer is out of line.
When the do-block is inlined into main, its containing frame is main. Therefore
a native frame bound alone does not distinguish do-private storage from shared
outer storage that LLVM places in the same frame.

## Shared Inputs

`shared` puts an outer array in main and installs the handler through an
out-of-line function. While the continuation is queued, main updates the array
from 1 to 40, then to 50. The body must observe those updates and write 41 and 51
back. The resumer must observe the body's writes. This passes.

`shared_inline` removes the separate installing frame. Full copying restores
the old outer array along with the captured body. The first resumed check sees
1 instead of 40 and reports failure 7, in both modes.

`shared_heap` starts that array through the actual region allocation APIs.
Debug passes. Release promotes the eight-byte allocation to an alloca and
reports the same failure. Thus the issue also arises from heap-to-stack
promotion, not just from an explicitly stack-allocated fixture.

`shared_input` publishes an opaque alias of the shared input at installation,
using the existing empty pointer-identity idiom from the jump code:

```llvm
%input = call ptr asm "", "=r,0"(ptr %values) memory(none)
```

The result is the same pointer at runtime. LLVM cannot follow the original
allocation through this opaque use to promote it into the copied frame.
There is no new machine-instruction sequence, runtime traversal, or ordinary
call instrumentation. The input must not be annotated nocapture: its alias
is published for subsequent use.

This variant passes in both modes/backends. It also allocates a private
eight-byte object inside the do-block, keeps it live across both captures,
and reads it after resumption. Release promotes that private allocation to
the stack and eliminates its region operations, while keeping the shared
outer input on the heap.

`shared_tree` publishes only an opaque outer object containing a pointer to
the shared array. Both outer object and array remain on the heap; the private
do-block allocation still promotes. This tests transitive escape through a
two-level object graph without visiting its pointed-to objects at runtime.

This is a representation probe, not an implemented frontend rule. Identifying
the shared boundary inputs, accounting for outputs and handler environments,
and assessing lost pointer-based optimizations remain integration work.
A stock sideeffect intrinsic with an experimental operand bundle did not stop
the problematic promotion; that variation was discarded.

## Returning Re-entry

An immediately resuming handler can execute code after its continuation call.
A later handler invocation can consequently occur while the earlier handler
is still waiting to return. This differs from the former one-way transfer.

The four-iteration `loop` fixture is unrolled by LLVM and passes with all
allocations and copy paths eliminated. Its captures occupy distinct generated
sites after unrolling.

`dynamic` obtains the same count through a weak-global reader so LLVM must
retain a loop. Its handler also uses its original argument after resumption.
The shared-frame shortcut times out in release, whereas the full-copy control
returns the expected result, 66 with five returns.

Equal SP does not distinguish these overlapping logical invocations. Re-entry
can reuse the return-capture storage and native spill slots of an earlier
invocation that has not returned. The current shortcut therefore lacks a
sufficient eligibility condition for general returning resumptions.

No frontend call-count analysis, cloned ordinary functions, new ordinary
function arguments, or general call instrumentation was added to conceal this
failure.

### Explicit Return Records (Rejected For Integration)

The new `--states` path models the waiting handler's state explicitly. Consider
this schematic handler:

```text
handle(argument, continuation):
    extra = argument * 7 + 3
    continuation.call()
    total += argument + extra
```

If resuming the body invokes this handler again, both invocations must retain
their own `argument` and `extra`. With a runtime loop there can be an arbitrary
number of pending invocations, even when everything occupies one native frame.
The native frame's one set of spill slots cannot represent that logical stack.

The probe lowers the coroutine call to a private primitive taking a pointer to
a typed packet of values live after the call. On the shared-frame path it copies
the packet into a region-allocated return record, captures the return FP/IP/SP,
and resumes the body. After nonlocal return it reloads the current record from
TLS and returns the packet pointer. The handler reloads its variables from that
packet. No pre-capture SSA value supplies the record pointer on this return edge.

This is explicit value preservation, not native-frame copying. It does require
lowering the live values at coroutine-call sites; a runtime-only change cannot
make the existing native spill slots hold multiple overlapping invocations.
The native probe supplies these packets by hand. Tracking the variables to
construct those packets has been rejected, so this is not a proposed frontend
transformation.

On the tested target, the record has a 120-byte fixed header followed by its
typed payload. The examples allocate 124 bytes for one i32, 128 bytes for two
i32s, or 136 bytes for an i32 and pointer. The header contains the active handler
state, previous return-record pointer, saved recovery/environment state, new
return context, and capture flag. Its 48-byte handler prefix already contains
the handler invocation's return destination, avoiding a second saved copy of
that destination. Records belong to the task region and are reclaimed when that
region is removed; they are not individually freed when popped.

The dispatch initially places its header on the stack. Only a resumption that
needs to preserve a waiting handler promotes that header into a return record.
On return, the active-header TLS pointer refers to this preserved prefix rather
than to the reused dispatch stack slot. A separate TLS flag tells invocation
exit whether the body was resumed or must be parked. Restoring that flag in the
inline return path lets LLVM remove the dormant parking path in direct cases.

The existing private read/write memory markers publish return state before
transfer and invalidate its cached values after return. Program-memory markers
remain separate. There are no new machine instructions in these markers, no
`returns_twice`, no additional broad register spill, and no change to the
ordinary handler signature.

### Eligibility And Ordinary Calls

The probe additionally models an entry claim in a method containing a
coroutine call. Dispatch publishes the selected method and pending invocation;
entry consumes it only when the method matches. The call primitive receives the
result along with the live-value packet. It also checks the task and SP.

This claim is necessary for this particular representation: a method reached
through an ordinary wrapper does not have the wrapper's live locals in its
packet. Its call uses the existing copying fallback instead. `dynamic_wrap`
keeps a calculated local in such a wrapper across its ordinary helper call and
verifies it afterwards. It passes, but retains copying even if the wrapper is
subsequently inlined. Ordinary call sites receive no extra arguments or hooks.

The entry claim is nevertheless additional lowering outside the coroutine-call
expression itself. It is confined to this experiment and must be assessed
against the desired locality before any compiler integration. The experiment
does not establish a general no-copy optimization across ordinary callers with
their own live values.

### Coverage And Remaining Optimization

`dynamic` retains a runtime loop and passes with counts 0, 1, 9, 64, and 10000.
The release main contains the handler and helper bodies directly, with no
stack snapshot, restoration, parking, or fallback calls. A 48-byte memcpy remains
for the typed header; scalar live values become ordinary loads and stores.
`return_finish` remains an outlined runtime helper restoring TLS state, without
stack-copy operations.

`dynamic_values` preserves two distinct scalar values. `dynamic_pointer`
preserves a pointer to a different allocated object for each waiting invocation
and reads it after return. Both pass functionally in debug/release and both
allocators. Release/region removes their stack-copy paths too. Release/bump
retains a fallback branch in the pointer case: the allocator call prevents
forwarding the saved-SP store. The strict optimization assertion reports this
failure even though execution produces the correct output.

An attempted alias-scope annotation did not resolve that last branch: inlining
cloned the scopes independently. It was removed rather than leaving ineffective
metadata. A separate problem with the two-value packet was resolved by placing
its fixed-size alloca at function entry. Placing it after the entry-claim branches
made LLVM classify it as a dynamic alloca and refuse ordinary inlining.

`dynamic_mixed` resumes immediately for odd arguments and queues for even ones.
Its draining caller resumes the queued work later. This exercises return records
interleaved with snapshots, rather than separate immediate-only and queued-only
programs. The 64-iteration case produces `5760 65 0` in all four configurations.

The original constant-loop allocation elimination is not recovered by this
alternative. Records remain allocated, and the fixed loop is no longer unrolled
into the old allocation-free result. The default variant and its existing
quality assertions remain available for comparison. An experimental capture
ordinal plus `llvm.is.constant` did not recover this optimization and was removed.

### Earlier Models

`coroutine_loop.ll` exercises a dynamically counted alternating `.call()` /
`.yield()` loop against the production coroutine runtime, without the delimited
runtime substitutions. It produces `110 0` in debug/release and region/bump.
`python -m tools.probe_effects dynamic` similarly tests the previous one-way
effect model with a nonconstant trip count and produces `29 0 0 0`.

These tests address the specific failure mechanism: an ordinary alternating
coroutine call returns at yield before another call is started, and one-way
effect resumption abandons the handler. Neither accumulates handlers waiting
for returning continuation calls at the same inlined native site. This is not
a claim that all other coroutine usage patterns are proven safe.

## Runtime-Only Frame Experiment

`fresh_frames.ll` and `tools/probe_frames.py` explore distinct native storage for
overlapping handler invocations, without describing or rewriting their locals.
This is experimental and has a demonstrated Windows stack-walking failure.
It has not been adopted as the runtime's stack policy.

```text
python -m tools.probe_frames dynamic_values --count 64
python -m tools.probe_frames dynamic_wrap --count 64 --backend bump
python -m tools.probe_frames locals --count 64
python -m tools.probe_frames local_heap --debug --count 64
```

Before dispatch, the runtime records the suspended body's FP/IP/SP as before.
It allocates a separate area for the native frame in which the handler will run.
The area has the extent of the current compiled frame, plus 64 KiB of downward
call headroom. SP is aligned to 16 bytes; FP preserves its offset relative to SP.
The runtime enters the handler-dispatch point using this new FP/SP pair.

The dispatch point reloads only its runtime control data and the explicit effect
arguments. In this fixture that is an i32 argument and a continuation pointer.
It then calls the ordinary handler normally. The handler's computed locals,
spill slots, and local objects are created by ordinary generated code in its
distinct frame. When it resumes the body, that frame remains in place. Re-entry
creates another frame instead of reusing its storage. No list of live variables
or generated packet of those variables is involved.

The initial experiment crashed because LLVM shared `localaddress` and
`stacksave` values across the synthetic frame change. The coroutine operations
in this variant instead query the current RSP/RBP through the installed LLVM's
`llvm.read_register` intrinsic. This is explicitly x86-64-specific. It introduces
no new machine-assembly sequence, but it also means this experiment cannot be
presented as a backend-independent representation.

Allocation setup is outlined in `fresh_prepare`. Publishing the resident flag
at handler entry, with an inbounds address of its control-record field, lets
LLVM remove the copying fallback and inline the ordinary handler and helper
under the unchanged threshold of 1000. An earlier forced-inline diagnostic
established that inlining itself worked; the retained runner does not force
ordinary helpers inline.

Sixteen 64-iteration configurations passed: `dynamic_values`, `dynamic_wrap`,
`locals`, and `local_heap`, each in debug/release and region/bump. Release mains
for the first three have no outlined handler/helper calls or stack-copy paths.
`local_heap` also inlines in release/region; its bump variant retains a helper
call. All of these are functional results, not a general memory-safety proof.

`locals` passes a local array to opaque native callees, including an 8 KiB
stack-clobbering callee after resumption. Interposable fixture definitions keep
the native pointer access from becoming scalar arguments through argument
promotion. `local_heap` starts the array through `Allocate` instead. The tests
therefore include address-taking and ordinary calls, not just arithmetic locals.

The representation still allocates a native frame area and a 24-byte dispatch
record per handler invocation, in addition to the persistent task. They remain
in the task region until its removal. The allocations have not been eliminated,
and the 64 KiB headroom is only a bounded probe workspace. It does not establish
a safe policy for arbitrary native call depth, stack probing, or overflow.

Windows stack-walking controls expose a concrete blocker. With the same native
trace helper called in the handler, `RtlCaptureStackBackTrace` returns zero
frames here and five in the normal-stack copying control.
`GetCurrentThreadStackLimits` also confirms that the current SP is outside the
reported thread stack in the fresh-frame case and inside it in the control.
The corresponding native artifacts are `fresh_stack_walk`, `normal_stack_walk`,
and the later `*_n64_bounds` probes in `temp_coroutine_design`.

Changing Windows stack registration or exception/unwind behavior would be an
additional architectural decision. The experiment does not change the TEB,
install a new unwinder, or claim that adjusting bounds alone would fix the
synthetic frame's missing native prologue history. Queued bodies, arbitrary
frame shapes, and general exception behavior are not established by this
resident-body experiment.

Before this experiment, a runtime capture-serial guard was tested around the
existing snapshot path. It required no variable information and passed the
functional controls, but retained snapshots even in the single-handler case.
The failed guard implementation was removed; generated `checkpoint_*` artifacts
remain as evidence of that result.

## Native-Stack Images

`stack_returns.ll`, `stack_cases.ll`, and `tools/probe_stack.py` investigate saving
the waiting handler's native frame on the native stack. They neither move FP nor
describe the handler's live variables. The production compiler/runtime are unchanged.

```text
python -m tools.probe_stack dynamic_values --count 64 --audit
python -m tools.probe_stack dynamic_values --count 64 --backend bump --audit
python -m tools.probe_stack dynamic_values --count 64 --overlap --audit
python -m tools.probe_stack locals --count 32 --inline-control --audit
python -m tools.probe_stack params --count 32 --inline-control --audit
python -m tools.probe_stack dynamic_mixed --count 32 --inline-control --audit
python -m tools.probe_stack dynamic_values --count 64 --debug --audit
python -m tools.probe_stack queued_outlined --audit
```

The last command currently reproduces the installation-register failure below.
`--inline-control` is diagnostic: it forces ordinary helper/handler inlining to
exercise a shared native frame. The principal `dynamic_values`, `dynamic_pointer`,
and `dynamic_wrap` release results do not use that option. Debug normally leaves
an ordinary helper outlined and takes the existing heap fallback instead.

### Which Frame Is Copied

Installation saves its native SP and FP in two additional task fields. The task
is therefore 104 bytes. Its upper bound is the return-address slot plus 40 bytes:
the return address and Win64's 32-byte incoming register-home area.

The stack path requires a resident body whose saved FP, the current FP, and the
installation FP agree. This deliberately restricts it to one working native frame.
When installation is out of line, that frame belongs to the installer, not main.
The exercised frames have fixed-size locals. A live dynamic alloca below the
recorded installation SP is not covered merely by this FP-equality check.

Suppose a handler has calculated locals, calls its continuation, and waits for
that call to return. Resumption can invoke the same inlined handler again. Before
reusing its native spill/local storage, `stack_call` copies the working frame
into a new area below the current SP. FP continues to address the original frame.
The body runs there, while SP stays below the saved images. Thus its ordinary
calls cannot overwrite earlier handlers' saved locals.

The default layout is:

```text
higher addresses
  original working frame, at unchanged FP
  earlier saved images and records, if any
  current record: parent, task, image, caller context, return-hook context
  current frame image
  frame-sized outgoing-call work area
  current SP
  return-hook slot and ordinary downward-growing native calls
lower addresses
```

`stack_space` calculates the required bytes and uses the existing `commit_stack`
helper to let LLVM probe the native stack. The caller then lowers SP using
`llvm.stackrestore` before writing the image. This uses the installed target's
stack-restore lowering; it is not a claim of arbitrary-target support.

For a frame rounded to F bytes and a 56-byte record rounded to 64, the SP drop
is `2*F + 64`. Another 16 bytes below the resulting SP are probed for the return
hook/alignment. This is not fixed speculative call-depth headroom: subsequent
native calls grow downward normally. The extra frame-sized work area bounds the
working frame's outgoing arguments without finding a parent frame through unwind
metadata. The copied bytes include ordinary locals and backend spill slots.

`stack_space` has a noalias result because it returns fresh storage below the
live stack, disjoint from the working frame and older reservations. It is not
given fake malloc/free attributes. `stack_save` is inlineable; reservation and
page probing are outlined. Removing call-site `memory(none)` from `stacksave`
allows observing the changed SP. No register-read intrinsics are needed here:
`localaddress` still denotes the unchanged native FP.

### Restoring A Waiting Handler

The record contains a return hook, so completion or a later handler return first
enters `stack_return`. It restores the image to the original working frame, then
loads the original caller context from the now-restored storage. Reading that
context before restoration was wrong when it lived inside the working frame.
The latest task bytes are patched into the image first if LLVM promoted the task
allocation into that frame; this reuses the existing runtime-record handling.

The restoration helper finishes with a musttail call to a small `stack_jump`
leaf. The tail call runs the restoration helper's own native epilogue before the
final jump. Inspection of the generated assembly confirms that it pops its saved
nonvolatile registers, then the leaf uses volatile scratch registers and restores
FP/SP/IP. The leaf has no intervening function call. Its nominal return is retained
using the existing weak always-one global. This avoids adding a broad
`eh.unwind.init` to the shared-frame return path.

The invocation's "handler resumed" flag is set after the continuation call returns.
That lets ordinary inlining establish that a returning, immediately resuming
handler need not park the body again. The previous mark-before-transfer version
left that parking branch behind. TLS holds pointers to invocation-specific return
contexts and a packed execution environment; it does not hold user locals.

Heap fallback return contexts must reside in their existing recovery record.
Leaving them in a native alloca caused the mixed immediate/queued case to lose
its return destination when the parked body's snapshot overwrote that alloca.
No additional recovery-record field was needed for this correction.

### Compact Work Area

`--overlap` reserves only the 32-byte Win64 home area before the image, instead of
a whole second frame. Additional outgoing arguments can then overwrite the image's
dead outgoing-call prefix, while its saved locals remain untouched. The SP drop
becomes `F + 32 + 64` and the entire image is still copied normally.

This depends on the reserved outgoing-call area used by the tested fixed-alloca
frame layouts. It has not been established for dynamic-alloca/push-style call
layouts, so it is optional. It does not inspect or classify individual variables.
An earlier variation placed the image directly at SP and omitted its first 32
bytes from both copies. The retained version avoids those special copy ranges.

### Results And Limitations

With normal release inlining, `dynamic_values` passes counts 0, 1, 3, 32, 64, and
128. The 64 case produces `21568 65 0`, and the audit observes 64 stack saves and
64 restorations. Bump and region backends agree. `dynamic_pointer` and an ordinary
wrapper retaining a calculated local also pass at 64.

The 64 case reserves 67,584 bytes (66 KiB) with the conservative layout and
37,888 bytes (37 KiB) with the compact layout. These counters sum SP reservations;
they equal peak outstanding reservation in the fully nested immediate case,
but are cumulative rather than peak measurements in the mixed case. They exclude
the original native frame and ordinary callees. A separate header-count control
observes 65 region headers in the heap-copy version and one in the stack version.
The one remaining header belongs to the persistent task.

The local-array control passes the local's address to an opaque native callee,
including ten additional i64 arguments, after an 8 KiB stack-clobbering call.
The parameter control runs the installer out of line with ten i64 arguments and
a three-i64 value, then verifies all thirteen values after completion. These
controls use `--inline-control` for the handler body. A separate enlarged-local
probe preserves an 8 KiB address-taken local across eight waiting invocations.
The ordinary calls and locals have no live-value packets or new hidden arguments.

Native Windows checks at all 64 handler entries report five captured frames and
SP inside the current thread's reported stack limits. This removes the concrete
out-of-stack failure of the earlier heap-frame experiment; it does not establish
all exception paths. The corresponding artifacts are `stack_native_walk` and
`stack_large_local` in `temp_coroutine_design`.

The mixed immediate/queued example, handler-binding checks, and shared-input/tree
controls pass. Their audit counts distinguish actual stack saves from heap
fallback execution. A passing debug control with zero stack saves is explicitly
not evidence about the new path under debug code generation.
Separately, the optimized IR for the dynamic, local-array, and parameter controls
was compiled with `llc -O0`. All three executed the stack path with balanced counts
and correct output. That checks different native register/spill placement; it
does not mean the ordinary debug pipeline inlined those programs.

Two unsuccessful variations are important:

* Broadening the image from the one working frame to the entire current-SP-to-
  installation span also copies the previous images. At depth three it reserves
  18,304 bytes instead of 3,168, and the outlined/debug control crashes. This is
  not a viable generalization. The `stack_span_*` native artifacts retain it.
* `queued_outlined` exposes an existing kind of register gap at first installation
  return. Its helper changes RSI and jumps over its own epilogue. The installer
  does not use RSI, so its epilogue has no saved RSI to restore. Main's region
  handle, kept in RSI, becomes the task pointer and its final removal crashes.
  The old heap-copy control happened to save RSI in the installer. A diagnostic
  frame-comparison/`eh.unwind.init` at installation makes this example pass, but
  also retains that spill in the fully inlined case and increases its reservation
  to 90,112 bytes. That experiment is `stack_entry_preserve_*`; the extra spill
  has not been adopted. A sound, optimizable installation-return treatment is
  still needed.

The stack path therefore supplies a runtime-only storage POC, not a finished
replacement. It retains frame memcpy, stack probing, the task allocation, and
the task region pair. Its fixed single/loop cases do not recover the old no-copy
result either. Shared outer heap-to-stack objects still need the independently
discussed identity treatment; changing snapshot storage does not solve that issue.
There are no production ABI changes, ordinary-call hooks, new assembly sequences,
custom LLVM passes, or LTO setting changes in this experiment.

## Current Candidate

The retained candidate is written in `capture_runtime.ll` and composed with shared
low-level coroutine support by `tools/probe_capture.py`. The earlier native-stack
runner remains a comparison. Production compiler/runtime files and optimization
settings are unchanged.

```text
python -m tools.probe_capture single --no-color
python -m tools.probe_capture immediate --no-color
python -m tools.probe_capture straight --no-color
python -m tools.probe_capture straight_buffer --no-color
python -m tools.probe_capture dynamic_values --count 32 --no-color
python -m tools.probe_capture cross --count 8 --no-color
python -m tools.probe_capture cross --count 8 --no-color --copy
python -m tools.probe_capture cross --count 8 --no-color --inline-control
```

### Records And Capture

The body record represents one execution of a do-body. It is 104 bytes in this
candidate. Its first word combines completion and progress: even values advance
by two at each body resumption, the largest even value saturates, and -1 means
finished. The logical capture ordinal is the upper 63 bits. No list of user
variables is recorded, and no ordinary function receives additional hidden arguments.

The native capture scratch space is one pointer, down from a pointer plus a
separate flag. The existing unwind-shaped capture helper writes its native
return address. The caller reads it and clears the slot with a volatile null
store. A nonlocal return to the same capture then observes null. The helper
remains noinline with the ordinary calling convention; it uses neither
`returns_twice` nor `preserve_nonecc`. It reuses the existing empty unwind marker.

The return environment holds the caller context, heap recovery record, outer
tag, local tag prefix, and stack-image head. The current body pointer is a
separate TLS identity slot. A heap recovery record additionally stores the body
pointer it needs, increasing that slow-path record from 144 to 152 bytes.
Restoration no longer obtains its body by reading the temporary TLS identity
after control has moved. Stack-image records already carry their body pointer.

Both stack-copy and no-copy transfers publish the desired SP directly in the
jump context. There is no second SP adjustment in the resumed body, and no
separate TLS floor pointer. The body re-establishes its current-body identity
before continuing ordinary code.

The handler target is an explicit operand of the runtime invocation primitive.
This replaces the fixture-wide handler lookup. Ordinary handlers keep their
(i32, continuation-pointer) signature, and ordinary program helpers keep their
existing signatures. The cross-task fixture therefore uses separate selected
handlers without a router-induced recursive call-graph edge.

### Memory Effects

SP queries have `memory(inaccessiblemem: read)`; they are not pure/speculatable
queries. Resume-time environment invalidation also invalidates inaccessible
stack state, so a query after a transfer cannot reuse an SP from before it.
Stack restoration retains its inaccessible-memory effects.

There are distinct read and write markers. Writes made before a transfer must
be observed before jumping, and memory changed while suspended must be reloaded
after resumption. An earlier prototype incorrectly called the write-only
`EffectMemory` helper with a call-site read annotation. That did not create a
read barrier. Once other aliasing became more precise, handler contributions
disappeared from the computed result. The retained read counterpart has actual
read effects in its definition.

The TBAA tree groups program memory and published recovery/control state under
one observable category. A single publication marker observes these before
transfer. The current-body TLS identity is separate: body resumption rebuilds
it, and recovery reads its body pointer from the recovery record. This prevents
that temporary identity slot from needlessly making an otherwise unobservable
body allocation escape.

The return environment has one coherent alias category and one invalidation
marker. Completion and ordinal changes similarly use one progress-word marker.
None of these annotations declares mutable fields invariant.

### No-Copy Eligibility

The resident/shared-frame checks are still required. Within that path,
`llvm.is.constant` asks whether the progress value has become a compile-time
constant. A fixed, non-saturated value permits the experimental no-copy path;
otherwise the stack image is retained.

For one body instance, successive captures have different progress values. A
repeated unresolved capture consequently cannot have one constant progress value.
Separately resolved captures can have different fixed values and distinct
compiler-generated storage. This is the rationale for the candidate, not a
frontend calculation of call-count upper bounds.

Fresh body instances restart their progress values, so the complete safety
argument must also account for nesting, parking, copying, and possible reuse
across instances. The tests below cover interacting bodies but do not establish
a general proof of that criterion.

### Alloca Coloring

The copy-free two-invocation case originally failed at native -O3 despite passing
at -O0. Disabling alloca coloring fixed it; disabling spill-slot coloring alone
did not. The existing `--no-stack-slot-sharing` does not disable alloca coloring.
A machine-IR check with the old flag still enabled showed the alloca-coloring
pass reducing 15 stack objects to seven.

Start-only lifetime markers on runtime capture records repaired the scalar
control but not an ordinary local-buffer control. The retained experiment
therefore does not pretend that adjusting only runtime-record lifetimes solves
all of the hidden lifetime overlap.

`--no-color` passes `--no-stack-coloring` only to this probe's native compilation.
It is reported in the JSON results. The flag has not been added to production
settings, and its broader performance/stack-size cost has not been measured.
The consolidated local-buffer probe still times out with coloring enabled and
passes with the probe-only flag, so this remains a current requirement.

### Register Preservation

Initial entry records the installer's FP. Its different-frame preservation
branch retains `eh.unwind.init` for the outlined queued control that previously
lost a caller's RSI value. Frame-identity storage is distinct from mutable
progress and environment fields in the alias model.

The branch eliminates in the scalar ideal cases. If it survives, the intrinsic
can affect the entire native function's prologue/epilogue; it is not a
runtime-conditional save sequence. Loop and larger buffer cases still retain
preservation paths. That optimization remains unfinished.

### Current Results

Release/region with the probe-only `--no-color` option:

| Case | Main non-terminator lines | Body allocation / region pair | Stack-image sites in main | Broad-spill sites in main |
| --- | ---: | --- | ---: | ---: |
| Single immediate | 140 | Eliminated | 0 | 0 |
| Two immediate | 226 | Eliminated | 0 | 0 |
| Two invocations with runtime-valued scalar locals | 234 | Eliminated | 0 | 0 |
| Two invocations with local buffers | 325 | Remain | 0 | 3 |
| Fixed four-iteration loop | 238 | Remain | 1 | 1 |
| Dynamic loop | 244 | Remain | 1 | 1 |

The first three cases contain no outlined program handler/helper or copying
fallback concealing work. The probe asserts absence of allocation hooks, region
create/remove calls, snapshot copies, and the extra broad spill in these cases.
Ordinary capture calls and fixed stack storage still remain. Bump builds attain
the same ideal-case properties.

The runtime-valued scalar case obtains data through an opaque reader, computes
different arguments/locals, and uses them after resumption. It is not just a
constant-arithmetic example. The local-buffer controls force helper inlining to
exercise the shared-frame path; the scalar ideal controls use ordinary inlining.

DSE search limits were investigated diagnostically: increasing the scan budget
could remove an allocation in an intermediate representation. No such budget
change is retained. The final ideal-case results use the existing pass order,
threshold 1000, default analysis budgets, and existing pruning.

### Cross-Task Correction

The original cross-task failure was a fixture bug. It inherited
`@delim_handler` as a constant pointing to the outer handler, then stored new
handler addresses into it. Debug faulted on a read-only write; release continued
dispatching the outer handler and recursively created more inner bodies.

Fixing the constant dispatch made the forced-copy and candidate versions pass.
The retained fixture, `cross_handlers.ll`, selects the handler explicitly at each
invocation instead of using that global router.

The outer handler constructs an inner body. Its handler resumes the outer
continuation first, then its own inner continuation. For N outer iterations the
expected total is N*N + 1120*N, with 2*N + 1 recorded returns. Both paths produce
3369 / 7 at N=3, 9024 / 17 at N=8, and 36864 / 65 at N=32.

The default cross case is partly outlined. `--inline-control` deliberately forces
the program helpers inline to exercise shared-frame interaction. A volatile
path-count diagnostic on the eight-iteration inlined case observed 16 stack
snapshots and no heap fallback. It did not observe no-copy transfers; successful
cross-task execution must therefore not be described as proof of no-copy
optimization across multiple bodies.

### Coverage And Limits

The consolidated runtime passed 32 configurations: 18 release configurations
across region/bump, eight debug controls, four cross-task debug/release controls
with forced copying and the candidate, and two forced-inline cross controls.
Larger release cross controls also passed. The scalar
ideal-case optimization properties are regression assertions in the probe.

Debug controls mainly exercise outlined/copying paths. The fixed loop still
copies; larger buffer examples retain allocation, parking, or spill paths.
Native-frame/layout assumptions and shared outer heap-to-stack storage remain
important. General source-language integration and its region analysis have not
been changed by these probes.

## Measurements

Release/region, experimental shared-frame path, static calls in optimized main:

| Case | Main non-terminator lines | Object allocations | Region creations | Copy-path calls | Executable bytes |
| --- | ---: | ---: | ---: | ---: | ---: |
| Single immediate | 161 | 1 | 1 | 0 | 37888 |
| Two immediate | 263 | 1 | 1 | 0 | 38400 |
| Four-iteration unrolled loop | 319 | 0 | 0 | 0 | 39424 |

Before this round the corresponding main line counts were 248, 426, and 273;
all retained allocation and copy machinery. Unrolling explains the larger
constant-loop IR. These are not latency measurements.

An intermediate embedded-recovery-record representation eliminated the single
case's remaining allocation too. It failed a nested full-copy control and was
discarded. The table describes the retained representation, including its
remaining allocation.

Smaller mains in outlined cases are not elimination results. Reports include
remaining fixture calls and indirect calls. Return-count instrumentation is in
the fixture callers/handlers rather than the runtime transfer operation.
The runner asserts the attained no-copy/fully-inlined properties for these
three release cases, and allocation/region elimination for the unrolled loop.

With explicit return records, release/region measurements are:

| Case | Main non-terminator lines | Record bytes per waiting call | Stack-copy paths in main |
| --- | ---: | ---: | ---: |
| Dynamic, argument retained | 239 | 124 | 0 |
| Dynamic, two values retained | 248 | 128 | 0 |
| Dynamic, object pointer retained | 249 | 136 | 0 |

Each of these still has one task allocation, a record-allocation site, a region
create/remove pair, a 48-byte header-copy site, and an outlined `return_finish`.
The pointer case also allocates the object it is testing. These counts describe
static sites, not the number of allocations executed by the loop. Reports list
memory intrinsics separately from native-stack helpers and list outlined fixture
and return helpers, so outlining cannot be mistaken for eliminating the work.

## Verification And Limits

Functional coverage includes immediate and queued resumptions, expired installer
frames, stack clobbering, resumer-local arrays, inner handler-binding preservation
and outer binding rebasing, fixed and dynamic loops, and shared outer state.

The optional shutdown audit checks that all created region headers return to the
free list and detects cycles. It does not prove arbitrary memory safety. Known
functional failures remain failures even if the allocator audit succeeds.

The installed Windows x86-64 backend is the only tested target. General handler
forwarding, nested delimiters, reference-valued result exchange, cross-thread
resumption, and frontend region-contract integration are not established here.

The explicit-state experiment demonstrates a POC but depends on rejected
live-value handling. The heap-frame experiment has unresolved stack-management
and native compatibility problems. Native-stack images avoid that separate-stack
problem and preserve the dynamic inlined case without tracking variables, but
retain copies and leave the installation-register gap unresolved. None is a
finished replacement for the original optimized path. The shared-input probe
addresses a separate object identity problem. General compiler integration remains
unfinished.
The current candidate also eliminates the body allocation and region pair in
the scalar ideal cases and repairs the cross-task fixture. It still depends on
the probe-only alloca-coloring setting and retains the loop/buffer optimization
limits described above.

## Resumable Forwarding

[handler_relay.ptalk](../test_modules/cases/handlers/handler_relay.ptalk) exercises forwarding through a handler object
whose field stores a function value. `Prompt.ask` calls that function normally;
the function's `uses (prompt : Prompt)` receives the enclosing handler binding.
Installation uses the ordinary `into Prompt` conversion, including the implicit
conversion when the channel's type is already known.

There are two distinct suspension handles. The original body's `prompt.ask()`
passes its handle to the inner function. That function invokes `prompt.ask()`
again, giving the outer function a handle for the suspended inner function.
The outer function resumes its handle with 41. The inner function receives 41
and resumes the original body with 42. Reaching the inner delimiter returns to
the inner function's `.call()`. After it returns and `work` completes, reaching
the outer delimiter returns to the outer function's `.call()`.

The expected output is `41, 42, 7, 98, 97, 96, 99, 100`. The values 7, 98, and
99 are read from buffers created in the original body, inner function, and
outer function respectively. In particular, the inner buffer survives both its
own suspension and its later call of the original body's continuation.
`test_handler_relay` checks the full sequence in debug and release. The separate
region shutdown audit passes in both modes, finding every allocated region on
the free list and no free-list cycle. No compiler or runtime changes were needed
for this example after the constructor-order and installation-liveness fixes.

### Optimization Limit

The marked example retains an outlined `work` in release. A smaller source
control uses the same `Prompt` class and places both delimiters in main:

```paultalk
do {
    do {
        value = prompt.ask();
        IO.print(value);
    } with prompt (c : Coro[i32]) uses (prompt : Prompt) => {
        value = prompt.ask();
        c.call(value + 1);
    };
} with prompt (c : Coro[i32]) uses (prompt : Prompt) => {
    c.call(41);
} into Prompt;
```

This prints 42, but is not fully inlined: release/region main has 333
non-terminator lines and release/bump main has 256. The inner function remains
outlined, with continuation allocation, parking, and spill paths still present.
LLVM's inline remarks report costs of 1435 and then 1335 for the inner function
against the existing threshold of 1000. An experimental runtime copy made
`effect_stack_save` noinline, leaving the copy-skipping decision inline. This
did not eliminate the outlined function or improve main, so it was not adopted.
No inlining threshold, pass pipeline, memory attributes, or function ABI changed.
There is no codegen assertion claiming a no-copy or allocation-free result for
this forwarding example.

### Inline-Cost Investigation

The first rejected inline opportunity matters more than the later reported cost.
Pass dumps for the reduced forwarding function show:

1. The first inliner leaves the function separate at cost 1435 (threshold 1000).
   Both `llvm.is.constant` tests are still present.
2. `LowerConstantIntrinsicsPass` resolves both tests to false in that separate
   function. They test the progress value for copy skipping and the direct-return
   condition for omitting environment publication. Those values are not constants
   in this context.
3. The later inliner rejects the smaller function at cost 1335. Its shared-frame
   path now contains the stack-copy setup without the compile-time skip test.

Getting only that later cost below the threshold would therefore not, by itself,
recover the deleted skip test. The representation must become cheap enough early
enough, or preserve the opportunity through optimization of the separate function.
No pass-order change was made.

The instruction-cost dump shows costs spread across control-state loads/stores,
the two capture points, virtual dispatch, and the resumption paths. Experiments
used runtime copies without changing production code:

* Reading the existing transfer flag directly removed wrapper calls but regressed
  existing codegen checks: `handler_input` retained three clears instead of two,
  and `handler_resume` grew to 138 lines against its 131-line limit.
* Combining that read with a fixed 24-byte jump-buffer memcpy and an outlined
  `effect_stack_save` reduced the two missed-inline costs to 1305 and 1225. Main
  shrank to 319 lines but retained the forwarding call, allocation and copy paths.
  The source still printed 42; this was not an allocation/copy-elimination result.
* Distinguishing TLS environment accesses from saved-environment record accesses
  with sibling TBAA tags did not help (1420/1340 inline costs, 333 main lines).
  The transfer marker retained their common parent tag during this experiment.

None of these candidates was adopted. The optimizer settings, native ABI, memory
effects, source semantics, and production runtime are unchanged.
