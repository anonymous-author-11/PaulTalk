import selectors
import socket
import threading
import time
from dataclasses import dataclass
from itertools import islice


@dataclass
class Connection:
    socket: socket.socket
    received: int = 0
    remaining: int = 0
    rounds: int = 0
    ready_at: float = 0.0
    received_at: int = 0


class EchoPeer:
    def __init__(self, clients=1, rounds=1, size=1, fragment=65536, delay=0.0, pause=0.0, pattern=b"*", half_close=False, host="127.0.0.1"):
        self.clients = clients
        self.rounds = rounds
        self.size = size
        self.fragment = bytes([42]) * min(fragment, size)
        self.pattern = pattern
        self.half_close = half_close
        self.delay = delay
        self.pause = pause
        self.completed = 0
        self.delays_ns = []
        self.error = None
        self.stopped = threading.Event()
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.listener = socket.socket(family)
        self.listener.bind((host, 0))
        self.listener.listen(clients)
        self.listener.setblocking(False)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, name="socket-peer", daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, typ, value, traceback):
        self.stopped.set()
        self.thread.join(5)
        self.listener.close()
        if self.thread.is_alive(): raise RuntimeError("Socket peer did not stop")
        if typ is not None: return
        if self.error is not None: raise self.error
        if self.completed != self.clients: raise AssertionError(f"Only {self.completed}/{self.clients} clients completed")

    def serve(self):
        connections = []
        poll = selectors.DefaultSelector()
        try:
            poll.register(self.listener, selectors.EVENT_READ)
            self.dispatch(poll, connections)
        except (OSError, AssertionError) as error:
            self.error = error
        finally:
            poll.close()
            for connection in connections: connection.socket.close()

    def dispatch(self, poll, connections):
        while not self.stopped.is_set() and self.completed < self.clients:
            self.turn(poll, connections)

    def turn(self, poll, connections):
        now = time.perf_counter()
        delayed = [connection for connection in connections if connection.ready_at > 0]
        for connection in delayed:
            if connection.ready_at > now: continue
            connection.ready_at = 0.0
            events = selectors.EVENT_WRITE if connection.remaining else selectors.EVENT_READ
            poll.register(connection.socket, events, connection)
        deadlines = [connection.ready_at for connection in delayed if connection.ready_at > now]
        timeout = min(.05, min(deadlines) - now) if deadlines else .05
        for key, events in poll.select(timeout):
            if key.fileobj is self.listener: self.accept(poll, connections)
            else: self.transfer(poll, key.data, events)

    def accept(self, poll, connections):
        peer, address = self.listener.accept()
        peer.setblocking(False)
        peer.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        connection = Connection(peer)
        connections.append(connection)
        if self.pause:
            connection.ready_at = time.perf_counter() + self.pause
            return
        poll.register(peer, selectors.EVENT_READ, connection)

    def transfer(self, poll, connection, events):
        try:
            if events & selectors.EVENT_READ: self.receive(poll, connection)
            else: self.send(poll, connection)
        except BlockingIOError:
            return

    def receive(self, poll, connection):
        if connection.rounds == self.rounds:
            if connection.socket.recv(1) != b"*": raise AssertionError("Missing write after read EOF")
            self.finish(poll, connection)
            return
        data = connection.socket.recv(min(65536, self.size - connection.received))
        if not data: raise AssertionError("Client closed before completing its requests")
        valid = data.count(42) == len(data)
        if self.pattern != b"*": valid = data == self.payload(connection.received, len(data))
        if not valid: raise AssertionError("Incorrect request bytes")
        connection.received += len(data)
        if connection.received != self.size: return
        connection.remaining = self.size
        connection.received_at = time.perf_counter_ns()
        if self.delay:
            poll.unregister(connection.socket)
            connection.ready_at = connection.received_at / 1e9 + self.delay
            return
        poll.modify(connection.socket, selectors.EVENT_WRITE, connection)

    def send(self, poll, connection):
        data = self.fragment[:connection.remaining]
        if self.pattern != b"*": data = self.payload(self.size - connection.remaining, len(data))
        count = connection.socket.send(data)
        if count and connection.remaining == self.size:
            self.delays_ns.append(time.perf_counter_ns() - connection.received_at)
        connection.remaining -= count
        if connection.remaining: return
        connection.rounds += 1
        connection.received = 0
        if connection.rounds < self.rounds:
            poll.modify(connection.socket, selectors.EVENT_READ, connection)
            return
        if self.half_close:
            connection.socket.shutdown(socket.SHUT_WR)
            poll.modify(connection.socket, selectors.EVENT_READ, connection)
            return
        self.finish(poll, connection)

    def payload(self, offset, count):
        start = offset % len(self.pattern)
        return (self.pattern * ((start + count) // len(self.pattern) + 1))[start:start + count]

    def finish(self, poll, connection):
        poll.unregister(connection.socket)
        connection.socket.close()
        self.completed += 1


def read_results(output: str, clients: int, rounds: int) -> dict:
    values = iter(map(int, output.split()))
    elapsed, polls, count = islice(values, 3)
    if elapsed <= 0 or polls < 0 or count != clients: raise AssertionError("Invalid benchmark result header")
    sessions = []
    for index in range(clients):
        reads, writes, blocked_reads, blocked_writes, completed = islice(values, 5)
        latencies = list(islice(values, completed))
        if completed != rounds or len(latencies) != rounds: raise AssertionError("Wrong number of replies")
        if any(value <= 0 for value in latencies): raise AssertionError("Invalid latency")
        if not 0 <= blocked_reads <= reads or not 0 <= blocked_writes <= writes: raise AssertionError("Invalid I/O counts")
        record = {"reads":reads, "writes":writes, "blocked_reads":blocked_reads, "blocked_writes":blocked_writes}
        sessions.append(record | {"latencies_ns":latencies})
    if list(values): raise AssertionError("Unexpected trailing output")
    return {"elapsed_ns":elapsed, "polls":polls, "sessions":sessions}
