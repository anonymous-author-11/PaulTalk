"""Development check for calls from the PaulTalk frontend into Python-compiled code."""

import argparse
from itertools import chain, product
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from unittest.mock import patch

from compiler.bootstrap.dev_build import CompilerImage, DevelopmentBuild
from compiler.bootstrap.stage import NativeStage
from compilation_target import CompilationTarget
from ptalk_compile import BuildDirectory, CompilationJob, OPT_PATH, add_source_directories
from qualified_names import qualified_file_stem
from utils import environment
from variants import ModuleSources


OUT = Path("artifacts/scalar_bootstrap").resolve()
LR = Path("lib/lr").resolve()
TIME = Path("lib/time/native.linux.ptalk").resolve()
CASES = Path("test_modules/cases/frontend").resolve()
ASCII = Path("lib/ascii.ptalk").resolve()
BUILTINS = ASCII.with_name("builtins.ptalk")
FLAGS = Path("lib/file_system/file_flags.linux.ptalk").resolve()
ADVANCE = CASES / "advance.ptalk"
COUNTER = CASES / "counter.ptalk"
SOURCE = Path("compiler").resolve()
ENTRY = SOURCE / "main.ptalk"
EMITTER = SOURCE / "ir/emitter.ptalk"
STATEMENT = SOURCE / "ir/statement.ptalk"
EXPR = SOURCE / "ir/expression.ptalk"
COUNTS = [10, 40, 11, 12, 41, 37, 2**63 - 3, 2**63 - 2, 37, 7, 8, 2**63 - 1, 42, 23, 29, 17, 12]


def compiler_sources(tables=None):
    roots = {"COMPILER_SRC":str(SOURCE)}
    if tables is not None: roots["FRONTEND_TABLES"] = str(tables)
    current = filter(None, os.environ.get("PTALK_PATH", "").split(os.pathsep))
    return environment(PTALK_PATH=os.pathsep.join(dict.fromkeys([*current, *roots])), **roots)


def project(source):
    job = DevelopmentBuild(source, build_dir="temp_build", debug=True, timings=False)
    with compiler_sources():
        add_source_directories(source)
        job.resolve_graph()
    return job


def arguments(source, image, directory):
    return project(source).frontend_arguments(source, image, directory)


def compiler_inputs(source, image, *fixtures):
    # The host compiles the caller. Use PaulTalk for the compiler library
    # it imports, plus the fixture modules selected for this ABI check.
    job = project(source)
    paths = job.dependencies.selected_list(job.target)
    modules = (path for path in paths if path.is_relative_to(SOURCE))
    return [(path, image) for path in chain(modules, fixtures)]


def frontend(fresh, prepare=None, plan=False, checked_edit=None):
    table = OUT / "scalar_tables.ptalk"
    inputs = (LR / "paultalk.grammar", LR / "paultalk.messages")
    if not table.is_file() or any(path.stat().st_mtime_ns > table.stat().st_mtime_ns for path in inputs):
        raise SystemExit("Generate the current parser table first; see compiler/README.md.")
    frontend = OUT / "frontend.exe"
    with compiler_sources(OUT):
        job = DevelopmentBuild(ENTRY, frontend, "temp_build", debug=True, timings=False)
        job.build_frontend(fresh, prepare, plan, checked_edit=checked_edit)
    return frontend


def compare(frontend, directory, compile_path):
    directory.mkdir(parents=True, exist_ok=True)
    native = directory / "native.ptalk"
    caller = directory / "caller.ptalk"
    shutil.copyfile(TIME, native)
    shutil.copyfile(CASES / "posix.ptalk", directory / "posix.ptalk")
    shutil.copyfile(CASES / "caller.ptalk", caller)
    results = []
    for name, overrides in (("reference", []), ("alternate", [(native, frontend)])):
        exe = directory / f"{name}.exe"
        compile_path(caller, exe, True, module_frontends=overrides)
        results.append(subprocess.check_output((exe,), text=True, timeout=30).splitlines())
    expected = [str(2**63 - 2), str(2**63 - 4)]
    if results != [expected, expected]: raise AssertionError(f"Expected {expected}; got {results}")


def compile_path(source, output, debug, *, module_frontends, verify_frontend=True):
    job = CompilationJob(source, output, "temp_build", debug=debug, timings=False)
    job.run(module_frontends=module_frontends, verify_frontend=verify_frontend)

# Python names a simple selector after its method. PaulTalk can share one
# selector among methods that read the same vtable slot. Compare the actual
# function type and instructions, including the offset, for those entries.
SELECTOR_NAME = r"@(?:__pt_slot_\d+|[\w.$]+\.B_[\w.$]+)"
SELECTOR_DEF = (
    rf"^define (?:linkonce_odr )?(?:align \d+ )?ptr ({SELECTOR_NAME})"
    r"(\(.*\))(?: #\d+)? \{\n(  %\w+ = extractvalue .+\n"
    r"  %\w+ = getelementptr .+\n  %\w+ = load ptr, .+\n  ret ptr %\w+\n)\}"
)


def selector_bodies(ir):
    readers = {}
    for name, params, body in re.findall(SELECTOR_DEF, ir, re.MULTILINE):
        # The unused argument may have extra inferred attributes before sharing.
        signature = re.sub(r"\b(?:nocapture|nofree|readnone) ", "", params)
        readers[name] = f"ptr {signature} {{\n{body}}}"
    return readers


def globals_in(bitcode):
    ir = subprocess.check_output((OPT_PATH, "-S", bitcode, "-o", "-"), text=True)
    readers = selector_bodies(ir)

    def resolve(match):
        return readers.get(match[0], match[0])

    result = {}
    for line in ir.splitlines():
        if not line.startswith("@"): continue
        name = line[1:].split(" = ", 1)[0].strip('"')
        result[name] = re.sub(rf"(?<=ptr ){SELECTOR_NAME}(?=[, \]])", resolve, line)
    return result


def table_constants(bitcode, symbol):
    return class_constants(globals_in(bitcode), symbol)


def class_constants(lines, symbol):
    names = [symbol, f"{symbol}_hashtbl", f"{symbol}_offset_tbl"]
    descriptor = f"_parameterization_{symbol}"
    if descriptor in lines and f"_describe_self_{symbol}" in lines[symbol]: names.append(descriptor)
    names.extend(sorted(name for name in lines if name.startswith(f"{symbol}.field_")))
    rows = [lines[name].split(" constant ", 1)[1] for name in names]
    rows[1] = dispatch_table(lines, symbol, rows[1])
    return rows


def dispatch_table(lines, symbol, table):
    # The fixed prefix is shared. Each compiler can choose different methods
    # to call directly, so check those entries against its own method table.
    marker = f", ptr @_entries_{symbol}, ptr @"
    prefix, found, tail = table.partition(marker)
    if not found: return table
    names = [name.strip('"') for name in tail.removesuffix("] }").split(", ptr @")]
    layout = f"[{3 + len(names)} x ptr]"
    header, separator, values = prefix.partition(layout + " } { ")
    ancestors, suffix, hooks = values.rpartition(layout + " [")
    if not separator or not suffix: raise AssertionError(table)
    check_direct_entries(lines, symbol, names)
    return header + ancestors + hooks + marker


def check_direct_entries(lines, symbol, names):
    # Slot zero points at a null function pointer. Python shares the first
    # eight bytes of a zero index. PaulTalk emits a separate pointer.
    word = lines[names[0]]
    zeros = re.search(r" constant \[(\d+) x i8\] zeroinitializer, align (\d+)$", word)
    if not re.search(r" constant ptr null(?:, align \d+)?$", word):
        if not zeros or int(zeros[1]) < 8 or int(zeros[2]) < 8: raise AssertionError(word)
    for name in names[1:]:
        entry = lines[name].split(" constant ptr ")[1]
        if entry != "null" and entry not in lines[symbol]: raise AssertionError(lines[name])

def check_table(root, probe, source=ASCII, symbol=None, reference=None):
    build = BuildDirectory(root, True, probe)
    stem = qualified_file_stem(source)
    if reference is None:
        record = json.loads((build.hashes_folder / (stem + ".hash")).read_text())
        reference = build.bitcodes_folder / record["bitcode"]
    actual = build.dir / "bitcodes" / (stem + ".bc")
    old = globals_in(reference)
    new = globals_in(actual)
    tables = (key for key, row in old.items() if key.endswith("_hashtbl") and " constant " in row)
    symbols = [symbol] if symbol else [key.removesuffix("_hashtbl") for key in tables]
    for name in symbols:
        if class_constants(new, name) != class_constants(old, name): raise AssertionError(f"Different native layout for {name}")

def check_fields(frontend, output, compile_path, build_dir="temp_build"):
    caller = CASES / "counts.ptalk"
    for name, cls in (("reference", None), ("counter", "Counter"), ("wide_counter", "WideCounter")):
        exe = output / f"counts-{name}.exe"
        source = CASES / f"{name}.ptalk"
        compile_path(caller, exe, True, module_frontends=[(source, frontend)] if cls else [])
        values = list(map(int, subprocess.check_output((exe,), text=True, timeout=30).splitlines()))
        if values != COUNTS: raise AssertionError(f"{name}: expected {COUNTS}, got {values}")
        if cls: check_table(build_dir, exe, source, f"frontend.{name}.{cls}")
    check_field_errors(frontend, output)
    records = output / "records.exe"
    pair = BUILTINS.with_name("pair.ptalk")
    sources = [(pair, frontend), (CASES / "record_base.ptalk", frontend)]
    compile_path(CASES / "records.ptalk", records, True, module_frontends=sources)
    values = subprocess.check_output((records,), text=True, timeout=30).splitlines()
    if values != ["4294967301", "11", "changed", "4294967301", "outer", "key", "21", "73"]: raise AssertionError(values)
    check_region_calls(frontend, output, compile_path)
    source = CASES / "indexing.ptalk"
    indexing = output / "indexing.exe"
    compile_path(source, indexing, True, module_frontends=[(source, frontend)], verify_frontend=True)
    values = subprocess.check_output((indexing,), text=True, timeout=30).splitlines()
    if values != ["7"]: raise AssertionError(values)
    protocols = output / "protocols.exe"
    sources = [(CASES / "protocols.ptalk", frontend)]
    compile_path(CASES / "protocol_calls.ptalk", protocols, True, module_frontends=sources)
    values = subprocess.check_output((protocols,), text=True, timeout=30).splitlines()
    if values != ["true", "label", "4", "true", "true", "4294967301", "text", "new", "72"]: raise AssertionError(values)
    check_syntax(frontend, output, compile_path, build_dir)

def check_region_calls(frontend, output, compile_path):
    caller = CASES / "region_calls.ptalk"
    callee = [CASES / "regions.ptalk", BUILTINS.parent / "iteration/iteration.ptalk"]
    expected = ["1", "0", "true", "42", "present", "missing", "false", "true", "4294967301"]
    expected.extend(["label", "***", "3", "42", "0042", "saved", "262144", "73"])
    for name, sources in (("regions", callee), ("region_calls", [caller])):
        exe = output / f"{name}.exe"
        compile_path(caller, exe, True, module_frontends=[(source, frontend) for source in sources])
        values = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
        if values != expected: raise AssertionError((name, values))


def check_syntax(frontend, output, compile_path, build_dir="temp_build"):
    source = CASES / "parse_context.ptalk"
    for mode, replacements in (("reference", []), ("stage", [(source, frontend)])):
        exe = output / f"syntax-walk-{mode}.exe"
        compile_path(CASES / "syntax_walk.ptalk", exe, True, module_frontends=replacements)
        result = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
        if result != ["input", "1", "7", "7", "root", "0", "4", "8"]: raise AssertionError(f"{mode}: {result}")
    check_table(build_dir, exe, source, "frontend.parse_context.ParseContext")
    with tempfile.TemporaryDirectory(dir=output) as directory:
        folder = Path(directory)
        api = folder / "api.ptalk"
        api.write_text("class Item { $bytes : Region } class Api { $result : Region\n abstract def get() -> Item ~> { ret == $result } }")
        caller = folder / "consumer.ptalk"
        caller.write_text("import api; class Consumer { @api : Api\n def init(@api : Api) {} }")
        args = (frontend, "probe.consumer", caller, "api", "probe.api", api, "builtins", "lib.builtins", BUILTINS)
        module = folder / "consumer.mlir"
        bitcode = folder / "consumer.bc"
        module.write_bytes(subprocess.check_output(args, timeout=30))
        subprocess.run([frontend, "--lower", module, bitcode, SOURCE.parent / "data_files"], check=True, timeout=30)
        # The first word counts Consumer, api, the result of get(), and its byte region.
        descriptor = globals_in(bitcode)["_parameterization_probe.consumer.Consumer"]
        if "[ptr inttoptr (i64 4 to ptr)," not in descriptor: raise AssertionError(descriptor)

def check_dispatch(frontend, output, compile_path):
    exe = output / "dispatch.exe"
    sources = (ADVANCE, COUNTER, CASES / "resource_return.ptalk")
    compile_path(CASES / "counts.ptalk", exe, True, module_frontends=[(source, frontend) for source in sources])
    values = list(map(int, subprocess.check_output((exe,), text=True, timeout=30).splitlines()))
    if values != COUNTS: raise AssertionError(f"Unexpected dispatch results: {values}")
    with tempfile.TemporaryDirectory(dir=output) as directory:
        check_shifted_dispatch(frontend, Path(directory), compile_path)
        check_declaration_cache(frontend, Path(directory))
        check_import_headers(frontend, Path(directory))
        check_alias_import(frontend, Path(directory), compile_path)

def check_alias_import(frontend, directory, compile_path):
    (directory / "words.ptalk").write_text("import array; alias Words = Array[String];")
    (directory / "vocabulary.ptalk").write_text("import words;")
    client = directory / "word_count.ptalk"
    client.write_text("import vocabulary; def count(words : Words) -> i32 { return words.size(); }")
    main = directory / "count_words.ptalk"
    main.write_text('import word_count; print(count(["one", "two", "three"]));')
    exe = directory / "count_words.exe"
    compile_path(main, exe, True, module_frontends=[(client, frontend)])
    if subprocess.check_output((exe,), timeout=30).splitlines() != [b"3"]: raise AssertionError("Incorrect array size")

def check_diagnostic(frontend, output, compile_path):
    producer = CASES / "diagnostic.ptalk"
    exe = output / "diagnosed.exe"
    compile_path(CASES / "diagnosed.ptalk", exe, True, module_frontends=[(producer, frontend)])
    lines = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
    if lines != ["sample", "1", "3", "expected digit", "continued"]: raise AssertionError(lines)
    with tempfile.TemporaryDirectory(dir=output) as directory:
        source = Path(directory) / "bad.ptalk"
        program = "class Item {} class Bad { @value : Item\n def init(@value : Item) {} "
        source.write_text(program + "def store(item : Item) { @value = item; } ~> no_alias }")
        args = (frontend, "probe.bad", source, "builtins", "lib.builtins", BUILTINS)
        result = subprocess.run(args, capture_output=True, timeout=30)
        if result.returncode != 1 or result.stdout or b"Unproven storage for '@value'" not in result.stderr:
            raise AssertionError(result)

def check_declaration_cache(frontend, directory):
    caller = directory / "client.ptalk"
    api = directory / "dep.ptalk"
    args = [frontend, "probe.client", caller, "dep", "probe.dep", api]
    cached = {**os.environ, "PTALK_DECL_CACHE":str(directory)}
    caller.write_text("import dep; def read(x : i32) -> i32 { return twice(x); }")
    original = 'def twice(x : i32) -> i32 { text = "\u00e9}";\nreturn x+x; } def bad(x : i32, x : i32) {}'
    api.write_text(original, encoding="utf-8")
    expected = subprocess.check_output(args, timeout=30)
    for _ in range(2):
        if subprocess.check_output(args, env=cached, timeout=30) != expected: raise AssertionError("Cached declarations changed the IR")
    caller.write_text("import dep; def read() { bad(1); }")
    fresh = subprocess.run(args, capture_output=True, timeout=30)
    warm = subprocess.run(args, env=cached, capture_output=True, timeout=30)
    if fresh.returncode != 1 or warm.returncode != 1 or warm.stderr != fresh.stderr or b"dep.ptalk:2:" not in warm.stderr:
        raise AssertionError("Cached diagnostic location changed")
    api.write_text(original.replace('";\n', '")\n'), encoding="utf-8")
    invalid = subprocess.run(args, env=cached, capture_output=True, timeout=30)
    if invalid.returncode != 1 or invalid.stderr == warm.stderr or b"dep.ptalk:1:" not in invalid.stderr: raise AssertionError(invalid)

def check_import_headers(frontend, directory):
    entry = directory / "consumer.ptalk"
    facade = directory / "facade.ptalk"
    dep = directory / "dep.ptalk"
    entry.write_text("import facade; def read(x : Item) -> i32 { return 7; }")
    facade.write_text("import dep;")
    args = [frontend, "probe.consumer", entry, "facade", "probe.facade", facade, "builtins", "lib.builtins", BUILTINS,
            "--origin", "probe.dep", dep,
            "--binding", "probe.consumer", "facade", "probe.facade", "", "",
            "--binding", "probe.facade", "dep", "probe.dep", "", ""]
    env = dict(os.environ, PTALK_DECL_CACHE=str(directory))
    uncached = os.environ.copy()
    uncached.pop("PTALK_DECL_CACHE", None)
    for decl, hidden in product(("class Item {}", "alias Item = i32;"), (False, True, False)):
        directive = "no_export Item;" if hidden else " " * len("no_export Item;")
        dep.write_text(f"{directive} {decl}")
        expected = subprocess.run(args, env=uncached, capture_output=True, timeout=30)
        if hidden and (expected.returncode != 1 or b"Unknown" not in expected.stderr): raise AssertionError(expected)
        if not hidden and (expected.returncode or not expected.stdout): raise AssertionError(expected)
        for _ in range(2):
            run = subprocess.run(args, env=env, capture_output=True, timeout=30)
            matches = run.returncode == expected.returncode and run.stdout == expected.stdout and run.stderr == expected.stderr
            if not matches: raise AssertionError(run)

    definition = "def increment(n : i32) -> i32 { return n + 1; }"
    dep.write_text(definition)
    body = "def compute(n : i32) -> i32 { return increment(n); }"
    entry.write_text("import facade; " + body)
    expected = subprocess.check_output(args, timeout=30)
    if b'func.call @"probe.dep.increment"' not in expected: raise AssertionError(expected)
    other = directory / "other.ptalk"
    other.write_text("import dep;")
    entry.write_text("import facade; import other; " + body)
    diamond = [*args[:3], "other", "probe.other", other, *args[3:],
               "--binding", "probe.consumer", "other", "probe.other", "", "",
               "--binding", "probe.other", "dep", "probe.dep", "", ""]
    if subprocess.check_output(diamond, timeout=30) != expected: raise AssertionError("Diamond changed the call")
    dep.write_text("no_export increment;\n" + definition)
    hidden = subprocess.run(diamond, capture_output=True, timeout=30)
    if hidden.returncode != 1 or hidden.stdout or b"Unknown function 'increment'" not in hidden.stderr:
        raise AssertionError(hidden)
    dep.write_text(definition)
    facade.write_text("import dep; no_export dep.increment; " + definition)
    entry.write_text("import facade; " + body)
    shadow = subprocess.check_output(args, timeout=30)
    if b'func.call @"probe.facade.increment"' not in shadow: raise AssertionError(shadow)

    dep.write_text("alias Width = i32; alias Number = Width; no_export Width;")
    facade.write_text("import dep;")
    entry.write_text("import facade; alias Width = i64; def read(n : Number) -> i32 { return n; }")
    subprocess.check_output(args, timeout=30)
    facade.write_text("import dep; no_export dep.Number; alias Number = i64;")
    entry.write_text("import facade; import other; def read(n : Number) -> i32 { return 7; }")
    conflict = subprocess.run(diamond, capture_output=True, timeout=30)
    if conflict.returncode != 1 or b"Ambiguous imported type 'Number'" not in conflict.stderr: raise AssertionError(conflict)

    dep.write_text("class Box[T] { def init() {} } class Hidden {}")
    factory = "def boxes() -> Box[Hidden] { return Box[Hidden]{}; }"
    entry.write_text("import facade; def read(a : Box[i32], b : Box[i32]) -> i32 { x = boxes(); return 1; }")
    facade.write_text("import dep; no_export dep.Hidden; " + factory)
    private = subprocess.run(args, capture_output=True, timeout=30)
    if private.returncode != 1 or private.stdout or b"Hidden" not in private.stderr: raise AssertionError(private)
    facade.write_text("import dep; " + factory)
    subprocess.check_output(args, timeout=30)

    facade.write_text("import dep; def take(a : Box[i32], b : Box) -> i32 { return 7; }")
    entry.write_text("import facade; def read(a : Box[i32]) -> i32 { return take(a, a); }")
    invalid = subprocess.run(args, capture_output=True, timeout=30)
    if invalid.returncode != 1 or b"Wrong number of type arguments" not in invalid.stderr: raise AssertionError(invalid)
    check_cyclic_imports(frontend, directory)


def check_cyclic_imports(frontend, directory):
    modules = {"first": "import a; def run() -> i32 { return value(); }",
               "second": "import b; def run() -> i32 { return value(); }",
               "a": "import b; import leaf;", "b": "import a;",
               "leaf": "def value() -> i32 { return 7; }"}
    catalog = []
    for name, source in modules.items():
        path = directory / f"{name}.ptalk"
        path.write_text(source)
        catalog.extend(["--origin", name, path])
    for owner, target in [("first", "a"), ("second", "b"), ("a", "b"), ("a", "leaf"), ("b", "a")]:
        catalog.extend(["--binding", owner, target, target, "", ""])
    NativeStage.write_packet(directory / "catalog", catalog)
    outputs = [directory / f"{name}.mlir" for name in ("first", "second")]
    NativeStage.write_packet(directory / "requests", ["first", "module", outputs[0], "second", "module", outputs[1]])
    subprocess.run([frontend, "--project", directory / "catalog", directory / "requests"], check=True, timeout=30)
    for path in outputs:
        if b'func.call @"leaf.value"' not in path.read_bytes(): raise AssertionError(path)

def check_shifted_dispatch(frontend, directory, compile_path):
    counter = directory / "counter.ptalk"
    advance = directory / "advance.ptalk"
    extra = "def decoy() -> i32 { return 99; }\n    def bump() { @next = @next + 1; }\n\n    "
    counter.write_text(COUNTER.read_text().replace("def take()", extra + "def take()"))
    advance.write_text(ADVANCE.read_text() + "\ndef bump(value : Counter) { value.bump(); }\n")
    args = (frontend, "probe.advance", advance, "counter", "probe.counter", counter, "builtins", "lib.builtins", BUILTINS)
    original = subprocess.check_output(args, timeout=30)
    counter.write_text(counter.read_text().replace("old = @next;", "while @next < 0 { @next = 0; }\n        old = @next;"))
    if subprocess.check_output(args, timeout=30) != original: raise AssertionError("Changing the imported body changed advance")
    (directory / "api.ptalk").write_text("import counter;")
    indirect = directory / "indirect.ptalk"
    indirect.write_text(advance.read_text().replace("import counter;", "import api;"))
    caller = directory / "caller.ptalk"
    caller.write_text("import indirect; import io; c = Counter{13}; bump(c); IO.print(advance(c));")
    exe = directory / "shifted.exe"
    compile_path(caller, exe, True, module_frontends=[(indirect, frontend)])
    if subprocess.check_output((exe,), text=True, timeout=30).splitlines() != ["14"]: raise AssertionError("Wrong selector after decoy")
    counter.write_text("no_export Counter;\n" + counter.read_text())
    failure = subprocess.run(args, capture_output=True, timeout=30)
    if failure.returncode != 1 or failure.stdout or b"Unknown type 'Counter'" not in failure.stderr:
        raise AssertionError(failure)

def check_field_errors(frontend, output):
    cases = {
        "if value == 0 { @next = value; }":"Uninitialized field",
        "@next = @next;":"Read of an uninitialized field",
        "@other = value;":"Unknown field",
        "@next = value as i64;":"Expected i32",
    }
    with tempfile.TemporaryDirectory(dir=output) as directory:
        path = Path(directory) / "invalid.ptalk"
        constructor = "class Bad { @next : i32\n def init(value : i32) { "
        programs = [(constructor + body + " } }", message) for body, message in cases.items()]
        parent = "class Base { @width : i32\n def init(@width : i32) {} }"
        programs.append(("class Bad extends Base { def init() {} }\n" + parent, "Uninitialized field '@width'"))
        child = " class Child extends Base { @item : Base\n def init(@item : Base) { @width = 0; } }"
        programs.append((parent + child + " def incomplete(n : i32) -> Child { return Child{n}; }", "Uninitialized child field"))
        getter = "class A {} class B {} class Parent { abstract def item() -> A } "
        programs.append((getter + "class Child extends Parent { @item : B\n getter @item }", "Incompatible override of 'item'"))
        inherited = ("class Item {} class Base { def take(x : Item) {} ~> no_alias } "
                     "class Middle extends Base {} class Leaf extends Middle { @saved : Item?\n"
                     " def take(x : Item) { @saved = x; } }")
        programs.append((inherited, "Unproven storage for '@saved'"))
        item = "class Item { def borrowed() -> Item { return self; } ~> { ret == self } } "
        grouped = ("class Store { def keep(value : Item) {} ~> no_alias } "
                   "class Child extends Store { @saved : Item?\n regions { all_alias(@saved) } "
                   "def keep(value : Item) { @saved = value.borrowed(); } }")
        programs.append((item + grouped, "Unproven storage for '@saved'"))
        boxes = "class Item { def init() {} } class Box { @item : Item\n getter @item\n def init(@item : Item) {} } "
        copy = "class Copy { @box : Box @item : Item\n def init(@box : Box) { @item = @box.item(); }"
        programs.append((boxes + copy + " }", "@item == @box.item"))
        pair = "class Item {} class Pair { @a : Item @b : Item\n def init(x : Item, y : Item) { (@a, @b) = (x, y); }"
        programs.append((pair + " }", "Missing constructor region equality"))
        programs.append(("class Bad { @a : i32 @b : i32 def init() { (@a, @b) = (1, @a); } }", "Read of an uninitialized field"))
        pick = ("class Item {} class Picker { def pick[T](n : T, x : Item) -> Item { return x; } ~> { ret == x } "
                "def copy(n : i32, x : Item, y : Item) -> Item { return self.pick(n + 1, x); }")
        programs.append((pick + " ~> { ret == y } }", "Undeclared result relationship"))
        wrong = "def wrong(a : Item, b : Item) -> Box { return Box{b}; } ~> { ret.item == a }"
        programs.append((boxes + wrong, "Unproven result field"))
        fluent = "class Base { def init() {} def fluent() -> Self { return self; } "
        programs.append((fluent + "def wrong(other : Base) -> Self { return other.fluent(); } }", "Expected Self, got Base"))
        hierarchy = "class Base { def value() -> i32 { return 42; } } class Child extends Base {} "
        narrow = "def wrong(arg : Child?) -> i32 { v : Base? = nil; v = arg; return v.value(); }"
        programs.append((hierarchy + narrow, "Expected an object type"))
        mix = "class Mix[T, U] { def wrong(value : U) -> T { return value; } }"
        programs.append((mix, "Expected T, got U"))
        programs.append(("class Mix[T,U] { def wrong(value : T?) -> U? { return value; } }", "Expected U?, got T?"))
        programs.append(("class Duplicate[T, T] {}", "Duplicate class parameter"))
        args = (frontend, "test.invalid", path, "builtins", "lib.builtins", BUILTINS)
        for source, message in programs:
            path.write_text(source)
            result = subprocess.run(args, capture_output=True, text=True, timeout=30)
            if result.returncode != 1 or result.stdout or message not in result.stderr: raise AssertionError((source, result))
        pack = "def pack(a : Item) -> Box { local : Item = Item{}; return Box{a}; } ~> { ret.item == a }"
        reordered = "class Base[A,B] {} class Child[X,Y] extends Base[Y,X] {}"
        valid_programs = (boxes + pack, reordered, boxes + copy + " ~> { @item == @box.item } }", pick + " ~> { ret == x } }",
                          pair + " ~> { @a == x, @b == y } }")
        for valid in valid_programs:
            path.write_text(valid)
            subprocess.run(args, capture_output=True, check=True, timeout=30)
        entry = "import array; class Entry { @owner : Owner\n def init(@owner : Owner) {} }"
        owner = "class Owner { @name : String\n regions { all_alias(@name) }\n def init(@name : String) {}"
        body = "def entries() -> Array[Entry] { result = [] of Entry; entry = Entry{self}; result.append(entry); return result; }"
        system = CompilationTarget.host().source_variants[0]
        command = (frontend, "--emit-mlir", path, path.with_suffix(".mlir"), system, BUILTINS.parent)
        for contract, status in (("{ ret$elems holds self }", 0), ("no_alias", 1)):
            path.write_text(f"{entry}\n{owner}\n{body} ~> {contract} }}")
            result = subprocess.run(command, capture_output=True, text=True, timeout=30)
            if result.returncode != status: raise AssertionError(result.stderr)
            if status and "to hold 'self'" not in result.stderr: raise AssertionError(result.stderr)

def check_ascii(frontend, output, compile_path):
    probe = output / "predicates.exe"
    compile_path(CASES / "predicates.ptalk", probe, True, module_frontends=[(ASCII, frontend)])
    lines = subprocess.check_output((probe,), text=True, timeout=30).splitlines()
    if len(lines) != 258 or lines[-2:] != ["false", "true"]: raise AssertionError(f"Unexpected subclass results: {lines[-2:]}")
    results = list(map(int, lines[:-2]))
    expected = []
    for value in range(256):
        char = bytes([value])
        flags = (char.isspace(), char.isalpha(), char.isdigit(), char.isalnum(), char in b"0123456789abcdefABCDEF")
        expected.append(sum(flag << index for index, flag in enumerate(flags)))
    for byte, mask in enumerate(expected):
        if results[byte] != mask: raise AssertionError(f"Byte {byte}: expected predicate mask {mask}, got {results[byte]}")

def compiler_modules(target):
    return sorted(group.select(target) for group in ModuleSources.group(SOURCE.rglob("*.ptalk")))


def check_stage(host, output, tables, compile_path, build_dir="temp_build", extra=(), development=False, optimized=False):
    stage = output / "frontend-stage.exe"
    modules = compiler_modules(CompilationTarget.host())
    sources = dict.fromkeys([ASCII, *modules, *extra])
    replacements = [(source, host) for source in sources]
    references = {}
    with compiler_sources(tables):
        source = ENTRY
        if development:
            job = NativeStage(source, stage, build_dir, debug=True, timings=False)
            job.optimize_image = optimized
            references = job.build_against(host, replacements)
        else:
            job = CompilerImage(source, stage, build_dir, debug=True, timings=False)
            job.run(module_frontends=replacements, verify_frontend=True)
    for source in sources: check_table(build_dir, stage, source, reference=references.get(source))
    check_stage_behavior(host, stage, output, compile_path, build_dir)
    compiler_count = sum(path.is_relative_to(SOURCE) for path in sources)
    total = len(modules)
    print(f"Linked {compiler_count}/{total} compiler sources compiled by PaulTalk.", flush=True)
    return stage


def check_stage_behavior(bootstrap, stage, output, compile_path, build_dir):
    lib = BUILTINS.parent
    system = CompilationTarget.host().source_variants[0]
    subprocess.run((stage, "--emit-mlir", lib / "exhibits/build.ptalk", output / "build.mlir", system, lib), check=True)
    scheduler = [lib / "scheduler.ptalk", lib / "io/notifier.ptalk"]
    cases = (("nested_init", [], b"73"), ("array_records", [], b"root"), ("resume_scope", scheduler, b"1"))
    for name, support, expected in cases:
        source = CASES / f"{name}.ptalk"
        executable = output / f"{name}.exe"
        compile_path(source, executable, True, module_frontends=[(p, stage) for p in (source, *support)])
        if subprocess.check_output([executable], timeout=30).splitlines() != [expected]: raise AssertionError(source)
    check_ascii(stage, output, compile_path)
    check_widths(stage, output, compile_path)
    check_defaults(stage, output, compile_path, build_dir)
    cases = [("file_system.file_flags", FLAGS), ("time.native", TIME, "posix", "time.posix", TIME.with_name("posix.ptalk"))]
    cases.append(("lib.ascii", ASCII, "builtins", "lib.builtins", ASCII.with_name("builtins.ptalk")))
    for name in ("counter", "wide_counter"):
        cases.append((f"frontend.{name}", CASES / f"{name}.ptalk", "builtins", "lib.builtins", ASCII.with_name("builtins.ptalk")))
    cases.append(("frontend.advance", ADVANCE, "counter", "frontend.counter", COUNTER, "builtins", "lib.builtins", BUILTINS))
    with tempfile.TemporaryDirectory(dir=output) as directory:
        folder = Path(directory)
        modules = (arguments(source, bootstrap, folder)[1:] for source in (EMITTER, STATEMENT, EXPR))
        for args in chain(cases, modules):
            original = subprocess.check_output((bootstrap, *args), timeout=30)
            actual = subprocess.check_output((stage, *args), timeout=30)
            if actual != original: raise AssertionError(f"Frontend output differs for {args[0]}")
        check_declarations(stage, folder)
        check_order(stage, folder, compile_path)


def check_declarations(frontend, folder):
    source = folder / "declarations.ptalk"
    system = CompilationTarget.host().source_variants[0]
    command = (frontend, "--emit-mlir", source, folder / "out.mlir", system, BUILTINS.parent, SOURCE)
    imports = "import ir.statement; import ir.expression; "
    child = imports + "class Child extends Statement { def init() {} def emit(code : Expr) -> bool { return false; } }"
    wrong = imports + "class Bad extends Statement { def emit(code : Emitter) -> i32 { return 3; } }"
    result_type = "import ir.emitter; import types.value; class Bad { def get() -> Emitter { return ValueType{32}; } }"
    abstract = "class A { def init() {} abstract def need() -> i32 } class B extends A {}"
    cases = [
        (child, None),
        (child + " def make_child() -> Child { return Child{}; }", b"abstract class"),
        (wrong, b"Incompatible override"),
        (result_type, b"Expected Emitter, got ValueType"),
        ("class A {} class A {}", b"Duplicate class 'A'"),
        (abstract, None),
        (abstract + " def bad() -> B { return B{}; }", b"abstract class"),
    ]
    for code, diagnostic in cases:
        source.write_text(code)
        result = subprocess.run(command, capture_output=True, timeout=30)
        if diagnostic is None:
            result.check_returncode()
            continue
        if result.returncode != 1 or result.stdout or diagnostic not in result.stderr: raise AssertionError(result)

def check_order(frontend, folder, compile_path):
    module = folder / "statement.ptalk"
    code = """
        import ir.expression;
        class Evaluation extends Statement {
            @call : Expr
            def init(@call : Expr) {}
            def emit(code : Emitter) -> bool {
                @call.emit(code);
                return false;
            }
        }
        def visit(s : Statement, c : Emitter) -> bool { return s.evaluate(c); }
        class Statement {
            def evaluate(code : Emitter) -> bool { return self.emit(code); }
            abstract def emit(code : Emitter) -> bool
        }
    """
    module.write_text(code)
    caller = folder / "caller.ptalk"
    shutil.copyfile(CASES / "visit.ptalk", caller)
    exe = folder / "visit.exe"
    with compiler_sources():
        compile_path(caller, exe, True, module_frontends=compiler_inputs(caller, frontend, module))
    values = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
    if values != ["0", "false", "1"]: raise AssertionError(f"Child-first dispatch: {values}")

def check_writer(frontend, output, compile_path):
    exe = output / "writer.exe"
    start = subprocess.Popen
    producer = frontend.resolve()
    launches = 0
    def count_launch(args, *rest, **kwargs):
        nonlocal launches
        if isinstance(args, (list, tuple)) and Path(args[0]) == producer: launches += 1
        return start(args, *rest, **kwargs)
    with patch.object(subprocess, "Popen", count_launch):
        compile_path(CASES / "appended.ptalk", exe, True, module_frontends=[(CASES / "append.ptalk", frontend)])
    if launches != 1: raise AssertionError(f"Expected one writer frontend launch, got {launches}")
    values = subprocess.check_output((exe,), timeout=30).splitlines()
    if values != [b"abcd", b"override"]: raise AssertionError(f"Wrong operator dispatch: {values}")
    with tempfile.TemporaryDirectory(dir=output) as directory:
        invalid = Path(directory) / "invalid.ptalk"
        invalid.write_text("import text.output; def bad(out : TextWriter) { out << 1; }")
        args = arguments(invalid, frontend, invalid.parent)
        args[3:3] = ["--origin", "unused", invalid.with_name("absent.ptalk")]
        run = subprocess.run(args, capture_output=True, timeout=30)
        if run.returncode != 1 or run.stdout or b"No overload of '<<' accepts (i32)" not in run.stderr:
            raise AssertionError(run)

def check_literals(frontend, output, compile_path):
    exe = output / "markers.exe"
    compile_path(CASES / "marked.ptalk", exe, True, module_frontends=[(CASES / "markers.ptalk", frontend)])
    values = subprocess.check_output((exe,), timeout=30).splitlines()
    expected = [str(byte).encode() for byte in "%v\u03bb\u00e9\nA\0B\u03bb%\0-10".encode()]
    expected.extend((b"1", b"queued", b"2/2/3", b"5/3/6", b"0/0/1", b"3/3/4", b"7/6/8"))
    mixed = "\u00e9-1:\u03bb\0\0%!\x000"
    expected.append(b"71")
    expected.extend(str(byte).encode() for byte in mixed.encode())
    expected.extend((b"1", b"71", f"{len(mixed.encode())}/{len(mixed)}/{len(mixed.encode()) + 1}".encode()))
    expected.extend((b"a7", b"ab"))
    if values != expected: raise AssertionError(f"Wrong literal bytes or String lengths: {values}")

def check_strings(frontend, output, compile_path, build_dir="temp_build"):
    spelling = "!llvm.struct<(ptr, ptr, i64, i32, i32)>"
    returned = ["i8", "i64!", spelling + "!", spelling + "?", "()", "i32!", "i-2147483648i16i16!",
                "9", "Byte", spelling, "10", "byte_type"]
    stored = ["symbol", "name!|symbol", "same!", "same!|same!", "overridden"]
    cases = (("returned_strings", ("string_results", "string_calls", "named_width"), returned),
             ("stored_names", ("name_fields", "names"), stored))
    for caller, modules, expected in cases:
        for module in modules:
            source = CASES / f"{module}.ptalk"
            exe = output / f"{module}.exe"
            compile_path(CASES / f"{caller}.ptalk", exe, True, module_frontends=[(source, frontend)])
            values = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
            if values != expected: raise AssertionError(f"{caller} with PaulTalk {module}: {values}")
            if module == "names": check_table(build_dir, exe, source, "frontend.names.Names")
            if module == "named_width": check_table(build_dir, exe, source, "frontend.named_width.NamedWidth")

def check_widths(frontend, output, compile_path):
    exe = output / "widths.exe"
    caller = CASES / "widths.ptalk"
    with compiler_sources():
        sources = compiler_inputs(caller, frontend, CASES / "views.ptalk")
        compile_path(caller, exe, True, module_frontends=sources)
    result = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
    expected = ["32", "1", "i32_typ", "custom_typ", "example_type", "i64_typ!", "i8_typ", "u8!", "u8_typ"]
    for index, value in enumerate((0, 42, -17, -2147483648)):
        expected.extend((f"write:%v{index} = arith.constant {value} : i32", "", str(index)))
    expected.extend(("Shared!", "shared_type", "true", "false", "false", "union_typ_shared_type_other_type_Nil"))
    if result != expected: raise AssertionError(f"Wrong emitted constants: {result}")

def check_defaults(frontend, output, compile_path, build_dir):
    nodes = CASES / "nodes.ptalk"
    calls = CASES / "result_calls.ptalk"
    expected = ["32", "1", "32", "1", "32", "7", "32", "1", "2", "x", ".x", "23", "5", "19"]
    caller = CASES / "defaults.ptalk"
    with compiler_sources():
        library = compiler_inputs(caller, frontend)
        for mode, replacements in (("reference", library), ("stage", [*library, (nodes, frontend), (calls, frontend)])):
            exe = output / f"defaults-{mode}.exe"
            compile_path(caller, exe, True, module_frontends=replacements)
            values = subprocess.check_output((exe,), text=True, timeout=30).splitlines()
            if values != expected: raise AssertionError(f"{mode}: {values}")
    for name in ("PlainExpr", "BitExpr"): check_table(build_dir, exe, nodes, f"frontend.nodes.{name}")
    with tempfile.TemporaryDirectory(dir=output) as directory:
        source = Path(directory) / "wrong.ptalk"
        source.write_text("import result_calls; class Other {} def wrong(x : i32) -> Other { return forward_width(x); }")
        system = CompilationTarget.host().source_variants[0]
        args = [frontend, "--emit-mlir", source, Path(directory) / "out.mlir", system, BUILTINS.parent, CASES, SOURCE]
        result = subprocess.run(args, capture_output=True, timeout=30)
        if result.returncode != 1 or result.stdout or b"Expected Other, got ValueType" not in result.stderr:
            raise AssertionError(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fresh", action="store_true", help="Force the development frontend to relink")
    parser.add_argument("--prepare", metavar="MODULE", help="Prime a module's native routine cache before editing")
    parser.add_argument("--checked-edit", type=Path, metavar="SOURCE", help="Check a body edit and rebuild only that module")
    parser.add_argument("--plan", nargs="?", const=True, metavar="MODULE", help="Show pending builds or the impact of an interface edit")
    parser.add_argument("--stage", action="store_true", help="Build the frontend with PaulTalk and check self-reproduction")
    parser.add_argument("--optimized-stage", action="store_true", help="Build and verify an optimized frontend executable")
    parser.add_argument("--stage-module", type=Path, action="append", default=[], help="Include this module in the native stage")
    parser.add_argument("--results", action="store_true", help="Check calls that return objects without building the cumulative stage")
    parser.add_argument("--writer", action="store_true", help="Check an imported writer operator and its override")
    parser.add_argument("--literals", action="store_true", help="Check UTF-8 string literals passed to a writer")
    parser.add_argument("--strings", action="store_true", help="Check String results and fields across both frontend boundaries")
    parser.add_argument("--fields", action="store_true", help="Check construction, field access and inherited dispatch")
    parser.add_argument("--diagnostic", action="store_true", help="Catch an error raised by the PaulTalk frontend's generated code")
    parser.add_argument("--dispatch", action="store_true", help="Check virtual calls on imported object parameters")
    args = parser.parse_args()
    staged = args.stage or args.optimized_stage or bool(args.stage_module)
    tool = frontend(args.fresh, args.prepare, args.plan, args.checked_edit)
    if args.plan: raise SystemExit(0)
    if args.strings:
        check_strings(tool, OUT, compile_path)
        print("Returned and stored String ownership and ABI checks passed.")
    if args.literals:
        check_literals(tool, OUT, compile_path)
        if not staged: check_widths(tool, OUT, compile_path)
        print("Literal bytes, interpolation and integer emission passed.")
    if args.writer:
        check_writer(tool, OUT, compile_path)
        print("Imported writer operator and overridden operator passed.")
    if staged:
        extra = [p.resolve() for p in args.stage_module]
        tool = check_stage(tool, OUT, OUT, compile_path, extra=extra, development=True, optimized=args.optimized_stage)
        print("Bootstrap layouts, integer emission, native dispatch and stage comparisons passed.")
    if args.results and not staged:
        check_defaults(tool, OUT, compile_path, "temp_build")
        print("Native returned-object calls, writer dispatch and both child layouts match.")
    if args.fields:
        check_fields(tool, OUT, compile_path)
        print("Counter and mixed-width class layouts and native executions match.")
    if args.dispatch:
        check_dispatch(tool, OUT, compile_path)
        print("PaulTalk-produced advance dispatched correctly through the PaulTalk-produced Counter vtable.")
    if args.diagnostic:
        check_diagnostic(tool, OUT, compile_path)
        print("Native caller received the source, range and message and continued after its handler installation.")
    checks = (args.fields, staged, args.dispatch, args.results, args.writer, args.literals, args.strings, args.diagnostic)
    if not any(checks) and not args.prepare and not args.checked_edit:
        compare(tool, OUT / "comparison", compile_path)
        print("Both frontends returned and passed the expected 64-bit values.")
