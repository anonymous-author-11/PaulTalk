# Scheduler Benchmarks

These cases exercise compiler-generated, single-threaded, queued `Coro{work, rounds, depth}`
jobs. Handlers are bound at construction; native stack placement happens on
first call. The scheduler queues each suspension and returns to its dispatch
loop. Only `sched.yield()` is invoked as a handler; checksum updates are
ordinary calls through the local `state` reference. Iteration counts and recursion
depths are ordinary function arguments, stored in the coroutine at construction.

| Case | Jobs | Resumptions | Extra recursive levels | Scheduler instances |
|---|---:|---:|---:|---:|
| `scheduler_yield` | 8 | 800,000 | 0 | 1 |
| `scheduler_depth` | 8 | 800,000 | 12 | 1 |
| `scheduler_churn` | 32,000 | 32,000 | 0 | 1 |
| `scheduler_churn_scaled` | 128,000 | 128,000 | 0 | 1 |
| `scheduler_scoped` | 128,000 | 128,000 | 0 | 16,000 |
| `scheduler_batch` | 512,000 | 512,000 | 0 | 1 persistent, 80,000 local |

The fixed-job cases reuse eight jobs. Churn creates eight new jobs per batch and
runs them to completion before creating the next batch. The scoped control also
recreates the scheduler each batch. It therefore includes additional scheduler
and queue construction; it is a lifetime comparison, not an isolated test of
one allocator instruction.

`scheduler_batch` uses `QueueScheduler.run(work, inputs, 8)` with 32 input
references on each of 16,000 calls. Both the processed-item count and the job
checksum must equal 512,000. Inputs are passed directly to `Coro` by the library;
they are not carried through custom handlers. The generic iterator loop performs
one final empty batch when the input length is a multiple of the limit, giving
five local queues per call. Its scope and timing therefore differ from the older
benchmark-only dispatcher that stored configuration on its handler.

`descend` keeps scalar values live across recursive calls. Its arithmetic after
the recursive call prevents simple tail-recursion elimination, and the optimized
IR retains the recursive call. It allocates no workload buffer per suspension.
Every case prints a checksum checked against the independent expected value in
`manifest.json`. Construction, queue operations, captures, resumptions, arithmetic,
and shutdown within the program contribute to the suite's in-program samples.
The suite [records process elapsed times separately](../suite/README.md#performance).

## Running

The cases are registered in the ordinary performance suite:

```text
python tests.py --suite perf --list
python tests.py test_modules.performance.CompilerPerformanceTests.test_scheduler_yield
python tests.py test_modules.performance.CompilerPerformanceTests.test_scheduler_batch
```

Use the full names from the list for the other cases. The separate Windows
process-measurement runner builds with `ptalk_compile.py` and compares allocation backends:

```text
python tools/benchmark_allocators.py --cases scheduler_yield scheduler_depth scheduler_churn scheduler_churn_scaled scheduler_scoped --backends region bump gc --modes debug release --runs 5 --warmups 1 --build-dir temp_build --output-dir artifacts/scheduler_bench
```

For this Windows command, compilation is excluded from timing. Each configuration has one warmup followed
by five samples; backend order rotates between samples. Measurements below are
medians. CPU cycles and process CPU time come from Windows process counters.
Peak commit is `PROCESS_MEMORY_COUNTERS_EX.PeakPagefileUsage`; it is not virtual
address reservation. Peak working set measures resident memory. The JSON also
records page faults, individual samples and executable sizes.

The measurements below record the original experiments. The current runtime
uses [stack slices](../../Coroutine%20Design/README.md). Rerun the cases for current timings.

## Library Batching

The integrated `scheduler_batch` case processes 512,000 jobs, each yielding
once and updating a shared counter passed as an ordinary argument. Seven runs
follow one warmup, using the region backend on Windows x86-64:

| Mode | Median wall ms | ns/completed job | Peak commit MiB |
|---|---:|---:|---:|
| Release | 354.83 | 693 | 8.51 |
| Debug | 500.00 | 977 | 21.36 |

The older internal dispatcher measured 731.07 ms / 1,568.20 MiB in release and
1,379.71 ms / 2,382.73 MiB in debug after its retention annotations were corrected.
This is an end-to-end workload comparison: the library case also replaces its
custom handler/configuration protocol with explicit arguments and `sched.yield()`.

Separate allocation audits sample after every 128,000 jobs. Live region payload
remains 2,224 bytes in release and 2,400 in debug at those checkpoints. It drops
to 80 bytes after the outer loop. The separate parameterization allocator grows
to 6,400,000 bytes in release and 19,712,000 in debug. Completed jobs and snapshots
are reclaimed; the remaining growth is not a claim of bounded total memory.

The ordinary timing samples are in `artifacts/library_batches/results.json`;
the instrumented allocation measurements are in `audit_release.json` and
`audit_debug.json` in that directory. Instrumented timings are not used above.

## Earlier Measurements

The all-backend comparison below predates the library batching API. Current
library measurements and allocation audits are in `artifacts/library_batches`.

Measured locally on Windows x86-64. Some runs showed scheduling noise, including
a deep debug outlier above one second. These are end-to-end measurements; the
short churn case includes a substantial startup contribution. They do not give
the isolated cost of the context-transfer instructions.

| Case | Mode | Backend | Wall ms | CPU cycles M | Peak WS MiB | Peak commit MiB |
|---|---|---|---:|---:|---:|---:|
| yield | debug | bump | 223.83 | 725.61 | 6.73 | 1.24 |
| yield | debug | gc | 238.18 | 766.13 | 7.72 | 3.63 |
| yield | debug | region | 251.67 | 813.86 | 19.01 | 14.56 |
| yield | release | bump | 169.05 | 543.83 | 6.67 | 1.25 |
| yield | release | gc | 163.13 | 525.97 | 7.58 | 3.62 |
| yield | release | region | 191.65 | 618.04 | 6.68 | 14.47 |
| depth | debug | bump | 588.23 | 1904.19 | 6.83 | 1.31 |
| depth | debug | gc | 582.82 | 1892.36 | 7.77 | 3.64 |
| depth | debug | region | 644.39 | 2087.38 | 19.15 | 14.71 |
| depth | release | bump | 409.08 | 1312.06 | 6.78 | 1.31 |
| depth | release | gc | 428.71 | 1374.46 | 7.68 | 3.64 |
| depth | release | region | 430.69 | 1383.29 | 6.79 | 14.53 |
| churn | debug | bump | 66.13 | 200.92 | 109.02 | 103.70 |
| churn | debug | gc | 87.52 | 265.33 | 12.28 | 8.17 |
| churn | debug | region | 65.49 | 201.96 | 119.58 | 115.38 |
| churn | release | bump | 41.03 | 118.12 | 78.47 | 73.14 |
| churn | release | gc | 55.40 | 170.22 | 8.37 | 4.39 |
| churn | release | region | 41.31 | 118.77 | 80.92 | 76.62 |
| churn scaled | debug | bump | 180.01 | 560.13 | 415.89 | 411.16 |
| churn scaled | debug | gc | 239.51 | 771.89 | 12.26 | 8.17 |
| churn scaled | debug | region | 188.08 | 606.13 | 457.95 | 454.41 |
| churn scaled | release | bump | 102.47 | 324.34 | 293.78 | 288.87 |
| churn scaled | release | gc | 169.46 | 543.59 | 8.35 | 4.38 |
| churn scaled | release | region | 112.59 | 357.28 | 303.60 | 299.73 |
| scoped | debug | bump | 195.56 | 629.82 | 428.40 | 423.69 |
| scoped | debug | gc | 333.08 | 1075.78 | 8.70 | 4.65 |
| scoped | debug | region | 137.43 | 434.09 | 6.80 | 2.41 |
| scoped | release | bump | 126.55 | 395.14 | 303.35 | 298.45 |
| scoped | release | gc | 203.19 | 654.34 | 8.38 | 4.39 |
| scoped | release | region | 76.39 | 235.98 | 6.69 | 2.29 |

The final dataset is `artifacts/scheduler_bench/combined.json`. It combines the
initial run with `extended.json`, which supersedes the initially shorter depth
case and adds the scoped control. It records workload sizes alongside samples.

## Copying and Retention

Separate diagnostic runs use smaller loop bounds and are not timed. In both
fixed-job cases, eight snapshot buffers serve all suspensions. There are no
temporary resumer regions, and each resumption backs up and restores 40 bytes of
the waiting dispatcher's stack. Instrumented job snapshots measure 3,216 bytes
per suspension in shallow debug, 2,016 in shallow release, 15,120 in deep debug,
and 9,120 in deep release. These frame sizes include the effects of instrumentation.
Every audited run finishes with zero live regions and an acyclic free list.

There are two different sources of retained memory:

The fixed-job region case allocates an additional region-list head at every
capture. `EffectCapture` calls `RegionBucket` with a null bucket for a retaining
handler. `RegionBucket` requests eight bytes; the region allocator rounds this
to sixteen. At 800,000 captures this accounts for about 12.2 MiB, consistent with
the observed extra commit. This is separate from snapshot-buffer growth and from
the temporary resumer regions already eliminated. The bump/GC boundary routines
do not allocate these heads. No bookkeeping optimization was made here.

With persistent churn, the benchmark's region contracts coalesce continuation
storage with the scheduler and its queue. Completed jobs' descriptors, captured
bindings and snapshots therefore remain allocated until that shared region dies.
Increasing completed jobs fourfold increases region and bump peak commit almost
fourfold, while GC stays approximately flat.

The scoped control shows existing region reclamation working: after each batch,
the scheduler and its jobs become dead, allowing their region to be removed and
reused. Its release region peak commit is 2.29 MiB rather than 299.73 MiB. Keeping
a persistent scheduler while reclaiming individual completed jobs is a separate
lifetime-design question; these benchmarks do not change the region rules to
obtain a more favorable result.
