import argparse
import json
import re

from tools import llvm_body as quality
from tools.probe_delimited import probe
from tools.probe_effects import PROJECT, ROOT, run_probe
from tools.probe_stack import case_source, stack_source


def capture_source(source):
    source = source.replace("}define", "}\ndefine")
    handler = re.search(r"@delim_handler = internal constant ptr (@[\w.]+)", source)[1]
    invoke = r"call void @delim_invoke\(i32 ([^,)\n]+)\)"
    source = re.sub(invoke, lambda match: f"call void @delim_invoke(i32 {match[1]}, ptr {handler})", source)
    source = re.sub(r"(?m)^define internal void @stack_activate\([\s\S]*?^}", "", source)
    floor = re.escape("getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 6)")
    source = re.sub(r"(?m)^.*" + floor + r".*\n", "", source)
    slot = r"getelementptr \(%stack_environment, ptr @stack_environment, i32 0, i32 (\d)\)"
    source = re.sub(slot, environment_slot, source)
    runtime = (PROJECT / "Coroutine Design/capture_runtime.ll").read_text()
    return merge_source(source, runtime)


def merge_source(source, addition):
    source = source.replace("}define", "}\ndefine")
    definitions = re.findall(r"(?m)^define [^\n]*@([\w.]+)\([\s\S]*?^}", addition)
    for name in definitions:
        pattern = rf"(?m)^define [^\n]*@{re.escape(name)}\([\s\S]*?^}}"
        definition = re.search(pattern, addition)[0]
        if re.search(pattern, source): source = re.sub(pattern, lambda match: definition, source)
        else: source += "\n" + definition + "\n"
    declarations = re.findall(r"(?m)^(?:%[\w.]+ = type[^\n]*|@[\w.]+ =[^\n]*|!\d+ =[^\n]*)$", addition)
    for declaration in declarations:
        name = declaration.split(" =", 1)[0]
        pattern = rf"(?m)^{re.escape(name)} =[^\n]*$"
        if re.search(pattern, source): source = re.sub(pattern, lambda match: declaration, source)
        else: source += "\n" + declaration + "\n"
    return source


def environment_slot(match):
    index = int(match[1])
    if index == 0: return "@current_body"
    return f"getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 {index - 1})"


def straight_source(source):
    body = ["define internal void @delim_work() alwaysinline {", "  %n = call i32 @delim_count()"]
    for index in range(2):
        body.append(f"  %a{index} = add i32 %n, {index}")
        body.append(f"  call void @delim_helper(i32 %a{index})")
        body.append(f"  %old{index} = load i32, ptr @delim_total, !tbaa !5")
        body.append(f"  %value{index} = add i32 %a{index}, 9")
        body.append(f"  %sum{index} = add i32 %old{index}, %value{index}")
        body.append(f"  store i32 %sum{index}, ptr @delim_total, !tbaa !5")
    body.extend(("  call void @delim_finish()", "  ret void", "}"))
    source = re.sub(r"define internal void @delim_work\([\s\S]+?\n}", "\n".join(body), source)
    return re.sub(r"(@delim_iterations = linkonce dso_local global i32) \d+", r"\1 7", source)


def capture_probe(case, debug=False, backend="region", count=4, no_color=False, copy=False, inline=False):
    local = {"locals":"locals", "local_heap":"local_heap", "straight_buffer":"locals", "straight_heap":"local_heap"}
    special = case in local or case == "straight"
    base = "dynamic_values" if special or case == "cross" else case
    control = probe(base, debug, backend, copy=True, count=count)
    mode = "debug" if debug else "release"
    suffix = f"_n{count}" if count != 4 else ""
    path = ROOT / f"delimited_{base}_{mode}_{backend}{suffix}_copy_input.ll"
    source = case_source(local.get(case, case), path.read_text())
    if case.startswith("straight"): source = straight_source(source)
    expected = "174 3 0\n" if case.startswith("straight") else control["output"]
    if special:
        actual = run_probe(source, ROOT / f"capture_control_{case}_{mode}_{backend}{suffix}", debug, backend).stdout
        if actual != expected: raise AssertionError(f"Full-copy control: {actual!r} != {expected!r}")
    source = stack_source(source)
    if case == "cross":
        source = merge_source(source, (PROJECT / "Coroutine Design/cross_handlers.ll").read_text())
        start = "  call void @delim_enter(ptr %task, ptr @delim_work)"
        source = source.replace(start, "  store ptr %task, ptr @outer_task\n" + start)
        expected = f"{count * count + 1120 * count} {2 * count + 1} 0\n"
    source = capture_source(source)
    if copy: source = source.replace("%on_stack = and i1 %resident, %same", "%on_stack = and i1 %resident, false")
    if case in local or inline:
        for name in ("delim_helper", "delim_immediate", "inner_handler", "return_wrapper"):
            signature = rf"(define internal void @{name}\([^\n]*\)) \{{"
            source = re.sub(signature, r"\1 alwaysinline {", source)
    options = ("--no-stack-coloring",) if no_color else ()
    suffix += ("_no_color" if no_color else "") + ("_copy" if copy else "") + ("_inline" if inline else "")
    output = ROOT / f"capture_{case}_{mode}_{backend}{suffix}"
    probe_result = run_probe(source, output, debug, backend, native_options=options)
    ir, actual = probe_result.ir, probe_result.stdout
    if actual != expected: raise AssertionError(f"{case}: {actual!r} != {expected!r}")
    main = quality.main_body(ir)
    calls = quality.main_calls(main)
    lines = sum(not quality.is_terminator(line) for line in main)
    if not debug and not copy and case in ("single", "immediate", "straight"):
        copying = r"^(stack_.*|delim_run_common|delim_park|delim_helper|delim_work|.*mem(cpy|set).*|commit_stack)$"
        allocation = r"^(Allocate.*|bump_malloc.*|malloc|calloc|CreateRegion.*|RemoveRegion.*|RemoveInternal)$"
        quality.assert_forbidden_calls(case, main, (copying, allocation, r"^llvm\.eh\.unwind\.init$"))
    result = {"case":case, "mode":mode, "backend":backend, "output":actual, "lines":lines, "calls":calls}
    result.update(count=count, native_options=options, forced_inline=case in local or inline, copy=copy)
    output.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    copies = calls.count("stack_space")
    spills = calls.count("llvm.eh.unwind.init")
    print(f"{case}: {actual!r}; main: {lines} lines, {copies} stack-copy sites, {spills} broad-spill sites; {options}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    cases = ("single", "immediate", "loop", "dynamic_values", "dynamic_pointer", "dynamic_wrap", "dynamic_mixed")
    cases += ("queued_outlined", "tags", "shared_input", "shared_tree", "locals", "local_heap")
    cases += ("straight", "straight_buffer", "straight_heap")
    cases += ("cross",)
    parser.add_argument("case", choices=cases)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--backend", choices=("region", "bump"), default="region")
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--no-color", action="store_true", help="Disable alloca coloring in this probe only")
    parser.add_argument("--copy", action="store_true", help="Force the heap-copying control")
    parser.add_argument("--inline-control", action="store_true", help="Force program helper inlining for diagnostic coverage")
    args = parser.parse_args()
    if not 0 <= args.count <= 128: parser.error("--count must be between 0 and 128 for this experiment")
    capture_probe(args.case, args.debug, args.backend, args.count, args.no_color, args.copy, args.inline_control)


if __name__ == "__main__": main()
