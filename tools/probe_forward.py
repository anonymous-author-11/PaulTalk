import argparse

from tools import llvm_body as quality
from tools.probe_effects import DATA, PROJECT, ROOT, run_probe


def probe(debug, resuming, quiet, locals_only):
    source = (PROJECT / "Coroutine Design/forward_regions.ll").read_text()
    if not resuming: source = source.replace("@resuming = internal constant i1 true", "@resuming = internal constant i1 false")
    if quiet: source = source.replace("@audit = internal constant i1 true", "@audit = internal constant i1 false")
    if locals_only: source = source.replace("@with_outputs = internal constant i1 true", "@with_outputs = internal constant i1 false")
    mode = "debug" if debug else "release"
    label = "resume" if resuming else "return"
    audit = "quiet" if quiet else "audit"
    case = "locals" if locals_only else "outputs"
    output = ROOT / f"forward_{case}_{label}_{mode}_{audit}"
    probe_result = run_probe((DATA / "coro_runtime.ll").read_text() + source, output, debug, "region")
    ir, result = probe_result.ir, probe_result.stdout
    expected = "42 0\n" if resuming else "17 0\n"
    if result != expected: raise AssertionError(f"Expected {expected!r}, got {result!r}")
    main = quality.main_body(ir)
    if locals_only and quiet and resuming and not debug:
        forbidden = (
            r"^(Create.*Region|Remove.*Region|Allocate.*|Reap.*|malloc|calloc|free)$",
            r"^llvm\.mem(?:cpy|set).*$", r"^(work|helper|handler)$",
        )
        quality.assert_forbidden_calls("forward", main, forbidden)
    print(mode, label, audit, case, repr(result), flush=True)
    print("Main lines:", sum(not quality.is_terminator(line) for line in main))
    print("Calls:", quality.main_calls(main))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--returning", action="store_true")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--locals", action="store_true", help="Isolate local-region reclamation from deferred output materialization.")
    args = parser.parse_args()
    ROOT.mkdir(exist_ok=True)
    probe(args.debug, not args.returning, args.quiet, args.locals)


if __name__ == "__main__": main()
