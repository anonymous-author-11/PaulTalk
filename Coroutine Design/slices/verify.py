"""Build and exercise the isolated stack-slice prototype with the project's tools."""

import os
import subprocess
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from compilation_target import CompilationTarget


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TOOLS = ROOT / "executables"
DATA = ROOT / "data_files"
TARGET = CompilationTarget.host()
CODEGEN = ["--frame-pointer=all", "--no-stack-slot-sharing", "--no-stack-coloring", "--join-liveintervals=false"]
API = "scoped,ask,resume,deferred,stack_size,defer_park,defer_request"


def run(*args) -> str:
    return subprocess.run([str(arg) for arg in args], check=True, stdout=subprocess.PIPE, text=True).stdout.strip()


def object_file(work: Path, name: str, *inputs: Path) -> Path:
    module = work / "input.bc"
    optimized = work / "optimized.bc"
    obj = work / (name + TARGET.object_suffix)
    run(TOOLS / "llvm-link", *inputs, "-o", module)
    run(TOOLS / "opt", module, "-passes=internalize,globaldce,default<O3>,verify", "-internalize-public-api-list=main", "-o", optimized)
    run(TOOLS / "llc", *CODEGEN, optimized, "-filetype=obj", "-o", obj)
    return obj


def check_native(work: Path) -> None:
    flags = ["-Wall", "-Wextra", "-Werror", "-O2", "-fno-omit-frame-pointer", f"-DCALL_HOME={TARGET.call_home}"]
    frames = work / ("frames" + TARGET.object_suffix)
    run(TOOLS / "clang", *flags, "-c", ROOT / "test_modules/cases/coroutines/coro_frames.c", "-o", frames)
    libraries = [DATA / "region_runtime.ll", DATA / "borrow_runtime.ll", *TARGET.utility_paths(DATA)]
    for name in ("check", "lifetime", "immediate"):
        source = work / (name + ".bc")
        run(TOOLS / "clang", *flags, "-emit-llvm", "-c", HERE / (name + ".c"), "-o", source)
        obj = object_file(work, name, HERE / "runtime.ll", *libraries, source)
        exe = work / (name + ".exe")
        run(TOOLS / "clang", obj, frames, "-fuse-ld=lld", "-o", exe)
        print(run(exe), flush=True)
        if name == "immediate":
            print(run(exe, "deferred"), flush=True)


def build(work: Path, name: str) -> Path:
    source = HERE / (name + ".mini")
    output = work / ("debug" + TARGET.object_suffix)
    args = ["--debug", "--build-dir", work / "cache", "--save-temps", work / "saved", "-o", output]
    run(TOOLS / "paultalk", "compile", source, *args)
    pre = work / "pre.bc"
    run(TOOLS / "opt", work / "saved/program.bc", "-passes=lto-pre-link<O3>,verify", "-o", pre)
    obj = object_file(work, name, work / "api.bc", pre)
    exe = work / (name + ".exe")
    run(*TARGET.linker_command(TOOLS / "clang", TOOLS / "lld", obj, exe, "region"))
    return exe


def check_paultalk(work: Path) -> None:
    runtime = work / "runtime.bc"
    run(TOOLS / "llvm-link", HERE / "runtime.ll", HERE / "paultalk.ll", HERE / "entries.ll", "-o", runtime)
    run(TOOLS / "opt", runtime, "-passes=internalize,globaldce,verify", "-internalize-public-api-list=" + API, "-o", work / "api.bc")
    output = run(build(work, "typed"))
    if output.split() != ["42", "43", "0", "52", "53", "53"]:
        raise AssertionError(output)
    print("Typed replies passed", flush=True)
    exchange = build(work, "exchange")
    for mode in ("scoped", "named", "deferred"):
        samples = [int(run(exchange, 1000000, mode)) / 1000000 for _ in range(5)]
        print(f"{mode} exchange {median(samples):.1f} ns", flush=True)
    waves = build(work, "waves")
    for mode in ("named", "indirect"):
        samples = [run(waves, 32, 32768, 1, mode).split() for _ in range(5)]
        elapsed = median(int(ns) for _, ns in samples)
        print(f"{mode} resume and yield {elapsed / (32 * 32768):.1f} ns, {samples[0][0]} bytes per slice")


if __name__ == "__main__":
    os.environ["PTALK_HOME"] = str(ROOT)
    os.environ["PATH"] = str(TOOLS) + os.pathsep + os.environ["PATH"]
    with TemporaryDirectory(prefix="slices-", dir=ROOT / "artifacts") as directory:
        check_native(Path(directory))
        check_paultalk(Path(directory))
