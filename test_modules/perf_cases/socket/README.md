# Loopback TCP scheduler comparison

`run.ptalk` compares sequential blocking, an explicit nonblocking state machine,
and coroutine scheduling. Each client sends a fixed-size request,
reads its complete echo, and repeats. The byte value is 42 throughout; both ends
check every received byte and the number of completed requests. Responses cannot
be mistaken for the next request because each connection has only one outstanding
request. This is a closed-loop request/reply workload, not a fixed arrival rate.

The blocking baseline switches every socket to OS blocking mode after completing
connection setup, then finishes one connection's conversation before starting
the next. It uses ordinary loops with no readiness polling or coroutine calls.
All three variants share Session's transfer operations and byte validation.

`Session` owns the shared socket operations, validation, counters, and latency
samples. `Transfer` stores explicit progress counters. `exchange()` keeps those
counters as stack locals and invokes `sched.wait(...)` only after a would-block
result. Each connection reuses read and write `SingleWatcher` objects. The library `EventLoop` combines
pending requests into a native poll and moves ready continuations through its
`QueueScheduler`. The explicit state-machine control retains its fixed buffer and
index-based poll scan. Neither path busy-spins while all connections wait.

The coroutine driver replaces the standard `sched` binding for both job creation
and dispatch. Jobs bind their session and scheduler when constructed, then start
when the queue dispatches them. `queue.add(job)` is an ordinary method call;
`sched.wait(...)` invokes a handler with an implicit continuation.

All three drivers use the raw `Session` read/write operations, rather than the
buffered `Stream` adapter, to preserve comparable syscall counters and byte
validation. Buffered and reentrant writes are covered by the stream test.

The event loop is local to the complete measured run. This benchmark does not
demonstrate per-job reclamation by a persistent scheduler. Its queue retains
continuations and their captured handler/session data for the lifetime of the loop.
This separate benchmark builds through `ptalk_compile.py` using
[compile_case](../../../tools/benchmark_allocators.py). The Python runner enforces a process timeout; the event loop waits for readiness
without the old benchmark scheduler's separate per-poll timeout.

The external peer runs in the Python harness process, independently of the
PaulTalk client's native thread. It uses a selector and nonblocking sockets,
validates requests, and can fragment replies or delay reading/writing. It binds
only to 127.0.0.1 on an ephemeral port. Its CPU consumption is recorded separately
as harness-process CPU; this includes small amounts of measurement/validation
work. Python peer throughput can limit the benchmark and must not be interpreted
as the maximum capacity of either PaulTalk scheduler.

```text
python -m tools.benchmark_sockets --check-only
python -m tools.benchmark_sockets --modes debug release --runs 3
python -m tools.benchmark_sockets --measure-only --runs 3
python -m tools.benchmark_sockets --measure-only --modes debug release --scale 10 --runs 5
python -m tools.benchmark_sockets --measure-only --modes debug release --rounds 64 --delays-ms 0 10 --runs 5
```

The runner reuses `temp_build`. Before timing, controls exercise small fragmented
replies and send-buffer backpressure. Each measured configuration has one warmup;
measurement order rotates between repetitions. Connection creation and completion
are outside the measured interval. Dispatch setup, transfers, byte validation,
and latency recording are inside it; output and socket closure are outside.
Changing socket blocking mode is also outside timing. The blocking controls
require zero polling and zero would-block results.

`--delays-ms` runs each workload with the specified minimum peer delays. The
deadline is independent for every connection and starts when its complete
request has arrived, so waiting on one response does not stall the peer's other
connections. The peer records the observed delay through its first successful
reply send, including timer overshoot and scheduling. This is an injected service
wait, not a measurement of a network link's propagation delay. No global Windows
timer-resolution or power setting is changed.

The latency case uses eight connections and 1,000 64-byte requests per connection.
The bulk case uses eight connections and 32 64-KiB requests per connection.
`--scale` multiplies requests per connection without changing connection count or message size.
`--rounds` overrides the per-case count before scaling; `--clients` overrides
connection count. Every variant within a workload/delay configuration gets the
same connection count, request count, payload size, and validation.
Process CPU, cycles, faults, and peak memory include connection setup and output.
The JSON retains all individual response latencies, syscall/would-block counts,
poll counts, and power status. Reported p99 is the median of per-run p99 values;
outlier runs remain visible in the JSON.
Speedup compares total workload time with the blocking baseline. Round-trip
latencies start when that request begins sending, so they exclude time spent
waiting for a preceding connection to finish in the blocking version. Throughput
and total workload time expose that serialization cost.

The workload is registered in the manifest's `interactive.sockets` section. It
needs a peer and runtime port arguments, so it uses its own runner alongside the
interactive-search benchmark rather than the argument-free perf suite. No timing
gates or network dependence are added to the existing perf suite.
