"""Benchmark individual frontend inputs or compile the compiler folder to fresh development objects."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import tempfile
from time import perf_counter

from filelock import FileLock

from compiler.bootstrap.build_inputs import digest
from compiler.check import CASES, ENTRY, FLAGS, OUT, SOURCE, TYPES, arguments, compiler_modules, compiler_sources
from compiler.bootstrap.stage import NativeStage
from ptalk_compile import CompilationJob, add_source_directories, frontend_environment


CASES_TO_TIME = (FLAGS, CASES / "named_width.ptalk", TYPES, CASES / "markers.ptalk", CASES / "parse_context.ptalk")


def measure(command, cache):
    env = os.environ.copy()
    env.pop("PTALK_DECL_CACHE", None)
    if cache is not None: env["PTALK_DECL_CACHE"] = str(cache)
    start = perf_counter()
    program = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    elapsed = round(1000 * (perf_counter() - start), 2)
    if program.returncode: raise RuntimeError(program.stderr.decode("utf-8", errors="replace") or f"Frontend exited {program.returncode}")
    return {"ms":elapsed, "ir":digest(program.stdout)}


def measure_cold(command, directory):
    with tempfile.TemporaryDirectory(dir=directory) as empty: return measure(command, empty)


def benchmark(image, directory, repeats, baseline, sources=CASES_TO_TIME):
    jobs = {}
    records = {}
    for source in sources:
        name = source.stem
        folder = directory / name
        cache = folder / "cache"
        cache.mkdir(parents=True)
        command = arguments(source, image, folder)
        reference = measure(command, None)
        first = measure(command, cache)
        if first["ir"] != reference["ir"]: raise AssertionError(f"{name}: cold cache changed the IR")
        source_hash = digest(source.read_bytes())
        records[name] = dict(source=source_hash, ir=reference["ir"], uncached=[], cold=[], warm=[])
        entries = list(cache.iterdir())
        records[name].update(cache_entries=len(entries), cache_bytes=sum(path.stat().st_size for path in entries))
        jobs[name] = {"uncached":command, "cold":command, "warm":command}
        if baseline:
            older = [baseline, *command[1:]]
            records[name]["baseline_ir"] = measure(older, None)["ir"]
            records[name]["baseline"] = []
            jobs[name]["baseline"] = older
    rng = random.Random(172)
    order = [(name, mode) for name, modes in jobs.items() for mode in modes]
    for _ in range(repeats):
        rng.shuffle(order)
        for name, mode in order:
            cache = directory / name / "cache" if mode == "warm" else None
            if mode == "cold": run = measure_cold(jobs[name][mode], directory / name)
            else: run = measure(jobs[name][mode], cache)
            expected = records[name]["baseline_ir" if mode == "baseline" else "ir"]
            if run["ir"] != expected: raise AssertionError(f"{name}: {mode} changed the IR")
            records[name][mode].append(run["ms"])
    return records


def emit_object(source, mlir, root):
    output = mlir.with_suffix(".obj" if os.name == "nt" else ".o")
    job = CompilationJob(source, output, root / "build", debug=True, timings=False)
    job.external_object(job.input, mlir.read_bytes(), output)
    return output.stat().st_size


def object_benchmark(image, repeats, root, catalog):
    start = perf_counter()
    sources = SOURCE
    stage = NativeStage(ENTRY, image, "temp_build", debug=True, timings=False)
    files = {p:root / p.relative_to(sources).with_suffix(".mlir") for p in compiler_modules(stage.target)}
    for output in files.values(): output.parent.mkdir(parents=True, exist_ok=True)
    if catalog is None:
        with compiler_sources(OUT):
            add_source_directories(stage.input.path)
            stage.resolve_graph()
            stage.write_catalog(root)
        catalog = root / "imports"
    env = frontend_environment(stage.build.root, image)
    setup = perf_counter() - start
    print(f"Project setup for {len(files)} modules took {setup:.2f} s.", flush=True)
    results = []
    for _ in range(repeats):
        start = perf_counter()
        stage.run_workers(image, env, root, files, catalog)
        emitted = perf_counter()
        paths = sorted(files, key=lambda p: -files[p].stat().st_size)
        with ProcessPoolExecutor(4) as pool:
            jobs = [pool.submit(emit_object, p, files[p], root) for p in paths]
            total = sum(job.result() for job in jobs)
        result = dict(modules=len(paths), frontend=emitted-start, wall=perf_counter()-start, object_bytes=total)
        results.append(result)
        print(json.dumps(result), flush=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    hashes = {str(p.relative_to(sources)):digest(p.read_bytes()) for p in files}
    report = root / f"timing-{stamp}.json"
    record = dict(image=digest(image.read_bytes()), sources=hashes, setup=setup, runs=results)
    record["catalog"] = digest(catalog.read_bytes())
    report.write_text(json.dumps(record, indent=2))
    print(f"Median source to objects: {statistics.median(row['wall'] for row in results):.2f} s")
    print(report)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--image", type=Path)
    cli.add_argument("--objects", action="store_true", help="Compile all compiler sources to fresh objects with four workers")
    cli.add_argument("--catalog", type=Path, help="Use this prepared --project import catalog for a whole-folder benchmark")
    cli.add_argument("--compare", type=Path, help="Interleave an earlier executable on the same inputs")
    cli.add_argument("--source", type=Path, action="append", help="Measure this source instead of the controls; repeatable")
    cli.add_argument("--repeats", type=int, help="Defaults to one whole-folder build or seven single-module samples")
    args = cli.parse_args()
    repeats = args.repeats if args.repeats is not None else (1 if args.objects else 7)
    if repeats < 1: cli.error("repeats must be positive")
    image = (args.image or OUT / ("frontend-stage.exe" if args.objects else "frontend.exe")).resolve()
    if args.objects:
        if args.source or args.compare: cli.error("--objects takes the whole compiler folder and one executable")
        root = OUT / "object-benchmark"
        root.mkdir(parents=True, exist_ok=True)
        with FileLock(root / "run.lock"): object_benchmark(image, repeats, root, args.catalog)
        raise SystemExit(0)
    if args.catalog: cli.error("--catalog requires --objects")
    with tempfile.TemporaryDirectory(dir=OUT) as tmp:
        sources = [path.resolve() for path in args.source] if args.source else CASES_TO_TIME
        if len({p.stem for p in sources}) != len(sources): cli.error("Measured sources must have distinct names")
        results = benchmark(image, Path(tmp), repeats, args.compare, sources)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    report = OUT / f"frontend-controls-{stamp}.json"
    images = {"current":digest(image.read_bytes())}
    if args.compare: images["baseline"] = digest(args.compare.read_bytes())
    report.write_text(json.dumps({"images":images, "cases":results}, indent=2))
    print("Source               Uncached ms    Cold ms    Warm ms    Baseline ms")
    for name, row in results.items():
        baseline = f"{statistics.median(row['baseline']):14.1f}" if args.compare else ""
        uncached, cold, warm = (statistics.median(row[mode]) for mode in ("uncached", "cold", "warm"))
        print(f"{name:20s} {uncached:11.1f} {cold:10.1f} {warm:10.1f}{baseline}")
    print(report)
