"""Link a second frontend from the first frontend's exact inputs and its replacements."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter

from compiler.bootstrap.build_inputs import digest
from compiler.bootstrap.dev_build import DevelopmentBuild, check_sources
from frontend_inputs import import_catalog
from ptalk_compile import BuildDirectory, LLC_PATH, OPT_PATH, STDLIB_PATH, OptimizationSettings, frontend_environment


def build_optimized_object(job, source):
    bitcode = job.build.dir / "optimized-stage.bc"
    release = OptimizationSettings(debug_mode=False)
    flags = [*release.inlining.split(), *release.devirt.split()]
    opt = [OPT_PATH, "-passes=default<O3>", "--disable-tail-calls", "--attributor-enable=none", *flags]
    subprocess.run([*opt, source, "-o", bitcode], check=True)
    options = [option for option in job.settings.llc_options if not option.startswith("-O=")]
    command = [LLC_PATH, "-filetype=obj", *options, "-O=2", "-mtriple="+job.target.triple, *job.target.llc_options]
    subprocess.run([*command, bitcode, "-o", job.obj_path], check=True)


class NativeStage(DevelopmentBuild):
    optimize_image = False

    def run_llc(self, ir):
        if not self.optimize_image: return super().run_llc(ir)
        self.record_time("before_llc")
        build_optimized_object(self, self.build.out_optimized)
        self.record_time("after_llc")

    def run_typeflow(self, ast):
        # PaulTalk checks replacement bodies. The build receipt covers the bodies we reuse.
        self.resolve_graph(ast)
        self.repository.validate_module_ids([self.input.path, *self.dependencies.selected_list(self.target)])
        self.record_time("after_typeflow")

    def build_against(self, executable, replacements):
        host = BuildDirectory(self.build.root, self.settings.debug_mode, executable)
        self.baseline = json.loads((host.dir / "bootstrap.json").read_bytes())
        if digest(executable.read_bytes()) != self.baseline["executable"]:
            raise ValueError("Development frontend differs from its build receipt")
        self.references = {}
        self.emitted = {}
        start = perf_counter()
        self.run(module_frontends=replacements, verify_frontend=True)
        self.build_seconds = perf_counter() - start
        self.check_reproduction()
        return self.references

    def compile_group(self, paths, frontend, environment):
        self.batch(paths, frontend, environment(frontend), self.accept_external)

    def accept_external(self, path, mlir):
        super().accept_external(path, mlir)
        self.emitted[path] = digest(mlir)

    def check_reproduction(self):
        env = frontend_environment(self.build.root, self.output_path)
        start = perf_counter()
        self.batch(self.emitted, self.output_path, env, self.compare_module)
        check_sources(self.hashes)
        self.reproduction_seconds = perf_counter() - start

    def compare_module(self, path, mlir):
        if digest(mlir) != self.emitted[path]: raise ValueError(f"Stage emitted different MLIR for {path}")

    def batch(self, paths, frontend, env, accept):
        if not paths: return
        with tempfile.TemporaryDirectory(dir=self.build.dir) as directory:
            root = Path(directory).resolve()
            self.write_catalog(root)
            outputs = {p:root / f"{i}.mlir" for i,p in enumerate(paths)}
            self.run_workers(frontend, env, root, outputs)
            for path, output in outputs.items(): accept(path, output.read_bytes())

    def write_catalog(self, root):
        entry = self.input.path
        catalog = ["--origin", self.repository.module_id(entry), entry]
        catalog.extend(import_catalog(self.repository, entry, self.target, {entry}, STDLIB_PATH / "builtins.ptalk"))
        self.write_packet(root / "imports", catalog)

    def run_workers(self, frontend, env, root, outputs, catalog=None):
        catalog = catalog or root / "imports"
        origins = {}
        words = iter(catalog.read_bytes().decode().split("\0"))
        for flag in words:
            if flag != "--origin": break
            name, path = next(words), Path(next(words))
            origins[path] = name
        missing = outputs.keys() - origins.keys()
        if missing: raise ValueError(f"Missing sources in {catalog}: {sorted(map(str, missing))}")
        paths = sorted(outputs, key=lambda path: -path.stat().st_size)
        count = min(4, len(outputs))
        commands = []
        for i in range(count):
            group = paths[i::count]
            manifest = root / f"modules-{i}"
            rows = ([origins[p], "--main" if p == self.input.path else "module", outputs[p]] for p in group)
            self.write_packet(manifest, (word for row in rows for word in row))
            commands.append([frontend, "--project", catalog, manifest])
        with ThreadPoolExecutor(count) as pool:
            futures = [pool.submit(self.run_worker, command, env, i) for i, command in enumerate(commands)]
        for future in futures: future.result()

    def run_worker(self, command, env, index):
        directory = env.get("PTALK_DECL_CACHE")
        if directory:
            base = Path(directory)
            key = digest(f"{base.name}\0{self.output_path}\0{index}".encode())
            cache = base.with_name(key)
            cache.mkdir(parents=True, exist_ok=True)
            env = dict(env, PTALK_DECL_CACHE=str(cache))
        subprocess.run(command, env=env, check=True)

    @staticmethod
    def write_packet(path, words):
        path.write_bytes("\0".join(map(str, words)).encode())

    def lower_all(self, own_ast, module_frontends=()):
        selected = {self.input.path, *self.dependencies.selected_list(self.target)}
        records = self.baseline["modules"]
        if selected != set(map(Path, records)) or not self.restore(self.baseline):
            raise ValueError("Development frontend imports or compiler settings changed")
        for path in selected:
            record = records[str(path)]
            artifact = Path(record["artifact"])
            current = self.hashes[path] == record["source"] and artifact.is_file()
            if not current: raise ValueError(f"Development frontend input changed: {path}")
            self.references[path] = artifact
            self.dependencies.source(path).artifact = artifact
        count = len(module_frontends)
        print(f"Stage: {count} PaulTalk replacements, {len(selected) - count} unchanged native modules.", flush=True)
        self.compile_replacements(module_frontends)
        check_sources(self.hashes)
