# HTTP streams

The modules implement the HTTP/1.x operations used by Relay. The client has
one outstanding GET per connection. The server handles bodyless HTTP/1.1 GET
requests, sends a response, then closes the connection unless the handler
upgrades it to a WebSocket. Headers are ASCII with an 8 KiB line limit and
a 32 KiB combined limit.

## Client

The example reads one sample from the [Relay dashboard](../../examples/relay/README.md#run).
Start Relay on its default port first.

```paultalk
import http.client, io;

client = Client{};
url = URL{"http://127.0.0.1:8711/events/cpu"};
taking reply = client.get(url, "text/event-stream", Timer{5000}) {
    reply.expect("text/event-stream");
    events = EventReader{reply.body()};
    sample = events.next();
    if sample is String { IO.print(sample); }
}
```

Each response owns its transport. Keep it open while consuming its body.
Several responses from one client can stay open at once. The supplied
timer covers lookup, connection, TLS, writing the request and reading the
headers. Omitting the timer gives this work five seconds. Pass nil if an
enclosing task already supplies the deadline. A response body can end at
EOF, a declared byte length or the end of a chunked stream. A short
fixed-length body raises an error.
`EventSource{url, client}` packages the request and validation. Its
`events()` method supplies an iterator of the event data strings.
`events(deadline)` passes that timer through when opening the response. Closing
the source closes the connection. The next call to `events()` starts over.

For HTTPS, import `net.tls`, construct `client = Client{tls};` inside a
`taking tls = TLS{} { ... }` scope and close the responses inside that scope.
The portable Windows SDK links OpenSSL automatically. When building from
the repository with the separate LLVM tools, supply the OpenSSL 3 import
libraries and keep the matching DLLs on PATH. Pass a trusted PEM
file to `TLS{path}` to use a separate set of roots for that context.

## Server

A `Site` owns the request loop. Its worker count bounds open connections,
including long-lived subscriptions. `Routes` matches exact paths, ignoring
the query. `Handler.serve` receives a parsed request and a connection.
`Asset` serves preloaded content. For a stream, send the head once and use
the connection's `stream()` for the body. The HTTP layer owns the connection
until the handler returns.

`Stream.deadline(timer)` sets one absolute deadline in both directions.
Assign `read_deadline()` and `write_deadline()` separately to use different
deadlines. Nil disables a deadline. The server allows ten seconds for
headers and clears the read deadline before calling the handler. Each call
to `connection.message()` resets the write timer and returns the connection's
reusable buffered writer. Flush it before starting another message.
`send_event(connection.message(), text)` includes the flush.

`WebSocket` supports server-side text messages up to 16 KiB, including
fragmented text, ping, pong and close. The application selects acceptable
hosts and origins before upgrading. See [Relay](../../examples/relay/main.ptalk)
for a loopback-only example.
