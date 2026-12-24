import argparse
import json
import re

from tools import llvm_body as quality
from tools.probe_delimited import probe
from tools.probe_effects import PROJECT, ROOT, run_probe


TRACE = '''
@fresh_crash_format = private constant [26 x i8] c"fault: main+%lld addr=%p\\0A\\00"
declare ptr @AddVectoredExceptionHandler(i32, ptr)
declare i32 @fflush(ptr)
declare void @ExitProcess(i32) noreturn
define i32 @fresh_crash(ptr %pointers) {
  %record = load ptr, ptr %pointers
  %ip_slot = getelementptr i8, ptr %record, i64 16
  %ip = load ptr, ptr %ip_slot
  %fault_slot = getelementptr i8, ptr %record, i64 40
  %fault = load ptr, ptr %fault_slot
  %ip_int = ptrtoint ptr %ip to i64
  %main_int = ptrtoint ptr @main to i64
  %offset = sub i64 %ip_int, %main_int
  call i32 (ptr, ...) @printf(ptr @fresh_crash_format, i64 %offset, ptr %fault)
  call i32 @fflush(ptr null)
  call void @ExitProcess(i32 99)
  unreachable
}
'''


LOCALS = '''define internal void @delim_immediate(i32 %argument, ptr %task) {
  %values = alloca [2 x i32], align 16
  %extra_slot = getelementptr inbounds [2 x i32], ptr %values, i32 0, i32 1
  %product = mul i32 %argument, 7
  %extra = add i32 %product, 3
  store i32 %argument, ptr %values
  store i32 %extra, ptr %extra_slot
  %old = load i32, ptr @delim_total
  %before = add i32 %old, %argument
  store i32 %before, ptr @delim_total
  call void @delim_run(ptr %task, ptr null)
  call void @delim_clobber(i64 42)
  %first = call i32 @delim_read(ptr %values, i64 0)
  %second = call i32 @delim_read(ptr %values, i64 1)
  %sum = add i32 %first, %second
  %after = load i32, ptr @delim_total
  %result = add i32 %after, %sum
  store i32 %result, ptr @delim_total
  %returns = load i32, ptr @delim_returns
  %next = add i32 %returns, 1
  store i32 %next, ptr @delim_returns
  ret void
}'''


def frames(case, debug, backend, count=4, trace=False):
    control_case = "dynamic_values" if case in ("locals", "local_heap") else case
    control = probe(control_case, debug, backend, copy=True, count=count)
    mode = "debug" if debug else "release"
    suffix = f"_n{count}" if count != 4 else ""
    path = ROOT / f"delimited_{control_case}_{mode}_{backend}{suffix}_copy_input.ll"
    source = path.read_text()
    if case in ("locals", "local_heap"):
        handler = LOCALS
        if case == "local_heap":
            allocation = '''%region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  %region = load ptr, ptr %region_slot, !tbaa !11
  %values = call noalias ptr @Allocate(ptr %region, i64 8)'''
            handler = handler.replace("%values = alloca [2 x i32], align 16", allocation)
        source = re.sub(r"define internal void @delim_immediate[\s\S]+?\n}", handler, source)
        # Interposable definitions model native callees whose accesses cannot be scalarized at the call site.
        source = source.replace("define internal i32 @delim_read", "define weak i32 @delim_read")
        source = source.replace("define hidden void @delim_clobber", "define weak void @delim_clobber")
    source = source.replace("call void @delim_invoke(", "call void @fresh_invoke(")
    # This experiment covers resident bodies only; queued snapshots remain a separate control.
    source = source.replace("%same = and i1 %resident, false", "%same = and i1 %resident, true")
    allocate = re.search(r"allocate:\n  %created = call noalias ptr @CreateRegion\(\)[\s\S]+?  br label %call", source)[0]
    outlined = "allocate:\n  %record = call ptr @fresh_backup()\n  %created = call ptr @region_of(ptr %record)\n  br label %call"
    source = source.replace(allocate, outlined)
    source += (PROJECT / "Coroutine Design/fresh_frames.ll").read_text()
    if trace:
        setup = "  call void @setup_landing_pad(i32 0, ptr null)"
        source = source.replace(setup, setup + "\n  call ptr @AddVectoredExceptionHandler(i32 0, ptr @fresh_crash)")
        source += TRACE
    for name in ("delim_run", "fresh_invoke", "delim_resume"):
        function = re.search(rf"define internal void @{name}\([\s\S]+?\n}}", source)[0]
        changed = function.replace("call ptr @llvm.stacksave() memory(none)", "call ptr @fresh_sp()")
        changed = changed.replace("call ptr @llvm.localaddress() memory(none)", "call ptr @fresh_fp()")
        source = source.replace(function, changed)
    source += '''
declare i64 @llvm.read_register.i64(metadata)
define internal ptr @fresh_sp() alwaysinline {
  %bits = call i64 @llvm.read_register.i64(metadata !28)
  %value = inttoptr i64 %bits to ptr
  ret ptr %value
}
define internal ptr @fresh_fp() alwaysinline {
  %bits = call i64 @llvm.read_register.i64(metadata !29)
  %value = inttoptr i64 %bits to ptr
  ret ptr %value
}
!28 = !{!"rsp"}
!29 = !{!"rbp"}
'''
    suffix += "_trace" if trace else ""
    output = ROOT / f"fresh_{case}_{mode}_{backend}{suffix}"
    probe_result = run_probe(source, output, debug, backend)
    ir, stdout = probe_result.ir, probe_result.stdout
    if stdout != control["output"]: raise AssertionError(f"{case}: {stdout!r} differs from {control['output']!r}")
    body = quality.main_body(ir)
    calls = quality.main_calls([line for line in body if re.search(r"\b(?:call|invoke)\b", line)])
    lines = sum(not quality.is_terminator(line) for line in body)
    result = {"case":case, "mode":mode, "backend":backend, "output":stdout, "lines":lines, "calls":calls, "count":count}
    copies = [call for call in calls if re.match(r"^(?:delim_prepare|delim_park|displace_range|restore_coroutine|llvm\.memcpy)", call)]
    outlined = [call for call in calls if call in ("delim_helper", "delim_work", "delim_immediate", "return_wrapper")]
    result.update(copies=copies, outlined=outlined, trace=trace)
    output.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"fresh {case}: {stdout!r}; {lines} main lines; copies {copies}; outlined fixture calls {outlined}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    cases = ("single", "immediate", "loop", "dynamic", "dynamic_values", "dynamic_pointer", "dynamic_wrap", "locals", "local_heap")
    parser.add_argument("case", choices=cases)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--backend", choices=("region", "bump"), default="region")
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    if not 0 <= args.count <= 10000: parser.error("--count must be between 0 and 10000")
    frames(args.case, args.debug, args.backend, args.count, args.trace)


if __name__ == "__main__": main()
