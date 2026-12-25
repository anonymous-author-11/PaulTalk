import time

start_time = time.time()

from parser import module_declaration, parse, source_directories
from AST import silent, AST, AbstractMethodDef, ClassDef, FunctionDef
from program_repository import ProgramRepository
from qualified_names import SYMBOL_NAMING_VERSION, logical_module_path, main_symbol_name, qualified_file_stem
from frontend_inputs import import_catalog
from compilation_target import CompilationTarget
from variants import ModuleSources
from lto_cache import LtoCache, VERSION as LTO_CACHE_VERSION
from llvm_opt import HOT_CALLSITE, cgscc_section, infer_attributes, optimize, pass_list, without_attributor
from llvm_module import llvm
from cache_files import publish, read_cache, store_bitcode, write_cache
from filelock import FileLock
from xdsl.dialects.builtin import ArrayAttr, FunctionType, ModuleOp, StringAttr
from utils import builtin_types
from xdsl.printer import Printer
from io import StringIO
from lower import do_lowering
from native_mlir import NativeModule, development_module
from dataclasses import dataclass
import sys
import argparse
import subprocess
import random
import functools
import os
import tempfile
from pathlib import Path
import re
import graph_utils as nx
import hashlib
import shlex
import json
from threading import Lock

# When compiled with Nuitka, DIST_FOLDER will point to the ptalk.dist folder
DIST_FOLDER = Path(__file__).parent.resolve()
DATA_FILES_PATH = DIST_FOLDER / "data_files"

DEBUGIR_PATH = DIST_FOLDER / "executables/debugir.exe"
LLVM_AR_PATH = DIST_FOLDER / "executables/llvm-ar.exe"
LLVM_EXTRACT_PATH = DIST_FOLDER / "executables/llvm-extract.exe"
LLVM_LINK_PATH = DIST_FOLDER / "executables/llvm-link.exe"
OPT_PATH = DIST_FOLDER / "executables/opt.exe"
LLC_PATH = DIST_FOLDER / "executables/llc.exe"
LLD_PATH = DIST_FOLDER / "executables/lld.exe"
CLANG_PATH = DIST_FOLDER / "executables/clang.exe"

STDLIB_PATH = DIST_FOLDER / "lib"

LAYOUT_PATH = DATA_FILES_PATH / "datalayout.ll"
UTILS_PATH = DATA_FILES_PATH / "utils.ll"
WRAPPERS_PATH = DATA_FILES_PATH / "wrappers.ll"
CORO_RUNTIME_PATH = DATA_FILES_PATH / "coro_runtime.ll"
BORROW_RUNTIME_PATH = DATA_FILES_PATH / "borrow_runtime.ll"
REGION_FRAMES_PATH = DATA_FILES_PATH / "region_frames.ll"
TYPE_CACHE_PATH = DATA_FILES_PATH / "type_cache.ll"
CODEGEN_VERSION = b"virtual-result-entries-v2"
MAIN_CODEGEN_VERSION = b"resource-root-three-links-v2"
TARGET_BITCODE_VERSION = b"target-bitcode-v1"
BUMP_ALLOCATOR_PATH = DATA_FILES_PATH / "bump_allocator.ll"
GC_ALLOCATOR_PATH = DATA_FILES_PATH / "gc_allocator.ll"
NO_REGION_RUNTIME_PATH = DATA_FILES_PATH / "no_region_runtime.ll"
REGION_RUNTIME_PATH = DATA_FILES_PATH / "region_runtime.ll"
COMPACTION_PATH = DATA_FILES_PATH / "compaction.ll"
COMPILER_LOCK = Lock()

@functools.cache
def target_layout(triple):
    clang = (CLANG_PATH, f"--target={triple}", "-S", "-emit-llvm", "-x", "c", "-", "-o", "-")
    ir = run_checked(clang, input_text="")
    match = re.search(r'^target datalayout = "([^"]+)"$', ir, re.MULTILINE)
    if not match: raise ValueError(f"Clang did not report a data layout for target {triple}.")
    parts = match.group(1).split("-")
    pointer = next((p for p in parts if p.startswith(("p:", "p0:"))), None)
    if pointer and pointer.split(":")[1] != "64": raise ValueError(f"32-bit target {triple} is not supported.")
    custom = ("p270:32:32", "p271:32:32", "p272:64:64", "p273:32:32", "i160:64", "i192:64")
    prefixes = tuple(f"{entry.split(':')[0]}:" for entry in custom)
    return "-".join([p for p in parts if not p.startswith(prefixes)] + list(custom))

def module_codegen_stamp(path: Path) -> bytes:
    # Only builtins defines the primitive vtables; its callers reference them by symbol.
    return b"union-matcher-v1" if path.name == "builtins.ptalk" else b""

def compiler_driver_main(*args, module_frontends=(), verify_frontend=False, **kwargs):
    CompilationJob(*args, **kwargs).run(module_frontends=module_frontends, verify_frontend=verify_frontend)

@dataclass(frozen=True)
class BuildFiles:
    output: str | Path | None
    intermediates: Path | None = None
    runtime: Path = DATA_FILES_PATH
    libraries: tuple[str, ...] = ()


class CompilationJob:
    ast: AST
    debug_passes = "always-inline"
    verify_frontend = False
    input: "SourceFile"
    output_path: Path
    build: "BuildDirectory"
    dependencies: "Dependencies"
    settings: "OptimizationSettings"
    time_printer: "OptionalPrinter"
    status_printer: "OptionalPrinter"
    metrics: "Metrics"
    repository: ProgramRepository

    @property
    def obj_path(self):
        if self.target.is_object_output(self.output_path): return self.output_path
        return self.build.dir / f"{self.output_path.stem}{self.target.object_suffix}"
    
    def __init__(self, path, output=None, build_dir=Path(), debug=False, timings=True, show_deps=False, backend="region", target=None):
        self.metrics = Metrics()
        self.record_time("after_imports")
    
        source = path if isinstance(path, SourceFile) else None
        input_path = source.path if source else Path(path)
        if not input_path.exists(): raise Exception(f"Input path {input_path} does not exist.")
        if not input_path.is_file(): raise Exception(f"Input path {input_path} should point to a .ptalk file.")
        if input_path.suffix != ".ptalk": raise Exception(f"Input path {input_path} should point to a .ptalk file.")

        self.files = output if isinstance(output, BuildFiles) else BuildFiles(output)
        output = self.files.output
        self.build = source.build if source else BuildDirectory(build_dir, debug, output or input_path, self.files.intermediates)
        self.repository = ProgramRepository(parse, module_declaration)
        self.dependencies = Dependencies(self.build, show_deps, self.repository.module_id)
        self.input = source or self.dependencies.source(input_path.resolve())
        self.time_printer = OptionalPrinter(timings)
        self.status_printer = OptionalPrinter(not silent[0])
        self.settings = OptimizationSettings(debug)
        self.private_targets = {}
        if backend not in ("region", "bump", "gc"): raise ValueError(f"Unknown allocation backend: {backend}")
        self.backend = backend
        self.target = CompilationTarget.from_triple(target) if target else CompilationTarget.host()
        self.output_path = None
        if not output: return
        self.output_path = Path(output)
        if not "." in self.output_path.name: raise Exception("Please provide an file extension in the output name.")

    def run(self, fresh=False, module_frontends=(), *, verify_frontend=False):
        self.verify_frontend = verify_frontend
        self.dependencies.fresh = fresh
        lock = self.output_path.with_suffix(".compile.lock") if self.output_path else self.build.dir / "compile.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        # Parser/type state is process-global; independent CLI processes still run concurrently.
        with COMPILER_LOCK, FileLock(lock): self.compile(module_frontends)

    def check(self):
        add_source_directories(self.input.path)
        ast = self.run_parse()
        self.run_typeflow(ast)
        return ast

    def compile(self, module_frontends=()):
        self.status_printer.print(f"Compiling {self.input.path.name}")
        ast = self.check()
        self.lower_all(ast, module_frontends)
        self.llvm_link()

        # not creating an output file
        if not self.output_path:
            return self.finish()

        #optimized_dbg_ir = self.run_opt(linked_dbg_ir)
        optimized_dbg_ir = self.run_lto()
        self.write_side_ir(self.build.out_optimized, optimized_dbg_ir)
        #self.record_all_passes()
        self.run_llc(optimized_dbg_ir)

        # Only creating an object file
        if not self.target.is_object_output(self.output_path):
            self.run_lld()
        self.finish()

    def write_side_ir(self, path: Path, text: str):
        with open(path, "w", encoding="utf-8") as outfile:
            outfile.write(text)

    def run_debugir(self, linked_ir: str) -> str:
        with tempfile.TemporaryDirectory(dir=self.build.dir) as temp_dir:
            linked_path = Path(temp_dir) / "linked.ll"
            linked_dbg_path = Path(temp_dir) / "linked.dbg.ll"
            with open(linked_path, "w", encoding="utf-8") as outfile:
                outfile.write(linked_ir)

            run_checked((DEBUGIR_PATH, linked_path))

            with open(linked_dbg_path, "r", encoding="utf-8") as infile:
                return infile.read()

    def finish(self):
        self.record_time("end_time")
        total_time = self.time_between("start_time", "end_time")
        self.time_printer.print(f'Total time to compile: {total_time} seconds')
        self.time_printer.print(self.metrics.lines_per_second(total_time))
        self.status_printer.print(f"Finished compiling {self.input.path.name}")

    def record_time(self, name):
        self.metrics.timings[name] = time.time()

    def time_between(self, a, b):
        return self.metrics.timings[b] - self.metrics.timings[a]

    def run_parse(self):
        program = parse(self.input.path)
        ast = AST(program, self.repository)
        if self.output_path and self.output_path.suffix == ".exe":
            ast.global_scope.comp_unit.main = self.input.path
        self.record_time("after_parse")
        return ast

    def run_typeflow(self, ast):
        ast.typeflow()
        self.dependencies.graph = ast.global_scope.comp_unit.dependency_graph
        self.dependencies.main = ast.global_scope.comp_unit.main
        self.dependencies.input_path = self.input.path
        self.repository.validate_module_ids([self.input.path, *self.dependencies.selected_list(self.target)])
        self.dependencies.print()
        self.record_time("after_typeflow")

    def run_codegen(self, ast):
        module = ast.codegen()
        self.record_time("after_codegen")
        return module

    def lower_all(self, own_ast, module_frontends=()):
        replacements = ()
        if module_frontends:
            replacements = self.compile_replacements(module_frontends)
        checked = self.required_modules(own_ast, replacements)
        sorted_dependencies = [p for p in self.dependencies.list if p in checked]

        self.metrics.source_lines += line_count(self.input.path)
        for path in sorted_dependencies: self.metrics.source_lines += line_count(path)

        if len(sorted_dependencies) > 0:
            labels = self.dependencies.shortest_unique_labels(sorted_dependencies)
            dependencies_string = ", ".join(labels)
            self.status_printer.print(f"Recompiling dependencies: {dependencies_string}")

        jobs = [checked[path] for path in sorted_dependencies]
        asts = [job.ast for job in jobs]
        self.record_time("parse_dependencies")
        
        if self.input.path not in replacements and self.dependencies.needs_build(self.input):
            asts.append(own_ast)
            jobs.append(self)

        modules = self.codegen_dependencies(jobs, asts)

        self.record_time("codegen_done")
        
        # We deferred printing these timings so they weren't broken up by any miscellaneous printing during codegen
        self.time_printer.print(f'Time to import: {self.time_between("start_time","after_imports")} seconds')
        self.time_printer.print(f'Time to parse: {self.time_between("after_imports", "after_parse")} seconds')
        self.time_printer.print(f'Time to type check: {self.time_between("after_parse", "after_typeflow")} seconds')
        
        # All bitcodes are already perfect; return early
        if len(modules) == 0: return

        # Only relevant if there were more than 0 modules
        self.time_printer.print(f'Time to codegen: {self.time_between("parse_dependencies", "codegen_done")} seconds')
        
        llvm_string = self.lower_modules(modules)
        self.make_bitcodes(jobs, llvm_string)

    def compile_replacements(self, module_frontends):
        selected = [*self.dependencies.selected_list(self.target), self.input.path]
        frontends = {}
        for source, exe in module_frontends:
            path = Path(source).resolve()
            if path not in selected: raise ValueError(f"Module frontend source is outside the selected program: {path}")
            if path in frontends: raise ValueError(f"Multiple module frontends specified for {path}")
            frontends[path] = Path(exe).resolve()
        environment = functools.cache(functools.partial(frontend_environment, self.build.root))
        groups = {}
        for path in selected:
            if path in frontends: groups.setdefault(frontends[path], []).append(path)
        for exe, paths in groups.items(): self.compile_group(paths, exe, environment)
        return frontends.keys()

    def compile_group(self, paths, frontend, environment):
        for path in paths: self.compile_external(path, frontend, environment)

    def compile_external(self, path: Path, frontend: Path, environment):
        with tempfile.TemporaryDirectory(dir=self.build.dir) as folder:
            args = self.frontend_arguments(path, frontend, Path(folder), entry=path == self.input.path)
            env = environment(frontend) if len(args) > 3 else None
            mlir = subprocess.check_output(args, env=env)
        self.accept_external(path, mlir)

    def accept_external(self, path, mlir):
        source = self.input if path == self.input.path else self.dependencies.source(path)
        interface = self.expected_interface(path) if self.verify_frontend else {}
        source.pending_bc.parent.mkdir(parents=True, exist_ok=True)
        lower = self.external_object if self.settings.debug_mode else self.optimized_external
        try: lower(source, mlir, interface=interface)
        except ValueError as error: raise ValueError(f"Invalid frontend output for {path}: {error}") from error
        # The alternate producer has no entry in the Python frontend's shared source cache.
        source.artifact = source.pending_bc

    def optimized_external(self, source, mlir, *, interface):
        with NativeModule() as module: ir = module.external(mlir, **interface)
        process = self.pre_link_opt(source, ir)
        if process.wait(): raise subprocess.CalledProcessError(process.returncode, process.args)

    def expected_interface(self, path):
        program, scope = self.repository.import_programs[path]
        classes = program.namespace.statements_of(ClassDef)
        signatures = self.external_signatures(scope, classes, program.namespace.statements_of(FunctionDef))
        tables = self.external_tables(scope, classes)
        entry = main_symbol_name(self.repository.module_id(path)) if path == self.input.path else None
        return dict(functions=signatures, tables=tables, entry=entry, slots=tables)

    def frontend_arguments(self, path, frontend, folder, *, entry=False):
        owner = self.repository.module_id(path)
        program, _ = self.repository.import_programs[path]
        arguments = [frontend, str(owner), path]
        if entry: arguments.append("--main")
        direct = set()
        bindings = ((imp, module) for imp in program.namespace.imports() for module in self.repository.module_targets(imp.target))
        for imp, module in bindings:
            dependency = module.sources.select(self.target)
            direct.add(dependency)
            arguments.extend((".".join(imp.qualified_name.parts), str(self.repository.module_id(dependency)), dependency))
        inputs = import_catalog(self.repository, path, self.target, direct, STDLIB_PATH / "builtins.ptalk")
        if not inputs: return arguments
        catalog = folder / "origins"
        catalog.write_bytes("\0".join(map(str, inputs)).encode("utf-8"))
        return [*arguments, "--inputs", catalog]

    def external_signatures(self, scope, classes, functions):
        methods = (method for cls in classes for method in cls.method_definitions)
        expected = {m.qualified_name():m.native_signature() for m in methods if not isinstance(m, AbstractMethodDef)}
        for fn in functions:
            params = [param.type(scope.type_env).base_typ() for param in fn.params]
            result = fn.return_type()
            results = [scope.simplify(result).base_typ()] if result else []
            expected[fn.symbol_name()] = FunctionType.from_lists(params, results)
        return expected

    def external_tables(self, scope, classes):
        # The PaulTalk frontend shares single-method selectors by implementation slot.
        tables = {cls.cls.symbol_name():cls.vtable_symbols(cls.cls.self_scope(scope), shared_selectors=True) for cls in classes}
        if classes and classes[0].info.filepath.name == "builtins.ptalk":
            tables.update({name: ArrayAttr([]) for name in builtin_types.keys() - tables.keys()})
        return tables

    def required_modules(self, main, replacements):
        deps = self.dependencies
        available = {logical_module_path(path):path for path in deps.selected_list(self.target)}
        pending = list(main.global_scope.comp_unit.required)
        prelude = self.repository.implicit_core(main.root)
        if prelude: pending.extend(map(logical_module_path, self.repository.core_closure(prelude)))
        pending.extend(map(logical_module_path, replacements))
        checked = {}
        deps.active = set()
        while pending:
            path = available.get(pending.pop())
            if not path or path in deps.active: continue
            deps.active.add(path)
            source = deps.source(path)
            if path not in replacements and deps.needs_build(source): checked[path] = self.check_dependency(source)
            required = source.required
            if required is None: required = map(logical_module_path, deps.graph.successors(path))
            pending.extend(required)
        return checked

    @staticmethod
    def check_dependency(source):
        job = CompilationJob(source, timings=False)
        job.ast = job.run_parse()
        job.ast.typeflow()
        source.required = job.ast.global_scope.comp_unit.required
        return job

    def codegen_dependencies(self, jobs, asts):
        modules = [job.run_codegen(ast) for (job, ast) in zip(jobs, asts)]
        self.record_time("codegen_dependencies")
        return modules

    def lower_modules(self, modules):
        self.record_time("before_firstpass")
        combined_module = ModuleOp([*modules], {"sym_name":StringAttr("ir")})
        stream = StringIO()
        Printer(stream).print(combined_module)
        source = stream.getvalue()
        self.metrics.hi_ir_lines = source.count("\n")
        self.write_side_ir(self.build.in_mlir, source)

        lowered = do_lowering(combined_module)
        stream = StringIO()
        Printer(stream).print(lowered)
        source = stream.getvalue()
        self.write_side_ir(self.build.out_mlir, source)
        self.record_time("after_firstpass")
        elapsed = self.time_between("before_firstpass", "after_firstpass")
        self.time_printer.print(f"Time to do python lowering: {elapsed} seconds")

        with NativeModule() as module:
            module.load(source)
            self.write_side_ir(self.build.out_mlir, module.lower(dump=True))
            self.record_time("after_pdl")
            elapsed = self.time_between("after_firstpass", "after_pdl")
            self.time_printer.print(f"Time to do native lowering: {elapsed} seconds")
            module.optimize()
            self.record_time("after_translate")
            elapsed = self.time_between("after_pdl", "after_translate")
            self.time_printer.print(f"Time to optimize MLIR: {elapsed} seconds")
            module.convert()
            self.metrics.llvm_ir_lines = module.text().count("\n")
            self.record_time("after_mlir_opt_lower")
            elapsed = self.time_between("after_translate", "after_mlir_opt_lower")
            self.time_printer.print(f"Time to lower to LLVM dialect: {elapsed} seconds")
            result = module.translate()
            self.record_time("after_mlir_translate")
            elapsed = self.time_between("after_mlir_opt_lower", "after_mlir_translate")
            self.time_printer.print(f"Time to translate LLVM IR: {elapsed} seconds")
            return result

    def make_bitcodes(self, jobs, llvm_string):

        os.makedirs(self.build.bitcodes_folder, exist_ok=True)
        os.makedirs(self.build.hashes_folder, exist_ok=True)
        (self.build.dir / "bitcodes").mkdir(exist_ok=True)

        # Split the big llvm IR string into individual bitcode files and save them
        # This can be done fully concurrently
        self.write_side_ir(self.build.dir / "simple_lower.ll", llvm_string)
        sections = llvm_string.split("// -----")
        processes = [self.pre_link_opt(job.input, section) for (job, section) in zip(jobs, sections)]
        failed = [process for process in processes if process.wait() != 0]
        if failed: raise subprocess.CalledProcessError(failed[0].returncode, failed[0].args)
        for job in jobs: job.input.publish()

        self.record_time("lower_to_llvm")
        self.time_printer.print(f'Time to generate bitcodes: {self.time_between("after_mlir_translate", "lower_to_llvm")} seconds')

    def external_object(self, source, mlir, output=None, *, interface=None):
        api = llvm()
        generic = source.pending_bc
        generic.parent.mkdir(parents=True, exist_ok=True)
        target = self.build.dir / "target_bitcodes" / generic.name
        target.parent.mkdir(parents=True, exist_ok=True)
        with development_module(mlir, interface or {}) as program:
            layout = LAYOUT_PATH.read_bytes()
            frames = api.frames(layout + b"\n" + CORO_RUNTIME_PATH.read_bytes(), OPT_PATH, LLVM_EXTRACT_PATH)
            api.prepare(program, WRAPPERS_PATH.read_bytes(), layout, frames)
            api.save(program, generic)
            api.triple(program, self.target.triple.encode())
            api.layout(program, self.target_layout.encode())
            if self.target.object_suffix == ".obj": api.coff_groups(program)
            api.save(program, target)
            if output: self.emit_external_object(api, program, target, output)
        self.private_targets[generic] = target

    def emit_external_object(self, api, program, target, output):
        # Fast register allocation leaves large spill frames in recursive development code.
        flags = (*self.settings.llc_options, "--optimize-regalloc", *self.target.llc_options)
        if self.target == CompilationTarget.host():
            api.object(program, output, self.target.triple.encode(), flags)
            return
        subprocess.run([LLC_PATH, "-filetype=obj", *flags, "-mtriple="+self.target.triple, target, "-o", output], check=True)

    def pre_link_opt(self, source, section):

        # since mlir-opt ran mem2reg and sroa, we run reg2mem before doing opt
        # this has shown to improve the optimization potential for unclear reasons
        reg2mem = f"{OPT_PATH} --passes=\"reg2mem\""

        # Don't inline anything here as it may be compiled in debug mode later
        # Since we are not inlining, I don't mind using --attributor-enable=all here
        # The LTO pre-link pipeline is generally a good fit for this stage
        passes = "--passes=\"lto-pre-link<O3>,vector-combine\""
        link_layout = f"{LLVM_LINK_PATH} - {WRAPPERS_PATH} {LAYOUT_PATH}"
        # AArch64 Attributor can mistake function alignment for an external pointer return's alignment.
        attributes = self.settings.attributor("all").replace("--attributor-annotate-decl-cs", "--attributor-annotate-decl-cs=false")
        opt = f"{OPT_PATH} {passes} {self.settings.vec} {attributes} --inline-threshold=-10000"
        hoist_allocas = f"{OPT_PATH} --bugpoint-enable-legacy-pm --alloca-hoisting"
        inject_lto_metadata = f'{OPT_PATH} --thinlto-bc --unified-lto -o "{source.pending_bc}"'

        #subprocess.run(f"{reg2mem} | {opt}", text=True, shell=True, input=section)
        #link_layout = f"{LLVM_LINK_PATH} {job.input.bc_file} {LAYOUT_PATH} -o {job.input.bc_file}"
        #subprocess.run(link_layout, shell=True)

        # Open a process, write input, and return the process *without* waiting for it to complete
        command = f"{reg2mem} | {link_layout} | {opt} | {hoist_allocas} | {inject_lto_metadata}"
        process = subprocess.Popen(command, text=True, shell=True, stdin=subprocess.PIPE)
        process.stdin.write(section)
        process.stdin.close()
        return process

    # link runtime support and layout into the main module
    def runtime_paths(self):
        region_runtime_path = REGION_RUNTIME_PATH if self.backend == "region" else NO_REGION_RUNTIME_PATH
        borrow_runtime = [BORROW_RUNTIME_PATH, COMPACTION_PATH] if self.backend == "region" else []
        allocator_path = GC_ALLOCATOR_PATH if self.backend == "gc" else BUMP_ALLOCATOR_PATH
        paths = [UTILS_PATH, CORO_RUNTIME_PATH, allocator_path, region_runtime_path, *borrow_runtime,
                 REGION_FRAMES_PATH, TYPE_CACHE_PATH, *self.target.utility_paths(DATA_FILES_PATH), LAYOUT_PATH]
        if self.files.runtime == DATA_FILES_PATH: return paths
        return [self.files.runtime / path.name for path in paths]

    def llvm_link(self) -> str:
        self.record_time("before_llvm_link")
        link_utils = (LLVM_LINK_PATH, "-", *self.runtime_paths(), self.input.bc_file, "-S")
        runtime_target = f"@coroutine_home = hidden constant i64 {self.target.call_home}\n"
        utils_ir = run_checked(link_utils, input_text=runtime_target)

        # use the correct main function
        main_symbol = main_symbol_name(self.repository.module_id(self.input.path))
        utils_ir = utils_ir.replace(main_symbol, "main")
        utils_ir = clean_lto_metadata(utils_ir)
        utils_ir = remove_invariant_on_globals(utils_ir)
        self.write_side_ir(self.build.out_utils, utils_ir)

        linked_ir = utils_ir

        # Add debug metadata to the IR, before any inlining
        linked_dbg_ir = self.run_debugir(linked_ir)
        self.write_side_ir(self.build.out_linked, linked_ir)
        self.write_side_ir(self.build.out_linked_dbg, linked_dbg_ir)

        out_thin_path = self.build.dir / "out_thin.bc"
        subprocess.run((OPT_PATH, self.build.out_linked, "--thinlto-bc", "--unified-lto", "-o", out_thin_path))

        self.record_time("after_llvm_link")
        self.time_printer.print(f'Time to llvm-link: {self.time_between("before_llvm_link", "after_llvm_link")} seconds')
        return linked_dbg_ir

    @functools.cached_property
    def target_module_header(self):
        return f'target datalayout = "{self.target_layout}"\ntarget triple = "{self.target.triple}"\n'

    @property
    def target_layout(self):
        return target_layout(self.target.triple)

    def target_bitcode(self, source: Path, destination: Path, *, infer=False):
        os.makedirs(destination.parent, exist_ok=True)
        linked = run_checked((LLVM_LINK_PATH, "-S", "-", source), input_text=self.target_module_header)
        linked = clean_lto_metadata(linked)
        if infer:
            # The entry now includes the runtime. Library bitcodes already underwent attribute inference.
            command = (OPT_PATH, "-", "--passes=attributor", *self.settings.lto_final_options, "-S", "-o", "-")
            linked = infer_attributes(command, linked, run_checked)
        run_checked((OPT_PATH, "-", "--thinlto-bc", "--unified-lto", "-o", destination), input_text=linked)
        return destination

    @functools.cached_property
    def target_cache_key(self):
        key = hashlib.sha256(TARGET_BITCODE_VERSION)
        key.update(self.target_module_header.encode("utf-8"))
        for tool in (LLVM_LINK_PATH, OPT_PATH):
            with tool.open("rb") as stream: key.update(hashlib.file_digest(stream, "sha256").digest())
        return key.digest()

    def cached_target_bitcode(self, source: Path):
        if source in self.private_targets: return self.private_targets[source]
        key = hashlib.sha256(self.target_cache_key + source.read_bytes()).hexdigest()
        # The target key already includes the source bytes. Appending a second
        # digest as the filename can exceed Windows path limits on publication.
        destination = self.build.root / "target_bitcodes" / "cache" / f"{key}.bc"
        if destination.is_file(): return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        # Publish only completed conversions; keep the target-agnostic source untouched.
        with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
            temporary = Path(directory) / "module.bc"
            self.target_bitcode(source, temporary)
            publish(temporary, destination)
        return destination

    def run_opt(self, linked_dbg_ir: str) -> str:

        optimized_dbg_ir = run_checked(self.settings.opt_pipeline, input_text=linked_dbg_ir, shell=True)

        # the hot-cold split generates internal defs which interact poorly with llvm-extract
        optimized_dbg_ir = optimized_dbg_ir.replace("internal ", "")
        optimized_dbg_ir = remove_invariant_on_globals(optimized_dbg_ir)
        self.write_side_ir(self.build.out_optimized_dbg, optimized_dbg_ir)

        if self.settings.debug_mode:
            self.record_time("after_opt")
            self.time_printer.print(f'Time to optimize: {self.time_between("after_llvm_link", "after_opt")} seconds')
            return optimized_dbg_ir

        optimized_ir = run_checked((OPT_PATH, "-S", "-", "--strip-debug"), input_text=optimized_dbg_ir)
        self.write_side_ir(self.build.out_optimized, optimized_ir)

        # Remove a hell of a lot of binary size
        if self.output_path and self.output_path.suffix == ".exe":
            optimized_ir = remove_fluff(optimized_ir, self.build.out_optimized)
            self.write_side_ir(self.build.out_optimized, optimized_ir)

        self.record_time("after_opt")
        self.time_printer.print(f'Time to optimize: {self.time_between("after_llvm_link", "after_opt")} seconds')
        return optimized_ir

    def run_lto(self):

        out_thin_path = self.build.dir / "out_thin.bc"
        target_dir = self.build.dir / "target_bitcodes"
        prune = self.output_path and self.output_path.suffix == ".exe"
        target_main = self.target_bitcode(out_thin_path, target_dir / "main.bc", infer=prune and not self.settings.debug_mode)
        source_bitcodes = [self.dependencies.source(path).bc_file for path in self.dependencies.selected_list(self.target)]
        thin_paths = [self.cached_target_bitcode(path) for path in source_bitcodes]

        out2_path = self.build.dir / "out2.lib"
        if out2_path.exists(): os.remove(out2_path)
        members = self.build.dir / "archive.rsp"
        members.write_text("\n".join(subprocess.list2cmdline([path.as_posix()]) for path in thin_paths), encoding="utf-8")
        run_checked((LLVM_AR_PATH, "cr", out2_path, f"@{members}"))

        if self.settings.debug_mode:
            linked_ir = run_checked((LLVM_LINK_PATH, target_main, out2_path, "--only-needed", "-S"))
            linked_ir = remove_invariant_on_globals(linked_ir)
            self.write_side_ir(self.build.dir / "after_lto.ll", linked_ir)
            if self.output_path and self.output_path.suffix == ".exe": linked_ir = remove_fluff(linked_ir, self.build.dir / "after_lto.ll")
            linked_ir = run_checked((OPT_PATH, "-S", "-", f"--passes={self.debug_passes}"), input_text=linked_ir)
            linked_ir = run_checked((OPT_PATH, "-S", "-", "--bugpoint-enable-legacy-pm", "--alloca-hoisting"), input_text=linked_ir)
            self.write_side_ir(self.build.out_optimized, linked_ir)
            self.record_time("after_lto")
            self.time_printer.print(f'Time to lto: {self.time_between("after_llvm_link", "after_lto")} seconds')
            return linked_ir
        
        cache = self.lto_cache(out2_path) if prune else None
        source = cache.input(target_main, out2_path) if cache else None
        ir = self.lto_stages(target_main, out2_path, cache, source)
        if cache: cache.trace(ir)
        if source is not None: ir = cache.link(self.prune_lto(ir))
        if ir is None:
            self.status_printer.print("Refreshing LTO cache for new function bodies")
            ir = self.lto_stages(target_main, out2_path, cache)
            cache.trace(ir)
            source = None

        # Need to hoist allocas created with heap2stack
        binary = self.build.dir / "out_lto.bc"
        run_checked((OPT_PATH, "-", "-o", binary), input_text=ir)
        final = (OPT_PATH, binary, "--bugpoint-enable-legacy-pm", "--alloca-hoisting", "-S", "--strip-debug", "--discard-value-names")
        optimized_ir = run_checked(final)
        optimized_ir = remove_invariant_on_globals(optimized_ir)
        optimized_ir = clean_lto_metadata(optimized_ir)
        self.write_side_ir(self.build.dir / "after_lto.ll", optimized_ir)

        # Remove a hell of a lot of binary size
        if prune:
            optimized_ir = remove_fluff(optimized_ir, self.build.dir / "after_lto.ll")
        if cache and source is None: cache.save(optimized_ir, self.runtime_paths())

        self.write_side_ir(self.build.out_optimized, optimized_ir)

        self.record_time("after_lto")
        self.time_printer.print(f'Time to lto: {self.time_between("after_llvm_link", "after_lto")} seconds')

        return optimized_ir

    def lto_cache(self, archive):
        key = hashlib.sha256(LTO_CACHE_VERSION + self.target_cache_key)
        main = main_symbol_name(self.repository.module_id(self.input.path))
        key.update(json.dumps([main, self.settings.lto_options, self.settings.lto_final_options]).encode())
        for path in (LLD_PATH, LLVM_EXTRACT_PATH, archive, *self.runtime_paths()):
            with path.open("rb") as stream: key.update(hashlib.file_digest(stream, "sha256").digest())
        return LtoCache(self.build.root / "lto_cache" / key.hexdigest(), self.build.dir / "lto", OPT_PATH.parent, run_checked)

    def prune_lto(self, ir):
        ir = clean_lto_metadata(remove_invariant_on_globals(ir))
        path = self.build.dir / "lto_prelink.ll"
        self.write_side_ir(path, ir)
        return remove_fluff(ir, path)

    def lto_stages(self, main, archive, cache, source=None):
        cold = cache is not None and source is None
        if source is None:
            binary = self.build.dir / "out_lto.bc"
            command = (LLD_PATH, "-flavor", "gnu", main, archive, "--lto=full", "--lto-newpm-passes=no-op-module",
                       "--lto-emit-llvm", "-o", binary, *self.settings.lto_options)
            run_checked(command)
            source = run_checked((OPT_PATH, binary, "-S", "--strip-debug", "-o", "-"))
        else:
            source = clean_lto_metadata(source)
        options = self.settings.lto_opt_options
        if cache: options = without_attributor(options)
        if cold:
            first = self.import_callees(source, main, options, cache)
        else:
            first = self.lto_stage(source, "lto-pre-link<O3>", options, cache, "first")
        if cache is None: return self.lto_stage(first, "default<O3>", self.settings.lto_opt_options, cache, "second")
        cache.first = first
        return self.lto_stage(self.prune_lto(first), "default<O3>", self.settings.lto_final_options, cache, "second")

    def import_callees(self, source, main, options, cache):
        # llvm-link --only-needed still appends module assembly and appending globals
        # (including global constructors) from both inputs. Optimize these as one module.
        if re.search(r"^(?:module asm |@[^\n]+ = appending )", source, re.M):
            return self.lto_stage(source, "lto-pre-link<O3>", options, cache, "first")
        provider = cache.directory / "resolved.bc"
        ir = clean_lto_metadata(remove_invariant_on_globals(source))
        run_checked((LLVM_EXTRACT_PATH, "-", "--delete", "-o", provider), input_text=ir)
        command = (OPT_PATH, "-", "--passes=lto-pre-link<O3>", *options, "-S", "-o", "-")
        pipeline = pass_list(command, self.target_module_header, run_checked)
        section = cgscc_section(pipeline)
        tool = OPT_PATH.with_name("ptalk-lto.exe")
        # The stock inliner sees newly direct callees on the next traversal.
        stages = [pipeline[:section.start - 1], pipeline[section], pipeline[section.stop + 1:]]
        flags = [*options, HOT_CALLSITE, "--pass-remarks-missed=inline"]
        optimized = run_checked((tool, provider, main, cache.remarks("first"), *stages, *flags))
        # Calls still indirect at the end can reach definitions in the original library.
        restore = (LLVM_LINK_PATH, "-", provider, "--only-needed", "-S", "-o", "-")
        return run_checked(restore, input_text=self.prune_lto(optimized))

    def lto_stage(self, ir, passes, options, cache, name):
        command = (OPT_PATH, "-", f"--passes={passes}", *options, "-S", "-o", "-")
        if cache:
            command += (f"--pass-remarks-output={cache.remarks(name)}", "--pass-remarks-filter=inline", "--pass-remarks-missed=inline")
        return optimize(command, ir, self.target_module_header, run_checked)

    def record_all_passes(self):
        #clang = "clang -x ir out_linked.ll -fsanitize=bounds -O1 -S -emit-llvm -o clang.ll -mllvm -print-after-all -mllvm -inline-threshold=10000 -Xclang -triple=x86_64-pc-windows-msvc"
        #opt = f"opt -S --passes=\"iroutliner,default<Oz>\" --ir-outlining-no-cost --inline-threshold=0 -o out_optimized.ll"
        
        passes = "--passes=\"default<O3>\""
        settings = f"{self.settings.devirt} {self.settings.inlining} {self.settings.attributor()} {self.settings.hotcold}"
        opt = f"{OPT_PATH} {self.build.out_linked} {passes} {settings} --disable-output --print-after-all"

        # clang can't handle the 'preserve_nonecc' calling convention for some reason
        replace_in_file(self.build.out_linked, "preserve_nonecc", "")

        opt_out = subprocess.run(opt, capture_output=True, text=True)
        with open(self.build.opt_passes, "w") as outfile: outfile.write(opt_out.stderr)

    def run_llc(self, optimized_ir: str):

        # overrides the target triple specified in the IR
        target_triple = f"-mtriple={self.target.triple}"

        # the machine outliner is not compatible with 'exception-model=wineh'
        # however, obtaining stack traces currently requires 'exception-model=wineh'
        outliner_settings = "-enable-machine-outliner -machine-outliner-reruns=2"

        os.makedirs(self.obj_path.parent, exist_ok=True)

        self.record_time("before_llc")
        llc_options = self.settings.llc_options
        if "@llvm.eh.sjlj.setjmp(" in optimized_ir:
            llc_options = (*llc_options, "--frame-pointer=all")
        cross_architecture = self.target.architecture != CompilationTarget.host().architecture
        if cross_architecture: llc_options = tuple(option for option in llc_options if option != "-mcpu=native")
        llc = (LLC_PATH, "-filetype=obj", "-", *llc_options, target_triple, *self.target.llc_options, "-o", self.obj_path)
        run_checked(llc, input_text=optimized_ir)

        self.record_time("after_llc")
        self.time_printer.print(f'Time to llc: {self.time_between("before_llc", "after_llc")} seconds')

    def link_inputs(self):
        return self.files.libraries

    def run_lld(self):
        os.makedirs(self.output_path.parent, exist_ok=True)
        linker = self.target.linker_command(CLANG_PATH, LLD_PATH, self.obj_path, self.output_path, self.backend)
        run_checked([*linker, *self.link_inputs()])

        self.record_time("after_lld")
        self.time_printer.print(f'Time to native link: {self.time_between("after_llc", "after_lld")} seconds')

@dataclass
class OptimizationSettings:
    debug_mode: bool

    @property
    def inlining(self):
        # inline everything in release, and nothing in debug. let the machine outliner undo some of it later, if requested
        if self.debug_mode:
            return "--inline-threshold=-10000 --inline-enable-cost-benefit-analysis --inline-cold-callsite-threshold=-10000"
        return "--inline-threshold=1000 --inline-cold-callsite-threshold=1000 --inline-enable-cost-benefit-analysis"

    @property
    def devirt(self):
        # this is the real optimization sauce for our language
        # does another round of cg-scc optimizations whenever an indirect callee is identified
        # the default in LLVM is like 4 iterations
        return "--max-devirt-iterations=200 --abort-on-max-devirt-iterations-reached"

    @property
    def vec(self):
        # slp-revec allows the SLP vectorizer to widen previously generated vector loads/stores
        # slp-max-reg-size default is only 128, which means it wouldn't generate a 'store <4 x double>'
        return "--slp-max-reg-size=512 --slp-revec"

    @property
    def hotcold(self):
        # We mark any yielded Exceptions as cold and outline them into a cold section with a hot-cold split
        # In theory this should keep the instruction cache clean for the non-error path
        return "--hotcoldsplit-max-params=100 --hotcoldsplit-threshold=-1 --inline-cold-callsite-threshold=-10000 --enable-cold-section"

    @property
    def opt_pipeline(self):

        settings = (
            *self.devirt.split(),
            *self.vec.split(),
            *self.inlining.split(),
            *self.attributor().split(),
            *self.hotcold.split(),
        )

        if self.debug_mode:
            passes = f"--passes=default<O1>"
            return shell_join((OPT_PATH, "-S", "-", passes, *settings))

        passes = f"--passes=hotcoldsplit,default<O3>"

        opt = (OPT_PATH, "-", passes, *settings)
        hoist_allocas_bitcode = (OPT_PATH, "-", "--bugpoint-enable-legacy-pm", "--alloca-hoisting")
        hoist_allocas_textual = (OPT_PATH, "-S", "-", "--bugpoint-enable-legacy-pm", "--alloca-hoisting")

        # We want to hoist allocas after heap2stack, as h2s will create allocas in non-entry blocks
        # We can't express this as a single -passes= pipeline because --alloca-hoisting
        # is legacy-PM-only, while --passes= uses the new PM. Run as one shell pipeline.
        pipeline = " | ".join((
            shell_join(opt),
            shell_join(hoist_allocas_bitcode),
            shell_join(opt),
            shell_join(hoist_allocas_textual),
        ))

        return pipeline

    @property
    def lto_options(self):
        options = (*self.lto_opt_options, "--enable-lto-internalization=false")
        return [f"--mllvm={option}" for option in options]

    @property
    def lto_opt_options(self):
        no_dce = "--compute-dead=false"
        import_all = "--import-instr-limit=10000000"
        inlining = "--inline-threshold=1000 --inline-cold-callsite-threshold=1000 --inline-enable-cost-benefit-analysis"
        # Reach dead handler bookkeeping stores before they block allocation elimination.
        dse = "--memssa-check-limit=512 --dse-memoryssa-walklimit=768 --dse-memoryssa-scanlimit=512"
        # Named region frames can put empty boundary heads beyond GVN's default search budget.
        memory = "--memdep-block-scan-limit=128"
        splitting = "--hotcoldsplit-max-params=100 --hotcoldsplit-threshold=-1 --enable-cold-section"
        attributor = self.attributor().replace("--max-heap-to-stack-size=0", "--max-heap-to-stack-size=1024")
        # Generic region frames need more iterations for hashmap escape proofs to converge.
        attributor += " --attributor-max-iterations=96"
        settings = f"{self.devirt} {inlining} {attributor} {dse} {memory} {splitting} {no_dce} {import_all}"
        return settings.split()

    @property
    def lto_final_options(self):
        annotation = "--attributor-annotate-decl-cs"
        return [f"{annotation}=false" if option == annotation else option for option in self.lto_opt_options]

    @property
    def llc_options(self):
        # Inlined coroutine continuations retain their spills while the caller runs.
        # Coalescing can overwrite a saved base pointer with a derived pointer before resumption.
        options = ("--no-stack-slot-sharing", "--no-stack-coloring", "--join-liveintervals=false")
        if self.debug_mode: return (*options, "-O=0")
        return (*options, "-O=3", "-fp-contract=fast", "-mcpu=native")

    def attributor(self, mode="module"):
        # We --disable-tail-calls for the following reason:
        # It is considered UB for a tail call to read or write to an alloca
        # Heap-to-stack will convert malloc to alloca, retroactively creating UB if used in a tail call
        no_tail = "--disable-tail-calls"
        heap2stack = "--max-heap-to-stack-size=1024"

        if self.debug_mode: heap2stack = "--max-heap-to-stack-size=0"

        open_world = "--attributor-assume-closed-world=false"
        internal_attrs = "--attributor-manifest-internal"
        annotate_callsites = "--attributor-annotate-decl-cs"
        callsite_deduction = "--attributor-enable-call-site-specific-deduction=true"
        simplify_loads = "--attributor-simplify-all-loads"

        # Might add these ones in the future, not sure if they're useful
        max_iter = "--attributor-max-iterations=100000"
        max_specializations = "--attributor-max-specializations-per-call-base=100000"
        
        # Using attributor-enable=cgscc or attributor-enable=all takes way too long, though it does generate faster code
        return f"--attributor-enable={mode} {simplify_loads} {annotate_callsites} {callsite_deduction} {heap2stack} {internal_attrs} {open_world} {no_tail}"

class BuildDirectory:
    dir: Path
    debug_mode: bool

    def __init__(self, dir, debug_mode, output=None, save_temps=None):
        self.root = Path(dir).resolve()
        # An existing build root can be the project directory itself.
        try:
            self.root.mkdir(parents=True)
            with (self.root / ".gitignore").open("x") as ignore: ignore.write("*")
        except FileExistsError:
            pass
        self.dir = self.root
        if save_temps:
            self.dir = Path(save_temps).resolve()
        elif output:
            key = hashlib.sha256(str(Path(output).resolve()).encode()).hexdigest()
            self.dir = self.root / "jobs" / key
        self.dir.mkdir(parents=True, exist_ok=True)
        self.debug_mode = debug_mode

    @property
    def final_ir(self):
        return self.out_optimized_dbg

    @property
    def bitcodes_folder(self):
        return self.root / "bitcodes"

    @property
    def hashes_folder(self):
        return self.root / "hashes"

    @property
    def in_mlir(self):
        return self.dir / "in.mlir"

    @property
    def out_mlir(self):
        return self.dir / "out.mlir"

    @property
    def out_lib(self):
        return self.dir / "out.lib"

    @property
    def out_utils(self):
        return self.dir / "out_utils.ll"

    @property
    def out_linked(self):
        return self.dir / "out_linked.ll"

    @property
    def out_linked_dbg(self):
        return self.dir / "out_linked.dbg.ll"

    @property
    def out_optimized(self):
        return self.dir / "out_optimized.ll"

    @property
    def out_optimized_dbg(self):
        return self.dir / "out_optimized.dbg.ll"

    @property
    def utils_bc(self):
        bc_path = self.dir / "utils.bc"
        if bc_path.exists(): return bc_path
        os_utils_paths = " ".join(str(path) for path in CompilationTarget.host().utility_paths(DATA_FILES_PATH))
        link = f"{LLVM_LINK_PATH} {UTILS_PATH} {CORO_RUNTIME_PATH} {os_utils_paths} {LAYOUT_PATH} -o -"
        opt = f"{OPT_PATH} - --thinlto-bc --unified-lto -o {bc_path}"
        subprocess.run(f"{link} | {opt}", shell=True)
        return bc_path

    @property
    def opt_passes(self):
        return self.dir / "opt_passes.txt"

class Dependencies:
    graph: nx.DiGraph
    build: BuildDirectory
    print_graph: bool
    _list: list
    input_path: Path

    def __init__(self, build, print_graph: bool, module_id):
        self.print_graph = print_graph
        self.build = build
        self.module_id = module_id
        self._list = None
        self.input_path = None
        self.sources = {}
        self.active = None
        self.fresh = False
        self.main = None

        # Will be added by CompilationJob.run_typeflow()
        self.graph = None

    def source(self, path):
        if path not in self.sources: self.sources[path] = SourceFile(path, self.build)
        return self.sources[path]

    @property
    def list(self):
        if self._list: return self._list
        dependency_list = list(reversed(list(self.graph.topological_sort())))
        self._list = [path for path in dependency_list if path != self.input_path]
        return self._list

    def needs_build(self, source):
        # The key covers every reachable source, including alternative platform
        # declarations. Only modules used on this target need a bitcode file.
        source.add_dependencies(self)
        source.input_hash = source.source_hash()
        if self.fresh and source.path == self.input_path: return True
        return not source.already_perfect(source.input_hash)

    def print(self):
        if not self.print_graph: return
        print("Dependency graph:")
        print(self.graph.repr())

    def selected_list(self, target):
        if self.active is not None: return [path for path in self.list if path in self.active]
        selected = set()
        pending = [self.input_path]
        while pending:
            importer = pending.pop()
            successors = self.selected_successors(importer, target) - selected
            selected.update(successors)
            pending.extend(successors)
        return [path for path in self.list if path in selected]

    def selected_successors(self, importer, target):
        sources = ModuleSources.group(self.graph.successors(importer))
        return {group.select(target) for group in sources}

    def shortest_unique_labels(self, paths):
        path_parts = {path: path.with_suffix("").parts for path in paths}
        max_depth = max(len(parts) for parts in path_parts.values())
        labels = self.first_unique_labels(path_parts, len(paths), 1, max_depth)
        if labels:
            return [labels[path] for path in paths]
        return [str(path.with_suffix("")) for path in paths]

    @staticmethod
    def labels_at_depth(path_parts, depth):
        return {path: "/".join(parts[-depth:]) for path, parts in path_parts.items()}

    def first_unique_labels(self, path_parts, num_paths, depth, max_depth):
        if depth > max_depth:
            return None
        labels = self.labels_at_depth(path_parts, depth)
        if len(set(labels.values())) == num_paths:
            return labels
        return self.first_unique_labels(path_parts, num_paths, depth + 1, max_depth)

@dataclass
class SourceFile:
    path: Path
    build: BuildDirectory
    dependencies: list

    def __init__(self, path, build):
        self.path = path
        self.build = build
        self.dependencies = None
        self.artifact = None
        self.required = None

    def add_dependencies(self, dependencies):
        deps = dependencies.graph.descendants(self.path)
        sorted_deps = [p for p in dependencies.list if p in deps]
        self.dependencies = sorted_deps
        self.module_id = dependencies.module_id
        self.has_main = self.path == dependencies.main

    @property
    def bc_file(self):
        if self.artifact is None: raise ValueError(f"No compiled bitcode for {self.path}")
        return self.artifact

    @property
    def pending_bc(self):
        return self.build.dir / "bitcodes" / f"{qualified_file_stem(self.path)}.bc"

    @property
    def hash_file(self):
        return self.build.hashes_folder / f"{qualified_file_stem(self.path)}.hash"

    def source_hash(self) -> bytes:
        combined = hashlib.sha256(SYMBOL_NAMING_VERSION)
        combined.update(CODEGEN_VERSION)
        combined.update(module_codegen_stamp(self.path))
        if self.has_main: combined.update(MAIN_CODEGEN_VERSION)
        # Importers can give the same dependency closure different topological orders.
        for path in (*sorted(self.dependencies), self.path):
            content = path.read_bytes()
            # Only the defining module publishes the additional entry used
            # by separately compiled subclasses of a Self-returning method.
            if path == self.path and b"Self" in content: combined.update(b"receiver-result-v1")
            combined.update(hashlib.sha256(content).digest())
            combined.update(str(self.module_id(path)).encode("utf-8"))
            combined.update(b"\0")
        return combined.digest()

    def already_perfect(self, digest=None) -> bool:
        stored = read_cache(self.hash_file)
        if stored is None: return False
        record = json.loads(stored)
        stored = bytes.fromhex(record["source"])
        artifact = self.build.bitcodes_folder / record["bitcode"]
        if digest is None: digest = self.source_hash()
        if digest != stored or not artifact.is_file(): return False
        self.artifact = artifact
        if "required" in record: self.required = set(map(Path, record["required"]))
        return True

    def publish(self):
        directory = self.build.bitcodes_folder / qualified_file_stem(self.path)
        self.artifact = store_bitcode(self.pending_bc, directory)
        record = dict(source=self.input_hash.hex(), bitcode=self.artifact.relative_to(self.build.bitcodes_folder).as_posix())
        if self.required is not None: record["required"] = sorted(map(str, self.required))
        write_cache(self.hash_file, json.dumps(record).encode())

@dataclass
class Metrics:
    timings: dict
    source_lines: int
    hi_ir_lines: int
    llvm_ir_lines: int

    def __init__(self):
        self.timings = {"start_time":start_time}
        self.source_lines = 0
        self.hi_ir_lines = 0
        self.llvm_ir_lines = 0

    def lines_per_second(self, total_time):
        a = f"Compiled {self.source_lines} lines of code at {self.source_lines / total_time} LoC/second"
        b = f"Compiled {self.hi_ir_lines} high-level IR lines of code at {self.hi_ir_lines / total_time} LoC/second"
        c = f"Compiled {self.llvm_ir_lines} LLVM IR lines of code at {self.llvm_ir_lines / total_time} LoC/second"
        return a # don't display b or c for now

@dataclass
class OptionalPrinter:
    on: bool

    def print(self, message):
        if not self.on: return
        print(message)

def replace_in_file(path, string, replacement):
    with open(path, "r+") as f:
        txt = f.read()
        f.seek(0)
        f.write(txt.replace(string, replacement))
        f.truncate()

def is_opt_command(command) -> bool:
    if isinstance(command, (tuple, list)):
        if len(command) == 0: return False
        executable = str(command[0]).lower()
    else:
        executable = str(command).lower()
    return "opt" in Path(executable).name

def is_devirt_limit_error(message: str) -> bool:
    lowered = message.lower()
    mentions_devirt = ("devirt" in lowered) or ("devirtual" in lowered)
    mentions_limit = ("limit" in lowered) or ("max-devirt-iterations" in lowered)
    return mentions_devirt and mentions_limit

def frontend_environment(build_root, frontend):
    # A changed lexer or grammar must validate the dependency again, including its bodies.
    with Path(frontend).open("rb") as stream: image = hashlib.file_digest(stream, "sha256").hexdigest()
    directory = Path(build_root) / "frontend_declarations" / image
    directory.mkdir(parents=True, exist_ok=True)
    path = os.pathsep.join([str(OPT_PATH.parent), os.environ.get("PATH", "")])
    return {**os.environ, "PATH":path, "PTALK_DECL_CACHE":str(directory.resolve())}


def run_checked(command, *, input_text=None, shell=False, env=None) -> str:
    cmd_out = subprocess.run(command, capture_output=True, text=True, input=input_text, shell=shell, env=env)
    if cmd_out.returncode != 0:
        message = cmd_out.stderr if cmd_out.stderr else f"Command failed: {command}"
        if is_opt_command(command) and is_devirt_limit_error(message):
            message = f"{message}\nyou probably wrote something infinitely recursive"
        raise Exception(message)
    return cmd_out.stdout

def shell_join(command) -> str:
    parts = [str(part) for part in command]
    if os.name == "nt":
        # cmd.exe treats < and > as redirection even when they appear inside arguments,
        # and our -passes strings contain default<O3>. Escape to keep them literal.
        cmdline = subprocess.list2cmdline(parts)
        return cmdline.replace("<", "^<").replace(">", "^>")
    return shlex.join(parts)

def add_source_directories(input_path):
    source_directories.clear()

    # Dependencies put into PTALK_PATH by the build system
    ptalk_path = os.environ.get("PTALK_PATH")
    if ptalk_path:
        for package_name in ptalk_path.split(os.pathsep):
            env_var = os.environ.get(package_name)
            if not env_var: raise Exception(f"Package listed in PTALK_PATH {package_name} is not bound to a directory")
            package_path = Path(env_var)
            if not package_path.exists(): raise Exception(f"Package {package_name} listed in PTALK_PATH does not point to a valid directory")
            package_path = package_path.resolve()
            source_directories[package_path] = package_path

    # lib folder in the current working directory + lib folder adjacent to the file being compiled
    lib1 = Path(os.getcwd()).joinpath("lib")
    lib2 = input_path.parent.joinpath("lib")

    for folder in (lib1, lib2, STDLIB_PATH):
        if not folder.exists(): continue
        folder = folder.resolve()
        source_directories[folder] = folder

# overwrite every fn defined in bitcode_file with its optimized version in optimized_module
# unused currently, may be used down the line
def optimize_bitcode(bitcode_file: Path, optimized_module: Path):

    symbol_file = optimized_module.parent / f"{bitcode_file.stem}.rsp"
    pruned_path = optimized_module.parent / f"{bitcode_file.stem}.pruned.bc"
    out_path = optimized_module.parent / f"{bitcode_file.stem}.optimized.ll"

    bc_funcs = defined_funcs(bitcode_file)
    opt_funcs = defined_funcs(optimized_module)
    funcs = set.intersection(bc_funcs, opt_funcs)

    with open(symbol_file, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(f"-func={name}" for name in funcs) + "\n")

    extract = ["llvm-extract", f"@{symbol_file}", f"{optimized_module}", "-o", f"{pruned_path}"]
    subprocess.run(extract, check=True)
    link = ["llvm-link", "-S", f"{bitcode_file}", "--override", f"{pruned_path}", "-o", f"{out_path}"]
    subprocess.run(link, check=True)

# Return a set of the functions defined in this llvm file
def defined_funcs(file: Path):
    llvm_nm = f"llvm-nm --format=posix --defined-only {file}"
    if file.suffix == ".ll": llvm_nm = f"llvm-as {file} -o - | llvm-nm - --format=posix --defined-only"
    nm_out = subprocess.run(llvm_nm, capture_output=True, text=True, check=True, shell=True).stdout

    funcs = set()
    for line in nm_out.splitlines():
        parts = line.split()
        if len(parts) < 2: continue
        sym_name, sym_kind = parts[0], parts[1]
        if sym_kind not in {"T", "t"}: continue
        funcs.add(sym_name)
    return funcs

# remove @llvm.invarant.start operations on constant globals
def remove_invariant_on_globals(ir_string):
    pattern = re.compile(
        r'^\s*(?:[%@][\w$.]+\s*=\s*)?'
        r'(?:tail\s+|musttail\s+|notail\s+)?call\b.*?'
        r'@llvm\.invariant\.start(?:\.p\d+)?\s*'
        r'\([^,\n]*,\s*ptr\b.*@(?:"[^"]+"|[A-Za-z$._][\w$.-]*)\s*\)'
        r'\s*(?:#\d+)?(?:\s*,\s*![A-Za-z_.$-]+\s+![0-9]+)*\s*(?:;.*)?$'
    )
    kept = [line for line in ir_string.splitlines(keepends=True) if not pattern.match(line)]
    return "".join(kept)

def remove_fluff(ir_string, path):
    # Use one promoted snapshot so extracted references still resolve to private definitions.
    source = path.with_name("prune_source.bc")
    run_checked((LLVM_EXTRACT_PATH, "-", "--delete", "-o", source), input_text=ir_string)
    roots = run_checked((LLVM_EXTRACT_PATH, source, "--func=main", "--recursive", "-S", "-o", "-"))
    return run_checked((LLVM_LINK_PATH, "-", source, "--only-needed", "-S", "-o", "-"), input_text=roots)

def clean_lto_metadata(llvm_string):
    if "EnableSplitLTOUnit" not in llvm_string: return llvm_string
    llvm_string = llvm_string.replace("!llvm.module.flags = !{!0, !1, !2}","")
    llvm_string = llvm_string.replace("!1 = !{i32 1, !\"EnableSplitLTOUnit\", i32 0}", "")
    llvm_string = llvm_string.replace("!2 = !{i32 1, !\"UnifiedLTO\", i32 0}", "")
    if "EnableSplitLTOUnit" not in llvm_string: return llvm_string
    llvm_string = llvm_string.replace("!llvm.module.flags = !{!0, !1}","")
    llvm_string = llvm_string.replace("!0 = !{i32 1, !\"EnableSplitLTOUnit\", i32 0}", "")
    llvm_string = llvm_string.replace("!1 = !{i32 1, !\"UnifiedLTO\", i32 1}", "")
    if "EnableSplitLTOUnit" in llvm_string:
        print("\n".join(llvm_string.splitlines()[-40:]))
        raise Exception()
    return llvm_string

def _make_gen(reader):
    b = reader(1024 * 1024)
    while b:
        yield b
        b = reader(1024*1024)

def line_count(filename):
    with open(filename, 'rb') as f:
        f_gen = _make_gen(f.raw.read)
        return sum(buf.count(b'\n') for buf in f_gen)

def add_compiler_args(parser):
    parser.add_argument('input_file_path', help='The input file which will be compiled')
    parser.add_argument('-o','--output','--out', dest='output_path', help='The output file produced by the compilation')
    parser.add_argument('--build-dir', dest='build_dir', help='The build directory which will store intermediate results of the compilation')
    parser.add_argument('--debug', dest='debug_mode', action='store_true', help='Compile in debug mode')
    parser.add_argument('--no-timings', dest='no_timings', action='store_true', help='Do not print timings for the compilation stages')
    parser.add_argument('--dependencies', dest='show_dependencies', action='store_true', help='Print the dependency graph of imported files')
    parser.add_argument('--backend', choices=("region", "bump", "gc"), default="region", help='Select the allocation backend')
    parser.add_argument('--target', help='Select the LLVM target triple')
    parser.add_argument('--save-temps', type=Path, help='Write intermediate files under this directory')
    parser.add_argument('--runtime-dir', type=Path, default=DATA_FILES_PATH, help='Use this LLVM runtime')
    parser.add_argument('--check', action='store_true', help='Stop after type checking')
    help_text = 'Use EXE to emit MLIR for dependency SOURCE; repeat for additional dependencies'
    parser.add_argument('--module-frontend', nargs=2, action='append', default=[], metavar=('SOURCE', 'EXE'), help=help_text)
    parser.add_argument('--verify-frontend', action='store_true', help='Check module frontend output against the reference ABI')

if __name__ == "__main__":
    compiler_parser = argparse.ArgumentParser(description='The PaulTalk compiler')
    add_compiler_args(compiler_parser)
    words = sys.argv[1:]
    boundary = words.index("--") if "--" in words else len(words)
    args = compiler_parser.parse_args(words[:boundary])
    libraries = tuple(words[boundary + 1:])
    files = BuildFiles(args.output_path, args.save_temps, args.runtime_dir.resolve(), libraries)
    compiler_args = (
        args.input_file_path,
        files,
        args.build_dir,
        args.debug_mode,
        not args.no_timings,
        args.show_dependencies,
        args.backend,
        args.target,
    )
    job = CompilationJob(*compiler_args)
    if args.check:
        job.check()
    else:
        job.run(module_frontends=args.module_frontend, verify_frontend=args.verify_frontend)
