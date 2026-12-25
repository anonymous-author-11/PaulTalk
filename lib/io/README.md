# Streams and scheduled IO

Import `io` for standard input, output and error. The other modules in
this directory are available separately. See [files](../file_system/README.md)
for file IO, [sockets](../net/README.md) for network IO and
[coroutines](../../Coroutine%20Design/README.md) for how `sched` resumes a caller.

## Reading records

`ChunkReader.read_some(writer, limit)` waits for the first available block and
returns the number transferred. `writer.write_from(source, count)` continues
until it has transferred that many elements or reached EOF. Check the return
count if the record must be complete. The caller chooses the destination.

`Reader[T].required()` consumes one element or raises `IOError` at EOF.
`read_until(writer, stop, limit)` writes elements up to the first one
satisfying the predicate. It consumes and returns that element, or returns
nil at EOF. Only the elements written count toward the limit. Overflow
raises `IOError` and can leave a prefix in the writer.

```paultalk
import io.records, array;

def boundary(value : i32) -> bool { return value < 0; }

source = [1, 2, -1, 4].iterator();
record = LimitedReader[i32].from(source, 3);
values = Array[i32]{2};
end = record.read_until(values.writer(), boundary, 2);
// values contains 1 and 2, end is -1, and source.next() returns 4.
```

Use `IteratorReader[T]{source}` to adapt a plain iterator. For an existing
reader, `LimitedReader[T]{input, length}` borrows one frame and preserves the
reader's block transfers and scanning. Reaching the frame boundary returns
EOF. If the input ends before the declared length, the read raises an error.
Dropping a reader leaves unread elements in the original source.

For integers use `order = ByteOrder.big();` or `ByteOrder.little()` from
[endian](../endian.ptalk). Use `order.read[u16](input)` and `order.write(out, value as u16)`
for a two-byte field. The indexed equivalents are `order.get[u16](bytes, i)`
and `order.put(bytes, i, value as u16)`. The explicit width forms support
one to eight bytes, including unusual encodings such as a 24-bit integer.
Writes with an explicit width use the low bits of the supplied unsigned value.

## Task groups

Use `io.tasks` to run operations under the current scheduler. A group owns
the continuations of its pending tasks. `start` schedules an operation once.
`watch` resumes the same operation for successive readings. An operation
returns a non-nil value. A named function can be passed as `Callback[T]{fn}`.

```paultalk
taking group = TaskGroup[i32]{2} {
    group.start(Callback[i32]{first}, Timer{2000});
    group.start(Callback[i32]{second});
    while group.size() > 0 {
        task = group.next();
        if task is not Nil { IO.print(task.result()); }
    }
}
```

Each call to `next()` returns a ready task, or nil when no tasks remain.
Simultaneously ready tasks get turns in round-robin order.
A completed one-shot task releases its slot. A watch retains its
slot until cancellation or failure. Consume the result before polling again.

An absolute timer starts at construction. A watch's millisecond timeout
restarts when the producer resumes. Deadlines are cooperative. Computation
that never suspends prevents the scheduler from checking other deadlines.

`task.result()` propagates failures. For independent error handling, inspect
`error()`, `expired()` and `cancelled()`. A timeout also cancels the task.
Errors are copied before unwinding. The copy preserves the message, source
information and stack trace. Override `Exception.duplicate()` to preserve a
custom category or additional data. The default returns a plain exception.

## Waiting for several kinds of input

`Selection[T]` associates a non-nil value of your choosing with each source.
`next()` returns the value for a ready source. It returns nil only when
the selection is empty. Choose `T` to describe what to do with an event.
[Relay](../../examples/relay/session.ptalk) uses a command or a feed update.

```paultalk
import io.tasks, io.broadcast;

updates = Broadcast[i32]{};
taking inputs = Selection[String]{2} {
    stream = updates.subscribe();
    words = Task[String].read(["first", "second"].iterator());
    inputs.on(0, stream, "update");
    inputs.set(1, words, "word");
    updates.publish(42);
    // Both sources are ready. The first turn starts at slot zero.
    event = inputs.next();
    number = stream.receive();
    inputs.remove(0);
    inputs.next();
    word = words.value();
}
```

`on` registers a notifier, and `set` registers a selectable operation.
`add` chooses a free slot and returns its index. Consume the selected result
before the next call. A task reading an iterator can suspend repeatedly
before yielding an element. At EOF the selection still returns the task's
associated value, and `task.value()` returns nil. Remove completed sources.
Replacing or removing a slot releases its source, as does leaving the scope.

A task can await a `Notifier` or yield. A wait that only supplies a blocking
`wait()` method fails the task because it would block every other source.
Arbitrary blocking calls inside an operation still block the calling thread.

## Sharing a live value

`io.broadcast` supplies `Broadcast[T]` for publishers and subscribers on the
same event loop. Subscribe in a `taking` scope. `receive()` waits for a new
publication and returns the latest one. Check `skipped()` before receiving
to count intervening values. Subscriptions do not queue history. An error
ends the broadcast and wakes all subscribers.

The event loop checks pending notifications before resuming a coroutine
that yielded. Selection gives other coroutines a turn between deliveries.
A slow consumer can still miss publications.

## Pipes and processes

Captured subprocess stdout and stderr have scheduler-aware readers. Run a reader
job for each stream under `EventLoop` to drain both concurrently. Reading one
stream to EOF before starting the other can deadlock when the child fills the
unread pipe while keeping the first stream open.

`Pipe{}` provides scheduler-aware input and output. Its endpoints are exposed as
`Input` and `Output`; ordinary byte reads and writes use the current scheduler.
The default scheduler blocks, while `EventLoop` can run other jobs during a wait.

`Pipe{input, output}` groups a supplied endpoint pair. Process construction uses
this form internally: the parent endpoints are scheduler-aware, while the native
endpoints inherited by the child remain blocking. `Command.capture_stdout()`,
`capture_stderr()`, and `pipe_stdin()` arrange that configuration. Standard
input/output and directly constructed generic `Input`/`Output` remain blocking.

`IO.stdin()` gives its reader a duplicate of the standard input handle or
descriptor. Reaching EOF closes that duplicate, leaving the process's original
stdin intact. Separate readers still share the underlying input position; this
does not change the existing read-ahead behavior.

## Running jobs

For a complete subprocess exchange, use
`Command.run(source, output, errors)`, passing an `Iterator[u8]` for stdin and a
`Sink[u8]` for each output stream. Byte writers and String both implement this
interface; String decodes the complete stream as UTF-8. It pipes all three streams, closes child stdin
after consuming the source, drains both outputs concurrently, and returns the
child's `ExitStatus`. The supplied iterator and writers remain open. The operation
owns the process and event loop: an escaping error cancels the other transfers,
closes the pipes, and terminates and reaps the child if it is still running.

`Command.run(source, output, errors, milliseconds)` accepts `i32` or `i64`, and
the fourth argument can instead be an existing `Timer`. One budget covers startup,
feeding stdin, draining both output streams, and the final process wait. An expired
budget is rejected before starting the child; an existing timer is never restarted.
Expiry raises `Timeout`, cancels unfinished transfer continuations, and runs the
owned loop/process cleanup. The supplied iterator and writers remain open, and
bytes already consumed or written are not rolled back.

The deadline is cooperative. It is checked between transfer starts, between
dispatched continuations, and before native event waits. It cannot interrupt
synchronous process creation, an arbitrary blocking iterator/writer, or code that
does not yield. Native cancellation and cleanup can also delay return after expiry.

Transfers start as ordinary calls under separate `sched` installations. Blocking
captures their continuations for the local loop. They keep the enclosing error
installation, so a transfer error exits the application's error scope instead of
ending a function-backed job and silently returning to the dispatcher.

The transfer queues belong to the exchange, but its waits use the caller's
scheduler. Under an outer `EventLoop`, the exchange registers its pending
notifications with that loop and suspends, allowing other jobs and subprocess
exchanges to run. With the default scheduler, it waits synchronously. Finishing
or cancelling an exchange cleans up its own transfers and process; it does not
drain unrelated jobs or close the caller's event loop.

Import `io.loop` for `EventLoop`, which extends `QueueScheduler`. `net` also exports
the class. Install it as the standard `sched` handler while constructing jobs
with `Coro{function}`.
The jobs bind their handlers at construction. Enqueue through an ordinary local
reference such as `queue.add(job)`, then call `queue.run()` to dispatch ready jobs
and wait for pipe completions, socket readiness, or process exit. The loop accepts
`Notifier` objects; other `Waitable` implementations retain `QueueScheduler`'s blocking fallback.
Its `polls()` counter counts event-loop service waits, not individual socket probes.
`run_until(timer)` drains using a shared deadline and bounds each native wait by
the remaining time. It checks between ready continuations, including when no IO
is pending. Expiry raises `Timeout`; it does not itself cancel the loop's jobs.
An owning resource scope supplies that cleanup. The deadline belongs to this drain
call, so subsequent cancellation and cleanup are not constrained by the expired timer.

`Waitable` provides a blocking `wait()` and an `await()` that invokes the current
scheduler. `Notifier`, defined in `io.notifier`, adds the native registration
protocol for combined waits: `attach(port)`, `ready()`, and `detach()`. Attaching
prepares notifications and may submit a lazy operation; it does not restart an
operation already underway. Detaching removes the registration without cancelling
the operation or freeing its results. Its `await()`
checks readiness first, avoiding a handler invocation when already ready.
Read and write requests, process watchers, and socket watchers implement this
same protocol. A private loop can also batch single-socket waits directly.

`Clock.sleep(milliseconds)` also uses the current scheduler. The default scheduler
blocks the calling thread; an `EventLoop` lets other jobs run during the sleep.
Nonpositive durations return immediately. `Timer{milliseconds}` starts a one-shot
timer at construction and exposes `ready()`, blocking `wait()`, and scheduler-aware
`await()`. It uses the monotonic clock and does not allocate a native timer handle.
Multiple continuations may wait for the same timer.

`Notifier.poll_timeout()` reports the maximum milliseconds until readiness needs
another check, or -1 for no deadline. The loop uses the smallest finite value to
bound its native wait, including when only timers are pending. Timer expiry makes
its waiting continuations ready; it does not cancel unrelated work. Cancelling a
timer's continuation or closing the loop runs that continuation's resource cleanup
without resuming its body. This provides sleeping and timer waits, not an automatic
timeout policy for arbitrary operations.

`sched.yield()` requests another scheduling turn without constructing a condition.
`QueueScheduler` enqueues the supplied continuation; `BlockingScheduler` resumes it
immediately. Both are implementations of the abstract `Scheduler` handler.

The compiler recognizes a handler method whose last statement calls its trailing
bare `Coro` parameter. When invoked as a handler, with no additional local handler
or resource scope to keep, it can retire the handler before resuming, without
saving another return frame. This prevents repeated blocking waits from retaining
one suspended handler per wait. Ordinary method calls still return normally;
handlers with work or cleanup after resumption keep the returning path. The region
backend still allocates a small bookkeeping entry for each borrowed invocation.

When an input's cache empties, it requests a read through the current `sched`.
The default `BlockingScheduler` waits synchronously. `EventLoop` retains the
continuation and resumes it when the read completes. Completed native data is
copied into the input cache. Readers sharing an input share the pending native
request; only one claims its data, and resumed readers recheck the cache.

Computed input is filled into a private staging buffer for each output block, so
its iterator can suspend or perform a nested write to the same output without
overwriting pending bytes. Contiguous input can transfer its buffer range directly.
The shared IO writer handles partial transfers by advancing the range offset,
without shifting the remaining bytes. `PipeOutput` implements `write_native`,
where a scoped `WriteRequest` copies the range into native storage before suspension.
The scheduler may retain that request without retaining the source buffer.
Both blocking and asynchronous transfers recheck that the output is open after
filling, since the source may have closed it. There is at most one native write
pending per asynchronous endpoint. Separate bulk writes can interleave at transfer
boundaries; whole `write_from` calls are not atomic. Standard output and ordinary
blocking pipe writes still use blocking native writes.

`File.writer()` also keeps bulk-write scratch storage local to each call. A source
iterator can suspend or perform a nested write through the same writer without
overwriting pending bytes. Short file writes are retried before more source bytes
are consumed, and the writer's cursor advances by the number of bytes accepted.
A write that makes no progress raises `FSErr`. Callers continue to pass iterators
or collections to `write_from`; buffers stay inside the implementation. Regular
file IO uses the current scheduler, and a bulk write is not an atomic operation.

For many small writes, `io.buffered_writer` provides a scoped `BufferedWriter[T]`:

```text
taking output = file.writer() into BufferedWriter {
    text = TextWriter{output};
    text << "count: ";
    text.number(count) << "\n";
}
```

The default capacity is 4096 elements. The example infers `T = u8`.
Use `BufferedWriter{file.writer(), 65536}` to select a different capacity.
Capacity must be positive and counts elements, so it also applies to writers of
integers or reference-valued elements.
`flush()` sends pending elements. `release()` flushes and closes the adapter
while leaving its destination open.
Use one adapter per writer scope, without concurrent access. A flush may suspend.
If a flush fails or is cancelled, the adapter rejects subsequent writes and
flushes. Cleanup skips the interrupted batch because the destination may have
accepted a prefix already.

## Bulk transfer

[GrowingWriter](../iteration/buffer_writer.ptalk) owns a growable buffer.
`GrowingWriter[u8]{capacity}` starts empty. `size()` counts the bytes
written, `capacity()` includes unused space and `buffer()` returns the
current storage. A later write may replace that storage. Use the
`BufferWriter` in the same module for a fixed destination.

`writer.write_from(iterator, count)` fills the request or stops at the end of
the iterator. Its result counts source elements, so encoding three codepoints
can return three even when the destination receives more than three bytes.
`writer << iterable` obtains one iterator and drains it. `text.write_to(writer)`
writes the entire UTF-8 representation or raises.

Writers prepare for a request before pulling input. This lets a closed file
reject a write before the source advances. A buffered writer checks its own
state on entry and prepares the underlying writer when it sends data onward.

The transfer protocol lives alongside `Iterator` in `iteration/iteration.ptalk`.
`Iterator.transfer_to` offers the iterator to `Writer.receive`, allowing dispatch
on both implementations. The default receive calls `Iterator.copy_to`. Its default
reads individual elements. A successful short count from any of these iterator
operations means the source ended.

At the block level, `writer.transfer(buffer, start, count)` accepts a prefix
and returns its length, from zero through `count`. After preparation,
`write_block` calls `transfer` until the whole block is written. Zero declines
the block, so `write_block` writes one element with `write` and continues.
A native IO write that stalls on a nonempty request raises an error.

Arrays and spans expose contiguous ranges through their shared indexed iterator.
Array destinations use the shared `ListWriter`, with Array specializing the
buffer-range `extend` operation. String byte views offer their existing storage;
the abstract `Text` interface does not expose a buffer. Mapping and filtering still
perform their element operations, and UTF-8 decoder/encoder pairing still validates
the bytes and reports codepoint counts.

`BulkIterator` identifies block-capable input. A buffered writer may flush earlier
output and pass a large block through to its destination. Computed input stays on
the staging path, so mapping bytes does not turn into a native write for every byte.
`BufferWriter[T]`, available from `iteration.buffer_writer`, is the bounded staging writer; its
iterator reads the populated prefix used by a flush.

An interrupted operation can leave a prefix in the destination. The iterator
position and `CountingWriter.count()` are unspecified after an error or
cancellation. A caller resuming from either value could lose or repeat data.

`File{name, mode}`, exported by `file_system`, provides readers, writers, indexing,
and line decoding. The same file works under either scheduler. Modes are
`r`, `w`, `a`, and exclusive-create `x`, optionally with `+` and `b`;
all transfers are byte-preserving. `EventLoop` suspends unfinished transfers,
while the default scheduler waits synchronously. Opening files and querying their
length still use synchronous native calls. `FileSystem` convenience methods use
the same implementation.

The default scheduler permits a file operation to borrow the caller's memory
and complete it synchronously. A custom scheduler opts in by returning true
from `allows_blocking()` only if it can skip the scheduling handoff entirely.
Other schedulers get operations with independent native storage. Writes take
a snapshot of the source before suspension and reads copy the completed bytes
into the destination on resumption.

On Windows the blocking path waits for overlapped IO to finish before
returning. For scheduled IO, the loop suspends only if the transfer is still
pending after submission. A file can retain one completed request with its
event and up to 1 MiB of staging storage until close. Concurrent operations
have independent requests. A pending or cancelling request stays out of the
cache until the OS has acknowledged completion.

POSIX blocking waits use positioned `pread`/`pwrite`
(or `write` with `O_APPEND`) without allocating a completion queue. Registering the
first event-loop transfer initializes the asynchronous backend. Linux uses one
`io_uring` per participating file, requiring READ/WRITE support and lossless completion
queues (Linux 5.6+) and permission to create rings. Darwin uses POSIX AIO with
`SIGEV_KEVENT`, requiring macOS 26+. Unsupported or disabled mechanisms raise
`FSErr`; they do not silently fall back to synchronous IO. The Linux ring uses
acquire/release access to shared indices, defers submissions when full, and
drains completions into the same transfer state used by the other backends.

Transfers carry their own offsets. Scheduled transfers own their native buffers. Concurrent
operations do not share a native seek position. Use separate writer objects with
appropriate offsets for concurrent output: a shared `FileWriter` does not serialize
its cursor updates. Each `FileReader` owns its cursor and 8 KiB cache. Its cache
checks the file's write/reopen generation so a read spanning a write cannot publish
an obsolete cache window, and later reads discard data cached before a write or
reopen. Indexed reads fetch the requested byte without filling a reader cache.
Iterating a slice of a file uses a buffered reader that starts at the slice's
first byte and stops at its exclusive end. Nested slices use the same mechanism.
This does not make overlapping
reads and writes atomic or detect modifications made through other file handles.

Closing a `File` rejects new operations and requests cancellation of pending
transfers. Those transfers retain the native handle until their completion is
acknowledged. Their resource scopes cancel and drain unfinished IO before releasing
native buffers. An unfinished transfer hands its native record to a cleanup request
and awaits completion through the cancelling caller's scheduler. If that cleanup
wait is itself interrupted, its resource guard performs a blocking final drain.
Already-completed transfers dispose directly. Leaving the file's `taking` scope
closes it, including on an error or cancellation. Reopening during a suspended
operation causes that operation to raise `FSErr` instead of using the new handle.
Cancellation is a request to stop native work, not a rollback of bytes already
transferred; an operation that cannot be interrupted must finish before its
storage is reclaimed.

`Process.wait()` uses a `ProcWatcher` through the current scheduler. Under `EventLoop`, it can run
alongside the jobs feeding stdin and draining stdout/stderr. It rechecks the cached
exit status after resuming, so multiple waiters do not reap or close a process twice.
EOF on output streams does not itself guarantee process exit. Conversely, waiting
asynchronously does not drain pipes: queue the readers and close stdin when writing
is finished.

`Process.wait(milliseconds)` accepts `i32` or `i64` and starts a fresh budget for
that wait, so `child.wait(5000)` waits up to 5,000 milliseconds. Zero and negative
durations expire immediately when the process has no cached exit status.
`Process.wait(timer)` instead uses an existing `Timer` as a deadline. A previously cached
exit status is returned immediately, even when the timer has expired. Otherwise,
expiry observed after the wait raises `Timeout`, including when exit readiness is
also present. The timer's budget is not restarted.

Timeout detaches the wait registration; it does not terminate or reap the child.
The caller can catch the error and wait again. If the error instead exits the
process's resource scope, ordinary `Process.release()` cleanup still terminates
and reaps a running child. This limits the process wait itself. Use the timed
`Command.run()` overload to cover its input/output transfers too.

The executable example in
[`process_capture.ptalk`](../../test_modules/cases/process/process_capture.ptalk)
captures both streams while feeding stdin, waiting for exit, and exchanging socket
data. It also exercises a nested write and closing a loop with a transfer pending.

## Hostname resolution

Explicitly import `net.lookup` and scope a
`HostLookup{"localhost", 443}` with `taking`. Each object represents one lookup.
Construction starts the native lookup;
`addresses()` waits through the current scheduler and returns an `Array[Address]`
containing IPv4 and IPv6 endpoints. Those addresses own their copied storage and
remain usable after the query closes. They can be passed directly to `TcpSocket`.
The port is numeric; this API does not look up service names.

Under `EventLoop`, lookup completion wakes the existing native event port, allowing
other jobs to run. Windows uses `GetAddrInfoExW` and its completion event. Darwin
uses the system's private asynchronous resolver interface and watches its reply
port through `kqueue`; the native callback stores the result on the receiving
thread. The backend reports an error if those entry points are unavailable.

Windows initializes Winsock on first resolver use and keeps that initialization
reference until process termination. Cancelling a lookup can signal completion
before Windows' background resolver has finished using its providers, so releasing
the last Winsock reference on query close is unsafe. Query events, result lists,
and native buffers still have per-query cleanup. Programs that do not use the
resolver do not execute this initialization.

Linux uses the glibc `getaddrinfo_a` family, discovered dynamically. This requires
those functions to be available in the process (normally glibc 2.34+ without extra
libraries); it is not a musl implementation. Libc supplies the lookup workers and
notification threads. PaulTalk adds neither a worker queue nor a thread pool.
The notification callback only signals one process-lifetime `eventfd`, without
retaining a query or entering the PaulTalk runtime. A late callback is therefore
harmless after the query has closed.

While Linux lookups are pending, a one-second fallback checks completion status
even if libc loses a notification. Normal callbacks still wake the loop. A wake
epoch forces an immediate recheck if another query drained a notification after
the current query was examined, avoiding a fallback-length delay in that race.
The blocking scheduler waits on the same descriptor and uses the same fallback.

Closing a query requests cancellation. A running Linux lookup that libc cannot
cancel must finish before its input storage can be freed, so cleanup can block.
Darwin cancellation suppresses delivery to our callback; Windows waits for native
cancellation acknowledgement. Repeated close is harmless. Lookup failures and
attempts to read a closed query raise `IOError`.

`addresses(timer)` uses the caller's existing `Timer` as a deadline and raises
`Timeout` on expiry. It leaves the query open for its owner to close or await again.
The ordinary `addresses()` call has no added deadline. `TcpSocket{host, port, timer}`
owns the lookup and carries that same timer through all subsequent connection
attempts; see [socket connections](../net/README.md).

The shared `TimedWatcher` combines a notifier with a timer, preserving the source's
own periodic status checks. An `EventLoop` uses its existing port. The blocking
scheduler uses a temporary scoped port to wait for either native readiness or
expiry; no worker thread is introduced. Its source's notification registration is
owned by that wait and detached when the wait ends.

The module remains an explicit import. The executable test is
[`lookup.ptalk`](../../test_modules/cases/network/lookup.ptalk).

## Lines

`Text.lines()` returns an `Iterable[TextView]`. Each traversal has its own
iterator, and each result refers to the source string without copying its bytes.
`File.lines()` returns an `Iterable[String]`: each traversal reads from byte
offset zero, decodes strict UTF-8, and builds one string at a time. It neither
reads the whole file first nor closes the supplied file. Scope the file with
`taking` when its lifetime should end with the operation.

For a pipe, socket, or another codepoint source, import `text.lines` and construct
`source into LineReader`. This is an `Iterator[String]`, not an iterable or a
resource owner. For example, `pipe.input() into UTF8Decoder into LineReader`
uses strict UTF-8; choosing a lossy or UTF-16 decoder changes decoding without
changing line splitting. Advancing the reader does not overwrite earlier results.
An underlying read may suspend while the reader is building a line.

All three paths recognize LF, CR, CRLF, VT, FF, NEL, Unicode line separator, and
Unicode paragraph separator. Terminators are omitted; other whitespace and blank
lines are preserved. Empty input produces no lines, an unterminated final line
is returned, and a final terminator produces no additional empty line. Thus
`"a\n\n"` produces `"a"` and `""`, while `"a\n"` produces only `"a"`.
A CR completes its line immediately; a following LF is consumed on the next
advance, avoiding a read-ahead wait before returning the completed line.

Region-backed iteration currently retains returned line storage through the
iterator's `$nxt` region. Discarding a result does not reclaim that storage while
the iterator remains live. Reading is incremental, but region memory use for a
long stream is not yet bounded by its longest line.

## Batching

`QueueScheduler` and `EventLoop` accept a function and an iterable of its arguments:

```text
loop = EventLoop{};
completed = loop.run(exchange, ports, 8);
loop.close();
```

Here `exchange(port : i32)` is an ordinary function using the default handlers.
The library constructs its coroutines and supplies the batch's `sched` binding.
The caller's `err` binding is retained. Job construction runs without an incoming
`sched`, so jobs do not capture the caller's scheduler as a forwarding parent.

The input iterator is consumed once. Each batch contains at most the requested
number of jobs and drains completely before the next batch starts. This is a
batch barrier, not a sliding concurrency window. The three-argument overload
returns the number of input items processed; the existing zero- and one-argument
overloads count dispatches. Batch size must be positive, and empty input returns
zero. Jobs already queued on the persistent scheduler are left for its ordinary
`run()` call.

An input iterator may itself suspend while filling a batch. Filling and draining
use separate installations, and a private batch object tracks progress across
producer resumptions. The temporary queues and their completed continuations
are reclaimed together. The persistent scheduler does not keep those queues.

Each batch is a resource scope. An error escaping the input iterator or dispatcher
cancels the batch's remaining jobs and releases their active resources, including
when one of those releases raises another error. Cleanup uses the caller's default
handlers. A handled error inside a function-backed job still ends that job; it
does not automatically abort the dispatcher.

Event-loop batches share a `Port` containing the native event port, its closed
state, and its poll count. The port is opened on demand and reused between batches.
`polls()` includes polling performed by those batches. `EventLoop{port}` also
allows explicit sharing: closing any loop sharing that port closes it for all
of them, and subsequent runs or waits observe the closed state.

This bounds completed-job region storage per batch. It does not yet bound the
separate parameterization allocator or cleanup records accumulated by a
suspending input iterator that lives across many batches. Use resource scopes for
the persistent loop and resources held by individual jobs, as described below.
Temporary batch loops still share the persistent port; finishing or aborting a
batch does not close that port. The persistent loop can run subsequent batches.

## Closing and cancellation

`ClosableIterator` implements `Resource`, with `release()` calling `close()`.
This covers `Input`, `Stream`, and directory iterators through the same base
interface. Their inherited `acquire()` does nothing; entering a scope does not
reopen an already closed object. A plain `for` loop does not acquire a resource
scope. Use `taking entries = FileSystem.entries(path) { ... }` to close every
scan started in that scope, including a scan stopped early by `entries.first()`.

`File` also implements `Resource`. The `FileSystem.read`, `write`, and `append`
helpers scope their `File`, including on an error exit.

EOF closes the input endpoint. Explicit input closure cancels any pending read;
waiting readers subsequently observe EOF. Close the writer separately when it
is no longer needed.

`QueueScheduler` is a `Resource`. Leaving `taking queue = QueueScheduler{} { ... }`
cancels its queued jobs and releases their active resource scopes. If one cleanup
raises, the remaining jobs are still cancelled before the error propagates.
Releasing an empty queue does nothing, and the queue can subsequently be reused.

Cancellation detaches the jobs present at entry from the scheduler's active queues.
Cleanup may suspend and enqueue new continuations; those continuations can run
without resuming the cancelled application bodies. A scoped cancellation object
keeps the detached jobs reachable and drains the remainder if a release raises.

`EventLoop` inherits `Resource` support and overrides release to close its native
port as well. `taking loop = EventLoop{} { ... }` closes it on normal
exit, nonresuming handler exit, or cancellation of the enclosing continuation.
An unscoped loop still requires an explicit `close()`.

Closing a loop calls `cancel()` on both waiting and ready continuations, running
their active `taking` scopes' cleanup without resuming their bodies. Pending conditions
are scoped while their continuations are cancelled. The event port stays open
until cleanup finishes, so cleanup can wait for notifications. Each job is removed before it is
cancelled; if its cleanup raises, the remaining jobs are still cancelled before
the error propagates. Closing an already closed, empty loop does nothing.

The loop does not close arbitrary pipe or socket endpoints. Put endpoints and
other resources used by a job in that job's resource scopes, or keep them in an
enclosing scope. `Process` is also a `Resource`: release closes its pipes,
terminates the child if it is still running, and collects its exit status.
`Command.status()` uses such a scope; plain `spawn()` leaves cleanup to its caller.
For concurrent capture, place the loop scope inside the process scope so jobs
are cancelled before the child's pipes and process handle are released.

Native requests use explicitly allocated records and transfer buffers outside
PaulTalk regions. A pipe retains its current request, each waiting reader holds
a reference, and a pending completion holds another. Storage is freed only when
those references are released. On Windows, cancellation is followed by waiting
for the operation to finish accessing its buffer; a queued completion retains
its record until it is removed from the completion port. This keeps native IO
from accessing reclaimed coroutine or region storage. Abandoning explicit
cleanup can still leak resources.

## Platform behavior

Windows uses byte-mode named pipes internally, with overlapped IO on the selected
ends. A private event loop checks [socket readiness](../net/README.md) in batches
using `WSAPoll`. A completion port handles pipe transfers, process exits and
socket waits that need individual notifications. The three wait-packet functions
are resolved from `ntdll` on first use. Each socket creates its event on demand
and shares it across waits so they preserve the `WSAEventSelect` association.
There are no callback threads or periodic polling delays. A Windows pipe becomes
associated with its first `EventLoop`; another loop cannot adopt it. Blocking
operations remain possible after association.

POSIX uses nonblocking descriptors and `poll`. Linux process notifications require
`pidfd_open` support in libc and the kernel; missing support raises `ProcErr` when
registering an asynchronous process wait. Darwin uses a process-exit `kqueue`.
Blocking process waits use `waitid` without consuming the exit status, followed by
the existing status collection. Platform layouts and constants stay in source
variants. Linux and Darwin source checks do not establish native runtime correctness.
