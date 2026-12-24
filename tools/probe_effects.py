import argparse
import ctypes
from dataclasses import dataclass
from itertools import product
import json
from pathlib import Path
import re
import subprocess

from compilation_target import CompilationTarget
from ptalk_compile import OptimizationSettings, remove_fluff
from tools import llvm_body as quality


PROJECT = Path(__file__).resolve().parent.parent
ROOT = PROJECT / "temp_coroutine_design"
DATA = PROJECT / "data_files"
TOOLS = PROJECT / "executables"
CASES = {
    "immediate": ("resume_handler", "effect_work", 19, 0),
    "outlined": ("outlined_handler", "effect_work_outlined", 19, 0),
    "queued": ("queue_handler", "effect_work", 21, 2),
    "queued_outlined": ("queue_handler", "effect_work_outlined", 21, 2),
    "loop": ("resume_handler", "effect_loop", 29, 0),
    "dynamic": ("resume_handler", "effect_loop", 29, 0),
    "queued_loop": ("queue_handler", "effect_loop", 37, 8),
    "abort": ("abort_handler", "effect_abort_work", 11, 0),
    "channels": ("tag_handler", "tag_work", 19, 0),
    "channels_outlined": ("tag_handler_outlined", "tag_work_outlined", 19, 0),
    "channels_queued": ("tag_queue_handler", "tag_queue_work", 21, 2),
    "channels_queued_outlined": ("tag_queue_handler", "tag_queue_work_outlined", 21, 2),
    "forward": ("forward_base", "forward_work", 7, 0),
    "nested": ("tag_handler", "nested_work", 13, 0),
    "memory": ("memory_handler", "memory_work", 19, 0),
    "memory_outlined": ("memory_handler_outlined", "memory_work_outlined", 19, 0),
}


def command(args, source=None):
    result = subprocess.run(args, input=source, capture_output=True, text=True, timeout=90)
    if result.returncode: raise RuntimeError(f"{args}\n{result.stderr}")
    return result.stdout


@dataclass(frozen=True)
class ProbeResult:
    ir: str
    stdout: str


def run_probe(source_text, output, debug, backend, region_runtime=None, native_options=()) -> ProbeResult:
    source = output.with_name(output.name + "_input.ll")
    source.write_text(source_text)
    target = CompilationTarget.host()
    allocator = "region_runtime.ll" if backend == "region" else "no_region_runtime.ll"
    modules = [source, DATA / "utils.ll", region_runtime or DATA / allocator, DATA / "bump_allocator.ll"]
    modules.extend(target.utility_paths(DATA))
    modules.append(DATA / "datalayout.ll")
    linked = command([TOOLS / "llvm-link.exe", *modules, "-S"])
    linked = re.sub(r'^target triple = .*$', f'target triple = "{target.triple}"', linked, flags=re.M)
    output.with_name(output.name + "_linked.ll").write_text(linked)
    settings = OptimizationSettings(debug)
    if debug:
        optimized = command([TOOLS / "opt.exe", "-S", "--passes=always-inline"], linked)
    else:
        bitcode = output.with_suffix(".bc")
        lto = output.with_name(output.name + "_lto.bc")
        command([TOOLS / "opt.exe", "--thinlto-bc", "--unified-lto", "-o", bitcode], linked)
        passes = "--lto-newpm-passes=lto-pre-link<O3>,default<O3>"
        lld = [TOOLS / "lld.exe", "-flavor", "gnu", bitcode, "--lto=full", passes, "--lto-emit-llvm", "-o", lto]
        command([*lld, *settings.lto_options])
        optimized = command([TOOLS / "opt.exe", lto, "-S", "--strip-debug"])
    hoist = [TOOLS / "opt.exe", "-S", "--bugpoint-enable-legacy-pm", "--alloca-hoisting"]
    optimized = command(hoist, optimized)
    # Make optimized fixture definitions linkable without influencing optimization.
    optimized = re.sub(r"(?m)^(define|@[^\s]+ =) (?:internal|private) ", r"\1 hidden ", optimized)
    optimized_path = output.with_name(output.name + "_optimized.ll")
    optimized_path.write_text(optimized)
    ir = remove_fluff(optimized, optimized_path)
    command([TOOLS / "opt.exe", "--passes=verify", "--disable-output"], ir)
    output.with_suffix(".ll").write_text(ir)
    native = [TOOLS / "llc.exe", output.with_suffix(".ll"), *settings.llc_options, *native_options, *target.llc_options]
    native.extend([f"-mtriple={target.triple}", "-filetype=obj", "-o", output.with_suffix(".obj")])
    command(native)
    link = target.linker_command(TOOLS / "clang.exe", TOOLS / "lld.exe", output.with_suffix(".obj"), output, backend)
    command(link)
    ctypes.windll.kernel32.SetErrorMode(3)
    run = subprocess.run([output.with_suffix(".exe")], capture_output=True, text=True, timeout=10)
    if run.returncode: raise RuntimeError(f"{output.name}: exit {run.returncode}\n{run.stdout}\n{run.stderr}")
    return ProbeResult(ir, run.stdout)


def probe(case, debug, backend, trace=False):
    method, work, expected, copies = CASES[case]
    mode = "debug" if debug else "release"
    output = ROOT / f"effect_{case}_{mode}_{backend}"
    runtime = (DATA / "coro_runtime.ll").read_text()
    fixture = (PROJECT / "Coroutine Design/effects.ll").read_text()
    if case == "dynamic":
        fixture += '''
@effect_limit = weak global i32 8
define internal i32 @effect_count() noinline {
  %count = load i32, ptr @effect_limit
  ret i32 %count
}
'''
        fixture = fixture.replace("@effect_loop() {\nentry:\n", "@effect_loop() {\nentry:\n  %count = call i32 @effect_count()\n")
        fixture = fixture.replace("%more = icmp ult i32 %next, 8", "%more = icmp ult i32 %next, %count")
    if trace: fixture = fixture.replace("@effect_debug = internal constant i1 false", "@effect_debug = internal constant i1 true")
    entry = f"""
@effect_format = private constant [13 x i8] c"%d %d %d %d\\0A\\00"
define i32 @main() "disable-tail-calls"="true" {{
  call void @setup_landing_pad(i32 0, ptr null)
  %result = call i32 @effect_case(ptr @{method}, ptr @{work})
  %saves = load i32, ptr @effect_saves
  %restores = load i32, ptr @effect_restores
  %failure = load i32, ptr @effect_failure
  call i32 (ptr, ...) @printf(ptr @effect_format, i32 %result, i32 %saves, i32 %restores, i32 %failure)
  ret i32 0
}}
define void @report_exception({{ ptr, ptr }} %exception) {{
  call void @abort()
  unreachable
}}
"""
    probe_result = run_probe(runtime + fixture + entry, output, debug, backend)
    ir, stdout = probe_result.ir, probe_result.stdout
    print(f"{case} {mode} {backend}: stdout={stdout!r}", flush=True)
    expected_output = f"{expected} {copies} {copies} 0\n"
    if not trace and stdout != expected_output: raise AssertionError(f"Expected {expected_output!r}; got {stdout!r}")
    body = quality.main_body(ir)
    calls = quality.main_calls(body)
    lines = sum(not quality.is_terminator(line) for line in body)
    inline_cases = ("immediate", "loop", "dynamic", "abort", "channels", "forward", "nested", "memory")
    if not debug and not trace and case in inline_cases:
        allocation = r"^(Allocate.*|malloc|calloc|free|bump_malloc.*|CreateRegion.*|RemoveRegion.*|RemoveInternal)$"
        copying = r"^((llvm\.)?(memcpy|memset).*|require_buf|commit_stack|effect_restore|effect_jump|jump_after_copy)$"
        forbidden = (allocation, copying)
        quality.assert_forbidden_calls(case, body, forbidden)
        indirect = [call for call in calls if re.search(r"\bcall\b[^@\n]*%[\w.$]+\(", call)]
        if indirect: raise AssertionError(f"{case} retains indirect calls: {indirect}")
    print(f"main: {lines} non-terminator lines; {len(calls)} calls", flush=True)
    size = output.with_suffix(".exe").stat().st_size
    return {"case":case, "mode":mode, "backend":backend, "output":stdout, "lines":lines, "calls":calls, "bytes":size}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=(*CASES, "all"))
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--backend", choices=("region", "bump"), default="region")
    args = parser.parse_args()
    ROOT.mkdir(exist_ok=True)
    cases = CASES if args.case == "all" else (args.case,)
    modes = (False, True) if args.case == "all" else (args.debug,)
    backends = ("region", "bump") if args.case == "all" else (args.backend,)
    results = [probe(case, debug, backend, args.trace) for case, debug, backend in product(cases, modes, backends)]
    report = ROOT / f"effect_{args.case}_results.json"
    report.write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__": main()
