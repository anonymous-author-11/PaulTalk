"""Check .ptalk files against PaulTalk style rules.

Rules:
1. At most 3 indentation levels (<= 12 leading spaces).
2. No more than one statement per line (<= 1 semicolon outside strings/comments/fn literals).
3. Max 100 non-comment characters per line.
4. Method signatures must be on one line.
5. Conditional headers must be on one line (for `if`, `while`, must contain `{`).
6. One-line methods need blank lines except next to other one-line methods.
7. Getter and setter declarations precede all other methods in their class.
8. A class declares at most 10 fields.
9. Group consecutive reads of like-named getters on the same receiver in a tuple assignment.
10. A tuple destructuring assignment fits on one physical line.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


MAX_INDENT_SPACES = 12
MAX_LINE_WIDTH = 100
MAX_FIELDS = 10


RULE_INDENT = "R1-indent<=3"
RULE_ONE_STMT = "R2-one-semicolon"
RULE_MAX_WIDTH = f"R3-line-width<={MAX_LINE_WIDTH}"
RULE_SIGNATURE = "R4-def-header-one-line"
RULE_CONDITION = "R5-cond-header-one-line"
RULE_METHOD_SPACING = "R6-one-line-method-spacing"
RULE_ACCESSOR_ORDER = "R7-accessors-first"
RULE_FIELDS = f"R8-fields<={MAX_FIELDS}"
RULE_GETTER_READS = "R9-group-getter-reads"
RULE_TUPLE_LINE = "R10-tuple-one-line"
RULE_TAKING = "R11-taking-one-line"


DEF_RE = re.compile(r"^\s*def\b")
ABSTRACT_DEF_RE = re.compile(r"^\s*abstract\s+def\b")
INIT_RE = re.compile(r"^\s*def\s+init\s*\(")
TAKING_RE = re.compile(r"(?<![.\w])taking\b(?!\s*\()")
CONSTRUCTOR_RE = re.compile(r"\b[A-Z]\w*(?:\[[\w.,\s\[\]?|]+\])?$")
IF_RE = re.compile(r"^\s*(?:else\s+)?if\b")
WHILE_RE = re.compile(r"^\s*while\b")
SIGNATURE_CONTINUATION_RE = re.compile(r"^\s*(?:->|yields\b|~>|\{)")
METHOD_RE = re.compile(r"^\s*(?:abstract\s+)?def\b")
LITERAL_RE = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'")
DECL_TOKEN_RE = re.compile(r"[A-Za-z_@][\w@]*|\S")
VARIABLE = r"(?:[a-z_]|@[a-zA-Z])[a-zA-Z0-9_]*"
ASSIGNMENT = rf"(?P<indent>[ \t]*)(?P<target>{VARIABLE})\s*=\s*"
GETTER_READ_RE = re.compile(ASSIGNMENT + rf"(?P<receiver>{VARIABLE})\s*\.\s*(?P<getter>[a-zA-Z_]\w*)\s*\(\s*\)\s*;\s*")
TUPLE_TOKEN_RE = re.compile(r"==|=>|!=|<=|>=|[^\s()\[\]{},;=<>!]+|\S")


@dataclass
class Violation:
    rule: str
    line_number: int
    message: str
    text: str


@dataclass
class SemicolonScanState:
    in_fn_literal_depth: int = 0
    pending_fn_block: bool = False


@dataclass
class MethodLines:
    start: int
    end: int
    compact: bool


@dataclass
class ClassBody:
    name: str
    depth: int
    has_methods: bool = False
    fields: int = 0


def collect_targets(paths: list[str]) -> list[Path]:
    targets: list[Path] = []
    for raw in paths:
        path = Path(raw)
        if not path.exists():
            raise FileNotFoundError(f"Path not found: {path}")
        if path.is_dir():
            targets.extend(sorted(path.rglob("*.ptalk")))
            continue
        if path.suffix == ".ptalk":
            targets.append(path)
    return sorted(set(targets))


def strip_comments(line: str, in_block_comment: bool) -> tuple[str, bool]:
    """Return code with comments removed, preserving strings."""
    out: list[str] = []
    index = 0
    in_single = False
    in_double = False
    escaped = False

    while index < len(line):
        char = line[index]
        nxt = line[index : index + 2]

        if in_block_comment:
            if nxt == "*/":
                in_block_comment = False
                index += 2
                continue
            index += 1
            continue

        if in_single or in_double:
            out.append(char)
            if escaped:
                escaped = False
                index += 1
                continue
            if char == "\\":
                escaped = True
                index += 1
                continue
            if in_single and char == "'":
                in_single = False
            if in_double and char == '"':
                in_double = False
            index += 1
            continue

        if nxt == "//":
            break
        if nxt == "/*":
            in_block_comment = True
            index += 2
            continue
        if char == "'":
            in_single = True
            out.append(char)
            index += 1
            continue
        if char == '"':
            in_double = True
            out.append(char)
            index += 1
            continue

        out.append(char)
        index += 1

    return "".join(out), in_block_comment


def count_semicolons_outside_strings(
    code: str, state: SemicolonScanState
) -> int:
    count = 0
    in_single = False
    in_double = False
    escaped = False
    index = 0

    while index < len(code):
        char = code[index]
        if in_single or in_double:
            if escaped:
                escaped = False
                index += 1
                continue
            if char == "\\":
                escaped = True
                index += 1
                continue
            if in_single and char == "'":
                in_single = False
            if in_double and char == '"':
                in_double = False
            index += 1
            continue

        if char == "'":
            in_single = True
            index += 1
            continue
        if char == '"':
            in_double = True
            index += 1
            continue

        if state.in_fn_literal_depth > 0:
            if char == "{":
                state.in_fn_literal_depth += 1
            if char == "}":
                state.in_fn_literal_depth -= 1
            index += 1
            continue

        if state.pending_fn_block:
            if char.isspace():
                index += 1
                continue
            if char == "{":
                state.in_fn_literal_depth = 1
                state.pending_fn_block = False
                index += 1
                continue
            state.pending_fn_block = False

        if code[index : index + 2] == "=>":
            state.pending_fn_block = True
            index += 2
            continue

        if char == ";":
            count += 1
        index += 1

    return count


def abstract_signature_incomplete(stripped: str) -> bool:
    if stripped.endswith(("->", "~>", ",")): return True
    if re.search(r"\byields\s*$", stripped): return True
    if stripped.count("(") != stripped.count(")"): return True
    return stripped.count("[") != stripped.count("]")


def brace_end(code: list[str], index: int) -> int:
    depth = code[index].count("{") - code[index].count("}")
    while depth > 0 and index + 1 < len(code):
        index += 1
        depth += code[index].count("{") - code[index].count("}")
    return index


def method_lines(code: list[str]) -> list[MethodLines]:
    methods = []
    index = 0
    while index < len(code):
        if not METHOD_RE.match(code[index]):
            index += 1
            continue
        start = index
        index = brace_end(code, index)
        compact = index == start
        # A trailing region contract belongs to the preceding declaration.
        following = index + 1
        while following < len(code) and not code[following].strip(): following += 1
        if following < len(code) and code[following].lstrip().startswith("~>"):
            index = brace_end(code, following)
        methods.append(MethodLines(start, index, compact))
        index += 1
    return methods


def method_spacing(lines: list[str], code: list[str]) -> list[Violation]:
    methods = method_lines(code)
    compact_lines = {line for method in methods if method.compact for line in range(method.start, method.end + 1)}
    violations = []
    for method in methods:
        if not method.compact: continue
        neighbors = {"before":method.start - 1, "after":method.end + 1}
        sides = [side for side, line in neighbors.items() if 0 <= line < len(lines) and lines[line].strip() and line not in compact_lines]
        if not sides: continue
        message = f"Blank line required {' and '.join(sides)} a one-line method unless next to another one-line method."
        violations.append(Violation(RULE_METHOD_SPACING, method.start + 1, message, lines[method.start]))
    return violations


def class_rules(lines: list[str], code: list[str]) -> list[Violation]:
    classes = []
    depth = 0
    pending_class = ""
    invalid_lines = set()
    violations = []
    tokens = [(line, match[0]) for line, text in enumerate(code) for match in DECL_TOKEN_RE.finditer(text)]
    for index, (line, token) in enumerate(tokens):
        following = tokens[index + 1][1] if index + 1 < len(tokens) else ""
        if token == "class" and following.isidentifier(): pending_class = following
        if token == "{":
            depth += 1
            if pending_class: classes.append(ClassBody(pending_class, depth))
            pending_class = ""
            continue
        if token == "}":
            if classes and classes[-1].depth == depth: classes.pop()
            depth -= 1
            continue
        if not classes or classes[-1].depth != depth: continue
        body = classes[-1]
        if token == "def": body.has_methods = True
        if not body.has_methods and token.startswith("@") and following == ":":
            body.fields += 1
            if body.fields != MAX_FIELDS + 1: continue
            message = f"{body.name} declares more than {MAX_FIELDS} fields ({token} is field {body.fields})."
            violations.append(Violation(RULE_FIELDS, line + 1, message, lines[line]))
        accessor = token in {"getter", "getters", "setter", "setters"} and following.startswith("@")
        if accessor and body.has_methods:
            invalid_lines.add(line)
    message = "Getter and setter declarations must precede all other methods in their class."
    violations.extend(Violation(RULE_ACCESSOR_ORDER, line + 1, message, lines[line]) for line in sorted(invalid_lines))
    return violations


def grouped_getters(lines: list[str], code: list[str]) -> list[Violation]:
    violations = []
    names = set()
    previous = None
    for index, text in enumerate(code):
        read = GETTER_READ_RE.fullmatch(text)
        if not read or read["target"] == read["receiver"] or read["target"].removeprefix("@") != read["getter"]:
            names.clear()
            continue
        receiver = read.group("indent", "receiver")
        if receiver != previous or read["target"] in names: names.clear()
        if not names: first = index
        if len(names) == 1:
            message = f"Group consecutive getter reads from {read['receiver']} in a tuple assignment."
            violations.append(Violation(RULE_GETTER_READS, first + 1, message, lines[first]))
        previous = receiver
        names.add(read["target"])
    return violations


def multiline_tuples(lines: list[str], code: list[str]) -> list[Violation]:
    violations = []
    message = "Keep tuple destructuring on one line."
    groups = []
    assignments = {}
    previous = ";"
    target = None
    tokens = ((n, token) for n, line in enumerate(code, 1) for token in TUPLE_TOKEN_RE.findall(line))
    for number, token in tokens:
        if token == "=" and target is not None: assignments[len(groups)] = target
        target = None
        if token in ("(", "[", "{"):
            start = number if token == "(" and previous in (";", "{", "}") else None
            groups.append((start, False))
        elif token == "," and groups:
            groups[-1] = (groups[-1][0], True)
        elif token in (")", "]", "}") and groups:
            start, comma = groups.pop()
            if comma: target = start
        elif token == ";":
            start = assignments.pop(len(groups), number)
            if start != number: violations.append(Violation(RULE_TUPLE_LINE, start, message, lines[start - 1]))
        previous = token
    return violations


def opens_body(prefix: str) -> bool:
    if prefix.endswith("=>"): return False
    head = CONSTRUCTOR_RE.search(prefix)
    if not head: return True
    return prefix[:head.start()].rstrip().endswith((" into", " as"))


def taking_body(line: str) -> bool:
    depth = 0
    for token in re.finditer(r"[(){}\[\]]", line):
        if token[0] == "{" and not depth and opens_body(line[:token.start()].rstrip()): return True
        depth += 1 if token[0] in "([{" else -1
    return False


def check_file(path: Path) -> list[Violation]:
    violations: list[Violation] = []
    in_block_comment = False
    semicolon_state = SemicolonScanState()
    pending_abstract: tuple[int, str] | None = None
    lines = path.read_text(encoding="utf-8").splitlines()
    code_lines = []

    for line_number, raw in enumerate(lines, 1):
        code, in_block_comment = strip_comments(raw, in_block_comment)
        code_lines.append(code)
        code_width = len(code.rstrip())
        if code_width > MAX_LINE_WIDTH:
            message = f"Line has {code_width} non-comment chars (max {MAX_LINE_WIDTH})."
            violations.append(Violation(RULE_MAX_WIDTH, line_number, message, raw))

        leading_spaces = len(raw) - len(raw.lstrip(" "))
        if raw.strip() and leading_spaces > MAX_INDENT_SPACES:
            violations.append(
                Violation(
                    RULE_INDENT,
                    line_number,
                    f"Leading spaces = {leading_spaces} (max {MAX_INDENT_SPACES}).",
                    raw,
                )
            )

        stripped = code.strip()
        if not stripped:
            continue

        if pending_abstract and SIGNATURE_CONTINUATION_RE.match(stripped):
            pending_line, pending_raw = pending_abstract
            message = "Method signature must be on one line."
            violations.append(Violation(RULE_SIGNATURE, pending_line, message, pending_raw))
            pending_abstract = None
        if pending_abstract:
            pending_abstract = None

        semicolons = count_semicolons_outside_strings(code, semicolon_state)
        if semicolons > 1:
            violations.append(
                Violation(
                    RULE_ONE_STMT,
                    line_number,
                    f"Semicolons outside strings/comments/fn literals = {semicolons} (max 1).",
                    raw,
                )
            )

        abstract_def = ABSTRACT_DEF_RE.match(stripped)
        bodyless_abstract = abstract_def and "{" not in stripped
        if abstract_def and not bodyless_abstract: continue
        if bodyless_abstract and not abstract_signature_incomplete(stripped):
            pending_abstract = (line_number, raw)
            continue
        if bodyless_abstract:
            violations.append(Violation(RULE_SIGNATURE, line_number, "Method signature must be on one line.", raw))
            continue

        if INIT_RE.match(stripped) and not abstract_signature_incomplete(stripped): continue
        if DEF_RE.match(stripped) and "{" not in stripped:
            violations.append(
                Violation(
                    RULE_SIGNATURE,
                    line_number,
                    "Method signature must be on one line and include '{' for a concrete body.",
                    raw,
                )
            )

        if (IF_RE.match(stripped) or WHILE_RE.match(stripped)) and "{" not in stripped:
            violations.append(
                Violation(
                    RULE_CONDITION,
                    line_number,
                    "Conditional header line must include '{'.",
                    raw,
                )
            )

    violations.extend(grouped_getters(lines, code_lines))
    masked = [LITERAL_RE.sub("", line) for line in code_lines]
    for number, line in enumerate(masked, 1):
        for start in TAKING_RE.finditer(line):
            if taking_body(line[start.end():]): continue
            message = "Keep the taking clause and its opening brace on one line."
            violations.append(Violation(RULE_TAKING, number, message, lines[number - 1]))
    return violations + method_spacing(lines, masked) + class_rules(lines, masked) + multiline_tuples(lines, masked)


def print_violations(path: Path, violations: Iterable[Violation]) -> None:
    print(f"{path}:")
    for violation in violations:
        print(
            f"  {violation.rule} line {violation.line_number}: {violation.message}"
        )
        print(f"    {violation.text}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Check .ptalk files against PaulTalk style rules.")
    help_text = "One or more .ptalk files or directories (directories are scanned recursively)."
    parser.add_argument("paths", nargs="+", help=help_text)
    args = parser.parse_args()

    try:
        targets = collect_targets(args.paths)
    except FileNotFoundError as error:
        print(str(error), file=sys.stderr)
        return 2

    if not targets:
        print("No .ptalk files found in the provided paths.", file=sys.stderr)
        return 2

    total_violations = 0
    for path in targets:
        violations = check_file(path)
        if not violations:
            print(f"{path}: PASS")
            continue
        total_violations += len(violations)
        print_violations(path, violations)

    if total_violations == 0:
        return 0

    print(f"Total violations: {total_violations}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
