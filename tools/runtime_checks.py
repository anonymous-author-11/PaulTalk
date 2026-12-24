import re
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import ptalk_compile


class RuntimeChecks:
    counters = (
        "job_saves", "job_saved_bytes", "job_restores", "job_restored_bytes",
        "caller_saves", "caller_saved_bytes", "caller_restores", "caller_restored_bytes",
        "caller_regions", "stack_saves", "stack_saved_bytes", "stack_restores", "stack_restored_bytes",
        "snapshot_allocations", "snapshot_allocated_bytes", "buckets", "bucket_bytes",
        "input_refs", "region_growth",
    )
    prefix = "PTALK_RUNTIME "

    def __init__(self, backend, full_copy=False):
        self.backend = backend
        self.full_copy = full_copy
        self.counts = {}

    @staticmethod
    def insert(source: str, name: str, extra: str | None = None) -> str:
        # Match the same named points as the PaulTalk runner. The runtime
        # supplies a complete alternate instruction for forced stack copies.
        line = re.compile(rf"(?m)^.*; probe {name}(?: (.*))?$")
        matches = list(line.finditer(source))
        if len(matches) != 1:
            raise ValueError(f"Expected one probe named {name}")
        site = matches[0]
        operands = site[1] or ""
        code = f"  {operands}" if extra is None else extra.format(*operands.split())
        return source[:site.start()] + code.rstrip() + source[site.end():]

    @staticmethod
    def increment(name, amount, suffix=""):
        local = f"test_{name}{suffix}"
        return (
            f"  %{local} = load volatile i64, ptr @test_{name}\n"
            f"  %{local}_next = add i64 %{local}, {amount}\n"
            f"  store volatile i64 %{local}_next, ptr @test_{name}\n"
        )

    def transfer(self, group: str, action: str) -> str:
        count = self.increment(f"{group}_{action}s", "1")
        return count + self.increment(f"{group}_{action}d_bytes", "{0}")

    def instrument(self, source):
        source = source.replace("\n  ; measure ", "\n  ")
        for group, action in (("job", "save"), ("job", "restore"), ("caller", "save"), ("caller", "restore")):
            source = self.insert(source, f"{group}_{action}", self.transfer(group, action))
        extra = self.increment("snapshot_allocations", "1") + self.increment("snapshot_allocated_bytes", "{0}")
        source = self.insert(source, "snapshot", extra)
        alternatives = ("park", "overlap", "restore") if self.full_copy else ()
        for site in alternatives:
            source = self.insert(source, site)
        for action in ("save", "restore"):
            extra = self.increment(f"stack_{action}s", "1") + self.increment(f"stack_{action}d_bytes", "{0}")
            source = self.insert(source, f"stack_{action}", extra)
        declarations = "\n".join(f"@test_{name} = hidden global i64 0" for name in self.counters)
        dependency = ptalk_compile.REGION_RUNTIME_PATH if self.backend == "region" else ptalk_compile.NO_REGION_RUNTIME_PATH
        extra = ("AllocateBucket", "GrowRegion") if self.backend == "region" else ()
        affected = self.counter_functions(source + "\n" + dependency.read_text(), extra)
        return self.counter_effects(source, affected) + "\n" + declarations + "\n"

    @staticmethod
    def counter_functions(source, extra=()):
        pattern = r"(?m)^define [^\n]*@([-\w.$]+)\([^\n]*\{([\s\S]*?)^}"
        functions = dict(re.findall(pattern, source))
        calls = {name:set(re.findall(r"\b(?:call|invoke)\b[^@\n]*@([-\w.$]+)\(", body)) for name, body in functions.items()}
        indirect = r"\b(?:call|invoke)\b[^@\n]*%[-\w.]+\("
        affected = set(extra) | {name for name, body in functions.items() if "@test_" in body or re.search(indirect, body)}
        while True:
            expanded = affected | {name for name, targets in calls.items() if targets & affected}
            if expanded == affected: return affected
            affected = expanded

    @staticmethod
    def counter_effects(source, affected=None):
        # Counters widen the effects of their writers and callers, not unrelated helpers.
        lines = source.splitlines(keepends=True)
        for index, line in enumerate(lines):
            if "@llvm." in line or " asm " in line: continue
            target = re.search(r"\b(?:define|declare|call|invoke)\b[^@\n]*@([-\w.$]+)\(", line)
            if affected is not None and (target is None or target[1] not in affected): continue
            lines[index] = re.sub(r" memory\([^)]*\)", "", line)
        return "".join(lines)

    def report(self):
        names = (*self.counters, "live_regions", "free_list_ok")
        format_text = "\n" + self.prefix + " ".join("%lld" for name in names) + "\n\0"
        escaped = format_text.replace("\n", r"\0A").replace("\0", r"\00")
        lines = [f'@test_format = private constant [{len(format_text)} x i8] c"{escaped}"']
        lines.extend(f"@test_{name} = external global i64" for name in self.counters)
        lines.extend(("declare i32 @atexit(ptr)", "define void @test_runtime_report() noinline {"))
        lines.extend(f"  %{name} = load volatile i64, ptr @test_{name}" for name in self.counters)
        lines.append("  %audit = call { i64, i64 } @test_region_audit()")
        lines.append("  %live_regions = extractvalue { i64, i64 } %audit, 0")
        lines.append("  %free_list_ok = extractvalue { i64, i64 } %audit, 1")
        args = ", ".join(f"i64 %{name}" for name in names)
        lines.extend((f"  call i32 (ptr, ...) @printf(ptr @test_format, {args})", "  ret void", "}"))
        if self.backend == "region":
            lines.append((ptalk_compile.DIST_FOLDER / "test_modules/suite/probes/runtime_checks.ll").read_text())
        else:
            lines.append("define { i64, i64 } @test_region_audit() { ret { i64, i64 } { i64 0, i64 1 } }")
        return "\n".join(lines)

    def instrument_utils(self, source):
        extra = "  %test_registered = call i32 @atexit(ptr @test_runtime_report)\n"
        source = self.insert(source, "startup", extra)
        return source + "\n" + self.report()

    def instrument_regions(self, source):
        if self.backend != "region": return source
        extra = self.increment("buckets", "1") + self.increment("bucket_bytes", "{0}")
        source = self.insert(source, "bucket", extra)
        source = self.insert(source, "growth", self.increment("region_growth", "{0}"))
        source = self.insert(source, "backup", self.increment("caller_regions", "1"))
        source = self.insert(source, "retain", self.increment("input_refs", "1"))
        # Counter writes are published data; they cannot change active-frame TLS.
        source = re.sub(r"(?m)^(  %\w+ = call[^\n]*@AllocateBucket\([^\n]*\))$", r"\1, !tbaa !33", source)
        for name in ("buckets", "bucket_bytes", "input_refs", "caller_regions", "region_growth"):
            source += f"\n@test_{name} = external global i64\n"
        return self.counter_effects(source, self.counter_functions(source))

    def prepare(self, build_dir):
        directory = build_dir / "_runtime_checks"
        directory.mkdir(parents=True, exist_ok=True)
        coro = directory / "coro_runtime.ll"
        utils = directory / "utils.ll"
        coro.write_text(self.instrument(ptalk_compile.CORO_RUNTIME_PATH.read_text()))
        utils.write_text(self.instrument_utils(ptalk_compile.UTILS_PATH.read_text()))
        original = ptalk_compile.REGION_RUNTIME_PATH if self.backend == "region" else ptalk_compile.NO_REGION_RUNTIME_PATH
        regions = directory / original.name
        regions.write_text(self.instrument_regions(original.read_text()))
        key = "REGION_RUNTIME_PATH" if self.backend == "region" else "NO_REGION_RUNTIME_PATH"
        return {"CORO_RUNTIME_PATH": coro, "UTILS_PATH": utils, key: regions}

    @contextmanager
    def runtime(self, build_dir):
        with patch.multiple(ptalk_compile, **self.prepare(build_dir)): yield self

    def read(self, output):
        pattern = rf"(?m)^{self.prefix}([0-9 -]+)$"
        matches = list(re.finditer(pattern, output))
        if len(matches) != 1: raise AssertionError(f"Expected one runtime report:\n{output}")
        match = matches[0]
        values = tuple(map(int, match[1].split()))
        names = (*self.counters, "live_regions", "free_list_ok")
        if len(values) != len(names): raise AssertionError(f"Incomplete runtime report: {match[0]}")
        self.counts = dict(zip(names, values))
        return (output[:match.start()] + output[match.end():]).strip()
