"""File locations and target-selected import edges supplied to an external frontend."""

from itertools import product

from AST import EntityImportTarget


def selections(stmt):
    if stmt.selections:
        for item in stmt.selections:
            yield item.name, item.local if item.local != item.name else ""
        return
    member = stmt.target.entity_name if isinstance(stmt.target, EntityImportTarget) else ""
    yield member, stmt.rename or ""


def bindings(program, repository):
    prelude = repository.implicit_core(program)
    if prelude:
        for module in repository.module_targets(prelude): yield "", module, "", ""
    for stmt in program.namespace.imports():
        name = stmt.qualified_name.text()
        modules = repository.module_targets(stmt.target)
        for module, (member, alias) in product(modules, selections(stmt)):
            yield name, module, member, alias


def import_catalog(repository, source, target, direct, builtins):
    files = {builtins}
    edges = []
    seen = set()
    pending = [source]
    while pending:
        path = pending.pop()
        if path in seen: continue
        seen.add(path)
        owner = str(repository.module_id(path))
        program, _ = repository.import_programs[path]
        for spelling, module, member, alias in bindings(program, repository):
            selected = module.sources.select(target)
            files.add(selected)
            pending.append(selected)
            edges.extend(["--binding", owner, spelling, str(repository.module_id(selected)), member, alias])
    locations = [part for path in sorted(files.difference(direct)) for part in ("--origin", str(repository.module_id(path)), path)]
    return [*locations, *edges]
