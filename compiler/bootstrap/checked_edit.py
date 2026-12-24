"""Validate a body-only edit against the previous frontend's declaration cache."""

import json
import subprocess
import sys
from pathlib import Path

from AST import AST, AbstractMethodDef, ClassDef
from compiler.bootstrap.build_inputs import Pieces, digest
from parser import CSTTransformer, module_declaration, parse, parser
from program_repository import ProgramRepository
from ptalk_compile import add_source_directories


def check_constructions(path, source):
    root = CSTTransformer(path).transform(parser.parse(source.decode("utf-8-sig").replace("\r\n", "\n")))
    ast = AST(root, ProgramRepository(parse, module_declaration))
    ast.typeflow()
    checked = ast.global_scope.comp_unit.constructions
    for cls in root.namespace.statements_of(ClassDef):
        for method in cls.method_definitions:
            if isinstance(method, AbstractMethodDef) or not method.may_construct: continue
            if method not in checked: raise ValueError(f"Unchecked method: {cls.name}.{method.name}")
            if checked[method]: raise ValueError(f"Inherited construction in {cls.name}.{method.name}")
    return sorted(map(str, ast.body_inputs()))


def previous_source(directory, checksum):
    for file in directory.glob("*.decl"):
        # The declaration cache stores the original source followed by its same-size header.
        with file.open("rb") as stream: source = stream.read(file.stat().st_size // 2)
        if digest(source) == checksum: return source
    raise ValueError("No exact previous source in the host's declaration cache")


def equivalent_interface(job, path, previous, generation):
    old = previous.get(str(path), {})
    if "layout" not in old or path not in job.pieces: raise ValueError(f"No checked module layout for {path}")
    layout = Pieces(**old["layout"])
    if job.pieces[path].declarations != layout.declarations: raise ValueError("Declarations or initializers changed")
    if any(job.hashes[Path(key)] != record["source"] for key, record in previous.items() if Path(key) != path):
        raise ValueError("Expected exactly one modified source")
    prior = job.module_inputs(generation, {path:layout.interface})
    if prior.key(path) != old["inputs"]: raise ValueError("Dependency inputs or compiler settings changed")
    current = path.read_bytes()
    if digest(current) != job.hashes[path]: raise ValueError(f"Source changed during validation: {path}")
    if job.hashes[path] == old["source"]: return prior
    executable = digest(job.output_path.read_bytes())
    directory = job.build.root / "frontend_declarations" / executable
    original = previous_source(directory, old["source"])
    command = [sys.executable, "-m", "compiler.bootstrap.checked_edit", str(job.input.path), str(path)]
    # Each revision needs its own parser and typechecking state.
    reads = [json.loads(subprocess.check_output(command, input=source)) for source in (original, current)]
    if reads[0] != reads[1]: raise ValueError("The edit changes which inherited bodies were checked")
    print(f"{path.name}: same declarations; neither version imposes inherited construction requirements.", flush=True)
    return prior


if __name__ == "__main__":
    add_source_directories(Path(sys.argv[1]))
    print(json.dumps(check_constructions(Path(sys.argv[2]), sys.stdin.buffer.read())))
