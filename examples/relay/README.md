# Relay

Relay is a local Windows dashboard. The PaulTalk server samples CPU use, physical memory use, process count and thread count once a second. Select a card for history or use its switch to pause or resume a feed. CSV export contains the readings received in this tab, up to 15 minutes or 9,000 samples per feed.

## Run

Use the [compiler included in this repository](../../README.md#how-to-install) and a 64-bit OpenSSL 3 installation. The Windows build script looks for the import libraries under `OPENSSL_ROOT_DIR` or next to the OpenSSL DLLs on `PATH`. You can supply the directory with `-OpenSSL`. Keep the corresponding DLLs on `PATH` at runtime.

The [build script](build.ps1) uses PowerShell. In the folder containing `examples` and `executables`, run

```powershell
.\examples\relay\build.ps1
.\temp_bin\relay.exe
```

Open [Relay](http://127.0.0.1:8711/). Use Ctrl+C to stop the server. It listens on IPv4 loopback. Use `--assets` to supply the path to the public directory if launching from another directory. Use `-Release` on the build script for an optimized build.

## Feed one dashboard into another

Leave the first instance running. In a second terminal run

```text
.\temp_bin\relay.exe --port 8712 --timeout 5000 "Peer CPU=http://127.0.0.1:8711/events/cpu"
```

Open [the second dashboard](http://127.0.0.1:8712/). Stop the first server to see the fifth feed fail independently. Restart the first server and switch that feed back on.

Each instance publishes its own four counters at `/events/cpu`, `/events/memory`, `/events/processes` and `/events/threads`. Supply up to twelve additional `name=URL` arguments. A source must return HTTP 200 with media type `text/event-stream` and one finite decimal number per event.

```text
data: 12.75

```

A blank line completes the event. A comment keeps the connection open without producing a sample. The timeout applies to each reading, starting when the producer resumes. The first reading includes connection and header setup. The default is 10,000 ms.

HTTP and HTTPS share the same request and response handling. For HTTPS, provide a trusted PEM bundle with `--ca path\to\roots.pem` to replace the context's default trust roots. This is useful for local issuers and installations without system roots. HTTPS verifies the peer certificate and the configured hostname or IP address.

## Sharing

The first subscriber starts a feed and the last subscriber leaving stops it. Each feed has one upstream connection across all tabs. Each subscriber can read the most recent value independently. If several samples arrive before a browser can consume them, the browser receives the newest value and the number skipped. Relay displays that count in the detail panel. Use a separate recorder if you need every sample.

## Source map

- [main.ptalk](main.ptalk) registers the assets, HTTP event endpoints and WebSocket handler.
- [sensors.ptalk](sensors.ptalk) starts, stops and supervises the producers. [machine.windows.ptalk](machine.windows.ptalk) supplies the four Windows counters.
- [session.ptalk](session.ptalk) handles one browser's commands and subscriptions.
- [io.selection](../../lib/io/selection.ptalk) waits for browser commands and feed updates. [io.tasks](../../lib/io/tasks.ptalk) runs operations with deadlines and cancellation. [io.broadcast](../../lib/io/broadcast.ptalk) shares the latest value.
- [http](../../lib/http) contains the protocol code and [net.tls](../../lib/net/tls) adapts OpenSSL to the stream used for TCP.
- [public](public) contains the browser client. There is no JavaScript build step.
