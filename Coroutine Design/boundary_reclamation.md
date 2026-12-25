# Boundary Reclamation Probes

> **Historical experiment.** The current borrowing and region implementations are in [borrow_runtime.ll](../data_files/borrow_runtime.ll) and [region_runtime.ll](../data_files/region_runtime.ll).
> See the [current coroutine guide](README.md).

The experiments below are chronological. See [Production Borrowing](#production-borrowing)
for the integrated representation and language tests; earlier probe commands and
layout descriptions describe their respective revisions.

The initial experiments are described first; the subsequent source integration
is described below, with the retained extension at the end. Ordinary native
function parameters are unchanged. `tools/probe_boundaries.py` generates experimental runtime copies in
`temp_coroutine_design` and uses the same native pipeline as `probe_effects.py`.

The question is whether a region can be associated with a handler boundary when
it is created, then reclaimed directly when execution transfers to that
boundary. There is no parallel stack of function cleanup records and no walk
through abandoned function invocations.

## Mechanism Tested

A boundary has a bucket of registered regions. Each registered region records
the bucket and its previous/next region handles. Creation inserts a region;
ordinary early removal unlinks it. Reaping a boundary removes its remaining
members. The non-LIFO test removes the middle of a three-region list before
reaping the other two, while preserving a region in another bucket.

The initial version placed these links in expanded region-table slots. The
preferred variant puts them in the private region header. It keeps the existing
8-byte table slots, table capacity, and 32-bit handle encoding. The header grows
from 32 to 64 bytes, including padding. This avoids the table variant's increase
from 1 MiB to 4 MiB of initially committed table storage. The header variant
consumes 32 additional bytes of each region's first page; this is not a measured
application-memory benchmark.

The `indirect` binding variant adds an immutable bucket pointer to the handler
binding. The binding can be stack allocated; the mutable bucket is an 8-byte
allocation in the supplied continuation region. Work retrieves the bucket from
the current handler binding. The region allocator captures that address while
regions are registered. In tested cases that require registration across a
suspension, the bucket remains on the heap. When registration disappears, the
bucket allocation can disappear too.

The probe currently chooses channel slot 0 and supplies the region-placement
facts explicitly. It does not infer eligibility from a complete set of active
handlers. The independent second bucket used for interference and reuse tests
is not an implementation of general nested-handler range reclamation.

## Retained Continuations

Handler return does not establish that the continuation or its data is dead.
Three placements were tested:

| Placement | Result |
| --- | --- |
| Captured buffer in a region registered with the exiting boundary | Incorrect: reaping removes it before later resumption. |
| Buffer in the continuation object's caller-supplied region | Survives resumption and is reclaimed when that region is removed, including when the continuation is discarded without another resume. |
| Buffer in a distinct caller-provided output region | Also works. The callee materializes the region through the existing output-region API; the caller later removes it. |

Thus sharing the continuation object's own region is not required. There must
be a valid longer-lived destination and an eventual removal path. Merely making
a separate callee-created region exempt from reaping leaves it allocated when
the stored continuation is discarded.

These placements are inputs to the probes. They are not a new blanket
coalescing rule, and they do not establish that arbitrary existing annotations
permit these region equalities. In particular, the shared placement means the
buffer and continuation actually inhabit the same region.

The output-region test uses a stable caller-provided slot. It demonstrates
callee-side materialization with caller-side removal; it does not fix the
compiler's temporary output-frame copyback problem when a transfer skips that
copyback.

The repeated test queues and resumes the advancing continuation eight times,
checking buffer values 17 through 24. Another handler alternates immediate
resumption and queueing within one execution. Both use the same output-region
placement. A further case discards the continuation after the first queued
suspension, following an immediate resumption.

## Pending Removal

The saved continuation can resume into a previously scheduled removal even
when it no longer needs the region's data:

```text
work creates R and calls helper
helper invokes a handler, which stores the continuation and returns
boundary reaping removes R
other work reuses R's region ID for S
the continuation resumes; helper returns to work
work executes its old removal of R, accidentally removing S
```

The probe confirms the ID reuse and detects S's premature removal. A removal
guarded by the generation recorded when R was created avoids it. This uses the
existing generation mechanism, without changing fat-pointer fields. It retains
additional state and calls in the optimized retention case; it is not a chosen
policy for every region removal.

## Snapshot Rewind

Putting the mutable bucket head directly in a stack-allocated handler binding
fails, even with generation-checked removal. The snapshot contains the old head
before reaping. Reaping clears the live head, but resumption restores the old
one from the snapshot. An audit-only volatile read detects the stale head in
both debug and release. Continuing registration from it could corrupt a later
traversal; the test reports the error rather than following a potentially stale
list indefinitely.

An immutable pointer to a separate bucket avoids that rewind in the tested
cases. The snapshot restores the pointer, not a stale copy of the bucket's
mutable contents. Bucket storage and ordinary program data must not be treated
as interchangeable merely because they are both reachable from the binding.

## Optimization

Inlining the list manipulation exposes persistent bookkeeping stores and
retains substantial code. Private TBAA tags and a separate alias-scope experiment
did not achieve complete elimination in the transfer cases.

Keeping registration inside `BoundCreate` and `BoundRemove`, with matching
`allockind`/`alloc-family` attributes and a noalias allocation result, worked.
These opaque allocator hooks are private probe APIs. The existing public
`CreateRegion` and `RemoveRegionExact` wrappers were not made noinline. An
integration would need to fit the work into the allocator internals rather than
retain unnecessary nested wrapper calls.

The bucket pointer is captured by registration; it is not marked `nocapture`.
The mutable links are not marked invariant. The best configuration does not
use the experimental TBAA or alias-scope additions.

Reclamation runs inside the taken jump branch, before longjmp. It does not run
on the nominal fallthrough used to preserve inlining. An earlier probe placed
it before that guard, creating an invalid second-removal path in LLVM's model;
that was corrected before accepting the elimination results below.

These are release main non-terminator lines for the same private-header and
indirect-bucket configuration, with audit observations disabled:

| Case | Inlined bookkeeping | Opaque allocation/free hooks |
| --- | ---: | ---: |
| Nonresuming exit | 234 | 53 |
| Nonresuming exit with opaque buffer use | 240 | 59 |
| Immediate resumption | 125 | 63 |

The opaque versions eliminate every region/boundary call, along with
`memcpy`/`memset` calls in main. The opaque-buffer case retains an actual
4-byte stack allocation and read/write memory barrier, so its result does not
depend on deleting an unused buffer. Eight immediate resumptions produce 219
main lines with the same elimination properties. Retained-continuation cases
keep the allocations and copying needed by those executions.

These are IR measurements, not latency measurements. Runtime startup remains;
absence of allocation calls in main does not mean absence of startup memory.

## Running

```text
python -m tools.probe_boundaries all --opaque --binding indirect --storage header
python -m tools.probe_boundaries all --quiet --opaque --binding indirect --storage header
python -m tools.probe_boundaries pending_checked --opaque --binding stack --storage header
python -m tools.probe_effects all
```

The first command runs 17 cases in debug and release. The second runs the 14
non-counterexample cases in both modes and asserts the attained elimination
properties for the simple release cases. The stack-binding command reproduces
the snapshot-rewind counterexample. Native subprocesses have bounded execution
and Windows crash dialogs are suppressed. No stdlib rebuild is involved.

Output columns are result, snapshot saves, snapshot restores, remaining tracked
regions, regions reaped, stale removals skipped, failed checkpoint, raw SP-cut
comparison, and an audit checksum. Audit runs observe handles at the caller to
keep physical allocations present. Quiet runs disable those observations and
allocator counters so allocation elimination can be measured separately.

Expected counterexamples are checkpoint 101 for a prematurely removed captured
region, one remaining region for `drop_independent`, checkpoint 104 for removal
of a reused region, and checkpoint 107 for a restored stale stack bucket head.
Debug main-line counts include uninlined or unoptimized scaffolding and should
not be compared with the release measurements.

## Remaining Work

The raw SP comparison reports that work is below the installation in debug,
but becomes false after inlining in release. Boundary identity still gives the
intended reclamation in that test. A complete selection rule must preserve the
source-level lifetime relationship when native frames are merged.

Still needed are inference of destinations from capture/alias facts, selection
among multiple active handlers, outer transfers that abandon several handler
boundaries, allocations made by handler bodies, and corresponding ordinary
liveness/removal planning. The output allocator is deliberately unregistered in
these probes; a uniform integration must select the association from the
destination, including an output slot that has not yet been materialized.
The probes do not establish resumption after the
root fixture's native activation has returned, cross-thread migration, or
retention of arbitrary caller graphs. No new ownership or finalization policy
has been implemented.

## Nonresuming Source Integration

[handler_buffer.ptalk](../test_modules/cases/handlers/handler_buffer.ptalk) now exercises the production compiler and
allocator. The caller keeps a buffer containing 42 across an installation.
`work` creates its own buffer containing 17, calls ordinary `helper`, and would
read its buffer afterward. On the normal path it prints 17 and removes that
region. On the aborting path, `helper` invokes `stop.stop()` and transfers to the
installation exit. That skips work's ordinary removal, so the selected boundary
reaps the region. The caller still prints 42. The skipped 999 is not printed.

The existing lifetime plan's local creations use the dynamically active
boundary. Incoming handles are not registered again by the callee. This also
covers ordinary helpers that do not declare handler requirements: their local
regions belong to the active computation or handler invocation. No SP comparison,
new native function parameter, or function-entry cleanup record is used.

The production region header now contains the three registration links and has
64 bytes reserved rather than 32. Table slots and handle encoding are unchanged.
`CreateBoundRegion` and `RemoveBoundRegion` are opaque matched allocator hooks.
They share always-inlined acquisition/release bodies with the original allocator
entry points, avoiding duplicated allocation policy or nested out-of-line
allocator calls. Existing entry-point attributes are unchanged. The new creation
captures the bucket address and the new removal can modify that bucket; neither
claims those accesses are inaccessible memory only. Region lowering remains in
the PDL patterns, and bump/GC linking supplies no-op registration/removal hooks.

`EffectAbort` calls `ReapToBoundary` only in its taken jump branch. Ordinary removal
unlinks a region before returning it to the free list, including removal from
the middle of a bucket. There is no function cleanup stack or unwinding step.

The installation binding grows from 56 to 64 bytes for an immutable bucket
pointer. The mutable head and parent link occupy separate stack storage
lasting until installation exit. This does not implement retained
continuations. That extension must use persistent bucket storage as demonstrated
by the indirect-bucket probes; copying a mutable head into a snapshot is still
incorrect. No generation guard was added to ordinary removals in this slice,
because the abandoned continuation is not retained or resumed.

Local regions in functions with multiple handler requirements and deferred
output-region materialization use the same boundary mechanism. Local region
lifetimes in `do` itself remain unsupported: association with a boundary alone
does not establish which regions must survive the installation's exit.
Retained-continuation placement also remains unintegrated. These are staging
limits, not new language policies.

The source has debug behavior and release codegen tests. The buffer example has
a 65-line non-terminator main budget and no reaping or memcpy/memset calls. At
most one create/allocate/remove remains for the handler object. The unified
local-region hooks now use the `BoundRegion` names even outside installations,
so the tests count that allowed pair rather than interpreting the hook's name
as evidence of an extra handler-local region.

The production runtime audit in `handler_regions.ll` keeps handles observable
through generation checks, so successful allocation elimination cannot hide a
missing removal. It removes the middle of three registrations normally, then
checks both the normal return and handler-transfer paths. All three generations
advance exactly once, while the caller's generation and buffer value remain
unchanged. It also replaces both TLS frame pointers before immediate resumption
and checks that the invoking environments are restored. Both debug and release
print `1 1 0` followed by `1 1 42`.
The audit also installs an outer boundary and verifies that installation exit
restores that non-null parent.

The subsequent source-level immediate-resumption slice is described in
[effect_proofs.md](effect_proofs.md#immediate-source-resumption). It retains this
nonresuming reclamation path; queued continuations remain unintegrated.

## Forwarding Integration

`tools/probe_forward.py` checks handler-local regions across an ordinary helper
call using the production runtime and allocator. The earlier copied-runtime
experiment has been folded into those files; the runner no longer patches a
second implementation into its generated IR.

An installation and a handler invocation each introduce a boundary record:
a mutable region-list head and a link to the preceding active boundary.
The record is separate from the continuation's jump-context allocation.
There is no record at ordinary function entry. Local creation uses the active
boundary; normal removal unlinks the region. Resumption reaps through its
handler-invocation boundary, including a nested boundary exercised by the probe,
then restores the preceding boundary. Returning from the helper leaves its
caller's scratch buffer usable.

The fixture tracks the continuation/work region, the handler's scratch region,
the helper's temporary region, and two initially unmaterialized destinations.
One destination belongs outside the installation, and one belongs to the
suspended computation inside it. Their boundary choices are stored before
entering the handler. Materialization within the helper uses those choices,
not the helper's active boundary. Generation checks verify both temporary
regions are removed once, while the computation and its outputs survive
resumption. Normal handler return also takes the existing installation-exit
path and preserves the outside destination.

All eight audited combinations of debug/release, resume/return, and
locals-only/output-destination cases pass. The locals-only optimized resumption
case has 115 non-terminator main lines and no allocation, region, reaping,
memcpy, or memset calls. It retains actual stack buffers exposed to the memory
fence. The normal-return case retains conditional region-removal calls, and
the deferred-output case retains additional machinery; they are functional
checks, not claims of equivalent elimination. The inlining threshold is unchanged.

The optimized deferred-output case needed an explicit fence for a cell written
before the nonlocal jump. Without it LLVM promoted the cell and used its initial
null value at the transfer target. Only the jump flag is volatile; the cell uses
the existing address-bearing memory fence.

Return-region entries in the TLS frame point to original `{ handle, destination_bucket }`
cells. An effectful function additionally receives a cell pointer for `cont`
in the final frame entry, using the same representation and retrieval path.
The lifetime plan chooses the destination when it
creates a deferred cell. A forwarding call passes that cell's address, even if
the handle is still null. Materialization writes directly into the original cell;
returning only restores the preceding TLS frame pointer. There is no copyback to
skip when a continuation resumes. A cell wrapping an already-materialized handle
has a null boundary: forwarding cannot change that region's registration.

The PDL materialization pattern loads the cell's boundary and passes it explicitly
to `MaterializeRegion(cell, boundary)`. Its existing `argmem` effects can therefore
describe writes to both the handle cell and the boundary head. The allocator's
noalias/allocation attributes are retained. `CreateBoundRegion` accepts a null
boundary for ordinary code outside a handler; one opaque allocation call remains
paired with removal, avoiding an allocation-result phi that obstructed elimination
in the earlier experiment.

Registration-list accesses have a separate TBAA category from saved coroutine
state and application memory. Bound-region creation and removal carry that
category. `CreateBoundRegion` only registers its returned region with the supplied
bucket; it does not materialize another region or update a caller's handle cell.
Boundary descriptor fields use the private-state category, separate from the
mutable list heads, so removing a region cannot appear to retarget a descriptor.
Allocator-header accesses retain their existing metadata. Without the
distinction, opaque removal could appear to inspect a saved coroutine's region
handle, keeping an otherwise removable create/remove pair alive.

Output-frame TLS and frame entries are compiler-managed storage. Frame entries
have their own TBAA category within coroutine-state memory. The cells they
point to remain mutable application-category memory so the existing transfer
fences cover materialization. This also tells LLVM that creating a region cannot
change the output-frame pointer or unrelated cells. Without that information,
`String.c_string` retained redundant frame reloads and materialization branches,
failed to inline, and kept the string vtable's dependencies in hello-world.
No frame or cell loads were made invariant to obtain the result.

PDL's existing array-store helper accepts store attributes so the generated
frame-entry stores carry the same metadata as their loads. Other uses of that
helper pass an empty attribute dictionary. Changing its C++ signature requires
rebuilding `standalone-opt`; this does not add an optimization pass.

Capture saves and temporarily unpublishes the suspended function's frame. The
dispatcher installs the handler method's output frame when it has one; it does
not expose the suspended function's `cont` argument as a handler output cell.
Resumption restores the saved frame. The continuation and ordinary return slots
have distinct meanings in the signature but use the same cell representation.

An installation initializes its boundary's parent before capturing control, but
publishes the boundary only on initial entry. Publishing before capture exposes
the record too early and blocks folding an empty reaping path. Initializing the
parent only after capture is also incorrect: LLVM's resumed path can then restore
an `undef` parent. Keeping initialization before capture and publication after it
provides a defined value on both modeled paths without extra transfer barriers.

Typed coroutine states contain both their output cells and an array pointing to
them. Their argument fields remain after the output-storage field. If the lifetime
plan already chose a boundary before coroutine construction, that choice is copied
into the persistent cells; it is not replaced by the construction site's boundary.
The exception root's output storage follows the same layout. These internal changes
require rebuilding cached bitcodes; ordinary native parameters and fat pointers
are unchanged.

The forwarding audit now uses `SetOutputRegionFrame`, `OutputRegionSlot`, and
`OutputRegion` through the ordinary helper chain. It no longer passes destination
addresses as extra helper parameters. Its no-output configuration omits output
frames, matching source calls with no output slots. Output-bearing cases keep the
frame and cell-fence costs and are tested separately; they do not attain the
local-only elimination result.

[handler_forward.ptalk](../test_modules/cases/handlers/handler_forward.ptalk) exercises a handler with deferred scratch
allocation calling `forward`, which also allocates a temporary and calls ordinary
`resume`. A resumed call must leave the suspended computation's buffer intact.
A normally returning call must leave the handler's scratch buffer usable. The
expected output is `7, 99, 0, 23, 0, 42`, one number per line, without the skipped
999. Two nested installations also exercise non-null parents and cleanup across
the inner boundary when the outer handler is invoked. After the stdlib rebuild,
the example passes in debug and release with region, bump, and GC backends.
Before the retained extension below, the handler, coroutine, hello-world, and
general optimization codegen checks passed with their existing limits.

```text
python -m tools.probe_forward --debug
python -m tools.probe_forward --debug --returning
python -m tools.probe_forward
python -m tools.probe_forward --returning
python -m tools.probe_forward --quiet --locals
```

```text
python -m tools.probe_boundaries handler --debug
python -m tools.probe_boundaries handler
python tests.py tests.CompilerTests.test_handler_buffer tests.CompilerCodegenQualityTests.test_handler_buffer --build-dir temp_build
```

## Retained Extension

The current boundary is a two-word stack record: its bucket pointer and parent
boundary. The complete handler binding occupies 80 bytes.
The registration list head itself occupies eight heap bytes. Region headers
point to that head, so removing a region does not depend on a suspended stack
record still being present at its address.

`EffectEnter` and `EffectCapture` establish their bucket before capturing control.
`RegionBucket` uses supplied stack storage for a nonescaping boundary, or allocates
eight bytes in the supplied context region. The compiler materializes that context
before installation, retaining its known handle across both exit paths. This keeps
its already-initialized cell out of the pending-cell transfer fences.

`CurrentRegionBucket` only reads the descriptor. `InitRegionCell` can therefore
copy the destination pointer without allocating anything. When the callee actually
needs a region, `MaterializeRegion` writes its handle into the original cell and
calls the opaque `CreateBoundRegion(bucket)` allocator. Registration and removal
remain an allocator-family pair. `RemoveBoundRegion` unlinks using the bucket
pointer stored in the private region header.

This placement matters even in a program without handlers. Eager bucket lookup
inside cell initialization had left observable allocations and cell updates behind
when the output cell was otherwise unused. Removing that side effect lets LLVM
discard unused cells and allocator pairs without proving the active-boundary TLS
value constant. No LTO internalization or pruning changes are needed.

Deferred output cells keep a bucket pointer chosen at initialization. Existing
handles need no destination lookup; only empty cells resolve their destination.
The locals-only forwarding fixture now omits these initializations entirely,
while the output-bearing audit retains them.

Every published boundary already has its bucket, so a retained snapshot contains
stable pointers. There is no preparation walk before copying. The former backing-
cell field and `PrepareRegionBuckets` helper are removed. A boundary that survives
optimization pays for its eight-byte bucket at installation; queued paths already
forced these allocations before taking their snapshots.

Reclamation after a returning handler is outlined into a helper which returns
normally before the jump. This reduces the ordinary inliner's cost without
abandoning another helper's saved registers. Capture and the nonvolatile-register
spill remain in the capturing activation.

The first retained source example and discard case pass in debug/release with
region and bump allocation. All eight forwarding generation audits pass, as do
the handler-boundary audits. The latter uses a deferred backing cell, checks
normal and nonlocal reclamation, then removes the backing region outside the
installation. Both native audits construct continuations with `EffectCreate`
so the entire current record, including its stack-top field, is initialized.
The source handler, buffer, and immediate-resumption codegen targets were restored
along with hello-world, general optimization, and typed-coroutine codegen. The
subsequent handler-body lifetime extension exposed an outer-object mutation bug;
its destination fence now uses write-only effects, recovering the resume codegen
check. The buffer target now permits one stack zero initialization of at most
24 bytes; its allocation/region counts, copying prohibition, and line budget
remain unchanged. See [Handler-Body Lifetimes](effect_proofs.md#handler-body-lifetimes).
Production linking/optimization settings remain unchanged.

The [returned-installer fixture](effect_proofs.md#returned-installer) now verifies
resumption after the installing function returned. Its debug shutdown audit also
exposes a cleanup gap: resumer-local regions created outside any handler have no
bucket registration, and their normal removals are skipped by the transfer.

The native fixtures now perform the same `EffectRoot` initialization and place
fixed allocas before calls, matching generated code. The handler audit also
checks dynamic stack-allocation ordering with the new stack-state metadata.
The quiet native forwarding fixture now inlines `work`, but a nested reaping loop
still retains a bucket allocation and region pair. Its strict assertion remains
enabled; removing outlining alone is not sufficient to pass it. See
[Retained Source Execution](effect_proofs.md#retained-source-execution) for the
current source coverage and optimization status.

## Snapshot and Cleanup Integration

This section describes the current runtime changes; the measurements and record
sizes above describe earlier stages. The standard library has been rebuilt from
an empty cache. Ordinary signatures, fat pointers, optimizer settings, and
region-contract semantics are unchanged.

### Stable Mutable State

The current handler binding is seven pointers (56 bytes). Its body field now
points to an eight-byte cell in the continuation region. The cell contains the
current body pointer. Previously that mutable pointer lived directly in the
stack binding: restoring an older stack image could restore an obsolete pointer
and forget the body's later creation. The snapshot now restores the stable cell
address. `EffectCreate`, initial entry, completion, and scope exit all access
the body through that cell. Noncapturing installations use an empty constant
cell; they need no heap cell.

This does not make handler fields or mutable body state invariant. The cell's
address uses the binding-identity TBAA tag; its contents use the existing mutable
runtime-memory tag. Allocation remains through `MaterializeRegion` and
`Allocate`, so unused installations can still expose allocator pairs to LLVM.

### Abandoned Resumer Cleanup

A suspended `.call()` may need a region-backed copy of its caller's stack.
Normally `.call()` frees this copy when it returns. An outer handler invocation
can instead leave that call behind, skipping its normal cleanup.

The body now retains its installation's cleanup bucket. `effect_backup` creates
its snapshot region with `CreateBoundRegion(bucket)`, and the normal return uses
`RemoveBoundRegion`. Reaping the installation can therefore reclaim a snapshot
whose call never returns. The existing stack-backed resumer path is unchanged.

A heap bucket also has to be reaped if its containing region is removed. Heap
buckets are now two pointers: the registered-region list head, and a link to the
next bucket in the same containing region. `AllocateBucket` allocates the bucket
and adds that link to a list in the last word of the private region header.
That word was previously padding: the header and allocation-data offset remain
64 bytes. `ReleaseRegion`
reaps these bucket lists before recycling the containing region. Stack bucket
heads remain one pointer and are not added to the containing-region list.

Registration stays inside the allocation operation, with `noalias`, `allocsize`,
and allocation-family attributes matching the existing allocator convention.
The result is not marked zeroed: its private list link has been initialized,
while the caller explicitly clears the bucket head. A separate registration
call had captured the allocation and prevented `coro_new` from eliminating its
allocator machinery; combining the operations restores that codegen test.
The mutable bucket links are not invariant. The probe's separate bucket registry
is not part of this implementation.

### Saved Stack Bounds

The return-address slot plus the Win64 home area does not include all incoming
stack arguments. At installation, the runtime also examines compiler-published
handler/output table pointers and the existing region-boundary chain. An
eligible object in an older frame supplies an upper bound that includes the
installing function's incoming stack arguments. The nearest eligible object is
used; these are compiler records, not native unwind records.

`llvm.objectsize` distinguishes visible local/global storage from an opaque
incoming address. When inlining exposes a table's allocation in the installing
function, that table is already covered by the current frame and the extension
is unnecessary. Unknown size alone is insufficient: the address must also be
above the current frame's baseline bound. The boundary walk has `willreturn`
and loop-progress metadata so an unused result does not retain a dead walk.

Generic methods have a further dependency: their incoming type-parameter table
can extend past the selected marker. Their handler installations emit
`EffectTypeBound` using the existing table argument and its exact entry count,
including appended class type parameters for class methods. The helper extends
the endpoint to the end of that table, without reading its entries. It is
alwaysinline with argument-memory effects, and disappears when inlining makes
the table local. Concrete signatures do not emit it. No parameter homing,
user-local copying, guessed padding, or new ordinary-call argument is involved.

Bump and GC now maintain the same two-word boundary chain for bound selection.
Their region reclamation remains a no-op; maintaining that chain allocates no
heap buckets.

### Validation and Scope

`handler_bounds.ptalk` checks two delayed scalar resumptions and two delayed
generic-buffer resumptions in reverse order, with an intervening handler
installation. `handler_routes.ptalk` checks nested resumptions followed by an
outer abort; its runtime audit checks that all regions return to the free list.
Both pass native execution in debug and release on region, bump, and GC. The
region cleanup audit observes two caller snapshots but only one restoration,
then finds no live regions and an intact free list. Thus it covers a skipped
normal return, not just balanced calls.

Ten of the eleven existing codegen checks pass without changing their limits.
`handler_return` still retains the eight-byte default error-handler allocation,
which its test forbids. Removing the new body-cell indirection in a diagnostic
copy restores the optimization, but would restore the snapshot-rollback bug.
Explicit cell initialization and a post-initialization invariant marker did not
recover this optimization and were not adopted. The integration therefore still
has an unresolved codegen regression.

The first focused 21-test region run passed 19 tests. Besides `handler_return`, the
queue test fails its copying/allocation budget, although its output and cleanup
audit pass. A separate release check has the same cost regression. Over five
resumptions, the counters are:

| Mode | Earlier bound: caller bytes | Current bound: caller bytes | Earlier/current caller-snapshot regions |
| --- | ---: | ---: | ---: |
| Debug | 200 | 12160 | 0 / 5 |
| Release | 200 | 4920 | 0 / 5 |

Reinstating only the earlier stack endpoint in a diagnostic runtime makes the
queue test pass in both modes. The extended range fails the small stack-backed
caller-record fit check and selects a region-backed snapshot on each call.
The earlier bound is not a production fix: it omits the incoming arguments and
type tables exercised by the new delayed-resumption cases. The queue budgets
remain unchanged. The dispatch-bound correction below recovers that fast path.

### Dispatch Bound Recovery

Function-created jobs have a narrower bound available on opaque startup.
`effect_dispatch` calls the generated entry with one heap-state pointer, using
the existing `noinline` call site. This fixed-frame Win64 call has no stack
arguments beyond its 32-byte home area. Immediately before the call, dispatch
stores `SP + 32` in the job's existing top field. This is the same address as
the callee's return-address slot plus 40 bytes. The generated entry owns its
handler table; the older tables belong to the resumer.

`EffectNew` initializes that field to null. The first handler installation uses
the supplied bound when present and otherwise keeps the conservative bound
computed by `EffectEnter`. Subsequent installations inherit the job's root
bound as before. No record grew and no ordinary function signature changed.

The distinction must survive inlining. A generated entry inlined into an
ordinary function can reuse that function's incoming argument spills. Therefore
direct/inlined startup does not supply a narrow bound. Unconditionally selecting
return-address plus 40 in every job entry was tested but was not retained.
Language-level installations and their exact type-table adjustment also retain
the extended bounds.

The release dispatch object was checked: it copies RSP, adds 32, stores the
result, and calls the entry without another stack adjustment. This relies on
the existing Windows x86-64 runtime layout, a fixed dispatch frame, and the
one-pointer non-inlined entry call; it is not a generic parent-frame query.

The five-resumption queue test now copies 200 caller bytes in both debug and
release, allocates no caller-snapshot regions, and allocates only the two job
snapshots. Release job-copy bytes return to 8592. Debug copies 14880 job bytes,
400 more than the earlier-bound diagnostic, due to the resulting debug frame
layout. The recursive scheduler test also passes its 21-resumption copy and
allocation budgets. Both audits find no live regions and an intact free list.

The broader region run passes 21 of 22 tests; `handler_return` remains the sole
failure. The queue budget and delayed scalar/generic-argument controls also pass
in debug and release on bump and GC. Additional attributes, explicit initialization, a nullable cell, a
cached body pointer, and a separate cleanup descriptor did not recover its
allocation elimination and were left out of production. No optimizer setting,
test limit, or language contract was changed.

### DSE Budget Probe

The remaining `handler_return` failure is recoverable without a runtime change.
The driver previously limited DSE's upward MemorySSA walk to 128 weighted steps.
This limits how far the pass searches the graph of memory operations for stores
that a later operation makes dead. The additional body-cell bookkeeping pushes
the handler example past that budget. More Attributor iterations and the local
representation experiments above did not fix it.

Raising only `--dse-memoryssa-walklimit` to 256 passes the unchanged test:
optimized main has 193 non-terminator lines and no allocation or region calls.
The scan, path-check, and partial-store limits remain at their existing values.
The diagnostic uses the same pass order, inlining thresholds, runtime, and
stdlib cache. The approved production setting is now 256.

With the temporary setting, all eleven codegen checks and eight selected
correctness tests pass. These include queue copy/allocation budgets, recursive
scheduling, delayed scalar/generic arguments, abandoned resumer cleanup,
retained installers, forwarding, and legacy coroutine escape/resumption.
The handler-return codegen check, queue budget, and delayed-argument control
also pass with bump and GC, for another six focused tests.

With 256 applied in the driver, the first full fast run passed 253 of 254 tests,
including all eleven codegen checks. `test_field_views` failed during frontend
code generation for `return cell.value()` in `read(cell : Cell[i32]) -> i32`:
`output_region_frame_operand` could not find a required output-region handle.
A focused rerun with the old 128 limit reproduced the same error. The failure
occurred before LLVM optimization and was independent of the DSE setting.
The return-liveness correction below resolves it without changing the getters.

Three alternating LTO runs per setting produced these local medians:

| Input | Walk limit 128 | Walk limit 256 |
| --- | ---: | ---: |
| `handler_return` | 4.453 s | 4.494 s |
| `hash_get_random_hit` | 5.390 s | 5.341 s |

This measures LTO only, not parsing, lowering, machine-code generation, or
program runtime. These small noisy samples do not establish a general bound
on compile-time cost; 256 permits more work on memory-heavy functions.
The setting affects release LTO and requires no stdlib rebuild.

The temporary-input borrowing experiment is not integrated. It selected one
`sched` binding and has not established reclamation when independent handler
installations both still need a region. This integration does not change
default handler requirements, remove normal-return alias facts, or add that
deferred-removal rule.

### Return Expression Liveness

`ReturnValue.liveness` counted the newly produced result as live before its
expression ran. In `return cell.value()`, the generic getter needs an output
cell even though this call specializes to `i32`. The planner initially created
that temporary, but the false entry liveness then removed its creation/removal
pair as though it were a pre-existing region.

The return statement now distinguishes its input liveness from the active
liveness used for cleanup after evaluation. The result stays in the latter;
only inputs and existing live values propagate backward. Caller-provided
regions remain live, and the existing creation/removal planning is unchanged.

After applying the correction, 21 selected region tests pass: all eleven
codegen checks and ten correctness checks covering the failing field views,
generic returns, captured inputs, escaping coroutines, handler boundaries and
cleanup routes, and queue/scheduler copy and allocation budgets. Field views
also pass on bump and GC, for 23 test runs in total. That test runs debug and
release for each backend. Python style lint passes. The full fast suite has
not been rerun after this correction, and the existing stdlib cache was reused.

### Retained Installation Cells

The borrowing fixture exposed another missing cell: `HandleScope.liveness`
skipped creation whenever a live queue could reach the continuation region.
Reachability establishes retention, but does not establish that the region
already has a retrievable handle. Creation now uses `has_live_source`; removal
still uses reachability. This permits a fresh region to survive its installation.

Resuming the resulting handle exposed missing concrete storage information.
An ordinary `work() uses (sched : Scheduler)` call could advertise `sched holds
cont`, while the concrete `Queue.pause` contract specified `@pending == pending`.
The caller did not connect `queue.pending` to `cont`, and removed the latter
after `queue.take()` but before the returned handle was resumed.

The installation now records the handler interfaces used by indirect calls.
When the existing call facts permit retaining the continuation, it projects
the concrete handler's declared operation contracts onto its storage and the
continuation region. Only operations visible through those interfaces are
included. A nonretaining call adds no storage relation. `Coro{work}` applies the
same refinement when binding its handlers. There is no inspection of the
callee's body, ordinary-call instrumentation, ABI change, or runtime change.

The existing continuation-region test covers capture through an abstract
handler interface, subsequent retrieval/resumption, and construction from a
function. Contract controls exclude unrelated concrete methods and preserve a
nonretaining `no_alias` call. All 22 selected region tests pass, including all
eleven codegen checks. The expanded continuation-region test also passes on
bump and GC in debug/release, for 24 test runs in total. Python style lint
passes. The full fast suite has not been rerun, and the stdlib cache was reused.

### Multiple Borrowers Probe

`lifetime_shared.ptalk` makes two handlers at separate installations use one
1 MiB buffer after each handler resumes its supplied continuation. The inner
handler finishes first. The original single-`sched` deferral prints 42 for the
inner read and records an invalid outer read: the buffer was already removed.
The generation audit prevents dereferencing freed storage.

The `--joined` candidate scans the incoming resumable-handler bindings and
their parent chains at a scheduled removal. Each active body receives a wait
entry. The entries and a shared remaining-count record are allocated inside
the region being deferred, without creating another region. The final release
removes the region and its bookkeeping together. The body detaches its wait
list before processing it so no freed list head remains installed.

This passes the two-installation control in debug and release: both reads see
42, the buffer is live at both reads, and it is dead afterward while both
handler objects remain alive. Final live-region counts are zero and the free
list is valid. The release mixed/abandoned control also passes: the first
payload is freed while the queue remains alive, the second survives while its
continuation is queued, and queue destruction releases the remaining region.
The existing uninstrumented ideal case still folds to 43 without
allocation, region, snapshot-copy, or borrower-helper calls. That ideal handler
has no additional reference input, so it does not exercise an actual deferral.

`lifetime_inner_abort.ptalk` remains a failing control. While the outer handler
waits in `pending.call()`, the resumed function invokes a nonresuming handler
installed inside the outer installation. Its boundary cleanup removes the
buffer, but the outer handler then returns from `.call()` and reads it. The
joined candidate records an invalid read. Its deferral hooks only replace
normal scheduled removals; this transfer bypasses those hooks.

Thus waiting for several installations is demonstrated for normal removals,
but borrowing is still probe-only. A complete mechanism must establish the
relevant lifetime information before a transfer can bypass normal removal,
and must honor it during boundary cleanup too. No default-scheduler contract
or borrowing runtime has been integrated. These audits are lifetime controls,
not timing benchmarks or proof of optimization for tracked reference inputs.

Current commands use the production bucket cleanup; the old `--reap` switch
has been removed. Earlier commands in this document describe older probe
revisions. The current normal-path and negative controls are:

```text
python -m temp_coroutine_design.probe_lifetimes shared --borrow --joined --debug
python -m temp_coroutine_design.probe_lifetimes shared --borrow --joined
python -m temp_coroutine_design.probe_lifetimes ideal --plain --borrow --joined
python -m temp_coroutine_design.probe_lifetimes borrowers --borrow --joined --repeat --mixed --abandon
python -m temp_coroutine_design.probe_lifetimes inner_abort --borrow --joined --debug
```

The final command intentionally fails its safety control; it must print 42
without recording a dead-buffer read before borrowing can be integrated.

### Guarded Borrowing Probe

The `--guarded` candidate fixes that inner-abort failure by recording possible
borrowers when a private region is created, before control can bypass its normal
removal. Both normal removal and `ReapRegions` consult the resulting record.
This is a replacement experiment for `--joined`, not an integrated runtime or
a change to the default handler list.

Consider `work` creating a buffer and invoking an outer observer. The observer
calls its continuation. Resumed `work` then invokes an inner nonresuming handler.
The inner handler's boundary cleanup must remove `work`'s dead regions, but the
outer observer still needs the buffer when its `.call()` returns. The candidate
detaches that buffer's region from the cleanup list and defers its removal until
the remaining observer finishes. The buffer does not become part of the long-lived
observer object's region.

#### Creation And Borrower Order

The probe maintains a thread-local capture counter. It advances when invoking
a resumable handler with reference inputs other than its receiver and supplied
continuation; implicit handler inputs count too. This is an ordering counter,
not elapsed time. A candidate private region records the counter at its logical
creation, including creation of a deferred region cell. Materializing the cell
later preserves that original number.

Each materialized candidate region stores a record of its incoming resumable
handler bindings and their parent chains. An entry contains a stable body-cell
pointer, its owning region handle, and that region's expected generation. Removal
checks the generation before dereferencing the cell. An active handler invocation
can protect the region only if it began after the region was created. An older
handler cannot have received a newly created private region as an input; explicit
storage into a caller-visible object remains governed by the existing region
relationships. This restriction prevents an old pending handler from retaining
every later unrelated temporary allocation.

The active invocations for an installation are ordered newest first. Looking at
the head suffices to determine whether any invocation is newer than the region.
This is conservative: a newer invocation at a possible binding may protect the
region even if that particular invocation did not receive it.

#### Deferral And Transfer

A region waits on one eligible invocation at a time. When that invocation retires,
the runtime checks all recorded bindings again. Another still-active handler can
take over the deferral, including a handler invoked after removal was originally
requested. When no eligible invocation remains, ordinary region removal frees
both the payload and its guard record.

This reuses one guard record across handoffs. The earlier joined scheme instead
subscribed to the handlers active at the first removal request. It missed later
borrowers and also retained later unrelated regions behind older invocations.
`lifetime_handoff.ptalk` and `lifetime_recent.ptalk` distinguish those cases.

There is no traversal of objects stored in a buffer, no native-frame inspection,
and no change to ordinary callable signatures. Registration occurs at candidate
region creation and tracked handler invocation. The cold removal path searches
the region's recorded handler bindings.

#### Abandoned Resumers

The stronger outer-abort control exposed another cleanup omission, also present
in the joined candidate. A handler can be suspended in `.call()` while a later
handler aborts past the entire installation. The suspended handler's saved caller
state was reclaimed, but its borrowing record stayed active until the queue died.

The guarded experiment registers a tracked handler's outstanding `.call()` with
the same cleanup bucket that the runtime uses for the resumed body's saved caller
state (`effect_body`'s route field). A normal return clears the registration.
`ReapToBoundary` retires registrations for the boundaries being abandoned as well
as the directly executing handler. This uses the existing logical boundary chain,
not a walk of machine frames, and creates no additional region. The common
no-active-record path skips the lookup.

An earlier version searched outward through parent boundaries. The nested-abort
control demonstrated why that was unsafe: an untracked inner handler could then
register the still-running outer handler as its resumer. Aborting the inner
installation incorrectly retired the outer handler and freed its buffer. The
intermediate exact-boundary match fixed that error but missed `.call()` inside
an ordinary local installation. `lifetime_call_scope.ptalk` reproduces the resulting
retention: one of two buffers survived an outer abort until the queue died.

The current candidate distinguishes handler invocations from ordinary
installations. It marks the low alignment bit of an invocation boundary's bucket
pointer. A shared `ProbeBoundaryBucket` getter strips the bit before bucket use;
region registration lists and region handles remain untagged. Resumable
invocations mark their existing boundary. Nonresuming invocations get a three-word
stack boundary which the existing abort cleanup also visits. No ordinary callable
entry or call is instrumented, and no native frame is examined.

Lookup now crosses ordinary installations, then stops at the first marked
invocation. It searches for that invocation's borrowing record. If the invocation
needs no borrowing record, lookup returns nothing rather than proceeding to an
outer handler. The nested control tests both resumable and nonresuming inner
handlers, including a retained inner continuation resumed through a nonresuming
handler. The outer handler must still read its buffer afterward.

#### Record Reuse

The initial candidate combined the capture bucket and borrowing record in one
80-byte allocation. They have different lifetimes. Retained state can still refer
to the capture bucket after its handler has returned, so recycling that combined
allocation would let old state refer to a later invocation.

The prototype separated a stable 16-byte capture bucket from a 96-byte
borrowing record. Records are pooled in their effect body's region. Their cleanup
registration remains in that region while pooled; the ordinary bucket-list link
is never overwritten. The pool reuses a detached record's otherwise unused global
list link. Its head fits in the remaining eight bytes of the already-80-byte region
header, so the header does not grow again.

Retirement unlinks the record from both active lists, detaches its waiting list,
and makes the record reusable before processing the detached waits. Processing
waits can free regions, so it must not subsequently dereference the retired record.
The stable capture bucket is neither reused nor repurposed. Cleanup recognizes
both the capture bucket and the record's own registration, covering removal of
either containing region. A reused record is attached to its new body, given a
new capture counter, and initialized with empty waiting and resume-route fields.

`lifetime_reuse.ptalk` runs 32 sequential invocations and then two overlapping
invocations through one persistent queue. In debug and release it allocates two
borrowing records and reuses them 32 times; all 34 payload buffers are dead at the
final check. The sequential values are 0 through 31, followed by overlapping values
42 and 43, so the required sum is 581. Distinct values check that one active
invocation's input does not replace another's. This establishes reuse at the
tested maximum concurrency of two,
including reuse across different installations in the same region. The existing
stable capture buckets, body cells, and continuation state are not covered by that
bound. In particular, their allocation region can still accumulate capture
buckets until region removal. The test does not assert flat total scheduler memory.

#### Optimization Work

Initially, inlining all guard construction and removal logic prevented the ideal
control from optimizing. The candidate now keeps region creation and registration
inside an opaque, allocation-annotated helper and outlines the search at removal.
The annotation uses the existing region allocation family and memory effects.
Normal removal also compares the current capture counter with the region's birth
counter: if unchanged, no tracked handler could have borrowed it, so the original
direct removal applies.

The resumer registration initially regressed the ideal control again. Initializing
the active-record list inside the non-inlined startup helper did not expose its
empty value in `main`. The probe instead emits an always-inlined initialization
directly after main's startup call. A small wrapper checks the list before calling
the outlined search. The generated-main initialization is currently inserted by
the probe before LTO; an integration would emit it with the existing startup code.
There is no post-LTO rewrite, internalization, or changed optimizer setting.

The standalone probe's `printf` declaration also needed the same memory attributes
as the production declaration. Its unannotated duplicate had weakened the linked
declaration and blocked counter-load forwarding. New probe globals and helpers
use hidden linkage so the existing extraction/linking pipeline retains referenced
definitions. The compiler's pruning command is unchanged.

The ideal immediate-resumption control folds to 43 without allocation, region,
snapshot-copy, unwind-init, or borrowing-helper calls. The unused-handler and plain
buffer-call controls check the same exclusions. These are uninstrumented builds:
the lifetime auditor deliberately publishes allocation addresses and changes
memory effects, so audited builds are not suitable evidence for elimination.
The candidate still leaves one null store to its borrower-list TLS at startup in
these three controls. The assertions check elimination of the calls, not identical
IR or complete removal of that initialization.

The small-buffer mutation control additionally makes a handler read a buffer after
resumed code changes it from 42 to 43. It has outlined-call controls and an explicitly
inlined control that verifies the handler's read is present in optimized `main`.
The buffer remains region-allocated in the inspected builds. Passing this control
does not establish elimination of the bookkeeping for tracked reference inputs.

#### Representation Costs And Limits

The initial candidate used the following layouts. The integrated representation
below subsequently packs the bucket prefix without changing its lifetime.

| Record | Existing | Guarded candidate |
| --- | ---: | ---: |
| Region header, including payload alignment | 64 bytes | 80 bytes |
| Stable handler body cell | 8 bytes | 16 bytes |
| Effect body | 128 bytes | 136 bytes |
| Stable heap bucket for a tracked invocation | 16 bytes | 16 bytes |
| Reusable borrowing record | absent | 96 bytes per peak active invocation |
| Private-region guard | absent | 32 + 24 per recorded binding bytes |

An unmaterialized candidate uses a 32-byte stack specification plus its binding
pointer array. Its destination pointer is tagged to distinguish that specification
from an ordinary cleanup bucket. Materialization copies the persistent information
into the region; it does not keep the stack specification alive.

The 96-byte record allocation includes padding for its 88-byte structure; other
variable sizes are rounded by the allocator. The region guard dies with its
payload. Retired borrowing records are reused within their region, which retains
its high-water allocation until removal. Stable capture buckets still remain
allocated until their regions die. The capture counter, like the existing
generation counters, uses 64-bit ordering without a wraparound protocol. No timing
or total peak-memory benchmark has established the cost of this candidate, and
the full production test suite has not been rerun for a probe-only change. The
existing stdlib cache is reused.

#### Running The Controls

All commands below use the region backend and the existing stdlib cache. Add
`--debug` to the lifetime controls to check debug code generation as well.
The audits check when each buffer is live, reject reads after region removal,
and require zero final live regions and an intact allocator free list.

```text
python -m temp_coroutine_design.probe_lifetimes inner_abort --borrow --guarded
python -m temp_coroutine_design.probe_lifetimes nested_abort --borrow --guarded
python -m temp_coroutine_design.probe_lifetimes nested_abort --borrow --guarded --method
python -m temp_coroutine_design.probe_lifetimes call_scope --borrow --guarded --repeat
python -m temp_coroutine_design.probe_lifetimes shared --borrow --guarded
python -m temp_coroutine_design.probe_lifetimes recent --borrow --guarded
python -m temp_coroutine_design.probe_lifetimes handoff --borrow --guarded
python -m temp_coroutine_design.probe_lifetimes borrowers --borrow --guarded --repeat --mixed --abandon
python -m temp_coroutine_design.probe_lifetimes borrowers --borrow --guarded --repeat --queued
python -m temp_coroutine_design.probe_lifetimes abort --borrow --guarded --repeat
python -m temp_coroutine_design.probe_lifetimes reuse --borrow --guarded
```

Release optimization controls and the uninstrumented mutation control:

```text
python -m temp_coroutine_design.probe_lifetimes ideal --borrow --guarded --plain
python -m temp_coroutine_design.probe_lifetimes idle --borrow --guarded --plain
python -m temp_coroutine_design.probe_lifetimes quiet --borrow --guarded --plain
python -m temp_coroutine_design.probe_lifetimes mutation --borrow --guarded --plain --outline work --outline-method Observer.observe
python -m temp_coroutine_design.probe_lifetimes mutation --borrow --guarded --plain --inline work --inline-method Observer.observe
python -m temp_coroutine_design.probe_lifetimes mutation --borrow --guarded --plain --debug
```

Forcing inlining in these controls is a probe option, not a compiler-setting
change. The mutation control explicitly checks that `probe_read` appears in
optimized `main` for the fully inlined variant; merely annotating a method as
alwaysinline does not prove an indirect call to it was resolved and inlined.

The earlier exact-boundary candidate passed eight audited cases in debug and
release (16 runs), the three strict release optimization controls, and the mutation
controls. The invocation markers and reusable records add the local-installation,
nonresuming-inner-handler, and repeated-reuse checks above. The pool counters are
present only in audited builds. The strict optimization check now rejects any
remaining `Probe*` or `probe_*` helper call, including the new pool and boundary
helpers. No production source, optimizer setting, stdlib annotation, or test limit
was changed for this experiment, and the stdlib was not rebuilt.

The current marked-boundary/pool candidate passes 22 audited debug/release runs:
the eight prior controls, plus calls beneath local installations, a nonresuming
inner handler resuming a retained continuation, and repeated record reuse. Every
audited run ends with zero live regions and an intact free list. The final
no-argument helper form of the nested control passes both modes, checking that
ordinary calls need no additional bookkeeping. All three strict release
optimization controls and the three mutation variants pass as well. Python and
PaulTalk style lint pass. Total scheduler memory and runtime overhead have not
been benchmarked at this probe stage. The integration is described below.

## Production Borrowing

The guarded candidate is integrated in `scope.py`, `AST.py`,
`data_files/borrow_runtime.ll`, and the region/effect runtimes. The default handler
requirements are now `err : ErrHandler` and `sched : Scheduler`. Main installs an
error handler and a `BlockingScheduler`; `uses()` omits these requirements and
`uses also (...)` extends them. `Selector.await()` provides the first scheduler-aware
readiness path. Ordinary callable signatures, continuation delimitation, and the
one-shot rule are unchanged.

Handler-declared continuation relationships are part of a callable's effective
`uses` contract, including when it declares `no_alias`. This applies equally to
functions, methods, overrides, and annotated function types. It permits the
handler's advertised retention of the implicit continuation, not retention of
ordinary arguments. For example, `Selector.await()` explicitly advertises
`sched holds self`, because the scheduler interface permits storing the poll
object as well as its continuation. Function-value region checks remain enabled
for explicitly annotated function types.

Program-root bindings use the incoming-handler treatment for temporary capture
data. Treating them as escaping local installations kept later allocations live
until root exit, where an older restored stack image could hide their removal
cells. Explicitly installed local handlers retain their existing capture facts.

The resumable scheduler root uses a null installation IP to denote program
completion. It still records the stack bounds needed by a captured continuation,
but does not save a return point solely to jump past main. A handler returning to
that root completes reclamation and exits; a resumed body first returns to its
resuming handler as usual. Copied root bindings installed inside a coroutine use
ordinary local return points. The terminal error root skips resumable-body
queries during normal cleanup because it cannot have such a body.

The borrowing counter has an alias type under active-frame state, so resume
fences still invalidate it. Allocation and reclamation access a separate data
memory category and do not advance that counter. Empty reader lists need no heap
guard. Tagged deferred destinations use a GEP and ptrmask to preserve pointer
provenance. These changes preserve mutable handler fields and do not change the
optimizer pipeline or inlining threshold.

An unused resumable root used to lose its body-cell lookup only late in LTO.
Dead-store elimination then removed the installation, but its now-redundant TLS
restores survived. `EffectEnterRoot` now snapshots `borrow_epoch` in the existing
capture word, which a program root does not need for saving an instruction
pointer. `EffectFinishRoot` compares that snapshot with the current clock and
passes **the equality comparison** to `llvm.is.constant.i1`. Only a comparison
proved true bypasses the body-cell lookup; otherwise the original `EffectFinish`
path remains. There is no runtime equality test or new counter increment.

The clock value alone is not the proof. Resumption's active-frame write fence
invalidates LLVM's knowledge of that clock, including on bump and GC, where no
borrowing records are allocated. The clock is therefore defined in the common
coroutine runtime, while its existing updates remain in the borrowing runtime.
Comparing the current return-environment pointer instead would be insufficient:
an inner installation can restore an older pointer after an outer continuation
has resumed. Function-created jobs and ordinary installations keep their normal
completion path.

Program-root epilogues also omit the reload fences used after local
installations: a root has no saved return point that jumps past its body into
that epilogue. Nested installations still repair their own state, and completing
a resumed root body returns to its resumer instead of falling through here.
Terminal aborts share `effect_exit`, which reaps the remaining enclosing roots,
rather than inlining another copy of program-exit cleanup into each handler.

Reclamation calls describe access to published data, including body cells and
borrowing records, without claiming access to fixed installation identities.
Mutable user fields and body cells remain mutable. No ordinary function ABI,
context size, inlining threshold, pass order, or pruning command changes.

These changes recover the strict hello-world, optimization, and nonresuming
handler codegen checks without raising their limits. The broader codegen suite
still has failures involving resumable handlers, function-created jobs, and
hash callbacks; complete optimization recovery for the default scheduler is
unfinished. Runtime/lifetime checks and uninstrumented codegen checks are kept
separate so passing the former does not conceal those regressions.

### What The Compiler Separates

An incoming handler may temporarily need a function's private buffer after
resuming its continuation. That does not necessarily mean the persistent handler
object stores the buffer. Automatically adding that storage relationship makes
completed calls retain their temporary allocations in the handler's region.

`Captures` records each possible capture's input names and whether it uses a
locally installed handler. Backward liveness still computes the live values at
capture. Local installations keep those capture relationships: a continuation
escaping a local installation must retain its live data. For incoming handlers,
the compiler omits the automatic persistent-input relationships and marks the
private input regions for guarded removal instead. Input sets accumulate across
calls sharing a continuation region; a later call cannot replace an earlier
call's inputs.

Written region relationships remain in force. In particular, storing a buffer
into a caller-visible object still requires the corresponding contract, and
`no_alias` still prevents such newly advertised relationships. Declared handler
method contracts supply any retention of the continuation in the handler's
storage. This projection uses the handler interface, not a specially named
`sched` slot. Merely having a `uses` clause does not instrument an ordinary call
with runtime registration.

### Registration And Reclamation

A guarded region records candidate incoming resumable bindings and their parent
chains. Each entry carries a stable body-cell address, its owning region handle,
and its generation. The guard checks the generation before dereferencing the
cell. A logical creation counter prevents an older handler invocation from
protecting unrelated regions created after it began.

A tracked invocation registers through `BorrowStart` before saving its return
point. Explicit reference inputs require tracking. Implicit handler inputs
require it when their values are potentially temporary. Program-root handler
values live until main exits, including the resumable default scheduler.
`EffectEnterRoot` records that lifetime independently of the control context;
copied root bindings preserve it when assigned fresh coroutine-local contexts.
This avoids temporary borrowing records for root values without inspecting the
handler method's body or assuming it never allocates.

Normal removal and boundary cleanup both consult the guard. If a possible reader
is active, the region is detached from its original cleanup bucket and placed on
that invocation's waiting list. When the invocation returns or is abandoned,
its waiting regions are checked against **all** recorded bindings again. Another
handler can take over the wait, including one invoked after removal was first
requested. Only when no eligible reader remains is the region freed. This avoids
choosing one scheduler as the permanent owner of every temporary input.

`BorrowEnter` records where a handler's outstanding `.call()` will return.
`BorrowExit` clears that record on normal return. An abort uses the logical
region-boundary chain to retire abandoned handlers. A handler suspended inside
`.call()` must remain registered when a retained continuation can return through
it. No ordinary function cleanup stack or native-frame walk is introduced.

The production marker uses low bits of a boundary's **parent link**, rather
than its bucket pointer as in the probe. The four values identify a capturable
installation (0), an untracked invocation (1), an installation with no body cell
(2), and a tracked invocation (3). Bucket pointers and
published boundary pointers remain untagged. Parent traversal strips the flags;
loads of published boundary pointers advertise their record alignment. Lookup
crosses ordinary installations but stops at the nearest invocation, even if that
invocation has no borrowing record. This prevents an untracked inner handler from
incorrectly registering the outer handler as its resumer. Nonresuming invocations
use a three-word stack marker, which existing abort cleanup visits.

Bit 2 additionally marks an invocation whose contract permits retaining its
continuation. Its third word, otherwise the local cleanup-list head, holds the
body pointer; retaining invocations already use a separate stable bucket. This
does not enlarge the marker or publish body pointers for nonretaining calls.

### Retention Across Abort

A handler can store its continuation and invoke an outer nonresuming handler.
That bypasses `EffectReturned`, where an unconsumed continuation is normally
saved. Before discarding the frames, the abort walk finds retaining invocation
markers and parks their still-resident bodies. It also preserves the cleanup
records from each captured source point through its installation. Those records
cover both program regions and runtime return images: freeing a return image can
break a later resume even when all program objects are still live.

The current handler's own invocation is abandoned and cleaned normally. Its
captured source is preserved. The walk counts the protected records along the
existing chain; another retained capture can extend that span. It neither walks
native frames nor copies a larger stack range. Preserved regions remain in their
stable buckets for normal removal on resumption or cleanup with their owning
region if the continuation is discarded. Suspended handlers in that span keep
their borrowing records and therefore keep their temporary inputs alive.

An already-resumed body has no resident-flag pointer and is not parked again.
Normal returns keep the existing parking path. The deeper abort walk is shared
by region, bump, and GC runtimes, since preserving control state is necessary
even for allocators that do no boundary reclamation.

### Boundary Storage

Only installations with body cells can be continuation-return destinations.
`ReapBoundary` therefore needs a borrower search only for tags 0 and 3. A
nonresuming handler's normal return closes its invocation marker before
`EffectAbort` transfers to the installation. Normal method removals have already
freed or detached the invocation's local regions, so this close only pops the
marker. An abort inside the method still reaps it through the chain. Cleanup handles the current
installation directly and keeps the deeper-chain walk outlined. This exposes
empty local buckets to LLVM without weakening cleanup for nested transfers.

An installation that can capture uses a region-allocated cleanup bucket even
when its continuation does not escape. Its boundary record can stay on the stack,
but the mutable list head must survive restoration of older stack bytes. Keeping
that head on the stack let an earlier snapshot restore a region that had already
been removed to the cleanup list, causing repeated removal and a hang. The stable
bucket prevents that rollback; it does not move program locals off the stack.

The two-word boundary record is separate from the handler binding, and the
do-block allocates both on its stack. A chain walk consequently reaches only
cleanup links, rather than an allocation also containing the handler value and
body-cell pointer. That distinction matters to LLVM's escape analysis. Allocating
the record inside the entry helper would give it the helper's shorter lifetime;
the private entry API therefore receives caller-provided storage. The binding
has six pointers (48 bytes), including its boundary pointer; the boundary adds
16 bytes. Ordinary callable signatures are unchanged.

### Storage And Optimization

The integrated sizes retain most guarded-candidate sizes in the table above: an
80-byte region header, 16-byte stable body cell, 136-byte effect body, a stable
8-byte capture bucket, a pooled 80-byte borrowing record, and a guard of
`32 + 24 * binding_count` bytes. The region handle in a fat pointer remains
32 bits. Unmaterialized guarded cells use a 32-byte stack specification and a
binding-pointer array; materialization copies the information into the region.

A bucket contains two i32 values: the first registered region's ID and the next
bucket's offset from the containing region header. Offsets use eight-byte units,
so the 32-bit offset covers 32 GiB, including the allocator's 5 GiB reservation.
The region header's existing registry word packs its head index and one unused
half-allocation index. Small buckets take alternating halves of a sixteen-byte
allocation; ordinary allocation alignment and the header size are unchanged.
The reserved half is zeroed when the pair is allocated and is never returned
twice. Larger borrowing records use normal aligned allocations and preserve any
reserved half while registering themselves in the same list.

The inline bucket wrapper still writes its four-byte head as zero. Although the
allocator already guarantees this, making the empty head visible outside the
opaque allocation helper is necessary for empty cleanup and region-pair elision.
Reclamation reconstructs bucket addresses from the containing region and offset,
and reconstructs registered region handles through the existing `GetRegion` API.

Retired borrowing records are reusable, but their capture buckets are not: saved
continuations can still refer to those buckets. Consequently record reuse bounds
record allocation by overlapping invocations within a region; it does not bound
all scheduler storage. Guard metadata dies with its payload region.

Capture-input collection uses each call's existing `needs_cont` classification.
Sharing a continuation region name with a capturing call does not make another
call capturing. For example, an iterator's noncapturing `next()` in a loop that
invokes a scheduler must not register the iterator as an input of that
suspension. Doing so kept four guarded range/iterator regions per job after LLVM
had removed the objects themselves. Functions, methods, and function-value calls
all apply this gate; actual handler invocations still record their supplied
continuation's inputs separately. Ordinary contract relationships are unchanged.

Guarded region creation records the handle in a separate, initially null cleanup
slot through `CreateTrackedRegionInternal` or deferred `CreateCellRegion`.
Program operations use the returned handle; removal reads the cleanup slot. If
LLVM eliminates an empty region allocation, that slot stays null and the visible
null check eliminates removal too. This avoids tying the allocated handle to a
conditional removal that would prevent allocation elimination.

A surviving guarded region goes through `TryRemoveRegion`, which checks its
actual retention count. The former birth-counter comparison, idle-binding scan,
and removal-function table are unnecessary for empty-region elision with this
representation and have been removed. In the hashmap codegen control, this takes
`resize` below the existing inlining threshold soon enough for heap-to-stack
promotion and callback specialization. No inlining threshold or pass order is
changed. Generated effectful `main` still initializes the active borrower list
visibly; that can leave one null TLS store after helper calls disappear.

The untracked-invocation flag lets an inlined `.call()` avoid looking through the
global borrower list. The coroutine's progress is loaded before that lookup,
so it cannot obscure the known first-call state. Runtime code reads the region
through `EffectRegion`, an always-inlined accessor; Python lowering no longer
duplicates the effect-body prefix merely to retrieve this field. These are
representation choices for preserving existing optimization, not new language
contracts or invariance claims.

A function-backed job gives captured handlers new control contexts. That does
not shorten the lifetime of a value captured from a terminal root. The saved
handler record carries this root-origin fact in its existing padding, and the
reinstalled binding carries a temporary-value bit in its parent link. Both
records remain 48 bytes. `EffectParent` masks the bit; `BorrowBinding` reads it.
Consequently a copied default error handler does not trigger borrowing records
merely because its job-local control context is nonnull. Locally supplied
handler values still require protection. The public `EffectEnter` signature is
unchanged; it and job reinstallation share an always-inlined initializer that
sets the value-lifetime bit separately from the control context.

`EffectContinue` refreshes the body's saved frame pointer from `localaddress`
when execution resumes in that frame. Keeping that fact explicit also avoids
a lost optimization when LLVM combines the adjacent saved frame/IP fields into
vectors and cannot simplify the later frame-identity comparison. The different-
frame spill remains required and is unchanged.

The capture record is one pointer-sized stack word. `save_effect_ip` first reads
the saved instruction pointer from that word and clears it with the existing
volatile null store. Once the handler starts, the first byte serves as its
"was resumed" flag. A successful `.call()` marks that byte only after the body
has resumed, so it cannot corrupt the instruction-pointer test for that one-shot
suspension. Parked snapshots retain the cleared word. `effect_park` clears the
body's resident-flag pointer after saving the snapshot; the required register
spill stays in its caller. This removes a separate flag field and initialization
and keeps parking's state update with parking.

These small reductions matter before the first inlining round finishes. In the
typed-input fixture, late inlining left an already-selected stack-copy path in
place. The reduced wrapper fits the existing threshold, allowing the original
constant-progress test to remove that copy. No threshold, pass order, or
constant-progress safety condition is changed.

Bump and GC link no-op borrowing functions. They still use the boundary markers
needed by effect control flow, but do not allocate guards or borrowing records.
The compiler cache version changes because generated calls to the private
`EffectCapture` and `EffectReturned` runtime APIs gain a tracking flag. This does
not change the ABI of ordinary PaulTalk methods or functions. `EffectEnter` also
receives the separate boundary storage. Cached stdlib code that calls that entry
must be regenerated along with generated application code.

### Memory Visibility

Keeping an input region alive does not tell LLVM that resumed code can change
its contents. An uninstrumented bump build exposed this distinction: a handler
called its continuation and then read a buffer. The resumed body wrote 43, but
LLVM folded the handler's read to the earlier 42 and deleted the store of 43.
The buffer's address still appeared private to the surrounding function, so a
general memory clobber with no pointer operand did not cover it.

`EffectPublish` exposes reference arguments at a resumable invocation. It uses
the existing empty-assembly memory-marker technique, with an address operand
that may be captured. There is no runtime pointer table or additional ordinary
call argument. Publication models address retention as an inaccessible-memory
write; it does not claim that the marker itself writes program objects or
ordinary globals. Existing `EffectMemory` reload markers retain `nocapture`, as do
allocator APIs; only this separate publication marker permits capture.

Implicit handler arguments need the same visibility. `handler_reference`
publishes a handler's data when source code actually reads that handler value.
Merely forwarding its binding through a `uses` frame does not publish it. The
compiler remembers the data address for that installation, avoids publishing it
again at an invocation, and discards that cached address when a nested
installation shadows the channel. Obtaining a region handle internally still
uses `handler_value` without adding a publication marker.

The invocation's reference arguments have fixed identities even if resumed code
reassigns the variables used to pass them. Their data addresses are therefore
computed once and reused for the reload markers after resumption. This is
argument handling, not a scan of live locals or instrumentation of ordinary
calls. Resumption through a helper function works with the same mechanism.

A statically known zero-byte allocation is published as null. The check uses
`llvm.objectsize` with dynamic evaluation disabled: it folds to a size or the
unknown sentinel, and adds no runtime size query or conditional branch. Unknown
sizes remain exposed. This prevents empty handler objects from acquiring an
artificial escape that would keep their allocation and region alive.

Nonempty shared inputs can remain heap allocated where earlier incorrect IR
promoted or removed them. The original small mutation example retains its
4-byte observer and 12-byte buffer allocation. No claim of allocation-free
execution is made for that case. The established empty-handler, typed-input,
constant-folding, and copy-elision controls retain their limits.

The extra marker also exposed an early-inlining boundary in the typed-input
control. Capture progress is always even and saturates at the last even i64
value. Expressing its update as `umin(progress, UINT64_MAX - 3) + 2` preserves
that rule with one fewer IR instruction. The control again inlines at cost 995
under the unchanged threshold of 1000; no inlining setting or pass order changes.

### Language Controls

The production tests use the existing runtime-check harness, with `BorrowChecks`
adding allocation-generation auditing, read-after-removal detection, and record
pool counters. The runtime logic under test is the production implementation,
not a probe replacement. Diagnostic instrumentation changes memory effects, so
separate uninstrumented codegen tests establish optimization.

`test_borrowing` checks local installations, resumable and nonresuming inner
handlers, two independent readers with a late handoff, and rejection of an old
invocation as a reader of newer temporary storage. It checks intermediate buffer
lifetimes, final zero live regions, and allocator free-list integrity in debug
and release. The uninstrumented mutation case covers a direct buffer input,
a buffer reached through an object field, the handler receiver, and an implicit
handler argument. It resumes through an ordinary helper and checks the writes
made during `.call()`. It also returns a buffer after an immediate suspension
through an incoming handler under `no_alias`. That return
case previously expected rejection for `cont holds ret`; permanent capture facts
for outgoing suspensions are precisely what this integration removes. Local
escaping-capture and explicit-storage rejection controls remain in the suite.
`test_borrow_reuse` requires
the sum 581, exactly two fresh records
and 32 reuses, and all 34 payloads dead before final cleanup.

`test_borrow_elision` checks unused, ordinary-call, immediate-resumption, and
range-loop cases: each prints a folded 43 with no remaining allocation, region, snapshot,
spill, or borrowing-helper calls. Existing handler, coroutine, hash-specialization,
hello-world, and optimization-fixture codegen checks retain their limits.

```text
python tests.py tests.CompilerTests.test_borrowing tests.CompilerTests.test_borrow_reuse --build-dir temp_build
python tests.py tests.CompilerCodegenQualityTests --build-dir temp_build
```

The lifetime tests also run with `--backend bump` or `--backend gc`; intermediate
region-removal assertions apply only to the region backend. Passing these checks
does not measure allocator throughput or total scheduler peak memory.

The existing queue diagnostic also requires zero borrowing records for captured
root handlers. The resuming local-handler binding diagnostic requires a nonzero
record count. These checks reuse the existing compilations and distinguish
preserving root lifetime from incorrectly exempting every copied handler.
