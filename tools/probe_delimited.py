import argparse
from itertools import product
import json
import re
import subprocess

from tools import llvm_body as quality
from tools.probe_effects import DATA, PROJECT, ROOT, run_probe

CASES = {
    "single":(147, 2), "immediate":(278, 3), "outlined":(278, 3),
    "queued":(78, 3), "queued_outlined":(78, 3), "tags":(78, 3),
    "loop":(456, 5), "queued_loop":(56, 5),
    "dynamic":(66, 5),
    "dynamic_mixed":(60, 5),
    "dynamic_values":(148, 5), "dynamic_pointer":(148, 5), "dynamic_wrap":(148, 5),
    "shared":(78, 3), "shared_inline":(78, 3), "shared_heap":(78, 3), "shared_input":(78, 3), "shared_tree":(78, 3),
}

AUDIT = '''
declare i32 @atexit(ptr)
declare void @exit(i32) noreturn
define void @delim_audit() noinline {
entry:
  %next_id = load i32, ptr @g_next_region_id
  %total = sub i32 %next_id, 1
  %head = load ptr, ptr @g_region_free_list_head
  br label %loop
loop:
  %current = phi ptr [ %head, %entry ], [ %next, %advance ]
  %count = phi i32 [ 0, %entry ], [ %increment, %advance ]
  %empty = icmp eq ptr %current, null
  br i1 %empty, label %finish, label %check
check:
  %bounded = icmp ult i32 %count, %total
  br i1 %bounded, label %advance, label %bad
advance:
  %next = load ptr, ptr %current
  %increment = add i32 %count, 1
  br label %loop
finish:
  %all_free = icmp eq i32 %count, %total
  br i1 %all_free, label %done, label %bad
bad:
  call void @exit(i32 91)
  unreachable
done:
  ret void
}
'''

PREPARE = '''define internal void @delim_resume(ptr %active, ptr %state, i1 %shared) alwaysinline {
entry:
  br i1 %shared, label %exit, label %copy
copy:
  %sp = call ptr @llvm.stacksave() memory(none)
  call void @delim_prepare(ptr %active, ptr %state, ptr %sp)
  br label %exit
exit:
  ret void
}

define hidden void @delim_prepare(ptr %active, ptr %state, ptr %sp) noinline {
entry:
  %callee = getelementptr %delim_task, ptr %state, i32 0, i32 1
  %bottom = call ptr @load_context_sp(ptr %callee)
  %top_slot = getelementptr %delim_task, ptr %state, i32 0, i32 3
  %top = load ptr, ptr %top_slot, !tbaa !4
  %range = call i64 @section_size(ptr %top, ptr %bottom)
  call void @displace_range(ptr %active, ptr %bottom, i64 %range, ptr %sp, ptr @recover_caller)
  %snapshot = getelementptr %delim_task, ptr %state, i32 0, i32 2
  %size_slot = getelementptr %stack_copy, ptr %snapshot, i32 0, i32 1
  %size = load i64, ptr %size_slot, !tbaa !4
  %saved = icmp ne i64 %size, 0
  br i1 %saved, label %restore, label %exit
restore:
  %saved_copy = load %stack_copy, ptr %snapshot, !tbaa !4
  %context = load [3 x ptr], ptr %callee, !tbaa !4
  %active_copy = call ptr @copy_slot(ptr %active)
  %active_callee = call ptr @callee_buf(ptr %active)
  %active_top = call ptr @top_slot(ptr %active)
  store %stack_copy %saved_copy, ptr %active_copy, !tbaa !4
  store [3 x ptr] %context, ptr %active_callee, !tbaa !4
  store ptr %top, ptr %active_top, !tbaa !4
  %below = icmp ult ptr %sp, %bottom
  %base = select i1 %below, ptr %sp, ptr %bottom
  %scratch = getelementptr i8, ptr %base, i64 -32
  call void @commit_stack(ptr %scratch)
  call void @llvm.stackrestore(ptr %scratch)
  call void @restore_coroutine(ptr %active) memory(read, argmem: readwrite, inaccessiblemem: readwrite)
  unreachable
exit:
  ret void
}'''


def runtime_variant():
    runtime = (DATA / "coro_runtime.ll").read_text()
    for name in ("save_context", "save_effect_ip", "effect_jump_context"):
        pattern = rf"define internal [^\n]*@{name}\([\s\S]+?\n}}"
        function = re.search(pattern, runtime)[0]
        runtime = runtime.replace(function, function.replace(", !tbaa !4", ""))
    runtime = runtime.replace("call void @coroutine_jump_nomerge(ptr %", "call void @effect_jump_context(ptr %")
    pattern = r"define hidden void @displace_range_inner\([\s\S]+?\n}"
    displacement = re.search(pattern, runtime)[0]
    replacement = displacement.replace("call ptr @caller_buf(ptr %active)", "getelementptr i8, ptr @delim_caller, i64 0")
    replacement = replacement.replace("ptr %ip_slot, !tbaa !4", "ptr %ip_slot").replace("ptr %sp_slot, !tbaa !4", "ptr %sp_slot")
    runtime = runtime.replace(displacement, replacement)
    for name in ("restore_coroutine", "recover_caller"):
        pattern = rf"define hidden void @{name}\([\s\S]+?\n}}"
        function = re.search(pattern, runtime)[0]
        changed = re.sub(r"  %current = [^\n]*\n", "  %state = load ptr, ptr @delim_current, !tbaa !4\n", function)
        changed = re.sub(r"  %state = load ptr, ptr %current[^\n]*\n", "", changed)
        changed = re.sub(r"  %active_slot = [^\n]*\n", "", changed)
        changed = changed.replace("%active = load ptr, ptr %active_slot, !tbaa !4", "%active = load ptr, ptr @delim_backup, !tbaa !27")
        runtime = runtime.replace(function, changed)
    marker = re.search(r"define hidden void @EffectMemory\([\s\S]+?\n}", runtime)[0]
    marker = marker.replace("@EffectMemory", "@delim_control").replace("memory(write)", "memory(argmem: write)")
    marker = marker.replace("!tbaa !5", "!tbaa !27")
    observe = marker.replace("@delim_control", "@delim_observe").replace("argmem: write", "argmem: read, inaccessiblemem: readwrite")
    return "\n".join((runtime, marker, observe, PREPARE))

def probe(case, debug, backend, audit=False, copy=False, states=False, count=4):
    fixture = (PROJECT / "Coroutine Design/delimited.ll").read_text()
    iterations = "@delim_iterations = linkonce dso_local global i32"
    fixture = fixture.replace(f"{iterations} 4", f"{iterations} {count}")
    task_type = re.search(r"(?m)^%delim_task =.*$", fixture)[0]
    fixture = fixture.replace(task_type, "")
    runtime = runtime_variant().replace("%exception_value =", task_type + "\n%exception_value =", 1)
    if copy: fixture = fixture.replace("%same = and i1 %resident, %same_sp", "%same = and i1 %resident, false")
    queued = case.startswith("queued") or case in ("tags", "dynamic_mixed") or case.startswith("shared")
    handler = "delim_queue" if queued else "delim_immediate"
    if case == "dynamic_mixed": handler = "delim_immediate"
    if case == "dynamic_wrap": handler = "return_wrapper"
    fixture = fixture.replace("@delim_handler = internal global ptr null", f"@delim_handler = internal constant ptr @{handler}")
    if states:
        records = (PROJECT / "Coroutine Design/return_states.ll").read_text()
        if copy: records = records.replace("%fast = and i1 %same_task, %same_sp", "%fast = and i1 %same_task, false")
        marker = re.search(r"define hidden void @delim_control\([\s\S]+?\n}", runtime)[0]
        marker = marker.replace("@delim_control", "@return_changed").replace("!tbaa !27", "!tbaa !28")
        observe = marker.replace("@return_changed", "@return_observe").replace("argmem: write", "argmem: read, inaccessiblemem: readwrite")
        program = observe.replace("@return_observe", "@return_program").replace("argmem: read, inaccessiblemem", "read, inaccessiblemem")
        program = program.replace("!tbaa !28", "!tbaa !5")
        runtime = "\n".join((runtime, records, marker, observe, program))
        fixture = fixture.replace("call void @delim_invoke(", "call void @return_invoke(")
        entry = "  %locals = alloca i32, align 4\n  %claimed = call i1 @return_claim(ptr @delim_immediate)\n"
        signature = "@delim_immediate(i32 %argument, ptr %task) {\n"
        fixture = fixture.replace(signature, signature + entry)
        call = '''store i32 %argument, ptr %locals
  %restored = call ptr @return_call(ptr %task, i1 %claimed, ptr %locals, i64 4)
  %restored_argument = load i32, ptr %restored'''
        fixture = fixture.replace("call void @delim_run(ptr %task, ptr null)\n  %after", call + "\n  %after")
    if case == "dynamic_mixed":
        choice = '''  %odd = and i32 %argument, 1
  %immediate = icmp ne i32 %odd, 0
  br i1 %immediate, label %resuming, label %queued
queued:
  call void @delim_queue(i32 %argument, ptr %task)
  ret void
resuming:
'''
        old = "  %old = load i32, ptr @delim_total\n  %value = add i32 %old, %argument"
        fixture = fixture.replace(old, choice + old, 1)
    if case in ("dynamic_values", "dynamic_pointer"):
        arithmetic = "  %product = mul i32 %argument, 7\n  %extra = add i32 %product, 3\n"
        value_type, value, packet_size = "i32", "%extra", 8
        if case == "dynamic_pointer":
            arithmetic += '''  %object_region_slot = getelementptr %delim_task, ptr %task, i32 0, i32 5
  %object_region = load ptr, ptr %object_region_slot, !tbaa !11
  %object = call noalias ptr @Allocate(ptr %object_region, i64 4)
  store i32 %extra, ptr %object
'''
            value_type, value, packet_size = "ptr", "%object", 16
        old = "  %old = load i32, ptr @delim_total\n  %value = add i32 %old, %argument"
        fixture = fixture.replace(old, arithmetic + old, 1)
        packet_type = f"{{ i32, {value_type} }}"
        if states:
            packet = f'''  %extra_slot = getelementptr {packet_type}, ptr %locals, i32 0, i32 1
  store {value_type} {value}, ptr %extra_slot
'''
            fixture = fixture.replace("%locals = alloca i32, align 4", f"%locals = alloca {packet_type}, align 8")
            fixture = fixture.replace("  store i32 %argument, ptr %locals", packet + "  store i32 %argument, ptr %locals")
            fixture = fixture.replace("ptr %locals, i64 4)", f"ptr %locals, i64 {packet_size})")
            restored = f"  %restored_extra_slot = getelementptr {packet_type}, ptr %restored, i32 0, i32 1\n"
            restored += f"  %restored_value = load {value_type}, ptr %restored_extra_slot\n"
            fixture = fixture.replace("  %after = load i32, ptr @delim_total", restored + "  %after = load i32, ptr @delim_total", 1)
        extra = "%restored_value" if states else value
        if case == "dynamic_pointer":
            dereference = f"  %restored_extra = load i32, ptr {extra}\n"
            fixture = fixture.replace("  %after = load i32, ptr @delim_total", dereference + "  %after = load i32, ptr @delim_total", 1)
            extra = "%restored_extra"
        update = f"  %with_extra = add i32 %result, {extra}\n  store i32 %with_extra, ptr @delim_total\n"
        fixture = fixture.replace("  store i32 %result, ptr @delim_total\n  %returns", update + "  %returns", 1)
    if case == "dynamic_wrap":
        fixture += '''
define internal void @return_wrapper(i32 %argument, ptr %task) {
  %product = mul i32 %argument, 7
  %extra = add i32 %product, 3
  call void @delim_immediate(i32 %argument, ptr %task)
  %after = load i32, ptr @delim_total
  %result = add i32 %after, %extra
  store i32 %result, ptr @delim_total
  ret void
}
'''
    if case == "single":
        body = '''define internal void @delim_work() {
  store i32 10, ptr @delim_total
  call void @delim_helper(i32 7)
  %value = load i32, ptr @delim_total
  %result = add i32 %value, 30
  store i32 %result, ptr @delim_total
  ret void
}'''
        fixture = re.sub(r"define internal void @delim_work\([\s\S]+?\n}", body, fixture)
    if "outlined" in case:
        fixture = fixture.replace("@delim_helper(i32 %value) {", "@delim_helper(i32 %value) noinline {")
        fixture = fixture.replace("@delim_immediate(i32 %argument, ptr %task) {", "@delim_immediate(i32 %argument, ptr %task) noinline {")
    if case.endswith("loop") or case.startswith("dynamic"):
        body = '''define internal void @delim_work() {
entry:
  br label %loop
loop:
  %i = phi i32 [ 0, %entry ], [ %next, %loop ]
  %argument = add i32 %i, 1
  call void @delim_helper(i32 %argument)
  %old = load i32, ptr @delim_total
  %value = add i32 %i, 10
  %result = add i32 %old, %value
  store i32 %result, ptr @delim_total
  %next = add i32 %i, 1
  %more = icmp ult i32 %next, 4
  br i1 %more, label %loop, label %exit
exit:
  ret void
}'''
        if case.startswith("dynamic"):
            body = body.replace("entry:\n", "entry:\n  %count = call i32 @delim_count()\n", 1)
            guard = "  %any = icmp ne i32 %count, 0\n  br i1 %any, label %loop, label %exit\nloop:"
            body = body.replace("  br label %loop\nloop:", guard, 1)
            body = body.replace("%more = icmp ult i32 %next, 4", "%more = icmp ult i32 %next, %count")
        if case.startswith("dynamic"):
            argument = "%restored_argument" if states else "%argument"
            fixture = fixture.replace("%result = add i32 %after, 100", f"%result = add i32 %after, {argument}")
        fixture = re.sub(r"define internal void @delim_work\([\s\S]+?\n}", body, fixture)
    if case == "tags":
        body = '''define internal void @delim_work() {
  %tag = alloca %delim_tag
  %first = call i32 @delim_tag_value()
  call void @delim_check(i32 %first, i32 1, i32 1)
  store %delim_tag { i32 3, ptr null }, ptr %tag
  store ptr %tag, ptr @delim_local
  store i32 10, ptr @delim_total
  call void @delim_helper(i32 7)
  %inner = call i32 @delim_tag_value()
  call void @delim_check(i32 %inner, i32 3, i32 2)
  store ptr null, ptr @delim_local
  %outer = call i32 @delim_tag_value()
  call void @delim_check(i32 %outer, i32 4, i32 3)
  %old = load i32, ptr @delim_total
  %middle = add i32 %old, 20
  store i32 %middle, ptr @delim_total
  call void @delim_helper(i32 11)
  %last_tag = call i32 @delim_tag_value()
  call void @delim_check(i32 %last_tag, i32 5, i32 4)
  %last = load i32, ptr @delim_total
  %result = add i32 %last, 30
  store i32 %result, ptr @delim_total
  ret void
}'''
        fixture = re.sub(r"define internal void @delim_work\([\s\S]+?\n}", body, fixture)
    body = re.search(r"define internal void @delim_work\([\s\S]+?\n}", fixture)[0]
    if case.startswith("shared"):
        first = '''  %values = load ptr, ptr @delim_shared
  %initial = call i32 @delim_read(ptr %values, i64 0)
  call void @delim_check(i32 %initial, i32 1, i32 6)
'''
        middle = '''  %middle_value = call i32 @delim_read(ptr %values, i64 0)
  call void @delim_check(i32 %middle_value, i32 40, i32 7)
  call void @delim_write(ptr %values, i64 1, i32 41)
'''
        last = '''  %last_value = call i32 @delim_read(ptr %values, i64 0)
  call void @delim_check(i32 %last_value, i32 50, i32 8)
  call void @delim_write(ptr %values, i64 1, i32 51)
'''
        shared_body = body.replace("  %old =", first + "  %old =", 1)
        shared_body = shared_body.replace("  %middle =", middle + "  %middle =", 1)
        shared_body = shared_body.replace("  %last =", last + "  %last =", 1)
        if case in ("shared_input", "shared_tree"):
            private = '''  %private_region = call noalias ptr @CreateRegion()
  %private = call noalias ptr @Allocate(ptr %private_region, i64 8)
  store i32 123, ptr %private
'''
            check = '''  %private_value = call i32 @delim_read(ptr %private, i64 0)
  call void @delim_check(i32 %private_value, i32 123, i32 10)
  call void @RemoveRegionExact(ptr allocptr %private_region)
'''
            shared_body = shared_body.replace("  %values =", private + "  %values =", 1)
            shared_body = shared_body.replace("  ret void", check + "  ret void")
        if case == "shared_tree":
            root = "  %root = load ptr, ptr @delim_shared\n  %values = load ptr, ptr %root"
            shared_body = shared_body.replace("  %values = load ptr, ptr @delim_shared", root)
        fixture = fixture.replace(body, shared_body)
        body = shared_body
    completed = body.replace("  ret void", "  call void @delim_finish()\n  ret void")
    fixture = fixture.replace(body, completed.replace("@delim_work() {", "@delim_work() alwaysinline {"))
    drain = '''
  br label %loop
loop:
  %next = load ptr, ptr @delim_pending
  %ready = icmp ne ptr %next, null
  br i1 %ready, label %resume, label %done
resume:
  store ptr null, ptr @delim_pending
  %round = load i32, ptr @delim_returns
  %tag = add i32 %round, 3
  store i32 %tag, ptr @delim_base
  %seed = zext i32 %tag to i64
  call void @delim_resume_later(ptr %next, i64 %seed)
  %queued_returns = load i32, ptr @delim_returns
  %resumptions = add i32 %queued_returns, 1
  store i32 %resumptions, ptr @delim_returns
  br label %loop
done:
''' if queued else ""
    begin = "call void @delim_run(ptr %task, ptr @delim_work)"
    if case in ("queued_outlined", "tags", "shared"): begin = "call void @delim_install(ptr %task)"
    shared_init = ""
    shared_end = ""
    if case.startswith("shared"):
        shared_init = '''  %values = alloca [2 x i32], align 8
  call void @delim_write(ptr %values, i64 0, i32 1)
  call void @delim_write(ptr %values, i64 1, i32 2)
  store ptr %values, ptr @delim_shared
'''
        if case in ("shared_heap", "shared_input", "shared_tree"):
            allocation = "  %values_region = call noalias ptr @CreateRegion()\n"
            allocation += "  %values = call noalias ptr @Allocate(ptr %values_region, i64 8)\n"
            shared_init = shared_init.replace("  %values = alloca [2 x i32], align 8\n", allocation)
            shared_end = "  call void @RemoveRegionExact(ptr allocptr %values_region)\n"
        if case == "shared_tree":
            root = '''  %root_region = call noalias ptr @CreateRegion()
  %root = call noalias ptr @Allocate(ptr %root_region, i64 8)
  store ptr %values, ptr %root
'''
            publish = "  store ptr %values, ptr @delim_shared\n"
            shared_init = shared_init.replace(publish, root + publish)
            shared_end += "  call void @RemoveRegionExact(ptr allocptr %root_region)\n"
        if case in ("shared_input", "shared_tree"):
            # The same opaque pointer identity used for jump buffers keeps a shared input out of the copied native frame.
            source = "%root" if case == "shared_tree" else "%values"
            identity = f'  %shared_input = call ptr asm "", "=r,0"(ptr {source}) memory(none)\n'
            identity += "  store ptr %shared_input, ptr @delim_shared\n"
            shared_init = shared_init.replace("  store ptr %values, ptr @delim_shared\n", identity)
        before = '''  %input = mul i32 %tag, 10
  call void @delim_write(ptr %values, i64 0, i32 %input)
'''
        after = '''  %written = call i32 @delim_read(ptr %values, i64 1)
  %expected = add i32 %input, 1
  call void @delim_check(i32 %written, i32 %expected, i32 9)
'''
        resume = "  call void @delim_resume_later(ptr %next, i64 %seed)\n"
        drain = drain.replace(resume, before + resume + after)
    entry = f'''
@delim_format = private constant [10 x i8] c"%d %d %d\\0A\\00"
define i32 @main() "disable-tail-calls"="true" {{
entry:
  call void @setup_landing_pad(i32 0, ptr null)
{shared_init}
  store i32 1, ptr @delim_base
  %region = call noalias ptr @CreateRegion()
  %task = call ptr @delim_new(ptr %region)
  {begin}
  %returned = load i32, ptr @delim_returns
  %installed = add i32 %returned, 1
  store i32 %installed, ptr @delim_returns
{drain}
{shared_end}
  call void @RemoveRegionExact(ptr allocptr %region)
  %total = load i32, ptr @delim_total
  %returns = load i32, ptr @delim_returns
  %failure = load i32, ptr @delim_failure
  call i32 (ptr, ...) @printf(ptr @delim_format, i32 %total, i32 %returns, i32 %failure)
  ret i32 0
}}
define void @report_exception({{ptr, ptr}} %exception) {{
  call void @abort()
  unreachable
}}
'''
    mode = "debug" if debug else "release"
    suffix = (f"_n{count}" if count != 4 else "") + ("_states" if states else "") + ("_copy" if copy else "") + ("_audit" if audit else "")
    output = ROOT / f"delimited_{case}_{mode}_{backend}{suffix}"
    region_runtime = None
    if audit:
        region_runtime = ROOT / "delimited_audit_runtime.ll"
        allocator = (DATA / "region_runtime.ll").read_text()
        registration = '''  %registered = call i32 @atexit(ptr @delim_audit)
  %audit_ok = icmp eq i32 %registered, 0
  br i1 %audit_ok, label %audit_ready, label %audit_failed
audit_failed:
  call void @exit(i32 92)
  unreachable
audit_ready:
'''
        allocator = allocator.replace("define void @runtime_init() {\n", "define void @runtime_init() {\n" + registration)
        region_runtime.write_text(allocator + AUDIT)
    probe_result = run_probe(runtime + fixture + entry, output, debug, backend, region_runtime)
    ir, stdout = probe_result.ir, probe_result.stdout
    total, returns = CASES[case]
    if case.startswith("dynamic"):
        total = (3 * count * count + 21 * count) // 2
        if case in ("dynamic_values", "dynamic_pointer", "dynamic_wrap"): total = 5 * count * count + 17 * count
        if case == "dynamic_mixed": total = count * count + 10 * count + ((count + 1) // 2) ** 2
        returns = count + 1
    expected = f"{total} {returns} 0\n"
    print(f"{case} {mode} {backend}: {stdout!r}", flush=True)
    if stdout != expected: raise AssertionError(f"Expected {expected!r}, got {stdout!r}")
    body = quality.main_body(ir)
    call_lines = [line for line in body if re.search(r"\b(?:call|invoke)\b", line)]
    calls = quality.main_calls(call_lines)
    lines = sum(not quality.is_terminator(line) for line in body)
    size = output.with_suffix(".exe").stat().st_size
    allocations = [call for call in calls if re.match(r"^(?:Allocate|CreateRegion|bump_malloc|malloc)", call)]
    objects = [call for call in calls if re.match(r"^(?:Allocate|bump_malloc|malloc)", call)]
    regions = [call for call in calls if re.match(r"^(?:CreateRegion|RemoveRegion|RemoveInternal)", call)]
    copy_helpers = "delim_prepare|delim_park|displace_range|restore_coroutine|recover_caller|return_slow"
    copy_helpers += "|require_buf|save_same_sp_frame|commit_stack|jump_after_copy|coroutine_yield_slow|effect_restore"
    copy_pattern = rf"^(?:{copy_helpers})"
    copies = [call for call in calls if re.match(copy_pattern, call)]
    memory = [line for line in call_lines if re.search(r"@llvm\.mem(?:cpy|move|set)", line)]
    runtime_calls = [call for call in calls if call in ("return_finish", "return_slow")]
    fixture_pattern = r"^(?:delim_(?:helper|work|immediate|install|resume_later)|return_wrapper)$"
    remaining = [call for call in calls if re.match(fixture_pattern, call)]
    indirect = [call for call in calls if re.search(r"\bcall\b[^@\n]*%[\w.$]+\(", call)]
    print(f"main: {lines} non-terminator lines; executable: {size} bytes", flush=True)
    result = {"case":case, "mode":mode, "backend":backend, "output":stdout, "lines":lines, "bytes":size, "calls":calls}
    result.update(audit=audit, copy=copy, states=states, count=count, allocations=allocations, copies=copies)
    result.update(memory=memory, runtime_calls=runtime_calls, outlined=remaining, indirect=indirect)
    leftovers = allocations or regions or copies or memory or remaining or indirect or runtime_calls
    result.update(objects=objects, regions=regions, eliminated=not leftovers)
    counts = f"{len(allocations)} allocation calls, {len(copies)} stack-copy paths, {len(remaining)} fixture calls"
    print("remaining in main: " + counts, flush=True)
    print(f"memory intrinsics: {len(memory)}; outlined return helpers: {runtime_calls}", flush=True)
    output.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    if not debug and not copy and not states and case in ("single", "immediate", "loop"):
        if copies or memory or remaining or indirect: raise AssertionError(f"{case} retains copy paths or outlined transfer work")
        if case == "loop" and (allocations or regions): raise AssertionError("Unrolled loop retains allocation or region calls")
    if not debug and not copy and states and case in ("dynamic", "dynamic_values", "dynamic_pointer"):
        if copies or remaining or indirect: raise AssertionError("Dynamic return-state loop retains stack copying or fixture calls")
        header_copy = r"@llvm\.memcpy.*i64 (?:noundef )?48, i1"
        if any(not re.search(header_copy, line) for line in memory):
            raise AssertionError("Dynamic return-state loop retains memory intrinsics beyond the typed header copy")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=(*CASES, "all"))
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--backend", choices=("region", "bump"), default="region")
    parser.add_argument("--audit", action="store_true")
    parser.add_argument("--copy", action="store_true", help="Disable the experimental shared-frame shortcut")
    parser.add_argument("--states", action="store_true", help="Use explicit return-state records")
    parser.add_argument("--count", type=int, default=4, help="Runtime trip count of the dynamic cases")
    args = parser.parse_args()
    if args.audit and args.backend != "region": parser.error("--audit requires the region backend")
    if args.count < 0 or args.count > 10000: parser.error("--count must be between 0 and 10000")
    ROOT.mkdir(exist_ok=True)
    cases = CASES if args.case == "all" else (args.case,)
    modes = (True, False) if args.case == "all" else (args.debug,)
    backends = ("region", "bump") if args.case == "all" and not args.audit else (args.backend,)
    results = []
    for case, debug, backend in product(cases, modes, backends):
        try:
            result = probe(case, debug, backend, args.audit, args.copy, args.states, args.count)
        except (AssertionError, RuntimeError, subprocess.TimeoutExpired) as error:
            mode = "debug" if debug else "release"
            print(f"{case} {mode} {backend}: {error}", flush=True)
            result = {"case":case, "mode":mode, "backend":backend, "audit":args.audit, "copy":args.copy, "error":str(error)}
            result.update(states=args.states, count=args.count)
        results.append(result)
    suffix = f"_n{args.count}" if args.count != 4 else ""
    suffix += ("_states" if args.states else "") + ("_copy" if args.copy else "") + ("_audit" if args.audit else "")
    (ROOT / f"delimited_{args.case}{suffix}_results.json").write_text(json.dumps(results, indent=2) + "\n")
    if any("error" in result for result in results): raise SystemExit(1)


if __name__ == "__main__": main()
