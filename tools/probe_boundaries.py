import argparse
from dataclasses import dataclass
from itertools import product
import json
import re

from tools import llvm_body as quality
from tools.probe_effects import DATA, PROJECT, ROOT, run_probe


@dataclass(frozen=True)
class Case:
    method: str
    work: str
    result: int
    saves: int = 0
    restores: int = 0
    live: int = 0
    reaped: int = 0
    skipped: int = 0
    failure: int = 0
    shared: bool = False
    output: bool = False
    independent: bool = False
    drop: bool = False
    pending: bool = False
    checked: bool = False
    touch: bool = False
    rounds: int = 1

    @property
    def negative(self):
        return bool(self.failure or self.live)


CASES = {
    "pair":Case("abort_handler", "boundary_pair_work", 10),
    "abort":Case("abort_handler", "boundary_abort_work", 10, reaped=1),
    "touch":Case("abort_handler", "boundary_abort_work", 10, reaped=1, touch=True),
    "nested":Case("abort_handler", "boundary_nested_work", 1, reaped=2),
    "immediate":Case("resume_handler", "boundary_capture_work", 8),
    "immediate_loop":Case("resume_handler", "boundary_capture_work", 57, rounds=8),
    "queued_bad":Case("queue_handler", "boundary_capture_work", 9, 1, 1, reaped=2, failure=101),
    "queued_shared":Case("queue_handler", "boundary_capture_work", 9, 1, 1, reaped=1, shared=True),
    "drop_shared":Case("queue_handler", "boundary_capture_work", 8, 1, shared=True, drop=True),
    "queued_output":Case("queue_handler", "boundary_capture_work", 9, 1, 1, reaped=1, output=True),
    "queued_output_loop":Case("queue_handler", "boundary_capture_work", 65, 8, 8, reaped=8, output=True, rounds=8),
    "mixed_output":Case("boundary_mixed_handler", "boundary_capture_work", 61, 4, 4, reaped=4, output=True, rounds=8),
    "mixed_drop":Case("boundary_mixed_handler", "boundary_capture_work", 15, 1, output=True, drop=True, rounds=8),
    "drop_output":Case("queue_handler", "boundary_capture_work", 8, 1, output=True, drop=True),
    "drop_independent":Case("queue_handler", "boundary_capture_work", 8, 1, live=1, independent=True, drop=True),
    "pending_bad":Case("queue_handler", "boundary_pending_work", 19, 1, 1, reaped=1, failure=104, pending=True),
    "pending_checked":Case("queue_handler", "boundary_pending_work", 19, 1, 1, reaped=2, skipped=1, pending=True, checked=True),
}


def memory_scopes(source, registry=False):
    # These annotations belong to the handwritten probe source, before optimization.
    # Allocator slot links/bucket heads never overlap the program or control data.
    lines = []
    for line in source.splitlines():
        access = re.match(r"  (?:store|%[\w.]+ = load) ", line)
        allocator = re.search(r"\bcall .*@(Allocate|CreateRegion|RegionGeneration|RemoveRegionExact)\(", line)
        stack = re.search(r"\bcall .*@llvm\.(stacksave|localaddress|lifetime\.(start|end)\.p0)\(", line)
        leaf = allocator or stack
        capture = re.search(r"to label %(saved|after_save) unwind label %dispatch", line)
        barrier = 'call void asm sideeffect "", ' in line and 'memory(read' in line
        if not (access or leaf or capture or barrier):
            lines.append(line)
            continue
        slots = access and registry and "ptr addrspace(272)" in line
        bucket = "load volatile ptr, ptr %bucket" in line
        head = access and (bucket or (registry and "ptr %boundary" in line) or re.search(r"@(boundary_inner|boundary_outer)\b", line))
        metadata = "!alias.scope !34, !noalias !35" if slots else "!alias.scope !35, !noalias !34" if head else "!noalias !32"
        code, separator, comment = line.partition(";")
        annotated = code.rstrip() + f", {metadata}"
        lines.append(annotated + (f" ;{comment}" if separator else ""))
    scope = '''!30 = !{!"PaulTalk boundary slots", !31}
!31 = !{!"PaulTalk boundary registry"}
!32 = !{!30, !33}
!33 = !{!"PaulTalk boundary heads", !31}
!34 = !{!30}
!35 = !{!33}
'''
    return "\n".join(lines) + "\n" + scope


def region_runtime(private, noalias, opaque, storage):
    source = (DATA / "region_runtime.ll").read_text()
    links = (PROJECT / "Coroutine Design/boundary_regions.ll").read_text()
    if storage == "table":
        source = source.replace("%RegionSlot = type { ptr }", "%RegionSlot = type { ptr, ptr, ptr, ptr }")
        table_size = "@REGIONS_ARRAY_SIZE = internal constant i64 "
        source = source.replace(table_size + "1048576", table_size + "4194304")
        source = source.replace("%slot_offset = shl nuw i64 %id64, 3", "%slot_offset = shl nuw i64 %id64, 5")
    else:
        links = links.replace("ptr addrspace(272)", "ptr").replace("@RegionSlotFromHandle", "@RegionHeaderFromHandle")
        fields = r"getelementptr %RegionSlot, ptr (%[\w.]+), i32 0, i32 ([123])"
        links = re.sub(fields, lambda match: f"getelementptr %RegionHeader, ptr {match[1]}, i32 0, i32 {int(match[2]) + 4}", links)
    if opaque:
        create = 'define noalias nonnull ptr @BoundCreate(ptr %boundary) alwaysinline'
        remove = 'define void @BoundRemove(ptr %handle) alwaysinline'
        allocation = 'noinline allockind("alloc") "alloc-family"="boundary_region"'
        deallocation = 'noinline allockind("free") "alloc-family"="boundary_region"'
        links = links.replace(create, 'define noalias nonnull ptr @BoundCreate(ptr %boundary) ' + allocation)
        links = links.replace(remove, 'define void @BoundRemove(ptr allocptr %handle) ' + deallocation)
    if private:
        links = re.sub(r"(?m)^(  (?:store|%[\w.]+ = load) [^\n]+)$", r"\1, !tbaa !40", links)
        links += '\n!40 = !{!41, !41, i64 0}\n!41 = !{!"private", !42}\n!42 = !{!"coroutine memory"}\n'
    if noalias: links = memory_scopes(links, registry=True)
    source += links
    suffix = "private" if private else "plain"
    if noalias: suffix += "_noalias"
    if opaque: suffix += "_opaque"
    suffix += f"_{storage}"
    path = ROOT / f"boundary_runtime_{suffix}.ll"
    path.write_text(source)
    return path


def fixture(case, audit, private, binding):
    source = (PROJECT / "Coroutine Design/effects.ll").read_text()
    tag = ", !tbaa !4" if private else ""
    body = "body:\n  store ptr %frame, ptr @effect_frame, !tbaa !4\n  store ptr %coro, ptr @effect_running, !tbaa !4"
    initialization = f"  store ptr null, ptr @boundary_inner{tag}\n  store ptr null, ptr @boundary_outer{tag}\n"
    source = source.replace(body, "body:\n" + initialization + body.removeprefix("body:\n"))
    jump = "define internal void @effect_jump(ptr %context)"
    source = source.replace(jump, "define internal void @effect_jump(ptr %context, ptr %boundary)")
    source = source.replace("@effect_jump(ptr %exit)", "@effect_jump(ptr %exit, ptr @boundary_inner)")
    source = source.replace("@effect_jump(ptr %coro)", "@effect_jump(ptr %coro, ptr null)")
    jump_body = "jump:\n  ; Expose exactly what longjmp consumes."
    source = source.replace(jump_body, "jump:\n  call void @BoundReap(ptr %boundary)\n  ; Expose exactly what longjmp consumes.")
    if binding != "global":
        record = "%effect_binding = type { ptr, ptr, ptr, %effect_context }"
        source = source.replace(record, "%effect_binding = type { ptr, ptr, ptr, %effect_context, ptr }")
        zero = "ptr @effect_zero, ptr null, %effect_context zeroinitializer"
        source = source.replace(zero + " }", zero + ", ptr null }")
        original = "%binding = call noalias ptr @Allocate(ptr %region, i64 48)"
        replacement = "%binding = call noalias ptr @Allocate(ptr %region, i64 56)"
        if binding in ("stack", "indirect"): replacement = "%binding = alloca %effect_binding"
        source = source.replace(original, replacement)
        view = "  call void @effect_view(ptr %view, ptr %previous, i32 %channel, ptr %binding)"
        initialize = "  %bucket = getelementptr %effect_binding, ptr %binding, i32 0, i32 4\n  store ptr null, ptr %bucket\n"
        source = source.replace(view, initialize + view)
        exit_call = "  call void @effect_jump(ptr %exit, ptr @boundary_inner)"
        target = "  %target_bucket = getelementptr %effect_binding, ptr %binding, i32 0, i32 4\n"
        if binding == "indirect":
            target += "  %target_head = load ptr, ptr %target_bucket, !invariant.load !0\n"
            target += "  call void @effect_jump(ptr %exit, ptr %target_head)"
        else:
            target += "  call void @effect_jump(ptr %exit, ptr %target_bucket)"
        source = source.replace(exit_call, target)
        if binding == "indirect":
            parent = "  %parent_frame = call ptr @effect_bind(ptr %frame, ptr %binding, i32 0, ptr %method, ptr @effect_total)"
            allocation = """
  %bucket_storage = call noalias ptr @Allocate(ptr %region, i64 8)
  store ptr null, ptr %bucket_storage
  %bucket_field = getelementptr %effect_binding, ptr %binding, i32 0, i32 4
  store ptr %bucket_storage, ptr %bucket_field"""
            source = source.replace(parent, parent + allocation)
    source = source.replace("  call void @effect_clobber()", "  call void @boundary_interference()\n  call void @effect_clobber()")
    queue_test = "  %has_queue = icmp ne ptr %queued, null"
    discard_test = """  %present = icmp ne ptr %queued, null
  %discard = load i1, ptr @boundary_drop
  %keep = xor i1 %discard, true
  %has_queue = and i1 %present, %keep
  %remaining = select i1 %discard, ptr null, ptr %queued
  store ptr %remaining, ptr @effect_queued"""
    source = source.replace(queue_test, discard_test)
    additions = (PROJECT / "Coroutine Design/boundary_cases.ll").read_text()
    if binding != "global":
        current = """  %frame = load ptr, ptr @effect_frame
  %binding = load ptr, ptr %frame
  %bucket = getelementptr %effect_binding, ptr %binding, i32 0, i32 4
  ret ptr %bucket"""
        if binding == "indirect":
            current = current.replace("  ret ptr %bucket", "  %head = load ptr, ptr %bucket, !invariant.load !0\n  ret ptr %head")
        additions = additions.replace("  ret ptr @boundary_inner", current)
    additions = additions.replace("@boundary_rounds = internal constant i32 1", f"@boundary_rounds = internal constant i32 {case.rounds}")
    if not audit: additions = additions.replace("@boundary_audit = constant i1 true", "@boundary_audit = constant i1 false")
    flags = {
        "shared":case.shared, "output":case.output, "independent":case.independent,
        "drop":case.drop, "pending":case.pending, "checked":case.checked, "touch":case.touch,
    }
    for name, enabled in flags.items():
        if not enabled: continue
        declaration = f"@boundary_{name} = internal constant i1 "
        additions = additions.replace(declaration + "false", declaration + "true")
    creation = r"(?m)^(  (%[\w.]+) = call [^\n]*@BoundCreate\([^\n]*\))$"
    additions = re.sub(creation, r"\1\n  call void @boundary_observe(ptr \2)", additions)
    return source + additions


def probe(name, case, debug, audit, private, noalias, opaque, binding, storage):
    mode = "debug" if debug else "release"
    suffix = "audit" if audit else "quiet"
    memory = "private" if private else "plain"
    if noalias: memory += "_noalias"
    if opaque: memory += "_opaque"
    memory += f"_{binding}_{storage}"
    output = ROOT / f"boundary_{name}_{mode}_{suffix}_{memory}"
    entry = f"""
@boundary_format = private constant [30 x i8] c"%d %d %d %d %d %d %d %d %llu\\0A\\00"
define i32 @main() "disable-tail-calls"="true" {{
  call void @setup_landing_pad(i32 0, ptr null)
  %result = call i32 @effect_case(ptr @{case.method}, ptr @{case.work})
  call void @boundary_finish()
  %output = load i1, ptr @boundary_output
  br i1 %output, label %release_output, label %report
release_output:
  %cell = load ptr, ptr @effect_output_one
  %provided = load ptr, ptr %cell
  %before = call i64 @RegionGeneration(ptr %provided)
  call void @RemoveRegionExact(ptr %provided)
  store ptr null, ptr %cell
  %after = call i64 @RegionGeneration(ptr %provided)
  %expected_generation = add i64 %before, 1
  %removed = icmp eq i64 %after, %expected_generation
  call void @boundary_check(i32 106, i1 %removed)
  br label %report
report:
  %saves = load i32, ptr @effect_saves
  %restores = load i32, ptr @effect_restores
  %live = load i32, ptr @bound_live
  %reaped = load i32, ptr @bound_reaped
  %skipped = load i32, ptr @bound_skipped
  %failure = load i32, ptr @effect_failure
  %raw = load i32, ptr @boundary_raw_cut
  %observed = load i64, ptr @boundary_observed
  call i32 (ptr, ...) @printf(ptr @boundary_format, i32 %result, i32 %saves, i32 %restores, i32 %live, i32 %reaped, i32 %skipped, i32 %failure, i32 %raw, i64 %observed)
  ret i32 0
}}
define void @report_exception({{ptr, ptr}} %exception) {{
  call void @abort()
  unreachable
}}
"""
    source = (DATA / "coro_runtime.ll").read_text() + fixture(case, audit, private, binding) + entry
    if noalias: source = memory_scopes(source)
    probe_result = run_probe(source, output, debug, "region", region_runtime(private, noalias, opaque, storage))
    ir, stdout = probe_result.ir, probe_result.stdout
    print(f"{name} {mode} {suffix} {memory}: {stdout.strip()}", flush=True)
    observed = tuple(int(value) for value in stdout.split())
    expected = (case.result, case.saves, case.restores, case.live, case.reaped, case.skipped, case.failure)
    if binding == "stack" and case.pending: expected = (*expected[:6], 107)
    if not audit: expected = (case.result, case.saves, case.restores, 0, 0, 0, 0)
    if observed[:7] != expected: raise AssertionError(f"Expected {expected}; got {observed}")
    body = quality.main_body(ir)
    calls = quality.main_calls(body)
    lines = sum(not quality.is_terminator(line) for line in body)
    retained = [call for call in calls if call.startswith(("Bound", "CreateRegion", "Remove", "Allocate"))]
    simple = name in ("pair", "abort", "touch", "nested", "immediate", "immediate_loop")
    if opaque and not audit and not debug and simple:
        forbidden = (r"^(Bound.*|CreateRegion.*|Remove.*|Allocate.*|malloc|calloc|free|bump_malloc.*)$", r"^llvm\.mem(?:cpy|set).*$")
        quality.assert_forbidden_calls(name, body, forbidden)
    print(f"main: {lines} lines; retained region/boundary calls: {retained}", flush=True)
    return {"case":name, "mode":mode, "audit":audit, "memory":memory, "output":observed, "lines":lines, "retained":retained}


def handler_probe(debug):
    source = (DATA / "coro_runtime.ll").read_text() + (PROJECT / "Coroutine Design/handler_regions.ll").read_text()
    mode = "debug" if debug else "release"
    output = run_probe(source, ROOT / f"handler_regions_{mode}", debug, "region").stdout
    expected = "1 1 0\n1 1 42\n"
    if output != expected: raise AssertionError(f"Expected {expected!r}; got {output!r}")
    print(f"handler {mode}: {output!r}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("case", choices=(*CASES, "all", "handler"))
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--quiet", action="store_true", help="Disable audit observations for optimization measurements.")
    parser.add_argument("--private", action="store_true", help="Separate mutable registry links from program-memory barriers.")
    parser.add_argument("--noalias", action="store_true", help="Give known non-registry memory operations a disjoint alias scope.")
    parser.add_argument("--opaque", action="store_true", help="Keep registration inside matched allocation/free hooks.")
    parser.add_argument("--binding", choices=("global", "heap", "stack", "indirect"), default="global")
    parser.add_argument("--storage", choices=("table", "header"), default="table")
    args = parser.parse_args()
    if args.binding != "global" and args.noalias:
        parser.error("The alias-scope experiment assumes buckets outside saved stack storage.")
    if args.storage != "table" and args.noalias:
        parser.error("The alias-scope experiment describes slot-table metadata.")
    ROOT.mkdir(exist_ok=True)
    if args.case == "handler":
        handler_probe(args.debug)
        return
    cases = CASES if args.case == "all" else {args.case:CASES[args.case]}
    if args.quiet:
        cases = {name:case for name, case in cases.items() if not case.negative and not (args.binding == "stack" and case.pending)}
    if not cases: parser.error("This counterexample requires audit mode.")
    modes = (True, False) if args.case == "all" else (args.debug,)
    configurations = product(cases.items(), modes)
    options = (not args.quiet, args.private, args.noalias, args.opaque, args.binding, args.storage)
    results = [probe(name, case, debug, *options) for (name, case), debug in configurations]
    suffix = "quiet" if args.quiet else "audit"
    memory = "private" if args.private else "plain"
    if args.noalias: memory += "_noalias"
    if args.opaque: memory += "_opaque"
    memory += f"_{args.binding}_{args.storage}"
    (ROOT / f"boundary_{args.case}_{suffix}_{memory}.json").write_text(json.dumps(results, indent=2) + "\n")


if __name__ == "__main__": main()
