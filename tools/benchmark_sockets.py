import argparse
import json
import math
import statistics
import time
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import product
from pathlib import Path

from tools.socket_peer import EchoPeer, read_results
from tools.benchmark_allocators import capture, compile_case
from tools.benchmark_search import percentile, power


ROOT = Path(__file__).resolve().parent.parent
PERF = ROOT / "test_modules/perf_cases"
CONFIG = json.loads((PERF / "manifest.json").read_text(encoding="utf-8"))["interactive"]["sockets"]
SOURCE = PERF / CONFIG["file"]
OUTPUT = ROOT / "artifacts/socket_bench"
CASES = CONFIG["cases"]
VARIANTS = ("blocking", "state", "coro")


def run(executable, variant, clients, size, rounds, **peer_options):
    cpu = time.process_time()
    with EchoPeer(clients, rounds, size, **peer_options) as peer:
        args = (variant, str(peer.port), str(clients), str(size), str(rounds))
        run = capture(executable, 120, args)
        sample, output = run.sample, run.stdout
    result = read_results(output, clients, rounds)
    if len(peer.delays_ns) != clients * rounds: raise AssertionError("Missing peer timing samples")
    if min(peer.delays_ns) < peer.delay * 1e9: raise AssertionError("Peer replied before its configured delay")
    result["peer_delays_ns"] = peer.delays_ns
    if variant == "blocking":
        blocked = sum(session["blocked_reads"] + session["blocked_writes"] for session in result["sessions"])
        if result["polls"] != 0 or blocked != 0: raise AssertionError("Blocking baseline used readiness scheduling")
    result.update({"process":asdict(sample), "peer_cpu_seconds":time.process_time() - cpu, "power":power()})
    return result


def checks(executable):
    for variant in VARIANTS:
        fragmented = run(executable, variant, 3, 37, 3, fragment=3, delay=.005)
        if variant != "blocking" and sum(session["blocked_reads"] for session in fragmented["sessions"]) == 0:
            raise AssertionError("Delayed replies did not exercise read suspension")
        pressure = run(executable, variant, 2, 4 * 1024 * 1024, 1, pause=.2)
        if variant != "blocking" and sum(session["blocked_writes"] for session in pressure["sessions"]) == 0:
            raise AssertionError("Paused peer did not exercise write suspension")
        print(f"Checked {executable.stem}/{variant}: fragmented reads and send backpressure", flush=True)


def report(records):
    lines = ["# Loopback TCP", ""]
    lines.append("| Mode | Backend | Workload | Delay ms | Driver | Requests/s | Speedup | p99 ms | Peer ms | CPU ms | Commit MiB |")
    lines.append("|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|")
    baselines = {}
    for record in records:
        if record["variant"] != "blocking": continue
        key = (record["mode"], record["backend"], record["case"], record["delay_ms"])
        baselines[key] = statistics.median(sample["elapsed_ns"] for sample in record["samples"])
    for record in records:
        samples = record["samples"]
        requests = record["clients"] * record["rounds"]
        speed = statistics.median(requests * 1e9 / sample["elapsed_ns"] for sample in samples)
        latencies = [[value for session in sample["sessions"] for value in session["latencies_ns"]] for sample in samples]
        p99 = statistics.median(percentile(values, .99) for values in latencies)
        peer = statistics.median(percentile(sample["peer_delays_ns"], .5) for sample in samples)
        baseline = baselines[(record["mode"], record["backend"], record["case"], record["delay_ms"])]
        speedup = baseline / statistics.median(sample["elapsed_ns"] for sample in samples)
        cpu = statistics.median(sample["process"]["cpu_seconds"] for sample in samples) * 1000
        memory = max(sample["process"]["peak_commit_bytes"] for sample in samples) / 1048576
        label = f"| {record['mode']} | {record['backend']} | {record['case']} | {record['delay_ms']:g} | {record['variant']} |"
        lines.append(f"{label} {speed:.0f} | {speedup:.2f}x | {p99:.3f} | {peer:.3f} | {cpu:.1f} | {memory:.2f} |")
    lines.extend(("", "Peer ms is median time from a complete request to its first reply send.",))
    lines.extend(("p99 is the median of per-run p99 values. All samples are retained in the JSON.", ""))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--scale", type=int, default=1, help="Multiply requests per connection")
    parser.add_argument("--rounds", type=int, help="Override requests per connection before scaling")
    parser.add_argument("--clients", type=int, help="Override connection count")
    parser.add_argument("--delays-ms", nargs="+", type=float, default=(0.0,), help="Independent peer reply delays")
    parser.add_argument("--modes", nargs="+", choices=("debug", "release"), default=("release",))
    parser.add_argument("--backends", nargs="+", choices=("region", "gc", "bump"), default=("region",))
    parser.add_argument("--cases", nargs="+", choices=CASES, default=tuple(CASES))
    parser.add_argument("--measure-only", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--results", type=Path, default=OUTPUT / "results.json")
    options = parser.parse_args()
    if options.runs < 1: parser.error("runs must be positive")
    if options.scale < 1: parser.error("scale must be positive")
    if options.rounds is not None and options.rounds < 1: parser.error("rounds must be positive")
    if options.clients is not None and options.clients < 1: parser.error("clients must be positive")
    if any(not math.isfinite(delay) or delay < 0 for delay in options.delays_ms): parser.error("delays must be finite and nonnegative")
    options.results.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for mode, backend in product(options.modes, options.backends):
        executable = OUTPUT / "bin" / f"socket_{mode}_{backend}.exe"
        if not options.measure_only: compile_case(SOURCE, executable, ROOT / "temp_build", backend, mode, 600)
        checks(executable)
        records.extend(configurations(mode, backend, executable, options))
    if options.check_only: return
    payload = {"time":datetime.now(timezone.utc).isoformat(), "records":records}
    for record in records: measure(record)
    for repeat in range(options.runs):
        order = records[repeat % len(records):] + records[:repeat % len(records)]
        if repeat % 2: order = order[::-1]
        for record in order: record["samples"].append(measure(record))
        options.results.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    options.results.with_suffix(".md").write_text(report(records), encoding="utf-8")


def configurations(mode, backend, executable, options):
    records = []
    for name, delay, variant in product(options.cases, options.delays_ms, VARIANTS):
        dimensions = CASES[name].copy()
        if options.rounds is not None: dimensions["rounds"] = options.rounds
        if options.clients is not None: dimensions["clients"] = options.clients
        dimensions["rounds"] *= options.scale
        record = {"mode":mode, "case":name, "variant":variant, "exe":str(executable), "samples":[], "delay_ms":delay}
        records.append(record | dimensions | {"backend":backend})
    return records


def measure(record):
    args = (Path(record["exe"]), record["variant"], record["clients"], record["bytes"], record["rounds"])
    sample = run(*args, delay=record["delay_ms"] / 1000)
    label = f"{record['mode']}/{record['backend']}/{record['case']}/{record['delay_ms']:g}ms/{record['variant']}"
    print(f"{label}: {sample['elapsed_ns'] / 1e6:.3f} ms", flush=True)
    return sample


if __name__ == "__main__": main()
