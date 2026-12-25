# Socket readiness

Import `net` for TCP and UDP sockets, streams, the selector and the event
loop. Import `net.lookup` for the resolver itself. For an HTTP client or
server using these streams see [HTTP streams](../http/README.md).

The socket API supplies nonblocking sockets, single-socket readiness conditions,
and a multi-socket selector. Its `EventLoop` is the shared implementation in
`io.loop`, supporting socket readiness, pipe transfers, file transfers, timers,
and process waits. The resolver is `HostLookup`.

`TcpSocket{host, port}` resolves a hostname or numeric IP string and returns a
connected socket. Resolution and connection waits use the current `sched`.
The first address family keeps the resolver's preference; IPv4 and IPv6 addresses
are interleaved while preserving order within each family. A pending connection
gets a 250 ms head start before the next attempt begins. A definite failure starts
the next attempt sooner. The first success wins, and all other sockets are closed.
There is no added overall timeout: OS connection limits and cancellation still apply.
Resolution completes before connection attempts begin; DNS queries are not raced.

For a caller-selected deadline, pass a timer:

```text
taking stream = TcpSocket{"example.com", 80, Timer{5000 as i64}} into Stream {
    // Use the connected stream.
}
```

The timer starts when constructed. The same budget covers hostname lookup and
all connection attempts, including the intervals between attempts. Passing a timer
already used by earlier work preserves its remaining budget. An expired timer
raises `Timeout` (an `IOError`) before starting lookup; expiry observed after a wait
also wins over readiness. Omitting the timer leaves the operation without an added
deadline. `TcpSocket.connect(addresses, timer)` applies a deadline to an existing
address collection.

Timeout exits close all attempted sockets and the owned lookup. It does not forcibly
interrupt synchronous native setup or cleanup: cancellation acknowledgement can
delay return, particularly when libc cannot cancel an in-progress lookup. The
deadline therefore limits cooperative waiting, not the duration of native cleanup.

`TcpSocket{addresses}` applies the same connection policy to a nonempty
`Collection[Address]`. In contrast, `TcpSocket{Address{ip, port}}` starts one
nonblocking attempt. If `connected()` is false, await `SingleWatcher{socket, true}`,
then call `finish_connect()` to check the connection result. Readiness can represent
an error; it is not proof of success.
`nodelay(true)` disables Nagle's algorithm. `close()` remains explicit and idempotent.
After connection completion, `blocking(true)` makes reads and writes wait in the
OS; `blocking(false)` restores nonblocking mode. The default remains nonblocking.

`TcpSocket` and `Stream` support resource scopes. For example,
`taking stream = TcpSocket{"example.com", 80} into Stream { ... }` closes the stream's
socket on normal exit, a nonresuming handler exit, or cancellation of the enclosing
continuation. Suspending alone leaves it open. `TcpSocket.close()` still attempts
to close the socket if closing its Windows readiness event raises an error.

`read(buffer, count)` and `write(buffer, count)` return the transferred byte
count, or `nil` when the operation would block. Reads of a positive count return
zero at EOF. Partial transfers are normal. Buffers must be large enough for the
requested count. These calls operate at the beginning of the supplied buffer;
they do not retain its address after returning.

`SingleWatcher{socket, writing}` watches one socket's read or write readiness.
`Stream` delegates waiting to its transport. Ordinary `next()` and
`write_from()` calls can suspend. A wait ends when the socket is ready or
closed, or the caller cancels the operation. A timed wait may also expire.

`Selector{slots}` allocates a table with initially disabled slots. `set(index, socket,
writing)` watches either read or write readiness; `clear(index)` disables a slot.
`wait(milliseconds)` returns the number of signalled slots; zero requests an
immediate check, and -1 requests an indefinite wait. At least one slot must be
enabled when waiting. `ready(index)` includes errors and hangup, so retry the
corresponding socket operation to distinguish data, EOF, and errors. Changing a
slot clears its previously reported readiness. Remove a socket from the table
before closing it if the table will be used again.

`SingleWatcher` and `Selector` extend `SocketWatcher`, which shares their readiness
checks and notification registration. `SocketWatcher` extends `Notifier`, the
interface for participating in a combined wait through the native event-port backend.
`Notifier` extends `Waitable`. For both socket implementations, `wait()` blocks
using the native poll operation, while `await()` uses the current `sched`.
Notifiers first check readiness and invoke the handler only when nothing is
ready. The default `BlockingScheduler` blocks and resumes the continuation; an
installed scheduler may retain the watcher and continuation instead. After
resumption, retry the socket operation as usual.
Close the event loop when finished. This cancels its registrations and queued jobs,
running those jobs' active resource scopes. Otherwise close sockets separately.
See [process IO](../io/README.md) for
the common loop's lifecycle and current validation status.

An `EventLoop{}` checks recently blocked sockets together. It can sleep in
one `WSAPoll` or `poll` call up to the nearest timer deadline. Scanning
hundreds of idle sockets for each request is expensive. When at most one
in 32 sockets is ready in a batch of at least 32, the loop registers the
remaining waits individually with the port. A resumed socket joins the
next batch if it blocks again.

When the loop must sleep on a pipe or another native completion too, it
registers the outstanding socket waits on the same port before sleeping.
Loops with an explicitly shared port use individual registrations throughout.
On Windows these registrations use shared per-socket `WSAEventSelect`
events and wait-completion packets. A wait keeps the socket's control
record alive through close. The next retry observes closure even if the OS
has reused the handle for another socket.

On Windows, socket construction balances `WSAStartup` with `WSACleanup` at close.
POSIX uses `poll`, `ioctl(FIONBIO)`, and `recv`/`send`. Linux and Darwin differences remain in
source variants, including sockaddr headers, ioctl constants, poll count types,
socket error options, and SIGPIPE suppression. Validation and native failures
raise `IOError` through the current `err` handler.

The native poll operation has no coroutine dependency. A selector represents one
combined wait: one continuation can wait until any enabled slot becomes ready. Selector
slots do not correspond to the scheduler's separate waiting continuations.
Socket waits register notifications but do not submit a read or write buffer to
the kernel. No socket buffer pinning or change to coroutine stack storage is needed
for this readiness-based protocol.

Windows linking includes `Ws2_32.lib`. The POSIX implementations require no
additional link library. Windows is the primary test platform. Linux and
Darwin source compilation alone does not establish native runtime correctness.
