import re

NAME = r'%(?:"(?:[^"\\]|\\.)*"|[-\w$\.]+)'
VALUE = rf'(?:{NAME}|true|false|undef|poison)'
BRANCH = re.compile(rf'(?m)^([ \t]*)br i1 ({VALUE}), label ({NAME}), label ({NAME})([^\n]*)$')
SWITCH = re.compile(rf'(?m)^([ \t]*)switch i1 ({VALUE}), label ({NAME})\s*\[\s*i1 false, label ({NAME})\s*\]([^\n]*)$')
# The standalone inliner needs O3's locally-hot default supplied explicitly.
HOT_CALLSITE = "--locally-hot-callsite-threshold=525"


def switches(ir: str) -> str:
    # Preserve successor and branch-weight order: default is the original true edge.
    return BRANCH.sub(r'\1switch i1 \2, label \3 [i1 false, label \4]\5', ir)


def branches(ir: str) -> str:
    return SWITCH.sub(r'\1br i1 \2, label \3, label \4\5', ir)


def cgscc_section(pipeline: str) -> slice:
    start = pipeline.index("cgscc(")
    end = start + len("cgscc(")
    depth = 1
    while depth:
        depth += (pipeline[end] == "(") - (pipeline[end] == ")")
        end += 1
    return slice(start, end)


def restrict_licm(pipeline: str) -> str:
    section = cgscc_section(pipeline)
    body = pipeline[section].replace("licm<allowspeculation>", "licm<no-allowspeculation>")
    if body == pipeline[section]: raise ValueError("Missing speculative LICM in CGSCC pipeline")
    return pipeline[:section.start] + body + pipeline[section.stop:]


def without_attributor(options):
    return ["--attributor-enable=none" if str(arg).startswith("--attributor-enable=") else arg for arg in options]


def with_passes(command, passes):
    return ["--passes=" + passes if str(arg).startswith("--passes=") else arg for arg in command]


def infer_attributes(command, ir: str, run) -> str:
    """Avoid Attributor's costly BranchInst path exploration, retaining full H2S."""
    return branches(run(command, input_text=switches(ir)))


def pass_list(command, target_header, run):
    # opt adds a verifier and output pass around the requested pipeline.
    plan = run([*command, "--print-pipeline-passes"], input_text=target_header).strip()
    return plan.removeprefix("verify,").removesuffix(",verify,print")


def run_expanded(command, pipeline, ir, run):
    return run([*with_passes(command, pipeline), HOT_CALLSITE], input_text=ir)


def optimize(command, ir: str, target_header: str, run) -> str:
    pipeline = pass_list(command, target_header, run)
    if "--attributor-enable=none" in command:
        # Library bodies already had function simplification. Inlining invalidates this marker on changed callers.
        start = pipeline.index("cgscc(devirt<")
        marker = "function(require<should-not-run-function-passes>),"
        return run_expanded(command, pipeline[:start] + marker + pipeline[start:], ir, run)
    prefix, separator, suffix = pipeline.partition(",attributor,")
    if not separator or ",attributor," in suffix: raise ValueError(f"Expected one module Attributor pass: {pipeline}")

    prepared = run(with_passes(command, prefix), input_text=ir)
    attributed = infer_attributes(with_passes(command, "attributor"), prepared, run)
    final = without_attributor(command)
    if "--passes=default<O3>" not in command:
        return run(final, input_text=attributed)
    # Preserve alias metadata during second-stage inlining. Later LICM is unchanged.
    pipeline = restrict_licm(prefix + "," + suffix)
    return run_expanded(final, "hotcoldsplit," + pipeline, attributed, run)
