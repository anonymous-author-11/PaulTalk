"""Read the parts of opt's assembly used by the standalone development probes."""

import re
from collections.abc import Iterable

CALLEE = re.compile(r'\b(?:call|invoke)\b.*?@(?:"([^"]+)"|([\w$.-]+))\s*\(')


def main_body(ir: str) -> list[str]:
    header = re.search(r"(?m)^define\b[^\n]*\s@main\(", ir)
    if header is None:
        raise ValueError("Missing definition of @main.")
    start = ir.index("\n", header.end()) + 1
    end = ir.index("\n}", start)
    return [line.strip() for line in ir[start:end].splitlines() if line.strip()]


def main_calls(lines: Iterable[str]) -> list[str]:
    calls = []
    for line in lines:
        if not re.search(r"\b(?:call|invoke)\s", line): continue
        match = CALLEE.search(line)
        calls.append((match[1] or match[2]) if match else line)
    return calls


def is_terminator(line: str) -> bool:
    return line.startswith(("ret ", "br ", "switch "))


def assert_forbidden_calls(name: str, body: list[str], patterns: Iterable[str]) -> None:
    rules = tuple(map(re.compile, patterns))
    for call in main_calls(body):
        if any(rule.match(call) for rule in rules):
            raise AssertionError(f"{name} should not call {call}")
