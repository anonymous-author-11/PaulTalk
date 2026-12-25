"""Routine-level native builds of the bootstrap frontend, with a private cache for edits."""

import json
import os
import tempfile
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from dataclasses import asdict, dataclass
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from filelock import FileLock

from AST import AST, ClassDef
from cache_files import read_cache, write_cache
from compiler.bootstrap.build_inputs import ModuleInputs, Pieces, digest, import_header
from compiler.bootstrap.checked_edit import equivalent_interface
from graph_utils import DiGraph
from import_resolution import resolve_import_target
from mlir_api import library_path
from parser import CSTTransformer, parse_tree
from qualified_names import SYMBOL_NAMING_VERSION
from ptalk_compile import (
    CODEGEN_VERSION, COMPILER_LOCK, LLVM_LINK_PATH, MAIN_CODEGEN_VERSION, OPT_PATH, CompilationJob,
    add_source_directories, module_codegen_stamp, run_checked,
)


def save_reads(artifact, reads):
    write_cache(artifact.with_suffix(".reads.json"), json.dumps(sorted(map(str, reads))).encode())


def check_sources(sources):
    for path, expected in sources.items():
        if digest(path.read_bytes()) != expected: raise RuntimeError(f"Source changed during compilation: {path}; rerun the build")


def merge_reads(output, parts):
    records = [part.with_suffix(".reads.json") for part in parts]
    if all(record.is_file() for record in records): save_reads(output, {p for record in records for p in json.loads(record.read_bytes())})


def run_workers(work, previous):
    def prior_size(build):
        prior = Path(previous.get(str(build.path), {}).get("artifact", build.path))
        return prior.stat().st_size if prior.is_file() else 0

    remaining = {build.path:build for build in sorted(work, key=prior_size, reverse=True)}
    # A worker checks its source independently. Mutually importing modules
    # can start together, but don't start callers of a failed dependency.
    needs = {p:{q for q in remaining.keys() & b.sources.keys() if p not in remaining[q].sources} for p, b in remaining.items()}
    workers = min(len(work), os.cpu_count() or 1, 4)
    active = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        while remaining or active:
            ready = [p for p in remaining if not needs[p]]
            active.update({pool.submit(remaining.pop(p).run): p for p in ready[:workers - len(active)]})
            if not active: raise RuntimeError("No buildable dependency group")
            finish_workers(active, needs)


def finish_workers(active, needs):
    finished, _ = wait(active, return_when=FIRST_COMPLETED)
    for future in finished:
        path = active.pop(future)
        if future.exception() is not None: print(f"Failed compiling {path}: {future.exception()}", flush=True)
        future.result()
        for deps in needs.values(): deps.discard(path)


@dataclass
class ModuleBuild:
    path: Path
    artifact: Path
    entry: Path
    scratch: Path
    debug: bool
    target: str
    backend: str
    sources: dict[Path, str]

    def run(self):
        start = perf_counter()
        name = self.path.relative_to(self.entry.parent).as_posix() if self.path.is_relative_to(self.entry.parent) else self.path.name
        print(f"Compiling {name}", flush=True)
        self.artifact.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.scratch) as directory:
            root = Path(directory)
            output = root / "main.exe" if self.path == self.entry else None
            job = CompilationJob(self.path, output, root, self.debug, False, backend=self.backend, target=self.target)
            add_source_directories(self.entry)
            ast = job.run_parse()
            module = job.run_codegen(ast)
            extra = ast.global_scope.comp_unit.dependency_graph.descendants(self.path).difference(self.sources)
            if extra: raise RuntimeError(f"Unplanned imports compiling {self.path}: {sorted(map(str, extra))}")
            ir = job.lower_modules([module])
            pending = job.input.pending_bc
            pending.parent.mkdir(parents=True, exist_ok=True)
            if job.pre_link_opt(job.input, ir).wait(): raise RuntimeError(f"Pre-link failed for {self.path}")
            check_sources(self.sources)
            save_reads(self.artifact, ast.body_inputs())
            pending.replace(self.artifact)
        print(f"Built {name} ({perf_counter() - start:.1f}s)", flush=True)


class CompilerImage(CompilationJob):
    @staticmethod
    def link_inputs():
        path = library_path()
        if os.name == "nt": return [path.with_suffix(".lib")]
        return [path]


class DevelopmentBuild(CompilerImage):
    debug_passes = "always-inline,function(sroa,early-cse,simplifycfg)"

    def build_frontend(self, fresh=False, prepare=None, plan=False, checked_edit=None):
        start = perf_counter()
        self.cache = self.build.dir / "bootstrap"
        self.cache.mkdir(exist_ok=True)
        self.checked_edit = Path(checked_edit).resolve() if checked_edit else None
        with COMPILER_LOCK, FileLock(self.output_path.with_suffix(".compile.lock")):
            self.develop(fresh, prepare, plan)
        if not plan: print(f"Development frontend ready ({perf_counter() - start:.1f}s).", flush=True)
        return self.output_path

    def scan_inputs(self, paths, selected, previous):
        project = self.input.path.parent
        self.hashes = {p:digest(p.read_bytes()) for p in paths}
        self.pieces = {}
        for path in selected:
            if not path.is_relative_to(project) or path == self.input.path: continue
            old = previous.get(str(path), {})
            cached = old.get("layout") if old.get("source") == self.hashes[path] else None
            layout = Pieces(**cached) if cached and "declarations" in cached else Pieces.read(path)
            if layout.eligible: self.pieces[path] = layout
        self.headers = {}
        for path in paths:
            old = previous.get(str(path), {})
            if not path.is_relative_to(project): self.headers[path] = self.hashes[path]
            elif old.get("source") == self.hashes[path] and "header" in old: self.headers[path] = old["header"]
            else: self.headers[path] = import_header(path)
        graph_inputs = [(str(p), str(self.repository.module_id(p)), self.headers[p]) for p in sorted(paths)]
        config = ["module-inputs-v1", self.target.triple, self.backend, self.settings.debug_mode, str(self.input.path)]
        self.config = digest(SYMBOL_NAMING_VERSION + CODEGEN_VERSION + MAIN_CODEGEN_VERSION + json.dumps(config).encode())
        return digest(json.dumps([self.config, graph_inputs]).encode())

    def visibility(self, path):
        if path not in self.pieces: return self.hashes[path]
        return self.pieces[path].interface

    def requests(self, paths):
        names = {}
        for path in paths:
            parts = names.setdefault(str(path.parent), {("core",)})
            reader = CSTTransformer(path)
            imports = parse_tree(path).find_data("import_item")
            parts.update(reader.transform(imp.children[0]).parts for imp in imports)
        return {directory:sorted(values) for directory, values in names.items()}

    def bindings(self, requests):
        bindings = []
        imports = ((parent, name) for parent, names in requests.items() for name in names)
        for parent, name in sorted(imports):
            owner = Path(parent) / "index.ptalk"
            target = resolve_import_target(tuple(name), owner, owner)
            files = sorted(map(str, self.repository.target_source_paths(target)))
            bindings.append([parent, name, type(target).__name__, str(target.path), files])
        return digest(json.dumps(bindings).encode())

    def restore(self, state):
        edges = state.get("edges", {})
        if not edges or not all(Path(p).is_file() for p in edges): return False
        selected = list(map(Path, state["selected"]))
        if selected[-1] != self.input.path: return False
        key = self.scan_inputs(list(map(Path, edges)), selected, state["modules"])
        if key != state.get("graph_key"): return False
        if self.bindings(state["imports"]) != state["bindings"]: return False
        self.dependencies.graph = DiGraph()
        for name, children in edges.items():
            path = Path(name)
            self.dependencies.graph.add_node(path)
            for child in children: self.dependencies.graph.add_edge(path, Path(child))
        self.dependencies.input_path = self.input.path
        self.dependencies.main = self.input.path
        return True

    def graph_state(self, key):
        graph = self.dependencies.graph
        nodes = graph.topological_sort()
        imports = self.requests(nodes)
        edges = {str(p):sorted(map(str, graph.successors(p))) for p in nodes}
        return dict(graph_key=key, imports=imports, bindings=self.bindings(imports), edges=edges)

    def resolve_graph(self, ast=None):
        if ast is None: ast = self.run_parse()
        scope = ast.global_scope
        scope.comp_unit.dependency_graph.add_node(self.input.path)
        ast.root.name_resolution(scope)
        ast.root.namespace.export_surface(scope)
        self.dependencies.graph = scope.comp_unit.dependency_graph
        self.dependencies.input_path = self.input.path
        self.dependencies.main = scope.comp_unit.main

    def module_inputs(self, generation, interfaces=None):
        graph = self.dependencies.graph
        identities = {p:str(self.repository.module_id(p)) for p in graph.topological_sort()}
        strict = {p:self.visibility(p) for p in identities}
        if interfaces: strict.update(interfaces)
        declarations = strict | {p:layout.declarations for p, layout in self.pieces.items()}
        return ModuleInputs(graph, self.config, generation, identities, strict, declarations, module_codegen_stamp)

    def named_module(self, paths, name):
        matches = [p for p in paths if name in (p.stem, str(self.repository.module_id(p)))]
        if len(matches) != 1: raise ValueError(f"Expected one module for '{name}', found {matches}")
        return matches[0]

    def develop(self, fresh, prepare, plan):
        add_source_directories(self.input.path)
        receipt = self.build.dir / "bootstrap.json"
        state = json.loads(receipt.read_bytes()) if receipt.is_file() else {}
        previous = state.get("modules", {})
        old_executable = state.get("executable")
        restored = not fresh and self.restore(state)
        if not restored: self.resolve_graph()
        paths = [*self.dependencies.selected_list(self.target), self.input.path]
        self.repository.validate_module_ids(paths)
        if isinstance(plan, str):
            owner = self.named_module(paths, plan)
            users = self.dependencies.graph.ancestors(owner) | {owner}
            names = [str(self.repository.module_id(p)) for p in paths if p in users]
            print(f"Declaration change to {plan}, with imports unchanged: {len(names)} modules. " + ", ".join(names))
            return
        self.receipts = {p:digest(read_cache(self.dependencies.source(p).hash_file) or b"") for p in paths}
        if not restored:
            key = self.scan_inputs(self.dependencies.graph.topological_sort(), paths, previous)
        if prepare: prepare = self.named_module(self.pieces, prepare)
        generation = state.get("generation", "")
        if not restored:
            rebound = state and self.environment_changed(state)
            state = self.graph_state(key)
            # A failed build leaves the previous receipt in place. The same
            # binding change must select the same completed workers on retry.
            if rebound: generation = digest(json.dumps([generation, state["bindings"]]).encode())
        if fresh: generation = uuid4().hex
        inputs = self.module_inputs(generation)
        modules = self.build_modules(paths, previous, inputs, prepare, plan)
        if plan: return
        check_sources(self.hashes)
        executable = digest(self.output_path.read_bytes()) if self.output_path.is_file() else None
        runtime = [digest(path.read_bytes()) for path in self.runtime_paths()]
        changed = any(previous.get(p, {}).get(key) != item[key] for p, item in modules.items() for key in ("artifact", "inputs"))
        relink = runtime != state.get("runtime") or self.debug_passes != state.get("debug_passes")
        if fresh or changed or set(modules) != set(previous) or executable != old_executable or relink:
            self.llvm_link()
            ir = self.run_lto()
            self.run_llc(ir)
            self.run_lld()
            executable = digest(self.output_path.read_bytes())
        state.update(modules=modules, executable=executable, runtime=runtime, debug_passes=self.debug_passes)
        state.update(generation=generation, selected=list(map(str, paths)))
        write_cache(receipt, json.dumps(state).encode())

    def build_modules(self, paths, previous, inputs, prepare, plan):
        work = []
        pieces = []
        prior = equivalent_interface(self, self.checked_edit, previous, inputs.generation) if self.checked_edit else inputs
        keys = {p:inputs.key(p) for p in paths}
        for path in paths:
            src = self.dependencies.source(path)
            src.add_dependencies(self.dependencies)
            item = previous.get(str(path), {})
            same_inputs = item.get("inputs") == keys[path]
            verified = "reads" in item and item["checked"] == prior.key(path, item["reads"])
            if path != prepare and self.reuse(src, item, same_inputs or verified, keys[path]): continue
            if self.checked_edit and path != self.checked_edit: raise ValueError(f"Also requires rebuilding {path}")
            if path == prepare or (same_inputs and path in self.pieces): pieces.append(path)
            else: work.append(self.worker(src))
        if work or pieces or plan:
            names = ", ".join(str(self.repository.module_id(p)) for p in [*(b.path for b in work), *pieces])
            reused = len(paths) - len(work) - len(pieces)
            print(f"Frontend: {len(work)} whole, {len(pieces)} partitioned, {reused} reused. {names}", flush=True)
        if plan: return
        for path in pieces:
            src = self.dependencies.source(path)
            src.artifact = self.compile_pieces(src, self.pieces[path], keys[path])
        if work: run_workers(work, previous)
        return {str(p):self.module_record(p, keys[p], inputs) for p in paths}

    def reuse(self, src, item, matches, key):
        path = src.path
        if matches and item["source"] == self.hashes[path] and Path(item["artifact"]).is_file():
            if item.get("receipt") == self.receipts[path] or not src.already_perfect(): src.artifact = Path(item["artifact"])
            return True
        if src.already_perfect(): return True
        src.artifact = self.artifact(key, path.stem, self.hashes[path])
        return src.artifact.is_file()

    def worker(self, src):
        sources = {p:self.hashes[p] for p in self.dependencies.graph.descendants(src.path) | {src.path}}
        debug = self.settings.debug_mode
        return ModuleBuild(src.path, src.bc_file, self.input.path, self.build.root, debug, self.target.triple, self.backend, sources)

    def module_record(self, path, key, inputs):
        bc = self.dependencies.source(path).bc_file
        record = dict(source=self.hashes[path], artifact=str(bc), inputs=key, header=self.headers[path], receipt=self.receipts[path])
        if path in self.pieces: record["layout"] = asdict(self.pieces[path])
        stamp = bc.with_suffix(".reads.json")
        if bc.is_relative_to(self.cache) and stamp.is_file():
            reads = json.loads(stamp.read_bytes())
            record.update(reads=reads, checked=inputs.key(path, reads))
        return record

    def environment_changed(self, state):
        if any(not Path(path).is_file() for path in state["edges"]): return True
        return self.bindings(state["imports"]) != state["bindings"]

    def artifact(self, key, name, version):
        return self.cache / (digest(json.dumps([key, name, version]).encode()) + ".bc")

    def compile_pieces(self, src, layout, key):
        plan = dict(layout.functions)
        plan[".classes"] = layout.rest
        objects = []
        for name, version in plan.items():
            part = self.artifact(key, "routine:" + name, version)
            if not part.is_file(): self.emit_piece(src, name, part)
            objects.append(part)
        merged = self.artifact(key, "merged", plan)
        if not merged.is_file():
            ir = run_checked((LLVM_LINK_PATH, "-S", *objects, "-o", "-"))
            src.pending_bc.parent.mkdir(parents=True, exist_ok=True)
            if self.pre_link_opt(src, ir).wait(): raise RuntimeError(f"Pre-link failed for {src.path}")
            merge_reads(merged, objects)
            src.pending_bc.replace(merged)
        return merged

    def emit_piece(self, src, name, part):
        job = CompilationJob(src, timings=False)
        root = CSTTransformer(src.path).transform(parse_tree(src.path))
        members = {stmt.name for stmt in root.namespace.statements_of(ClassDef)} if name == ".classes" else {name}
        ast = AST(root, job.repository, members)
        print(f"Compiling {src.path.stem}:{name}", flush=True)
        module = job.run_codegen(ast)
        ir = self.lower_modules([module])
        with tempfile.TemporaryDirectory(dir=part.parent) as temporary:
            output = Path(temporary) / "part.bc"
            run_checked((OPT_PATH, "-o", output), input_text=ir)
            check_sources({p:self.hashes[p] for p in [src.path, *src.dependencies]})
            save_reads(part, ast.body_inputs())
            output.replace(part)
