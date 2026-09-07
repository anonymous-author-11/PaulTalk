import time

start_time = time.time()

from parser import module_declaration, parse, source_directories
from AST import silent, AST
from program_repository import ProgramRepository
from qualified_names import SYMBOL_NAMING_VERSION, main_symbol_name, qualified_file_stem
from compilation_target import CompilationTarget
from variants import ModuleSources
from xdsl.dialects.builtin import ModuleOp, StringAttr
from xdsl.context import MLContext
from xdsl.printer import Printer
from io import StringIO
from lower import do_lowering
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

# When compiled with Nuitka, DIST_FOLDER will point to the ptalk.dist folder
DIST_FOLDER = Path(__file__).parent.resolve()
DATA_FILES_PATH = DIST_FOLDER / "data_files"

DEBUGIR_PATH = DIST_FOLDER / "executables/debugir.exe"
STANDALONE_OPT_PATH = DIST_FOLDER / "executables/standalone-opt.exe"
MLIR_OPT_PATH = DIST_FOLDER / "executables/mlir-opt.exe"
MLIR_TRANSLATE_PATH = DIST_FOLDER / "executables/mlir-translate.exe"
LLVM_AR_PATH = DIST_FOLDER / "executables/llvm-ar.exe"
LLVM_EXTRACT_PATH = DIST_FOLDER / "executables/llvm-extract.exe"
LLVM_LINK_PATH = DIST_FOLDER / "executables/llvm-link.exe"
OPT_PATH = DIST_FOLDER / "executables/opt.exe"
LLC_PATH = DIST_FOLDER / "executables/llc.exe"
LLD_PATH = DIST_FOLDER / "executables/lld.exe"
CLANG_PATH = DIST_FOLDER / "executables/clang.exe"

STDLIB_PATH = DIST_FOLDER / "lib"

PDL_PATTERNS_PATH = DATA_FILES_PATH / "patterns.mlir"
LAYOUT_PATH = DATA_FILES_PATH / "datalayout.ll"
UTILS_PATH = DATA_FILES_PATH / "utils.ll"
WRAPPERS_PATH = DATA_FILES_PATH / "wrappers.ll"
CORO_RUNTIME_PATH = DATA_FILES_PATH / "coro_runtime.ll"
BUMP_ALLOCATOR_PATH = DATA_FILES_PATH / "bump_allocator.ll"
GC_ALLOCATOR_PATH = DATA_FILES_PATH / "gc_allocator.ll"
NO_REGION_RUNTIME_PATH = DATA_FILES_PATH / "no_region_runtime.ll"
REGION_RUNTIME_PATH = DATA_FILES_PATH / "region_runtime.ll"

def compiler_driver_main(path, output=None, build_dir=Path(), debug=False, timings=True, show_deps=False, backend="region", target=None):
    CompilationJob(path, output, build_dir, debug, timings, show_deps, backend, target).run()

class CompilationJob:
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
        if ".exe" in self.output_path.name: return self.build.dir / f"{self.output_path.stem}{self.target.object_suffix}"
        return self.output_path.parent / f"{self.output_path.stem}{self.target.object_suffix}"
    
    def __init__(self, path, output=None, build_dir=Path(), debug=False, timings=True, show_deps=False, backend="region", target=None):
        self.metrics = Metrics()
        self.record_time("after_imports")
    
        input_path = Path(path)
        if not input_path.exists(): raise Exception(f"Input path {input_path} does not exist.")
        if not input_path.is_file(): raise Exception(f"Input path {input_path} should point to a .mini file.")
        if input_path.suffix != ".mini": raise Exception(f"Input path {input_path} should point to a .mini file.")

        self.build = BuildDirectory(build_dir, debug)
        self.repository = ProgramRepository(parse, module_declaration)
        self.dependencies = Dependencies(self.build, show_deps, self.repository.module_id)
        self.input = SourceFile(input_path.resolve(), self.build)
        self.time_printer = OptionalPrinter(timings)
        self.status_printer = OptionalPrinter(not silent[0])
        self.settings = OptimizationSettings(debug)
        if backend not in ("region", "bump", "gc"): raise ValueError(f"Unknown allocation backend: {backend}")
        self.backend = backend
        self.target = CompilationTarget.from_triple(target) if target else CompilationTarget.host()
        self.output_path = None
        if not output: return
        self.output_path = Path(output)
        if not "." in self.output_path.name: raise Exception("Please provide an file extension in the output name.")

    def run(self):
        self.status_printer.print(f"Compiling {self.input.path.name}")

        add_source_directories(self.input.path)
        ast = self.run_parse()
        self.run_typeflow(ast)
        self.lower_all(ast)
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
        self.dependencies.input_path = self.input.path
        self.repository.validate_module_ids([self.input.path, *self.dependencies.selected_list(self.target)])
        self.dependencies.print()
        self.record_time("after_typeflow")

    def run_codegen(self, ast):
        module = ast.codegen()
        self.record_time("after_codegen")
        return module

    def lower_all(self, own_ast):

        sorted_dependencies = self.dependencies.recompiled_dependencies(self.input.path)

        self.metrics.source_lines += line_count(self.input.path)
        for path in sorted_dependencies: self.metrics.source_lines += line_count(path)

        if len(sorted_dependencies) > 0:
            labels = self.dependencies.shortest_unique_labels(self.dependencies.recompiled_dependencies(self.input.path))
            dependencies_string = ", ".join(labels)
            self.status_printer.print(f"Recompiling dependencies: {dependencies_string}")

        jobs = [CompilationJob(dependency, build_dir=self.build.dir, timings=False) for dependency in sorted_dependencies]
        asts = self.parse_dependencies(jobs)
        
        needs_lowering = any(path.samefile(self.input.path) for path in self.dependencies.recompile_list)
        if needs_lowering:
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
        
        module_str = self.lower_mlir(modules)
        llvm_string = self.lower_to_llvm(module_str)
        self.make_bitcodes(jobs, llvm_string)

    def parse_dependencies(self, jobs):
        # by construction, all of these asts should already be in the parsed cache
        asts = [job.run_parse() for job in jobs]
        self.record_time("parse_dependencies")
        return asts

    def codegen_dependencies(self, jobs, asts):
        modules = [job.run_codegen(ast) for (job, ast) in zip(jobs, asts)]
        self.record_time("codegen_dependencies")
        return modules

    def lower_mlir(self, modules):

        self.record_time("before_firstpass")
        combined_module = ModuleOp([*modules], {"sym_name":StringAttr("ir")})

        stringio = StringIO()
        Printer(stringio).print(combined_module)
        module_str = stringio.getvalue()
        self.metrics.hi_ir_lines = module_str.count('\n')
        self.write_side_ir(self.build.in_mlir, module_str)
        
        # Using multiprocessing invariably leeds to a recursion limit exceeded while pickling the IR
        # Using non-parallel concurrency (threading) is not measurably any faster than serial processing
        # If we want more lowering in parallel, we have to migrate more lowering patterns from python to PDL
        module_str = self.run_python_lowering(combined_module)
        self.record_time("after_firstpass")
        self.time_printer.print(f'Time to do python lowering: {self.time_between("before_firstpass", "after_firstpass")} seconds')

        # MLIR is already natively multithreaded, which is great. This is why we combined all the modules into one.
        module_str = run_pdl_lowering(module_str, self.build.out_mlir)
        self.record_time("after_pdl")
        self.time_printer.print(f'Time to do PDL lowering: {self.time_between("after_firstpass", "after_pdl")} seconds')

        module_str = run_mlir_opt(module_str)
        self.record_time("after_translate")
        self.time_printer.print(f'Time to do mlir-opt: {self.time_between("after_pdl", "after_translate")} seconds')

        return module_str

    def run_python_lowering(self, module) -> str:
        lowered_module = do_lowering(module)
        stringio = StringIO()
        Printer(stringio).print(lowered_module)
        module_str = stringio.getvalue()
        return module_str

    def lower_to_llvm(self, module_str):
        scf = "--convert-scf-to-cf"
        arith = "--convert-arith-to-llvm"
        func = "--convert-func-to-llvm"
        index = "--convert-index-to-llvm"
        memref = "--finalize-memref-to-llvm"
        cf = "--convert-cf-to-llvm"
        ub = "--convert-ub-to-llvm"
        vec = "--convert-vector-to-llvm"
        unreg = "--allow-unregistered-dialect"

        self.record_time("before_mlir_opt_lower")
        to_llvm_dialect = f"{MLIR_OPT_PATH} {unreg} {scf} {arith} {func} {index} {memref} {cf} {ub} {vec} --reconcile-unrealized-casts"
        cmd_out = subprocess.run(to_llvm_dialect, text=True, shell=True, input=module_str, capture_output=True)
        if cmd_out.returncode != 0: raise Exception(cmd_out.stderr)

        outer = "module @ir {\n"
        outer_start = cmd_out.stdout.index(outer)
        aliases = cmd_out.stdout[:outer_start]
        body = cmd_out.stdout[outer_start + len(outer):-3]
        starts = [match.start() for match in re.finditer(r"(?m)^  module\b", body)]
        if not starts: raise Exception("Combined MLIR module contained no child modules.")
        ends = [*starts[1:], len(body)]
        sections = [aliases + body[start:end] for start, end in zip(starts, ends)]
        module_str = "\n// -----\n".join(sections)

        self.metrics.llvm_ir_lines = module_str.count("\n")
        self.record_time("after_mlir_opt_lower")
        self.time_printer.print(f'Time to mlir-opt lower: {self.time_between("before_mlir_opt_lower", "after_mlir_opt_lower")} seconds')

        # We wait to translate immarg constants so the optimizer doesn't hoist them
        module_str = module_str.replace("immarg.constant", "llvm.mlir.constant")

        mlir_translate = f"{MLIR_TRANSLATE_PATH} --split-input-file --output-split-marker=\"// -----\" --mlir-to-llvmir"
        cmd_out = subprocess.run(mlir_translate, text=True, shell=True, input=module_str, capture_output=True)
        if cmd_out.returncode != 0: raise Exception(cmd_out.stderr)
        self.record_time("after_mlir_translate")
        self.time_printer.print(f'Time to mlir-translate: {self.time_between("after_mlir_opt_lower", "after_mlir_translate")} seconds')
        return cmd_out.stdout

    def make_bitcodes(self, jobs, llvm_string):

        os.makedirs(self.build.bitcodes_folder, exist_ok=True)
        os.makedirs(self.build.hashes_folder, exist_ok=True)

        # Split the big llvm IR string into individual bitcode files and save them
        # This can be done fully concurrently
        self.write_side_ir(self.build.dir / "simple_lower.ll", llvm_string)
        sections = llvm_string.split("// -----")
        processes = [self.pre_link_opt(job, section) for (job, section) in zip(jobs, sections)]
        for process in processes:
            process.wait()
        for job in jobs:
            job.input.add_dependencies(self.dependencies)
            job.input.write_hash()

        self.record_time("lower_to_llvm")
        self.time_printer.print(f'Time to generate bitcodes: {self.time_between("after_mlir_translate", "lower_to_llvm")} seconds')

    def pre_link_opt(self, job, section):

        # since mlir-opt ran mem2reg and sroa, we run reg2mem before doing opt
        # this has shown to improve the optimization potential for unclear reasons
        reg2mem = f"{OPT_PATH} --passes=\"reg2mem\""

        # Don't inline anything here as it may be compiled in debug mode later
        # Since we are not inlining, I don't mind using --attributor-enable=all here
        # The LTO pre-link pipeline is generally a good fit for this stage
        passes = "--passes=\"lto-pre-link<O3>,vector-combine\""
        link_layout = f"{LLVM_LINK_PATH} - {WRAPPERS_PATH} {LAYOUT_PATH}"
        opt = f"{OPT_PATH} {passes} {self.settings.vec} {self.settings.attributor('all')} --inline-threshold=-10000"
        hoist_allocas = f"{OPT_PATH} --bugpoint-enable-legacy-pm --alloca-hoisting"
        inject_lto_metadata = f"{OPT_PATH} --thinlto-bc --unified-lto -o {job.input.bc_file}"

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
    def llvm_link(self) -> str:

        self.record_time("before_llvm_link")

        region_runtime_path = REGION_RUNTIME_PATH if self.backend == "region" else NO_REGION_RUNTIME_PATH
        allocator_path = GC_ALLOCATOR_PATH if self.backend == "gc" else BUMP_ALLOCATOR_PATH
        link_utils = (
            LLVM_LINK_PATH,
            UTILS_PATH,
            CORO_RUNTIME_PATH,
            allocator_path,
            region_runtime_path,
            *self.target.utility_paths(DATA_FILES_PATH),
            self.input.bc_file,
            LAYOUT_PATH,
            "-S",
        )
        utils_ir = run_checked(link_utils)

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
        clang = (CLANG_PATH, f"--target={self.target.triple}", "-S", "-emit-llvm", "-x", "c", "-", "-o", "-")
        clang_ir = run_checked(clang, input_text="")
        match = re.search(r'^target datalayout = "([^"]+)"$', clang_ir, re.MULTILINE)
        if not match: raise ValueError(f"Clang did not report a data layout for target {self.target.triple}.")
        layout_parts = match.group(1).split("-")
        default_pointer = next((part for part in layout_parts if part.startswith(("p:", "p0:"))), None)
        if default_pointer and default_pointer.split(":")[1] != "64":
            raise ValueError(f"32-bit target {self.target.triple} is not supported.")
        custom = ("p270:32:32", "p271:32:32", "p272:64:64", "p273:32:32", "i160:64", "i192:64")
        prefixes = tuple(f"{entry.split(':')[0]}:" for entry in custom)
        parts = [part for part in layout_parts if not part.startswith(prefixes)]
        layout = "-".join((*parts, *custom))
        return f'target datalayout = "{layout}"\ntarget triple = "{self.target.triple}"\n'

    def target_bitcode(self, source: Path, destination: Path):
        os.makedirs(destination.parent, exist_ok=True)
        linked = run_checked((LLVM_LINK_PATH, "-S", "-", source), input_text=self.target_module_header)
        linked = clean_lto_metadata(linked)
        run_checked((OPT_PATH, "-", "--thinlto-bc", "--unified-lto", "-o", destination), input_text=linked)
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
            optimized_ir = remove_fluff(optimized_ir, [self.build.out_optimized])
            self.write_side_ir(self.build.out_optimized, optimized_ir)

        self.record_time("after_opt")
        self.time_printer.print(f'Time to optimize: {self.time_between("after_llvm_link", "after_opt")} seconds')
        return optimized_ir

    def run_lto(self):

        out_thin_path = self.build.dir / "out_thin.bc"
        target_dir = self.build.dir / "target_bitcodes"
        target_main = self.target_bitcode(out_thin_path, target_dir / "main.bc")
        source_bitcodes = [SourceFile(path, self.build).bc_file for path in self.dependencies.selected_list(self.target)]
        thin_paths = [self.target_bitcode(path, target_dir / "dependencies" / path.name) for path in source_bitcodes]

        out2_path = self.build.dir / "out2.lib"
        if out2_path.exists(): os.remove(out2_path)
        make_archive = (LLVM_AR_PATH, "cr", out2_path, *thin_paths)
        run_checked(make_archive)

        if self.settings.debug_mode:
            linked_ir = run_checked((LLVM_LINK_PATH, target_main, out2_path, "--only-needed", "-S"))
            linked_ir = remove_invariant_on_globals(linked_ir)
            self.write_side_ir(self.build.dir / "after_lto.ll", linked_ir)
            if self.output_path and self.output_path.suffix == ".exe":
                linked_ir = remove_fluff(linked_ir, [self.build.dir / "after_lto.ll"])
            linked_ir = run_checked((OPT_PATH, "-S", "-", "--passes=always-inline"), input_text=linked_ir)
            linked_ir = run_checked((OPT_PATH, "-S", "-", "--bugpoint-enable-legacy-pm", "--alloca-hoisting"), input_text=linked_ir)
            self.write_side_ir(self.build.out_optimized, linked_ir)
            self.record_time("after_lto")
            self.time_printer.print(f'Time to lto: {self.time_between("after_llvm_link", "after_lto")} seconds')
            return linked_ir
        
        # attributor is a module-level pass, so this pipeline runs it twice
        passes = f"--lto-newpm-passes=lto-pre-link<O3>,default<O3>"
        lto_file = self.build.dir / "out_lto.bc"
        full_lto = (
            LLD_PATH, "-flavor", "gnu", target_main,
            out2_path,
            "--lto=full", passes, "--lto-emit-llvm",
            "-o", lto_file, *self.settings.lto_options
        )
        subprocess.run(full_lto, cwd=self.build.dir, check=True)

        # Need to hoist allocas created with heap2stack
        optimized_ir = run_checked((OPT_PATH, lto_file, "--bugpoint-enable-legacy-pm", "--alloca-hoisting", "-S", "--strip-debug"))
        optimized_ir = remove_invariant_on_globals(optimized_ir)
        optimized_ir = clean_lto_metadata(optimized_ir)
        self.write_side_ir(self.build.dir / "after_lto.ll", optimized_ir)

        # Remove a hell of a lot of binary size
        if self.output_path and self.output_path.suffix == ".exe":
            optimized_ir = remove_fluff(optimized_ir, [self.build.dir / "after_lto.ll"])

        self.write_side_ir(self.build.out_optimized, optimized_ir)

        self.record_time("after_lto")
        self.time_printer.print(f'Time to lto: {self.time_between("after_llvm_link", "after_lto")} seconds')

        return optimized_ir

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
        cross_architecture = self.target.architecture != CompilationTarget.host().architecture
        if cross_architecture: llc_options = tuple(option for option in llc_options if option != "-mcpu=native")
        llc = (LLC_PATH, "-filetype=obj", "-", *llc_options, target_triple, *self.target.llc_options, "-o", self.obj_path)
        run_checked(llc, input_text=optimized_ir)

        self.record_time("after_llc")
        self.time_printer.print(f'Time to llc: {self.time_between("before_llc", "after_llc")} seconds')

    def run_lld(self):
        os.makedirs(self.output_path.parent, exist_ok=True)
        linker = self.target.linker_command(CLANG_PATH, LLD_PATH, self.obj_path, self.output_path, self.backend)
        run_checked(linker)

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
        no_dce = "--compute-dead=false"
        no_internalize = "--enable-lto-internalization=false"
        import_all = "--import-instr-limit=10000000"
        inlining = "--inline-threshold=1000 --inline-cold-callsite-threshold=1000 --inline-enable-cost-benefit-analysis"
        attributor = self.attributor().replace("--max-heap-to-stack-size=0", "--max-heap-to-stack-size=1024")
        settings = f"{self.devirt} {inlining} {attributor} {no_dce} {no_internalize} {import_all}"
        mllvm_options = tuple(f"--mllvm={option}" for option in settings.split())
        return mllvm_options

    @property
    def llc_options(self):
        # Inlined coroutine continuations retain their spills while the caller runs.
        # Coalescing can overwrite a saved base pointer with a derived pointer before resumption.
        options = ("--no-stack-slot-sharing", "--join-liveintervals=false")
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

    def __init__(self, dir, debug_mode):
        os.makedirs(dir, exist_ok=True)
        self.dir = Path(dir).resolve()
        self.debug_mode = debug_mode
        with open(self.dir / ".gitignore", "w") as f: f.write("*")

    @property
    def final_ir(self):
        return self.out_optimized_dbg

    @property
    def bitcodes_folder(self):
        return self.dir / "bitcodes"

    @property
    def hashes_folder(self):
        return self.dir / "hashes"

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
    _recompile_list: list
    input_path: Path

    def __init__(self, build, print_graph: bool, module_id):
        self.print_graph = print_graph
        self.build = build
        self.module_id = module_id
        self._list = None
        self._recompile_list = None
        self.input_path = None

        # Will be added by CompilationJob.run_typeflow()
        self.graph = None

    @property
    def list(self):
        if self._list: return self._list
        dependency_list = list(reversed(list(self.graph.topological_sort())))
        self._list = [path for path in dependency_list if path != self.input_path]
        return self._list

    @property
    def recompile_list(self) -> set:
        if self._recompile_list: return self._recompile_list
        to_recompile = set()
        # ordered in reverse-topological order; input file is included
        sorted_paths = list(reversed(list(self.graph.topological_sort())))
        for path in sorted_paths:
            if path in to_recompile: continue
            src = SourceFile(path, self.build)
            src.add_dependencies(self)
            if src.already_perfect(): continue
            dependents = set(self.graph.ancestors(path))
            to_recompile.add(path)
            to_recompile = to_recompile.union(dependents)
        self._recompile_list = [path for path in sorted_paths if path in to_recompile]
        return self._recompile_list

    def print(self):
        if not self.print_graph: return
        print("Dependency graph:")
        print(self.graph.repr())

    def recompiled_dependencies(self, input_path):
        input_path = input_path.resolve()
        return [path for path in self.recompile_list if path != input_path]

    def selected_list(self, target):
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

    def add_dependencies(self, dependencies):
        deps = dependencies.graph.descendants(self.path)
        sorted_deps = [p for p in dependencies.list if p in deps]
        self.dependencies = sorted_deps
        self.module_id = dependencies.module_id

    @property
    def bc_file(self):
        return self.build.bitcodes_folder / f"{qualified_file_stem(self.path)}.bc"

    @property
    def hash_file(self):
        return self.build.hashes_folder / f"{qualified_file_stem(self.path)}.hash"

    def source_hash(self) -> bytes:
        combined = hashlib.sha256(SYMBOL_NAMING_VERSION)
        for path in (*self.dependencies, self.path):
            combined.update(hashlib.sha256(path.read_bytes()).digest())
            combined.update(str(self.module_id(path)).encode("utf-8"))
            combined.update(b"\0")
        return combined.digest()

    def already_perfect(self) -> bool:
        if not (self.hash_file.exists() and self.bc_file.exists()): return False
        with open(self.hash_file, "rb") as f: stored_hash = f.read()
        if self.source_hash() == stored_hash: return True
        return False

    def write_hash(self):
        with open(self.hash_file, "wb") as f: f.write(self.source_hash())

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

def run_checked(command, *, input_text=None, shell=False) -> str:
    cmd_out = subprocess.run(command, capture_output=True, text=True, input=input_text, shell=shell)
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

def run_pdl_lowering(module_str, side_output_path) -> str:
    with open(PDL_PATTERNS_PATH, "r") as patterns_file: patterns = patterns_file.read()

    to_pdl_bytecode = f"{MLIR_OPT_PATH} -allow-unregistered-dialect --mlir-print-op-generic --convert-pdl-to-pdl-interp"
    run_bytecode = f"{STANDALONE_OPT_PATH} -allow-unregistered-dialect --mlir-print-op-generic --my-custom-pass"
    
    with open(side_output_path, "w", encoding="utf-8") as outfile:
        outfile.write(module_str)

    cmd_out = subprocess.run(to_pdl_bytecode, capture_output=True, shell=True, text=True, input=patterns)
    if cmd_out.returncode != 0: raise Exception(cmd_out.stderr)
    patterns = cmd_out.stdout

    # the IR verifier will complain about temporary symbol-table inconsistencies unless we use these placeholders
    replacements = {
        "mid.addressof": "placeholder.addressof",
        "\"mid.global\"": "\"placeholder.global\"",
        #"\"llvm.load\"": "\"placeholder.load\"",
        #"\"llvm.extractvalue\"": "\"placeholder.extractvalue\"",
        "\"llvm.call\"": "\"placeholder.call\""
    }

    pattern = re.compile('|'.join(f'(?:{re.escape(k)})' for k in replacements))
    module_str = pattern.sub(lambda m: replacements[m.group()], module_str)
    module_str = patterns + module_str

    cmd_out = subprocess.run(run_bytecode, capture_output=True, shell=True, text=True, input=module_str)
    if cmd_out.returncode != 0: raise Exception(cmd_out.stderr)
    stringio = StringIO()
    Printer(stringio).print(cmd_out.stdout)
    module_str = stringio.getvalue()

    # trim off the residual PDL bytecode while preserving top-level attribute aliases
    wrapper = '"builtin.module"() ({\n'
    wrapper_start = module_str.index(wrapper)
    wrapper_end = '}) : () -> ()\n\n'
    if not module_str.endswith(wrapper_end): raise Exception("Unexpected PDL module wrapper.")
    module_str = module_str[:wrapper_start] + module_str[wrapper_start + len(wrapper):-len(wrapper_end)]
    module_str = module_str.replace("placeholder.call", "llvm.call")
    module_str = module_str.replace("placeholder.extractvalue", "llvm.extractvalue")
    with open(side_output_path, "w", encoding="utf-8") as outfile:
        outfile.write(module_str)

    if "\"mid." in module_str: raise Exception(f"PDL ops not fully lowered!")
    return module_str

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

# extract main, and link back in only symbols referenced therein
def remove_fluff(ir_string, paths):
    paths_str = " ".join(f"{path}" for path in paths)
    extract = f"{LLVM_EXTRACT_PATH} -S - -func=main -o - | {LLVM_LINK_PATH} -S - {paths_str} --only-needed"
    new_ir = subprocess.run(extract, shell=True, text=True, input=ir_string, capture_output=True, check=True).stdout
    if not new_ir: raise Exception(new_ir)
    return new_ir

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

def run_mlir_opt(module_str) -> str:
    unregistered = "--allow-unregistered-dialect"
    generic = "--mlir-print-op-generic"
    cf_to_scf = "--lift-cf-to-scf"
    canon = "--canonicalize=region-simplify=aggressive"
    licm = "--loop-invariant-code-motion"
    lish = "--loop-invariant-subset-hoisting"
    cfs = "--control-flow-sink"
    func_to_llvm = "--convert-func-to-llvm"

    cmd = (f"{MLIR_OPT_PATH}", unregistered, generic, canon, "--sroa", cf_to_scf, canon, "--sccp", licm, lish, "--cse", cfs, func_to_llvm)
    cmd_out = subprocess.run(cmd, capture_output=True, text=True, input=module_str)
    if cmd_out.returncode != 0: raise Exception(cmd_out.stderr)
    #with open("liveness_log.txt", "w") as outfile: outfile.write(cmd_out.stderr)
    module_str = cmd_out.stdout
    
    module_str = module_str.replace("placeholder", "llvm.mlir")
    stringio = StringIO()
    Printer(stringio).print(module_str)
    module_str = stringio.getvalue()
    return module_str

def add_compiler_args(parser):
    parser.add_argument('input_file_path', help='The input file which will be compiled')
    parser.add_argument('-o','--output','--out', dest='output_path', help='The output file produced by the compilation')
    parser.add_argument('--build-dir', dest='build_dir', help='The build directory which will store intermediate results of the compilation')
    parser.add_argument('--debug', dest='debug_mode', action='store_true', help='Compile in debug mode')
    parser.add_argument('--no-timings', dest='no_timings', action='store_true', help='Do not print timings for the compilation stages')
    parser.add_argument('--dependencies', dest='show_dependencies', action='store_true', help='Print the dependency graph of imported files')
    parser.add_argument('--backend', choices=("region", "bump", "gc"), default="region", help='Select the allocation backend')
    parser.add_argument('--target', help='Select the LLVM target triple')

if __name__ == "__main__":
    compiler_parser = argparse.ArgumentParser(description='The PaulTalk compiler')
    add_compiler_args(compiler_parser)
    args = compiler_parser.parse_args()
    compiler_args = (
        args.input_file_path,
        args.output_path,
        args.build_dir,
        args.debug_mode,
        not args.no_timings,
        args.show_dependencies,
        args.backend,
        args.target,
    )
    compiler_driver_main(*compiler_args)
