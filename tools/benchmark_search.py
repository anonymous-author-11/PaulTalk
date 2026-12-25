import argparse
import ctypes
import hashlib
import itertools
import json
import math
import random
import re
import statistics
from ctypes import wintypes
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from ptalk_compile import compiler_driver_main
from tools.runtime_checks import RuntimeChecks
from tools.benchmark_allocators import capture, compile_case


ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "artifacts/search_bench"
SOURCE = ROOT / "test_modules/perf_cases/search/run.ptalk"
NEEDLE = b"def "
QUANTA = {"small":4096, "medium":16384, "large":65536}


class Power(ctypes.Structure):
    _fields_ = (
        ("ac", wintypes.BYTE), ("flags", wintypes.BYTE), ("percent", wintypes.BYTE),
        ("saving", wintypes.BYTE), ("seconds", wintypes.DWORD), ("full_seconds", wintypes.DWORD),
    )


def power():
    state = Power()
    if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(state)): raise ctypes.WinError()
    return {"ac":state.ac, "battery_percent":state.percent, "battery_saver":state.saving}


def matches(data: bytes) -> list[int]:
    return [match.start() for match in re.finditer(b"(?=" + re.escape(NEEDLE) + b")", data)]


def corpus(size: int, check: bool) -> dict:
    directory = OUTPUT / ("check_input" if check else "input")
    directory.mkdir(parents=True, exist_ok=True)
    paths = sorted((ROOT / "lib").rglob("*.ptalk"))
    paths = [path for path in paths if "exhibits" not in path.parts and "old_hashmaps" not in path.parts]
    contents = [(path.relative_to(ROOT).as_posix(), path.read_bytes()) for path in paths]
    contents.extend((name, (ROOT / name).read_bytes()) for name in ("AST.py", "scope.py", "parser.py"))
    contents = [(name, data) for name, data in contents if data]
    if check:
        contents = [("empty", b""), ("short", b"de"), ("repeated", b"def def xdef ")]
        contents.extend((f"boundary-{n}", b"x" * (n - 2) + b"def \ndef ") for n in QUANTA.values())
        contents.extend((f"partial-batch-{n}", b"def " * n) for n in range(1, 5))
    else:
        block = b"\n".join(data for name, data in contents)
        remaining = max(0, size - sum(len(data) for name, data in contents))
        for index in range(4):
            length = remaining // (4 - index)
            data = (block * (length // len(block) + 1))[:length].decode("utf-8", errors="ignore").encode("utf-8")
            contents.append((f"amalgamated-{index}", data))
            remaining -= length
        random.Random(731).shuffle(contents)
    records = [write_input(directory, index, name, data) for index, (name, data) in enumerate(contents)]
    listing = directory / "files.txt"
    listing.write_text("\n".join(record["path"] for record in records) + "\n", encoding="utf-8", newline="\n")
    foreground = b"\n".join((ROOT / "lib/array.ptalk").read_bytes().splitlines()[:48])
    focus = directory / "foreground.txt"
    focus.write_bytes(foreground)
    result = {"files":records, "listing":str(listing), "foreground":str(focus)}
    result.update({"bytes":sum(record["bytes"] for record in records), "foreground_matches":len(matches(foreground))})
    (directory / "manifest.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def write_input(directory: Path, index: int, name: str, data: bytes) -> dict:
    data.decode("utf-8")
    path = directory / f"{index:04}.txt"
    path.write_bytes(data)
    return {"source":name, "path":path.as_posix(), "bytes":len(data), "sha256":hashlib.sha256(data).hexdigest(), "matches":matches(data)}


def decode(stdout: str, inputs: dict, period: int) -> dict:
    values = iter(map(int, stdout.split()))
    elapsed, background, gap, found, count = itertools.islice(values, 5)
    latencies = list(itertools.islice(values, count))
    if len(latencies) != count or any(value < 0 for value in latencies): raise AssertionError("Invalid latency samples")
    if found != count * inputs["foreground_matches"]: raise AssertionError("Wrong foreground search result")
    if count < background // period or count > elapsed // period: raise AssertionError("Lost request arrivals")
    if next(values) != len(inputs["files"]): raise AssertionError("Wrong document count")
    for record in inputs["files"]:
        actual = list(itertools.islice(values, next(values)))
        if actual != record["matches"]: raise AssertionError(f"Wrong offsets: {record['source']}: {actual[:20]}")
    if list(values): raise AssertionError("Unexpected output after results")
    if not 0 <= gap <= elapsed or not 0 <= background <= elapsed: raise AssertionError("Invalid timing")
    result = {"elapsed_ns":elapsed, "background_ns":background, "max_gap_ns":gap, "requests":count, "latencies_ns":latencies}
    result.update({"mib_per_second":inputs["bytes"] * 1e9 / (elapsed * 1048576), "power":power()})
    return result


def run(exe: Path, variant: str, preset: str, inputs: dict, period: int) -> dict:
    args = (variant, preset, inputs["listing"], inputs["foreground"], "stress" if period == 1_000_000 else "frame")
    run = capture(exe, 120, args)
    sample, stdout = run.sample, run.stdout
    result = decode(stdout, inputs, period)
    result["process"] = asdict(sample)
    return result


def percentile(values: list[int], fraction: float) -> float:
    if not values: return 0.0
    return sorted(values)[max(0, math.ceil(len(values) * fraction) - 1)] / 1e6


def report(records: list[dict], inputs: dict) -> str:
    rows = ["# Interactive Search", "", f"Corpus: {inputs['bytes'] / 1048576:.2f} MiB in {len(inputs['files'])} files.", ""]
    rows.extend(("| Mode | Backend | Search | Chunk | MiB/s | p50 ms | p99 ms | Max ms | Max gap ms | Peak commit MiB |",))
    rows.append("|---|---|---|---:|---:|---:|---:|---:|---:|---:|")
    for record in records:
        samples = record["samples"]
        if not samples: continue
        latency = [value for sample in samples for value in sample["latencies_ns"]]
        speed = statistics.median(sample["mib_per_second"] for sample in samples)
        gap = max(sample["max_gap_ns"] for sample in samples) / 1e6
        memory = max(sample["process"]["peak_commit_bytes"] for sample in samples) / 1048576
        row = f"| {record['mode']} | {record['backend']} | {record['variant']} | {record['quantum']} | {speed:.1f} | "
        row += f"{percentile(latency, .5):.3f} | {percentile(latency, .99):.3f} | {percentile(latency, 1):.3f} | "
        rows.append(row + f"{gap:.3f} | {memory:.2f} |")
    rows.extend(("", "Timing excludes input loading and result printing; peak commit covers the entire process.", ""))
    return "\n".join(rows)


def audit(inputs: dict):
    checks = RuntimeChecks("region")
    executable = OUTPUT / "bin/search_audit.exe"
    with checks.runtime(ROOT / "temp_build"):
        compiler_driver_main(SOURCE, executable, build_dir=ROOT / "temp_build", timings=False)
    reports = {}
    for variant in ("sequential", "chunked", "coro"):
        args = (variant, "small", inputs["listing"], inputs["foreground"], "frame")
        run = capture(executable, 120, args)
        sample, stdout = run.sample, run.stdout
        decode(checks.read(stdout), inputs, 16_666_667)
        reports[variant] = checks.counts.copy()
        (OUTPUT / "audit.json").write_text(json.dumps(reports, indent=2) + "\n", encoding="utf-8")
        if checks.counts["live_regions"] != 0 or checks.counts["free_list_ok"] != 1: raise AssertionError(checks.counts)
        print(f"Audit {variant}: {checks.counts}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--mib", type=int, default=32)
    parser.add_argument("--modes", nargs="+", choices=("debug", "release"), default=("release",))
    parser.add_argument("--backends", nargs="+", choices=("region", "gc", "bump"), default=("region",))
    parser.add_argument("--presets", nargs="+", choices=QUANTA, default=tuple(QUANTA))
    parser.add_argument("--measure-only", action="store_true")
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--stress", action="store_true", help="Schedule foreground requests at 1 kHz instead of 60 Hz")
    parser.add_argument("--results", type=Path, default=OUTPUT / "results.json")
    options = parser.parse_args()
    if options.runs < 1 or options.mib < 1: parser.error("runs and mib must be positive")
    ctypes.windll.kernel32.SetErrorMode(3)
    before = power()
    period = 1_000_000 if options.stress else 16_666_667
    check = corpus(0, True)
    inputs = check if options.check_only else corpus(options.mib * 1048576, False)
    if options.audit:
        audit(inputs)
        return
    records = []
    for mode, backend in itertools.product(options.modes, options.backends):
        exe = OUTPUT / "bin" / f"search_{mode}_{backend}.exe"
        if not options.measure_only: compile_case(SOURCE, exe, ROOT / "temp_build", backend, mode, 600)
        configurations = [("sequential", "medium"), *itertools.product(("chunked", "coro"), options.presets)]
        for variant, preset in configurations:
            run(exe, variant, preset, check, period)
            record = {"mode":mode, "backend":backend, "variant":variant, "preset":preset, "exe":str(exe), "samples":[]}
            record["quantum"] = 0 if variant == "sequential" else QUANTA[preset]
            records.append(record)
            print(f"Checked {mode}/{backend}/{variant}/{preset}", flush=True)
    if options.check_only: return
    payload = {"time":datetime.now(timezone.utc).isoformat(), "before":before, "period_ns":period, "inputs":inputs, "records":records}
    for record in records: run(Path(record["exe"]), record["variant"], record["preset"], inputs, period)
    for repeat in range(options.runs):
        order = records[repeat % len(records):] + records[:repeat % len(records)]
        if repeat % 2: order = order[::-1]
        for record in order:
            sample = run(Path(record["exe"]), record["variant"], record["preset"], inputs, period)
            record["samples"].append(sample)
            payload["after"] = power()
            options.results.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
            label = f"{record['mode']}/{record['backend']}/{record['variant']}/{record['preset']}"
            print(f"{label}: {sample['mib_per_second']:.1f} MiB/s", flush=True)
    options.results.with_suffix(".md").write_text(report(records, inputs), encoding="utf-8")


if __name__ == "__main__": main()
