import argparse
import json
import re

from tools import llvm_body as quality
from tools.runtime_checks import RuntimeChecks
from tools.probe_effects import DATA, PROJECT, ROOT, run_probe
from tools.probe_delimited import AUDIT


JOBS = ((1, 1, 0), (2, 3, 2), (3, 2, 1), (4, 0, 0))
COUNTERS = ("body_saves", "body_saved_bytes", "body_restores", "body_restored_bytes")
COUNTERS += ("caller_saves", "caller_saved_bytes", "caller_restores", "caller_restored_bytes")
COUNTERS += ("caller_regions",)

INLINE_WORK = '''define internal void @job_work(ptr %job) {
  %data = alloca i64, align 8
  store i64 35, ptr %data, !tbaa !5
  call void @job_pause(ptr %job, ptr %data)
  %value = load i64, ptr %data, !tbaa !5
  store i64 %value, ptr @job_checksum
  ret void
}'''

INLINE_HANDLER = '''define internal void @pause_handler(ptr %continuation, ptr %data) {
  %old = load i64, ptr %data, !tbaa !5
  %changed = add i64 %old, 7
  store i64 %changed, ptr %data, !tbaa !5
  call void @EffectResume(ptr %continuation)
  ret void
}'''

INLINE_LOOP = '''define internal void @job_work(ptr %job) {
entry:
  %data = alloca i64, align 8
  %count = load i64, ptr @inline_count
  %empty = icmp eq i64 %count, 0
  br i1 %empty, label %exit, label %loop
loop:
  %i = phi i64 [ 0, %entry ], [ %next, %loop ]
  %initial = add i64 %i, 35
  store i64 %initial, ptr %data, !tbaa !5
  call void @job_pause(ptr %job, ptr %data)
  %value = load i64, ptr %data, !tbaa !5
  %old = load i64, ptr @job_checksum
  %sum = add i64 %old, %value
  store i64 %sum, ptr @job_checksum
  %next = add i64 %i, 1
  %more = icmp ult i64 %next, %count
  br i1 %more, label %loop, label %exit
exit:
  ret void
}'''

HANDLER_RETURN = '''  %restored = load i64, ptr %data, !tbaa !5
  %old_sum = load i64, ptr @job_checksum
  %sum = add i64 %old_sum, %restored
  store i64 %sum, ptr @job_checksum
  ret void'''

INLINE_ENTRY = '''@inline_format = private constant [6 x i8] c"%lld\\0A\\00"
define i32 @main() "disable-tail-calls"="true" {
  call void @setup_landing_pad(i32 0, ptr null)
  %region = call noalias ptr @CreateRegion()
  %job = call ptr @job_new(ptr %region, i32 1, i32 0, i32 0)
  call void @job_call(ptr %job)
  %value = load i64, ptr @job_checksum
  call i32 (ptr, ...) @printf(ptr @inline_format, i64 %value)
  call void @RemoveRegionExact(ptr %region)
  ret i32 0
}'''


def function_text(source, name):
    pattern = rf"(?m)^define [^\n]*@{name}\([^\n]*\{{[\s\S]*?^}}"
    return re.search(pattern, source)[0]


def instrument(runtime):
    places = (
        ("effect_park", "body_saves", "body_saved_bytes", "%top", "%sp", "  call void @save_copy"),
        ("restore_stack", "body_restores", "body_restored_bytes", None, "%size", "  call void @llvm.memcpy"),
        ("displace_range_inner", "caller_saves", "caller_saved_bytes", "%range_top", "%bottom", "  call void @save_copy"),
        ("recover_stack", "caller_restores", "caller_restored_bytes", None, "%restore_size", "  notail call void @llvm.memcpy"),
    )
    for name, count, total, top, bottom, marker in places:
        definition = function_text(runtime, name)
        size = "%measured_size" if top else bottom
        lines = [f"  %measured_size = call i64 @section_size(ptr {top}, ptr {bottom})"] if top else []
        updates = (
            f"  %measured_count = load i64, ptr @{count}",
            "  %measured_next = add i64 %measured_count, 1",
            f"  store i64 %measured_next, ptr @{count}",
            f"  %measured_total = load i64, ptr @{total}",
            f"  %measured_bytes = add i64 %measured_total, {size}",
            f"  store i64 %measured_bytes, ptr @{total}",
        )
        lines.extend(updates)
        changed = definition.replace(marker, "\n".join(lines) + "\n" + marker, 1)
        if changed == definition: raise ValueError(f"Missing copy site in {name}")
        runtime = runtime.replace(definition, changed)
    definition = function_text(runtime, "effect_backup")
    count = "  %measured_regions = load i64, ptr @caller_regions\n"
    count += "  %measured_next = add i64 %measured_regions, 1\n  store i64 %measured_next, ptr @caller_regions\n"
    marker = "  %region = call noalias ptr @CreateRegion()"
    runtime = runtime.replace(definition, definition.replace(marker, count + marker))
    return RuntimeChecks.counter_effects(runtime)


def heap_backup(runtime):
    definition = function_text(runtime, "effect_call")
    changed = definition.replace("  %local_active = alloca %effect_active, align 16\n", "")
    changed = changed.replace("  %local_image = alloca [40 x i8], align 16\n", "")
    allocation = "  %record = call ptr @effect_record(ptr %task, ptr %local_active, ptr %local_image, ptr %sp)"
    if allocation not in changed: raise ValueError("Missing native-backup selection")
    changed = changed.replace(allocation, "  %record = call ptr @effect_backup(ptr %task)")
    changed = changed.replace("%allocated = icmp ne ptr %record, %local_active", "%allocated = icmp eq i1 true, true")
    return runtime.replace(definition, changed)


def entrypoint(jobs, audit):
    names = ("job_steps", "job_done", "job_checksum", *COUNTERS)
    format_text = " ".join("%lld" for name in names) + "\n\0"
    escaped = format_text.replace("\n", r"\0A").replace("\0", r"\00")
    lines = [f'@scheduler_format = private constant [{len(format_text)} x i8] c"{escaped}"']
    initialization = (
        'define i32 @main() "disable-tail-calls"="true" {',
        "  call void @setup_landing_pad(i32 0, ptr null)",
        "  %region = call noalias ptr @CreateRegion()",
    )
    lines.extend(initialization)
    for index, (identity, rounds, depth) in enumerate(jobs):
        arguments = f"ptr %region, i32 {identity}, i32 {rounds}, i32 {depth}"
        lines.append(f"  %job{index} = call ptr @job_new({arguments})")
        lines.append(f"  call void @enqueue(ptr %job{index})")
    lines.append("  call void @scheduler_run()")
    lines.extend(f"  %{name} = load i64, ptr @{name}" for name in names)
    arguments = ", ".join(f"i64 %{name}" for name in names)
    lines.append(f"  call i32 (ptr, ...) @printf(ptr @scheduler_format, {arguments})")
    lines.append("  call void @RemoveRegionExact(ptr %region)")
    if audit: lines.append("  call void @delim_audit()")
    lines.extend(("  ret i32 0", "}"))
    return "\n".join(lines)


def expected(jobs):
    checksum = 0
    for identity, rounds, depth in jobs:
        for turn in range(rounds):
            for frame in range(depth + (turn & 3) + 1): checksum += 2 * (64 * (100 * identity + frame) + 2016)
            checksum += 7
    return [sum(rounds for identity, rounds, depth in jobs), 4132, checksum]


def inline_probe(debug, backend, force, rounds=0):
    runtime = (DATA / "coro_runtime.ll").read_text()
    fixture = (PROJECT / "Coroutine Design/scheduler.ll").read_text()
    work = INLINE_LOOP if rounds else INLINE_WORK
    fixture = fixture.replace(function_text(fixture, "job_work"), work)
    signature = "define internal void @job_work(ptr %job)"
    if force: fixture = fixture.replace(signature + " {", signature + " alwaysinline {")
    pause = function_text(fixture, "job_pause")
    changed_pause = pause.replace("noinline {", "alwaysinline {")
    changed_pause = changed_pause.replace("ptr %boundary, ptr %cell)", "ptr %boundary, ptr null)")
    # The queue audit checks binding identity; ordinary lowered invocation has no such assertion.
    changed_pause = re.sub(r"  %installed = call ptr @EffectValue[\s\S]*?capture_body:\n", "", changed_pause)
    fixture = fixture.replace(pause, changed_pause)
    start = function_text(fixture, "job_start")
    changed_start = start.replace("  %binding = alloca", "  %bucket = alloca ptr, align 8\n  %binding = alloca", 1)
    changed_start = changed_start.replace("ptr %capture, ptr null, ptr %cell)", "ptr %capture, ptr %bucket, ptr %cell)")
    fixture = fixture.replace(start, changed_start)
    handler = function_text(fixture, "pause_handler")
    replacement = INLINE_HANDLER.replace("  ret void", HANDLER_RETURN) if rounds else INLINE_HANDLER
    fixture = fixture.replace(handler, replacement)
    if rounds: fixture += f"\n@inline_count = weak global i64 {rounds}\n"
    mode = "debug" if debug else "release"
    suffix = "_forced" if force else ""
    if rounds: suffix += f"_{rounds}"
    output = ROOT / f"scheduler_inline_{mode}_{backend}{suffix}"
    probe_result = run_probe(runtime + fixture + INLINE_ENTRY, output, debug, backend)
    ir, stdout = probe_result.ir, probe_result.stdout
    expected_value = rounds * (rounds + 83) if rounds else 42
    if stdout != f"{expected_value}\n": raise AssertionError(stdout)
    body = quality.main_body(ir)
    calls = quality.main_calls(body)
    lines = sum(not quality.is_terminator(line) for line in body)
    result = {"mode":mode, "backend":backend, "forced":force, "rounds":rounds, "output":stdout.strip(), "lines":lines, "calls":calls}
    output.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2), flush=True)
    if debug: return
    if rounds:
        if "effect_stack_space" not in calls: raise AssertionError("The control must exercise native stack images")
        if "job_work" in calls: raise AssertionError("The control must share the installation frame")
        return
    machinery = r"^(job_.*|pause_handler|effect_.*|Effect.*|require_buf|commit_stack|llvm\.mem(cpy|set).*)$"
    allocation = r"^(Allocate.*|Create.*Region.*|Remove.*Region.*|RemoveInternal|bump_malloc.*|malloc|calloc)$"
    quality.assert_forbidden_calls("scheduler inline", body, (machinery, allocation, r"^llvm\.eh\.unwind\.init$"))


def probe(debug, backend, trace, shared, eager, heap, rounds, local):
    runtime = (DATA / "coro_runtime.ll").read_text()
    if not local: runtime = heap_backup(runtime)
    audit = backend == "region"
    if audit:
        declarations = "@g_next_region_id = external global i32\n@g_region_free_list_head = external global ptr\n"
        runtime += declarations + AUDIT.replace("declare void @exit(i32) noreturn\n", "")
    if eager:
        returned = function_text(runtime, "EffectReturned")
        runtime = runtime.replace(returned, returned.replace("  call void @effect_park(ptr %body)\n", ""))
    if trace: runtime = instrument(runtime)
    fixture = (PROJECT / "Coroutine Design/scheduler.ll").read_text()
    if heap:
        allocation = "  %storage_cell = getelementptr %scheduled_job, ptr %job, i32 0, i32 2\n"
        allocation += "  %allocation_region = load ptr, ptr %storage_cell\n"
        allocation += "  %data = call noalias ptr @Allocate(ptr %allocation_region, i64 512)"
        fixture = fixture.replace("  %data = alloca [64 x i64], align 16", allocation)
    if eager:
        before = "  %outer = call ptr @EffectParent(ptr %binding)"
        saved = "  call void @effect_park(ptr %body)\n"
        fixture = fixture.replace(before, saved + before)
    if shared:
        old = "  call void @EffectResume(ptr %job)"
        new = "  call void @effect_call(ptr %job, i1 false) alwaysinline"
        fixture = fixture.replace(old, new)
    mode = "debug" if debug else "release"
    suffix = "_trace" if trace else ""
    if shared: suffix += "_shared"
    if eager: suffix += "_eager"
    if heap: suffix += "_heap"
    if local: suffix += "_local"
    suffix += f"_{rounds}" if rounds else ""
    output = ROOT / f"scheduler_{mode}_{backend}{suffix}"
    jobs = tuple((identity, count + rounds if count else 0, depth) for identity, count, depth in JOBS)
    probe_result = run_probe(runtime + fixture + entrypoint(jobs, audit), output, debug, backend)
    ir, stdout = probe_result.ir, probe_result.stdout
    values = tuple(int(part) for part in stdout.split())
    measurements = dict(zip(COUNTERS, values[3:])) if trace else None
    result = {"mode":mode, "backend":backend, "trace":trace, "shared":shared, "output":values[:3], "copies":measurements}
    target = expected(jobs)
    result.update(eager=eager, heap=heap, rounds=rounds, local=local, expected=target, correct=list(values[:3]) == target)
    if heap: result["promoted"] = bool(re.search(r"\balloca \[512 x i8\]", function_text(ir, "job_depth")))
    output.with_suffix(".json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2), flush=True)
    if not result["correct"]: raise AssertionError(f"Expected {target}, got {values[:3]}")
    if not trace: return result
    count = target[0]
    for name in ("body_saves", "body_restores"):
        if measurements[name] != count: raise AssertionError(f"{name}: expected {count}, got {measurements[name]}")
    if not shared: return result
    for name in ("caller_saved_bytes", "caller_restored_bytes"):
        if measurements[name] != 40 * count: raise AssertionError(f"Unexpected shared-entry overlap: {measurements}")
    if local and measurements["caller_regions"]: raise AssertionError("Shared-entry resumption allocated a temporary region")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--backend", choices=("region", "bump"), default="region")
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--shared", action="store_true", help="Use one native dispatch frame for first entry and parked resumption")
    parser.add_argument("--eager", action="store_true", help="Diagnostic: snapshot before the handler's mutation instead of after it")
    parser.add_argument("--heap", action="store_true", help="Allocate the workload arrays through the region allocator")
    parser.add_argument("--rounds", type=int, default=0, help="Additional queue yields, or iterations for the inline-loop control")
    parser.add_argument("--local", action="store_true", help="Use bounded native storage for small resumer overlaps")
    parser.add_argument("--inline", action="store_true", help="Check direct first entry and immediate resumption optimization")
    parser.add_argument("--force-inline", action="store_true", help="Diagnostic only: force the direct-control job function inline")
    args = parser.parse_args()
    if not 0 <= args.rounds <= 128: parser.error("--rounds must be between 0 and 128")
    if args.force_inline and not args.inline: parser.error("--force-inline requires --inline")
    if args.inline: return inline_probe(args.debug, args.backend, args.force_inline, args.rounds)
    probe(args.debug, args.backend, args.trace, args.shared, args.eager, args.heap, args.rounds, args.local)


if __name__ == "__main__": main()
