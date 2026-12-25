# Interactive project search

This benchmark scans a preloaded collection of source files while servicing
scheduled searches of a small foreground document. It compares three ways of
making progress on one native thread:

* `sequential` finishes a file before servicing foreground requests.
* `chunked` keeps each file's cursor in a `Chunk` object and rotates those objects
  through a `CircleQueue` after each quantum of work.
* `coro` keeps the cursor as a normal local in `scan()` and invokes `sched.yield()`
  to enqueue its implicit continuation through the library `QueueScheduler`.

Both cooperative versions admit eight files per batch and drain that batch before
constructing the next one. `Coro{scan, document, quantum}` captures its ordinary
arguments and binds the current scheduler when constructed. `SearchQueue` polls
the foreground monitor after each one-step dispatch. It replaces the standard `sched` binding;
there is no separate `scheduler` channel. The eight-file batching policy remains
in `Project`, rather than becoming a policy of the general-purpose queue.
No compiler, allocator, or optimization settings are changed for this benchmark.

All versions use `Document.scan`, `StringBytes.match_at`, and `Array[i32]` match
storage. A quantum counts candidate starting byte offsets, not independent text
fragments, so a match crossing a quantum boundary is still found exactly once.
Matches may overlap. The benchmark query is the nonempty literal `def `.

## Running

This is a separate benchmark. The Python driver uses `ptalk_compile.py`
to build its PaulTalk programs. The [main performance suite](../../suite/README.md#performance)
uses the selected test compiler.

From the repository root on Windows:

```text
python -m tools.benchmark_search --mib 32 --runs 5
python -m tools.benchmark_search --modes debug release --mib 32 --runs 5
python -m tools.benchmark_search --measure-only --mib 32 --runs 5
python -m tools.benchmark_search --audit --mib 4
```

The tool reuses `temp_build`, writes executables and generated inputs under
`artifacts/search_bench`, and runs compilations and measurements serially.
`--check-only` uses small edge cases, including empty and short files, matches
across all three quantum boundaries, and a final partial batch. Every ordinary
benchmark invocation runs these controls before its warmups and measured runs.
`--check-only` exits after validation without timing runs or replacing a results report.

The default is a foreground request every 16,666,667 ns, approximately 60 Hz.
`--stress` increases this to 1 kHz. This is an offered workload, not a statement
about human typing speed. The smaller interval can overload foreground service;
large response delays in that configuration need not be caused by long background
quanta alone.

The chunk presets are `small` (4 KiB), `medium` (16 KiB), and `large` (64 KiB).
Use `--presets medium` for a shorter comparison or `--results PATH` to retain
separate reports. The JSON records individual timings, process counters, power
status, every latency sample, and input identities/hashes. A Markdown summary is
written beside it. AC status is observed, not changed.

## Workload and measurement

The corpus contains current stdlib source files and selected compiler sources.
Four larger fixtures repeat that source text to reach the requested total size.
Their purpose is to include large files which would otherwise block the thread
for an entire scan. They are generated amalgamations, not four existing project
files. File order is shuffled with a fixed seed. The foreground document is the
first 48 lines of `lib/array.ptalk`, searched with the same matching operation.

Inputs are loaded through `FileSystem.read` before the measured interval. Timing
starts before batch and job creation, and includes scheduling, scanning, result
insertion, and foreground work. Printing and Python validation happen afterward.
Python independently checks every match offset in every file on every run and
checks the number of foreground results. This is a throughput/latency benchmark
of already-loaded data, not a filesystem or asynchronous-I/O benchmark.

Request due times remain on the original periodic schedule even when the thread
is blocked. At a service opportunity, `Monitor.poll` services all requests due at
entry. Requests arriving during that service wait for the next opportunity. The
last poll drains the requests due when background work ends; arrivals during that
final drain are outside this finite workload. Latency is completion time minus
scheduled arrival time. Admission is never used as the start of a request's
latency measurement.

`max_gap_ns` measures the longest wall-clock interval from the end of one service
opportunity to the start of the next. It includes dispatch and batch setup or
cleanup between scans. It excludes time spent servicing a foreground backlog.
The reported throughput includes the final drain. Per-run background completion
time is also retained in JSON.

Peak commit and working set are whole-process Windows counters, including input
loading, result storage, the preallocated latency array, and the runtime. They
are not continuation-only memory measurements. Process CPU time and cycles also
include loading and output, so they must not be read as scan-only CPU costs.

There is one unmeasured warmup per configuration. Measured configuration order
rotates between repetitions. The report uses median per-run throughput, pooled
nearest-rank latency percentiles, and the worst observed gap and peak commit.
Inspect the raw spread before attributing small throughput differences to a
scheduler implementation.

The scanner currently retains indirect method/getter calls in optimized IR. Its
absolute throughput is not representative of an optimized native substring
search. The shared scanner makes it useful for evaluating responsiveness and
resource costs in an application written against the current stdlib.

`--audit` uses the existing `RuntimeChecks` instrumentation to count snapshot
operations and check that no regions remain live at process shutdown. It checks
outputs too. Counter instrumentation changes generated code, so its timings are
not included in benchmark results. A shutdown audit alone does not establish
that every batch was reclaimed immediately at its end.
