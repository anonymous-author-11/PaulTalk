"""Replay a class-header ABI on LLVM text from the PaulTalk debug backend.

Run once per translation unit and on wrappers.ll, before the usual debug passes.
The input is the LLVM printer's output for this compiler, not arbitrary LLVM.
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

OBJECT = "{ ptr, ptr, i64, i32, i32 }"
ERASED = "{ ptr, i192 }"
REF = "__REF"
PAIR = [REF, REF, "ptr"]
# Preserve the signatures used by the runtime, including primitive factories.
WIDE = {"ptr": [[REF], [REF, "i32"]], REF: [["ptr"], ["ptr", "i128"]]}
FUNCTION = re.compile(r"^define .*?^}", re.M | re.S)
SYMBOL = r'@(?:"[^"]+"|[^ (]+)'
HEADER = re.compile(rf"({SYMBOL})\(([^)]*)\)")
CALL = re.compile(rf"^  (?:(%[-.\w]+) = )?call (.*?) ({SYMBOL}|%[-.\w]+)\(")
ARGUMENT = re.compile(r"(?<=[(,]) ?__REF (%[-.\w]+)(?=[,)])")
NUMBERED = re.compile(r'"[^"\n]*"|%(\d+)(?![.\w])|^(\d+):', re.M)
NEW = re.compile(r"insertvalue __REF \{ ptr (@[^,]+), ptr null, i64 0, i32 0, i32 0 \}, ptr (%v\d+), 1")
ALLOCATE = re.compile(r"  (%v\d+) = call ptr @Allocate\(ptr (%v\d+), i64 (%v\d+|\d+)\)")


def name(match: re.Match) -> str:
    if match[1]:
        return "%v" + match[1]
    if match[2]:
        return "v" + match[2] + ":"
    return match[0]


def primitive_views(builtins: str) -> set[str]:
    # An interface implemented by a scalar can receive bits in its payload.
    pattern = r"^@\w+_typ_hashtbl = constant .*?\} \{ \[\d+ x ptr\] \[([^\]]+)\]"
    tables = re.findall(pattern, builtins, re.M)
    if not tables:
        raise ValueError("Expected primitive vtables in the builtins module")
    return set(re.findall(r"ptr (@[^, )]+)", ", ".join(tables)))


def boxed_values(body: str, views: set[str]) -> set[str]:
    tags = dict(re.findall(r"(%\w+) = extractvalue __REF (%\w+), 0", body))
    casts = re.findall(r"(%\w+) = call i32 @get_offset\(ptr (%\w+), ptr (@[^)]+)\)", body)
    offsets = {dest for dest, _, owner in casts if owner in views}
    values = {tags[tag] for _, tag, owner in casts if tag in tags and owner in views}
    for result, offset in re.findall(r"(%\w+) = insertvalue __REF %\w+, i32 (%\w+), 3", body):
        if offset in offsets:
            values.add(result)
    return values


def borrowed_inputs(text: str, views: set[str]) -> dict[str, set[int]]:
    # Outlined expressions can move a scalar-to-interface conversion into a helper.
    borrowed = {}
    for match in FUNCTION.finditer(text):
        head = match[0].partition("\n")[0]
        if "internal " not in head or REF not in head:
            continue
        sig = HEADER.search(head)
        values = boxed_values(match[0], views)
        args = ARGUMENT.findall("(" + sig[2] + ")")
        borrowed[sig[1]] = {i for i, arg in enumerate(args) if arg in values}
    return borrowed


def coroutine_values(body: str) -> set[str]:
    jobs = set(re.findall(r"(%v\d+) = insertvalue __REF \{ ptr @coro_typ,", body))
    if not jobs:
        return jobs
    for result, source in re.findall(r"(%v\d+) = insertvalue __REF (%v\d+),", body):
        if source in jobs:
            jobs.add(result)
    return jobs


class Signature:
    def __init__(self, result: str, arguments: str):
        types = [arg.split(" ")[0] for arg in arguments.split(", ")]
        self.keep = types in WIDE.get(result, [])
        self.method = types[:3] == PAIR
        self.selector = result == "ptr" and types in ([REF, "ptr"], ["ptr", REF, "ptr"])
        # Two calls through the same overloaded slot can disagree about a
        # class versus erased result. Keep their existing wide results here.
        self.returns_ref = result == REF and not self.keep and not (self.method and ERASED in arguments)

    def offset(self, index: int) -> bool:
        return not self.selector and (not self.method or index >= 2)


class Arguments:
    def __init__(self, function: Function, signature: Signature, target: str):
        self.function = function
        self.signature = signature
        self.borrowed = function.borrowed.get(target, ())
        self.saved = {}
        self.index = -1

    def replace(self, arg: re.Match) -> str:
        self.index += 1
        source = arg[1]
        suffix = ""
        if self.signature.offset(self.index):
            view = f"%adj{len(self.function.lines)}"
            self.function.emit(f"{view} = extractvalue __REF {source}, 3")
            suffix = ", i32 " + view
        if source not in self.saved:
            self.saved[source] = self.function.address(source, self.index in self.borrowed)
        space = " " if arg[0].startswith(" ") else ""
        return space + "ptr " + self.saved[source] + suffix


class Function:
    def __init__(self, body: str, views: set[str], borrowed: dict[str, set[int]]):
        self.body = NUMBERED.sub(name, body)
        self.borrowed = borrowed
        self.boxes = boxed_values(self.body, views)
        self.boxes.update(coroutine_values(self.body))
        self.tables = {data: table for table, data in NEW.findall(self.body)}
        self.addresses = {}
        self.lines = []

    def emit(self, text: str) -> None:
        self.lines.append("  " + text)

    def allocate(self, data: str, region: str, size: str) -> None:
        # Preserve the old data address relative to the first user field.
        # The third word, reserved for payloads, starts zero in the region.
        self.emit(f"{data}.size = add i64 {size}, 32")
        self.emit(f"{data}.head = call ptr @Allocate(ptr {region}, i64 {data}.size)")
        self.emit(f"{data} = getelementptr i8, ptr {data}.head, i64 32")
        self.emit(f"store ptr {self.tables[data]}, ptr {data}.head, align 8")
        self.emit(f"{data}.id = call i32 @RegionId(ptr {region})")
        self.emit(f"{data}.at = getelementptr i8, ptr {data}.head, i64 28")
        self.emit(f"{data}.self = getelementptr i8, ptr {data}.head, i64 8")
        self.emit(f"store ptr {data}, ptr {data}.self, align 8")
        self.emit(f"{data}.off = getelementptr i8, ptr {data}.head, i64 24")
        self.emit(f"store i32 10, ptr {data}.off, align 4")
        self.emit(f"store i32 {data}.id, ptr {data}.at, align 4")

    def expand(self, value: str, offset: bool) -> None:
        # Existing bodies still manipulate the five components. Bridge back
        # to those operations and let LLVM discard the unused components.
        self.addresses[value] = value + ".ref"
        previous = "undef"
        for i, typ in enumerate(["ptr", "ptr", "i64", "i32", "i32"]):
            part = value + ".offset" if i == 3 and offset else self.load(value, typ, i)
            result = value if i == 4 else f"{value}.{i}.f"
            self.emit(f"{result} = insertvalue __REF {previous}, {typ} {part}, {i}")
            previous = result

    def load(self, value: str, typ: str, index: int) -> str:
        part = f"{value}.{index}"
        self.emit(f"{part}.p = getelementptr __REF, ptr {value}.ref, i32 0, i32 {index}")
        self.emit(f"{part} = load {typ}, ptr {part}.p, align 4")
        return part

    def address(self, value: str, borrow: bool) -> str:
        key = f"%in{len(self.lines)}"
        if borrow or value in self.boxes:
            self.emit(f"{key} = alloca __REF, align 8")
            self.emit(f"store __REF {value}, ptr {key}, align 8")
            return key
        if value in self.addresses:
            return self.addresses[value]
        self.emit(f"{key} = extractvalue __REF {value}, 1")
        self.emit(f"{key}.ref = getelementptr i8, ptr {key}, i64 -32")
        return key + ".ref"

    def call(self, line: str, match: re.Match) -> None:
        value, result, target = match.groups()
        operands = line[match.end():].split("), !", 1)[0].split(") #", 1)[0].removesuffix(")")
        sig = Signature(result, operands)
        if sig.keep:
            self.lines.append(line)
            return
        operands = Arguments(self, sig, target)
        rewritten = ARGUMENT.sub(operands.replace, line)
        if sig.returns_ref:
            rewritten = rewritten.replace(value + " = call __REF ", value + ".ref = call ptr ", 1)
        self.lines.append(rewritten)
        if sig.returns_ref:
            self.expand(value, False)

    def rewrite(self) -> str:
        lines = self.body.split("\n")
        entry = len(re.findall(r"%v\d+\b", lines[0]))
        head = header(lines[0])
        self.lines = [head, f"v{entry}:"]
        changed = "__REF @" in lines[0] and "__REF @" not in head
        self.inputs(lines[0])
        for line in lines[1:]:
            self.instruction(line, changed)
        return "\n".join(self.lines)

    def inputs(self, original: str) -> None:
        for arg in ARGUMENT.findall(original):
            self.receive(arg, original)

    def receive(self, arg: str, original: str) -> None:
        if f"ptr {arg}.ref" not in self.lines[0]:
            return
        if re.search(re.escape(arg) + r"(?![.\w])", self.body[len(original):]):
            self.expand(arg, arg + ".offset" in self.lines[0])
            return
        self.lines[0] = self.lines[0].replace(arg + ".ref", arg)

    def instruction(self, line: str, changed: bool) -> None:
        alloc = ALLOCATE.match(line)
        if alloc and alloc[1] in self.tables:
            self.allocate(*alloc.groups())
            return
        call = CALL.match(line)
        if REF in line and call:
            self.call(line, call)
            return
        if changed and line.startswith("  ret __REF "):
            source, separator, metadata = line[12:].partition(", !")
            key = f"%rt{len(self.lines)}"
            self.emit(f"{key} = extractvalue __REF {source}, 1")
            self.emit(f"{key}.ref = getelementptr i8, ptr {key}, i64 -32")
            self.emit(f"ret ptr {key}.ref" + separator + metadata)
            return
        self.lines.append(line)


def header(line: str) -> str:
    if REF not in line:
        return line
    match = HEADER.search(line)
    result = line[:match.start()].split()[-1]
    sig = Signature(result, match[2])
    if sig.keep:
        return line
    args = match[2].split(", ")
    for i, arg in enumerate(args):
        if arg.split(" ")[0] != REF:
            continue
        name = arg[len(REF):]
        args[i] = "ptr" + (name + ".ref" if name else "")
        if sig.offset(i):
            args[i] += ", i32" + (name + ".offset" if name else "")
    head = line[:match.start(2)] + ", ".join(args) + line[match.end(2):]
    if sig.returns_ref:
        return head.replace("__REF @", "ptr @", 1)
    return head


def rewrite(text: str, views: set[str]) -> str:
    data = text.replace(OBJECT, REF)
    borrowed = borrowed_inputs(data, views)
    data = re.sub(r"^declare [^\n]+", lambda match: header(match[0]), data, flags=re.M)

    def function(match: re.Match) -> str:
        if REF not in match[0]:
            return match[0]
        return Function(match[0], views, borrowed).rewrite()

    return FUNCTION.sub(function, data).replace(REF, OBJECT)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("builtins", type=Path)
    parser.add_argument("module", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    parents = primitive_views(args.builtins.read_text(encoding="utf8"))
    args.output.write_text(rewrite(args.module.read_text(encoding="utf8"), parents), encoding="utf8")
