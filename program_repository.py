from dataclasses import dataclass
from pathlib import Path

from AST import DEFAULT_HANDLERS, DEFAULT_YIELD_TYPE, Class, FileImportTarget, FolderImportTarget, FunctionDecl
from export_surface import AliasDecl, ExportSurface, ResolvedAliasExport, ResolvedClassExport, ResolvedFunctionExport
from hi import Buffer, Coro, Coroutine, FatPtr, Function, Intersection, NoneAttr, Tuple, Union
from import_resolution import resolve_import_target
from module_identity import ModuleIdentityResolver
from qualified_names import logical_module_path
from scope import Scope
from variants import ModuleSources, Variants

CORE_PRELUDE = ("core",)

@dataclass
class ImplicitImport:
    info: object


class ProgramRepository:

    def __init__(self, parse_file, module_declaration):
        self.parse_file = parse_file
        self.import_programs = {}
        self.import_surfaces = {}
        self.core_closures = {}
        self.type_uses = set()
        self.implicit_types = None
        self.identities = ModuleIdentityResolver(module_declaration)

    def module_id(self, path):
        return self.identities.resolve(path)

    def core_prelude_target(self, node_info):
        return resolve_import_target(CORE_PRELUDE, node_info.filepath, node_info)

    def folder_targets(self, folder_path: Path):
        index_sources = ModuleSources.discover(folder_path, "index")
        if index_sources: return (FileImportTarget(index_sources),)
        paths = (logical_module_path(path) for path in folder_path.glob("*.ptalk"))
        logical_paths = sorted(set(paths), key=str)
        return tuple(FileImportTarget(ModuleSources.discover(path.parent, path.stem)) for path in logical_paths)

    def folder_source_paths(self, folder_path: Path):
        return [path for target in self.folder_targets(folder_path) for path in target.sources.paths]

    def module_targets(self, target):
        if isinstance(target, FolderImportTarget): return self.folder_targets(target.path)
        return [target]

    def target_source_paths(self, target):
        return [path for module in self.module_targets(target) for path in module.sources.paths]

    def import_closure(self, target):
        seen = set()
        pending = self.target_source_paths(target)
        while pending:
            path = pending.pop()
            if path in seen: continue
            seen.add(path)
            program = self.parse_file(path)
            for imp in program.namespace.imports():
                pending.extend(self.target_source_paths(imp.target))
        return seen

    def core_closure(self, target):
        if target not in self.core_closures:
            self.core_closures[target] = self.import_closure(target)
        return self.core_closures[target]

    def implicit_core(self, program):
        target = self.core_prelude_target(program.info)
        if program.info.filepath not in self.core_closure(target): return target
        return None

    def core_prelude_surface(self, comp_unit, node_info, target):
        scope = Scope()
        scope.adopt_compilation_unit(comp_unit)
        return target.compute_surface(ImplicitImport(node_info), scope, False)

    def add_core_prelude(self, scope, program):
        target = self.implicit_core(program)
        if target is None: return
        surface = self.core_prelude_surface(scope.comp_unit, program.info, target)
        scope.add_surface(surface, program.namespace.local_names())

    def codegen_core_prelude_interfaces(self, scope, program):
        target = self.implicit_core(program)
        if target is None: return
        surface = self.core_prelude_surface(scope.comp_unit, program.info, target)
        self.codegen_surface_interfaces(scope, surface)

    def codegen_surface_interfaces(self, scope, surface):
        for path in self.interface_paths(surface):
            # A re-export can lead back to this module. A forward declaration
            # would mark its own definitions as already emitted.
            if path == scope.comp_unit.source: continue
            program, sandbox_scope = self.load_program_context(scope.comp_unit, path)
            sandbox = Scope()
            sandbox.adopt_compilation_unit(scope.comp_unit)
            sandbox.type_env = sandbox_scope.type_env
            sandbox.type_env.comp_unit = scope.comp_unit
            program.interface_codegen(sandbox)
            scope.merge_ops(sandbox)

    def remember_program(self, program, scope):
        program.bind_module_id(self.module_id(program.info.filepath))
        self.import_programs[program.info.filepath] = (program, scope)

    def validate_module_ids(self, paths):
        modules = {}
        for path in paths:
            logical_path = logical_module_path(path)
            module_id = self.module_id(logical_path)
            previous = modules.setdefault(module_id, logical_path)
            if previous == logical_path: continue
            message = f"Modules {previous} and {logical_path} both resolve to module ID {module_id}. "
            message += "Add or change a module declaration in an ancestor index.ptalk file."
            raise Exception(message)

    def load_program_context(self, comp_unit, filepath: Path):
        if filepath in self.import_programs:
            return self.import_programs[filepath]
        resolved_path = self.source_path(filepath)
        if resolved_path in self.import_programs:
            return self.import_programs[resolved_path]
        sandbox = Scope()
        sandbox.adopt_compilation_unit(comp_unit)
        program = self.parse_file(resolved_path)
        self.remember_program(program, sandbox)
        program.name_resolution(sandbox)
        return program, sandbox

    @staticmethod
    def source_path(filepath):
        resolved_path = filepath.resolve()
        if resolved_path.is_file(): return resolved_path
        sources = ModuleSources.discover(resolved_path.parent, resolved_path.stem)
        return sources.paths[0] if sources else resolved_path

    def current_program_context(self, comp_unit, node_info=None, current_path=None):
        path = current_path or (node_info.filepath if node_info else None)
        if not path:
            raise Exception(f"{node_info}: No program context is available for qualified lookup.")
        return self.load_program_context(comp_unit, path)

    def resolve_surface_name(self, node_info, surface, owner, name):
        matches = list(set(surface.matches(name)))
        if len(matches) == 1: return matches[0]
        if len(matches) == 0: raise Exception(f"{node_info}: {owner} has no exported entity named {name}.")
        raise Exception(f"{node_info}: {name} is ambiguous in {owner}.")

    def resolve_exportable_symbol(self, scope, node_info, name):
        matches = []
        if name in scope.classes:
            cls = scope.get_class(node_info, FatPtr.basic(name))
            matches.append(ResolvedClassExport(logical_module_path(cls.info.filepath), cls))
        if name in scope.functions:
            fn = scope.get_function(node_info, name)
            matches.append(ResolvedFunctionExport(logical_module_path(fn.info.filepath), fn))
        if name in scope.type_env.declared_aliases:
            path, meaning = scope.type_env.get_declared_alias_definition(node_info, name)
            matches.append(ResolvedAliasExport(logical_module_path(path), name, meaning))
        if len(matches) == 0:
            raise Exception(f"{node_info}: {name} is not visible here and cannot be exported.")
        if len(matches) > 1:
            raise Exception(f"{node_info}: {name} is ambiguous and cannot be exported without qualification.")
        return matches[0]

    def resolve_qualified_import(self, comp_unit, node_info, parts, current_path=None, allow_exact=False, required=True):
        program, _ = self.current_program_context(comp_unit, node_info, current_path)
        end = len(parts) if allow_exact else len(parts) - 1
        prefixes = {parts[:i] for i in range(1, end + 1)}
        matches = [imp for imp in program.namespace.imports() if imp.namespace in prefixes]
        if len(matches) == 0:
            if not required: return None, ()
            raise Exception(f"{node_info}: {'.'.join(parts[:-1])} is not an imported namespace here.")
        longest = max(len(imp.namespace) for imp in matches)
        matches = [imp for imp in matches if len(imp.namespace) == longest]
        if len({imp.target for imp in matches}) > 1:
            raise Exception(f"{node_info}: {'.'.join(parts[:-1])} is ambiguous as an imported namespace here.")
        return matches[0], parts[longest:]

    def imported_prefix_len(self, comp_unit, node_info, parts):
        import_stmt, _ = self.resolve_qualified_import(comp_unit, node_info, parts, allow_exact=True, required=False)
        if not import_stmt:
            return 0
        return len(import_stmt.namespace)

    def resolve_qualified_exportable_symbol(self, comp_unit, scope, node_info, parts, current_path=None):
        if len(parts) == 1:
            return self.resolve_exportable_symbol(scope, node_info, parts[0])
        import_stmt, remainder = self.resolve_qualified_import(comp_unit, node_info, parts, current_path)
        return import_stmt.target.resolve_namespace(comp_unit, node_info, remainder)

    def resolve_in_module_namespace(self, comp_unit, node_info, target, parts):
        path = target.path
        if len(parts) != 1:
            raise Exception(f"{node_info}: File namespace {path.stem} has no exported entity named {parts[0]}.")
        surface = self.module_export_surface(comp_unit, target)
        return self.resolve_surface_name(node_info, surface, f"File namespace {path.stem}", parts[0])

    def resolve_in_folder_namespace(self, comp_unit, node_info, folder_path, parts):
        if len(parts) != 1:
            raise Exception(f"{node_info}: Folder namespace {folder_path.name} has no exported entity named {parts[0]}.")
        surface = self.folder_export_surface(comp_unit, folder_path, node_info)
        return self.resolve_surface_name(node_info, surface, f"Folder namespace {folder_path.name}", parts[0])

    def qualified_type_export(self, comp_unit, node_info, typ):
        import_stmt, remainder = self.resolve_qualified_import(comp_unit, node_info, typ.qualified_parts, Path(typ.current_path.data))
        resolved = import_stmt.target.resolve_namespace(comp_unit, node_info, remainder)
        if isinstance(resolved, (ResolvedAliasExport, ResolvedClassExport)):
            return resolved
        raise Exception(f"{node_info}: {typ.text()} does not name a type.")

    def interface_paths(self, surface):
        paths = {cls.info.filepath for cls in surface.class_values()}
        paths.update(fn.info.filepath for fn in surface.function_values())
        for _, _, meaning in surface.alias_entries():
            paths.update(self.type_paths(meaning))
        return sorted(paths, key=str)

    def type_paths(self, typ):
        return {Path(item.path.data).resolve() for item in self.type_references(typ) if item.path != NoneAttr()}

    def type_references(self, typ):
        if isinstance(typ, AliasDecl): yield from self.type_references(typ.definition)
        if isinstance(typ, FatPtr):
            yield typ
            items = typ.type_params.data if typ.type_params != NoneAttr() else ()
        elif isinstance(typ, Buffer): items = (typ.elem_type,)
        elif isinstance(typ, Coro): items = (typ.input_type,)
        elif isinstance(typ, (Tuple, Union, Intersection)): items = typ.types.data
        elif isinstance(typ, (Function, Coroutine)):
            items = [typ.return_type, typ.yield_type, *typ.param_types.data]
            if isinstance(typ, Function): items.extend(typ.uses.data.values())
        else: return
        for item in items: yield from self.type_references(item)

    def check_type_use(self, comp_unit, info, typ):
        key = info.filepath, typ
        if key in self.type_uses: return
        references = list(self.type_references(typ))
        if not references: return
        program, scope = self.current_program_context(comp_unit, info)
        for item in references:
            declarations = scope.classes.get(item.cls.data, {})
            if item.path == NoneAttr() and declarations: continue
            if item.path != NoneAttr() and logical_module_path(Path(item.path.data)) in declarations: continue
            if self.imported_alias(scope, info, item): continue
            if self.imported_namespace(program, scope, item): continue
            if self.implicit_type(scope, item): continue
            origin = f" from {item.module.data}" if item.module != NoneAttr() else ""
            raise Exception(f"{info}: Type {item}{origin} in inferred type {typ} is not imported here.")
        self.type_uses.add(key)

    def imported_namespace(self, program, scope, typ):
        if typ.path == NoneAttr(): return False
        for imp in program.namespace.imports():
            if not imp.namespace: continue
            surface = imp.surface(scope, False)
            matches = surface.matches(typ.cls.data)
            if any(isinstance(item, ResolvedClassExport) and str(item.path) == typ.path.data for item in matches): return True
            if any(self.alias_matches(alias, typ) for _, _, alias in surface.alias_entries()): return True
        return False

    @staticmethod
    def alias_matches(alias, typ):
        meaning = alias.definition if isinstance(alias, AliasDecl) else alias
        return isinstance(meaning, FatPtr) and meaning.cls == typ.cls and meaning.path == typ.path

    def implicit_type(self, scope, typ):
        if self.implicit_types is None:
            defaults = (typ for handler in DEFAULT_HANDLERS.values() for typ in (handler.typ, handler.implementation))
            self.implicit_types = [scope.type_env.simplify(typ) for typ in defaults]
            self.implicit_types.extend(self.type_references(DEFAULT_YIELD_TYPE))
        return any(item.cls == typ.cls and item.path == typ.path for item in self.implicit_types)

    def imported_alias(self, scope, info, typ):
        aliases = (alias for meanings in scope.type_env.declared_aliases.values() for alias in meanings.values())
        for alias in aliases:
            if not self.alias_matches(alias, typ): continue
            if isinstance(alias, AliasDecl): alias.resolve(info)
            return True
        return False

    def file_export_surface(self, comp_unit, filepath: Path, import_info=None, export_dependency=True):
        resolved_path = filepath if filepath in self.import_programs else filepath.resolve()
        comp_unit.ensure_not_self_import(import_info, resolved_path)
        comp_unit.record_import_dependencies(import_info, [resolved_path], resolved_path, export_dependency)
        cache_key = ("file", resolved_path)
        if cache_key in self.import_surfaces:
            return self.import_surfaces[cache_key]
        program, sandbox = self.load_program_context(comp_unit, resolved_path)
        surface = self.program_surface(comp_unit, program, sandbox.type_env)
        self.import_surfaces[cache_key] = surface
        return surface

    def module_export_surface(self, comp_unit, target, import_info=None, export_dependency=True):
        paths = target.sources.paths
        for path in paths: comp_unit.ensure_not_self_import(import_info, path)
        comp_unit.record_import_dependencies(import_info, paths, target.path, export_dependency)
        cache_key = ("module", target.path)
        if cache_key in self.import_surfaces: return self.import_surfaces[cache_key]
        surfaces = Variants((path, self.file_export_surface(comp_unit, path, export_dependency=False)) for path in paths)
        surface = surfaces.canonical if len(surfaces) == 1 else self.merge_module_surfaces(surfaces)
        self.import_surfaces[cache_key] = surface
        return surface

    def merge_module_surfaces(self, surfaces):
        merged = ExportSurface()
        exports = surfaces.align(self.exports_by_entity)
        for entity in sorted(exports, key=lambda item: (str(item[0]), item[1])):
            origin, name = entity
            merged.add(self.variant_export(origin, name, exports[entity]))
        return merged

    @staticmethod
    def variant_export(origin, name, variants):
        canonical = variants.canonical
        if variants.all_same(): return canonical
        partial = variants.first_missing() is not None or any(item.partial for item in variants.present())
        if isinstance(canonical, ResolvedClassExport):
            return ResolvedClassExport(origin, Class.from_variants(variants), partial=partial)
        if isinstance(canonical, ResolvedFunctionExport):
            return ResolvedFunctionExport(origin, FunctionDecl(variants), canonical.binding, partial=partial)
        return ResolvedAliasExport(origin, name, AliasDecl(name, variants), partial=partial)

    @staticmethod
    def exports_by_entity(surface):
        result = {}
        for export in surface.values():
            key = logical_module_path(export.path), export.name()
            if key in result: raise Exception(f"Module exports {export.name()} more than once from {export.path.name}.")
            result[key] = export
        return result

    def folder_export_surface(self, comp_unit, folder_path: Path, import_info=None, export_dependency=True):
        resolved_folder = folder_path.resolve()
        targets = self.folder_targets(resolved_folder)
        source_paths = [path for target in targets for path in target.sources.paths]
        comp_unit.record_import_dependencies(import_info, source_paths, resolved_folder, export_dependency)
        cache_key = ("folder", resolved_folder)
        if cache_key in self.import_surfaces:
            return self.import_surfaces[cache_key]

        surface = ExportSurface()
        for target in targets:
            module = self.module_export_surface(comp_unit, target, export_dependency=False)
            surface.merge(module)
        surface.validate_kinds(import_info or resolved_folder.name, f"Folder namespace {resolved_folder.name}")
        self.import_surfaces[cache_key] = surface
        return surface

    def program_surface(self, comp_unit, program, type_env, raw=False):
        scope = Scope()
        scope.adopt_compilation_unit(comp_unit)
        scope.type_env = type_env
        scope.type_env.comp_unit = comp_unit
        if raw: return program.namespace.raw_visible_surface(scope)
        return program.namespace.export_surface(scope)
