import argparse
import json
import re

from tools import llvm_body as quality
from tools.probe_delimited import probe
from tools.probe_effects import PROJECT, ROOT, run_probe


def case_source(case, source):
    if case in ("locals", "local_heap"):
        extra = (PROJECT / "Coroutine Design/stack_cases.ll").read_text()
        method = re.search(r"define internal void @stack_locals\([\s\S]+?\n}", extra)[0]
        extra = extra.replace(method, "")
        method = method.replace("@stack_locals", "@delim_immediate")
        if case == "local_heap":
            allocation = '''%region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  %region = load ptr, ptr %region_slot, !tbaa !11
  %values = call noalias ptr @Allocate(ptr %region, i64 8)'''
            method = method.replace("%values = alloca [2 x i32], align 16", allocation)
        source = re.sub(r"define internal void @delim_immediate\([\s\S]+?\n}", method, source)
        source = source.replace("define hidden void @delim_clobber", "define weak void @delim_clobber")
        return source + extra
    if case != "params": return source
    parameters = ", ".join(f"i64 %a{i}" for i in range(1, 11))
    parameters += ", { i64, i64, i64 } %value"
    operands = ", ".join(f"i64 {i}" for i in range(1, 11))
    operands += ", { i64, i64, i64 } { i64 11, i64 12, i64 13 }"
    root = re.search(r"define i32 @main\([\s\S]+?\n}", source)[0]
    changed = root.replace("define i32 @main()", f"define weak i32 @stack_root({parameters}) noinline")
    arguments = ", ".join(f"i64 %a{i}" for i in range(1, 11)) + ", { i64, i64, i64 } %value"
    check = f"  %argument_status = call i32 @stack_check({arguments})\n  ret i32 %argument_status"
    changed = changed.replace("  ret i32 0", check)
    source = source.replace(root, changed)
    body = []
    for index in range(1, 11):
        body.append(f"  %bad{index} = icmp ne i64 %a{index}, {index}")
        if index > 1:
            previous = "%bad1" if index == 2 else f"%bad_through{index - 1}"
            body.append(f"  %bad_through{index} = or i1 {previous}, %bad{index}")
    for index in range(3):
        body.append(f"  %v{index} = extractvalue {{ i64, i64, i64 }} %value, {index}")
        body.append(f"  %bad{index + 11} = icmp ne i64 %v{index}, {index + 11}")
        body.append(f"  %bad_through{index + 11} = or i1 %bad_through{index + 10}, %bad{index + 11}")
    body.extend(("  %status = zext i1 %bad_through13 to i32", "  ret i32 %status"))
    source += f"\ndefine weak i32 @stack_check({parameters}) noinline {{\n" + "\n".join(body) + "\n}\n"
    return source + f"\ndefine i32 @main() {{\n  %status = call i32 @stack_root({operands})\n  ret i32 %status\n}}\n"


def pack_environment(source):
    fields = ("delim_current", "delim_caller", "delim_backup", "delim_base", "delim_local", "stack_head", "stack_floor")
    parent_values = ("parent_task", "parent_caller", "parent_backup", "old_base", "old_local", "parent_stack", "parent_floor")
    run = re.search(r"define internal void @delim_run_common\([\s\S]+?\n}", source)[0]
    changed = run
    for value in parent_values:
        changed = re.sub(rf"(?m)^  %{value} = load [^\n]*\n", "", changed)
        changed = re.sub(rf"(?m)^  store [^\n]*%{value},[^\n]*\n", "", changed)
    save = "  %parent_env = load %stack_environment, ptr @stack_environment\n"
    changed = changed.replace("enter:\n", "enter:\n" + save, 1)
    restore = "  store %stack_environment %parent_env, ptr @stack_environment\n"
    changed = changed.replace("  call void @EffectMemory(ptr null)\n", "  call void @EffectMemory(ptr null)\n" + restore, 1)
    source = source.replace(run, changed)
    for index, name in enumerate(fields):
        source = re.sub(rf"(?m)^@{name} =[^\n]*\n", "", source)
        address = f"getelementptr (%stack_environment, ptr @stack_environment, i32 0, i32 {index})"
        source = re.sub(rf"@{name}\b", address, source)
    definition = "%stack_environment = type { ptr, ptr, ptr, i32, ptr, ptr, ptr }\n"
    source = re.sub(r"(?m)^(%[^=\n]+ = type)", lambda match: definition + match[0], source, count=1)
    return source + "@stack_environment = internal thread_local(localexec) global %stack_environment zeroinitializer\n"


def stack_source(source, overlap=False):
    task = "%delim_task = type { i8, [3 x ptr], %stack_copy, ptr, ptr, ptr, ptr }"
    source = source.replace(task, task[:-2] + ", ptr, ptr }")
    run = re.search(r"define internal void @delim_run\([\s\S]+?\n}", source)[0]
    # Native frame storage includes the return slot and Win64's register home area.
    changed = run.replace("%top = getelementptr ptr, ptr %return_slot, i64 1", "%top = getelementptr i8, ptr %return_slot, i64 40")
    home = '''  %home = call ptr @llvm.stacksave()
  %root_fp = call ptr @llvm.localaddress()
  %home_slot = getelementptr %delim_task, ptr %task, i32 0, i32 7
  %root_slot = getelementptr %delim_task, ptr %task, i32 0, i32 8
  store ptr %home, ptr %home_slot, !tbaa !4
  store ptr %root_fp, ptr %root_slot, !tbaa !4
'''
    changed = changed.replace("  br label %enter\nenter:", home + "  br label %enter\nenter:", 1)
    parents = "  %parent_stack = load ptr, ptr @stack_head\n  %parent_floor = load ptr, ptr @stack_floor\n"
    changed = changed.replace("enter:\n", "enter:\n" + parents, 1)
    gate = "  %same = or i1 %on_stack, false"
    changed = changed.replace("  %same = and i1 %resident, false", gate)
    marking = r"  %mark = and i1 %started, %resident\n[\s\S]+?prepare:\n"
    changed = re.sub(marking, "  br label %prepare\nprepare:\n", changed, count=1)
    transfer = '''  br i1 %on_stack, label %stack, label %heap
stack:
  call void @stack_call(ptr %task, ptr %sp, ptr %fp)
  br label %after
heap:
  store ptr null, ptr @stack_head
  store ptr null, ptr @stack_floor
'''
    changed = changed.replace("transfer:\n", "transfer:\n" + transfer)
    restores = "  store ptr %parent_stack, ptr @stack_head\n  store ptr %parent_floor, ptr @stack_floor\n"
    changed = changed.replace("leave:\n", "leave:\n" + restores, 1)
    allocation = re.search(r"allocate:\n  %created = call noalias ptr @CreateRegion\(\)[\s\S]+?  br label %call", changed)[0]
    replacement = "allocate:\n  %record = call ptr @new_backup()\n  %created = call ptr @region_of(ptr %record)\n  br label %call"
    changed = changed.replace(allocation, replacement)
    # Return contexts belong to their invocation; TLS holds only the current pointer.
    changed = changed.replace("@delim_caller", "%caller_context")
    changed = changed.replace("entry:\n", "entry:\n  %caller_context = alloca [3 x ptr], align 8\n", 1)
    changed = changed.replace("enter:\n", "enter:\n  store ptr %caller_context, ptr @delim_caller\n", 1)
    heap_context = '''  %heap_context = call ptr @caller_buf(ptr %active)
  %saved_caller = load [3 x ptr], ptr %caller_context
  store [3 x ptr] %saved_caller, ptr %heap_context
  store ptr %heap_context, ptr @delim_caller
'''
    changed = changed.replace("heap:\n", "heap:\n" + heap_context, 1)
    observe_caller = "  call void @delim_observe(ptr %caller_context)"
    changed = changed.replace(observe_caller, observe_caller + "\n  call void @delim_observe(ptr @delim_caller)")
    signature = "@delim_run(ptr %task, ptr %body)"
    changed = changed.replace(signature, "@delim_run_common(ptr %task, ptr %body, i1 %on_stack)", 1)
    source = source.replace(run, changed)
    old = "%caller = getelementptr i8, ptr @delim_caller, i64 0"
    source = source.replace(old, "%caller = load ptr, ptr @delim_caller")
    for name in ("delim_finish", "delim_invoke"):
        definition = re.search(rf"define internal void @{name}\([\s\S]+?\n}}", source)[0]
        jump = "  %return_context = load ptr, ptr @delim_caller\n  call void @coroutine_jump(ptr %return_context)"
        source = source.replace(definition, definition.replace("  call void @coroutine_jump(ptr @delim_caller)", jump))
    invoke = re.search(r"define internal void @delim_invoke\([\s\S]+?\n}", source)[0]
    changed = invoke.replace("resume:\n", "resume:\n  call void @stack_activate(ptr %task)\n")
    source = source.replace(invoke, changed)
    marker = re.search(r"define hidden void @delim_control\([\s\S]+?\n}", source)[0]
    marker = marker.replace("@delim_control", "@stack_changed").replace("!tbaa !27", "!tbaa !28")
    observe = marker.replace("@stack_changed", "@stack_observe")
    observe = observe.replace("argmem: write", "argmem: read, inaccessiblemem: readwrite")
    task_marker = marker.replace("@stack_changed", "@task_changed").replace("!tbaa !28", "!tbaa !30")
    for name in ("delim_run_common", "delim_finish", "delim_invoke"):
        definition = re.search(rf"define internal void @{name}\([\s\S]+?\n}}", source)[0]
        changed = definition.replace("!tbaa !5", "!tbaa !30")
        source = source.replace(definition, changed)
    run = re.search(r"define internal void @delim_run_common\([\s\S]+?\n}", source)[0]
    memory = "  call void @EffectMemory(ptr null)"
    changed = run.replace(memory, "  call void @task_changed(ptr %task)\n" + memory)
    source = source.replace(run, changed)
    program = r"(?m)^(  (?:%[\w.]+ = load|store) [^\n]*ptr @delim_(?:total|returns|failure|shared)[^\n]*)$"
    source = re.sub(program, lambda match: match[0] + ", !tbaa !5" if "!tbaa" not in match[0] else match[0], source)
    stack = (PROJECT / "Coroutine Design/stack_returns.ll").read_text()
    if overlap:
        # Extra outgoing arguments overlap only the image's corresponding dead call area.
        stack = stack.replace("%two_frames = mul i64 %frame_bytes, 2", "%two_frames = add i64 %frame_bytes, 32")
        image = "%image = getelementptr i8, ptr %floor, i64 "
        stack = stack.replace(image + "%frame_bytes", image + "32")
    source += stack + marker + observe + task_marker
    source += '\n!30 = !{!31, !31, i64 0}\n!31 = !{!"task completion", !1}\n'
    source = source.replace("@delim_run(ptr %task, ptr null)", "@delim_run(ptr %task)")
    source = source.replace("@delim_run(ptr %task, ptr @delim_work)", "@delim_enter(ptr %task, ptr @delim_work)")
    source = source.replace("call ptr @llvm.stacksave() memory(none)", "call ptr @llvm.stacksave()")
    source = re.sub(r"(?m)^declare ptr @llvm.stacksave\(\)[^\n]*", "declare ptr @llvm.stacksave()", source)
    return pack_environment(source)


def stack_probe(case, debug, backend, count=4, inline=False, audit=False, overlap=False):
    base_case = "dynamic_values" if case in ("locals", "local_heap", "params") else case
    control = probe(base_case, debug, backend, copy=True, count=count)
    mode = "debug" if debug else "release"
    suffix = f"_n{count}" if count != 4 else ""
    path = ROOT / f"delimited_{base_case}_{mode}_{backend}{suffix}_copy_input.ll"
    plain = case_source(case, path.read_text())
    if case != base_case:
        expected = run_probe(plain, ROOT / f"stack_control_{case}_{mode}_{backend}{suffix}", debug, backend).stdout
        if expected != control["output"]: raise AssertionError("Native argument/local control differs from expected output")
    source = stack_source(plain, overlap)
    if inline:
        signatures = ("@delim_helper(i32 %value)", "@delim_immediate(i32 %argument, ptr %task)")
        signatures += ("@return_wrapper(i32 %argument, ptr %task)",)
        for signature in signatures:
            source = source.replace(signature + " {", signature + " alwaysinline {")
    if audit:
        source += "\n@stack_saved = internal global i32 0\n@stack_restored = internal global i32 0\n"
        source += "@stack_reserved = internal global i64 0\n"
        for function, counter in (("stack_call", "stack_saved"), ("stack_return", "stack_restored")):
            definition = re.search(rf"define [^\n]*@{function}\([\s\S]+?\n}}", source)[0]
            increment = f"  %audit_before = load i32, ptr @{counter}\n  %audit_next = add i32 %audit_before, 1\n"
            increment += f"  store i32 %audit_next, ptr @{counter}\n"
            source = source.replace(definition, definition.replace("{\n", "{\n" + increment, 1))
        reserve = re.search(r"define internal noalias ptr @stack_space\([\s\S]+?\n}", source)[0]
        accounting = '''  %reserved_before = load i64, ptr @stack_reserved
  %reserved_after = add i64 %reserved_before, %content_bytes
  store i64 %reserved_after, ptr @stack_reserved
'''
        source = source.replace(reserve, reserve.replace("  ret ptr %floor", accounting + "  ret ptr %floor"))
        source = source.replace('[10 x i8] c"%d %d %d\\0A\\00"', '[21 x i8] c"%d %d %d %d %d %llu\\0A\\00"')
        loads = "  %saved_count = load i32, ptr @stack_saved\n  %restored_count = load i32, ptr @stack_restored\n"
        loads += "  %reserved_bytes = load i64, ptr @stack_reserved\n"
        print_call = "  call i32 (ptr, ...) @printf(ptr @delim_format"
        source = source.replace(print_call, loads + print_call)
        values = "i32 %returns, i32 %failure, i32 %saved_count, i32 %restored_count, i64 %reserved_bytes)"
        source = source.replace("i32 %returns, i32 %failure)", values)
    suffix += ("_inline" if inline else "") + ("_audit" if audit else "") + ("_overlap" if overlap else "")
    output = ROOT / f"stack_{case}_{mode}_{backend}{suffix}"
    probe_result = run_probe(source, output, debug, backend)
    ir, stdout = probe_result.ir, probe_result.stdout
    if audit:
        words = stdout.split()
        if len(words) != 6: raise AssertionError(f"Malformed stack audit: {stdout!r}")
        saved, restored, reserved = map(int, words[3:])
        if saved != restored: raise AssertionError(f"Unbalanced stack snapshots: {stdout!r}")
        if (saved == 0) != (reserved == 0): raise AssertionError(f"Inconsistent stack reservation: {stdout!r}")
    actual = " ".join(stdout.split()[:3]) + "\n" if audit else stdout
    if actual != control["output"]: raise AssertionError(f"{case}: {stdout!r} differs from {control['output']!r}")
    function = "stack_root" if case == "params" else "main"
    definition = re.search(rf"(?m)^define [^\n]*@{function}\([^\n]*\{{\n([\s\S]*?)^}}", ir)[1]
    body = [line.strip() for line in definition.splitlines() if line.strip()]
    calls = quality.main_calls([line for line in body if re.search(r"\b(?:call|invoke)\b", line)])
    lines = sum(not quality.is_terminator(line) for line in body)
    result = {"case":case, "mode":mode, "backend":backend, "output":stdout, "lines":lines, "calls":calls, "count":count}
    result.update(inline=inline, audit=audit, overlap=overlap, function=function)
    if audit: result.update(saved=saved, restored=restored, reserved=reserved)
    output.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    helpers = [name for name in calls if name.startswith(("stack_", "delim_", "commit_"))]
    print(f"stack {case}: {stdout!r}; {lines} {function} lines; {helpers}", flush=True)
    return result


def main():
    parser = argparse.ArgumentParser()
    cases = ("single", "immediate", "loop", "dynamic", "dynamic_values", "dynamic_pointer", "dynamic_wrap", "dynamic_mixed")
    cases += ("locals", "local_heap", "params", "queued_outlined", "tags", "shared_input", "shared_tree")
    parser.add_argument("case", choices=cases)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--backend", choices=("region", "bump"), default="region")
    parser.add_argument("--count", type=int, default=4)
    parser.add_argument("--inline-control", action="store_true", help="Force helper inlining only to exercise shared-frame code")
    parser.add_argument("--audit", action="store_true", help="Print actual stack snapshot and restoration counts")
    parser.add_argument("--overlap", action="store_true", help="Probe sharing snapshot space with the native outgoing-call area")
    args = parser.parse_args()
    if not 0 <= args.count <= 128: parser.error("--count must be between 0 and 128 for the native-stack experiment")
    stack_probe(args.case, args.debug, args.backend, args.count, args.inline_control, args.audit, args.overlap)


if __name__ == "__main__": main()
