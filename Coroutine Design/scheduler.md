# Deferred Function Continuations

> **Historical experiment.** See [QueueScheduler](../lib/queue_scheduler.ptalk) and [EventLoop](../lib/io/loop.ptalk) for the library implementations.
> See the [current coroutine guide](README.md).

This document covers the native LLVM scheduler probes and the subsequent
`Coro{function}` integration. Both construct an unstarted function-backed
continuation and use the existing returning effect machinery for later
suspensions. The measured target is Windows x86-64 with the existing native ABI.
The original LLVM experiments and the later compiler-generated measurements
are reported separately below.

## Compiler Integration

`Coro{function, arg1, arg2}` and `Coro.new(function, arg1, arg2)` accept
void-returning functions with ordinary arguments. Arguments are evaluated once
at construction and stored by value: scalar values are snapshots, while object
and buffer values retain references to the existing storage. The first call
passes those saved values to the function. Zero-argument construction remains
supported. This does not add lexical closures or bound method references.

Construction selects the function's declared `uses`
handlers, copies their value representations and forwarding chains into the
coroutine's region, and records the function. It neither executes that function
nor records any native stack addresses. Handler objects themselves remain
shared and mutable; copying their references does not copy their contents.

Installing an inner handler adds `inner holds outer` to the region graph.
Constructing a coroutine adds `coro holds handler` for each captured handler and
`coro holds argument` for each reference-valued argument. It applies the function's
region contract with the parameter names mapped to the supplied arguments and
`cont` mapped to the coroutine.
Consequently a factory can advertise `ret holds handler`; the caller's existing
graph keeps that handler's forwarding parents live transitively. No separately
named environment region is required. Installing the same object over several
parents conservatively retains all those parents, while each constructed
coroutine preserves its own runtime forwarding chain.

Parent retention must also survive an ordinary callable boundary. A helper can
construct a job using an incoming handler whose parent chain is known only to
its caller. The caller applies those parents' continuation-retention contracts
when passing the locally installed binding through a callable. The copied
bindings use the job's region, so a parent retaining its own suspension can keep
the job alive even when the inner handler never explicitly stores its supplied
continuation. Outlining construction into a helper does not remove this
obligation or make an otherwise invalid `no_alias` contract valid.

Handler-method contracts can also explicitly retain the supplied continuation
through another required handler. Contract projection preserves those named
requirements alongside `self` and the supplied continuation. When the invoked
handler's own channel is required by its method, it maps to the previous binding,
matching the runtime's handler-frame selection.

The runtime descriptor has an `%effect_body` prefix, an invocation adapter, a
startup adapter, and the saved handler chain. A typed record after this header
stores the function pointer and bound arguments in the same allocation.
`EffectNewBound` reserves that trailing storage, and `EffectArgs` exposes its
address without duplicating the runtime header layout in xDSL. A generated
`_coro_entry_...` adapter loads the record and calls the original function with
its normal ABI. LLVM computes field offsets and size; loads and stores use
alignment 1 because a vector argument can require stronger alignment than the
region allocator supplies. The existing zero-argument `EffectNew` entry uses
the same representation with a shared adapter. Ordinary function signatures,
handler binding, and native-stack placement do not change.

Progress `-3` identifies an
unstarted descriptor; ordinary suspensions have even progress, and `-1` means
finished. This avoids using a null stack address as the first-call discriminator.
Each `%effect_handler` node contains the next node, its destination TLS slot
index, and the handler's fat pointer. These are binding identities, tagged like
the existing immutable installation identities; the handler object's data is
not marked immutable.

The startup adapter allocates a native pointer table whose length comes from
the function type's `uses` list. It only supplies this fixed-size storage to
`EffectStart`; it does not clone the user's function or change its native ABI.
Fresh handler installations have native contexts, value copies, and output
region cells. These records must not be embedded in the descriptor and published
through TLS: doing that exposed its control storage and prevented allocation
elimination in the direct-call case.

Captured parent chains are installed outside-in on first call. Each installation
has its own exit context, but every suspension's saved upper bound includes the
outer job-entry frame, including the handler table and all parent installations.
An inner helper's return address alone is too low: restoring that smaller range
would leave its pointers to older installation records dangling after the first
call returned. Returning from the supplied function closes these fresh scopes.
Subsequent queued handles use the ordinary capture/resume runtime.

For a statically known first call, the startup adapter can inline. Opaque startup
and nonresident resumption use the same outlined `effect_dispatch` frame. Startup
calls the adapter with a non-tail, non-inlined call; later calls inline the
nonresident `effect_call` path inside that dispatcher. Keeping the slow path in
this runtime helper matters: inlining it at every source `.call()` site increased
ordinary-function inlining costs and regressed five existing codegen checks.
The shared dispatcher recovered all ten checks without changing their limits.

The dispatcher has native storage for an active record and a 40-byte resumer
image. `effect_record` selects it only when the saved upper bound is no greater
than SP+32 and both native records start above that bound. The image covers the
overlapping Win64 home area plus the recovery return word at SP-8. This is a
checked capacity, not an assumption about arbitrary frame sizes. When the overlap
is confined to the outgoing argument home area, no resumer backup is needed:
callees may overwrite those bytes under the ABI. The target link supplies 32 bytes
for x86-64 Windows and conservatively zero for other targets. This does not shorten
the suspended job's snapshot. Larger overlaps keep the existing region-backed
backup. Only a region-backed record is removed
after resumption; a local record borrows the job's valid region handle and needs
no snapshot allocation. An image pointer alone does not establish that a backup
exists: restoration also checks that a range was actually displaced.

The active record itself is outside the restored range, so it needs no repair
after copying. The body may still have been promoted into a copied stack frame;
its repair remains necessary. Local active records initialize only backup absence
up front: the caller context and snapshot fields are written before their uses.

[coro_new.ptalk](../test_modules/cases/codegen/coro_new.ptalk) is the direct-call optimization fixture. Its print
operations use the existing `printf` memory contract. The functional tests also
use an opaque external `putchar`, for which LLVM must conservatively retain more
state. Tests cover deferred execution, construction-time selection, forwarding
after factory scopes exit, reusing one handler over different parents, and a
round-robin scheduler using `CircleQueue[Coro]`. Bound-argument tests also cover
creator-frame exit, reference mutation, scalar widening, nullable values,
`Any` boxing, wide tuples, function values, nested coroutine arguments, and a
buffer used after its starting function returns. The codegen test adds bound
scalar and buffer arguments, constructed within the handler installation and
used after suspension. It requires the result to fold to a constant, with the
buffer, argument record, and adapter eliminated. A caller buffer created outside
the installation still leaves region cleanup operations in the control probes,
including the ordinary-call control; this change does not fix that limitation.

The integrated direct-call fixture produces a 36 KiB release executable with
region, bump, and GC allocation. Its optimized `main` has no allocation,
region creation/removal, snapshot-copy, or broad register-spill calls. Both
printed integers are constants. Native contexts, capture instructions, and
jumps remain: this result does not reduce execution to two print calls.
The existing codegen limits, optimization passes, and inlining threshold are
unchanged.

## Language-Suite Diagnostics

`CompilerTestCase.check_runtime` runs a source program using test-only copies of
the runtime. It records job saves/restores, resumer saves/restores, same-frame
native saves/restores, the bytes copied in each category, resumer region
creations, and snapshot-buffer allocation counts and requested bytes. These are
stack-image measurements; small control-record copies are not counted separately.

The region backend also audits the free list after program exit. Selected cases
must reclaim every created region; bounded traversal detects a free-list cycle
instead of hanging. This is appropriate for cases with no deliberately retained
global objects. Bump and GC runs retain the copy checks but do not claim to audit
region reclamation.

The harness preserves normal compilation and runtime execution as separate
controls. `full_copy=True` disables constant-progress copy elision, forcing the
same-frame native image when that path is reached. Counter writes deliberately
make the diagnostic runtime observable; narrower ordinary-call memory effects
are removed only from those generated test copies. Intrinsic and assembly memory
effects are preserved. Production attributes are unchanged. Instrumentation can
change frame sizes and inlining, so its executable is not a timing benchmark or
a replacement for the uninstrumented codegen tests.

Reports are written to `temp_build/_runtime_checks/<case>_<mode>_<backend>.json`;
forced-copy reports have a `_copy` suffix. The runtime copies live in the same
directory and do not invalidate the stdlib cache. The fast suite covers the
small queue and retained/abandoned continuations; `test_coro_schedule` is a stress
case with changing recursive depths, repeated queue wraparound, handler buffer
mutation, and a job that completes without suspending.

### Compiler-Generated Measurements

These region-backend measurements compare the original outlined-resume path
with shared dispatch and checked native backups. Saved and restored resumer byte
totals are equal; each table entry gives one direction.

| Source case | Mode | Resumptions | Resumer bytes before | After | Temporary regions before | After |
|---|---|---:|---:|---:|---:|---:|
| `test_coro_queue` | Debug | 5 | 3,000 | 200 | 5 | 0 |
| `test_coro_queue` | Release | 5 | 2,600 | 200 | 5 | 0 |
| `test_coro_schedule` | Debug | 21 | 12,600 | 840 | 21 | 0 |
| `test_coro_schedule` | Release | 21 | 10,920 | 840 | 21 | 0 |

The job snapshots themselves are unchanged: the small queue copies 14,000 bytes
each way in debug and 8,576 in release; the recursive case copies 154,784 and
80,496 respectively. The small queue needs two reusable snapshot buffers. The
recursive case allocates seven as its two jobs reach successively greater stack
depths, then reuses their capacity. All regions are reclaimed in both cases.
The queued recursive case's workload buffers remain heap allocated; it does not
by itself establish coverage of heap-to-stack promotion.

## Bounded IO Batch Probe

The working arrangement is now implemented in `lib/queue_scheduler.ptalk` and
`lib/io/loop.ptalk`. Their `run(work, inputs, limit)` overload shares filling and
draining through a private progress object. `EventLoop` creates fresh queues
over one shared `Port`, including its closed state and poll count. The active
memory checks import this library API; `artifacts/loop_batch/service.ptalk` is
the historical prototype described below. See `lib/io/README.md` for API behavior
and `artifacts/library_batches` for the integrated benchmark and allocation audit.

The historical `artifacts/loop_batch/service.ptalk` prototype tested a persistent
native event port and fresh ready/waiting queues for each batch. Clients call
`service.run(work, inputs, limit)`. Jobs construct their own sockets and buffers;
the caller does not construct continuations or install per-job argument handlers.

The batch worker explicitly declares `uses (err : ErrHandler)`. It installs
itself as `sched` while filling the batch, then again while draining it. There
is no incoming `sched` in this method, so this installation has no forwarding
parent. This uses the existing handler rules: it does not change how `Coro`
captures handlers, suppress parent retention in the checker, or require the
caller's scheduler to be blocking. The yielding-buffer control installs a
persistent `QueueScheduler` outside the service calls.

Draining must run after the filling scope exits: an input iterator can itself
suspend while producing an item. Keeping both operations inside one `do` skipped
the drain in that case. The batch stores its submitted-job count as a field so
the suspended producer can update it when the dispatcher resumes it. The debug
`source.ptalk` control now executes all three jobs and reports the correct count;
its separate flat-memory assertion still fails as described below.

The queued jobs hold the batch scheduler, and its ready queue holds the jobs.
That cycle is confined to the local batch. The public service retains its
native port but never stores the batch queue. Ordinary region removal therefore
reclaims the queue, continuation records, saved stacks, and private job data
after the batch finishes. Supplied inputs remain live in the caller as usual.

The prototype measurements used `python -m artifacts.loop_batch.bounded`. With eight
jobs per batch and 64 KiB per TCP exchange, three successive runs of 32, 128,
and 512 jobs each returned to exactly their pre-run live region payload. Release
peak process commit was 7.1, 7.4, and 8.0 MiB respectively. Debug controls at 33
and 128 jobs also returned to their exact pre-run payload, including a partial
final batch. At 128 jobs, changing the release batch limit from 1 to 8 to 32
changed peak commit from 3.3 to 7.4 to 17.8 MiB. Native handle counts were stable
across repeated runs. These are instrumented memory checks, not latency results.

This establishes reclamation of completed-job storage, not bounded total memory
for every allocation source. Parameterization metadata still accumulates in
the separate bump allocator; the region free-list cache also retains committed
pages for reuse. A separate control that reinstalled a retaining outer handler
on every service call retained its small installation records. The persistent
installation control avoids repeatedly allocating those records; the runtime
has not been changed to reclaim them individually. Library integration preserves
these remaining limitations.

The suspending-input control identifies another remaining limit: each yield
allocates an eight-byte cleanup-bucket record in the iterator's `$nxt` region.
`AllocateBucket` packs two records into each sixteen-byte allocation. They are
empty after the suspensions complete, but `ReapBuckets` reclaims them only when
the containing region dies. A producer that outlives many batches therefore
accumulates these records even though its completed jobs have been reclaimed.
The control samples at equivalent producer positions in successive batches and
retains its flat-memory assertion; no iterator workaround, record-reuse change,
or allocation-placement change has been added.

The remaining sections record the original native-probe development. Their
measurements describe those isolated fixtures, not the language-suite cases above.

## Program and Representation

`scheduler.ll` contains a FIFO scheduler and four jobs. Three jobs yield 1, 3,
and 2 times, respectively; the fourth completes without yielding. Completion
order is therefore 4, 1, 3, 2. Before every yield, recursive ordinary functions
establish differently sized native stack slices. Their depths increase and
decrease across later resumptions. The scheduler handler remains noinline.

The handler modifies the first word of a supplied buffer, enqueues the suspended
job, and returns. The job checks the buffer contents before and after suspension.
This makes losing a handler mutation observable. The queue wraps around its
fixed capacity during the longer controls. Each handler invocation also checks
that TLS retrieves that job's installation, rather than another queued job's.

Each constructor allocates one record containing an `%effect_body` prefix,
the entry function, a region cell, and fixture arguments. Construction records
no native stack address. The prefix's initially null home pointer identifies
first entry. Its function, region, and arguments are available before execution.

On first call, `job_start` installs a job-local handler binding and initializes
the existing body prefix from that installation's context and upper bound.
It calls the supplied function; `EffectFinish` handles completion. Later
captures reuse this body through the binding. Fresh and suspended queue entries
therefore refer to the same allocation, without a descriptor pointing to a
separately allocated effect body. Ordinary program helpers use normal calls.

The fixture's `ptr job` argument is explicit test state. It does not add an
argument to PaulTalk functions. This original probe models one channel with a
separate binding per job; the compiler integration above captures the declared
channels and their forwarding parents.

## Why Entry Placement Matters

The initial control starts through `job_call -> job_start` but resumes through
`job_call -> EffectResume -> effect_call`. The extra outlined resume frame lies
inside the old job range. The production displacement machinery correctly saves
and restores that frame, but copies more than necessary.

With `--shared`, the parked-resumption body of `effect_call` is inlined into
the noinline `job_call`. First entry and subsequent resumes now have the same
native dispatch frame. `job_start` stays below that frame for queued calls.

The first call of `job_start` must be `notail`. Without that annotation, release
code can remove the initial dispatch frame and place the job's upper bound
above the frame used on subsequent resumes. This was an observed regression in
the experiment, not merely a hypothetical frame-layout concern.

The job upper bound remains the production bound: its installation's return
address plus 40 bytes. It includes the incoming Win64 register-home area.
In the shared-entry controls, the overlap with the waiting dispatcher is just
that 32-byte area plus the eight-byte recovery return word. The scheduler's
locals and pending execution remain outside the copied range.

There is no fixed guessed call-depth allowance, native-stack relocation, stack
walk, variable-liveness list, ordinary-call instrumentation, or new assembly.

## Copy Counts

Run the controls with:

```text
python -m tools.probe_scheduler --trace
python -m tools.probe_scheduler --trace --shared
python -m tools.probe_scheduler --trace --shared --local
```

The default fixture performs six suspensions and six resumptions. The following
figures are **resumer** bytes only; job images still have their own save/restore.

| Shape | Mode | Resumer bytes saved | Resumer bytes restored | Temporary resumer regions |
|---|---|---:|---:|---:|
| Separate entry/resume frames | Debug | 3,600 | 3,600 | 6 |
| Shared dispatch frame | Debug | 240 | 240 | 6 |
| Shared frame, bounded native backup | Debug | 240 | 240 | 0 |
| Separate entry/resume frames | Release | 3,024 | 3,024 | 6 |
| Shared dispatch frame | Release | 240 | 240 | 6 |
| Shared frame, bounded native backup | Release | 240 | 240 | 0 |

Each shape also saves/restores six complete job images. In this instrumented
fixture those total 19,008 bytes each in debug and 49,536 bytes each in release.
These are copy diagnostics, not latency benchmarks: counters and register
allocation can affect physical frame sizes. Uninstrumented runs are checked
separately. Zero counter values in an uninstrumented run are not evidence that
copying disappeared; the JSON reports those measurements as null.

The resulting switch cost is one outgoing job image, one incoming job image,
and 40 resumer bytes out and back. The one-shot job that finishes immediately
needs no saved image. Jobs can reuse stack addresses because suspended jobs
have saved images; pairwise-disjoint native stacks are unnecessary here.

## Bounded Native Backup

`scheduler_backup.ll` records the original runtime experiment. Its checked native
storage selection is now implemented by production `effect_record`. The runner's
`--local` option uses that implementation; omitting it forces region-backed
records for comparison. The record-copying and recovery code remain shared.

Eligibility checks all of the following:

* The saved upper bound does not exceed the current caller SP plus 32 bytes.
* The local active record begins at or above the upper bound.
* The local image begins at or above the upper bound.

Consequently the overwritten range cannot include either local record. The
image includes the extra recovery return word at SP-8. Its initialized capacity
is 40 bytes, so the shared buffer helper does not allocate when saving it.
The active record still carries a valid region handle; no null allocator handle
or false allocation attribute is introduced.

If these checks fail, the existing region-backed `effect_backup` is used and
its region is removed after the call. The native path creates no temporary
region. Running `--local` without `--shared` exercises the larger-overlap
fallback and passes as well.

## Eager-Save Counterexample

`--eager` is deliberately diagnostic. It moves the body snapshot ahead of the
handler call and omits the normal post-handler snapshot. The handler then writes
7 more into the buffer before enqueueing and returning.

With a native buffer, restoring the early image loses that write. The checksum
is 587520 instead of 587562: precisely the six lost increments of 7.

`--heap` replaces the native buffer allocation with the production `Allocate`
API. Debug leaves it on the heap and the eager-save case passes. Release promotes
it to a `[512 x i8]` alloca and the eager-save case fails in the same way. The
runner records whether that promotion occurred by inspecting optimized IR.

```text
python -m tools.probe_scheduler --shared --heap --eager --debug
python -m tools.probe_scheduler --shared --heap --eager
```

The second command is an expected failing control. It demonstrates why blindly
saving before an arbitrary handler runs is insufficient. No change was made to
language mutation semantics, and locals were not moved off the stack to avoid
the issue. The candidate flat scheduler retains post-handler parking and passes
both forms of the buffer test.

## Direct-Entry Optimization

The startup wrapper can inline for a visibly unstarted value while retaining
its separate frame for an opaque queued value. The probe tests
`llvm.is.constant` on the `home == null` condition **before** branching on that
condition. Testing it inside the first-entry branch would make the condition
trivially true there. Testing the function pointer itself did not work: LLVM
returns false even for a literal function symbol.

`--inline` checks a direct constructor/call whose handler resumes immediately.
Its capture operation is inlineable, matching frontend lowering. Its handler
does not retain the continuation, so it uses the existing stack-local region
heads rather than the escaping heads used by the queue fixture. The queue-only
TLS identity assertion is absent from this codegen control.

The control now passes under normal inlining: 133 counted non-terminator main
lines for region and 128 for bump. It retains no job/handler function calls,
allocation, region pair, stack memcpy/memset, stack probe, or broad
`eh.unwind.init` call. Capture/transfer operations still remain. No threshold,
pass order, ordinary function ABI, or memory attributes changed.

The probe originally forwarded the job descriptor to the handler instead of
the continuation returned by `EffectCreate`. They identify the same object in
this fixture, but LLVM could not establish that equality before inlining the
job function. Passing the captured continuation directly matches the compiler's
handler lowering and exposes the capture/resume relationship earlier. The first
inline cost fell from 1130 to 1015 against the unchanged threshold of 1000.

Two production-runtime simplifications made the early inline opportunity fit:

* A resident suspension has not resumed yet. `EffectContinue` clears residency
  before the body can finish. The resident branch of `effect_call` therefore
  bypasses the completed-body check; the nonresident branch retains it.
* `EffectEnter` saves a Win64 call-site SP and uses the return-address slot plus
  40 as its upper bound. Both are 16-byte aligned. The shared-frame image size
  is already aligned, so `effect_stack_space` and `effect_stack_save` no longer
  round their difference up again. The recovery-record padding is unchanged.

Removing the completion check brought the cost to 1000, which LLVM still
rejected. Removing the redundant rounding brought it to 990 and permits the
earlier inline. The
earlier decision matters: a later inline occurred only after LLVM had resolved
the unknown progress `is.constant` test to false, retaining copies even after
the job function disappeared.

`--inline --force-inline` remains a diagnostic, but is no longer needed for the
optimization result. The direct handler fixture has no queue statistics counter;
the queued correctness fixture retains its counters and TLS identity assertion.

For dynamic same-frame restoration, the inline-loop control uses an externally
replaceable iteration count. It reads the buffer both in the resumed body and
after each handler's continuation call returns. This checks restoration of the
waiting handler's frame as well as forward execution:

```text
python -m tools.probe_scheduler --inline --force-inline --rounds 32
```

For this loop control only, forced job-function inlining ensures the installation
and invocations share a native frame. Its codegen assertion requires the native
stack-image path to remain, rather than claiming the loop is copy-free. The
expected combined checksum is `rounds * (rounds + 83)`.
The 64-iteration control passes in release with both region and bump backends,
including the handler's reads after each continuation call returns.

## Validation and Limits

The shared-entry/native-backup candidate passes 102 instrumented yields and 390
uninstrumented yields in debug and release, with both region and bump backends.
The instrumented runs perform exactly one body save and restore per suspension,
40 bytes of resumer save and restore per resume, and zero temporary resumer
regions. Release runs with heap-allocated workload buffers also exercise their
heap-to-stack promotion. Region runs verify at shutdown that every created
region is back on the free list, without a cycle.

The tests cover increasing/decreasing native depth, queue wraparound, independent
TLS bindings, completion without suspension, out-of-order completion, and handler
mutation. They do not establish arbitrary nested scheduler execution or
cross-thread resumption. The successful scheduling path uses a flat dispatcher;
the nested pause-handler scheduling alternative has not been implemented here.

After the normal-inlining fix, all nine existing compiler codegen-quality tests
pass without changing their assertions. Existing frame, loop, nested-handler,
retained, returned, and local-state execution tests also pass in debug and release.
Those compiler checks use the existing focused fresh-entry harness and cached
dependencies; no full fast suite or stdlib rebuild was run for this change.

The compiler integration now supplies the callable/handler requirements and the
source-level tests described above. Function-backed construction remains limited
to void-returning functions. No stdlib rebuild is required to run
these standalone probes or to change the diagnostic runtime.
