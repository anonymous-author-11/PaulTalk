"""
This module defines the Abstract Syntax Tree (AST) structure for the compiler.
It includes classes for representing various language constructs and provides
methods for type checking and code generation.
"""

from dataclasses import dataclass, field, fields, replace
from enum import Flag, auto
from typing import List, Optional
from conformance import BehaviorSlot, ClassContract, FieldSlot, FunctionContract, MethodContract, MethodSlot, RegionSlot
from type_bounds import Bound, check_variance
from type_codegen import type_comparison
from export_surface import ExportSurface, ResolvedAliasExport, ResolvedClassExport, ResolvedFunctionExport
from hi import *
from mid import *
import hi
import mid
from utils import *
from scope import (
    Scope, Handler, LocalHandler, ScopedName, Constraints, TypeEnvironment, ScopeExit, PointsToGraph, InsertionPoint, insertion_key,
    add_expression_region_points, add_dispatch_region_facts, add_downcast_region_facts, add_insertion_points, created_region_points,
    CallableRegions, Captures, check_callable_lifetime_constraints, coalesce_output_regions,
    expand_alias_groups, expand_alias_groups_for_types,
    expand_call_constraints,
    check_function_lifetime_constraints, function_entry_region_names, type_region_param_names,
    init_output_region_layout, record_lifetime_results, record_region_signature, captured_region_facts, preserve_output_destinations,
    make_region_signature, build_hashtable, build_offset_table, warn_region_annotations
)
from method_dispatch import *
from xdsl.dialects import llvm, arith, builtin, memref, cf, func
from xdsl.ir import Block, Region, SSAValue, TypeAttribute
from xdsl.dialects.builtin import (
    ModuleOp, IntegerType, IntegerAttr, StringAttr, BytesAttr, VectorType, Signedness,
    SymbolRefAttr, SymbolNameAttr, DenseArrayBase, FunctionType, DenseIntOrFPElementsAttr, FloatAttr
)
from itertools import product, chain, combinations
from functools import cached_property, cmp_to_key
from pathlib import Path
import sys
from qualified_names import (
    class_member_symbol_name, logical_module_path, main_symbol_name,
    qualified_file_stem, safe_name_part, type_symbol_name
)
from module_identity import ModuleId
from region_frames import RegionCall, RegionResult, RegionShape, RegionSignature, generic_projections, input_paths, region_type
from region_frames import init_needs_root, needs_region_frame, region_counts
from stored_regions import has_projector, projectable, projection, result_sources
from region_views import Condition, encode_guards
from conformance import RegionFacts
from region_codegen import RegionAdapter, RegionEmitter, call_regions
from region_compaction import TraceLayout, compact_region
from self_codegen import SelfEntry, SelfAllocation, SelfDescriptor, allocate_self, initialize_fields, receiver_entry
from dispatch_codegen import emit_dispatch
from forwarding import Forwarding
from variants import ModuleSources, Variants

silent = [False]
BYTE_BUFFER = Buffer([Integer(8, Signedness.UNSIGNED)])
INTEGER_RECEIVERS = {name.removesuffix("_typ"): typ for name, typ in builtin_types.items() if isinstance(typ, Integer)}
@dataclass(frozen=True)
class DefaultHandler:
    typ: QualifiedType
    implementation: QualifiedType

    @classmethod
    def make(cls, module, name, implementation=None):
        core = Path(__file__).parent.resolve() / "lib/core.ptalk"
        return cls(QualifiedType.make(core, (module, name)), QualifiedType.make(core, (module, implementation or name)))


DEFAULT_HANDLERS = {
    "err":DefaultHandler.make("exception", "ErrHandler"),
    "sched":DefaultHandler.make("scheduler", "Scheduler", "BlockingScheduler"),
}
DEFAULT_YIELD_TYPE = Union.from_list([FatPtr.basic("Exception"), Nil()])


def default_uses(info):
    return [VarDecl(NodeInfo(name, info.filepath, info.line_number), name, handler.typ) for name, handler in DEFAULT_HANDLERS.items()]

def debug_print(message):
    if silent[0]: return
    print(message)

class AST:

    global_scope: Scope
    typed: bool
    root: "Program"

    def __init__(self, root, repository, members=None):
        self.root = root
        self.members = members
        self.global_scope = Scope()
        self.global_scope.comp_unit.repository = repository
        self.global_scope.comp_unit.source = root.info.filepath
        self.global_scope.type_env.comp_unit = self.global_scope.comp_unit
        repository.remember_program(root, self.global_scope)
        self.typed = False

    def typeflow(self):
        self.root.typeflow(self.global_scope, self.members)
        pending = self.global_scope.comp_unit.constructor_classes
        while pending:
            cls, _unused = pending.popitem()
            cls.check_constructions(self.global_scope)
        self.typed = True

    def body_inputs(self):
        """Source files whose method bodies were checked, including negative inherited construction checks."""
        return {definition.info.filepath for definition in self.global_scope.comp_unit.constructions}

    def codegen(self) -> ModuleOp:
        if not self.typed: self.typeflow()
        self.global_scope.type_table = {}
        self.global_scope.symbol_table = {}
        self.root.codegen(self.global_scope, self.members)
        #debug_print("codegen complete")
        func_ops = [op.parent_block().detach_op(op) for op in self.global_scope.comp_unit.toplevel_ops]
        ops = chain.from_iterable([block.ops for block in self.global_scope.region.blocks])
        class_ops = [op.parent_block().detach_op(op) for op in ops if isinstance(op, TypeDefOp) or isinstance(op, ExternalTypeDefOp)]
        typ_ops = []
        declared_types = {op.class_name.data for op in class_ops}
        for typ_name, typ in builtin_types.items():

            if self.root.info.filepath.name != "builtins.ptalk" and typ_name in declared_types: continue
            if self.root.info.filepath.name != "builtins.ptalk":
                attr_dict = {"class_name":StringAttr(typ_name)}
                typ_ops.append(ExternalTypeDefOp.create(attributes=attr_dict))
                continue

            data_size_fn_name = StringAttr("_data_size_" + typ_name)
            primitive = self.global_scope.type_env.primitive_class(typ)
            if primitive is None and typ_name not in ["tuple_typ", "union_typ"]:
                data_size_fn = DataSizeDefOp.create(attributes={
                    "meth_name":data_size_fn_name,
                    "types":ArrayAttr([typ.base_typ()])
                })
                func_ops.append(data_size_fn)

            box_fn_name = StringAttr("_box_" + typ_name)
            unbox_fn_name = StringAttr("_unbox_" + typ_name)
            if typ_name in ("any_typ", "coro_typ"):
                box_fn_name = StringAttr("_box_Default")
                unbox_fn_name = StringAttr("_unbox_Default")
            if typ_name == "union_typ":
                box_fn = BoxUnionDefOp.make("_box_" + typ_name)
                func_ops.append(box_fn)
            boxed = typ_name not in ("any_typ", "union_typ", "coro_typ")
            func_ops.extend([BoxDefOp.make("_box_" + typ_name, typ), UnboxDefOp.make("_unbox_" + typ_name)] if boxed else [])

            if primitive is not None: continue
            hash_tbl, prime = build_hashtable(self.global_scope, typ)
            offset_tbl = build_offset_table(self.global_scope, typ)
            hashid = IntegerAttr.from_int_and_width(hash_id(typ_name), 64)
            attr_dict = {
                "class_name":StringAttr(typ_name),
                "methods":ArrayAttr([]),
                "hash_tbl":hash_tbl,
                "offset_tbl":offset_tbl,
                "prime":prime,
                "hash_id":hashid,
                "base_typ":typ.base_typ(),
                "data_size_fn":data_size_fn_name,
                "box_fn":box_fn_name,
                "unbox_fn":unbox_fn_name,
                "size_fn":data_size_fn_name,
                "match_fn":StringAttr("type_union" if typ_name == "union_typ" else "type_leaf"),
                "project_fn":ArrayAttr([IntegerAttr(0, 64), IntegerAttr(0, 64)])
            }
            typ_ops.append(TypeDefOp.create(attributes=attr_dict))
        module_name = StringAttr(qualified_file_stem(self.root.info.filepath))
        if self.global_scope.comp_unit.main and self.root.info.filepath.samefile(self.global_scope.comp_unit.main):
            main_name = StringAttr(main_symbol_name(self.root.module_id))
            attributes = {"main_name":main_name}
            if self.global_scope.comp_unit.borrowing: attributes["borrowing"] = UnitAttr()
            main = MainOp.create(regions=[self.global_scope.region], attributes=attributes)
            module = ModuleOp([PreludeOp.create(), EffectsApiOp.create(), *typ_ops, *class_ops, *func_ops, main], {"sym_name":module_name})
        else:
            module = ModuleOp([PreludeOp.create(), EffectsApiOp.create(), *typ_ops, *class_ops, *func_ops], {"sym_name":module_name})
        # Field access, casts, and ancestry tables can reference types absent from imported interfaces.
        declared = {op.class_name for op in (*typ_ops, *class_ops)}
        assumed = {op.assumed_type for op in module.walk() if isinstance(op, GetFieldOp) and op.assumed_type}
        cast_types = chain.from_iterable((op.from_typ, op.to_typ) for op in module.walk() if isinstance(op, CastOp))
        casts = {typ.symbol() for typ in cast_types if isinstance(typ, FatPtr)}
        tables = (op.hash_tbl for op in (*typ_ops, *class_ops) if isinstance(op, TypeDefOp))
        ancestors = {entry.root_reference for entry in chain.from_iterable(tables) if isinstance(entry, SymbolRefAttr)}
        for typ in sorted((assumed | casts | ancestors) - declared, key=lambda typ: typ.data):
            module.body.block.add_op(ExternalTypeDefOp.create(attributes={"class_name":typ}))
        return module

@dataclass
class NodeInfo:
    id: str
    filepath: Path
    line_number: int

    @classmethod
    def from_info(cls, node_info, name):
        return NodeInfo("_" + node_info.id + "_" + name, node_info.filepath, node_info.line_number)

    def __init__(self, id, filepath, line_number):
        self.id = id if id else random_letters(10)
        self.filepath = filepath
        self.line_number = line_number

    @property
    def line(self):
        return self.line_number

    @property
    def source_line(self):
        with open(self.filepath, "r") as f: lines = f.readlines()
        if self.line < 1 or self.line > len(lines):
            return ""
        return lines[self.line - 1]

    def __repr__(self):
        return f"{self.source_line}\n\nFile {self.filepath.name}, line {self.line}"

    def __format__(self, format_spec):
        return f"{self.source_line}\n\nFile {self.filepath.name}, line {self.line}"

@dataclass(frozen=True)
class QualifiedName:
    parts: tuple[str, ...]
    line_number: int

    def text(self) -> str:
        return ".".join(self.parts)

class ImportTarget:
    path: Path

    def opens_namespace(self):
        return True

    def compute_surface(self, import_stmt: "Import", scope, export_dependency=True):
        raise NotImplementedError

    def resolve_namespace(self, comp_unit, node_info, parts):
        raise NotImplementedError

@dataclass(frozen=True)
class FileImportTarget(ImportTarget):
    sources: ModuleSources

    @property
    def path(self):
        return self.sources.logical_path

    def compute_surface(self, import_stmt: "Import", scope, export_dependency=True):
        return scope.comp_unit.repository.module_export_surface(scope.comp_unit, self, import_stmt.info, export_dependency)

    def resolve_namespace(self, comp_unit, node_info, parts):
        return comp_unit.repository.resolve_in_module_namespace(comp_unit, node_info, self, parts)

@dataclass(frozen=True)
class FolderImportTarget(ImportTarget):
    path: Path

    def compute_surface(self, import_stmt: "Import", scope, export_dependency=True):
        return scope.comp_unit.repository.folder_export_surface(scope.comp_unit, self.path, import_stmt.info, export_dependency)

    def resolve_namespace(self, comp_unit, node_info, parts):
        return comp_unit.repository.resolve_in_folder_namespace(comp_unit, node_info, self.path, parts)

@dataclass(frozen=True)
class EntityImportTarget(ImportTarget):
    sources: ModuleSources
    entity_name: str

    @property
    def path(self):
        return self.sources.logical_path

    def opens_namespace(self):
        return False

    def compute_surface(self, import_stmt: "Import", scope, export_dependency=True):
        file_surface = scope.comp_unit.repository.module_export_surface(scope.comp_unit, self, import_stmt.info, export_dependency)
        return file_surface.select(import_stmt.info, self.entity_name)

    def resolve_namespace(self, comp_unit, node_info, parts):
        raise Exception(f"{node_info}: Cannot qualify into non-namespace target {self.entity_name}.")

@dataclass
class Node:
    info: NodeInfo
    region_signature = None
    local_callback_regions = frozenset()

    def children(self):
        members = (member for member in fields(self) if member.name not in ("info", "defining_class"))
        pending = [vars(self).get(member.name) for member in members]
        while pending:
            value = pending.pop()
            if isinstance(value, Node): yield value
            elif isinstance(value, (list, tuple)): pending.extend(value)

    def codegen(self, scope):
        pass
    def interface_codegen(self, scope):
        pass
    def typeflow(self, scope):
        pass

class Flow(Flag):
    STOP = 0
    NEXT = auto()
    BREAK = auto()


@dataclass
class Statement(Node):

    def flow(self) -> Flow:
        return Flow.NEXT
    
    def liveness(self, live_tbl, points_to_graph, insertion_points):
        return live_tbl

@dataclass
class ModuleDecl(Statement):
    name: QualifiedName

@dataclass
class BlockNode(Node):
    statements: List[Statement]

    def flow(self) -> Flow:
        edges = Flow.NEXT
        for stmt in self.statements:
            if Flow.NEXT not in edges: break
            edges = (edges & Flow.BREAK) | stmt.flow()
        return edges

    def check_result(self, routine: "FunctionDef | MethodDef") -> None:
        result = routine.return_type()
        if not result or Flow.NEXT not in self.flow(): return
        if routine.hasreturn:
            raise Exception(f"{routine.info}: This path can reach the end without returning {result}.")
        kind = "Function" if isinstance(routine, FunctionDef) else "Method"
        raise Exception(f"{routine.info}: {kind} declares return type {result} yet has no return statement.")

    def codegen(self, scope):
        for stmt in self.statements:
            stmt.codegen(scope)

    def typeflow(self, scope):
        for stmt in self.statements:
            stmt.typeflow(scope)

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        for stmt in reversed(self.statements):
            live_tbl = stmt.liveness(live_tbl, points_to_graph, insertion_points)
        return live_tbl

@dataclass
class NewScope(BlockNode, Statement):

    def typeflow(self, scope):
        old_type_table = scope.type_table.copy()
        old_symbol_table = scope.symbol_table.copy()
        for stmt in self.statements:
            stmt.typeflow(scope)
        self.restore_outer_scope(scope, old_type_table, old_symbol_table)

    def codegen(self, scope):
        old_type_table = scope.type_table.copy()
        old_symbol_table = scope.symbol_table.copy()
        for stmt in self.statements:
            stmt.codegen(scope)
        self.restore_outer_scope(scope, old_type_table, old_symbol_table)

    def restore_outer_scope(self, scope, old_type_table, old_symbol_table):
        scope.restore_locals(old_type_table, old_symbol_table)

@dataclass
class ProgramNamespace:
    program: "Program"
    validated: bool = field(default=False, init=False, repr=False, compare=False)

    def statements_of(self, *types):
        return [stmt for stmt in self.program.statements if isinstance(stmt, types)]

    def imports(self):
        return self.statements_of(Import)

    def module_declaration(self):
        return next(iter(self.statements_of(ModuleDecl)), None)

    def private_import_names(self):
        imports = {imp.namespace for imp in self.imports() if imp.namespace}
        return {
            name.parts
            for stmt in self.statements_of(NoExportList)
            for name in stmt.names
            if name.parts in imports
        }

    def validate_declarations(self):
        if self.validated: return
        declaration = self.module_declaration()
        if declaration and logical_module_path(self.program.info.filepath).stem != "index":
            raise Exception(f"{declaration.info}: module declarations are only allowed in index modules.")
        phase = "imports"
        for stmt in self.program.statements:
            if isinstance(stmt, ModuleDecl): continue
            phase = self.next_declaration_phase(stmt, phase)
        roots = {imp.namespace[0] for imp in self.imports() if imp.namespace}
        conflict = next((stmt for stmt in self.statements_of(ClassDef, FunctionDef, ExternDef, Alias) if stmt.name in roots), None)
        if conflict: raise Exception(f"{conflict.info}: Top-level declaration {conflict.name} conflicts with imported namespace {conflict.name}.")
        self.validated = True

    def next_declaration_phase(self, stmt, phase):
        if isinstance(stmt, Import):
            self.check_import_phase(stmt, phase)
            return phase
        if isinstance(stmt, (ExportList, NoExportList)):
            self.check_export_phase(stmt, phase)
            return "exports"
        return "body"

    def check_import_phase(self, stmt, phase):
        if phase != "imports": raise Exception(f"{stmt.info}: import declarations must appear before export declarations and other top-level statements.")

    def check_export_phase(self, stmt, phase):
        if phase == "body": raise Exception(f"{stmt.info}: export declarations must appear after imports and before other top-level statements.")

    def export_surface(self, scope) -> ExportSurface:
        self.validate_declarations()
        surface = self.raw_visible_surface(scope)
        self.apply_visibility_controls(surface, scope)
        surface.validate_kinds(self.surface_info(), f"namespace {self.program.info.filepath.stem}")
        return surface

    def surface_info(self):
        return next((stmt.info for stmt in self.program.statements if stmt.info.source_line), self.program.info)

    def imported_names(self, scope, public_only=False):
        surface = ExportSurface()
        private_imports = self.private_import_names()
        for imp in self.imports():
            public = not imp.namespace_only and imp.namespace not in private_imports
            if public_only and not public: continue
            imported = imp.surface(scope, public)
            if not imp.namespace_only: surface.merge(imported)
        return surface

    def raw_visible_surface(self, scope):
        surface = self.imported_names(scope, public_only=True)
        for name in self.local_names():
            surface.remove_name(name)
        for cls in self.statements_of(ClassDef):
            surface.add_class(cls.cls)
        for fn in self.statements_of(FunctionDef, ExternDef):
            surface.add_function(fn)
        for alias in self.statements_of(Alias):
            meaning = scope.type_env.declared_aliases[alias.name][logical_module_path(alias.info.filepath)]
            surface.add_alias(alias.name, alias.info.filepath, meaning)
        return surface

    def apply_visibility_controls(self, surface, scope):
        lookup = ExportSurface()
        lookup.merge(surface)
        private_imports = self.private_import_names()
        hidden_exports = ((stmt.info, name) for stmt in self.statements_of(NoExportList) for name in stmt.names)
        for info, name in hidden_exports:
            self.apply_hidden_export(surface, scope, lookup, private_imports, info, name)
        explicit_exports = ((stmt.info, name) for stmt in self.statements_of(ExportList) for name in stmt.names)
        for info, name in explicit_exports:
            resolved = self.resolved_export(scope, info, name, lookup)
            resolved.add_to(surface)

    def local_names(self):
        return {stmt.name for stmt in self.statements_of(ClassDef, FunctionDef, ExternDef, Alias)}

    def apply_hidden_export(self, surface, scope, lookup, private_imports, info, name):
        if name.parts in private_imports:
            self.check_private_no_export(scope, info, name)
            return
        resolved = self.resolved_export(scope, info, name, lookup)
        surface.remove(resolved)

    def check_private_no_export(self, scope, info, name):
        if self.exportable_name_count(scope, name) == 0: return
        raise Exception(f"{info}: {name.text()} is ambiguous and cannot be exported without qualification.")

    def exportable_name_count(self, scope, name):
        if len(name.parts) != 1: return 0
        text = name.parts[0]
        return (
            len(scope.classes.get(text, ()))
            + len(scope.functions.get(text, ()))
            + len(scope.type_env.declared_aliases.get(text, ()))
        )

    def resolved_export(self, scope, info, name, surface=None):
        if len(name.parts) != 1: return scope.comp_unit.repository.resolve_qualified_exportable_symbol(scope.comp_unit, scope, info, name.parts)
        if not surface: return scope.comp_unit.repository.resolve_exportable_symbol(scope, info, name.parts[0])
        matches = list(set(surface.matches(name.parts[0])))
        if len(matches) == 1: return matches[0]
        if len(matches) == 0: raise Exception(f"{info}: {name.parts[0]} is not visible here and cannot be exported.")
        raise Exception(f"{info}: {name.parts[0]} is ambiguous and cannot be exported without qualification.")

@dataclass
class Program(BlockNode):
    statements: List[Statement]
    namespace: ProgramNamespace = field(init=False, repr=False, compare=False)
    module_id: Optional[ModuleId] = field(default=None, init=False, repr=False, compare=False)
    insertion_points: dict = field(default_factory=dict)
    region_mapping: dict = field(default_factory=dict)
    borrowed_regions: set[str] = field(default_factory=set)
    liveness_at_start: dict = field(default_factory=dict)
    default_scope: Optional["HandleScope"] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        self.namespace = ProgramNamespace(self)

    def bind_module_id(self, module_id):
        if self.module_id and self.module_id != module_id: raise ValueError(f"Program {self.info.filepath} has conflicting module IDs.")
        self.module_id = module_id
        for stmt in self.statements:
            if isinstance(stmt, FunctionDef): stmt.module_id = module_id
            if isinstance(stmt, ClassDef): stmt.bind_module_id(module_id)

    @property
    def declarations(self):
        return self.namespace.statements_of(Import, ExportList, NoExportList, ModuleDecl, Alias, ClassDef, FunctionDef, ExternDef)

    def codegen(self, scope, members=None):
        scope.comp_unit.repository.codegen_core_prelude_interfaces(scope, self)
        # Core's own dependencies also use the default handlers, without importing the core prelude.
        for handler in DEFAULT_HANDLERS.values():
            cls = scope.get_class(self.info, scope.simplify(handler.typ))
            if cls.info.filepath != self.info.filepath: cls.definition.interface_codegen(scope)
        scope.set_region_plan(self)
        scope.set_live_regions(self.liveness_at_start)
        if self.default_scope:
            for stmt in self.declarations: stmt.codegen(scope)
            return self.default_scope.codegen(scope)
        for stmt in self.statements:
            if self.omitted(stmt, members): stmt.interface_codegen(scope)
            else: stmt.codegen(scope)

    @staticmethod
    def omitted(stmt, members):
        return members is not None and isinstance(stmt, (ClassDef, FunctionDef)) and stmt.name not in members

    def interface_codegen(self, scope):
        for stmt in self.statements:
            if isinstance(stmt, (Import, ExportList, NoExportList)): continue
            stmt.interface_codegen(scope)

    # Find top-level entities (including imported ones) and record them without any further analysis
    def name_resolution(self, scope):
        self.namespace.validate_declarations()

        classes = [stmt for stmt in self.statements if isinstance(stmt, ClassDef)]
        functions = (stmt for stmt in self.statements if isinstance(stmt, FunctionDef) or isinstance(stmt, ExternDef))
        aliases = (stmt for stmt in self.statements if isinstance(stmt, Alias))

        scope.comp_unit.repository.add_core_prelude(scope, self)
        for cls in classes: scope.add_class(cls.cls)
        for fn in functions:
            if isinstance(fn, FunctionDef): fn.type_env = scope.type_env
            scope.add_function(fn)
        scope.add_surface(self.namespace.imported_names(scope), self.namespace.local_names())
        # A union alias can ask for a local class's ancestors during name resolution.
        for cls in classes: cls.declaration_env = scope.type_env
        for alias in aliases:
            meaning = scope.type_env.alias_meaning(alias.info, alias.meaning)
            scope.type_env.add_declared_alias(alias.name, alias.info.filepath, meaning)
        for cls in classes:
            if not cls._type_env: cls.register_type_env(scope.type_env)

    def typeflow(self, scope, members=None):
        scope.comp_unit.dependency_graph.add_node(self.info.filepath.resolve())
        scope.cont_root = self.info.id + "_cont"
        self.name_resolution(scope)
        self.namespace.export_surface(scope)
        declarations = (Import, ExportList, NoExportList)
        statements = [stmt for stmt in self.statements if not isinstance(stmt, declarations)]
        definitions = (ModuleDecl, Alias, ClassDef, FunctionDef, ExternDef)
        has_entry = any(not isinstance(stmt, definitions) for stmt in statements)
        if members is not None and (has_entry or scope.comp_unit.main == self.info.filepath):
            raise ValueError("Cannot partition a module with an entry point")
        if DEFAULT_HANDLERS and (scope.comp_unit.main == self.info.filepath or has_entry):
            self.install_defaults(scope, statements)
            self.default_scope.typeflow(scope)
        else:
            included = (stmt for stmt in statements if not self.omitted(stmt, members))
            for stmt in included: stmt.typeflow(scope)
        self.check_lifetime_constraints(scope)

    def install_defaults(self, scope, statements):
        declared = self.declarations
        for stmt in [stmt for stmt in statements if stmt in declared]: stmt.typeflow(scope)
        body = BlockNode(self.info, [stmt for stmt in statements if stmt not in declared])
        for name, default in reversed(DEFAULT_HANDLERS.items()):
            info = NodeInfo.from_info(self.info, "default_" + name)
            value = ObjectCreation(info, info.id + "_handler", default.implementation, [])
            handler = HandleScope(info, body, [HandlerBinding(info, name, value)])
            handler.rooted = True
            handler.handler_type = default.typ
            body = BlockNode(self.info, [handler])
        self.default_scope = handler
        handler.terminal = not scope.type_env.can_capture([default.typ])

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        if self.default_scope: return self.default_scope.liveness(live_tbl, points_to_graph, insertion_points)
        return super().liveness(live_tbl, points_to_graph, insertion_points)

    def check_lifetime_constraints(self, scope):
        found_facts = scope.points_to_facts.copy()
        for required_name in scope.required_region_names:
            found_facts.add((required_name, "==", required_name))
        found_facts = captured_region_facts(self, found_facts, set(), scope.captures)
        discovered_graph = PointsToGraph(found_facts, [])
        record_lifetime_results(self, self, discovered_graph, {}, scope.captures.borrowed)

@dataclass
class Expression(Node):
    implicit: tuple['Expression', ...] = field(default=(), init=False, repr=False, compare=False)
    
    def exprtype(self, scope):
        pass

    def narrow_true(self, scope, codegen=False):
        return

    def narrow_false(self, scope, codegen=False):
        return

    def untype_variables(self, scope):
        return

    def as_statement(self, info, scope):
        return None

    def bind_type(self, scope, expected):
        return

    @property
    def subexpressions(self):
        return []

    @property
    def present_subexpressions(self):
        return [subexpr for subexpr in self.subexpressions if subexpr]

    @property
    def evaluation_subexpressions(self):
        return [*self.present_subexpressions, *self.implicit]

    @property
    def used_ids(self):
        base_case = {self.info.id} if isinstance(self, Identifier) else set()
        used = set.union(base_case, *(subexpr.used_ids for subexpr in self.present_subexpressions))
        return {normalize_constraint_name(id) for id in used}

    @property
    def created_ids(self):
        return set().union(*(subexpr.created_ids for subexpr in self.evaluation_subexpressions))

    @property
    def deferred_region_ids(self):
        return set().union(*(subexpr.deferred_region_ids for subexpr in self.evaluation_subexpressions))

    @property
    def temporary_ids(self):
        return set().union(*(subexpr.temporary_ids for subexpr in self.present_subexpressions))

    def typeflow_temp(self, scope, type_table, facts, nodes):
        old_type_table = scope.type_table.copy()
        scope.type_table.update(type_table)
        for fact in facts: scope.points_to_facts.add(fact)
        for node in nodes: node.typeflow(scope)
        self.implicit = tuple(node for node in nodes if isinstance(node, Expression))
        scope.type_table = old_type_table

    def __hash__(self):
        return hash(id(self))

@dataclass
class ExpressionStatement(Statement):
    expr : Expression
    desugared: Optional[Statement] = field(default=None, init=False)
    result_type: TypeAttribute | None = field(default=None, init=False)

    def flow(self) -> Flow:
        if self.desugared: return self.desugared.flow()
        call = self.expr.resolved if isinstance(self.expr, DeferredNameAccessCall) else self.expr
        if isinstance(call, HandlerCall) and call.continuation is None: return Flow.STOP
        return Flow.NEXT

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        if self.desugared: return self.desugared.liveness(live_tbl, points_to_graph, insertion_points)
        temporary_ids = self.expr.temporary_ids
        active_tbl = live_tbl | {id:True for id in self.expr.used_ids | temporary_ids}
        stmt_insertion_points = points_to_graph.region_insertion_points(self, active_tbl, live_tbl)
        add_insertion_points(insertion_points, self, stmt_insertion_points)
        add_expression_region_points(points_to_graph, insertion_points, self, self.expr, active_tbl, live_tbl)
        return active_tbl | {id:False for id in temporary_ids}

    def codegen(self, scope):
        if self.desugared: return self.desugared.codegen(scope)
        expr = self.expr.resolve(scope) if isinstance(self.expr, DeferredNameAccessCall) else self.expr
        cold = isinstance(expr, HandlerCall) and expr.continuation is None and expr.is_cold(scope)
        outer = scope.region
        if cold: scope.region = Region(Block())
        try:
            scope.insert_region_creations(self)
            self.expr.codegen(scope)
            self.expr.untype_variables(scope)
            scope.insert_region_removals(self)
        finally:
            body = scope.region
            scope.region = outer
        if cold:
            binding = scope.handler_binding(expr.receiver.name)
            attrs = {"func_name":StringAttr("_error_invoke_" + self.info.id), "cold":UnitAttr()}
            invocation = EffectInvokeOp.create(operands=[binding], attributes=attrs, regions=[body])
            outer.last_block.add_op(invocation)

    def typeflow(self, scope):
        self.result_type = self.expr.exprtype(scope)
        self.desugared = self.expr.as_statement(self.info, scope)
        if self.desugared: return self.desugared.typeflow(scope)
        self.expr.untype_variables(scope)

@dataclass
class BinaryOp(Expression):
    left: Expression
    operator: str
    right: Expression
    desugared: Expression = None

    @property
    def subexpressions(self):
        return [self.left, self.right]

    @property
    def evaluation_subexpressions(self):
        return [self.desugared] if self.desugared else super().evaluation_subexpressions

    def standard_codegen(self, scope):
        left_type = self.left.exprtype(scope)
        right_type = self.right.exprtype(scope)

        operands = [self.left.codegen(scope), self.right.codegen(scope)]
        attr_dict = {
            "op":StringAttr(self.operator),
            "lhs_type":left_type,
            "rhs_type":right_type
        }
        binop = self.concrete_op(operands=operands, attributes=attr_dict, result_types=[left_type])
        scope.region.last_block.add_op(binop)
        return binop.results[0]

    def codegen(self, scope):
        return self.desugared.codegen(scope)

    def bind_literals(self, scope):
        if self.operator == "POW": return
        left, right = self.left, self.right
        if isinstance(left, IntegerLiteral) and isinstance(right, IntegerLiteral):
            common = left.common_type(right)
            left.fit(common)
            right.fit(common)
        elif isinstance(left, IntegerLiteral):
            left.fit(right.exprtype(scope))
        elif isinstance(right, IntegerLiteral):
            right.fit(left.exprtype(scope))

    def widen_operands(self, left_type, right_type, scope):
        # For int-int ops with different width, extend the smaller int to the size of the larger one
        # Or if one is unsigned and the other is signed, cast the unsigned one
        if isinstance(left_type, (Integer, Float)) and type(left_type) is type(right_type):
            if left_type.bitwidth < right_type.bitwidth:
                as_info = NodeInfo.from_info(self.info, "lhs_widen")
                self.left = As(as_info, self.left, right_type)
                left_type = self.left.exprtype(scope)
            if left_type.bitwidth > right_type.bitwidth:
                as_info = NodeInfo.from_info(self.info, "rhs_widen")
                self.right = As(as_info, self.right, left_type)
                right_type = self.right.exprtype(scope)
        return left_type, right_type

    def floatify_ints(self, left_type, right_type, scope):
        if isinstance(right_type, Float) and right_type.represents(left_type):
            as_info = NodeInfo.from_info(self.info, "lhs_floatify")
            self.left = As(as_info, self.left, right_type)
            left_type = self.left.exprtype(scope)
        if isinstance(left_type, Float) and left_type.represents(right_type):
            as_info = NodeInfo.from_info(self.info, "rhs_floatify")
            self.right = As(as_info, self.right, left_type)
            right_type = self.right.exprtype(scope)
        return left_type, right_type

    def ensure_numbers(self, left_type, right_type):
        left_number = isinstance(left_type, Integer) or isinstance(left_type, Float) or isinstance(left_type, Bool)
        right_number = isinstance(right_type, Integer) or isinstance(right_type, Float) or isinstance(right_type, Bool)

        if not (left_number and right_number):
            raise Exception(f"{self.info}: Operator {self.operator} not available between types {(left_type, right_type)}")

    def desugar(self, scope):
        left_type = None if isinstance(self.left, IntegerLiteral) else self.left.exprtype(scope)
        if isinstance(left_type, FatPtr) or isinstance(left_type, TypeParameter):
            return OverloadedBinaryOp(self.info, self.left, self.operator, self.right)
        if isinstance(left_type, Tuple) and isinstance(self.right.exprtype(scope), Tuple):
            return TuplesOp(self.info, self.left, self.operator, self.right)
        if self.operator in ("ADD", "SUB", "MUL", "DIV", "POW", "bit_or", "bit_and", "bit_xor", "MOD", "LSHIFT", "RSHIFT"):
            return Arithmetic(self.info, self.left, self.operator, self.right)
        if self.operator in ("EQ","NEQ","LT","GT","LE","GE"):
            return Comparison(self.info, self.left, self.operator, self.right)
        raise Exception(f"{self.info}: Operator {self.operator} not accounted for")

    def exprtype(self, scope):
        if self.desugared: return self.desugared.exprtype(scope)
        self.desugared = self.desugar(scope)
        return self.desugared.exprtype(scope)

    def typeflow(self, scope):
        self.left.typeflow(scope)
        self.right.typeflow(scope)
        self.exprtype(scope)

@dataclass
class TuplesOp(BinaryOp):

    @property
    def evaluation_subexpressions(self):
        return [*self.present_subexpressions, self.desugared] if self.desugared else super().evaluation_subexpressions

    def temp_id(self, name):
        return Identifier(self.info, self.info.id + f"_{name}")

    def temp_assign(self, node_name, target, value):
        return Assignment(NodeInfo.from_info(self.info, f"_assign_{node_name}"), target, value)

    def desugar(self, left_type, right_type):
        num_elems = len(left_type.types.data)

        indices_infos = [NodeInfo.from_info(self.info, f"index_{i}") for i in range(num_elems)]
        left_infos = [NodeInfo.from_info(self.info, f"lhs_index_{i}") for i in range(num_elems)]
        right_infos = [NodeInfo.from_info(self.info, f"rhs_index_{i}") for i in range(num_elems)]
        op_infos = [NodeInfo.from_info(self.info, f"op_{i}") for i in range(num_elems)]

        indices = [IntegerLiteral(indices_infos[i], i, 32) for i in range(num_elems)]
        left_elems = [TupleIndexation(left_infos[i], self.temp_id("left"), "_index", [indices[i]]) for i in range(num_elems)]
        right_elems = [TupleIndexation(right_infos[i], self.temp_id("right"), "_index", [indices[i]]) for i in range(num_elems)]
        result_elems = tuple(BinaryOp(op_infos[i], left_elems[i], self.operator, right_elems[i]) for i in range(num_elems))
        return TupleLiteral(self.info, result_elems)

    def codegen(self, scope):
        left_type = self.left.exprtype(scope)
        if left_type.vector_like and self.operator != "POW": return self.standard_codegen(scope)
        self.temp_assign("left", self.temp_id("left"), self.left).codegen(scope)
        self.temp_assign("right", self.temp_id("right"), self.right).codegen(scope)
        return self.desugared.codegen(scope)

    def concrete_op(self, operands, attributes, result_types):
        if self.operator in ("ADD", "SUB", "MUL", "DIV", "bit_or", "bit_and", "bit_xor", "MOD", "LSHIFT", "RSHIFT"):
            return hi.ArithmeticOp.create(operands=operands, attributes=attributes, result_types=result_types)
        if self.operator in ("EQ","NEQ","LT","GT","LE","GE"):
            return hi.ComparisonOp.create(operands=operands, attributes=attributes, result_types=result_types)

    def exprtype(self, scope):
        left_type = self.left.exprtype(scope)
        right_type = self.right.exprtype(scope)

        if len(left_type.types.data) != len(right_type.types.data):
            raise Exception(f"{self.info}: Tuple lengths differ.")
        if self.operator != "POW" and left_type != right_type:
            raise Exception(f"{self.info}: Operator {self.operator} not available between types {(left_type, right_type)}")
        if self.operator in ("or", "and"):
            raise Exception(f"{self.info}: Operator {self.operator} not available between types {(left_type, right_type)}")

        self.temp_assign("left", self.temp_id("left"), self.left).typeflow(scope)
        self.temp_assign("right", self.temp_id("right"), self.right).typeflow(scope)

        if self.desugared: return self.desugared.exprtype(scope)
        self.desugared = self.desugar(left_type, right_type)
        return self.desugared.exprtype(scope)

@dataclass
class Arithmetic(BinaryOp):

    def concrete_op(self, operands, attributes, result_types):
        return hi.ArithmeticOp.create(operands=operands, attributes=attributes, result_types=result_types)

    def codegen(self, scope):
        return self.standard_codegen(scope)

    def exprtype(self, scope):
        self.bind_literals(scope)
        left_type = self.left.exprtype(scope)
        right_type = self.right.exprtype(scope)
        self.ensure_numbers(left_type, right_type)

        if self.operator == "POW" and (isinstance(left_type, Bool) or isinstance(right_type, Bool)):
            raise Exception(f"{self.info}: Cannot apply '^' to {left_type} and {right_type}.")
        if self.operator == "POW" and isinstance(right_type, Integer): return left_type

        # These operations are asymmetric
        if not self.operator in ("MOD", "LSHIFT", "RSHIFT"):
            left_type, right_type = self.widen_operands(left_type, right_type, scope)
            left_type, right_type = self.floatify_ints(left_type, right_type, scope)

        needs_same_types = self.operator in ("ADD", "SUB", "MUL", "DIV", "POW", "MOD", "LSHIFT", "RSHIFT")
        if needs_same_types and left_type != right_type:
            raise Exception(f"{self.info}: tried to use {self.operator} on different types: {left_type} and {right_type}")

        needs_same_width = self.operator in ("bit_and", "bit_or", "bit_xor", "ADD", "SUB", "MUL", "DIV", "MOD")
        if needs_same_width and left_type.bitwidth != right_type.bitwidth:
            raise Exception(f"{self.info}: tried to use {self.operator} on types with different widths: {left_type} and {right_type}")

        #if self.operator in ("LSHIFT","RSHIFT") and ((not isinstance(right_type, Integer)) or right_type.signedness.data != Signedness.UNSIGNED):
        #    raise Exception(f"{self.info}: Operator {self.operator} expects rhs to be an unsigned integer, not {right_type}")

        # This is overly restrictive-- bitwise ops can work on floats
        needs_integers = self.operator in ("MOD", "LSHIFT", "RSHIFT", "bit_and", "bit_or", "bit_xor")
        uses_integers = isinstance(left_type, Integer)
        bitwise_of_bools = self.operator in ("bit_and", "bit_or", "bit_xor") and left_type == Bool()
        needs_integers = needs_integers and not bitwise_of_bools
        if needs_integers and not uses_integers:
            raise Exception(f"{self.info}: {self.operator} only works on integers, not {left_type} and {right_type}")

        return left_type

@dataclass
class Comparison(BinaryOp):

    def concrete_op(self, operands, attributes, result_types):
        return hi.ComparisonOp.create(operands=operands, attributes=attributes, result_types=[Bool()])

    def codegen(self, scope):
        return self.standard_codegen(scope)

    def exprtype(self, scope):
        self.bind_literals(scope)
        left_type = self.left.exprtype(scope)
        right_type = self.right.exprtype(scope)
        self.ensure_numbers(left_type, right_type)
        left_type, right_type = self.widen_operands(left_type, right_type, scope)
        left_type, right_type = self.floatify_ints(left_type, right_type, scope)

        if left_type != right_type:
            raise Exception(f"{self.info}: tried to use {self.operator} on different types: {left_type} and {right_type}")
        return Bool()

@dataclass
class Logical(BinaryOp):

    def codegen(self, scope):
        left_type = self.left.exprtype(scope)
        right_scope = Scope(scope)
        if self.operator == "and": self.left.narrow_true(right_scope, codegen=True)
        if self.operator == "or": self.left.narrow_false(right_scope, codegen=True)
        right_type = self.right.exprtype(right_scope)
        if left_type != Bool() or right_type != Bool():
            raise Exception(f"{self.info} Logical operator {self.operator} must take two booleans, not {left_type} and {right_type}")
        right_value = self.right.codegen(right_scope)

        # this is intentional-- the func.return is a placeholder removed in lowering
        right_scope.region.block.add_op(func.Return(right_value))

        operands = [self.left.codegen(scope)]
        attr_dict = {"op":StringAttr(self.operator)}
        regions = [right_scope.region]
        logical = hi.LogicalOp.create(operands=operands, attributes=attr_dict, result_types=[Integer(1)], regions=regions)
        scope.region.last_block.add_op(logical)
        return logical.results[0]

    def typeflow(self, scope):
        self.exprtype(scope, flow=True)

    def exprtype(self, scope, flow=False):
        if flow: self.left.typeflow(scope)
        left_type = self.left.exprtype(scope)
        right_scope = Scope(scope)
        if self.operator == "and": self.left.narrow_true(right_scope)
        if self.operator == "or": self.left.narrow_false(right_scope)
        if flow: self.right.typeflow(right_scope)
        right_type = self.right.exprtype(right_scope)
        scope.points_to_facts = scope.points_to_facts.union(right_scope.points_to_facts)
        scope.required_region_names = scope.required_region_names.union(right_scope.required_region_names)
        if left_type != Bool() or right_type != Bool():
            raise Exception(f"{self.info} Logical operator {self.operator} must take two booleans, not {left_type} and {right_type}")
        return Bool()

    def narrow_true(self, scope, codegen=False):
        if self.operator != "and": return
        self.left.narrow_true(scope, codegen)
        self.right.narrow_true(scope, codegen)

    def narrow_false(self, scope, codegen=False):
        if self.operator != "or": return
        self.left.narrow_false(scope, codegen)
        self.right.narrow_false(scope, codegen)

def boolean_operand(scope, value, context):
    typ = value.exprtype(scope)
    if typ == Bool(): return value
    if isinstance(typ, TypeParameter) and scope.subtype(typ, Bool()):
        return As(NodeInfo.from_info(value.info, "condition"), value, Bool())
    raise Exception(f"{value.info}: {context} must be a bool, not {typ}")


@dataclass
class Not(Expression):
    operand: Expression

    @property
    def subexpressions(self):
        return [self.operand]

    def codegen(self, scope):
        false = BoolLiteral(self.info, 0)
        return Comparison(self.info, false, "EQ", self.operand).codegen(scope)

    def exprtype(self, scope):
        self.operand = boolean_operand(scope, self.operand, "operand of 'not'")
        return Bool()

    def narrow_true(self, scope, codegen=False):
        self.operand.narrow_false(scope, codegen)

    def narrow_false(self, scope, codegen=False):
        self.operand.narrow_true(scope, codegen)

@dataclass
class OverloadedBinaryOp(BinaryOp):

    def codegen(self, scope):
        return self.desugared.codegen(scope)

    def ensure_object_receiver(self, scope, left_type):
        if not isinstance(left_type, FatPtr) and scope.type_env.primitive_class(left_type) is None:
            raise Exception(f"{self.info}: no overloaded operators for non-object {left_type}")

    def ensure_existing_overload(self, scope, left_type, mangled_operator, right_type):
        left_class = scope.get_class(self.info, left_type)
        matching_behavior = any(behavior.applicable(left_type, scope, mangled_operator, [right_type]) for behavior in left_class.behaviors)
        if not matching_behavior:
            raise Exception(f"{self.info}: class {left_class.name} has no overload for operator {self.operator}")

    def exprtype(self, scope):
        left_type = self.left.exprtype(scope)
        right_type = self.right.exprtype(scope)
        if isinstance(left_type, TypeParameter): left_type = scope.type_env.method_bound(left_type, "_" + self.operator)
        left_type = scope.type_env.validated_type(self.info, left_type)
        self.ensure_object_receiver(scope, left_type)
        mangled_operator = "_" + self.operator
        self.ensure_existing_overload(scope, left_type, mangled_operator, right_type)
        if not self.desugared: self.desugared = MethodCall(self.info, self.left, mangled_operator, [self.right])
        return self.desugared.exprtype(scope)

@dataclass
class NegativeOp(Expression):
    operand: Expression

    @property
    def subexpressions(self):
        return [self.operand]

    def codegen(self, scope):
        typ = self.exprtype(scope)
        info = NodeInfo.from_info(self.info, "zero")
        zero = DoubleLiteral(info, -0.0, typ.bitwidth) if isinstance(typ, Float) else IntegerLiteral(info, 0, typ.bitwidth)
        return Arithmetic(self.info, zero, "SUB", self.operand).codegen(scope)

    def ensure_is_number(self, t):
        if not (isinstance(t, Integer) or isinstance(t, Float)):
            raise Exception(f"{self.info}: cannot negate type {t}; can only negate integers and floats.")

    def exprtype(self, scope):
        t = self.operand.exprtype(scope)
        self.ensure_is_number(t)
        if isinstance(t, Integer) and t.signedness.data == Signedness.UNSIGNED:
            raise Exception(f"{self.info}: Negation of unsigned integer {t} not yet implemented.")
        return t

    def typeflow(self, scope):
        self.operand.typeflow(scope)
        self.exprtype(scope)

@dataclass
class IntegerLiteral(Expression):
    value: int
    width: int
    signed: bool = True
    parameter_type: Integer | None = field(default=None, init=False, repr=False, compare=False)

    def fit(self, typ):
        self.parameter_type = typ if isinstance(typ, Integer) else None

    def bind_type(self, scope, expected):
        self.fit(expected)

    def check_count(self):
        if not 0 < self.value < 2**31:
            raise Exception(f"{self.info}: Expected a positive lane count fitting in i32.")

    def common_type(self, other: "IntegerLiteral") -> Integer:
        width = max(self.width, other.width)
        if self.value < 0 or other.value < 0 or (self.signed and other.signed):
            return Integer(width)
        return Integer.unsigned(width)

    def codegen(self, scope):
        typ = self.exprtype(scope)
        attr_dict = {"value": IntegerAttr.from_int_and_width(self.value, typ.bitwidth), "typ":typ.base_typ()}
        const_op = LiteralOp.create(result_types=[typ], attributes=attr_dict)
        scope.region.last_block.add_op(const_op)
        return const_op.results[0]

    def reinterpret(self, width: int, signed: bool):
        if self.value.bit_length() > 128:
            raise Exception(f"{self.info}: Integer literal exceeds 128 bits.")
        if width <= 0:
            raise Exception(f"{self.info}: Invalid integer width {width} for reinterpretation.")
        mask = (1 << width) - 1
        raw_value = self.value & mask
        if signed and raw_value >= (1 << (width - 1)):
            raw_value -= (1 << width)
        self.value = raw_value
        self.width = width
        self.signed = signed

    def exprtype(self, scope):
        typ = self.parameter_type or Integer(self.width, Signedness.SIGNED if self.signed else Signedness.UNSIGNED)
        min_val, max_val = typ.value_range()
        if self.value < min_val or self.value >= max_val:
            raise Exception(f"{self.info}: Integer literal value {self.value} cannot be represented by type {typ}, which has value range [{min_val}, {max_val})")
        return typ

@dataclass
class DoubleLiteral(Expression):
    value: float
    width: int = 64

    def codegen(self, scope):
        typ = self.exprtype(scope)
        attr_dict = {"value": FloatAttr(self.value, typ.base_typ()), "typ":typ.base_typ()}
        const_op = LiteralOp.create(result_types=[typ], attributes=attr_dict)
        scope.region.last_block.add_op(const_op)
        return const_op.results[0]

    def exprtype(self, scope):
        return Float(self.width)

def argument_type(scope, arg, param):
    if isinstance(arg, IntegerLiteral): arg.fit(param)
    return arg.exprtype(scope)

@dataclass
class BoolLiteral(Expression):
    value: int

    def codegen(self, scope):
        attr_dict = {"value": IntegerAttr.from_int_and_width(self.value, 1), "typ":IntegerType(1)}
        const_op = LiteralOp.create(result_types=[Bool()], attributes=attr_dict)
        scope.region.last_block.add_op(const_op)
        return const_op.results[0]

    def exprtype(self, scope):
        return Bool()

@dataclass
class NilLiteral(Expression):

    def codegen(self, scope):
        alloca = AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(0, IntegerType(8)))
        scope.region.last_block.add_op(alloca)
        return alloca.results[0]

    def exprtype(self, scope):
        return Nil()

@dataclass
class ArrayLiteral(Expression):
    elements: tuple[Expression, ...]
    specified_elem_type: TypeAttribute | None
    context_type: TypeAttribute | None = field(default=None, init=False)

    def bind_type(self, scope, expected):
        if self.specified_elem_type or self.context_type: return
        typ = scope.type_env.constructor_context(self.info, FatPtr.basic("Array"), expected)
        if isinstance(typ, FatPtr) and typ.type_params != NoneAttr(): self.context_type = typ.type_params.data[0]

    @property
    def subexpressions(self):
        return [*self.elements]

    @property
    def created_ids(self):
        return {self.info.id, NodeInfo.from_info(self.info, "buffer").id} | super().created_ids

    def codegen(self, scope):
        self_type = self.exprtype(scope)
        temp_info, temp_var, buf, indexations, ary = self.construction_nodes(self_type)
        assign = Assignment(NodeInfo.from_info(self.info, "assign"), temp_var, buf)
        assign.codegen(scope)
        for indexation in indexations: indexation.codegen(scope)
        return ary.codegen(scope)

    def construction_nodes(self, self_type):
        elem_type = self_type.type_params.data[0]
        sizelit = IntegerLiteral(NodeInfo.from_info(self.info, "size"), len(self.elements), 32)
        capacitylit = IntegerLiteral(NodeInfo.from_info(self.info, "capacity"), len(self.elements) + 1, 32)
        buf = CreateBuffer(NodeInfo.from_info(self.info, "buffer"), Buffer([elem_type]), capacitylit)
        temp_info = NodeInfo.from_info(self.info, "temp_buf")
        temp_var = Identifier(temp_info, temp_info.id)
        indexations = []
        for i, elem in enumerate(self.elements):
            iliteral = IntegerLiteral(NodeInfo.from_info(self.info, f"integer_{i}"), i, 32)
            indexations.append(MethodCall(NodeInfo.from_info(self.info, f"index_{i}"), temp_var, "_set_index", [iliteral, elem]))
        ary = ObjectCreation(self.info, self.info.id + "_array_literal", self_type, [temp_var, sizelit, capacitylit])
        return temp_info, temp_var, buf, indexations, ary

    def typed_element(self, scope, elem, target):
        actual = argument_type(scope, elem, target)
        if scope.convertible(actual, target): return elem
        return Into(NodeInfo(None, elem.info.filepath, elem.info.line), elem, target)

    def element_type(self, scope):
        expected = self.specified_elem_type or self.context_type
        if not expected and not self.elements:
            raise Exception(f"{self.info}: An empty array literal must specify its element type, like '[] of i32'")
        if not expected:
            return scope.simplify(Union.from_list([elem.exprtype(scope) for elem in self.elements]))
        target = scope.simplify(expected)
        if not self.elements: return target
        for elem in self.elements: elem.bind_type(scope, expected)
        if self.specified_elem_type:
            self.elements = tuple(self.typed_element(scope, elem, target) for elem in self.elements)
            return target
        types = [argument_type(scope, elem, target) for elem in self.elements]
        inferred = scope.simplify(Union.from_list(types))
        if not scope.convertible(inferred, target):
            message = f"{self.info}: Inferred element type of array literal ({inferred})"
            message += f" is not a subtype of specified type ({target})"
            raise Exception(message)
        return target

    def exprtype(self, scope):
        elem_type = self.element_type(scope)
        self_type = scope.visible_fatptr(self.info, "Array", [elem_type])
        self.apply_constraints(scope, self_type)
        return self_type

    def apply_constraints(self, scope, self_type):
        temp_info, _temp_var, buf, indexations, ary = self.construction_nodes(self_type)
        facts = [
            (temp_info.id, "==", buf.info.id),
        ]
        self.typeflow_temp(scope, {temp_info.id:buf.exprtype(scope)}, facts, [*indexations, ary])

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class DictionaryLiteral(Expression):
    pairs: list[tuple[Expression, Expression]]
    assignment: Optional["Assignment"] = field(default=None, init=False, repr=False, compare=False)
    inserts: list["MethodCall"] = field(default_factory=list, init=False, repr=False, compare=False)
    variable: Optional["Identifier"] = field(default=None, init=False, repr=False, compare=False)

    @property
    def subexpressions(self):
        return [*chain.from_iterable(self.pairs)]

    @property
    def created_ids(self):
        return {self.info.id} | super().created_ids

    @property
    def evaluation_subexpressions(self):
        if not self.assignment: return super().evaluation_subexpressions
        return [self.assignment.value, *self.inserts, self.variable]

    def codegen(self, scope):
        self.exprtype(scope)
        self.assignment.codegen(scope)
        for insert in self.inserts: insert.codegen(scope)
        return self.variable.codegen(scope)

    def construct(self, self_type):
        dict_obj = ObjectCreation(self.info, self.info.id + "_dict_literal", self_type, [])
        self.variable = Identifier(self.info, self.info.id + "_dict_literal_var")
        self.assignment = Assignment(NodeInfo.from_info(self.info, "assign"), self.variable, dict_obj)
        pairs = enumerate(self.pairs)
        self.inserts = [MethodCall(NodeInfo.from_info(self.info, f"pair_{i}"), self.variable, "insert", [k, v]) for i, (k, v) in pairs]

    def exprtype(self, scope):
        if len(self.pairs) == 0:
            raise Exception(f"{self.info}: Cannot infer type of an empty dictionary literal")

        key_types = [key.exprtype(scope) for key, value in self.pairs]
        value_types = [value.exprtype(scope) for key, value in self.pairs]
        inferred_key_type = scope.simplify(Union.from_list(key_types))
        inferred_value_type = scope.simplify(Union.from_list(value_types))

        self_type = scope.type_env.validated_type(self.info, FatPtr.generic("DefaultMap", [inferred_key_type, inferred_value_type]))
        self.apply_constraints(scope, self_type)
        return self_type

    def apply_constraints(self, scope, self_type):
        self.construct(self_type)
        self.typeflow_temp(scope, {}, [], [self.assignment, *self.inserts])

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class StringLiteral(Expression):
    value: str

    @property
    def created_ids(self):
        return {self.info.id, NodeInfo.from_info(self.info, "buffer").id} | super().created_ids

    def codegen(self, scope):
        n_bytes, temp_info, temp_var, buf, string = self.construction_nodes(self.exprtype(scope))
        assign = Assignment(NodeInfo.from_info(self.info, "assign"), temp_var, buf)
        assign.codegen(scope)
        self.write_bytes(scope, temp_var.codegen(scope), self.value.encode("utf-8"))
        return string.codegen(scope)

    @staticmethod
    def write_bytes(scope, buffer, data):
        typ = llvm.LLVMArrayType.from_size_and_type(len(data), IntegerType(8))
        ptr = llvm.LLVMPointerType.opaque()
        literal = LiteralOp.create(attributes={"typ":typ, "value":BytesAttr(data)}, result_types=[ptr])
        attributes = {"typ":IntegerType(64), "value":IntegerAttr.from_int_and_width(0, 64)}
        zero = LiteralOp.create(attributes=attributes, result_types=[ptr])
        operands = [buffer, zero.results[0], literal.results[0]]
        store = BufferSetOp.create(operands=operands, attributes={"typ":typ})
        scope.region.last_block.add_ops([literal, zero, store])

    def construction_nodes(self, self_type):
        n_bytes = len(self.value.encode("utf-8"))
        n_codepoints = len(self.value)
        size_lit = IntegerLiteral(NodeInfo.from_info(self.info, "size"), n_codepoints, 32)
        n_bytes_lit = IntegerLiteral(NodeInfo.from_info(self.info, "n_bytes"), n_bytes, 32)
        capacity_lit = IntegerLiteral(NodeInfo.from_info(self.info, "capacity"), n_bytes + 1, 32)
        buf = CreateBuffer(NodeInfo.from_info(self.info, "buffer"), BYTE_BUFFER, capacity_lit)
        temp_info = NodeInfo.from_info(self.info, "temp_buf")
        temp_var = Identifier(temp_info, temp_info.id)
        obj_name = self.info.id + "_string_literal"
        string = ObjectCreation(self.info, obj_name, self_type, [temp_var, n_bytes_lit, size_lit, capacity_lit])
        return n_bytes, temp_info, temp_var, buf, string

    def exprtype(self, scope):
        self_type = scope.visible_fatptr(self.info, "String")
        self.apply_constraints(scope, self_type)
        return self_type

    def apply_constraints(self, scope, self_type):
        _n_bytes, temp_info, _temp_var, buf, string = self.construction_nodes(self_type)
        facts = [
            (temp_info.id, "==", buf.info.id),
        ]
        self.typeflow_temp(scope, {temp_info.id:buf.exprtype(scope)}, facts, [string])

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class InterpolationStringCopy:
    write: "MethodCall"
    storage: "CreateBuffer | None" = None
    saved: "Identifier | None" = None
    transfer: "BufferCopyRange | None" = None


@dataclass
class StringWrite:
    buffer: "Identifier"
    offset: Expression

    def address(self, scope):
        base = llvm.LoadOp(self.buffer.codegen(scope), llvm.LLVMPointerType.opaque())
        index = UnwrapOp.create(operands=[self.offset.codegen(scope)], result_types=[IntegerType(32)])
        dest = llvm.GEPOp.from_mixed_indices(base.results[0], [index.result], pointee_type=IntegerType(8))
        scope.region.last_block.add_ops([base, index, dest])
        return dest.results[0]


@dataclass
class LiteralWrite(StringWrite):
    data: bytes

    def codegen(self, scope):
        buffer = WrapOp.make(self.address(scope))
        scope.region.last_block.add_op(buffer)
        StringLiteral.write_bytes(scope, buffer.results[0], self.data)


@dataclass
class ByteWrite(StringWrite):
    source: SSAValue
    size: SSAValue

    def codegen(self, scope):
        copy = BufferCopyOp.create(operands=[self.source, self.address(scope), self.size])
        scope.region.last_block.add_op(copy)


class InterpolationCode:
    def __init__(self, string, scope):
        self.string = string
        self.scope = scope
        self.block = scope.region.last_block
        info = NodeInfo.from_info(string.info, "interp_buffer")
        self.buffer = Identifier(info, f"{string.info.id}_interp_buffer")
        self.bytes = string.integer("interp_total_bytes_start", 0)
        self.chars = string.integer("interp_total_chars_start", 0)
        self.writes = []

    def bind(self, suffix, raw):
        name = f"{self.string.info.id}_{suffix}"
        wrap = WrapOp.make(raw)
        self.block.add_op(wrap)
        self.scope.symbol_table[name] = wrap.results[0]
        self.scope.type_table[name] = Integer(32)
        return Identifier(NodeInfo.from_info(self.string.info, suffix), name)

    def advance(self, length, chars):
        index = len(self.writes)
        self.bytes = self.string.add(self.bytes, length, f"interp_total_bytes_{index}")
        self.chars = self.string.add(self.chars, chars, f"interp_total_chars_{index}")

    def append(self, index, part):
        if isinstance(part, StringLiteral):
            self.literal(index, part.value)
            return
        typ = part.exprtype(self.scope)
        if typ == Nil():
            part.codegen(self.scope)
            self.literal(index, "nil")
        elif isinstance(typ, (Integer, Float, Bool)):
            self.scalar(index, part, typ)
        else:
            self.text(index, part)

    def literal(self, index, text):
        if not text: return
        data = text.encode("utf-8")
        self.writes.append(LiteralWrite(self.buffer, self.bytes, data))
        length = self.string.integer(f"interp_literal_bytes_{index}", len(data))
        self.advance(length, self.string.integer(f"interp_literal_chars_{index}", len(text)))

    def call(self, name, *args):
        result = IntegerType(32)
        if name not in self.scope.comp_unit.codegenned:
            typ = llvm.LLVMFunctionType([arg.type for arg in args], result)
            declaration = llvm.FuncOp(name, typ, llvm.LinkageAttr("external"))
            self.scope.comp_unit.toplevel_ops.append(declaration)
            self.scope.comp_unit.codegenned.add(name)
            self.block.add_op(declaration)
        call = llvm.CallOp(name, *args, return_type=result)
        self.block.add_op(call)
        return call.results[0]

    def scalar(self, index, part, typ):
        value = part.codegen(self.scope)
        raw = UnwrapOp.create(operands=[value], result_types=[typ.base_typ()])
        self.block.add_op(raw)
        if isinstance(typ, Bool):
            start = self.scratch(5)
            self.formatted(index, start, self.call("FormatBool", start, raw.result))
        elif isinstance(typ, Float):
            self.floating(index, raw.result, typ)
        else:
            self.integer(index, raw.result, typ)

    def scratch(self, capacity):
        storage = AllocateOp.make(llvm.LLVMArrayType.from_size_and_type(capacity, IntegerType(8)))
        self.block.add_op(storage)
        return storage.results[0]

    def floating(self, index, number, typ):
        if typ.bitwidth < 64:
            extend = arith.ExtFOp(number, Float64Type())
            self.block.add_op(extend)
            number = extend.results[0]
        start = self.scratch(320)
        self.formatted(index, start, self.call("FormatFloat", start, number))

    def integer(self, index, number, typ):
        signed = typ.signedness.data == Signedness.SIGNED
        if typ.bitwidth < 64:
            extend = arith.ExtSIOp if signed else arith.ExtUIOp
            widened = extend(number, IntegerType(64))
            self.block.add_op(widened)
            number = widened.results[0]
        capacity = 40 if typ.bitwidth == 128 else 20
        end = llvm.GEPOp(self.scratch(capacity), [capacity], pointee_type=IntegerType(8))
        sign = llvm.ConstantOp(IntegerAttr.from_int_and_width(int(signed), 1), IntegerType(1))
        self.block.add_ops([end, sign])
        name = "FormatWideInteger" if typ.bitwidth == 128 else "FormatInteger"
        length = self.call(name, end.results[0], number, sign.results[0])
        zero = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 32), IntegerType(32))
        offset = arith.Subi(zero.results[0], length)
        start = llvm.GEPOp.from_mixed_indices(end.results[0], [offset.results[0]], pointee_type=IntegerType(8))
        self.block.add_ops([zero, offset, start])
        self.formatted(index, start.results[0], length)

    def formatted(self, index, source, length):
        size = arith.ExtUIOp(length, IntegerType(64))
        self.block.add_op(size)
        self.writes.append(ByteWrite(self.buffer, self.bytes, source, size.results[0]))
        count = self.bind(f"interp_primitive_bytes_{index}", length)
        self.advance(count, count)

    def text(self, index, part):
        value = self.string.assign(self.scope, f"interp_string_part_{index}", part)
        byte_info = NodeInfo.from_info(self.string.info, f"interp_byte_length_{index}")
        char_info = NodeInfo.from_info(self.string.info, f"interp_char_length_{index}")
        length = self.string.assign(self.scope, f"interp_string_bytes_{index}", MethodCall(byte_info, value, "byte_length", []))
        chars = self.string.assign(self.scope, f"interp_string_chars_{index}", MethodCall(char_info, value, "char_length", []))
        copy = self.string.string_copy(index, value, length, self.bytes)
        if copy.storage is not None:
            Assignment(copy.storage.info, copy.saved, copy.storage).codegen(self.scope)
            copy.write.codegen(self.scope)
        self.writes.append(copy.transfer or copy.write)
        self.advance(length, chars)

    def finish(self, typ):
        string = self.string
        total = string.assign(self.scope, "interp_total_bytes", self.bytes)
        chars = string.assign(self.scope, "interp_total_chars", self.chars)
        capacity = string.add(total, string.integer("interp_null_byte", 1), "interp_capacity")
        size = string.assign(self.scope, "interp_capacity", capacity)
        create = CreateBuffer(NodeInfo.from_info(string.info, "interp_create_buffer"), BYTE_BUFFER, size)
        buffer = string.assign(self.scope, "interp_buffer", create)
        for write in self.writes: write.codegen(self.scope)
        name = f"{string.info.id}_interp_string"
        return ObjectCreation(string.info, name, typ, [buffer, total, chars, size]).codegen(self.scope)


@dataclass
class InterpolatedStringLiteral(Expression):
    parts: tuple[Expression, ...]
    evaluation: tuple[Expression, ...] = field(default=(), init=False, repr=False, compare=False)

    @property
    def subexpressions(self):
        return [*self.parts]

    @property
    def evaluation_subexpressions(self):
        return self.evaluation or super().evaluation_subexpressions

    @property
    def created_ids(self):
        return {self.info.id, NodeInfo.from_info(self.info, "interp_create_buffer").id} | super().created_ids

    def codegen(self, scope):
        typ = self.exprtype(scope)
        output = InterpolationCode(self, scope)
        for i, part in enumerate(self.parts): output.append(i, part)
        return output.finish(typ)

    @cached_property
    def last_substitution(self):
        return max((i for i, part in enumerate(self.parts) if not isinstance(part, StringLiteral)), default=-1)

    def string_copy(self, index, value, size, offset):
        dest = Identifier(NodeInfo.from_info(self.info, "interp_buffer"), f"{self.info.id}_interp_buffer")
        info = NodeInfo.from_info(self.info, f"interp_copy_{index}")
        if index == self.last_substitution:
            return InterpolationStringCopy(MethodCall(info, value, "copy_into", [dest, offset]))
        # Finish this substitution before a later expression can change its source.
        buf = CreateBuffer(NodeInfo.from_info(info, "storage"), BYTE_BUFFER, size)
        saved = Identifier(NodeInfo.from_info(info, "saved"), f"{info.id}_saved")
        zero = self.integer(f"interp_zero_{index}", 0)
        write = MethodCall(info, value, "copy_into", [saved, zero])
        transfer = BufferCopyRange(NodeInfo.from_info(info, "transfer"), dest, "copy_from", [saved, zero, offset, size])
        return InterpolationStringCopy(write, buf, saved, transfer)

    def add(self, left, right, suffix):
        if self.is_zero(left): return right
        if self.is_zero(right): return left
        return Arithmetic(NodeInfo.from_info(self.info, suffix), left, "ADD", right)

    def assign(self, scope, suffix, expr):
        name = f"{self.info.id}_{suffix}"
        ident = Identifier(NodeInfo.from_info(self.info, suffix), name)
        assign = Assignment(NodeInfo.from_info(self.info, f"assign_{suffix}"), ident, expr)
        assign.codegen(scope)
        return ident

    def integer(self, suffix, value):
        return IntegerLiteral(NodeInfo.from_info(self.info, suffix), value, 32)

    def is_zero(self, expr):
        return isinstance(expr, IntegerLiteral) and expr.value == 0

    def exprtype(self, scope):
        self_type = scope.visible_fatptr(self.info, "String")
        self.parts = tuple(self.convert(scope, part, self_type) for part in self.parts)
        self.apply_constraints(scope, self_type)
        return self_type

    def convert(self, scope, part, target):
        typ = part.exprtype(scope)
        if typ == target or formats_as_string(typ): return part
        conversion = Into(NodeInfo.from_info(part.info, "interp"), part, target)
        conversion.exprtype(scope)
        return conversion

    def apply_constraints(self, scope, self_type):
        names = (
            f"{self.info.id}_interp_total_bytes",
            f"{self.info.id}_interp_total_chars",
            f"{self.info.id}_interp_capacity",
        )
        types = {name:Integer(32) for name in names}
        capacity_id = Identifier(NodeInfo.from_info(self.info, "interp_capacity"), names[2])
        create_buffer = CreateBuffer(NodeInfo.from_info(self.info, "interp_create_buffer"), BYTE_BUFFER, capacity_id)
        buffer_name = f"{self.info.id}_interp_buffer"
        old_type_table = scope.type_table.copy()
        scope.type_table.update(types)
        types[buffer_name] = create_buffer.exprtype(scope)
        scope.type_table = old_type_table
        buf_id = Identifier(NodeInfo.from_info(self.info, "interp_buffer"), buffer_name)
        total_id = Identifier(NodeInfo.from_info(self.info, "interp_total_bytes"), names[0])
        chars_id = Identifier(NodeInfo.from_info(self.info, "interp_total_chars"), names[1])
        string_name = f"{self.info.id}_interp_string"
        string = ObjectCreation(self.info, string_name, self_type, [buf_id, total_id, chars_id, capacity_id])
        facts = [
            (buffer_name, "==", create_buffer.info.id),
        ]
        evaluation = []
        calls = []
        copies = []
        for index, part in enumerate(self.parts):
            evaluation.append(part)
            if isinstance(part, StringLiteral) or formats_as_string(part.exprtype(scope)): continue
            part_name = f"{self.info.id}_interp_string_part_{index}"
            part_type = part.exprtype(scope)
            part_id = Identifier(NodeInfo.from_info(self.info, f"interp_string_part_{index}"), part_name)
            types[part_name] = part_type
            targets = type_region_param_names(scope, part_name, part_type)
            values = type_region_param_names(scope, part.info.id, part_type)
            facts.extend((target, "==", value) for target, value in zip(targets, values))
            byte_info = NodeInfo.from_info(self.info, f"interp_byte_length_{index}")
            char_info = NodeInfo.from_info(self.info, f"interp_char_length_{index}")
            copy_offset = self.integer(f"interp_copy_offset_{index}", 0)
            byte_call = MethodCall(byte_info, part_id, "byte_length", [])
            char_call = MethodCall(char_info, part_id, "char_length", [])
            size = self.integer(f"interp_copy_size_{index}", 0)
            copy = self.string_copy(index, part_id, size, copy_offset)
            evaluation.extend((byte_call, char_call))
            calls.extend((byte_call, char_call))
            copies.append(copy.transfer or copy.write)
            if copy.storage is None: continue
            types[copy.saved.name] = copy.storage.exprtype(scope)
            facts.append((copy.saved.name, "==", copy.storage.info.id))
            evaluation.extend((copy.storage, copy.write))
            calls.append(copy.write)
        evaluation.extend((create_buffer, *copies, string))
        self.evaluation = tuple(evaluation)
        self.typeflow_temp(scope, types, facts, [*calls, *copies, string])

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class CharLiteral(Expression):
    value: str

    @property
    def created_ids(self):
        return {self.info.id} | super().created_ids

    @property
    def n_codepoints(self):
        return len(self.value)

    @property
    def n_bytes(self):
        return len(self.value.encode('utf-8'))

    @property
    def codepoint(self):
        return ord(self.value)

    def codegen(self, scope):
        self.exprtype(scope)
        return self.implicit[0].codegen(scope)

    def exprtype(self, scope):
        if self.n_codepoints != 1:
            raise Exception(f"{self.info}: Character literal '{self.value}' is not a single Unicode codepoint; it is {self.n_codepoints}")
        typ = scope.visible_fatptr(self.info, "Character")
        if self.value.isascii() and typ.module.data == "lib.char":
            typ = FatPtr.with_path(FatPtr.basic("ASCIICharacter"), typ.path, typ.module)
        cp_info = NodeInfo.from_info(self.info, "codepoint")
        codepoint = IntegerLiteral(cp_info, self.codepoint, 32)
        char = ObjectCreation(self.info, self.info.id + "_char_literal", typ, [codepoint])
        self.typeflow_temp(scope, {}, [], [char])
        return typ

    def typeflow(self, scope):
        pass

@dataclass
class RangeLiteral(Expression):
    start: Expression
    end: Expression
    desugared: Expression = None

    @property
    def subexpressions(self):
        return [self.start, self.end]

    @property
    def created_ids(self):
        if self.desugared: return self.desugared.created_ids
        return {self.info.id} | super().created_ids

    def ensure_i32_args(self, scope):
        start_type = argument_type(scope, self.start, Integer(32))
        end_type = argument_type(scope, self.end, Integer(32))
        if start_type == Integer(32) and end_type == Integer(32): return
        raise Exception(f"{self.info}: Range literals take i32 arguments, not {start_type} and {end_type}")

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class InclusiveRangeLiteral(RangeLiteral):

    def constructor(self):
        if not self.desugared:
            args = [self.start, self.end, BoolLiteral(self.info, 1)]
            self.desugared = ObjectCreation(self.info, self.info.id + "_inclusive_range", FatPtr.basic("Range"), args)
        return self.desugared

    def codegen(self, scope):
        return self.constructor().codegen(scope)
    
    def exprtype(self, scope):
        self.ensure_i32_args(scope)
        return self.constructor().exprtype(scope)

@dataclass
class ExclusiveRangeLiteral(RangeLiteral):

    def constructor(self):
        if not self.desugared:
            args = [self.start, self.end, BoolLiteral(self.info, 0)]
            name = self.info.id + "_exclusive_range"
            self.desugared = ObjectCreation(self.info, name, FatPtr.basic("Range"), args)
        return self.desugared

    def codegen(self, scope):
        return self.constructor().codegen(scope)
    
    def exprtype(self, scope):
        self.ensure_i32_args(scope)
        return self.constructor().exprtype(scope)

@dataclass
class TupleLiteral(Expression):
    elems: tuple[Expression]

    @property
    def subexpressions(self):
        return [*self.elems]

    def codegen(self, scope):
        self_type = self.exprtype(scope)
        elems = [elem.codegen(scope) for elem in self.elems]
        elem_types = [elem.exprtype(scope) for elem in self.elems]
        unwrapped = [UnwrapOp.create(operands=[elem], result_types=[elem_types[i].base_typ()]) for (i, elem) in enumerate(elems)]
        operands = [unwrap.results[0] for unwrap in unwrapped]
        create_tuple = CreateTupleOp.make(operands, self_type)
        scope.region.last_block.add_ops([*unwrapped, create_tuple])
        return create_tuple.results[0]

    def exprtype(self, scope):
        self.apply_constraints(scope)
        return Tuple.make([elem.exprtype(scope) for elem in self.elems])

    def apply_constraints(self, scope):
        for i, elem in enumerate(self.elems):
            index_string = self.info.id + "." + str(i)
            condition = Condition.references(scope.simplify(elem.exprtype(scope)))
            scope.points_to_facts.add((index_string, "==", elem.info.id), condition)
            scope.points_to_facts.add((self.info.id, "<", index_string), condition)

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class FunctionLiteral(Expression):
    name: str
    params: tuple['VarDecl']
    arity: int
    body: BlockNode
    _return_type: TypeAttribute
    yield_type: TypeAttribute

    def __init__(self, info, name, params, body, yield_type, uses=None):
        self.info = info
        self.name = name
        self.params = params
        self.arity = len(params)
        self.body = body
        self.yield_type = yield_type
        self.uses = default_uses(info) if uses is None else uses
        self.inferred = Constraints()
        self._return_type = Any()
        self.has_return = False
        self.insertion_points = {}
        self.region_mapping = {}
        self.borrowed_regions = set()
        self.liveness_at_start = {}
        self.lifetime_checked = False
        self.output_region_slots = ()

    @property
    def definition(self):
        return self

    def codegen(self, scope):
        if self.name in scope.comp_unit.codegenned: return
        body_scope = Scope(scope, method=self)
        body_scope.behavior = None
        body_scope.set_region_plan(self)
        body_scope.type_table = {}
        body_scope.symbol_table = {}
        body_scope.set_live_regions(self.liveness_at_start)
        body_scope.type_context = body_scope.region.block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        self.wrap_params(body_scope)
        body_scope.receive_handlers(self.uses)
        body_scope.receive_output_regions(self.output_region_slots)
        body_scope.codegen_body(self.body)
        attr_dict = {
            "func_name":StringAttr(self.name),
            "result_type":self.return_type().base_typ() if self.return_type() else llvm.LLVMVoidType(),
            "yield_type":scope.simplify(self.yield_type)
        }
        if body_scope.type_captures: attr_dict["type_context"] = UnitAttr()
        else: body_scope.region.block.erase_arg(body_scope.type_context)
        func_op = FunctionDefOp.create(attributes=attr_dict, regions=[body_scope.region])
        scope.comp_unit.toplevel_ops.append(func_op)
        addr_of = AddrOfOp.from_string(self.name)
        scope.region.last_block.add_ops([func_op, addr_of])
        code = addr_of.results[0]
        if body_scope.type_captures:
            region = scope.region_for_expr(self.info.id)
            values = [scope.get_parameterization(typ) for typ in body_scope.type_captures]
            context = CaptureTypesOp.build(operands=[region, values], result_types=[llvm.LLVMPointerType.opaque()])
            trampoline = TrampolineOp.build(operands=[code, context.result, region], result_types=[llvm.LLVMPointerType.opaque()])
            scope.region.last_block.add_ops([context, trampoline])
            code = trampoline.result
        alloca = AllocateOp.make(llvm.LLVMPointerType.opaque())
        store = llvm.StoreOp(code, alloca.results[0])
        scope.region.last_block.add_ops([alloca, store])
        scope.comp_unit.codegenned.add(self.name)
        return alloca.results[0]

    def wrap_params(self, body_scope):
        body_block = body_scope.region.block
        for i, param in enumerate(self.params):
            param_type = param.type(body_scope.type_env)
            arg = body_block.insert_arg(param_type.base_typ(), i + 1)
            refer = WrapOp.make(arg, param_type)
            body_block.add_ops([refer])
            body_scope.symbol_table[param.name] = refer.results[0]
            body_scope.type_table[param.name] = param_type

    def insert_implicit_return(self, scope):
        if self.has_return: return
        last_stmt = self.body.statements[-1] if self.body.statements else None
        if isinstance(last_stmt, ReturnValue):
            self.has_return = True
            self._return_type = last_stmt.result_type
            return
        if isinstance(last_stmt, Return):
            self.has_return = True
            self._return_type = None
            return
        ret_info = NodeInfo.from_info(self.info, "implicit_return")
        if isinstance(last_stmt, ExpressionStatement) and last_stmt.result_type and last_stmt.result_type != llvm.LLVMVoidType():

            self.body.statements[-1] = ReturnValue(ret_info, last_stmt.expr)
            self.has_return = True
            self._return_type = last_stmt.result_type
            self.body.statements[-1].typeflow(scope)
            return
        self.body.statements.append(Return(ret_info))
        self.has_return = True
        self._return_type = None
        self.body.statements[-1].typeflow(scope)

    def typeflow(self, scope):
        self.exprtype(scope)

    def check_lifetime_constraints(self, body_scope):
        if self.lifetime_checked: return
        output_layout = body_scope.type_env.region_layout("ret", self.return_type())
        result_layout = RegionResult.for_type(body_scope.type_env, self._return_type)
        runtime_outputs = tuple(dict.fromkeys((*output_layout.names, *result_layout.names(body_scope.type_env, "ret"))))
        extra_outputs = set(runtime_outputs) - set(output_layout.names)
        self.output_region_slots = (*output_layout.slots, "cont") if self.uses else output_layout.slots
        self.output_region_slots = (*self.output_region_slots, *(name for name in runtime_outputs if name in extra_outputs))
        found_facts = body_scope.points_to_facts.copy()
        for required_name in body_scope.required_region_names:
            found_facts.add((required_name, "==", required_name))
        param_names = [*function_entry_region_names(self, body_scope), *output_layout.names]
        runtime_names = list(dict.fromkeys((*param_names, *runtime_outputs)))
        if extra_outputs: found_facts = preserve_output_destinations(found_facts, Constraints(), param_names, runtime_outputs)
        returned = self.return_type()
        live_at_return = {"ret":True} if returned and not is_value_type(returned) else {}
        if self.uses:
            entries = function_entry_region_names(self, body_scope)
            roots = {param.name:param.type(body_scope.type_env) for param in self.params}
            roots.update({handler.root:handler.typ for handler in body_scope.handlers.values()})
            captures = body_scope.type_env.can_capture(handler.typ for handler in body_scope.handlers.values())
            mentioned = any(lhs != rhs and "cont" in (lhs, rhs) for lhs, _op, rhs in found_facts._set)
            live_at_return.update({name:True for name in entries if name != "cont" or captures or mentioned})
            held = body_scope.type_env.handler_effects({handler.root:handler.typ for handler in body_scope.handlers.values()})
            found_facts = found_facts.union(held)
            found_facts = captured_region_facts(self.body, found_facts, set(param_names), body_scope.captures)
            found_facts = coalesce_output_regions(found_facts, runtime_names, live_at_return, runtime_names, self.info)
        discovered_graph = PointsToGraph(found_facts, runtime_names)
        record_lifetime_results(self, self.body, discovered_graph, live_at_return, body_scope.captures.borrowed, body_scope.type_env)
        references = PointsToGraph(found_facts.facts_only(), param_names)
        self.inferred = references.as_constraints(param_names)
        names = sorted(set(param_names) & set(discovered_graph.var_mapping))
        regions = discovered_graph.var_mapping
        aliases = references.var_mapping
        pairs = ((a, b) for a, b in combinations(names, 2) if regions[a] == regions[b] and aliases[a] != aliases[b])
        self.inferred = Constraints(self.inferred._set, region_merges=pairs, guards=self.inferred.guards)
        record_region_signature(self, body_scope, runtime_outputs, found_facts, result_layout)
        self.lifetime_checked = True

    def return_type(self):
        return self._return_type

    def exprtype(self, scope):
        if self.uses and any(param.name == "cont" for param in (*self.params, *self.uses)):
            raise Exception(f"{self.info}: cont is reserved for the continuation region in effectful functions.")
        body_scope = Scope(scope, method=self)
        body_scope.behavior = None
        body_scope.points_to_facts = Constraints()
        body_scope.type_table = {}
        body_scope.symbol_table = {}
        param_types = [param.type(body_scope.type_env) for param in self.params]
        for i, param in enumerate(self.params):
            param.typeflow(body_scope)
            body_scope.type_table[param.name] = param_types[i]
        body_scope.receive_handlers(self.uses)
        self.body.typeflow(body_scope)
        self.insert_implicit_return(body_scope)
        self.check_lifetime_constraints(body_scope)
        return_type = self.return_type() if self.return_type() else Nothing()
        uses = {param.name:param.type(body_scope.type_env) for param in self.uses}
        mapping = {param.name:f"arg${i}" for i, param in enumerate(self.params)}
        mapping.update({name:name for name in (*uses, "ret", "cont")})
        inferred = self.inferred.map(mapping)
        guards = encode_guards(inferred.guards)
        yielded = scope.simplify(self.yield_type)
        typ = Function.make(param_types, yielded, return_type, uses, inferred._set, inferred.region_merges, guards=guards)
        return scope.type_env.visible_type(self.info, typ)

@dataclass
class Identifier(Expression):
    name: str
    function: Optional["FunctionIdentifier"] = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        self.info = NodeInfo(self.name, self.info.filepath, self.info.line_number)

    @property
    def used_ids(self):
        return self.function.used_ids if self.function else super().used_ids

    def codegen(self, scope):
        if self.name in scope.handlers: return scope.handler_reference(self.name)
        if "@" in self.name and scope.cls and "self" in scope.symbol_table: return FieldIdentifier(self.info, self.name).codegen(scope)
        if self.name in scope.symbol_table: return scope.symbol_table[self.name]
        return (self.function or FunctionIdentifier(self.info, self.name)).codegen(scope)

    def ensure_previously_declared(self, scope):
        if (self.name not in scope.type_table) and (self.name not in scope.functions):
            raise Exception(f"{self.info}: identifier {self.name} not previously declared!")

    def exprtype(self, scope):
        self.function = None
        # setup_init withholds self during typeflow while the fields are being assigned.
        if self.name == "self" and self.name not in scope.type_table and scope.method and scope.method.definition.name == "init":
            scope.method.ensure_proper_init(scope, self.info)
            return scope.simplify(FatPtr.basic("Self"))
        if self.name in scope.handlers:
            handler = scope.handlers[self.name]
            self.info = NodeInfo(handler.root, self.info.filepath, self.info.line_number)
            return handler.typ
        if "@" in self.name and scope.cls and "self" in scope.type_table:
            return FieldIdentifier(self.info, self.name).exprtype(scope)
        self.ensure_previously_declared(scope)
        if self.name in scope.type_table:
            self.info = NodeInfo(scope.local_root(self.name), self.info.filepath, self.info.line_number)
            return scope.type_env.visible_type(self.info, scope.type_table[self.name])
        if self.name in scope.functions:
            self.function = FunctionIdentifier(self.info, self.name)
            return self.function.exprtype(scope)

@dataclass
class FieldIdentifier(Identifier):

    def codegen(self, scope):
        field = next(iter(field for field in scope.cls.fields() if field.declaration.name == self.name))
        offset = IntegerAttr.from_int_and_width(field.offset, IntegerType(64))
        vtable_bytes = IntegerAttr.from_int_and_width(scope.cls.vtable_size() * 8, 32)
        original_type = field.declaration.type(scope.type_env)
        specialized_type = field.type()
        attr_dict = {"offset":offset, "vtable_bytes":vtable_bytes, "original_type":original_type.base_typ()}
        self_val = scope.symbol_table["self"]

        if isinstance(original_type, FatPtr):
            attr_dict["assumed_type"] = original_type.symbol()

        get = GetFieldOp.create(operands=[self_val], attributes=attr_dict, result_types=[original_type])
        if not isinstance(original_type, TypeParameter):
            scope.region.last_block.add_op(get)
            return get.results[0]

        cast = scope.cast(get.results[0], original_type, specialized_type)
        scope.region.last_block.add_ops([get, cast])
        return cast.results[0]

    def ensured_field_declared(self, scope, field):
        if not field:
            raise Exception(f"{self.info}: field {self.name} used but not declared in class {scope.cls}")

    def exprtype(self, scope):
        field = next(iter(field for field in scope.cls.fields() if field.declaration.name == self.name), None)
        self.ensured_field_declared(scope, field)
        field.check_access(self.info)
        return scope.type_env.visible_type(self.info, field.type())

@dataclass
class FunctionIdentifier(Identifier):
    function_path: Optional[Path] = None

    @property
    def used_ids(self):
        # A static code address does not keep a caller's allocation region alive.
        return set()

    def codegen(self, scope):
        func = scope.get_function(self.info, self.name, self.function_path)
        addr_of = AddrOfOp.from_string(func.symbol_name())
        wrap = WrapOp.make(addr_of.results[0])
        scope.region.last_block.add_ops([addr_of, wrap])
        return wrap.results[0]

    def exprtype(self, scope):
        func = scope.get_function(self.info, self.name, self.function_path)
        type_env = scope.comp_unit.repository.current_program_context(scope.comp_unit, current_path=func.info.filepath)[1].type_env
        return_type = type_env.simplify(func.return_type()) if func.return_type() else Nothing()
        params = [param.type(type_env) for param in func.params]
        uses = {param.name:param.type(type_env) for param in func.uses}
        mapping = {param.name:f"arg${i}" for i, param in enumerate(func.params)}
        mapping.update({name:name for name in (*uses, "ret", "cont")})
        facts = func.constraints.map(mapping)
        yielded = type_env.simplify(func.yield_type)
        guards = encode_guards(facts.guards)
        typ = Function.make(params, yielded, return_type, uses, facts._set, facts.region_merges, facts.alias_groups, guards)
        return scope.type_env.visible_type(self.info, typ)

@dataclass
class ExportList(Statement):
    names: tuple[QualifiedName, ...]

@dataclass
class NoExportList(Statement):
    names: tuple[QualifiedName, ...]

@dataclass
class Alias(Statement):
    name: str
    meaning: TypeAttribute

@dataclass
class TypeCheck(Expression):
    left: Expression
    right: TypeAttribute

    @property
    def subexpressions(self):
        return [self.left]

    def codegen(self, scope):

        left_type = self.left.exprtype(scope)
        leftval = self.left.codegen(scope)

        right_type = scope.simplify(self.right)

        # Concrete builtins have a statically known runtime type; Any must inspect its tag.
        nil_buffer_check = isinstance(left_type, Buffer) and right_type == Nil()
        if right_type == Any() or (not nil_buffer_check and left_type != Any() and left_type in builtin_types.values()):
            return self.resolve_statically(left_type, right_type, scope)

        if scope.type_env.tests_presence(left_type, right_type):
            check_flag = CheckFlagOp.present(leftval)
        else:
            needs_descriptor = isinstance(right_type, (TypeParameter, SelfType, FatPtr))
            parameterization = scope.get_parameterization(right_type) if needs_descriptor else None
            check_flag = CheckFlagOp.make(leftval, left_type, right_type, parameterization)
        scope.region.last_block.add_op(check_flag)
        return check_flag.results[0]

    def resolve_statically(self, left_type, right_type, scope):
        result = 1 if scope.subtype(left_type, right_type) else 0
        attr_dict = {"value": IntegerAttr.from_int_and_width(result, 1), "typ":IntegerType(1)}
        const_op = LiteralOp.create(result_types=[Bool()], attributes=attr_dict)
        scope.region.last_block.add_op(const_op)
        return const_op.results[0]

    def ensure_rhs_simple(self):
        if isinstance(self.right, Union) or isinstance(self.right, Intersection):
            raise Exception(f"{self.info}: Cannot type-check {self.right} yet.")

    def narrow_true(self, scope, codegen=False):
        if not isinstance(self.left, Identifier): return None
        if "@" in self.left.name: return None
        if self.left.name not in scope.type_table: return None
        old_typ = scope.type_table[self.left.name]
        right_type = scope.simplify(self.right)
        intersection = Intersection.from_list([right_type, old_typ])
        new_typ = scope.simplify(intersection)

        # special-cased for checking C functions which return null pointers
        if isinstance(old_typ, Buffer) and right_type == Nil(): new_typ = Nil()

        # Usually means a programmer error; might want to error out
        if new_typ == Nothing():
            debug_print(f'{self.info}: narrowed {old_typ} & {right_type} to Nothing')
            #if scope.subtype(right_type, old_typ):
                #debug_print(f'{right_type} is a subtype of {old_typ}')
            #else:
                #debug_print(f'{right_type} is not a subtype of {old_typ}')
                #debug_print(f'{right_type} ancestors: {scope.ancestors(right_type)}')
                #debug_print(old_typ in scope.ancestors(right_type))
        add_downcast_region_facts(scope, self.left.name, old_typ, new_typ)
        scope.type_table[self.left.name] = new_typ
        if codegen and new_typ != old_typ:
            cast = scope.cast(scope.symbol_table[self.left.name], old_typ, new_typ)
            scope.region.first_block.add_op(cast)
            scope.symbol_table[self.left.name] = cast.results[0]
        #print(f"narrowed {self.left.name} from {old_typ} to {new_typ} in true branch")
        return

    def narrow_false(self, scope, codegen=False):
        if not isinstance(self.left, Identifier): return None
        if "@" in self.left.name: return None
        if self.left.name not in scope.type_table: return None
        old_typ = scope.type_table[self.left.name]
        right_type = scope.simplify(self.right)
        new_typ = old_typ

        # Pare off a branch of a union type with an "is not" check
        if isinstance(old_typ, Union) and right_type in old_typ.types.data:
            new_typ = scope.simplify(Union.from_list([t for t in old_typ.types.data if t != right_type]))

        # special-cased for checking C functions which return null pointers
        if isinstance(old_typ, Buffer) and right_type == Nil(): new_typ = old_typ

        scope.type_table[self.left.name] = new_typ
        if codegen and new_typ != old_typ:
            cast = scope.cast(scope.symbol_table[self.left.name], old_typ, new_typ)
            scope.region.first_block.add_op(cast)
            scope.symbol_table[self.left.name] = cast.results[0]
        #print(f"narrowed {self.left.name} from {old_typ} to {new_typ} in false branch")
        return

    def exprtype(self, scope):
        self.ensure_rhs_simple()
        self.left.exprtype(scope)
        right_type = scope.simplify(self.right)
        right_type = scope.type_env.validated_type(self.info, right_type)
        scope.type_env.visible_type(self.info, right_type)
        return Bool()

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class NegatedTypeCheck(TypeCheck):

    def codegen(self, scope):
        # "x is not T" == "not x is T"
        false = BoolLiteral(self.info, 0)
        typecheck = TypeCheck(self.info, self.left, self.right)
        return Comparison(self.info, false, "EQ", typecheck).codegen(scope)

    def narrow_true(self, scope, codegen=False):
        super().narrow_false(scope, codegen)

    def narrow_false(self, scope, codegen=False):
        super().narrow_true(scope, codegen)

@dataclass
class TupleToBuffer(Expression):
    tupl: Expression
    on_stack: bool

    @property
    def subexpressions(self):
        return [self.tupl]

    def codegen(self, scope):
        tuple_type = self.tupl.exprtype(scope)
        tupl = self.tupl.codegen(scope)
        alloc_type = tuple_type if not tuple_type.is_bitvector else Tuple.make([Integer(8) for t in tuple_type.types.data])

        # box onto heap
        if not self.on_stack:
            malloc = MallocOp.make(alloc_type)
            if tuple_type.is_bitvector:
                memcpy = StoreBoolBufferOp.make(tupl, malloc.results[0], tuple_type)
            else:
                memcpy = MemCpyOp.make(tupl, malloc.results[0], tuple_type.base_typ())
            scope.region.last_block.add_ops([malloc, memcpy])
            tupl = malloc

        if tuple_type.is_bitvector and self.on_stack:
            new_alloca = AllocateOp.make(alloc_type.base_typ())
            mov = StoreBoolBufferOp.make(tupl, new_alloca.results[0], tuple_type)
            scope.region.last_block.add_ops([new_alloca, mov])
            tupl = new_alloca

        alloca = AllocateOp.make(llvm.LLVMPointerType.opaque())
        store = llvm.StoreOp(tupl, alloca.results[0])
        scope.region.last_block.add_ops([alloca, store])
        return alloca.results[0]

    def exprtype(self, scope):
        tuple_type = self.tupl.exprtype(scope)        
        elem_type = tuple_type.types.data[0]
        return Buffer([elem_type])

@dataclass
class TupleToArray(Expression):
    tupl: Expression
    on_stack: bool

    @property
    def subexpressions(self):
        return [self.tupl]

    def codegen(self, scope):
        tuple_type = self.tupl.exprtype(scope)        
        elem_type = self.elem_type(tuple_type, scope)
        buf = TupleToBuffer(NodeInfo.from_info(self.info, "cast"), self.tupl, self.on_stack)
        sizelit = IntegerLiteral(NodeInfo.from_info(self.info, "size"), len(tuple_type.types.data), 32)
        capacitylit = IntegerLiteral(NodeInfo.from_info(self.info, "capacity"), len(tuple_type.types.data), 32)
        ary = ObjectCreation(self.info, self.info.id + "_tuple_to_array", FatPtr.generic("Array", [elem_type]), [buf, sizelit, capacitylit])
        return ary.codegen(scope)

    def elem_type(self, tuple_type, scope):
        return scope.simplify(Union.from_list(tuple_type.types.data))

    def exprtype(self, scope):
        tuple_type = self.tupl.exprtype(scope)
        elem_type = self.elem_type(tuple_type, scope)
        return scope.visible_fatptr(self.info, "Array", [elem_type])


def formats_as_string(typ):
    return isinstance(typ, (Integer, Float, Bool)) or typ == Nil()


def string_type_visible(scope, info):
    try:
        scope.visible_fatptr(info, "String")
        return True
    except Exception:
        return False


@dataclass
class As(Expression):
    operand: Expression
    typ: TypeAttribute
    force: bool = False
    formatting: Optional[InterpolatedStringLiteral] = field(default=None, init=False)

    @property
    def subexpressions(self):
        return [self.formatting] if self.formatting else [self.operand]

    def conform_integer_literal(self, to_typ):
        if not isinstance(self.operand, IntegerLiteral):
            return False
        if not isinstance(to_typ, Integer):
            return False
        to_signed = to_typ.signedness.data == Signedness.SIGNED
        if self.force:
            self.operand.reinterpret(to_typ.bitwidth, to_signed)
            return True
        self.operand.width = to_typ.bitwidth
        self.operand.signed = to_signed
        return True

    def string_unambiguous(self, scope):
        return string_type_visible(scope, self.info)

    def check_native_function(self, from_typ, to_typ):
        # A native address provides neither handler bindings nor the returned-region protocol.
        if from_typ.bitwidth != 64:
            raise Exception(f"{self.info}: Native function addresses must be i64 or u64.")
        if to_typ.uses.data:
            raise Exception(f"{self.info}: Native function signatures must specify uses ().")
        if to_typ.yield_type not in (Any(), Nothing()):
            raise Exception(f"{self.info}: Native functions cannot yield.")
        if any(not isinstance(typ, (Integer, Float, Buffer)) for typ in to_typ.param_types.data):
            raise Exception(f"{self.info}: Native function parameters must be integers, floats, or Buffers.")
        if to_typ.return_type != Nothing() and not isinstance(to_typ.return_type, (Integer, Float)):
            raise Exception(f"{self.info}: Native function results must be integers, floats, or void.")
        integers = (typ for typ in to_typ.signature_types if isinstance(typ, Integer))
        if any(typ.bitwidth not in (8, 16, 32, 64) for typ in integers):
            raise Exception(f"{self.info}: Native function integers must be 8, 16, 32, or 64 bits wide.")

    def codegen(self, scope):

        to_typ = self.exprtype(scope)
        operand_type = self.operand.exprtype(scope)
        if self.formatting: return self.formatting.codegen(scope)
            
        if self.conform_integer_literal(to_typ):
            operand = self.operand.codegen(scope)
            return operand

        to_integer = isinstance(to_typ, Integer)
        if isinstance(self.operand, CharLiteral) and to_integer:
            return self.character_integer(to_typ).codegen(scope)

        operand = self.operand.codegen(scope)
        
        if operand_type == to_typ: return operand
        
        cast = scope.cast(operand, operand_type, to_typ)
        scope.region.last_block.add_op(cast)
        return cast.results[0]

    def exprtype(self, scope):
        to_typ = scope.simplify(self.typ)
        to_typ = scope.type_env.validated_type(self.info, to_typ)
        scope.type_env.visible_type(self.info, to_typ)
        self.operand.bind_type(scope, to_typ)
        if self.conform_integer_literal(to_typ):
            return self.operand.exprtype(scope)
        operand_type = self.operand.exprtype(scope)
        if not operand_type or operand_type == llvm.LLVMVoidType():
            raise Exception(f"{self.info}: Cannot cast Nothing to {to_typ}.")
        stringable = formats_as_string(operand_type)
        if stringable and is_named_fatptr(to_typ, "String") and self.string_unambiguous(scope):
            if not self.formatting: self.formatting = InterpolatedStringLiteral(self.info, (self.operand,))
            return self.formatting.exprtype(scope)
        to_integer = isinstance(to_typ, Integer)
        if operand_type == to_typ:
            if not is_value_type(operand_type): scope.points_to_facts.add((self.info.id, "==", self.operand.info.id))
            return operand_type
        from_integer = isinstance(operand_type, Integer)
        if from_integer and isinstance(to_typ, Function):
            self.check_native_function(operand_type, to_typ)
            return to_typ
        if from_integer and to_integer:
            from_min, from_max = operand_type.value_range()
            to_min, to_max = to_typ.value_range()
            if not self.force and (from_min < to_min or from_max >= to_max):
                raise Exception(f"{self.info}: Cannot cast {operand_type} to {to_typ} as the value range of the former [{from_min}, {from_max}) is not within the value range of the latter [{to_min}, {to_max})")
            return to_typ
        to_float = isinstance(to_typ, Float)
        if from_integer and to_float: return to_typ
        if isinstance(operand_type, Float) and to_float:
            if self.force or operand_type.bitwidth <= to_typ.bitwidth or isinstance(self.operand, DoubleLiteral): return to_typ

        if isinstance(self.operand, CharLiteral) and to_integer:
            return self.character_integer(to_typ).exprtype(scope)

        if not scope.subtype(operand_type, to_typ):
            raise Exception(f"{self.info} Can't cast {operand_type} to {to_typ}")
        if not is_value_type(operand_type) and not is_value_type(to_typ):
            scope.points_to_facts.add((self.info.id, "==", self.operand.info.id))
        return to_typ

    def character_integer(self, typ):
        return IntegerLiteral(self.info, self.operand.codepoint, typ.bitwidth, typ.signedness.data == Signedness.SIGNED)

@dataclass
class Into(Expression):
    operand: Expression
    typ: TypeAttribute
    method: "Expression" = None

    @property
    def subexpressions(self):
        if self.method: return [self.method]
        return [self.operand]

    def codegen(self, scope):
        to_type = self.exprtype(scope)
        operand_type = self.operand.exprtype(scope)
        if not self.method:
            if operand_type == to_type: return self.operand.codegen(scope)
            raise Exception(f"{self.info}: Internal error: conversion to {to_type} was not resolved")
        method_return_type = self.method.exprtype(scope)
        converted = self.method.codegen(scope)
        if method_return_type == to_type: return converted

        # If the conversion method returned a subtype, we must upcast to the desired type
        cast = scope.cast(converted, method_return_type, to_type)
        scope.region.last_block.add_op(cast)
        return cast.results[0]

    def exprtype(self, scope):
        if self.method:
            self.method.exprtype(scope)
            return scope.simplify(self.typ)
        operand_type = self.operand.exprtype(scope)
        to_type = scope.type_env.qualify(self.typ, self.info)
        direct_type = self.exact_target_type(scope, to_type)

        if operand_type == direct_type:
            if not is_value_type(direct_type): scope.points_to_facts.add((self.info.id, "==", self.operand.info.id))
            return direct_type
        if self.can_format_to_string(scope, operand_type, to_type):
            self.method = InterpolatedStringLiteral(self.info, (self.operand,))
            return self.method.exprtype(scope)

        # Precedence order: 1) .to_ method 2) .from_ method 3) constructor

        to_method = self.find_to_method(scope, operand_type, to_type)
        if to_method:
            self.method = to_method
            return scope.simplify(self.typ)

        from_method = self.find_from_method(scope, operand_type, to_type)
        if from_method:
            self.method = from_method
            return scope.simplify(self.typ)

        constructor = self.find_constructor(scope, operand_type, to_type)
        if constructor:
            self.method = constructor
            return scope.simplify(self.typ)

        raise Exception(f"{self.info}: There are no {operand_type}.to_ methods or {to_type}.from_ methods that are applicable")

    def exact_target_type(self, scope, to_type):
        if self.generic_target_class(scope, to_type): return None
        return scope.type_env.validated_type(self.info, to_type)

    def can_format_to_string(self, scope, operand_type, to_type):
        if not formats_as_string(operand_type): return False
        if not is_named_fatptr(to_type, "String"): return False
        return string_type_visible(scope, self.info)

    def deduce_from_type(self, scope, target_class, candidate_behaviors, operand_type):
        target_type = target_class.type()
        candidate_types = (self.deduced_types_for_behavior(scope, target_type, behavior, operand_type) for behavior in candidate_behaviors)
        deduced_types = set().union(*candidate_types)
        return self.validate_deduced_type(scope, operand_type, target_type, deduced_types)

    def deduce_to_type(self, scope, target_class, candidate_behaviors, operand_type):
        target_type = target_class.type()
        candidate_types = [behavior.specialized_return_type(operand_type, [], scope) for behavior in candidate_behaviors]
        deduced_types = {t for t in candidate_types if scope.matches(t, target_type)}
        return self.validate_deduced_type(scope, operand_type, target_type, deduced_types)

    def validate_deduced_type(self, scope, operand_type, target_type, deduced_types):
        if len(deduced_types) == 0: return None
        if len(deduced_types) != 1:
            raise Exception(f"{self.info}: Could not deduce a unique target type for {target_type.cls.data} from argument type {operand_type}")
        return scope.type_env.validated_type(self.info, next(iter(deduced_types)))

    def deduced_types_for_behavior(self, scope, target_type, behavior, operand_type):
        deduced_types = set()
        for method in behavior.methods:
            param_types = method.param_types()
            if len(param_types) != 1: continue
            ancestor = next((anc for anc in scope.ancestors(operand_type) if scope.matches(anc, param_types[0])), None)
            if not ancestor: continue
            deduced_types.add(scope.specialize(param_types, [ancestor], target_type))
        return deduced_types

    def generic_target_class(self, scope, to_type):
        if not isinstance(to_type, FatPtr): return None
        to_class = scope.get_class(self.info, to_type)
        if to_type.type_params != NoneAttr(): return None
        if len(to_class.type_parameters) == 0: return None
        return to_class

    # see if there is a .to_ method on the operand that returns the rhs type
    def find_to_method(self, scope, operand_type, to_type):
        if not isinstance(operand_type, FatPtr): return None
        operand_class = scope.get_class(self.info, operand_type)
        candidate_behaviors = [behavior for behavior in operand_class.behaviors if behavior.name.startswith("to_") and behavior.arity == 0]
        to_class = self.generic_target_class(scope, to_type)
        if to_class:
            to_type = self.deduce_to_type(scope, to_class, candidate_behaviors, operand_type)
            if not to_type: return None
            self.typ = to_type
        to_type = scope.type_env.validated_type(self.info, to_type)
        candidate_behaviors = [behavior.bind_types(scope, expected=to_type) for behavior in candidate_behaviors]
        candidate_behaviors = [behavior for behavior in candidate_behaviors if behavior is not None]
        candidate_behaviors = [behavior for behavior in candidate_behaviors if behavior.applicable(operand_type, scope, behavior.name, [])]
        candidate_behaviors = [behavior for behavior in candidate_behaviors if scope.subtype(behavior.specialized_return_type(operand_type, [], scope), to_type)]
        if len(candidate_behaviors) == 0: return None
        if len(candidate_behaviors) > 1:
            candidate_behaviors = [behavior for behavior in candidate_behaviors if behavior.specialized_return_type(operand_type, [], scope) == to_type]
        if len(candidate_behaviors) != 1:
            raise Exception(f"{self.info}: There are multiple equally applicable {operand_type}.to_ methods that return a subtype of {to_type}")
        to_behavior = candidate_behaviors[0]
        call = MethodCall(self.info, self.operand, to_behavior.name, [])
        call.bind_type(scope, to_type)
        call.exprtype(scope)
        return call

    # see if there is a .from_ ClassMethod on the target type that accepts the operand type
    def find_from_method(self, scope, operand_type, to_type):
        if not isinstance(to_type, FatPtr): return None
        to_class = scope.get_class(self.info, to_type)
        candidate_behaviors = [behavior for behavior in to_class.behaviors if behavior.name.startswith("_Self_from_") and behavior.arity == 1]
        if self.generic_target_class(scope, to_type):
            to_type = self.deduce_from_type(scope, to_class, candidate_behaviors, operand_type)
            if not to_type: return None
            self.typ = to_type
        else:
            to_type = scope.type_env.validated_type(self.info, to_type)
        candidate_behaviors = [behavior for behavior in candidate_behaviors if behavior.applicable(to_type, scope, behavior.name, [operand_type])]
        if len(candidate_behaviors) == 0: return None
        if len({behavior.name for behavior in candidate_behaviors}) > 1:
            raise Exception(f"{self.info}: There are multiple equally applicable {to_type}.from_ methods that accept {operand_type}")
        from_behavior = candidate_behaviors[0]
        call = ClassMethodCall(self.info, to_type, from_behavior.name.replace("_Self_",""), [self.operand])
        call.exprtype(scope)
        return call

    # see if the target type has a constructor that accepts the operand type
    def find_constructor(self, scope, operand_type, to_type):
        if not isinstance(to_type, FatPtr): return None
        to_class = scope.get_class(self.info, to_type)
        candidate_behaviors = [behavior for behavior in to_class.behaviors if behavior.name in ("_Self_new", "init") and behavior.arity == 1]
        if self.generic_target_class(scope, to_type):
            if len(candidate_behaviors) == 0: return None
            call = ObjectCreation(self.info, self.info.id + "_into_constructor", to_type, [self.operand])
            self.typ = call.exprtype(scope)
            return call
        to_type = scope.type_env.validated_type(self.info, to_type)
        applicable = [behavior for behavior in candidate_behaviors if behavior.applicable(to_type, scope, behavior.name, [operand_type])]
        if len(applicable) == 0: return None
        call = ObjectCreation(self.info, self.info.id + "_into_constructor", to_type, [self.operand])
        call.exprtype(scope)
        return call

@dataclass
class Splat(Expression):
    lanes: Expression
    value: Expression

    @property
    def subexpressions(self):
        return [self.value]

    def codegen(self, scope):
        val = self.value.codegen(scope)
        elem_type = self.value.exprtype(scope)
        tup_typ = Tuple.make([elem_type for i in range(self.lanes.value)])
        splat_op = SplatOp.make(val, elem_type, tup_typ, self.lanes.value)
        scope.region.last_block.add_op(splat_op)
        return splat_op.results[0]

    def exprtype(self, scope):
        if not isinstance(self.lanes, IntegerLiteral):
            raise Exception(f"{self.info}: left-hand side of 'of' literal must be an integer literal")
        self.lanes.check_count()
        val_type = self.value.exprtype(scope)
        return Tuple.make([val_type for i in range(self.lanes.value)])

@dataclass
class Ramp(Expression):
    lanes: Expression
    value: Expression

    @property
    def subexpressions(self):
        return [self.value]

    def codegen(self, scope):
        val = self.value.codegen(scope)
        elem_type = self.value.exprtype(scope)
        tup_typ = Tuple.make([elem_type for i in range(self.lanes.value)])
        splat_op = RampOp.make(val, elem_type, tup_typ, self.lanes.value)
        scope.region.last_block.add_op(splat_op)
        return splat_op.results[0]

    def exprtype(self, scope):
        if not isinstance(self.lanes, IntegerLiteral):
            raise Exception(f"{self.info}: left-hand side of 'from' literal must be an integer literal")
        self.lanes.check_count()
        val_type = self.value.exprtype(scope)
        if not isinstance(val_type, Integer):
            raise Exception(f"{self.info}: right-hand side of 'from' literal must be an integer, not {val_type}")
        return Tuple.make([val_type for i in range(self.lanes.value)])

@dataclass
class FunctionCall(Expression):
    function: str
    arguments: List[Expression]
    function_path: Optional[Path] = None
    output_region_names: tuple[str, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)
    output_region_ids: tuple[str, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)
    handler_roots: tuple[str, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)
    cont_region: str | None = field(default=None, init=False, repr=False, compare=False)
    needs_cont: bool = field(default=True, init=False, repr=False, compare=False)

    @property
    def used_ids(self):
        return super().used_ids | set(self.handler_roots)

    @property
    def subexpressions(self):
        return [*self.arguments]

    @property
    def created_ids(self):
        outputs = set(self.output_region_ids)
        if not self.needs_cont: outputs.discard(self.cont_region)
        return outputs | super().created_ids

    @property
    def deferred_region_ids(self):
        outputs = set(self.output_region_ids)
        if not self.needs_cont: outputs.discard(self.cont_region)
        return outputs | super().deferred_region_ids

    def resolved_function(self, scope):
        return scope.get_function(self.info, self.function, self.function_path)

    def codegen(self, scope):
        arg_types = [arg.exprtype(scope) for arg in self.arguments]
        func = self.resolved_function(scope)
        type_env = scope.comp_unit.repository.current_program_context(scope.comp_unit, current_path=func.info.filepath)[1].type_env
        param_types = [param.type(type_env) for param in func.params]
        arguments = zip(self.arguments, arg_types, param_types)
        args = [self.codegen_arg(scope, func, *argument) for argument in arguments]
        ret_typ = self.exprtype(scope)
        ret_schema = ret_typ.base_typ() if ret_typ else llvm.LLVMVoidType()
        attr_dict = {"func_name":StringAttr(func.symbol_name()), "ret_type":ret_schema}
        result_types = [ret_typ] if ret_typ else []
        unused = None if self.needs_cont else self.cont_region
        mapping = {param.name:arg.info.id for param, arg in zip(func.params, self.arguments)} | {"ret":self.info.id}
        mapping.update({param.name:scope.handlers[param.name].root for param in func.uses})
        if self.cont_region: mapping["cont"] = self.cont_region
        types = {arg.info.id:typ for arg, typ in zip(self.arguments, arg_types)} | {self.info.id:ret_typ}
        scope.check_output_regions(self.info, self.output_region_ids, func.constraints.map(mapping), types)
        roots = {f"arg${i}":(arg.info.id, typ) for i, (arg, typ) in enumerate(zip(self.arguments, param_types))}
        if not func.provides_output_regions: roots = {}
        names = tuple(name for name in self.output_region_names if name != self.cont_region)
        frame = call_regions(scope, self.info.id, ret_typ, names, roots)
        frame.layout = RegionResult.for_type(type_env, func.return_type())
        if isinstance(func, FunctionDef):
            frame.derived = frozenset(func.derived_results(scope, frame.layout))
        previous_frame = scope.set_output_region_frame(self.info, self.output_region_ids, True, self.cont_region, unused, frame)
        handler_names = tuple(param.name for param in func.uses)
        rearrange = handler_names and handler_names != tuple(scope.handlers)
        previous_handlers = scope.set_handler_frame(handler_names) if rearrange else None
        call_op = FunctionCallOp.create(operands=args, attributes=attr_dict, result_types=result_types)
        scope.region.last_block.add_op(call_op)
        if previous_handlers is not None:
            scope.region.last_block.add_op(llvm.CallOp("SetEffectFrame", previous_handlers, return_type=llvm.LLVMPointerType.opaque()))
        scope.restore_output_region_frame(previous_frame)
        if len(call_op.results) == 0: return None
        return call_op.results[0]

    def ensure_valid_arg_types(self, scope, func):
        if len(self.arguments) != func.arity: raise Exception(f"{self.info}: Wrong number of arguments for {func.name}: expected {func.arity}, got {len(self.arguments)}.")
        type_env = scope.comp_unit.repository.current_program_context(scope.comp_unit, current_path=func.info.filepath)[1].type_env
        for arg, param in zip(self.arguments, func.params):
            param_type = param.type(type_env)
            arg_type = argument_type(scope, arg, param_type)
            if scope.convertible(arg_type, param_type): continue
            if self.extern_buffer_null(func, arg_type, param_type): continue
            raise Exception(f"{self.info}: argument type {arg_type} not subtype of declared parameter type {param_type} for parameter {param.name}")

    @staticmethod
    def extern_buffer_null(func, arg_type, param_type):
        return isinstance(func.definition, ExternDef) and arg_type == Nil() and isinstance(param_type, Buffer)

    def codegen_arg(self, scope, func, expression, arg_type, param_type):
        arg = scope.evaluate(expression)
        if self.extern_buffer_null(func, arg_type, param_type):
            null = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
            scope.region.last_block.add_op(null)
            return null.results[0]
        cast = scope.cast(arg, arg_type, param_type)
        unwrap = UnwrapOp(operands=[cast.results[0]], result_types=[param_type.base_typ()])
        scope.region.last_block.add_ops([cast, unwrap])
        return unwrap.results[0]

    def apply_constraints(self, scope, ret_type):
        func = self.resolved_function(scope)
        formal_constraints = func.constraints
        if self.needs_cont and self.cont_region in scope.captures.roots:
            type_env = scope.comp_unit.repository.current_program_context(scope.comp_unit, current_path=func.info.filepath)[1].type_env
            uses = {param.name:param.type(type_env) for param in func.uses}
            names = [arg.info.id for arg in self.arguments]
            scope.capture_inputs(self.cont_region, names, uses)
        mapping = {param.name:arg.info.id for param, arg in zip(func.params, self.arguments)} | {"ret":self.info.id}
        mapping.update({param.name:scope.handlers[param.name].root for param in func.uses})
        if self.cont_region: mapping["cont"] = self.cont_region
        formal_constraints = formal_constraints.map(mapping)

        arg_types = [arg.exprtype(scope) for arg in self.arguments]
        types = (ret_type, *arg_types, *(scope.handlers[param.name].typ for param in func.uses))

        if len(types) == 0 or all(is_value_type(t) for t in types): return

        root_types = {arg.info.id:arg_type for arg, arg_type in zip(self.arguments, arg_types)}
        root_types.update({scope.handlers[param.name].root:scope.handlers[param.name].typ for param in func.uses})
        if self.cont_region:
            root_types[self.cont_region] = Coro()
        if ret_type: root_types[self.info.id] = ret_type
        default_roots = [arg.info.id for arg in self.arguments]
        if ret_type: default_roots.append(self.info.id)
        expanded_constraints = expand_call_constraints(scope.type_env, formal_constraints, root_types, default_roots)
        scope.points_to_facts = scope.points_to_facts.union(expanded_constraints)

    def exprtype(self, scope):
        func = self.resolved_function(scope)
        self.ensure_valid_arg_types(scope, func)
        type_env = scope.comp_unit.repository.current_program_context(scope.comp_unit, current_path=func.info.filepath)[1].type_env
        scope.require_handlers(self.info, {param.name:param.type(type_env) for param in func.uses})
        self.handler_roots = tuple(scope.handlers[param.name].root for param in func.uses)
        ret_type = type_env.simplify(func.return_type()) if func.return_type() else None
        scope.type_env.visible_type(self.info, ret_type)
        layout = scope.type_env.region_layout(self.info.id, ret_type)
        self.output_region_names = layout.names if func.provides_output_regions else ()
        self.output_region_ids = layout.slots if func.provides_output_regions else ()
        if func.uses:
            uses = {param.name:param.type(type_env) for param in func.uses}
            self.needs_cont = type_env.can_capture(uses.values()) or func.constraints.relates("cont")
            self.cont_region = scope.call_continuation(self.info, uses)
            self.output_region_names = (*self.output_region_names, self.cont_region)
            self.output_region_ids = (*self.output_region_ids, self.cont_region)
        self.apply_constraints(scope, ret_type)
        return ret_type

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class DeferredNameAccessCall(Expression):
    base_name: str
    attrs: tuple[str, ...]
    arguments: List[Expression]
    resolved: Optional[Expression] = None
    type_args: tuple[TypeAttribute, ...] = field(default=(), init=False)

    def bind_type(self, scope, expected):
        self.resolve(scope).bind_type(scope, expected)

    def untype_variables(self, scope):
        self.resolve(scope).untype_variables(scope)

    def as_statement(self, info, scope):
        return self.resolve(scope).as_statement(info, scope)

    @property
    def subexpressions(self):
        return [*self.arguments]

    @property
    def used_ids(self):
        if self.resolved: return self.resolved.used_ids
        return super().used_ids

    @property
    def created_ids(self):
        if self.resolved: return self.resolved.created_ids
        return super().created_ids

    @property
    def temporary_ids(self):
        if self.resolved: return self.resolved.temporary_ids
        return super().temporary_ids

    @property
    def deferred_region_ids(self):
        if self.resolved: return self.resolved.deferred_region_ids
        return super().deferred_region_ids

    def resolve(self, scope):
        if self.resolved: return self.resolved
        receiver_parts = (self.base_name, *self.attrs[:-1])
        prefer_value = self.base_name in scope.type_table or self.base_name in scope.functions
        has_prefix = scope.comp_unit.repository.imported_prefix_len(scope.comp_unit, self.info, receiver_parts) > 0
        resolvers = (self.resolve_type_receiver, self.resolve_value_receiver, self.resolve_namespace_function) if (not prefer_value) and has_prefix else (self.resolve_value_receiver, self.resolve_type_receiver, self.resolve_namespace_function)
        for resolve in resolvers:
            self.resolved = resolve(scope)
            if not self.resolved: continue
            valid = isinstance(self.resolved, MethodCall) or not self.type_args
            if not valid: raise Exception(f"{self.info}: Type arguments require a method call.")
            if self.type_args: self.resolved.type_args = self.type_args
            return self.resolved
        imports = scope.comp_unit.repository.current_program_context(scope.comp_unit, self.info)[0].namespace.imports()
        if any(imp.namespace and imp.namespace[0] == self.base_name for imp in imports):
            scope.comp_unit.repository.resolve_qualified_exportable_symbol(scope.comp_unit, scope, self.info, (self.base_name, *self.attrs))
        raise Exception(f"{self.info}: identifier {self.base_name} not previously declared!")

    def resolve_value_receiver(self, scope):
        if self.base_name in scope.handlers:
            if len(self.attrs) != 1: raise Exception(f"{self.info}: Unsupported dotted handler access.")
            receiver = Identifier(self.info, self.base_name)
            return HandlerCall(self.info, receiver, self.attrs[0], self.arguments)
        if self.base_name in scope.type_table or self.base_name in scope.functions:
            if len(self.attrs) != 1: raise Exception(f"{self.info}: Unsupported dotted access on value {self.base_name}.")
            return MethodCall(self.info, Identifier(self.info, self.base_name), self.attrs[0], self.arguments)
        if len(self.attrs) < 2: return None
        prefix_len = scope.comp_unit.repository.imported_prefix_len(scope.comp_unit, self.info, (self.base_name, *self.attrs[:-1]))
        if prefix_len == 0: return None
        receiver = DeferredNameAccessValue(self.info, self.base_name, self.attrs[:-1]).resolve_namespace_value(scope)
        return MethodCall(self.info, receiver, self.attrs[-1], self.arguments) if receiver else None

    def resolve_type_receiver(self, scope):
        receiver = self.receiver_type(scope)
        if not receiver:
            return None
        method = self.attrs[-1]
        if isinstance(receiver, Integer):
            if method in ("min", "max"): return self.integer_receiver(receiver, method)
        if isinstance(receiver, Float):
            return self.float_receiver(receiver, method)
        if method != "new":
            return ClassMethodCall(self.info, receiver, method, self.arguments)
        if isinstance(receiver, Buffer):
            raise Exception(f"{self.info}: Use Buffer[T]{{size}} to allocate a buffer.")
        if isinstance(receiver, FatPtr) and receiver.cls.data == "Coroutine":
            return CoCreate(self.info, "coroutine_" + random_letters(10), self.arguments)
        if isinstance(receiver, Coro): return CoroCreation(self.info, self.arguments, receiver)
        return ObjectCreation(self.info, random_letters(10), receiver, self.arguments)

    def receiver_type(self, scope):
        parts = (self.base_name, *self.attrs[:-1])
        if len(parts) != 1:
            return self.qualified_receiver_type(scope, parts)
        name = parts[0]
        int_type = INTEGER_RECEIVERS.get(name)
        if int_type:
            return int_type
        if name in ("f16", "f32", "f64"):
            return Float(int(name[1:]))
        if name == "Coroutine":
            return FatPtr.basic(name)
        if name == "Coro": return Coro()
        typ = FatPtr.basic(name)
        if name == "Buffer" and self.attrs[-1] == "new":
            raise Exception(f"{self.info}: Use Buffer{{size}} to allocate a buffer.")
        if self.attrs[-1] == "new" and (name[0].isupper() or name in scope.type_env.declared_aliases):
            return scope.simplify(typ)
        if name == "Self" or name[0].isupper():
            return scope.type_env.validated_type(self.info, typ)
        try:
            return scope.type_env.validated_type(self.info, typ)
        except Exception:
            return None

    def qualified_receiver_type(self, scope, parts):
        prefix_len = scope.comp_unit.repository.imported_prefix_len(scope.comp_unit, self.info, parts)
        if prefix_len == 0 or prefix_len == len(parts): return None
        resolved = scope.comp_unit.repository.resolve_qualified_exportable_symbol(scope.comp_unit, scope, self.info, parts)
        if isinstance(resolved, ResolvedAliasExport):
            return scope.simplify(resolved.resolved_meaning(self.info))
        if isinstance(resolved, ResolvedClassExport):
            resolved.definition.ensure_type_conformant(self.info)
            return FatPtr.with_path(FatPtr.basic(resolved.definition.name), resolved.path, resolved.definition.module_id)
        return None

    def integer_receiver(self, int_type, method):
        signed = int_type.signedness.data == Signedness.SIGNED
        if method == "max":
            return IntegerLiteral(self.info, int_type.value_range()[1] - 1, int_type.bitwidth, signed)
        if method == "min":
            return IntegerLiteral(self.info, int_type.value_range()[0], int_type.bitwidth, signed)
        raise Exception(f"{self.info}: {int_type}.{method} is not a valid builtin class method.")

    def float_receiver(self, typ, method):
        maximum = {16: 65504.0, 32: float.fromhex("0x1.fffffep127"), 64: sys.float_info.max}[typ.bitwidth]
        if method == "max":
            return DoubleLiteral(self.info, maximum, typ.bitwidth)
        if method == "min":
            return DoubleLiteral(self.info, -maximum, typ.bitwidth)
        raise Exception(f"{self.info}: {typ}.{method} is not a valid builtin class method.")

    def resolve_namespace_function(self, scope):
        qualified_name = (self.base_name, *self.attrs)
        prefix_len = scope.comp_unit.repository.imported_prefix_len(scope.comp_unit, self.info, qualified_name)
        if prefix_len == 0 or prefix_len == len(qualified_name): return None
        resolved = scope.comp_unit.repository.resolve_qualified_exportable_symbol(scope.comp_unit, scope, self.info, qualified_name)
        if not isinstance(resolved, ResolvedFunctionExport):
            raise Exception(f"{self.info}: {'.'.join(qualified_name)} does not name a function.")
        resolved.definition.ensure_conformant(scope.comp_unit, self.info)
        return FunctionCall(self.info, resolved.definition.name, self.arguments, resolved.path)

    def codegen(self, scope): return self.resolve(scope).codegen(scope)

    def exprtype(self, scope): return self.resolve(scope).exprtype(scope)

    def typeflow(self, scope): self.resolve(scope).typeflow(scope)

@dataclass
class DeferredNameAccessValue(Expression):
    base_name: str
    attrs: tuple[str, ...]
    resolved: Optional[Expression] = None

    def resolve(self, scope):
        if self.resolved:
            return self.resolved
        self.resolved = self.resolve_namespace_value(scope)
        if self.resolved:
            return self.resolved
        imports = scope.comp_unit.repository.current_program_context(scope.comp_unit, self.info)[0].namespace.imports()
        if any(imp.namespace and imp.namespace[0] == self.base_name for imp in imports):
            scope.comp_unit.repository.resolve_qualified_exportable_symbol(scope.comp_unit, scope, self.info, (self.base_name, *self.attrs))
        raise Exception(f"{self.info}: Unsupported dotted value access {self.base_name}.{'.'.join(self.attrs)}.")

    def resolve_namespace_value(self, scope):
        qualified_name = (self.base_name, *self.attrs)
        prefix_len = scope.comp_unit.repository.imported_prefix_len(scope.comp_unit, self.info, qualified_name)
        if prefix_len == 0 or prefix_len == len(qualified_name): return None
        resolved = scope.comp_unit.repository.resolve_qualified_exportable_symbol(scope.comp_unit, scope, self.info, qualified_name)
        if not isinstance(resolved, ResolvedFunctionExport):
            raise Exception(f"{self.info}: {'.'.join(qualified_name)} does not name a value.")
        resolved.definition.ensure_conformant(scope.comp_unit, self.info)
        return FunctionIdentifier(self.info, resolved.definition.name, resolved.path)

    def codegen(self, scope):
        return self.resolve(scope).codegen(scope)

    def exprtype(self, scope):
        return self.resolve(scope).exprtype(scope)

    def typeflow(self, scope):
        self.resolve(scope).typeflow(scope)

def method_argument_types(scope, receiver, behaviors, arguments):
    if not any(isinstance(arg, IntegerLiteral) for arg in arguments):
        return [arg.exprtype(scope) for arg in arguments]
    # Resolve from the receiver and nonliteral arguments only. A literal's
    # magnitude must never select a method or infer a method type parameter.
    known = [None if isinstance(arg, IntegerLiteral) else arg.exprtype(scope) for arg in arguments]
    hints = [set() for _ in arguments]
    possible = {}
    def accepts_integer(param):
        if isinstance(param, Integer) or get_nested_type_parameters(param): return True
        if param not in possible: possible[param] = any(scope.convertible(t, param) for t in INTEGER_RECEIVERS.values())
        return possible[param]
    for behavior in behaviors:
        for method in behavior.methods:
            params = method.call_arguments(receiver, known, scope, partial=True)
            if params is None: continue
            if any(t is None and not accepts_integer(p) for t, p in zip(known, params)): continue
            for choices, typ in zip(hints, params): choices.add(typ)
    for i, arg in enumerate(arguments):
        if not isinstance(arg, IntegerLiteral): continue
        arg.fit(next(iter(hints[i])) if len(hints[i]) == 1 else None)
        known[i] = arg.exprtype(scope)
    return known

@dataclass
class MethodCall(Expression):
    receiver: Expression
    method: str
    arguments: List[Expression]
    type_args: tuple[TypeAttribute, ...] = field(default=(), init=False)
    expected_type: TypeAttribute | None = field(default=None, init=False)
    adapter_arg_indexes: tuple[int, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)
    adapter_result: bool = field(default=False, init=False, repr=False, compare=False)
    output_region_names: tuple[str, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)
    output_region_ids: tuple[str, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)
    needs_output_regions: bool = field(default=True, init=False, repr=False, compare=False)
    handler_roots: tuple[str, ...] = field(default_factory=tuple, init=False)
    handler_types: dict[str, TypeAttribute] = field(default_factory=dict, init=False)
    cont_region: str | None = field(default=None, init=False)
    needs_cont: bool = field(default=True, init=False)

    def bind_type(self, scope, expected):
        self.expected_type = scope.type_env.validated_type(self.info, expected)

    def named_behaviors(self, scope, rec_typ, name):
        cls = scope.get_class(self.info, rec_typ)
        candidates = [behavior for behavior in cls.behaviors if behavior.name == name and behavior.arity == len(self.arguments)]
        types = tuple(scope.type_env.validated_type(self.info, typ) for typ in self.type_args)
        for typ in types: scope.type_env.visible_type(self.info, typ)
        candidates = [behavior.bind_types(scope, types, self.expected_type) for behavior in candidates]
        return [behavior for behavior in candidates if behavior is not None]

    def candidates(self, scope, rec_typ, name, arg_types):
        return [b for b in self.named_behaviors(scope, rec_typ, name) if b.applicable(rec_typ, scope, name, arg_types)]

    def result_parameterizations(self, behavior, scope):
        if behavior is None: return []
        types = [tuple(method.type_env.simplify(typ) for typ in method.result_parameters()) for method in behavior.methods]
        if not types or not types[0]: return []
        if any(typ != types[0] for typ in types):
            raise Exception(f"{self.info}: Overloads require incompatible result type arguments.")
        return [scope.get_parameterization(typ) for typ in types[0]]

    @property
    def used_ids(self):
        return super().used_ids | set(self.handler_roots)

    @property
    def result_id(self):
        return self.info.id

    @property
    def subexpressions(self):
        return [self.receiver, *self.arguments]

    @property
    def evaluation_subexpressions(self):
        if isinstance(self.receiver, Expression): return [*self.arguments, self.receiver]
        return [*self.arguments]

    def arg_adapter_id(self, i):
        return NodeInfo.from_info(self.info, f"arg_{i}_adapter").id

    def result_adapter_id(self):
        return NodeInfo.from_info(self.info, "result_adapter").id

    @property
    def created_ids(self):
        adapter_ids = {self.arg_adapter_id(i) for i in self.adapter_arg_indexes}
        if self.adapter_result: adapter_ids.add(self.result_adapter_id())
        output_ids = set(self.output_region_ids) if self.needs_output_regions else set()
        if self.cont_region: output_ids.add(self.cont_region)
        if not self.needs_cont: output_ids.discard(self.cont_region)
        return adapter_ids | output_ids | super().created_ids

    @property
    def deferred_region_ids(self):
        output_ids = set(self.output_region_ids) if self.needs_output_regions else set()
        if self.cont_region: output_ids.add(self.cont_region)
        if not self.needs_cont: output_ids.discard(self.cont_region)
        return output_ids | super().deferred_region_ids

    def desugar(self, scope, rec_typ):
        if isinstance(rec_typ, Coro):
            if self.method == "cancel": return CancelCall(self.info, self.receiver, self.method, self.arguments)
            return ResumeCall(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Coroutine):
            return CoroutineCall(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Function):
            return FunctionLiteralCall(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Buffer) and self.method == "_set_index":
            if len(self.arguments) > 0 and isinstance(self.arguments[0].exprtype(scope), Tuple):
                return BufferScatter(self.info, self.receiver, self.method, self.arguments)
            return BufferSetIndex(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Buffer):
            if self.method == "copy_from": return BufferCopyRange(self.info, self.receiver, self.method, self.arguments)
            if len(self.arguments) > 0 and isinstance(self.arguments[0].exprtype(scope), Tuple):
                return BufferGather(self.info, self.receiver, self.method, self.arguments)
            return BufferIndexation(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Tuple) and self.method == "_set_index":
            return TupleSetIndex(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Tuple) and self.method == "_index":
            return TupleIndexation(self.info, self.receiver, self.method, self.arguments)
        if isinstance(rec_typ, Tuple):
            to_array = TupleToArray(NodeInfo.from_info(self.info, "cast"), self.receiver, False)
            return MethodCall(self.info, to_array, self.method, self.arguments)
        return None

    def codegen(self, scope, arguments=None):
        rec_typ = self.receiver.exprtype(scope)
        if isinstance(rec_typ, TypeParameter): rec_typ = scope.type_env.method_bound(rec_typ, self.method)

        desugared = self.desugar(scope, rec_typ)
        if desugared: return desugared.codegen(scope)

        rec_class = scope.get_class(self.info, rec_typ)

        vtable_size = IntegerAttr.from_int_and_width(rec_class.vtable_size(), 64)
        arg_types = [arg.exprtype(scope) for arg in self.arguments]
        behavior = self.candidates(scope, rec_typ, self.method, arg_types)[0]
        
        if arguments is None: arguments = [scope.evaluate(arg) for arg in self.arguments]
        args = arguments.copy()
        unready = {self.receiver.info.id} if self.method == "init" else set()
        if unready and isinstance(self.receiver, Identifier): unready.add(self.receiver.name)
        scope.uninitialized_regions.update(unready)
        converted_types = self.codegen_arguments(scope, behavior, rec_typ, arg_types, args)
        broad, specialized = self.simple_exprtype(scope, rec_typ)
        self.check_output_regions(scope, behavior, rec_typ, specialized)
        ret_typ = broad

        offset = IntegerAttr.from_int_and_width(behavior.offset, 32)
        vptrs = ArrayAttr([t.symbol() if not isinstance(t, FatPtr) else NoneAttr() for t in converted_types])
        ret_schema = ret_typ.base_typ() if ret_typ else llvm.LLVMVoidType()
        attr_dict = {
            "offset":offset,"vptrs":vptrs, "vtable_size":vtable_size,
            "ret_type":ret_schema, "ret_type_unq":ret_schema
        }
        rec_instance = scope.evaluate(self.receiver)
        receiver = rec_instance
        source_type = self.receiver.exprtype(scope)
        if source_type != rec_typ:
            cast = scope.cast(receiver, source_type, rec_typ)
            scope.region.last_block.add_op(cast)
            receiver = cast.results[0]
        if not boxed_type(rec_typ):
            boxed = BoxOp.receiver(receiver, rec_typ)
            scope.region.last_block.add_op(boxed)
            receiver = boxed.results[0]
        unwrap = UnwrapOp.create(operands=[receiver], result_types=[FatPtr.basic("").base_typ()])
        scope.region.last_block.add_op(unwrap)
        result_types = [ret_typ] if ret_typ else []

        unused = None if self.needs_cont else self.cont_region
        regions = self.output_region_ids
        frame = self.region_frame(scope, behavior, rec_typ, specialized)
        getter = behavior.stored_getter()
        typ = region_type(specialized)
        if getter and projectable(scope, typ):
            context = RegionEmitter(scope).parameter(typ)
            regions = ()
            frame.typ = None
            frame.required = bool(frame.roots)
        elif getter: context = RegionEmitter(scope).null()
        else:
            context = self.parameterizations(converted_types, scope, behavior)
        operands = [context, unwrap.results[0], *args]
        previous_frame = scope.set_output_region_frame(self.info, regions, self.needs_output_regions, self.cont_region, unused, frame)
        scope.uninitialized_regions.difference_update(unready)
        call_op = MethodCallOp.create(operands=operands, attributes=attr_dict, result_types=result_types)
        values = [(rec_instance, rec_typ), *zip(arguments, arg_types)]
        result = self.invoke(scope, call_op, values, previous_frame)
        scope.restore_output_region_frame(previous_frame)
        if result is None: return None
        if not specialized:
            debug_print(self)
            raise Exception()
        region = scope.region_for_expr(self.result_adapter_id()) if self.adapter_result else None
        cast = behavior.cast_result(scope, result, broad, specialized, rec_typ, arg_types, region)
        scope.region.last_block.add_op(cast)
        return cast.results[0]

    def codegen_arguments(self, scope, behavior, receiver_type, types, args):
        converted = behavior.argument_types(receiver_type, types, scope)
        broad = behavior.broad_param_types()
        for i, arg in enumerate(args):
            region = scope.region_for_expr(self.arg_adapter_id(i)) if i in self.adapter_arg_indexes else None
            conversion = scope.cast(arg, types[i], converted[i], region) if types[i] != converted[i] else None
            if conversion is not None: scope.region.last_block.add_op(conversion)
            value = conversion.results[0] if conversion is not None else arg
            boxed = scope.cast(value, converted[i], broad[i], region)
            unwrap = UnwrapOp(operands=[boxed.results[0]], result_types=[broad[i].base_typ()])
            scope.region.last_block.add_ops([boxed, unwrap])
            args[i] = unwrap.results[0]
        return converted

    def region_frame(self, scope, behavior, receiver_type, result_type):
        args = [arg.exprtype(scope) for arg in self.arguments]
        combinations = behavior.argument_cases(receiver_type, args, scope)
        pairs = ((method, combo) for combo in combinations for method in behavior.methods)
        pairs = [(method, combo) for method, combo in pairs if method.applicable_for(receiver_type, combo, scope)]
        types = (method.specialized_param_types(receiver_type, combo, scope) for method, combo in pairs)
        params = [scope.simplify(Union.from_list(column)) for column in zip(*types)]
        roots = {f"arg${i}":(arg.info.id, typ) for i, (arg, typ) in enumerate(zip(self.arguments, params))}
        mapping = self.additional_constraint_mappings()
        if behavior.name != "init" and "self" in mapping: roots["self"] = (mapping["self"], receiver_type)
        names = tuple(name for name in self.output_region_names if name != self.cont_region)
        root = self.receiver.info.id if behavior.name == "init" else self.result_id
        typ = receiver_type if behavior.name == "init" else result_type
        call = call_regions(scope, root, typ, names, roots)
        if behavior.name != "init": call.layout = behavior.result_layout(scope, receiver_type, args)
        if call.layout is not None and not behavior.stored_getter():
            call.derived = frozenset(behavior.derived_results(scope, receiver_type, call.layout))
        native = behavior.abstract_temp_env()
        inputs = behavior.broad_param_types()
        if not isinstance(behavior, ClassBehavior) and behavior.name != "init": inputs = [behavior.cls.type(), *inputs]
        result = behavior.cls.type() if behavior.name == "init" else behavior.broad_return_type()
        if behavior.name == "init" and init_needs_root(scope.type_env, native, receiver_type, behavior.methods):
            call.names = (*call.names, root)
        call.required = call.required or needs_region_frame(native, result, inputs)
        return call

    def check_output_regions(self, scope, behavior, receiver_type, result_type):
        if behavior.name == "init": return
        mapping = {str(i):arg.info.id for i, arg in enumerate(self.arguments)} | self.additional_constraint_mappings()
        mapping.update({name:scope.handlers[name].root for name in self.handler_types})
        if self.cont_region: mapping["cont"] = self.cont_region
        types = {arg.info.id:arg.exprtype(scope) for arg in self.arguments}
        if "self" in mapping: types[mapping["self"]] = receiver_type
        if result_type: types[self.result_id] = result_type
        scope.check_output_regions(self.info, self.output_region_ids, behavior.constraints().map(mapping), types)

    def invoke(self, scope, call_op, values, output_frame):
        names = tuple(self.handler_types)
        rearrange = names and names != tuple(scope.handlers)
        previous = scope.set_handler_frame(names) if rearrange else None
        scope.region.last_block.add_op(call_op)
        if previous is not None:
            scope.region.last_block.add_op(llvm.CallOp("SetEffectFrame", previous, return_type=llvm.LLVMPointerType.opaque()))
        return call_op.results[0] if call_op.results else None

    def parameterizations(self, arg_types, scope, behavior=None):

        # for each passed argument, add a parameterization representing its static type to the parameterizations array
        parameterizations = [scope.get_parameterization(t) for t in arg_types]
        parameterizations.extend(self.result_parameterizations(behavior, scope))
        if not parameterizations: return RegionEmitter(scope).null()
        ary = ParameterizationsArrayOp.create(operands=parameterizations, result_types=[llvm.LLVMPointerType.opaque()])
        scope.region.last_block.add_op(ary)
        return ary.results[0]

    def additional_constraint_mappings(self):
        return { "ret":self.result_id, "self":self.receiver.info.id }

    def apply_constraints(self, scope, behavior, specialized, rec_typ):
        invoked = self.receiver.name if isinstance(self, HandlerCall) else None
        handlers = scope.passed_handlers(self.handler_types, invoked)
        arg_types = [arg.exprtype(scope) for arg in self.arguments]
        behavior_args = behavior.broad_param_types()
        adapter_arg_indexes = set(self.adapter_arg_indexes)
        arg_region_roots = [self.arg_adapter_id(i) if i in adapter_arg_indexes else arg.info.id for i, arg in enumerate(self.arguments)]
        types = (specialized, *arg_types, *self.handler_types.values())
        if "self" in self.additional_constraint_mappings(): types = (*types, rec_typ)
        formal_constraints = behavior.call_constraints(scope, rec_typ, arg_types, arg_region_roots)
        formal_constraints = formal_constraints.prune_roots(set(self.handler_types) - handlers.keys())
        self.needs_cont = scope.type_env.can_capture(self.handler_types.values()) or formal_constraints.relates("cont")
        if self.needs_cont and self.cont_region in scope.captures.roots:
            receiver = [self.receiver.info.id] if "self" in self.additional_constraint_mappings() else []
            names = [*receiver, *(arg.info.id for arg in self.arguments)]
            scope.capture_inputs(self.cont_region, names, self.handler_types, invoked)
        if not self.output_region_names and (len(types) == 0 or all(is_value_type(t) for t in types)): return

        if specialized and not is_value_type(specialized):
            return_constraints = scope.type_env.constraints_of(specialized).map({"self":"ret"})
            formal_constraints = formal_constraints.union(return_constraints)

        for i in adapter_arg_indexes:
            if is_value_type(arg_types[i]): continue
            scope.points_to_facts.add((self.arg_adapter_id(i), "<", self.arguments[i].info.id))

        mapping = {str(i):arg_region_roots[i] for i in range(len(self.arguments))}
        mapping = mapping | self.additional_constraint_mappings()
        mapping.update({name:handler.root for name, handler in handlers.items()})
        if self.cont_region: mapping["cont"] = self.cont_region
        formal_constraints = formal_constraints.map(mapping)

        # Exclude trivial value types from alias graph
        
        value_type_names = {root for (root, arg_t) in zip(arg_region_roots, arg_types) if is_value_type(arg_t)}
        if specialized and is_value_type(specialized): value_type_names.add(self.result_id)
        # Other overloads may mention subregions that a scalar argument cannot have.
        formal_constraints = formal_constraints.prune_roots(value_type_names)

        root_types = {root:behavior_args[i] if i in adapter_arg_indexes else arg_types[i] for i, root in enumerate(arg_region_roots)}
        if "self" in self.additional_constraint_mappings(): root_types[self.receiver.info.id] = rec_typ
        if specialized: root_types[self.result_id] = specialized
        root_types.update({handler.root:self.handler_types[name] for name, handler in handlers.items()})
        if self.cont_region: root_types[self.cont_region] = Coro()
        default_roots = [*arg_region_roots]
        if "self" in self.additional_constraint_mappings(): default_roots.append(self.receiver.info.id)
        if specialized: default_roots.append(self.result_id)
        expanded_constraints = expand_call_constraints(scope.type_env, formal_constraints, root_types, default_roots)
        definitions = [method.definition for method in behavior.methods if not method.constraints().no_alias]
        definitions.extend(parent for method in tuple(definitions) for parent in method.overridden_methods())
        projections = generic_projections(scope.type_env, self.result_id, specialized, definitions)
        expanded_constraints.expose(projections)
        region_types = [(root, typ) for root, typ in root_types.items() if not is_value_type(scope.simplify(typ))]
        input_names = [name for root, typ in region_types for name in type_region_param_names(scope, root, typ)]
        if behavior.name == "init":
            output_names = set(self.output_region_names)
            input_names = [name for name in input_names if name not in output_names]
        has_region_return = specialized and not is_value_type(scope.simplify(specialized))
        specialized_outputs = type_region_param_names(scope, self.result_id, specialized) if has_region_return else []
        live_roots = [self.result_id] if has_region_return else []
        if behavior.name == "init": live_roots.append(self.receiver.info.id)
        boundary_names = (*self.output_region_names, *input_names)
        param_names = {*self.output_region_names, *input_names, *specialized_outputs}
        expanded_constraints = coalesce_output_regions(expanded_constraints, boundary_names, live_roots, param_names, self.info)
        scope.points_to_facts = scope.points_to_facts.union(expanded_constraints)

    def configure_output_regions(self, scope, behavior, broad, specialized, rec_typ):
        # The erased signature belongs to the callee, not the caller's type substitutions.
        layouts = [behavior.abstract_temp_env().return_region_layout(self.result_id, broad)]
        layouts.append(scope.type_env.region_layout(self.result_id, specialized))
        if behavior.name == "init":
            definition = behavior.methods[0].definition
            init_layout = init_output_region_layout(scope, self.receiver.info.id, rec_typ, definition.params)
            layouts.append(init_layout)
        self.output_region_names = tuple(dict.fromkeys(name for layout in layouts for name in layout.names))
        self.output_region_ids = tuple(dict.fromkeys(name for layout in layouts for name in layout.slots))
        # A generic callee can materialize its output cells even when the result specializes to a value type.
        self.needs_output_regions = any(layout.slots for layout in layouts)
        self.handler_types = behavior.handler_types()
        scope.require_handlers(self.info, self.handler_types)
        self.handler_roots = tuple(scope.handlers[name].root for name in self.handler_types)
        if not self.handler_types: return
        invoked = self.receiver.name if isinstance(self, HandlerCall) else None
        self.cont_region = scope.call_continuation(self.info, self.handler_types, invoked)
        self.output_region_names = (*self.output_region_names, self.cont_region)
        self.output_region_ids = (*self.output_region_ids, self.cont_region)

    def simple_exprtype(self, scope, rec_typ):
        if self.method == "init" and not isinstance(self, InitCall):
            raise Exception(f"{self.info}: init is only callable through construction syntax.")
        if not isinstance(rec_typ, FatPtr) and scope.type_env.primitive_class(rec_typ) is None:
            debug_print(scope.type_table)
            raise Exception(f"{self.info}: receiver type {rec_typ} for method call .{self.method} is not an object!")
        rec_class = scope.get_class(self.info, rec_typ)
        named = self.named_behaviors(scope, rec_typ, self.method)
        arg_types = method_argument_types(scope, rec_typ, named, self.arguments)
        behaviors = [b for b in named if b.applicable(rec_typ, scope, self.method, arg_types)]
        if len(behaviors) == 0:
            raise Exception(f"{self.info}: there exists no overload of method {rec_typ}.{self.method} compatible with argument types {arg_types}")
        if len(behaviors) > 1:
            raise Exception(f"{self.info}: invocation of {self.method} with argument types {arg_types} is ambiguous.")
        behavior = behaviors[0]
        behavior_args = behavior.broad_param_types()
        broad = behavior.broad_return_type()
        specialized = behavior.specialized_return_type(rec_typ, arg_types, scope)
        scope.type_env.visible_type(self.info, specialized)
        self.configure_output_regions(scope, behavior, broad, specialized, rec_typ)
        needs_reabstraction = function_needs_reabstraction
        self.adapter_arg_indexes = tuple(i for i, arg_type in enumerate(arg_types) if needs_reabstraction(arg_type, behavior_args[i]))
        self.adapter_result = bool(broad and specialized and needs_reabstraction(broad, specialized))
        for adapter_id in [self.arg_adapter_id(i) for i in self.adapter_arg_indexes]:
            scope.points_to_facts.add((adapter_id, "==", adapter_id))
            scope.required_region_names.add(adapter_id)
        if self.adapter_result:
            adapter_id = self.result_adapter_id()
            scope.points_to_facts.add((adapter_id, "==", adapter_id))
            scope.required_region_names.add(adapter_id)
        self.apply_constraints(scope, behavior, specialized, rec_typ)
        
        #debug_print(f"unspecialized return type of {rec_typ}.{self.method} with args {arg_types} is {unspecialized}")
        #debug_print(f"specialized return type of {rec_typ}.{self.method} with args {arg_types} is {specialized}")
        return broad, specialized

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        if isinstance(rec_typ, TypeParameter): rec_typ = scope.type_env.method_bound(rec_typ, self.method)
        desugared = self.desugar(scope, rec_typ)
        if desugared:
            result = desugared.exprtype(scope)
            self.output_region_names = desugared.output_region_names
            self.output_region_ids = desugared.output_region_ids
            self.needs_output_regions = desugared.needs_output_regions
            self.handler_roots = desugared.handler_roots
            self.cont_region = desugared.cont_region
            self.needs_cont = desugared.needs_cont
            return result
        broad, specialized = self.simple_exprtype(scope, rec_typ)
        return specialized

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class InitCall(MethodCall):
    def region_frame(self, scope, behavior, receiver_type, result_type):
        call = super().region_frame(scope, behavior, receiver_type, result_type)
        if isinstance(receiver_type, SelfType): return call
        owner = behavior.methods[0].definition.defining_class
        if owner is behavior.cls.definition: return call
        if any(method.definition.defining_class is not owner for method in behavior.methods): return call
        # An inherited initializer indexes cells in its declaring class's field order.
        ancestors = (typ for typ in scope.ancestors(receiver_type) if isinstance(typ, FatPtr))
        parent = next(typ for typ in ancestors if scope.get_class(self.info, typ).definition is owner)
        expected = RegionShape.of(scope.type_env, parent)
        if not expected.prefix_of(RegionShape.of(scope.type_env, receiver_type)): call.typ = parent
        return call


@dataclass
class HandlerCall(MethodCall):
    continuation: Optional['Continuation'] = field(default=None, init=False)
    retaining: bool = field(default=False, init=False)

    @property
    def result_id(self):
        return self.info.id + "_return"

    def prepare(self, scope, rec_typ):
        if self.continuation is not None: return
        cls = scope.get_class(self.info, rec_typ)
        named = [b for b in cls.behaviors if b.name == self.method and b.arity in (len(self.arguments), len(self.arguments) + 1)]
        arg_types = method_argument_types(scope, rec_typ, named, self.arguments)
        types = set()
        for behavior in cls.behaviors:
            if behavior.name != self.method or behavior.arity != len(arg_types) + 1: continue
            params = [cls.type_env.simplify(param) for param in behavior.broad_param_types()]
            tails = params[-1].types if isinstance(params[-1], Union) else (params[-1],)
            tails = [tail for tail in tails if isinstance(tail, Coro)]
            formals = [cls.type(), *params[:-1]]
            pairs = zip(formals, [rec_typ, *arg_types])
            actuals = [next((anc for anc in scope.ancestors(arg) if scope.matches(anc, param)), None) for param, arg in pairs]
            if None in actuals: continue
            tails = [scope.specialize(formals, actuals, tail) for tail in tails]
            tails = [tail for tail in tails if behavior.applicable(rec_typ, scope, self.method, [*arg_types, tail])]
            types.update(tails)
        if not types: return
        if len(types) != 1: raise Exception(f"{self.info}: Invocation of {self.method} has ambiguous continuation input types.")
        typ = next(iter(types))
        scope.type_env.visible_type(self.info, typ)
        object_input = isinstance(typ.input_type, FatPtr) and not get_nested_type_parameters(typ.input_type)
        if typ.input_type != Nothing() and not (is_value_type(typ.input_type) or object_input):
            raise NotImplementedError(f"{self.info}: Continuation inputs currently require concrete value or object types.")
        self.continuation = Continuation(NodeInfo.from_info(self.info, "continuation"), self.receiver.name, typ)
        self.arguments = [*self.arguments, self.continuation]

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        if not isinstance(rec_typ, FatPtr):
            raise NotImplementedError(f"{self.info}: Handler invocation currently supports object methods only.")
        self.prepare(scope, rec_typ)
        super().exprtype(scope)
        if self.continuation is None: return None
        graph = PointsToGraph(scope.points_to_facts, set())
        graph.transform_until_stable()
        captured = graph.var_mapping[self.continuation.info.id]
        inputs = {arg.info.id for arg in [self.receiver, *self.arguments[:-1]]}
        required = scope.passed_handlers(self.handler_types, self.receiver.name)
        inputs.update(handler.root for handler in required.values())
        roots = [graph.var_mapping[name] for name in inputs if name in graph.var_mapping]
        retaining = any(root == captured or captured in graph.graph.descendants(root) for root in roots)
        self.retaining = retaining
        handler = scope.handlers[self.receiver.name]
        root = handler.continuation
        scope.points_to_facts.merge_regions(self.continuation.info.id, root)
        scope.points_to_facts.add((root, "==", root))
        local = isinstance(handler, LocalHandler) and not handler.rooted
        scope.captures.add(self.continuation.info.id, inputs, local)
        handler.captures.add(self.continuation.info.id)
        typ = self.continuation.typ.input_type
        if typ != Nothing() and not is_value_type(typ):
            inputs = type_region_param_names(scope, self.continuation.info.id + ".$input", typ)
            outputs = type_region_param_names(scope, self.info.id, typ)
            for source, target in zip(inputs, outputs): scope.points_to_facts.add((source, "==", target))
        return None if typ == Nothing() else typ

    def is_cold(self, scope):
        if self.method != "raise": return False
        return scope.subtype(self.receiver.exprtype(scope), scope.simplify(DEFAULT_HANDLERS["err"].typ))

    def codegen(self, scope):
        if self.continuation is None: return super().codegen(scope)
        arguments = [argument.codegen(scope) for argument in self.arguments[:-1]]
        binding = scope.handler_binding(self.receiver.name)
        body = Scope(scope)
        arguments.append(self.continuation.codegen(body))
        super().codegen(body, arguments)
        attrs = {"func_name":StringAttr("_effect_invoke_" + self.info.id)}
        if self.retaining: attrs["retained"] = UnitAttr()
        invocation = EffectInvokeOp.create(operands=[binding], attributes=attrs, regions=[body.region])
        scope.region.last_block.add_op(invocation)
        if self.continuation.typ.input_type == Nothing(): return None
        received = llvm.CallOp("EffectInput", return_type=EffectLayout.input_type.base_typ())
        wrapped = WrapOp.make(received.results[0], EffectLayout.input_type)
        cast = scope.cast(wrapped.results[0], EffectLayout.input_type, self.continuation.typ.input_type)
        scope.region.last_block.add_ops([received, wrapped, cast])
        return cast.results[0]

    def invoke(self, scope, call_op, values, output_frame):
        binding = scope.handler_binding(self.receiver.name)
        scope.comp_unit.borrowing = True
        if self.continuation:
            objects = [(v, t) for v, t in values[1:] if not is_value_type(t) and not isinstance(t, Coro)]
            # Arguments keep their identity across transfer, even if the body reassigns its source variables.
            shared = [EffectFenceOp.make(value, typ, publish=True) for value, typ in objects]
            scope.region.last_block.add_ops(shared)
            borrowing = self.borrowing_input(scope, values)
            capture = AllocateOp.make(EffectLayout.capture)
            empty = llvm.ZeroOp.create(result_types=[llvm.LLVMPointerType.opaque()])
            if not self.retaining: scope.region.last_block.add_op(empty)
            cell = scope.output_region_frame_operand(self.info, self.continuation.info.id) if self.retaining else empty.results[0]
            boundary = AllocateOp.make(EffectLayout.boundary)
            state = scope.symbol_table[self.continuation.info.id].owner.state
            operands = [state, capture.results[0], boundary.results[0], cell, borrowing]
            entry = llvm.CallOp("EffectCapture", *operands, return_type=EffectLayout.entry)
            indices = [DenseArrayBase.from_list(IntegerType(64), [i]) for i in range(len(EffectLayout.entry.types))]
            parts = [llvm.ExtractValueOp(index, entry.results[0], typ) for index, typ in zip(indices, EffectLayout.entry.types)]
            initial, *frames, progress, environment = parts
            scope.region.last_block.add_ops([capture, boundary, entry, *parts])
            dispatch = Scope(scope)
            # Capture clears TLS even when the incoming frame was reused for this call.
            if output_frame or self.handler_types: dispatch.region.last_block.add_op(RestoreOutputRegionFrameOp.make(frames[1].results[0]))
        else:
            dispatch = scope
            boundary = AllocateOp.make(EffectLayout.boundary)
            enter = llvm.CallOp("EnterHandlerBoundary", boundary.results[0])
            cleanup = llvm.CallOp("ResourceAbort", binding)
            dispatch.region.last_block.add_ops([cleanup, boundary, enter])
        replacements = {}
        if self.receiver.name in self.handler_types:
            parent = llvm.CallOp("EffectParent", binding, return_type=llvm.LLVMPointerType.opaque())
            dispatch.region.last_block.add_op(parent)
            replacements[self.receiver.name] = parent.results[0]
        dispatch.set_handler_frame(self.handler_types, replacements)
        if self.is_cold(scope): call_op.attributes["cold"] = UnitAttr()
        if self.continuation is not None and self.continuation.typ == Coro():
            call_op.attributes["handler_call"] = UnitAttr()
        dispatch.region.last_block.add_op(call_op)
        if not self.continuation:
            dispatch.region.last_block.add_op(llvm.CallOp("EffectAbort", binding))
            return
        returned = llvm.CallOp("EffectReturned", state, capture.results[0], environment.results[0], borrowing)
        dispatch.region.last_block.add_op(returned)
        scope.region.last_block.add_op(IfOp.create(operands=[initial.results[0]], regions=[dispatch.region]))
        saved = [state, progress.results[0], *[frame.results[0] for frame in frames]]
        scope.region.last_block.add_op(llvm.CallOp("EffectContinue", *saved))
        addresses = [argument.results[0] for argument in shared]
        fences = [llvm.CallOp("EffectMemory", address) for address in addresses]
        if output_frame:
            cells = output_frame.entries
            captures = scope.type_env.can_capture(self.handler_types.values())
            if self.cont_region and not captures and not scope.points_to_facts.relates(self.cont_region): cells = cells[:-1]
            fences.extend(scope.effect_fence(cell, None) for cell in cells)
        # The other fences still cover program memory when this receiver has no fields.
        receiver = scope.effect_fence(*values[0]) if fences else llvm.CallOp("EffectMemory", scope.handler_data[self.receiver.name])
        fences.insert(0, receiver)
        scope.region.last_block.add_ops(fences)

    def borrowing_input(self, scope, values):
        names = [name for name, typ in self.handler_types.items() if not is_value_type(typ)]
        handlers = scope.passed_handlers(names, self.receiver.name)
        explicit = any(not is_value_type(typ) for _, typ in values[1:-1])
        local = any(isinstance(handler, LocalHandler) and not handler.rooted for handler in handlers.values())
        needed = llvm.ConstantOp(IntegerAttr.from_int_and_width(int(explicit or local), 1), IntegerType(1))
        scope.region.last_block.add_op(needed)
        result = needed.results[0]
        if explicit or local: return result
        binding = scope.handler_binding(self.receiver.name)
        crossed = llvm.CallOp("BorrowScope", binding, return_type=IntegerType(1))
        scope.region.last_block.add_op(crossed)
        result = crossed.results[0]
        for name, handler in handlers.items():
            if handler is None or isinstance(handler, LocalHandler): continue
            binding = scope.handler_binding(name)
            if name == self.receiver.name: binding = self.parent_binding(scope, binding)
            required = llvm.CallOp("BorrowBinding", binding, return_type=IntegerType(1))
            combined = llvm.OrOp(result, required.results[0])
            scope.region.last_block.add_ops([required, combined])
            result = combined.results[0]
        return result

    def parent_binding(self, scope, binding):
        parent = llvm.CallOp("EffectParent", binding, return_type=EffectLayout.pointer)
        scope.region.last_block.add_op(parent)
        return parent.results[0]

    def untype_variables(self, scope):
        if not self.continuation: Return.untype_variables(self, scope)

@dataclass
class Continuation(Expression):
    handler: str
    typ: Coro
    input_regions: tuple[str, ...] = field(default=(), init=False)

    @property
    def created_ids(self):
        return {self.info.id, *self.input_regions}

    @property
    def temporary_ids(self):
        return {self.info.id}

    def exprtype(self, scope):
        layout = scope.type_env.region_layout(self.info.id + ".$input", self.typ.input_type)
        self.input_regions = layout.slots
        constraints = scope.type_env.constraints_of(self.typ).map({"self":self.info.id})
        scope.points_to_facts = scope.points_to_facts.union(constraints)
        scope.points_to_facts.add((self.info.id, "==", self.info.id))
        return self.typ

    def codegen(self, scope):
        binding = scope.handler_binding(self.handler)
        region = llvm.CallOp("EffectOwner", binding, return_type=EffectLayout.pointer)
        scope.region.last_block.add_op(region)
        inputs = [scope.region_for_expr(name) for name in self.input_regions]
        missing = [scope.region_mapping.get(name, name) for name, handle in zip(self.input_regions, inputs) if handle is None]
        if missing: raise Exception(f"{self.info}: Could not retrieve continuation input regions: {', '.join(missing)}.")
        state = llvm.CallOp("EffectCreate", region.results[0], binding, return_type=EffectLayout.pointer)
        value = CreateCoroOp.make(state.results[0], region.results[0], self.typ, inputs)
        scope.region.last_block.add_ops([state, value])
        scope.symbol_table[self.info.id] = value.results[0]
        return value.results[0]

@dataclass
class ResumeCall(MethodCall):

    def exprtype(self, scope):
        typ = self.receiver.exprtype(scope).input_type
        if typ == Nothing() and (self.method != "call" or self.arguments):
            raise Exception(f"{self.info}: Coro supports only .call() without arguments.")
        if typ == Nothing(): return None
        if self.method != "call" or len(self.arguments) != 1:
            raise Exception(f"{self.info}: Coro[{typ}] requires .call(value) with one argument.")
        actual = argument_type(scope, self.arguments[0], typ)
        if not scope.convertible(actual, typ):
            raise Exception(f"{self.info}: Cannot resume Coro[{typ}] with {actual}.")
        object_input = isinstance(typ, FatPtr) and not get_nested_type_parameters(typ)
        if not (is_value_type(typ) or object_input or isinstance(typ, TypeParameter)):
            raise NotImplementedError(f"{self.info}: Unsupported continuation input type {typ}.")
        if not is_value_type(typ):
            root = self.receiver.info.id
            facts = scope.type_env.constraints_of(Coro(typ)).map({"self":root})
            facts = facts.union(scope.type_env.constraints_of(actual).map({"self":self.arguments[0].info.id}))
            facts.add((root + ".$input", "==", self.arguments[0].info.id), Condition.references(actual))
            scope.points_to_facts = scope.points_to_facts.union(facts)
        return None

    def codegen(self, scope):
        value = self.receiver.codegen(scope)
        unwrap = UnwrapOp.create(operands=[value], result_types=[Coro().base_typ()])
        scope.comp_unit.borrowing = True
        index = DenseArrayBase.from_list(IntegerType(64), [1])
        state = llvm.ExtractValueOp(index, unwrap.results[0], llvm.LLVMPointerType.opaque())
        scope.region.last_block.add_ops([unwrap, state])
        if self.arguments:
            argument = self.arguments[0]
            operand = argument.codegen(scope)
            typ = self.receiver.exprtype(scope).input_type
            converted = scope.cast(operand, argument.exprtype(scope), typ)
            region = RegionOfOp.make(value)
            boxed = scope.cast(converted.results[0], typ, EffectLayout.input_type, region.results[0])
            raw = UnwrapOp.create(operands=[boxed.results[0]], result_types=[EffectLayout.input_type.base_typ()])
            send = llvm.CallOp("EffectSend", state.results[0], raw.results[0])
            scope.region.last_block.add_ops([converted, region, boxed, raw, send])
            return
        token = scope.tail_resumes.get(self.info.id)
        if token is None: call = llvm.CallOp("EffectResume", state.results[0])
        else: call = TailResumeOp.create(operands=[state.results[0], token])
        scope.region.last_block.add_op(call)

@dataclass
class CancelCall(MethodCall):

    def exprtype(self, scope):
        self.receiver.exprtype(scope)
        if self.arguments: raise Exception(f"{self.info}: Coro.cancel() takes no arguments.")
        self.handler_types = {param.name:param.type(scope.type_env) for param in default_uses(self.info)}
        scope.require_handlers(self.info, self.handler_types)
        self.handler_roots = tuple(scope.handlers[name].root for name in self.handler_types)
        self.cont_region = scope.call_continuation(self.info, self.handler_types)
        self.output_region_ids = (self.cont_region,)
        scope.capture_inputs(self.cont_region, [self.receiver.info.id], self.handler_types)
        return None

    def codegen(self, scope):
        self.exprtype(scope)
        value = self.receiver.codegen(scope)
        unwrap = UnwrapOp.create(operands=[value], result_types=[Coro().base_typ()])
        index = DenseArrayBase.from_list(IntegerType(64), [1])
        state = llvm.ExtractValueOp(index, unwrap.results[0], EffectLayout.pointer)
        scope.region.last_block.add_ops([unwrap, state])
        frame = scope.make_handler_frame(self.handler_types)
        output = scope.set_output_region_frame(self.info, self.output_region_ids, continuation=self.cont_region)
        scope.comp_unit.borrowing = True
        scope.region.last_block.add_op(llvm.CallOp("EffectCancel", state.results[0], frame))
        scope.restore_output_region_frame(output)


@dataclass
class CoroutineCall(MethodCall):

    def codegen(self, scope):
        if self.method == "call": return self.call(scope)
        if self.method == "result": return self.result(scope)

    def call(self, scope):
        # A typed coroutine can suspend and protect borrowed inputs just like a Coro.
        scope.comp_unit.borrowing = True
        coro = self.receiver.codegen(scope)
        operands = [coro]
        self_type = self.exprtype(scope)
        coro_type = self.receiver.exprtype(scope)
        exchange_type = scope.simplify(Union.from_list([Nil(), coro_type.yield_type]))
        state_type = scope.type_env.coroutine_layout(coro_type).typ
        if len(self.arguments) > 0:
            cast = scope.cast(self.arguments[0].codegen(scope), self.arguments[0].exprtype(scope), exchange_type)
            unwrap = UnwrapOp.create(operands=[cast.results[0]], result_types=[exchange_type.base_typ()])
            scope.region.last_block.add_ops([cast, unwrap])
            operands = [coro, unwrap.results[0]]
        attrs = {"state_type":state_type}
        if self_type == Nothing():
            call_op = CoroCallOp.create(operands=operands, attributes=attrs)
            scope.region.last_block.add_op(call_op)
            return
        call_op = CoroCallOp.create(operands=operands, attributes=attrs, result_types=[self_type.base_typ()])
        wrap = WrapOp.make(call_op.results[0], self_type)
        scope.region.last_block.add_ops([call_op, wrap])
        return wrap.results[0]

    def result(self, scope):
        coro = self.receiver.codegen(scope)
        self_type = self.exprtype(scope)
        coro_type = self.receiver.exprtype(scope)
        layout = scope.type_env.coroutine_layout(coro_type)
        state_type = layout.typ
        get_result = CoroGetResultOp.create(operands=[coro], attributes={"state_type":state_type}, result_types=[self_type.base_typ()])
        wrap = WrapOp.make(get_result.results[0], self_type)
        scope.region.last_block.add_ops([get_result, wrap])
        if layout.output_count:
            name = f"{self.receiver.info.id}.$ret0"
            if not scope.region_operand(name): raise Exception(f"{self.info}: Could not retrieve coroutine result region {name}.")
        return wrap.results[0]

    def exprtype(self, scope):
        if self.method == "call":
            if len(self.arguments) > 1:
                raise Exception(f"{self.info}: Coroutine.call() takes only one argument.")
            yield_type = self.receiver.exprtype(scope).yield_type
            union = scope.simplify(Union.from_list([Nil(), yield_type]))
            arg_type = self.arguments[0].exprtype(scope) if self.arguments else Nil()
            if not scope.convertible(arg_type, union): raise Exception(f"{self.info}: Coroutine.call() expects a {union}, not a {arg_type}")
            return union
        if self.method != "result":
            raise Exception(f"{self.info}: Method {self.method} not available for type Coroutine.")
        coro_type = self.receiver.exprtype(scope)
        self_type = coro_type.return_type
        if self_type == Nothing():
            raise Exception(f"{self.info}: Coroutine has no return type.")
        if len(self.arguments) > 0:
            raise Exception(f"{self.info}: Coroutine.result() takes no arguments.")
        union = scope.simplify(Union.from_list([Nil(), self_type]))
        result_layout = scope.type_env.region_layout(self.info.id, union)
        facts = scope.type_env.constraints_of(coro_type).map({"self":self.receiver.info.id})
        facts = facts.union(scope.type_env.constraints_of(union).map({"self":self.info.id}))
        for i, name in enumerate(result_layout.slots): facts.add((name, "==", f"{self.receiver.info.id}.$ret{i}"))
        scope.points_to_facts = scope.points_to_facts.union(facts)
        return union

@dataclass
class FunctionLiteralCall(MethodCall):

    def codegen(self, scope):
        arg_types = [arg.exprtype(scope) for arg in self.arguments]
        args = [scope.evaluate(arg) for arg in self.arguments]
        rec_typ = self.receiver.exprtype(scope)
        for (i, arg) in enumerate(args):
            cast = scope.cast(arg, arg_types[i], rec_typ.param_types.data[i])
            unwrap = UnwrapOp(operands=[cast.results[0]], result_types=[rec_typ.param_types.data[i].base_typ()])
            scope.region.last_block.add_ops([cast, unwrap])
            args[i] = unwrap.results[0]
        ret_typ = self.exprtype(scope)
        ret_schema = ret_typ.base_typ() if ret_typ else llvm.LLVMVoidType()
        attr_dict = {"ret_type":ret_schema}
        result_types = [ret_typ] if ret_typ else []
        unwrap = UnwrapOp.create(operands=[self.receiver.codegen(scope)], result_types=[llvm.LLVMPointerType.opaque()])
        call_op = FPtrCallOp.create(operands=[unwrap.results[0], *args], attributes=attr_dict, result_types=result_types)
        scope.region.last_block.add_op(unwrap)
        unused = None if self.needs_cont else self.cont_region
        mapping = {f"arg${i}":arg.info.id for i, arg in enumerate(self.arguments)} | {"ret":self.info.id}
        mapping.update({name:scope.handlers[name].root for name in rec_typ.uses.data})
        if self.cont_region: mapping["cont"] = self.cont_region
        types = {arg.info.id:typ for arg, typ in zip(self.arguments, arg_types)} | {self.info.id:ret_typ}
        facts = scope.type_env.function_constraints(rec_typ).map(mapping)
        scope.check_output_regions(self.info, self.output_region_ids, facts, types)
        pairs = enumerate(zip(self.arguments, rec_typ.param_types.data))
        roots = {f"arg${i}":(arg.info.id, typ) for i, (arg, typ) in pairs}
        names = tuple(name for name in self.output_region_names if name != self.cont_region)
        frame = call_regions(scope, self.info.id, ret_typ, names, roots)
        frame.layout = RegionResult.for_type(scope.type_env, rec_typ.return_type)
        previous_frame = scope.set_output_region_frame(self.info, self.output_region_ids, True, self.cont_region, unused, frame)
        handler_names = tuple(rec_typ.uses.data)
        rearrange = handler_names and handler_names != tuple(scope.handlers)
        previous_handlers = scope.set_handler_frame(handler_names) if rearrange else None
        scope.region.last_block.add_op(call_op)
        if previous_handlers is not None:
            scope.region.last_block.add_op(llvm.CallOp("SetEffectFrame", previous_handlers, return_type=llvm.LLVMPointerType.opaque()))
        scope.restore_output_region_frame(previous_frame)
        if len(call_op.results) == 0: return
        return call_op.results[0]

    def apply_constraints(self, scope, ret_typ):
        typ = self.receiver.exprtype(scope)
        if self.needs_cont:
            scope.capture_inputs(self.cont_region, [arg.info.id for arg in self.arguments], typ.uses.data)
        if typ.uses.data or typ.relations != NoneAttr():
            mapping = {f"arg${i}":arg.info.id for i, arg in enumerate(self.arguments)}
            mapping.update({name:scope.handlers[name].root for name in typ.uses.data})
            mapping.update({"ret":self.info.id, "cont":self.cont_region})
            facts = scope.type_env.function_constraints(typ).map(mapping)
            scope.points_to_facts = scope.points_to_facts.union(facts)
        if not ret_typ or is_value_type(ret_typ): return
        facts = scope.type_env.constraints_of(ret_typ).map({"self":self.info.id})
        facts.add((self.info.id, "==", self.info.id))
        scope.points_to_facts = scope.points_to_facts.union(facts)

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        scope.require_handlers(self.info, rec_typ.uses.data)
        self.handler_roots = tuple(scope.handlers[name].root for name in rec_typ.uses.data)
        if self.method != "call":
            raise Exception(f"{self.info}: Method {self.method} not available for type {rec_typ}.")
        if len(rec_typ.param_types.data) != len(self.arguments):
            raise Exception(f"{self.info}: number of arguments to .call() ({len(self.arguments)}) incompatible with reciever type {rec_typ}.")
        for i, param in enumerate(rec_typ.param_types.data):
            if not scope.convertible(argument_type(scope, self.arguments[i], param), param):
                raise Exception(f"{self.info}: argument type {self.arguments[i].exprtype(scope)} not subtype of declared parameter type {param} for parameter #{i + 1}")
        ret_typ = None if rec_typ.return_type == Nothing() else rec_typ.return_type
        layout = scope.type_env.region_layout(self.info.id, ret_typ)
        self.output_region_names = layout.names
        self.output_region_ids = layout.slots
        if rec_typ.uses.data:
            contract = scope.type_env.function_constraints(rec_typ)
            captures = scope.type_env.can_capture(rec_typ.uses.data.values())
            self.needs_cont = rec_typ.relations == NoneAttr() or captures or contract.relates("cont")
            self.cont_region = scope.call_continuation(self.info, rec_typ.uses.data)
            self.output_region_names = (*self.output_region_names, self.cont_region)
            self.output_region_ids = (*self.output_region_ids, self.cont_region)
        self.apply_constraints(scope, ret_typ)
        return ret_typ

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class Indexation(MethodCall):

    def ensure_prereqs(self, scope, rec_typ):
        if self.method != "_index":
            raise Exception(f"{self.info}: Method {self.method} not available for {rec_typ}")
        num_args = len(self.arguments)
        if num_args != 1:
            raise Exception(f"{self.info}: Indexation only suppports one argument")

@dataclass
class BufferGather(Indexation):

    def temp_id(self, temp_name):
        temp_identifier_name = self.info.id + f"_{temp_name}"
        return Identifier(self.info, temp_identifier_name)

    def temp_assign(self, node_name, target, value):
        return Assignment(NodeInfo.from_info(self.info, f"assign_{node_name}"), target, value)

    def codegen(self, scope):
        self.temp_assign("receiver", self.temp_id("receiver"), self.receiver).codegen(scope)
        self.temp_assign("idx", self.temp_id("idx"), self.arguments[0]).codegen(scope)
        ret_type = self.exprtype(scope)

        # Fallback for general element types: construct a tuple literal from individual indexations
        if not ret_type.vector_like: return self.tup_literal(scope).codegen(scope)

        # If the indexing argument is a ramp literal, we can emit a contiguous vector load
        # Otherwise we fall back onto a vector gather instruction
        op = VecLoadOp if isinstance(self.arguments[0], Ramp) else GatherOp

        rec = self.temp_id("receiver").codegen(scope)
        idx = self.temp_id("idx").codegen(scope)
        gather = op.make(rec, idx, ret_type)
        scope.region.last_block.add_op(gather)
        return gather.results[0]

    def apply_constraints(self, scope):
        self.tup_literal(scope).apply_constraints(scope)

    def indexations(self, scope):
        idx_typ = self.arguments[0].exprtype(scope)
        lanes = list(enumerate(idx_typ.types.data))
        buf_index_infos = [NodeInfo.from_info(self.info, f"buffer_index_{i}") for i, t in lanes]
        tup_index_infos = [NodeInfo.from_info(self.info, f"tuple_index_{i}") for i, t in lanes]
        int_literals_infos = [NodeInfo.from_info(self.info, f"int_literal_{i}") for i, t in lanes]
        int_literals = [IntegerLiteral(int_literals_infos[i], i, 32) for i, t in lanes]
        tup_indexations = [TupleIndexation(tup_index_infos[i], self.temp_id("idx"), self.method, [int_literals[i]]) for i, t in lanes]
        return [BufferIndexation(buf_index_infos[i], self.temp_id("receiver"), self.method, [tup_indexations[i]]) for i, t in lanes]

    def tup_literal(self, scope):
        return TupleLiteral(self.info, self.indexations(scope))

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        self.ensure_prereqs(scope, rec_typ)
        idx_typ = self.arguments[0].exprtype(scope)
        if not (idx_typ.is_homogenous and len(idx_typ.types.data) > 0 and isinstance(idx_typ.types.data[0], Integer)):
            raise Exception(f"{self.info}: Indexation with a tuple must use a tuple of integers, not {idx_typ}.")
        idx_elem_type = idx_typ.types.data[0]

        # If indexing with a splat or ramp literal, cast to i64 before constructing the vector
        if (isinstance(self.arguments[0], Ramp) or isinstance(self.arguments[0], Splat)) and idx_elem_type.bitwidth < 64:
            as_info = NodeInfo.from_info(self.arguments[0].info, "cast_i64")
            self.arguments[0].value = As(as_info, self.arguments[0].value, Integer(64))
            idx_typ = self.arguments[0].exprtype(scope)
            idx_elem_type = idx_typ.types.data[0]

        if idx_elem_type.bitwidth > 64:
            raise Exception(f"{self.info}: Indexation only supported with integers up to 64 bits in width.")
        self.temp_assign("receiver", self.temp_id("receiver"), self.receiver).typeflow(scope)
        self.temp_assign("idx", self.temp_id("idx"), self.arguments[0]).typeflow(scope)
        self.apply_constraints(scope)
        return scope.simplify(Tuple.make([rec_typ.elem_type for t in idx_typ.types.data]))

@dataclass
class BufferScatter(MethodCall):

    # Evaluate the receiver, indices, and values once, and assign to temporary variables to avoid evaluating multiple times

    def temp_id(self, temp_name):
        temp_identifier_name = self.info.id + f"_{temp_name}"
        return Identifier(self.info, temp_identifier_name)

    def temp_assign(self, node_name, target, value):
        return Assignment(NodeInfo.from_info(self.info, f"assign_{node_name}"), target, value)

    def codegen(self, scope):
        self.temp_assign("receiver", self.temp_id("receiver"), self.receiver).codegen(scope)
        self.temp_assign("idx", self.temp_id("idx"), self.arguments[0]).codegen(scope)
        self.temp_assign("vals", self.temp_id("vals"), self.arguments[1]).codegen(scope)

        tup_type = self.temp_id("vals").exprtype(scope)

        # Fallback for general element types: store each individual indexation
        if not tup_type.vector_like:
            for indexation in self.indexations(scope):
                indexation.codegen(scope)
                return

        # If the indexing argument is a ramp literal, we can emit a contiguous vector load
        # Otherwise we fall back onto a vector gather instruction
        op = VecStoreOp if isinstance(self.arguments[0], Ramp) else ScatterOp

        rec = self.temp_id("receiver").codegen(scope)
        idx = self.temp_id("idx").codegen(scope)
        vals = self.temp_id("vals").codegen(scope)
        scatter = op.make(rec, idx, vals, tup_type)
        scope.region.last_block.add_op(scatter)

    def apply_constraints(self, scope):
        for indexation in self.indexations(scope):
            indexation.apply_constraints(scope)

    def indexations(self, scope):
        idx_typ = self.temp_id("idx").exprtype(scope)
        lanes = list(enumerate(idx_typ.types.data))
        buf_index_infos = [NodeInfo.from_info(self.info, f"buffer_index_{i}") for i, t in lanes]
        idx_tup_index_infos = [NodeInfo.from_info(self.info, f"idx_tuple_index_{i}") for i, t in lanes]
        val_infos = [NodeInfo.from_info(self.info, f"val_{i}") for i, t in lanes]
        int_literals_infos = [NodeInfo.from_info(self.info, f"int_literal_{i}") for i, t in lanes]
        int_literals = [IntegerLiteral(int_literals_infos[i], i, 32) for i, t in lanes]
        idx_tup_indexations = [TupleIndexation(idx_tup_index_infos[i], self.temp_id("idx"), "_index", [int_literals[i]]) for i, t in lanes]
        val_indexations = [TupleIndexation(val_infos[i], self.temp_id("vals"), "_index", [int_literals[i]]) for i, t in lanes]
        return [BufferSetIndex(buf_index_infos[i], self.temp_id("receiver"), self.method, [idx_tup_indexations[i], val_indexations[i]]) for i, t in lanes]

    def tup_literal(self, scope):
        return TupleLiteral(self.info, self.indexations(scope))

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        idx_typ = self.arguments[0].exprtype(scope)
        value_tuple_type = self.arguments[1].exprtype(scope)
        if not (isinstance(value_tuple_type, Tuple) and len(value_tuple_type.types) == len(idx_typ.types)):
            raise Exception(f"{self.info}: Indexing argument is a {idx_typ} but values inserted are {value_tuple_type}.")
        if not (idx_typ.is_homogenous and len(idx_typ.types.data) > 0 and isinstance(idx_typ.types.data[0], Integer)):
            raise Exception(f"{self.info}: Indexation with a tuple must use a tuple of integers, not {idx_typ}.")
        idx_elem_type = idx_typ.types.data[0]

        # If indexing with a splat or ramp literal, cast to i64 before constructing the vector
        if (isinstance(self.arguments[0], Ramp) or isinstance(self.arguments[0], Splat)) and idx_elem_type.bitwidth < 64:
            as_info = NodeInfo.from_info(self.arguments[0].info, "cast_i64")
            self.arguments[0].value = As(as_info, self.arguments[0].value, Integer(64))
            idx_typ = self.arguments[0].exprtype(scope)
            idx_elem_type = idx_typ.types.data[0]

        if idx_elem_type.bitwidth > 64:
            raise Exception(f"{self.info}: Indexation only supported with integers up to 64 bits in width.")

        if not scope.convertible(value_tuple_type.types.data[0], rec_typ.elem_type):
            raise Exception(f"{self.info}: Value being placed in buffer is of type {value_tuple_type}, but buffer is of type {rec_typ}.")

        self.temp_assign("receiver", self.temp_id("receiver"), self.receiver).typeflow(scope)
        self.temp_assign("idx", self.temp_id("idx"), self.arguments[0]).typeflow(scope)
        self.temp_assign("vals", self.temp_id("vals"), self.arguments[1]).typeflow(scope)

        self.apply_constraints(scope)

@dataclass
class BufferIndexation(Indexation):

    def codegen(self, scope):
        self_typ = self.exprtype(scope)
        idx_type = self.arguments[0].exprtype(scope)
        idx = self.arguments[0].codegen(scope)
        cast = scope.cast(idx, idx_type, Integer(64))
        operands = [self.receiver.codegen(scope), cast.results[0]]
        if isinstance(self_typ, TypeParameter):
            parameterization = scope.get_parameterization(self_typ)
            operands.append(parameterization)
        attr_dict = {"typ":self_typ.base_typ()}
        buf_get = BufferGetOp.create(operands=operands, result_types=[self_typ], attributes=attr_dict)
        scope.region.last_block.add_ops([cast, buf_get])
        return buf_get.results[0]

    def apply_constraints(self, scope, elem_type):
        if is_value_type(elem_type): return
        scope.points_to_facts.add((self.info.id, "<", self.receiver.info.id), Condition.references(elem_type))
        names = scope.type_env.region_layout(self.info.id, elem_type).names
        if len(names) < 2: return
        facts = scope.type_env.constraints_of(elem_type).map({"self":self.info.id})
        scope.points_to_facts = scope.points_to_facts.union(facts)
        scope.points_to_facts.expose({name:self.info.id for name in names if name != self.info.id})

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        self.ensure_prereqs(scope, rec_typ)
        idx_typ = self.arguments[0].exprtype(scope)
        if not isinstance(idx_typ, Integer):
            raise Exception(f"{self.info}: Indexation currently only supported with integers.")
        if idx_typ.bitwidth > 64:
            raise Exception(f"{self.info}: Indexation only supported with integers up to 64 bits in width.")
        elem_type = scope.simplify(rec_typ.elem_type)
        self.apply_constraints(scope, elem_type)
        return elem_type

@dataclass
class BufferCopyRange(MethodCall):

    def exprtype(self, scope):
        if len(self.arguments) != 4:
            raise Exception(f"{self.info}: Buffer.copy_from takes a source, source index, destination index, and count.")
        target = scope.simplify(self.receiver.exprtype(scope))
        source = scope.simplify(self.arguments[0].exprtype(scope))
        if source != target:
            raise Exception(f"{self.info}: Buffer copying requires identical element types, not {source} and {target}.")
        for argument in self.arguments[1:]:
            typ = argument.exprtype(scope)
            valid = isinstance(typ, Integer) and typ.bitwidth <= 64
            if not valid: raise Exception(f"{self.info}: Buffer copy indices and count must be integers up to 64 bits wide.")
        scope.points_to_facts.add((self.receiver.info.id, "<", self.arguments[0].info.id), Condition.references(target.elem_type))

    def codegen(self, scope):
        target = self.receiver.codegen(scope)
        source = self.arguments[0].codegen(scope)
        indices = [scope.cast(arg.codegen(scope), arg.exprtype(scope), Integer(64)) for arg in self.arguments[1:]]
        elem_type = scope.simplify(self.receiver.exprtype(scope).elem_type)
        operands = [target, source, *[index.results[0] for index in indices]]
        if isinstance(elem_type, TypeParameter): operands.append(scope.get_parameterization(elem_type))
        copy = BufferCopyRangeOp.create(operands=operands, attributes={"typ":elem_type.base_typ()})
        scope.region.last_block.add_ops([*indices, copy])

@dataclass
class BufferSetIndex(MethodCall):

    def codegen(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        elem_type = scope.simplify(rec_typ.elem_type)
        idx_type = self.arguments[0].exprtype(scope)
        idx = self.arguments[0].codegen(scope)
        cast_idx = scope.cast(idx, idx_type, Integer(64))
        cast_val = scope.cast(self.arguments[1].codegen(scope), self.arguments[1].exprtype(scope), elem_type)
        operands = [self.receiver.codegen(scope), cast_idx.results[0], cast_val.results[0]]
        if isinstance(elem_type, TypeParameter):
            parameterization = scope.get_parameterization(elem_type)
            operands.append(parameterization)
        attr_dict = {"typ":elem_type.base_typ()}
        buf_set = BufferSetOp.create(operands=operands, attributes=attr_dict)
        scope.region.last_block.add_ops([cast_val, cast_idx, buf_set])

    def apply_constraints(self, scope):
        value_type = self.arguments[1].exprtype(scope)
        if is_value_type(value_type): return
        scope.points_to_facts.add((self.receiver.info.id, "<", self.arguments[1].info.id), Condition.references(value_type))

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        id_typ = self.arguments[0].exprtype(scope)
        if not isinstance(id_typ, Integer):
            raise Exception(f"{self.info}: Indexation currently only supported with integers.")
        if id_typ.bitwidth > 64:
            raise Exception(f"{self.info}: Indexation only supported with integers up to 64 bits in width.")
        value_type = argument_type(scope, self.arguments[1], rec_typ.elem_type)
        if not scope.convertible(value_type, rec_typ.elem_type):
            raise Exception(f"{self.info}: Value being placed in buffer is of type {value_type}, but buffer is of type {rec_typ}.")
        self.apply_constraints(scope)

@dataclass
class TupleIndexation(Indexation):

    def codegen(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        get = TupleGetOp.make(self.receiver.codegen(scope), self.arguments[0].value, rec_typ)
        scope.region.last_block.add_op(get)
        return get.results[0]

    def apply_constraints(self, scope):
        index_string = str(self.arguments[0].value)
        member = self.receiver.exprtype(scope).types.data[self.arguments[0].value]
        condition = Condition.references(scope.simplify(member))
        scope.points_to_facts.add((self.receiver.info.id + "." + index_string, "==", self.info.id), condition)
        scope.points_to_facts.add((self.receiver.info.id, "<", self.receiver.info.id + "." + index_string), condition)

    def exprtype(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        self.ensure_prereqs(scope, rec_typ)
        if not isinstance(self.arguments[0], IntegerLiteral):
            raise Exception(f"{self.info}: Tuple indexation currently only supported with integer literals.")
        self.apply_constraints(scope)
        return rec_typ.types.data[self.arguments[0].value]

@dataclass
class TupleSetIndex(MethodCall):

    def codegen(self, scope):
        rec_typ = self.receiver.exprtype(scope)
        set_op = TupleSetOp.make(self.receiver.codegen(scope), self.arguments[1].codegen(scope), self.arguments[0].value, rec_typ)
        scope.region.last_block.add_op(set_op)
        return set_op.results[0]

    def apply_constraints(self, scope):
        index_string = str(self.arguments[0].value)
        condition = Condition.references(scope.simplify(self.arguments[1].exprtype(scope)))
        scope.points_to_facts.add((self.receiver.info.id + "." + index_string, "==", self.arguments[1].info.id), condition)
        scope.points_to_facts.add((self.receiver.info.id, "<", self.receiver.info.id + "." + index_string), condition)

    def exprtype(self, scope):
        indexation = TupleIndexation(self.info, self.receiver, "_index", [self.arguments[0]])
        assign = Assignment(self.info, indexation, self.arguments[1])
        assign.typeflow(scope)

@dataclass
class ClassMethodCall(MethodCall):

    @property
    def subexpressions(self):
        return [*self.arguments]

    def target_type(self, scope):
        return scope.type_env.validated_type(self.info, scope.simplify(self.receiver))

    def resolved_receiver(self, scope):
        target = self.target_type(scope)
        if isinstance(target, TypeParameter): return scope.type_env.method_bound(target, "_Self_" + self.method)
        return target

    def codegen(self, scope):
        rec_typ = self.resolved_receiver(scope)
        rec_class = scope.get_class(self.info, rec_typ)
        target = self.target_type(scope)

        vtable_size = IntegerAttr.from_int_and_width(rec_class.vtable_size(), 64)
        arg_types = [arg.exprtype(scope) for arg in self.arguments]
        behavior = self.candidates(scope, rec_typ, "_Self_" + self.method, arg_types)[0]
        
        args = [scope.evaluate(arg) for arg in self.arguments]
        converted_types = self.codegen_arguments(scope, behavior, rec_typ, arg_types, args)
        broad, specialized = self.simple_exprtype(scope)
        self.check_output_regions(scope, behavior, rec_typ, specialized)
        offset = IntegerAttr.from_int_and_width(behavior.offset, 32)
        vptrs = ArrayAttr([t.symbol() if not isinstance(t, FatPtr) else NoneAttr() for t in converted_types])
        ret_schema = broad.base_typ() if broad else llvm.LLVMVoidType()
        attr_dict = {
            "offset":offset,
            "vptrs":vptrs,
            "vtable_size":vtable_size,
            "ret_type":ret_schema,
            "ret_type_unq":ret_schema,
            "class_name":StringAttr(rec_class.symbol_name()),
        }
        result_types = [broad] if broad else []
        ary_type = llvm.LLVMArrayType.from_size_and_type(len(args), llvm.LLVMPointerType.opaque())
        parameterizations = self.parameterizations(converted_types, scope, behavior)
        operands = [parameterizations, *args]

        #if(all(t in builtin_types.values() for t in arg_types)):
        #    concrete_method = simulate_LUA(behavior.automaton, arg_types, scope)
        #    debug_print(concrete_method)
        #    call_name = StringAttr(concrete_method.defining_class.name + concrete_method.name + "_" + str(concrete_method.offset))
        #    attr_dict = {"func_name":call_name, "ret_type":ret_schema}
        #    call_op = FunctionCallOp.create(operands=operands, attributes=attr_dict, result_types=result_types)
        #    scope.region.last_block.add_op(call_op)
        #    return call_op.results[0] if len(call_op.results) > 0 else None

        unused = None if self.needs_cont else self.cont_region
        regions = self.output_region_ids
        frame = self.region_frame(scope, behavior, target, specialized)
        previous_frame = scope.set_output_region_frame(self.info, regions, self.needs_output_regions, self.cont_region, unused, frame)
        call_type = ClassMethodCallOp
        if isinstance(target, (TypeParameter, SelfType)):
            call_type = TypeMethodCallOp
            operands.insert(0, scope.get_parameterization(target))
        call_op = call_type.create(operands=operands, attributes=attr_dict, result_types=result_types)
        scope.region.last_block.add_op(call_op)
        scope.restore_output_region_frame(previous_frame)
        if len(call_op.results) == 0: return None
        cast = behavior.cast_result(scope, call_op.results[0], broad, specialized, rec_typ, arg_types)
        scope.region.last_block.add_op(cast)
        return cast.results[0]

    def parameterizations(self, arg_types, scope, behavior=None):

        # for each passed argument, add a parameterization representing its static type to the parameterizations array
        parameterizations = [scope.get_parameterization(t) for t in arg_types]

        parameterizations.extend(self.result_parameterizations(behavior, scope))
        pointer = llvm.LLVMPointerType.opaque()
        ary = ParameterizationsArrayOp.create(operands=parameterizations, result_types=[pointer])
        parameters = self.class_parameters(scope)
        called_type = scope.get_parameterization(self.target_type(scope))
        context = ClassContextOp.create(operands=[ary.results[0], parameters.result, parameters.bound, called_type], result_types=[pointer])
        scope.region.last_block.add_ops([ary, context])
        return context.results[0]

    def class_parameters(self, scope):
        target = self.target_type(scope)
        pointer = llvm.LLVMPointerType.opaque()
        if isinstance(target, (TypeParameter, SelfType)):
            descriptor = scope.get_parameterization(target)
            parameters = ClassParametersOp.create(operands=[descriptor], result_types=[pointer, pointer])
        else:
            types = target.type_params.data if isinstance(target, FatPtr) and target.type_params != NoneAttr() else ()
            values = [scope.get_parameterization(typ) for typ in types]
            parameters = ClassParametersArrayOp.create(operands=values, result_types=[pointer, pointer])
        scope.region.last_block.add_op(parameters)
        return parameters

    def additional_constraint_mappings(self):
        return { "ret":self.info.id }

    def simple_exprtype(self, scope):
        rec_typ = self.resolved_receiver(scope)
        rec_class = scope.get_class(self.info, rec_typ)

        name = "_Self_" + self.method
        named = self.named_behaviors(scope, rec_typ, name)
        arg_types = method_argument_types(scope, rec_typ, named, self.arguments)
        behaviors = [b for b in named if b.applicable(rec_typ, scope, name, arg_types)]
        if len(behaviors) == 0:
            raise Exception(f"{self.info}: there exists no overload of class method {rec_typ.cls.data}.{self.method} compatible with argument types {arg_types}")
        if len(behaviors) > 1:
            raise Exception(f"{self.info}: invocation of {rec_typ.cls.data}.{self.method} with argument types {arg_types} is ambiguous.")
        behavior_decl = behaviors[0]
        if isinstance(self.target_type(scope), TypeParameter): check_variance(rec_class, behavior_decl.methods, self.info)
        abstract = any(isinstance(method.definition, AbstractMethodDef) for method in behavior_decl.methods)
        if not isinstance(self.target_type(scope), TypeParameter) and abstract:
            raise Exception(f"{self.info}: Class method {rec_typ.cls.data}.{self.method} has an abstract overload, and cannot be called directly.")
        broad = behavior_decl.broad_return_type()
        specialized = behavior_decl.specialized_return_type(self.target_type(scope), arg_types, scope)
        scope.type_env.visible_type(self.info, specialized)
        self.configure_output_regions(scope, behavior_decl, broad, specialized, rec_typ)
        self.apply_constraints(scope, behaviors[0], specialized, rec_typ)
        return broad, specialized

    def exprtype(self, scope):
        broad, specialized = self.simple_exprtype(scope)
        return specialized

@dataclass
class IntrinsicCall(ClassMethodCall):

    def codegen(self, scope):
        args = [arg.codegen(scope) for arg in self.arguments]
        arg_types = [arg.exprtype(scope).base_typ() for arg in self.arguments]
        op_type = self.exprtype(scope)
        for (i, arg) in enumerate(args):
            unwrap = UnwrapOp(operands=[arg], result_types=[arg_types[i]])
            scope.region.last_block.add_op(unwrap)
            args[i] = unwrap.results[0]
        call_name = ".".join(self.method.split("_"))
        intrinsic = IntrinsicOp.make(call_name, op_type.base_typ(), args)
        wrap = WrapOp.make(intrinsic.results[0], op_type)
        scope.region.last_block.add_ops([intrinsic, wrap])
        return wrap.results[0]

    def exprtype(self, scope):
        if "f16" in self.method: return Float(16)
        if "f32" in self.method: return Float(32)
        if "f64" in self.method: return Float()
        if "i32" in self.method: return Integer(32)
        if "i64" in self.method: return Integer(64)
        if "i1" in self.method: return Bool()
        raise Exception(f"{self.info}: not implemented intrinsic {self.method} for type yet")

def promote_vararg(arg, typ):
    if isinstance(typ, Float) and typ.bitwidth < 64: return As(NodeInfo.from_info(arg.info, "promote"), arg, Float())
    if isinstance(typ, Integer) and typ.bitwidth < 32:
        return As(NodeInfo.from_info(arg.info, "promote"), arg, Integer(32))
    return arg

@dataclass
class PrintCall(Expression):
    args: List[Expression]
    conversion: Optional[MethodCall] = field(default=None, init=False, repr=False, compare=False)

    @property
    def subexpressions(self):
        if self.conversion: return [self.conversion]
        return [*self.args]

    def codegen(self, scope):
        self.exprtype(scope)
        arg_type = self.args[0].exprtype(scope)
        buffer = self.conversion.codegen(scope) if self.conversion else None
        buffer_type = self.conversion.exprtype(scope) if self.conversion else None
        region_name = scope.region_mapping.get(self.conversion.info.id) if self.conversion else None
        if region_name and not scope.created_regions.get(region_name):
            region = RegionOfBufferOp.make(buffer)
            scope.region.last_block.add_op(region)
            scope.created_regions[region_name] = region.results[0]
        operands = [buffer] if self.conversion else [self.args[0].codegen(scope)]
        attr_dict = {"typ":buffer_type.base_typ() if buffer_type else arg_type.base_typ()}
        print_op = PrintOp.create(operands=operands, attributes=attr_dict, result_types=[IntegerType(32)])
        wrap = WrapOp.make(print_op.results[0])
        scope.region.last_block.add_ops([print_op, wrap])
        return wrap.results[0]

    def exprtype(self, scope):
        arg_type = self.args[0].exprtype(scope)
        self.args = [promote_vararg(self.args[0], arg_type), *self.args[1:]]
        if not is_named_fatptr(arg_type, "String"): return Integer(32)
        if not self.conversion:
            self.conversion = MethodCall(NodeInfo.from_info(self.info, "c_string"), self.args[0], "c_string", [])
        self.conversion.exprtype(scope)
        return Integer(32)

@dataclass
class PrintFCall(Expression):
    args: List[Expression]

    @property
    def subexpressions(self):
        return [*self.args]

    def codegen(self, scope):
        operands = [arg.codegen(scope) for arg in self.args]
        print_op = PrintFOp.create(operands=operands, result_types=[IntegerType(32)])
        wrap = WrapOp.make(print_op.results[0])
        scope.region.last_block.add_ops([print_op, wrap])
        return wrap.results[0]

    def exprtype(self, scope):
        self.args = [promote_vararg(arg, arg.exprtype(scope)) for arg in self.args]
        return Integer(32)

@dataclass
class CttzCall(Expression):
    args: List[Expression]

    @property
    def subexpressions(self):
        return [*self.args]

    def codegen(self, scope):
        arg = self.args[0].codegen(scope)
        arg_type = self.args[0].exprtype(scope)
        cttz_op = CttzOp.make(arg, arg_type)
        scope.region.last_block.add_op(cttz_op)
        count = cttz_op.results[0]
        cast = scope.cast(count, count.type, Integer(32))
        scope.region.last_block.add_op(cast)
        return cast.results[0]

    def exprtype(self, scope):
        if len(self.args) != 1:
            raise Exception(f"{self.info}: cttz call should take 1 argument, not {len(self.args)}")
        arg_type = self.args[0].exprtype(scope)
        if not isinstance(arg_type, Integer) and not (isinstance(arg_type, Tuple) and arg_type.is_bitvector):
            raise Exception(f"{self.info}: cttz requires an integer or Tuple[N x bool], not {arg_type}")
        return Integer(32)

@dataclass
class BlsrCall(Expression):
    args: List[Expression]

    @property
    def subexpressions(self):
        return [*self.args]

    def codegen(self, scope):
        arg = self.args[0].codegen(scope)
        arg_type = self.args[0].exprtype(scope)
        blsr_op = BlsrOp.make(arg, arg_type)
        scope.region.last_block.add_op(blsr_op)
        return blsr_op.results[0]

    def exprtype(self, scope):
        if len(self.args) != 1:
            raise Exception(f"{self.info}: blsr call should take 1 argument, not {len(self.args)}")
        arg_type = self.args[0].exprtype(scope)
        if not (isinstance(arg_type, Tuple) and arg_type.is_bitvector):
            raise Exception(f"{self.info}: blsr call currently only implemented for Tuple[N x bool], not {arg_type}")
        return arg_type

@dataclass
class SizeOfCall(Expression):
    typ: TypeAttribute

    def codegen(self, scope):
        typ = scope.simplify(self.typ)
        parameterization = scope.get_parameterization(typ)
        size_alignment_tuple = llvm.LLVMStructType.from_type_list([IntegerType(64), IntegerType(64)])
        sizeop = SizeOp.create(operands=[parameterization], result_types=[size_alignment_tuple])
        ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        size = llvm.ExtractValueOp(ary, sizeop.results[0], IntegerType(64))
        wrap = WrapOp.make(size.results[0])
        scope.region.last_block.add_ops([sizeop, size, wrap])
        return wrap.results[0]

    def exprtype(self, scope):
        scope.type_env.visible_type(self.info, scope.simplify(self.typ))
        return Integer(64)

@dataclass(frozen=True)
class Construction:
    receiver: SelfType
    arguments: tuple[TypeAttribute, ...]
    info: NodeInfo = field(compare=False)

    def check(self, method, scope):
        body = Scope(scope)
        body.type_env = TypeEnvironment(method.type_env)
        receiver = method.cls.type()
        body.type_env.add_alias(self.receiver, SelfType.of(receiver))
        args = [body.simplify(arg) for arg in self.arguments]
        candidates = [b for b in method.cls.behaviors if b.applicable(receiver, body, "init", args)]
        name = f"{method.definition.defining_class.name}.{method.definition.name.removeprefix('_Self_')}"
        info = f"{method.cls.info}: Inherited {name} constructs Self at {self.info}"
        if len(candidates) != 1: raise Exception(f"{info}: No unique initializer in {method.cls.name} for {args}.")
        candidates[0].check_constructor(info, receiver, args, body)


@dataclass
class ObjectCreation(Expression):
    anon_name: str
    type: TypeAttribute
    arguments: List[Expression]
    method: Expression | None = None
    initializer: Optional[MethodCall] = field(default=None, init=False, repr=False, compare=False)

    def bind_type(self, scope, expected):
        self.type = scope.type_env.constructor_context(self.info, self.type, expected)

    @property
    def subexpressions(self):
        return [self.method] if self.method else [*self.arguments]

    @property
    def created_ids(self):
        # Unused physical ABI slots must not become local regions.
        initializer = self.initializer
        init_regions = set(initializer.output_region_ids) & initializer.created_ids if initializer else set()
        created_ids = {self.info.id, *getattr(self, "hidden_region_ids", set()), *init_regions}
        return created_ids | self.exception_info().created_ids | super().created_ids

    @property
    def deferred_region_ids(self):
        initializer = self.initializer
        init_regions = set(initializer.output_region_ids) & initializer.deferred_region_ids if initializer else set()
        return init_regions | super().deferred_region_ids

    def exception_info(self):
        file_name = StringLiteral(NodeInfo.from_info(self.info, "file_name"), str(self.info.filepath).replace("\\", "/"))
        line_number = IntegerLiteral(NodeInfo.from_info(self.info, "line_number"), self.info.line_number, 32)
        anon_id = Identifier(self.info, self.anon_name)
        return MethodCall(NodeInfo.from_info(self.info, "set_exception_info"), anon_id, "set_info", [line_number, file_name])

    def codegen(self, scope):

        self_type = self.exprtype(scope)
        if self.method: return self.method.codegen(scope)
        arguments = [scope.evaluate(arg) for arg in self.arguments]
        if isinstance(self_type, SelfType):
            value = allocate_self(scope, self.info, self_type)
        else:
            cls = scope.get_class(self.info, self_type)
            n_data_fields = len(cls.stored_data_fields())
            parameterizations = self.parameterizations(cls, self_type, scope)
            field_count = IntegerAttr.from_int_and_width(n_data_fields, 32)
            region_name = scope.region_mapping[self.info.id] if self.info.id in scope.region_mapping else ""
            region = scope.region_for_expr(self.info.id)
            if region_name and region is None: raise Exception(f"{self.info}: No allocation handle for {cls.name} in {region_name}.")
            class_name = StringAttr(cls.symbol_name())
            hidden_regions = self.hidden_region_operands(scope, cls)
            new_op = NewOp.make(parameterizations, cls.base_typ(), class_name, field_count, region_name, self_type, region, hidden_regions)
            scope.region.last_block.add_op(new_op)
            value = new_op.results[0]
            initialize_fields(scope, cls, value, lambda name: scope.region_operand(f"{self.info.id}.{name}"))
        scope.symbol_table[self.anon_name] = value
        scope.type_table[self.anon_name] = self_type

        self.initializer.codegen(scope, arguments)

        exception_type = FatPtr.basic("Exception")
        is_exception = scope.subtype(self_type, exception_type)
        if is_exception:
            self.exception_info().codegen(scope)

        return value

    def hidden_region_operands(self, scope, cls):
        return [self.hidden_region_operand(scope, cls, region) for region in cls.hidden_virtual_regions()]

    def hidden_region_operand(self, scope, cls, region):
        suffix = cls.region_suffix(region.name)
        paths = (f"{self.info.id}.{suffix}", f"{self.anon_name}.{suffix}")
        for path in paths:
            operand = scope.region_operand(scope.region_mapping.get(path, path))
            if operand: return operand
        name = scope.region_mapping.get(paths[0], paths[0])
        created = scope.create_region(name)
        for path in paths:
            scope.created_regions[path] = created
            mapped = scope.region_mapping.get(path)
            if mapped: scope.created_regions[mapped] = created
        return created

    def parameterizations(self, created_cls, self_type, scope):
        if self_type.type_params == NoneAttr(): return []

        parameterizations = []
        formal_type = created_cls.type()
        for new_instance_type_field in created_cls.stored_type_fields():
            field_formal_type = scope.specialize([formal_type], [self_type], new_instance_type_field.declaration.type_param)
            parameterizations.append(scope.get_parameterization(field_formal_type))

        return parameterizations

    def typeflow(self, scope):
        self.exprtype(scope)

    def deduced_type_for_method(self, method, arg_types, cls_type, scope):
        param_types = method.param_types()
        arg_ancestors = []
        for arg_type, param_type in zip(arg_types, param_types):
            if isinstance(arg_type, SelfType): arg_type = arg_type.upper()
            ancestors = scope.ancestors(arg_type)
            matching_ancestor = next((anc for anc in ancestors if scope.matches(anc, param_type)), None)
            if not matching_ancestor: return None
            arg_ancestors.append(matching_ancestor)
        return scope.specialize(param_types, arg_ancestors, cls_type)

    # try to deduce the reciever type from the argument types, e.g. Pair{5, 6} => Pair[i32, i32].new(5, 6)
    def deduce_type_parameters(self, simplified_type, arg_types, scope):
        cls = scope.get_class(self.info, simplified_type)
        cls_type =  cls.type()
        for name in ("_Self_new", "init"):
            behavior_candidates = [behavior for behavior in cls.behaviors if behavior.name == name and behavior.arity == len(self.arguments)]
            methods = chain.from_iterable(behavior.methods for behavior in behavior_candidates)
            deduced_candidates = [t for t in (self.deduced_type_for_method(method, arg_types, cls_type, scope) for method in methods) if t]
            if len(deduced_candidates) == 1: return deduced_candidates[0]
            if len(deduced_candidates) > 1: raise Exception(f"{self.info}: Could not deduce type parameters from {simplified_type}.new with argument types {arg_types}")
        #print(f"deduced type {deduced_candidates[0]} for {simplified_type}.new with argument types {arg_types}")
        raise Exception(f"{self.info}: Could not deduce type parameters from {simplified_type}.new with argument types {arg_types}")

    def factory_is_current_method(self, scope, behavior, receiver_type, input_types):
        if not scope.method: return False
        current = scope.method.definition
        if not isinstance(current, ClassMethodDef): return False
        if current.name != "_Self_new": return False
        def possible(method):
            params = [scope.specialize([method.cls.type()], [receiver_type], param) for param in method.param_types()]
            return all(types_overlap(scope.type_env, arg, param) for arg, param in zip(input_types, params))
        definitions = {method.definition for method in behavior.methods if possible(method)}
        if current not in definitions: return False
        if definitions == {current}: return True
        raise Exception(f"{self.info}: construction may recursively dispatch to the current Self.new")

    def check_init(self, scope, behavior, receiver, args):
        if not isinstance(receiver, SelfType) and not any(method.missing_init_fields for method in behavior.methods): return
        converted = tuple(behavior.argument_types(receiver, args, scope))
        behavior.check_constructor(self.info, receiver, converted, scope)
        if not isinstance(receiver, SelfType) or scope.constructions is None: return
        use = Construction(receiver, converted, self.info)
        if use not in scope.constructions: scope.constructions.append(use)

    def exprtype(self, scope):
        if self.method: return self.method.exprtype(scope)
        simplified_type = scope.type_env.qualify(self.type, self.info)
        if isinstance(simplified_type, TypeParameter):
            self.method = ClassMethodCall(self.info, simplified_type, "new", self.arguments)
            return self.method.exprtype(scope)
        if isinstance(simplified_type, Buffer):
            if len(self.arguments) != 1: raise Exception(f"{self.info}: Buffer construction requires one size argument.")
            self.method = CreateBuffer(self.info, simplified_type, self.arguments[0])
            return self.method.exprtype(scope)
        if isinstance(simplified_type, FatPtr) and simplified_type.cls.data == "Buffer":
            raise Exception(f"{self.info}: Buffer type must be parameterized, like Buffer[i8] or Buffer[f64]")
        cls = scope.get_class(self.info, simplified_type)
        cls.ensure_layout_conformant(self.info)
        named = [b for b in cls.behaviors if b.name in ("_Self_new", "init") and b.arity == len(self.arguments)]
        if simplified_type.type_params == NoneAttr() and len(cls.type_parameters) > 0:
            input_types = method_argument_types(scope, cls.type(), named, self.arguments)
            simplified_type = self.deduce_type_parameters(simplified_type, input_types, scope)
        simplified_type = scope.type_env.validated_type(self.info, simplified_type)
        input_types = method_argument_types(scope, simplified_type, named, self.arguments)

        factory_behaviors = [behavior for behavior in cls.behaviors if behavior.applicable(simplified_type, scope, "_Self_new", input_types)]
        if len(factory_behaviors) > 1:
            raise Exception(f"{self.info}: invocation of {simplified_type}.new with argument types {input_types} is ambiguous.")
        factory = factory_behaviors[0] if factory_behaviors else None
        if factory and not self.factory_is_current_method(scope, factory, simplified_type, input_types):
            self.method = ClassMethodCall(self.info, simplified_type, "new", self.arguments)
            return self.method.exprtype(scope)

        behaviors = [behavior for behavior in cls.behaviors if behavior.applicable(simplified_type, scope, "init", input_types)]
        if len(behaviors) == 0:
            debug_print(cls.behaviors)
            raise Exception(f"{self.info}: No init method in class {simplified_type} matches the argument types {input_types}")
        if len(behaviors) > 1:
            raise Exception(f"{self.info}: invocation of {simplified_type}.init with argument types {input_types} is ambiguous.")
        behavior = behaviors[0]
        self.check_init(scope, behavior, simplified_type, input_types)
        offender = cls.abstract_method()
        if offender:
            raise Exception(f"{self.info}: Cannot instantiate class {simplified_type} with abstract method {offender.definition.name} defined in class {offender.definition.defining_class.name}")
        hidden_suffixes = {cls.region_suffix(region.name) for region in cls.hidden_virtual_regions()}
        self.hidden_region_ids = {f"{root}.{suffix}" for root in (self.info.id, self.anon_name) for suffix in hidden_suffixes}
        for root in (self.info.id, self.anon_name):
            type_constraints = scope.type_env.constraints_of(simplified_type).map({"self":root})
            scope.points_to_facts = scope.points_to_facts.union(type_constraints)
        scope.type_table[self.anon_name] = simplified_type
        anon_id = Identifier(self.info, self.anon_name)
        if not self.initializer:
            self.initializer = InitCall(NodeInfo.from_info(self.info, "init_call"), anon_id, "init", self.arguments)
        self.initializer.exprtype(scope)
        result_regions = type_region_param_names(scope, self.info.id, simplified_type)
        object_regions = type_region_param_names(scope, self.anon_name, simplified_type)
        for result, obj in zip(result_regions, object_regions): scope.points_to_facts.add((result, "==", obj))
        if scope.subtype(simplified_type, FatPtr.basic("Exception")):
            self.exception_info().exprtype(scope)
        return simplified_type

@dataclass
class ExternDef(Statement):
    uses = ()
    name: str
    constraints : Constraints
    params: List['VarDecl']
    arity: int
    _return_type: TypeAttribute
    yield_type: TypeAttribute

    @property
    def definition(self):
        return self

    def symbol_name(self):
        return self.name

    @property
    def provides_output_regions(self):
        return False

    def ensure_conformant(self, comp_unit, node_info):
        return

    def codegen(self, scope):
        symbol_name = self.symbol_name()
        if symbol_name in scope.comp_unit.codegenned: return
        if self.name == "printf":
            scope.comp_unit.codegenned.add(symbol_name)
            return
        arg_types = [param.type(scope.type_env).base_typ() for param in self.params]
        result_type = self.return_type().base_typ() if self.return_type() else llvm.LLVMVoidType()
        func = llvm.FuncOp(symbol_name, llvm.LLVMFunctionType(arg_types, result_type), llvm.LinkageAttr("external"))
        scope.comp_unit.toplevel_ops.append(func)
        scope.region.last_block.add_op(func)
        scope.comp_unit.codegenned.add(symbol_name)

    def interface_codegen(self, scope):
        self.codegen(scope)

    def return_type(self):
        return self._return_type

    def typeflow(self, scope):
        param_scope = Scope(scope)
        for param in self.params: param.typeflow(param_scope)

@dataclass
class FunctionDef(Statement):
    name: str
    _constraints : Constraints
    params: List['VarDecl']
    arity: int
    _return_type: TypeAttribute
    yield_type: TypeAttribute
    body: BlockNode
    hasreturn: bool
    insertion_points: dict = field(default_factory=dict)
    region_mapping: dict = field(default_factory=dict)
    borrowed_regions: set[str] = field(default_factory=set)
    liveness_at_start: dict = field(default_factory=dict)
    output_region_slots: tuple[str, ...] = field(default_factory=tuple)
    module_id: Optional[ModuleId] = field(default=None, repr=False, compare=False)
    uses: tuple['VarDecl', ...] | None = None
    type_env: TypeEnvironment = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.uses is None: self.uses = default_uses(self.info)

    @property
    def definition(self):
        return self

    @property
    def provides_output_regions(self):
        return True

    def derived_results(self, scope, layout):
        inputs = {param.name:self.type_env.simplify(param.type(self.type_env)) for param in self.params}
        return result_sources(scope, layout, inputs, self._constraints)

    def ensure_conformant(self, comp_unit, node_info):
        return

    def symbol_name(self):
        if self.name == "report_exception":
            return self.name
        return f"{self.module_id}.{safe_name_part(self.name)}"

    def codegen(self, scope):
        symbol_name = self.symbol_name()
        if symbol_name in scope.comp_unit.codegenned: return
        body_scope = Scope(scope, method=self)
        body_scope.set_region_plan(self)
        body_scope.type_table = {}
        body_scope.symbol_table = {}
        body_scope.set_live_regions(self.liveness_at_start)
        self.wrap_params(body_scope)
        body_scope.receive_handlers(self.uses)
        body_scope.receive_output_regions(self.output_region_slots)
        body_scope.region_inputs.bind(body_scope, self.derived_results(body_scope, body_scope.region_signature.layout))
        body_scope.codegen_body(self.body)
        result_type = self.return_type()
        result_type = scope.simplify(result_type).base_typ() if result_type else llvm.LLVMVoidType()
        attr_dict = {
            "func_name":StringAttr(symbol_name),
            "result_type":result_type,
            "yield_type":scope.simplify(self.yield_type)
        }
        func_op = FunctionDefOp.create(attributes=attr_dict, regions=[body_scope.region])
        scope.comp_unit.toplevel_ops.append(func_op)
        scope.region.last_block.add_op(func_op)
        scope.comp_unit.codegenned.add(symbol_name)

    def interface_codegen(self, scope):
        symbol_name = self.symbol_name()
        if symbol_name in scope.comp_unit.codegenned: return
        arg_types = [param.type(scope.type_env).base_typ() for param in self.params]
        result_type = self.return_type()
        result_type = scope.simplify(result_type).base_typ() if result_type else llvm.LLVMVoidType()
        func = llvm.FuncOp(symbol_name, llvm.LLVMFunctionType(arg_types, result_type), llvm.LinkageAttr("external"))
        scope.comp_unit.toplevel_ops.append(func)
        scope.region.last_block.add_op(func)
        scope.comp_unit.codegenned.add(symbol_name)

    def return_type(self):
        return self._return_type

    @property
    def constraints(self):
        return self.constraints_for()

    def constraints_for(self, body_scope=None, annotations=None):
        annotations = self._constraints if annotations is None else annotations
        if not self.uses and "cont" in annotations.roots() and not any(param.name == "cont" for param in self.params):
            raise Exception(f"{self.info}: The cont region requires a uses clause.")
        constraints = annotations.copy()
        if self.should_infer_all_alias(constraints): constraints.all_alias = True
        if constraints.all_alias:
            roots = [param.name for param in self.params]
            if self.return_type(): roots.append("ret")
            constraints = constraints.union(Constraints(alias_groups=(roots,)))
            constraints.all_alias = False
        types = {param.name:param.type(self.type_env) for param in (*self.params, *self.uses)}
        types["ret"] = self.return_type()
        return constraints.typed(self.type_env, types)

    def should_infer_all_alias(self, constraints):
        if constraints.no_alias or constraints._set or constraints.alias_groups: return False
        references = sum(not is_value_type(param.type(self.type_env)) for param in self.params)
        result = self.return_type()
        value_result = result is None or is_value_type(self.type_env.simplify(result))
        return not (references == 1 and value_result)

    def check_lifetime_constraints(self, body_scope):
        check_function_lifetime_constraints(self, body_scope)

    def wrap_params(self, body_scope):
        body_block = body_scope.region.block
        for i, param in enumerate(self.params):
            param_type = param.type(body_scope.type_env)
            arg = body_block.insert_arg(param_type.base_typ(), i)            
            refer = WrapOp.make(body_block.args[i], param_type)
            cast = body_scope.cast(refer.results[0], param_type, param_type)
            body_block.add_ops([refer, cast])
            body_scope.symbol_table[param.name] = cast.results[0]
            body_scope.type_table[param.name] = param_type

    def typeflow(self, scope):
        if self.name[0].isupper():
            raise Exception(f"{self.info}: Function names should not be capitalized.")
        if self.uses and any(param.name == "cont" for param in (*self.params, *self.uses)):
            raise Exception(f"{self.info}: cont is reserved for the continuation region in effectful functions.")
        body_scope = Scope(scope, method=self)
        body_scope.points_to_facts = Constraints()
        body_scope.type_table = {}
        body_scope.symbol_table = {}
        for i, param in enumerate(self.params):
            param_type = param.type(scope.type_env)
            param.typeflow(body_scope)
            body_scope.type_table[param.name] = param_type
        body_scope.receive_handlers(self.uses)
        self.body.typeflow(body_scope)
        self.body.check_result(self)
        self.check_lifetime_constraints(body_scope)

@dataclass
class MethodDef(Statement):
    name: str
    _constraints: Constraints
    type_params: List[TypeAttribute]
    params: List['VarDecl']
    _return_type: TypeAttribute
    yield_type: TypeAttribute
    body: BlockNode
    defining_class: 'ClassDef'
    hasreturn: bool
    insertion_points: dict
    region_mapping: dict
    liveness_at_start: dict
    uses: tuple['VarDecl', ...] = ()

    @cached_property
    def may_construct(self):
        pending = [self.body]
        seen = set()
        while pending:
            node = pending.pop()
            if not isinstance(node, Node) or id(node) in seen: continue
            seen.add(id(node))
            if isinstance(node, (Alias, ObjectCreation, Into)): return True
            if isinstance(node, DeferredNameAccessCall) and node.attrs[-1] == "new": return True
            pending.extend(node.children())
        return False

    @property
    def mangled_name(self):
        name = self.name + "_" + clean_param_names(self.params)
        if self.variant: return f"{name.rstrip('_')}__case{self.variant}"
        return name

    variant = 0

    @property
    def arity(self):
        return len(self.params)

    def __init__(self, info, name, body, params=None, constraints=None, type_params=None, return_type=None, yield_type=None):
        self.info = info
        self.uses = default_uses(info)
        self.name = name
        self.body = body
        self._return_type = return_type
        
        self.type_params = type_params or []
        self.bounds = []
        self.params = params or []
        
        self._constraints = constraints or Constraints()
        self.inherit_contract = True
        self.yield_type = yield_type or Union.from_list([FatPtr.basic("Exception"), Nil()])

        self.defining_class = None
        self.hasreturn = False
        self.insertion_points = {}
        self.region_mapping = {}
        self.borrowed_regions = set()
        self.liveness_at_start = {}
        self.output_region_names = ()
        self.output_region_slots = ()

    def codegen(self, scope):
        #debug_print(f"codegenning {self.defining_class.name}.{self.name}")
        if self.qualified_name() in scope.comp_unit.codegenned: return
        body_scope = Scope(scope)
        self.bind_self_type(body_scope)
        body_scope.set_region_plan(self)
        arg_types = scope.behavior.broad_param_types()
        self.wrap_self(body_scope)
        self.wrap_params(body_scope, arg_types)
        tail = self.tail_call(body_scope)
        if tail:
            value = body_scope.symbol_table[self.params[-1].name]
            attrs = {"method":SymbolRefAttr(self.qualified_name())}
            entry = TailEntryOp.create(operands=[value], attributes=attrs, result_types=[EffectLayout.tail])
            body_scope.region.block.add_op(entry)
            body_scope.tail_resumes[tail.info.id] = entry.results[0]
        body_scope.receive_handlers(self.uses)

        body_scope.set_live_regions(self.liveness_at_start)
        body_scope.receive_output_regions(self.output_region_slots)
        body_scope.region_inputs.bind(body_scope, self.derived_results(body_scope))
        self.store_fields(body_scope)
        body_scope.codegen_body(self.body)
        result_type = scope.behavior.broad_return_type().base_typ() if scope.behavior.broad_return_type() else llvm.LLVMVoidType()
        self.verify_native_signature(body_scope, result_type)
        attr_dict = {
            "func_name":StringAttr(self.qualified_name()),
            "result_type":result_type,
            "yield_type":scope.simplify(self.yield_type)
        }
        func_op = FunctionDefOp.create(attributes=attr_dict, regions=[body_scope.region])
        scope.comp_unit.toplevel_ops.append(func_op)
        scope.region.last_block.add_op(func_op)
        scope.comp_unit.codegenned.add(self.qualified_name())

        if not self.has_result_entry(): return
        uses_result = any(isinstance(op, (RegionOutputOp, OutputRegionOp)) for op in func_op.walk())
        self.emit_result_entry(scope, uses_result)
        if isinstance(body_scope.simplify(self._return_type), SelfType):
            receiver_entry(scope, self, uses_result)

    def tail_call(self, scope):
        if self.name == "init" or self.return_type() or not self.params: return None
        if self.params[-1].type(scope.type_env) != Coro(): return None
        statements = self.body.statements
        if statements and type(statements[-1]) is Return: statements = statements[:-1]
        if not statements or not isinstance(statements[-1], ExpressionStatement): return None
        call = statements[-1].expr
        if isinstance(call, DeferredNameAccessCall): call = call.resolve(scope)
        if not isinstance(call, MethodCall) or call.method != "call" or call.arguments: return None
        if not isinstance(call.receiver, Identifier) or call.receiver.name != self.params[-1].name: return None
        return call

    def interface_codegen(self, scope):
        #debug_print(f"interface codegenning {self.defining_class.name}.{self.name}")
        if self.qualified_name() in scope.comp_unit.codegenned: return
        signature = self.native_signature()
        declaration = func.FuncOp.external(self.qualified_name(), signature.inputs.data, signature.outputs.data)
        scope.comp_unit.toplevel_ops.append(declaration)
        scope.region.last_block.add_op(declaration)
        scope.comp_unit.codegenned.add(self.qualified_name())

        if self.has_result_entry(): self.emit_result_entry(scope, None)

    def has_result_entry(self):
        return (not isinstance(self, (Getter, Setter, ClassMethodDef, AbstractMethodDef)) and self.name != "init"
                and self.return_type() is not None and self._constraints.relates("ret"))

    def emit_result_entry(self, scope, uses_result):
        function = self.result_entry(uses_result)
        scope.region.last_block.add_op(function)
        scope.comp_unit.toplevel_ops.append(function)

    def result_entry(self, uses_result):
        name = self.qualified_name() + "$result_entry"
        ptr = llvm.LLVMPointerType.opaque()
        if uses_result is None: return func.FuncOp.external(name, [ptr], [ptr])
        block = Block(arg_types=[ptr])
        target = block.args[0]
        if not uses_result:
            addr = AddrOfOp.from_string(self.qualified_name())
            block.add_op(addr)
            target = addr.results[0]
        block.add_op(func.Return(target))
        return func.FuncOp(name, ([ptr], [ptr]), region=Region([block]))

    def native_behavior(self):
        owner = self.defining_class.cls
        return next(item for item in owner.behaviors if any(method.definition is self for method in item.methods))

    def derived_results(self, scope):
        if self.name == "init" or not self._constraints._set: return {}
        roots = self.root_types(scope)
        layout = RegionResult.for_method(scope.type_env, self._return_type)
        return result_sources(scope, layout, roots, self._constraints)

    def native_signature(self):
        behavior = self.native_behavior()
        prefix = [] if isinstance(self, ClassMethodDef) else [FatPtr.basic("").base_typ()] * 2
        inputs = [*prefix, llvm.LLVMPointerType.opaque(), *(typ.base_typ() for typ in behavior.broad_param_types())]
        result = behavior.broad_return_type()
        return FunctionType.from_lists(inputs, [result.base_typ()] if result else [])

    def verify_native_signature(self, body, result):
        results = [] if result == llvm.LLVMVoidType() else [result]
        actual = FunctionType.from_lists([arg.type for arg in body.region.block.args], results)
        if actual != self.native_signature():
            raise ValueError(f"Emitted method signature does not match its declaration: {self.qualified_name()}")

    def qualified_name(self):
        return class_member_symbol_name(self.defining_class.module_id, self.defining_class.name, self.mangled_name)

    def return_type(self):
        return self.defining_class.type_env.simplify(self._return_type)

    def bind_self_type(self, scope):
        owner = scope.simplify(self.defining_class.cls.type())
        if isinstance(owner, FatPtr): scope.type_env.add_alias(FatPtr.basic("Self"), SelfType.of(owner))

    def wrap_self(self, body_scope):
        body_block = body_scope.region.block
        self_typ = body_scope.simplify(FatPtr.basic("Self"))
        receiver_type = self_typ if boxed_type(self_typ) else Any()
        self_arg = body_block.insert_arg(receiver_type.base_typ(), 0)
        unused = body_block.insert_arg(receiver_type.base_typ(), 1)
        refer = WrapOp.make(self_arg, receiver_type)
        if isinstance(self.defining_class, PrimitiveDef): cast = UnboxOp.exact(refer.results[0], self_typ)
        else: cast = body_scope.cast(refer.results[0], receiver_type, self_typ)
        body_block.add_ops([refer, cast])
        body_scope.symbol_table["self"] = cast.results[0]
        body_scope.type_table["self"] = self_typ

    def wrap_params(self, body_scope, arg_types, param_types=None):
        body_block = body_scope.region.block
        type_param_list = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 2)
        body_scope.symbol_table["local_parameterizations"] = type_param_list
        body_scope.type_table["local_parameterizations"] = ReifiedType()
        for i, param in enumerate(self.params):
            param_type = param.type(body_scope.type_env)
            if param_types is not None: param_type = param_types[i]
            arg = body_block.insert_arg(arg_types[i].base_typ(), i + 3)
            wrap = WrapOp.make(arg, arg_types[i])
            cast = body_scope.cast(wrap.results[0], arg_types[i], param_type)
            body_block.add_ops([wrap, cast])
            body_scope.symbol_table[param.name] = cast.results[0]
            body_scope.type_table[param.name] = param_type

    def store_fields(self, body_scope):
        for param in self.params:
            if "@" not in param.name: continue
            value = body_scope.symbol_table[param.name]
            FieldAssignment.store(body_scope, param.info, param.name, value, body_scope.type_table[param.name])

    def overridden_methods(self):
        parents_methods = (meth for meth in self.defining_class.cls.parents_methods() if meth.name == self.name)
        overridden_methods = [meth for meth in parents_methods if meth.arity == self.arity]
        if isinstance(self, AbstractMethodDef): overridden_methods = [x for x in overridden_methods if isinstance(x, AbstractMethodDef)]
        return overridden_methods

    def widely_overridden_methods(self):
        behavior = next(b for b in self.defining_class.cls.behaviors if b.name == self.name and b.arity == self.arity)
        return [*chain.from_iterable(m.definition.overridden_methods() for m in behavior.methods)]

    def ensure_return_type(self, scope):
        self.body.check_result(self)

    def self_type_constraints(self):
        return self.defining_class.type_env.constraints_of(self.defining_class.cls.type())

    @property
    def constraints(self):
        return self.with_default_alias(self.own_constraints())

    def own_constraints(self, annotations=None):
        if self.uses and any(param.name == "cont" for param in (*self.params, *self.uses)):
            raise Exception(f"{self.info}: cont is reserved for the continuation region in effectful functions.")
        annotated_facts = (self._constraints if annotations is None else annotations).copy()
        if annotated_facts.all_alias:
            annotated_facts = annotated_facts.union(Constraints(alias_groups=(self.default_alias_roots(),)))
            annotated_facts.all_alias = False

        return annotated_facts

    def handler_types(self, type_env):
        return {param.name:type_env.simplify(param.type(self.defining_class.type_env)) for param in self.uses}

    def with_default_alias(self, annotated_facts):
        if not self.should_infer_all_alias(annotated_facts): return annotated_facts
        return annotated_facts.union(Constraints(alias_groups=(self.default_alias_roots(),)))

    def should_infer_all_alias(self, annotated_facts) -> bool:
        has_no_constraints = not annotated_facts._set and not annotated_facts.alias_groups
        normal_conditions = self.name != "init" and not annotated_facts.no_alias and has_no_constraints
        type_env = self.defining_class.type_env
        types = [param.type(type_env) for param in self.params]
        if self.return_type(): types.append(self.return_type())
        has_region_root = any(not is_value_type(type_env.simplify(typ)) for typ in types)
        return normal_conditions and has_region_root

    def default_alias_roots(self):
        roots = ("self", *(param.name for param in self.params))
        if self.return_type(): roots = (*roots, "ret")
        return roots

    def annotated_points_to_facts(self, body_scope, param_names, annotations=None):

        # (self class + overridden methods + annotations + return type) constraints

        annotations = self._constraints if annotations is None else annotations
        initial_constraints = annotations if annotations.no_alias else self.constraints_for(body_scope, annotations)

        # constraints from self class
        annotated_facts = initial_constraints.union(self.self_type_constraints())

        for param in (*self.params, *self.uses):
            param_constraints = body_scope.type_env.constraints_of(param.type(body_scope.type_env)).map({"self":param.name})
            annotated_facts = annotated_facts.union(param_constraints)
        uses = self.handler_types(body_scope.type_env)
        effects = body_scope.type_env.handler_effects(uses)
        annotated_facts = annotated_facts.union(effects)

        # return type constraints
        return_constraints = body_scope.type_env.constraints_of(self.return_type()).map({"self":"ret"})
        annotated_facts = annotated_facts.union(return_constraints)

        for name in param_names: annotated_facts.add((name, "==", name))
        return expand_alias_groups(body_scope, annotated_facts, self.root_types(body_scope))

    def constraints_for(self, body_scope, annotations=None):
        if isinstance(body_scope.method, Method): return body_scope.method.constraints(annotations)
        return self.with_default_alias(self.own_constraints(annotations))

    def contract_facts(self, body_scope, param_names, annotations=None):
        annotations = self._constraints if annotations is None else annotations
        facts = self.annotated_points_to_facts(body_scope, param_names, annotations)
        parents = () if annotations.no_alias else self.overridden_methods_for(body_scope)
        return facts.expose(generic_projections(body_scope.type_env, "ret", self.return_type(), parents))

    def root_types(self, body_scope):
        root_types = {"self":self.defining_class.cls.type()}
        if isinstance(self, ClassMethodDef): root_types = {}
        for param in (*self.params, *self.uses):
            root_types[param.name] = param.type(body_scope.type_env)
        if self.uses: root_types["cont"] = Coro()
        if self.return_type(): root_types["ret"] = self.return_type()
        return root_types

    def overridden_facts(self, body_scope, group=None):
        methods = self.overridden_methods_for(body_scope) if group is None else [method.definition for method in group]
        contracts = [None] * len(methods) if group is None else [method.constraints() for method in group]
        facts = (self.parent_region_facts(method, body_scope, contract) for method, contract in zip(methods, contracts))
        overridden_facts = Constraints().union(*facts)
        facts = expand_alias_groups(body_scope, overridden_facts, self.root_types(body_scope))
        projections = generic_projections(body_scope.type_env, "ret", self.return_type(), methods)
        return facts.expose(projections)

    def parent_region_facts(self, method, scope, contract=None):
        contract = method.constraints if contract is None else contract
        facts = contract.union(method.self_type_constraints())
        for param in (*method.params, *method.uses):
            typ = scope.simplify(param.type(method.defining_class.type_env))
            facts = facts.union(scope.type_env.constraints_of(typ).map({"self":param.name}))
        return_type = scope.simplify(method.return_type())
        receiver_type = scope.simplify(method.defining_class.cls.type())
        facts = facts.union(scope.type_env.constraints_of(return_type).map({"self":"ret"}))
        facts = facts.union(scope.type_env.constraints_of(receiver_type))
        uses = method.handler_types(scope.type_env)
        names = [name for root, typ in uses.items() for name in type_region_param_names(scope, root, typ)]
        for name in names: facts.add((name, "==", name))
        if uses: facts.add(("cont", "==", "cont"))
        roots = {param.name:scope.simplify(param.type(method.defining_class.type_env)) for param in (*method.params, *method.uses)}
        roots.update({"self":receiver_type, "ret":return_type})
        for root, typ in roots.items():
            if typ and not is_value_type(typ): facts.add((root, "==", root))
        return facts.union(scope.type_env.handler_effects(uses)).typed(scope.type_env, roots).map(self.parameter_mapping(method))

    def parameter_mapping(self, parent):
        mapping = {source.name:target.name for source, target in zip(parent.params, self.params)}
        mapping.update({param.name:param.name for param in parent.uses})
        return mapping | {"self":"self", "ret":"ret", "cont":"cont"}

    def overridden_methods_for(self, body_scope):
        if isinstance(body_scope.method, Method): return body_scope.method.constraint_parents()
        return self.overridden_methods()

    def check_override_lifetime_constraints(self, body_scope, annotated_graph, param_names, values=()):
        all_overridden_methods = self.overridden_methods_for(body_scope)
        if len(all_overridden_methods) < 1: return
        annotated_graph.transform_until_stable()
        groups = [None] if self.name == "init" else body_scope.method.parent_contracts()
        for group in groups:
            overridden_facts = self.overridden_facts(body_scope, group).evaluated(values)
            if overridden_facts.all_alias: continue
            overridden_graph = PointsToGraph(overridden_facts, param_names)
            overridden_graph.transform_until_stable()
            own_name = "points-to graph specified by signature and annotations"
            parent_name = "points-to graph inherited from overridden methods' annotations"
            ok, comment = annotated_graph.is_covered_by(overridden_graph, own_name, parent_name)
            if not ok: raise Exception(f"{self.info}: Override check-- {comment}")

    def entry_region_names(self, body_scope):
        fields = [field for field in self.defining_class.cls.fields() if not isinstance(field.declaration, TypeFieldDecl)]
        fields = [field for field in fields if not is_value_type(field.type())]
        if self.name == "init":
            init_fields = {normalize_constraint_name(param.name) for param in self.params if param.name.startswith("@")}
            fields = [field for field in fields if normalize_constraint_name(field.declaration.name) in init_fields]
        field_names = [name for field in fields for name in type_region_param_names(body_scope, field.declaration.name, field.type())]

        virtual_regions = [normalize_constraint_name(reg) for reg in self.defining_class.cls.all_regions()]
        if self.name == "init":
            initialized_roots = {normalize_constraint_name(field.declaration.name) for field in fields}
            virtual_regions = [region for region in virtual_regions if self.init_region_visible(region, initialized_roots)]

        param_names = function_entry_region_names(self, body_scope)
        param_names.extend([*field_names, *virtual_regions, "self"])
        return param_names

    def callable_output_layout(self, body_scope):
        broad_return = body_scope.behavior.broad_return_type() if body_scope.behavior else self.return_type()
        layouts = [body_scope.type_env.return_region_layout("ret", broad_return)]
        if self.name != "init": layouts.append(body_scope.type_env.return_region_layout("ret", self.return_type()))
        if self.name == "init":
            self_type = body_scope.simplify(self.defining_class.cls.type())
            layouts.append(init_output_region_layout(body_scope, "self", self_type, self.params))
        names = tuple(dict.fromkeys(name for layout in layouts for name in layout.names))
        slots = tuple(dict.fromkeys(name for layout in layouts for name in layout.slots))
        if self.uses: slots = (*slots, "cont")
        return names, slots

    def pointsto_param_names(self, body_scope):
        names = [*self.entry_region_names(body_scope), *self.output_region_names]
        if self.return_type() and not is_value_type(self.return_type()):
            names.extend(type_region_param_names(body_scope, "ret", self.return_type()))
        return list(dict.fromkeys(names))

    def init_region_visible(self, region, initialized_roots):
        binding = self.defining_class.cls.virtual_region_binding(region)
        if not binding: return True
        return any(binding == root or binding.startswith(f"{root}.") for root in initialized_roots)

    def live_at_return(self, body_scope):
        result = {"self":True}
        params = (*self.params, *self.uses)
        result.update({param.name:True for param in params if not is_value_type(param.type(body_scope.type_env))})
        captures = body_scope.type_env.can_capture(handler.typ for handler in body_scope.handlers.values())
        if captures or "cont" in self.constraints_for(body_scope).roots(): result["cont"] = True
        if self.return_type() and not is_value_type(self.return_type()): result["ret"] = True
        return result

    def check_lifetime_constraints(self, body_scope):
        self.output_region_names, self.output_region_slots = self.callable_output_layout(body_scope)
        entry_names = self.entry_region_names(body_scope)
        param_names = self.pointsto_param_names(body_scope)
        annotated_facts = self.contract_facts(body_scope, param_names)
        behavior = body_scope.behavior
        mapping = {str(i):param.name for i, param in enumerate(self.params)} | {"ret":"ret", "self":"self"}
        mapping.update({param.name:param.name for param in self.uses})
        if self.uses: mapping["cont"] = "cont"
        behavior_constraints = behavior.constraints().map(mapping)
        behavior_facts = expand_alias_groups(body_scope, annotated_facts.union(behavior_constraints), self.root_types(body_scope))
        runtime_entry_names = [*entry_names]
        behavior_params = [pair for method in behavior.methods for pair in zip(self.params, method.param_types())]
        region_params = [(param, typ) for param, typ in behavior_params if not is_value_type(typ)]
        runtime_entry_names.extend(name for param, typ in region_params for name in type_region_param_names(body_scope, param.name, typ))
        input_roots = {"self", *(param.name for param in (*self.params, *self.uses))}
        constraint_names = (name for lhs, _op, rhs in behavior_constraints._set for name in (lhs, rhs))
        runtime_entry_names.extend(name for name in constraint_names if name.split(".")[0] in input_roots)
        runtime_entry_names = list(dict.fromkeys(runtime_entry_names))
        behavior_names = list(dict.fromkeys((*runtime_entry_names, *self.output_region_names)))
        for region_name in behavior_names: behavior_facts.add((region_name, "==", region_name))
        # Other overloads' fields remain runtime inputs, but are not promises made by this declaration.
        behavior_graph = PointsToGraph(behavior_facts, set(param_names))
        override_check = lambda graph, values=(): self.check_override_lifetime_constraints(body_scope, graph, param_names, values)
        regions = CallableRegions(param_names, entry_names, self.output_region_names, annotated_facts, self.live_at_return(body_scope))
        regions.override_check = override_check
        regions.runtime_entry_names = runtime_entry_names
        regions.behavior_graph = behavior_graph
        regions.behavior_names = behavior_names
        parents = body_scope.method.constraint_parents() if self.inherit_contract else ()
        parent_names = [f"{parent.defining_class.name}.{parent.name}" for parent in parents]
        if parent_names: regions.annotated_graph_name += f" (including inherited contracts from {', '.join(parent_names)})"
        check_callable_lifetime_constraints(self, body_scope, regions)
        if body_scope.method.cls is not self.defining_class.cls: return
        methods = (method for behavior in self.defining_class.cls.behaviors for method in behavior.methods)
        if not any(method is body_scope.method for method in methods): return
        contract = lambda annotations: self.contract_facts(body_scope, param_names, annotations)
        warn_region_annotations(self, body_scope, contract)

    def check_setter_num_params(self):
        if not self.name.startswith("_set_"): return
        if self.name == "_set_index":
            if len(self.params) > 1: return
            raise Exception(f"{self.info}: Index setter method []= must take at least two parameters (index and value), not {len(self.params)}")
        if len(self.params) == 1: return
        raise Exception(f"{self.info}: Setter method {self.name.replace('_set_','') + '='} must take one parameter, not {len(self.params)}")

    def typeflow_params(self, scope, body_scope):
        for param in self.params:
            if "@" not in param.name:
                param.typeflow(body_scope)
                continue
            field = next((field for field in self.defining_class.cls.fields() if field.declaration.name == param.name), None)
            if not field:
                raise Exception(f"{self.info}: field {param.name} does not exist in class {self.defining_class.name}")
            field.check_write(body_scope, param.info)
            declared = field.declaration.type(body_scope.type_env)
            actual = param.type(body_scope.type_env)
            if not scope.convertible(actual, declared): raise Exception(f"{self.info}: {param.name} has type {declared}, not {actual}")
            body_scope.type_table[param.name] = actual

    def setup_init(self, body_scope):
        if self.name != "init": return
        if self.return_type():
            raise Exception(f'{self.info}: init should not return anything')
        body_scope.type_table.pop("self")
        for key in [*body_scope.type_table.keys()]:
            if "@" not in key: continue
            body_scope.type_table.pop(key)
        for field in body_scope.cls.fields():
            if field.needs_storage() and field.nullable(): body_scope.type_table[field.declaration.name] = Nil()

    def assume_bounds(self, env):
        env.assume_bounds(self.bounds, self.info, [*self.defining_class.type_parameters, *self.type_params])

    def enforce_capitalization(self):
        if self.name[0].isupper():
            raise Exception(f"{self.info}: Method names should not be capitalized.")

    def typeflow(self, body_scope):
        self.check_setter_num_params()
        cls_constraints = self.self_type_constraints()
        body_scope.points_to_facts = body_scope.points_to_facts.union(cls_constraints)
        body_scope.points_to_facts.all_alias = False
        self.body.typeflow(body_scope)

    def param_types(self):
        return [param.type(self.defining_class.type_env) for param in self.params]

    def __hash__(self):
        return hash(self.qualified_name())

    def parent_repr(self):
        return f"MethodDef({self.name}, {self.param_types()}, "

    def __repr__(self):
        return f"MethodDef({self.name}, {self.param_types()})"

class AbstractMethodDef(MethodDef):
    def ensure_return_type(self, scope):
        if len(self.body.statements) > 0:
            raise Exception(f"{self.info}: Abstract method {self.name} should not have any statements in its body.")
    def codegen(self, scope):
        return
    def __hash__(self):
        return hash(self.qualified_name())

class Getter(MethodDef):
    pass

class Setter(MethodDef):
    pass

@dataclass(frozen=True)
class ForwardField:
    info: NodeInfo
    name: str


class ForwardedMethod(MethodDef):
    def __init__(self, target, behavior, method, bounds):
        source = method.definition
        self.target = target
        self.behavior = behavior
        self.original = method
        info = NodeInfo.from_info(target.site.info, source.mangled_name)
        # Method parameters are bound anew on the wrapper, independently of
        # the variables on the method called by its synthesized body.
        types = TypeEnvironment(target.types)
        owner = f"{target.owner.name}.{source.mangled_name}"
        formals = [TypeParameter.make(t.label.data, owner, target.owner.module_id) for t in method.type_params]
        for original, local in zip(method.type_params, formals): types.add_alias(original, local)
        resolve = types.simplify
        params = [VarDecl(info, p.name, resolve(t)) for p, t in zip(source.params, method.param_types())]
        typ = resolve(method.return_type())
        if is_named_fatptr(source._return_type, "Self"): typ = target.typ
        args = [Identifier(NodeInfo.from_info(info, p.name), p.name) for p in params]
        call = MethodCall(NodeInfo.from_info(info, "call"), Identifier(info, target.name), source.name, args)
        call.type_args = tuple(formals)
        stmt = ReturnValue if typ else ExpressionStatement
        body = BlockNode(info, [stmt(NodeInfo.from_info(info, "body"), call)])
        super().__init__(info, source.name, body, params, type_params=formals, return_type=typ)
        self.defining_class = target.owner.definition
        self.bounds = tuple(Bound(resolve(b.parameter), resolve(b.upper)) for b in bounds)
        self.uses = [VarDecl(info, key, resolve(t)) for key, t in source.handler_types(method.type_env).items()]

    def complete(self, parent):
        source = self.original.definition
        dependent = any(p.name.startswith("@") or is_named_fatptr(p._type, "Self") for p in source.params)
        if dependent or source.yield_type != DEFAULT_YIELD_TYPE:
            raise ValueError(f"{self.info}: Implement '{self.name}' explicitly.")
        if parent is not None and is_named_fatptr(parent._return_type, "Self"):
            raise ValueError(f"{self.info}: Implement '{self.name}' explicitly to return the wrapper's Self.")
        if parent is not None: return
        self._constraints = self.target.contract(self)
        self.inherit_contract = False

    def assume_bounds(self, env):
        # Substitution can put a compound type on the left of a forwarded bound.
        for bound in self.bounds:
            env.assume_bound(env.simplify(bound.parameter), env.simplify(bound.upper))

class ClassMethodDef(MethodDef):

    def codegen(self, scope):
        if self.qualified_name() in scope.comp_unit.codegenned: return
        body_scope = Scope(scope)
        self.bind_self_type(body_scope)
        body_scope.set_region_plan(self)
        arg_types = scope.behavior.broad_param_types()
        self.wrap_params(body_scope, arg_types)
        body_scope.receive_handlers(self.uses)
        body_scope.set_live_regions(self.liveness_at_start)
        body_scope.receive_output_regions(self.output_region_slots)
        body_scope.region_inputs.bind(body_scope, self.derived_results(body_scope))
        body_scope.codegen_body(self.body)
        result_type = scope.behavior.broad_return_type().base_typ() if scope.behavior.broad_return_type() else llvm.LLVMVoidType()
        self.verify_native_signature(body_scope, result_type)
        attr_dict = {
            "func_name":StringAttr(self.qualified_name()),
            "result_type":result_type,
            "yield_type":scope.simplify(self.yield_type)
        }
        func_op = FunctionDefOp.create(attributes=attr_dict, regions=[body_scope.region])
        scope.comp_unit.toplevel_ops.append(func_op)
        scope.region.last_block.add_op(func_op)
        scope.comp_unit.codegenned.add(self.qualified_name())

    def wrap_params(self, body_scope, arg_types, param_types=None):
        body_block = body_scope.region.block
        type_param_list = body_block.insert_arg(llvm.LLVMPointerType.opaque(), 0)
        arguments = ContextPartOp.make(type_param_list, 0)
        parameters = ContextPartOp.make(type_param_list, 1)
        called_type = ContextPartOp.make(type_param_list, 3)
        body_block.add_ops([arguments, parameters, called_type])
        body_scope.symbol_table["local_parameterizations"] = arguments.results[0]
        body_scope.symbol_table["class_parameterizations"] = parameters.results[0]
        body_scope.symbol_table["class_context"] = type_param_list
        body_scope.symbol_table["called_type"] = called_type.results[0]
        body_scope.type_table["local_parameterizations"] = ReifiedType()
        for i, param in enumerate(self.params):
            param_type = param.type(body_scope.type_env)
            if param_types is not None: param_type = param_types[i]
            arg = body_block.insert_arg(arg_types[i].base_typ(), i + 1)
            wrap = WrapOp.make(arg, arg_types[i])
            cast = body_scope.cast(wrap.results[0], arg_types[i], param_type)
            body_block.add_ops([wrap, cast])
            body_scope.symbol_table[param.name] = cast.results[0]
            body_scope.type_table[param.name] = param_type

    def self_type_constraints(self):
        return Constraints()

    # A single reference input needs no alias group unless the result is also a reference.
    def should_infer_all_alias(self, annotated_facts) -> bool:
        has_no_constraints = not annotated_facts._set and not annotated_facts.alias_groups
        normal_conditions = self.name != "init" and not annotated_facts.no_alias and has_no_constraints
        class_env = self.defining_class.type_env
        references = sum(not is_value_type(param.type(class_env)) for param in self.params)
        result = self.return_type()
        value_result = result is None or is_value_type(class_env.simplify(result))
        return normal_conditions and (references > 1 or (references == 1 and not value_result))

    def entry_region_names(self, body_scope):
        return function_entry_region_names(self, body_scope)

    def default_alias_roots(self):
        roots = tuple(param.name for param in self.params)
        if self.return_type(): roots = (*roots, "ret")
        return roots

    def setup_init(self, body_scope):
        if self.name == "init":
            raise Exception(f"{self.info}: Class methods should not be named init")

    def typeflow_params(self, scope, body_scope):
        self.initialize_points_to(body_scope)
        self.bind_self_type(body_scope)
        for i, param in enumerate(self.params):
            if "@" in param.name:
                raise Exception(f"{self.info}: cannot access instance field ({param.name}) in class method")
            param.typeflow(body_scope)

    def initialize_points_to(self, body_scope):
        body_scope.points_to_facts = Constraints()

    def live_at_return(self, body_scope):
        result = super().live_at_return(body_scope)
        result.pop("self")
        return result

    def ensure_capitalization(self):
        if self.name[5].isupper():
            raise Exception(f"{self.info}: Method names should not be capitalized.")

    def typeflow(self, body_scope):
        self.body.typeflow(body_scope)

    def parent_repr(self):
        return f"ClassMethod({self.name}, {self.param_types()}, "

    def __repr__(self):
        return f"ClassMethod({self.name}, {self.param_types()})"

    def __hash__(self):
        return hash(self.qualified_name())

class AbstractClassMethodDef(AbstractMethodDef, ClassMethodDef):

    def __hash__(self):
        return hash(self.qualified_name())

@dataclass
class Method:
    definition: MethodDef
    cls: "Class"
    offset: int
    _overridden_methods: List[MethodDef]
    _type_env: TypeEnvironment
    method_variants: Variants | None = field(default=None, init=False, repr=False, compare=False)
    _conformant: bool = field(default=False, init=False, repr=False, compare=False)
    _regions: RegionSignature | None = field(default=None, init=False, repr=False, compare=False)

    def set_variants(self, variants):
        self.method_variants = variants
        self._conformant = False

    def ensure_conformant(self):
        if self._conformant or not self.method_variants: return
        for method in self.method_variants.present():
            if method is not self: method.ensure_conformant()
        expected = self.conformance_contract()
        mismatch = self.method_variants.first_path(lambda method: method is None or method.conformance_contract() != expected)
        name = f"{self.cls.name}.{self.definition.name}"
        if mismatch: raise Exception(f"{self.definition.info}: Method {name} has an incompatible contract in variant {mismatch.name}.")
        self._conformant = True

    def conformance_contract(self):
        type_params = tuple(param.label.data for param in self.type_params)
        yield_type = self.type_env.simplify(self.definition.yield_type)
        definitions = (self.definition, *self.constraint_parents())
        mapping = {param.name:str(i) for method in definitions for i, param in enumerate(method.params)}
        mapping.update({"ret":"ret", "self":"self"})
        mapping.update({param.name:param.name for param in self.definition.uses})
        if self.definition.uses: mapping["cont"] = "cont"
        constraints = self.constraints().map(mapping)
        regions = constraints_contract(constraints)
        handlers = tuple(self.definition.handler_types(self.type_env).items())
        params = tuple(self.param_types())
        bounds = tuple(self.resolved_bounds())
        return MethodContract(type(self.definition), type_params, params, self.return_type(), yield_type, regions, handlers, bounds)

    def match_key(self):
        return type(self.definition), tuple(self.param_types())

    @property
    def type_env(self):
        if self._type_env: return self._type_env
        self._type_env = TypeEnvironment(self.cls.type_env)
        for param in self.definition.defining_class.type_parameters:
            self._type_env.add_alias(FatPtr.basic(param.label.data), param)
        self.add_type_parameters(self._type_env)
        self.definition.assume_bounds(self._type_env)
        return self._type_env

    def forward(self, target, behavior, bounds):
        return ForwardedMethod(target, behavior, self, bounds)

    def resolved_bounds(self):
        return [Bound(self.type_env.simplify(b.parameter), self.type_env.simplify(b.upper)) for b in self.definition.bounds]

    def result_parameters(self):
        if not self.type_params: return []
        env = TypeEnvironment(self.cls.type_env)
        self.add_type_parameters(env)
        inputs = [env.simplify(param._type) for param in self.definition.params]
        inferred = set(chain.from_iterable(get_nested_type_parameters(typ) for typ in inputs))
        return [param for param in self.type_params if param not in inferred]

    def bind_types(self, scope, explicit, expected):
        if not self.type_params: return self if not explicit else None
        if not explicit and expected is None: return self
        if explicit and len(explicit) != len(self.type_params): return None
        params = self.type_params if explicit else self.result_parameters()
        if not params: return self
        result = self.return_type()
        if not explicit and not scope.matches(expected, result): return None
        actual = explicit or tuple(scope.specialize([result], [expected], param) for param in params)
        if any(typ in params for typ in actual): return None
        env = TypeEnvironment(self.type_env)
        for param, typ in zip(params, actual): env.add_alias(param, typ)
        return replace(self, _type_env=env)

    @property
    def type_params(self):
        return self.definition.type_params

    def codegen(self, scope):
        self_scope = Scope(scope, method=self)
        self_scope.type_env = self.type_env
        self.definition.codegen(self_scope)

    def declare_external(self, scope, owner):
        if isinstance(self.definition, AbstractMethodDef): return
        origin = self.definition.defining_class.info.filepath
        if logical_module_path(origin) != logical_module_path(owner.info.filepath):
            self.definition.interface_codegen(scope)

    def frame_signature(self, scope):
        owner = self.definition.defining_class.cls
        methods = (method for behavior in owner.behaviors for method in behavior.methods)
        native = next(method for method in methods if method.definition is self.definition)
        if native is not self: return native.frame_signature(scope)
        if self._regions is not None: return self._regions
        body = owner.self_scope(scope)
        body.method = self
        body.type_env = self.type_env
        body.behavior = next(behavior for behavior in owner.behaviors if self in behavior.methods)
        self.add_self(body)
        outputs, slots = self.definition.callable_output_layout(body)
        layout = RegionResult.for_method(body.type_env, self.definition._return_type)
        outputs = tuple(dict.fromkeys((*outputs, *layout.names(body.type_env, "ret"))))
        roots = self.definition.root_types(body)
        names = [name for root, typ in roots.items() for name in body.type_env.region_layout(root, typ).names]
        facts = self.definition.annotated_points_to_facts(body, {*names, *outputs})
        self._regions = make_region_signature(self.definition, body, outputs, (*slots, *outputs), facts, layout)
        return self._regions

    def typeflow(self, scope):
        self.definition.enforce_capitalization()
        self.check_duplicate_type_params(scope)
        for bound in self.resolved_bounds(): self.type_env.validated_type(self.definition.info, bound.upper)
        self_scope = Scope(scope, method=self)
        self_scope.type_env = self.type_env
        body_scope = Scope(self_scope, method=self)
        body_scope.constructions = []
        self.add_self(body_scope)
        self.definition.setup_init(body_scope)
        self.definition.typeflow_params(scope, body_scope)
        body_scope.receive_handlers(self.definition.uses)
        self.enforce_override_rules(body_scope)
        self.definition.typeflow(body_scope)
        self.ensure_proper_init(body_scope)
        self.definition.check_lifetime_constraints(body_scope)
        self.definition.ensure_return_type(scope)
        scope.comp_unit.constructions[self.definition] = body_scope.constructions.copy()

    @cached_property
    def missing_init_fields(self):
        if self.definition.name != "init" or self.definition.defining_class.cls is self.cls: return []
        initialized = {field.declaration.name for field in self.definition.defining_class.cls.fields()}
        missing = [field for field in self.cls.fields() if field.declaration.name not in initialized]
        return [field for field in missing if field.declaration.name.startswith("@") and field.needs_storage() and not field.nullable()]

    def construction_calls(self, scope):
        cache = scope.comp_unit.constructions
        if self.definition in cache: return cache[self.definition]
        if not self.definition.may_construct:
            # The absence of Self construction is also a fact the inheriting module used.
            cache[self.definition] = []
            return []
        parent = self.definition.defining_class.cls
        behavior = next(b for b in parent.behaviors if any(m.definition is self.definition for m in b.methods))
        native = next(m for m in behavior.methods if m.definition is self.definition)
        body = parent.self_scope(scope)
        for field in parent.fields(): field.declaration.typeflow(body)
        body.behavior = behavior
        native.typeflow(body)
        return cache[self.definition]

    def ensure_proper_init(self, body_scope, site=None):
        if self.definition.name != "init": return
        if isinstance(self.definition, ClassMethodDef): return
        if isinstance(self.definition, AbstractMethodDef): return
        for field in self.cls.fields():
            if "@" not in field.declaration.name: continue
            if not field.needs_storage(): continue
            declared_type = field.type()
            name = field.declaration.name
            if name in body_scope.type_table and body_scope.subtype(body_scope.type_table[name], declared_type): continue
            if field.nullable(): continue
            if site: raise Exception(f"{site}: Cannot refer to 'self' before initializing {name}.")
            raise Exception(f"{self.definition.info}: field {field.declaration.name} not properly initialized for class {body_scope.cls.name}. You may need to override this constructor.")

    def enforce_override_rules(self, scope):
        overridden_methods = self.definition.overridden_methods()
        uses = self.definition.handler_types(self.type_env)
        for parent in overridden_methods:
            if parent.handler_types(self.type_env) == uses: continue
            raise Exception(f"{self.definition.info}: Overriding method {self.definition.name} must have the same uses clause.")
        parents = self.constraint_parents()
        for parent in parents:
            assumptions = TypeEnvironment(self.cls.type_env)
            self.add_type_parameters(assumptions)
            parent.assume_bounds(assumptions)
            required = self.resolved_bounds()
            if not required: continue
            self.check_bounds(parent, assumptions, required)
        if len(overridden_methods) == 0: return
        if self.return_type() and any(not meth.return_type() for meth in overridden_methods):
            raise Exception(f"{self.definition.info}: Overriding method {self.cls.name}.{self.definition.name} should not have a return type.")
        if not self.return_type() and any(meth.return_type() for meth in overridden_methods):
            raise Exception(f"{self.definition.info}: Overriding method {self.cls.name}.{self.definition.name} should have a return type.")
        if not self.return_type(): return
        for parent in parents:
            result = self.symbolic_return_type(parent)
            own_result = self.symbolic_return_type(self.definition)
            if scope.subtype(own_result, result): continue
            name = f"{self.cls.name}.{self.definition.name}"
            error = f"Overriding method {name}: return type {own_result} violates inherited return type {result}"
            raise Exception(f"{self.definition.info}: {error} for parameters {self.parent_param_types(parent)}.")

    def symbolic_return_type(self, definition):
        local = TypeEnvironment(definition.defining_class.type_env)
        owner = self.cls.type()
        if isinstance(owner, FatPtr): local.add_alias(FatPtr.basic("Self"), SelfType.of(owner))
        return self.type_env.simplify(local.simplify(definition._return_type))

    def mutually_confusable(self, other):
        if self.definition.name != other.definition.name or len(self.definition.params) != len(other.definition.params): return False
        zipped_args = zip(self.param_types(), other.param_types())
        for (a,b) in zipped_args:
            if not isinstance(a, FatPtr) or not isinstance(b, FatPtr): continue
            mock = ClassMock([a, b])
            if not mock.c3_linearization_possible(self.type_env): return False
        return True

    def confusable_set(self, others):
        confusable_set = {other for other in others if self.mutually_confusable(other)}
        confusable_set.add(self)
        return confusable_set

    def add_self(self, body_scope):
        self.definition.bind_self_type(body_scope)
        if isinstance(self.definition, ClassMethodDef): return
        self_typ = body_scope.simplify(FatPtr.basic("Self"))
        body_scope.type_table["self"] = self_typ

    def check_duplicate_type_params(self, scope):
        for t in self.type_params:
            if t.label not in {param.label for param in self.cls.type_parameters}: continue
            raise Exception(f"{self.definition.info}, {self.cls.info}: Method-scoped type parameter {t.label.data} cannot have the same name as class-scoped type parameter {scope.cls.name}.{t.label.data}")

    def add_type_parameters(self, type_env):
        for t in self.type_params:
            type_env.add_alias(FatPtr.basic(t.label.data), t)
        labels = [t.label for t in self.type_params]

        # We want to alias overridden type parameters as well
        overridden_methods = [m for m in self.definition.overridden_methods() if len(m.type_params) == len(self.type_params)]
        overridden_methods = [m for m in overridden_methods if all(l1 == l2 for (l1, l2) in zip(labels, [t.label for t in m.type_params]))]
        # A diamond may revisit an ancestor. Point every inherited binder
        # directly at this method's parameter so traversal order cannot form a cycle.
        bindings = (zip(parent.type_params, self.type_params) for parent in overridden_methods)
        for inherited, local in chain.from_iterable(bindings): type_env.add_alias(inherited, local)

    def symbol(self):
        return SymbolRefAttr(self.definition.qualified_name())

    def param_types(self):
        result = [self.type_env.simplify(t) for t in self.definition.param_types()]
        result = [self.type_env.validated_type(self.definition.info, t) for t in result]
        return result

    def broad_param_types(self):
        # simplify the param types in the context of
        # 1. first the class of the original overridden method
        # 2. second, the current method scope

        original_definition = next(reversed((self.definition, *self.overridden_methods())))

        method_temp_env = TypeEnvironment(self.type_env)
        method_temp_env.deconcretize()
        defining_class_env = TypeEnvironment(original_definition.defining_class.type_env)
        defining_class_env.deconcretize()
        
        broad = [defining_class_env.simplify(param._type) for param in original_definition.params]
        broad = [method_temp_env.simplify(t) for t in broad]
        return broad

    def constraints(self, annotations=None):
        constraints = self.definition.own_constraints(annotations)
        has_terms = constraints._set or constraints.alias_groups or constraints.no_alias or constraints.all_alias
        empty_trial = annotations is not None and not has_terms
        inherits = (self.definition.inherit_contract or empty_trial) and not constraints.no_alias
        if self.definition.name == "init":
            parents = self.constraint_parents() if inherits else ()
            inherited = (method.own_constraints().map(self.definition.parameter_mapping(method)) for method in parents)
        else:
            parents = list(chain.from_iterable(self.parent_contracts())) if inherits else ()
            inherited = (method.constraints().map(self.definition.parameter_mapping(method.definition)) for method in parents)
        constraints = constraints.union(*inherited)
        # Parent contracts already include defaults. Specialization can remove
        # their last relationship when a type parameter becomes a scalar.
        if not parents: constraints = self.definition.with_default_alias(constraints)
        for param in self.definition.params:
            if "@" not in param.name: continue
            param_type = param.type(self.type_env)
            if is_value_type(param_type): continue
            constraints.add(("self", "<", param.name))
        roots = {param.name:typ for param, typ in zip(self.definition.params, self.param_types())}
        roots.update(self.definition.handler_types(self.type_env))
        roots["ret"] = self.return_type() if self.definition.return_type() else None
        if not isinstance(self.definition, ClassMethodDef): roots["self"] = self.cls.type()
        return constraints.typed(self.type_env, roots)

    def check_bounds(self, parent, assumptions, required):
        if not isinstance(parent, AbstractMethodDef) and not self.type_params: return
        owner = parent.defining_class.cls.type().symbol()
        for path in self.cls.conditions().get(owner, [()]):
            facts = TypeEnvironment(assumptions)
            for bound in path: facts.assume_bound(bound.parameter, bound.upper)
            if all(facts.subtype(b.parameter, b.upper) for b in required): continue
            raise Exception(f"{self.definition.info}: Override {self.definition.name} cannot strengthen where bounds.")

    def parent_contracts(self):
        groups = []
        owner = self.definition.defining_class.cls
        name, arity = self.definition.name, self.definition.arity
        for typ in owner.direct_supertypes():
            if not isinstance(typ, FatPtr): continue
            parent = self.type_env.get_class(self.definition.info, typ)
            behaviors = (behavior for behavior in parent.behaviors if behavior.name == name and behavior.arity == arity)
            methods = chain.from_iterable(behavior.methods for behavior in behaviors)
            group = [replace(method, _type_env=self.type_env) for method in methods if self.intercepts(method.definition)]
            if group: groups.append(group)
        return groups

    def constraint_parents(self):
        return [method for method in self.parent_methods() if self.intercepts(method)]

    def intercepts(self, method):
        pairs = list(zip(self.param_types(), self.parent_param_types(method)))
        if not all(types_overlap(self.type_env, own, inherited) for own, inherited in pairs): return False
        # A strictly narrower inherited overload still handles its own inputs.
        inherited_wins = all(self.type_env.subtype(inherited, own) for own, inherited in pairs)
        strict = any(not self.type_env.subtype(own, inherited) for own, inherited in pairs)
        return not (inherited_wins and strict)

    def parent_methods(self):
        definition = self.definition
        methods = [method for method in self.cls.parents_methods() if method.name == definition.name and method.arity == definition.arity]
        return [method for method in methods if method.defining_class != definition.defining_class]

    def parent_param_types(self, method):
        type_env = TypeEnvironment(self.cls.type_env)
        for typ in method.type_params: type_env.add_alias(FatPtr.basic(typ.label.data), typ)
        return [type_env.simplify(method.defining_class.type_env.simplify(param._type)) for param in method.params]

    def return_type(self):
        result = self.type_env.simplify(self.definition.return_type())
        result = self.type_env.validated_type(self.definition.info, result)
        return result

    def return_types(self):
        declared = RegionResult.alternatives(self.definition._return_type)
        resolved = (self.definition.defining_class.type_env.simplify(typ) for typ in declared)
        resolved = (self.type_env.simplify(typ) for typ in resolved)
        return list(chain.from_iterable(RegionResult.alternatives(typ) for typ in resolved))

    def broad_return_type(self):
        original_definition = next(reversed((self.definition, *self.overridden_methods())))

        method_temp_env = TypeEnvironment(self.type_env)
        method_temp_env.deconcretize()
        defining_class_env = TypeEnvironment(original_definition.defining_class.type_env)
        defining_class_env.deconcretize()

        broad = defining_class_env.simplify(original_definition._return_type)
        broad = method_temp_env.simplify(broad)
        return broad

    def call_arguments(self, rec_typ, arg_types, scope, convert=True, partial=False):
        """Fix receiver parameters before inferring method parameters and accepting conversions."""
        owner = self.definition.defining_class.cls
        if owner is not self.cls and not self.cls.admits(scope.type_env, rec_typ, owner.type().symbol()): return None
        local = TypeEnvironment(self.definition.defining_class.type_env)
        local.add_alias(FatPtr.basic("Self"), rec_typ)
        params = [self.type_env.simplify(param.type(local)) for param in self.definition.params]
        formal = [self.cls.type()]
        concrete = [rec_typ]
        resolved = [scope.specialize(formal, concrete, param) for param in params]
        inferred = set()
        accepts = scope.convertible if convert else scope.subtype
        # Nested type arguments constrain method parameters before direct value arguments do.
        order = sorted(reversed(range(len(params))), key=lambda i: isinstance(resolved[i], TypeParameter))
        matched = [None] * len(params)
        for i in order:
            if partial and (i >= len(arg_types) or arg_types[i] is None): continue
            param = scope.specialize(formal, concrete, params[i])
            variables = set(get_nested_type_parameters(param)) & set(self.type_params) - inferred
            matched[i] = param
            if not variables and not accepts(arg_types[i], param): return None
            if not variables: continue
            ancestor = next((typ for typ in scope.ancestors(arg_types[i]) if scope.matches(typ, param)), None)
            if ancestor is None and convert and scope.convertible(arg_types[i], param): ancestor = param
            if ancestor is None: return None
            concrete.extend(scope.specialize([param], [ancestor], variable) for variable in variables)
            formal.extend(variables)
            inferred.update(variables)
            matched[i] = scope.specialize(formal, concrete, params[i])
        for arg, param in zip(arg_types, params):
            if partial and arg is None: continue
            if not accepts(arg, scope.specialize(formal, concrete, param)): return None
        if partial: return [scope.specialize(formal, concrete, param) for param in params]
        if not scope.type_env.bounds_hold(self.resolved_bounds(), formal, concrete): return None
        return matched

    def specialized_param_types(self, rec_typ, args, scope):
        matched = self.call_arguments(rec_typ, args, scope)
        if matched is None: return None
        formal = [*self.param_types(), self.cls.type()]
        concrete = [*matched, rec_typ]
        return [scope.specialize(formal, concrete, param) for param in self.param_types()]

    def specialized_return_type(self, rec_typ, arg_types, scope, target=None):
        ret_type = self.return_type() if target is None else target
        param_types = self.param_types()
        if target is None and is_named_fatptr(self.definition._return_type, "Self"): return rec_typ
        if target is None:
            local = TypeEnvironment(self.definition.defining_class.type_env)
            local.add_alias(FatPtr.basic("Self"), rec_typ)
            ret_type = self.type_env.simplify(local.simplify(self.definition._return_type))
        formal_types = [*param_types, self.cls.type()]
        arg_ancestors = self.call_arguments(rec_typ, arg_types, scope, convert=False)
        if arg_ancestors is None: return False
        concrete_types = [*arg_ancestors, rec_typ]
        result = scope.specialize(formal_types, concrete_types, ret_type)
        result = scope.type_env.validated_type(self.definition.info, result)
        return result

    def applicable_for(self, rec_typ, arg_types, scope):
        return self.call_arguments(rec_typ, arg_types, scope) is not None

    def may_apply(self, rec_typ, args, env):
        return self.dispatch_params(rec_typ, args, env) is not None

    def dispatch_params(self, receiver, args, env):
        params = [env.specialize([self.cls.type()], [receiver], param) for param in self.param_types()]
        for arg, param in zip(args, params):
            if not env.convertible(arg, param) and not types_overlap(env, arg, param): return None
        return params

    def overridden_methods(self):
        if self._overridden_methods: return self._overridden_methods
        candidates = (definition for definition in self.cls.parents_methods() if definition.name == self.definition.name)
        candidates = (definition for definition in candidates if definition.arity == self.definition.arity)
        if self.definition.arity == 0:
            if isinstance(self.definition, AbstractMethodDef): candidates = (candidate for candidate in candidates if isinstance(candidate, AbstractMethodDef))
            self._overridden_methods = [*candidates]
            return self._overridden_methods
        param_types = self.param_types()
        matched = []
        for candidate in candidates:
            if candidate.defining_class == self.definition.defining_class: continue
            type_env = TypeEnvironment(self.cls.type_env)
            for t in candidate.type_params: type_env.add_alias(FatPtr.basic(t.label.data), t)
            candidate_param_types = [type_env.simplify(candidate.defining_class.type_env.simplify(param._type)) for param in candidate.params]
            if not all(self.type_env.matches(a, b) and self.type_env.matches(b, a) for (a, b) in zip(param_types, candidate_param_types)): continue
            matched.append(candidate)
        candidates = matched
        if isinstance(self.definition, AbstractMethodDef):
            candidates = (candidate for candidate in candidates if isinstance(candidate, AbstractMethodDef))
        self._overridden_methods = [*candidates]
        return self._overridden_methods

    def is_override_of(self, other):
        if self is other: return False
        if self.definition is other.definition: return False
        if self.definition.name != other.definition.name: return False
        if self.definition.arity != other.definition.arity: return False
        if not isinstance(other.definition, AbstractMethodDef):
            if self.conditional(): return False
            if other.conditional() and self.definition.defining_class is not self.cls.definition: return False
        result = other.definition in self.overridden_methods()
        return result

    def conditional(self):
        if self.definition.bounds and not self.type_params: return True
        return self.definition.defining_class.cls.type().symbol() in self.cls.conditions()

    def is_superfluous(self, others):
        if self.conditional() or any(method.conditional() for method in others): return False
        param_types = self.param_types()
        for i, t in enumerate(param_types):
            types = t.types.data if isinstance(t, Union) else [t]
            others_x = (other.param_types()[i] for other in others)
            others_types = (x.types.data if isinstance(x, Union) else [x] for x in others_x)
            others = [x for x, y in zip(others, others_types) if all(z in types for z in y)]
        if len(others) == 0: return False
        for i, t in enumerate(param_types):
            types = t.types.data if isinstance(t, Union) else [t]
            others_x = (other.param_types()[i] for other in others)
            others_types = [*chain.from_iterable(x.types.data if isinstance(x, Union) else [x] for x in others_x)]
            if all(tt in others_types for tt in types): continue
            return False
        #debug_print(f"{self} is superfluous")
        return True

    def __hash__(self):
        return hash((self.definition.qualified_name(), self.offset))

    def __repr__(self):
        return self.definition.parent_repr() + f"{self.offset})"

@dataclass
class Behavior(Statement):
    name: str
    offset: int
    methods: List[Method]
    arity: int
    automaton: Automaton
    cls: 'Class'
    superfluous_methods: List[Method]
    behavior_variants: Variants | None = field(default=None, init=False, repr=False, compare=False)
    _conformant: bool = field(default=False, init=False, repr=False, compare=False)
    _checking_conformance: bool = field(default=False, init=False, repr=False, compare=False)
    _contracts: dict = field(default_factory=dict, init=False, repr=False, compare=False)

    def set_variants(self, variants):
        self.behavior_variants = variants
        self._conformant = False
        self._contracts.clear()

    def ensure_conformant(self):
        if self._conformant or not self.behavior_variants or self._checking_conformance: return
        self._checking_conformance = True
        try:
            self.check_conformance()
        finally:
            self._checking_conformance = False

    def check_conformance(self):
        missing = self.behavior_variants.first_missing()
        name = f"{self.cls.name}.{self.name}/{self.arity}"
        if missing: raise Exception(f"{self.info}: Behavior {name} is missing from variant {missing.name}.")
        for behavior in self.behavior_variants.present():
            if behavior is not self: behavior.ensure_conformant()
        self.align_variant_methods()
        expected = self.interface_contract()
        mismatch = self.behavior_variants.first_path(lambda behavior: behavior is None or behavior.interface_contract() != expected)
        if mismatch: raise Exception(f"{self.info}: Behavior {name} has an incompatible contract in variant {mismatch.name}.")
        self._conformant = True

    def align_variant_methods(self):
        variant_maps = self.behavior_variants.map(lambda behavior: {method.match_key():method for method in behavior.methods})
        expected_keys = set(variant_maps.canonical)
        mismatch = variant_maps.mismatch(lambda methods: frozenset(methods))
        name = f"{self.cls.name}.{self.name}/{self.arity}"
        if mismatch: raise Exception(f"{self.info}: Behavior {name} has different overloads in variant {mismatch.name}.")
        method_variants = variant_maps.align(lambda methods: methods)
        own_methods = {method.match_key():method for method in self.methods}
        for key, method in own_methods.items():
            method.set_variants(method_variants[key])
            method.ensure_conformant()

    def interface_contract(self):
        self.cls.vtable()
        return self.offset, tuple(self.broad_param_types()), self.broad_return_type(), constraints_contract(self.constraints())

    def abstract_temp_env(self):
        temp_env = TypeEnvironment(self.cls.type_env)
        temp_env.deconcretize()
        for m in self.methods:
            for k,v in m.definition.defining_class.type_env.aliases.items():
                if not isinstance(v, TypeParameter): continue
                temp_env.add_alias(k, v)
            for k,v in m.type_env.aliases.items():
                if not isinstance(v, TypeParameter): continue
                temp_env.add_alias(k, v)
        return temp_env

    def bind_types(self, scope, explicit=(), expected=None):
        if not explicit and expected is None: return self
        if not any(method.type_params for method in self.methods): return self if not explicit else None
        self.ensure_conformant()
        methods = [method.bind_types(scope, explicit, expected) for method in self.methods]
        if any(method is None for method in methods): return None
        if all(method is original for method, original in zip(methods, self.methods)): return self
        return replace(self, methods=methods)

    def broad_param_types(self):
        self.ensure_conformant()
        param_type_sets = [method.broad_param_types() for method in self.methods]
        temp_env = self.abstract_temp_env()
        result = [temp_env.simplify(Union.from_list([params[k] for params in param_type_sets])) for k in range(self.arity)]
        return result

    def broad_return_type(self):
        self.ensure_conformant()
        if not self.methods[0].definition.return_type(): return None
        temp_env = self.abstract_temp_env()
        result = temp_env.simplify(Union.from_list([method.broad_return_type() for method in self.methods]))
        return result

    def cast_result(self, scope, value, broad, actual, receiver, args, region=None):
        if not self.boxed_union_result(scope, broad, actual, receiver, args):
            return scope.cast(value, broad, actual, region)
        # The return can be an inline boxed union (T) or a directly tagged member.
        operands = [value, scope.get_parameterization(actual)]
        return BoundUnionOp.create(operands=operands, attributes={"typ":actual.base_typ()}, result_types=[actual])

    def boxed_union_result(self, scope, broad, actual, receiver, args):
        if not isinstance(broad, Union) or not isinstance(actual, Union) or type_size(actual) > 128: return False
        params = (member for member in broad.types if isinstance(member, TypeParameter))
        instances = (self.result_type(scope, receiver, args, m, p, True) for p in params for m in self.methods)
        return any(isinstance(t, Union) for t in instances)

    def result_layout(self, scope, receiver, args=None, allow_unknown=False):
        if self.returns_self(): return RegionResult.for_type(scope.type_env, receiver).rooted()
        sources = [(method, typ) for method in self.methods for typ in method.return_types()]
        native = self.abstract_temp_env()
        layout = RegionResult.of(native, [typ for _method, typ in sources])
        if len(self.methods) == 1 and layout.shape is not None:
            shape = RegionResult.for_type(native, self.methods[0].return_type()).shape
            layout = RegionResult(layout.types, shape)
        resolve = lambda method, typ: self.result_type(scope, receiver, args, method, typ, allow_unknown)
        actual = [resolve(method, typ) for method, typ in sources]
        layout = layout.reify(scope.type_env, actual)
        return layout.rooted() if native.region_layout("ret", self.broad_return_type()).names else layout

    def returns_self(self):
        return all(is_named_fatptr(method.definition._return_type, "Self") for method in self.methods)

    def result_type(self, scope, receiver, args, method, typ, allow_unknown):
        result = scope.specialize([self.cls.type()], [receiver], typ)
        if args is None: return result
        combinations = list(self.argument_cases(receiver, args, scope))
        applicable = [combo for combo in combinations if method.applicable_for(receiver, combo, scope)]
        converted = [method.call_arguments(receiver, combo, scope) for combo in applicable]
        types = [method.specialized_return_type(receiver, args, scope, typ) for args in converted]
        if types: return scope.simplify(Union.from_list(types))
        possible = lambda combo: all(types_overlap(scope.type_env, a, b) for a, b in zip(combo, method.param_types()))
        unreachable = not any(possible(combo) for combo in combinations)
        if unreachable: return None
        if not set(get_nested_type_parameters(result)).intersection(method.type_params): return result
        if allow_unknown: return result
        raise NotImplementedError(f"{self.info}: Cannot determine the output type of potentially selected generic overload {method}.")

    def handler_types(self):
        uses = self.methods[0].definition.handler_types(self.methods[0].type_env)
        for method in self.methods[1:]:
            if method.definition.handler_types(method.type_env) == uses: continue
            raise Exception(f"{self.info}: Methods sharing {self.name}/{self.arity} must have the same uses clause.")
        return uses

    def specialized_return_type(self, rec_typ, arg_types, scope):
        self.ensure_conformant()
        temp_env = self.abstract_temp_env()
        arg_types = self.argument_types(rec_typ, arg_types, scope)
        if arg_types is None: return None
        arg_type_sets = [arg_t.types.data if isinstance(arg_t, Union) else [arg_t] for arg_t in arg_types]
        all_arg_combinations = product(*arg_type_sets) if len(arg_type_sets) > 0 else [()]
        all_return_types = []

        # Resolve each union-typed argument path independently, then merge.
        for combo in all_arg_combinations:
            methods = self.result_methods(rec_typ, combo, scope)
            returns = [self.call_result(method, rec_typ, combo, scope) for method in methods]
            all_return_types.extend(result for result in returns if result)

        if len(all_return_types) == 0: return None
        result = temp_env.simplify(Union.from_list(all_return_types))
        #print(f"specialized return type of {self.cls.name}.{self.name} with rec_typ {rec_typ} and arg types {arg_types} is {result}")
        return result

    def call_result(self, method, receiver, args, scope):
        result = method.specialized_return_type(receiver, args, scope)
        if result is not False or method.type_params: return result
        return self.result_type(scope, receiver, args, method, method.return_type(), False)

    def result_methods(self, receiver, args, scope):
        methods = [method for method in self.methods if method.definition.return_type()]
        # Inferred method parameters are not runtime dispatch guards.
        if len(methods) < 2: return methods
        if any(m.type_env.simplify(t) == t for m in methods for t in m.type_params): return methods
        params = {method:[scope.specialize([self.cls.type()], [receiver], typ) for typ in method.param_types()] for method in methods}
        return self.unshadowed(params, args, scope)

    @staticmethod
    def unshadowed(params, args, scope):
        certain = [types for types in params.values() if all(scope.subtype(arg, typ) for arg, typ in zip(args, types))]

        def narrower(left, right):
            subset = all(scope.subtype(a, b) for a, b in zip(left, right))
            return subset and any(not scope.subtype(b, a) for a, b in zip(left, right))

        return [method for method in params if not any(narrower(other, params[method]) for other in certain)]

    def check_constructor(self, info, receiver, args, scope):
        missing = {method:method.missing_init_fields for method in self.methods}
        if not any(missing.values()): return
        params = {m:[scope.specialize([self.cls.type()], [receiver], t) for t in m.param_types()] for m in self.methods}
        params = {m:m.specialized_param_types(receiver, args, scope) or types for m, types in params.items()}
        params = {m:types for m, types in params.items() if all(types_overlap(scope.type_env, a, t) for a, t in zip(args, types))}
        methods = self.unshadowed(params, args, scope)
        if not methods: raise Exception(f"{info}: Could not resolve initializer for {receiver} with {args}.")
        for method in methods:
            if not missing[method]: continue
            field = missing[method][0].declaration.name
            name = method.definition.defining_class.name
            raise Exception(f"{info}: field {field} not properly initialized for class {self.cls.name} by inherited {name}.init.")

    def argument_cases(self, receiver, args, scope, expanded=frozenset()):
        choices = [typ.types.data if isinstance(typ, Union) else (typ,) for typ in args]
        for combo in product(*choices): yield from self.bound_cases(receiver, combo, scope, expanded)

    def bound_cases(self, receiver, args, scope, expanded):
        bounds = [scope.type_env.bound(t) if isinstance(t, TypeParameter) and t not in expanded else t for t in args]
        split = {t for t, bound in zip(args, bounds) if t != bound and isinstance(bound, Union)}
        # Keep symbolic arguments when a single overload accepts them, preserving generic result types.
        if not split or any(method.applicable_for(receiver, args, scope) for method in self.methods):
            yield args
            return
        branches = [bound.types.data if t in split else (t,) for t, bound in zip(args, bounds)]
        for branch in product(*branches): yield from self.argument_cases(receiver, branch, scope, expanded | split)

    def argument_types(self, receiver, args, scope):
        if not args: return []
        converted = [self.convert_arguments(receiver, combo, scope) for combo in self.argument_cases(receiver, args, scope)]
        converted = [types for types in converted if types is not None]
        if not converted: return None
        return [scope.simplify(Union.from_list(column)) for column in zip(*converted)]

    def convert_arguments(self, receiver, args, scope):
        parameters = [method.specialized_param_types(receiver, args, scope) for method in self.methods]
        parameters = [params for params in parameters if params is not None]
        candidates = [[arg if scope.subtype(arg, param) else param for arg, param in zip(args, params)] for params in parameters]
        candidates = list(dict.fromkeys(tuple(candidate) for candidate in candidates))
        if not candidates: return None
        narrower = lambda a, b: a != b and all(scope.convertible(x, y) for x, y in zip(a, b))
        best = [candidate for candidate in candidates if not any(narrower(other, candidate) for other in candidates)]
        if len(best) != 1: raise Exception(f"{self.info}: Ambiguous argument conversion for {self.name}: {args}.")
        return list(best[0])

    def constraints(self):
        self.ensure_conformant()
        if self._checking_conformance: return self.constraints_inner()
        env = self.cls.type_env
        bindings = tuple(method.type_env.cache_key for method in self.methods)
        key = (env.comp_unit, env.cache_key, bindings)
        if key not in self._contracts: self._contracts[key] = self.constraints_inner()
        return self._contracts[key].copy()

    def constraints_inner(self):
        constraints = Constraints()
        for method in self.methods: self.add_method_constraints(constraints, method)
        return constraints

    def possible_overloads(self, scope, receiver, args, roots):
        for method in self.methods:
            params = method.dispatch_params(receiver, args, scope.type_env)
            if params is None: continue
            add_dispatch_region_facts(scope, roots, args, params)
            yield method

    def call_constraints(self, scope, receiver, args, roots):
        constraints = self.constraints()
        methods = self.methods
        if len(methods) > 1:
            methods = list(self.possible_overloads(scope, receiver, args, roots))
        if methods == self.methods and not constraints.guards: return constraints
        constraints = Constraints()
        for method in methods:
            matched = method.call_arguments(receiver, args, scope)
            formal = [method.cls.type(), *(method.param_types() if matched is not None else ())]
            actual = [receiver, *(matched or ())]
            resolve = lambda typ: scope.specialize(formal, actual, typ)
            self.add_method_constraints(constraints, method, resolve)
        return constraints

    def add_method_constraints(self, constraints, method, resolve=None):
        mapping = {param.name:str(i) for i,param in enumerate(method.definition.params)} | {"ret":"ret", "self":"self"}
        mapping.update({param.name:param.name for param in method.definition.uses})
        if method.definition.uses: mapping["cont"] = "cont"
        method_constraints = method.constraints()
        if self.name == "init": method_constraints = method_constraints.union(self.cls.all_constraints())
        constraints.all_alias = constraints.all_alias or method_constraints.all_alias
        for group in method_constraints.alias_groups:
            mapped_group = tuple(self.map_constraint_name(root, mapping)[0] for root in group)
            if mapped_group not in constraints.alias_groups: constraints.alias_groups = (*constraints.alias_groups, mapped_group)
        root_types = {param.name:typ for param, typ in zip(method.definition.params, method.param_types())}
        root_types.update(method.definition.handler_types(method.type_env))
        if method.definition.uses: root_types["cont"] = Coro()
        return_type = method.return_type() if method.definition.return_type() else None
        root_types["ret"] = return_type
        if not isinstance(method.definition, ClassMethodDef): root_types["self"] = method.cls.type()
        method_constraints = expand_alias_groups_for_types(method.type_env, method_constraints, root_types)
        handlers = method.definition.handler_types(method.type_env)
        for root, typ in root_types.items():
            if not typ or is_value_type(method.type_env.simplify(typ)): continue
            method_constraints = method_constraints.union(method.type_env.constraints_of(typ).map({"self":root}))
            method_constraints.add((root, "==", root))
            if root in handlers and method.type_env.can_capture((typ,)): method_constraints.add(("cont", "<", root))
        if resolve: method_constraints = method_constraints.specialize(resolve)
        constraint_names = {name for lhs, _op, rhs in method_constraints._set for name in (lhs, rhs)}
        if not method_constraints.guards:
            method_constraints = PointsToGraph(method_constraints, constraint_names).as_constraints()
        mapped = lambda name: self.map_constraint_name(name, mapping)[0]
        names = ((mapped(name), mapped(root)) for name, root in method_constraints.projections.items())
        constraints.projections.update(names)
        for lhs, op, rhs in method_constraints._set:
            self.add_behavior_constraint(constraints, mapping, lhs, op, rhs, method_constraints.guards.get((lhs, op, rhs), Condition()))

    def add_behavior_constraint(self, constraints, mapping, lhs, op, rhs, condition=Condition()):
        new_lhs, lhs_additional = self.map_constraint_name(lhs, mapping)
        new_rhs, rhs_additional = self.map_constraint_name(rhs, mapping)
        constraints.add((new_lhs, op, new_rhs), condition)
        if lhs_additional: constraints.add((lhs, "==", new_lhs))
        if rhs_additional: constraints.add((rhs, "==", new_rhs))

    def map_constraint_name(self, name, mapping):
        parts = name.replace("self.","@").split(".")
        additional = parts[0].startswith("@")
        parts[0] = mapping.get(parts[0], parts[0])
        return normalize_constraint_name(".".join(parts)), additional

    def __repr__(self):
        return f"Behavior({self.name}, {self.broad_param_types()}, {self.offset})"

    def symbol(self):
        return SymbolRefAttr(self.qualified_name())

    def qualified_name(self):
        names = "__".join(meth.definition.mangled_name for meth in self.methods)
        return class_member_symbol_name(self.cls.module_id, self.cls.name, "B", names)
        
    def codegen(self, scope, view=None):
        name = view.qualified_name() if view else self.qualified_name()
        if name in scope.comp_unit.codegenned: return

        behavior_scope = Scope(scope, behavior=self)
        for method in self.methods:
            if method.definition.defining_class.cls == self.cls: method.codegen(behavior_scope)
            else: method.declare_external(behavior_scope, self.cls)

        scope.merge_ops(behavior_scope)
        if view:
            for adapter in view.adapters.values(): adapter.codegen(scope)

        if self.arity == 0 and not isinstance(self, ClassBehavior) and len(self.methods) == 1:
            scope.comp_unit.codegenned.add(name)
            return
        emit_dispatch(self, scope, view, name)

    def current_method_offset(self, method):
        for i, entry in enumerate(self.cls.vtable()):
            if entry is method: return i
        raise Exception(f"{self.info}: Could not find method {method.definition.name} in vtable for class {self.cls.name}.")

    def stored_getter(self):
        return len(self.methods) == 1 and isinstance(self.methods[0].definition, Getter)

    def derived_results(self, scope, receiver, layout):
        if not self.methods or self.name == "init": return {}
        if self.cls.type_parameters: return {}
        def bindings(method):
            definition = method.definition
            if not definition._constraints._set: return {}
            inputs = {p.name:t for p, t in zip(definition.params, method.param_types())}
            inputs["self"] = receiver
            owner = definition.defining_class.cls.type()
            sources = result_sources(scope, layout, inputs, definition._constraints, owner=owner)
            params = {p.name:str(i) for i, p in enumerate(definition.params)}
            return {p:normalize_constraint_name(rename_root(s, params)) for p, s in sources.items()}
        first, *others = map(bindings, self.methods)
        return {p:s for p, s in first.items() if all(other.get(p) == s for other in others)}

    def check_names(self, scope):
        for left, right in combinations(self.methods, 2):
            names = zip(left.definition.params, right.definition.params)
            index = next((i for i, (a, b) in enumerate(names) if a.name != b.name), None)
            if index is None: continue
            pairs = zip(left.param_types(), right.param_types())
            disjoint = self.name == "init" and any(not types_overlap(scope.type_env, a, b) for a, b in pairs)
            if disjoint: continue
            names = {left.definition.params[index].name, right.definition.params[index].name}
            detail = f"For overloads of method {self.name} with arity {self.arity}, parameter {index} has multiple names ({names})."
            raise Exception(f"{self.info}: {detail}")

    def typeflow(self, scope):
        if any(len(method.definition.params) != self.arity for method in self.methods):
            raise Exception(f"{self.info}: not all overloads of {self.name} have the same arity")
        if any(method.definition.return_type() == None for method in self.methods) and not all(method.definition.return_type() == None for method in self.methods):
            raise Exception(f"{self.info}: not all overloads of {self.name} have the same number of return values")
        self.check_names(scope)

        behavior_scope = Scope(scope, behavior=self)
        for method in self.methods:
            if method.definition.defining_class.cls != self.cls: continue
            method.typeflow(behavior_scope)

        #debug_print(f"Constructing Automaton for behavior {self.name}")
        automaton_scope = Scope(scope)
        signatures = {tuple(method.param_types()):method for method in self.methods}
        self.automaton = Automaton.build(set(signatures.values()), automaton_scope)

        #for block in chain.from_iterable(state.blocks() for state in self.automaton._states.values()):
        #    debug_print(block)
        #debug_print(f"Lookup Automaton created with {len(self.automaton._states.items())} states")

    def applicable(self, rec_typ, scope, name, arg_types):
        if name != self.name or len(arg_types) != self.arity: return False
        self.ensure_conformant()

        for combo in self.argument_cases(rec_typ, arg_types, scope):
            if any(method.applicable_for(rec_typ, combo, scope) for method in self.methods): continue
            return False

        return True

    def remove_superfluous_methods(self):
        methods = [*self.methods]
        order = {method:i for i, method in enumerate(methods)}
        for method in methods:
            others = [*self.methods]
            others.remove(method)
            if any(other.is_override_of(method) and (not method.is_override_of(other) or order[other] < order[method]) for other in others):
                self.methods.remove(method)
        methods = [*self.methods]
        for method in methods:
            others = [*self.methods]
            others.remove(method)
            if method.is_superfluous(others):
                self.superfluous_methods.append(method.definition)
                self.methods.remove(method)

    def fat_ptr(self, entry):
        return entry.insert_arg(FatPtr.basic("").base_typ(), 0)

    def vptr(self, fat_ptr):
        dense_ary = DenseArrayBase.create_dense_int_or_index(IntegerType(64), [0])
        return llvm.ExtractValueOp(dense_ary, fat_ptr, llvm.LLVMPointerType.opaque())

    def get_offset(self, fat_ptr):
        return llvm.ConstantOp(IntegerAttr.from_int_and_width(vtable_buffer_size(), 32), IntegerType(32))

    def arg_type_list(self, fat_ptr, args_types):
        return [FatPtr.basic("").base_typ(), *args_types]

    def arg_list(self, fat_ptr, args):
        return [fat_ptr, *args]

@dataclass
class ClassBehavior(Behavior):

    def fat_ptr(self, entry):
        return None

    def vptr(self, fat_ptr):
        return AddrOfOp.from_string(self.cls.symbol_name())

    def get_offset(self, fat_ptr):
        return llvm.ConstantOp(IntegerAttr.from_int_and_width(vtable_buffer_size(), 32), IntegerType(32))

    def arg_type_list(self, fat_ptr, args_types):
        return args_types

    def arg_list(self, fat_ptr, args):
        return args

    def __repr__(self):
        return f"ClassBehavior({self.name}, {self.broad_param_types()}, {self.offset})"

def rename_root(path, names):
    root, dot, suffix = path.partition(".")
    return names.get(root, root) + dot + suffix


@dataclass
class BehaviorView:
    behavior: Behavior
    declared: Behavior
    target: TypeAttribute
    owner: "Class"
    offset: int = 0
    adapters: dict = field(default_factory=dict)
    prepared: bool = False

    def prepare(self, scope):
        if self.prepared: return
        self.prepared = True
        target = self.target
        returns_self = self.declared.returns_self()
        if isinstance(self.declared, ClassBehavior) and returns_self: target = self.owner.type()
        parameters = self.declared.broad_param_types()
        abi = tuple(typ.base_typ() for typ in parameters)
        domain = [scope.specialize([self.declared.cls.type()], [target], typ) for typ in parameters]
        returns = self.declared.broad_return_type() is not None
        for method in self.behavior.methods:
            if isinstance(method.definition, AbstractMethodDef): continue
            if self.behavior.name == "init" and method.definition.native_signature().inputs.data[3:] == abi: continue
            if not all(types_overlap(method.type_env, own, declared) for own, declared in zip(method.param_types(), domain)): continue
            result = target if returns_self else None
            if returns and not returns_self: result = self.declared.specialized_return_type(target, method.param_types(), scope)
            layout = RegionResult.of(scope.type_env, ())
            if returns: layout = self.declared.result_layout(scope, target, method.param_types(), allow_unknown=True)
            inputs = {"self":self.target} if not isinstance(method.definition, ClassMethodDef) else {}
            inputs.update({f"arg${i}":typ for i, typ in enumerate(method.param_types())})
            adapter = RegionAdapter(self, method, result, inputs, layout, method.frame_signature(scope))
            sources = self.declared.derived_results(scope, target, layout)
            if sources and not self.declared.stored_getter(): self.adapt_result(scope, method.definition, adapter, sources)
            computed = self.declared.stored_getter() and not isinstance(method.definition, Getter)
            if computed and layout.shape is not None and layout.shape.parts: adapter.getter = self.declared.name
            if adapter.needed(): self.adapters[method] = adapter

    def adapt_result(self, scope, native, adapter, sources):
        names = {str(i):p.name for i, p in enumerate(native.params)}
        mapped = {path:rename_root(source, names) for path, source in sources.items()}
        own = result_sources(scope, adapter.signature.layout, adapter.signature.roots, native._constraints)
        # The defining module chooses whether its body reads a result frame.
        external = native.defining_class.cls.module_id != self.owner.module_id
        if external or mapped != own or adapter.adapts_regions(): adapter.derived = mapped

    def qualified_name(self):
        return self.behavior.qualified_name() + "_as_" + type_name(self.target)

    def symbol(self):
        return SymbolRefAttr(self.qualified_name()) if self.adapters else self.behavior.symbol()

    def codegen(self, scope):
        self.behavior.codegen(scope, self if self.adapters else None)




@dataclass
class VirtualRegion:
    name: str
    cls: "Class"
    offset: int = 0

    def symbol(self):
        return SymbolRefAttr(self.getter_name())

    def getter_name(self):
        return class_member_symbol_name(self.cls.module_id, self.cls.name, "region", self.name)

    def binding_path(self):
        return self.cls.virtual_region_binding(self.name)

    def codegen(self, scope):
        getter_name = self.getter_name()
        if getter_name in scope.comp_unit.codegenned: return
        binding = self.binding_path()
        if not binding:
            self_type = self.cls.type_env.simplify(self.cls.type())
            body_block = Block([])
            self_arg = body_block.insert_arg(self_type.base_typ(), 0)
            get = GetHiddenRegionOp.make(self_arg, self.cls.layout_type_attrs(), self.cls.hidden_region_offset(self.name))
            body_block.add_ops([get, func.Return(get.results[0])])
            func_op = func.FuncOp(getter_name, ([self_type.base_typ()], [llvm.LLVMPointerType.opaque()]), region=Region([body_block]))
            scope.comp_unit.toplevel_ops.append(func_op)
            scope.region.last_block.add_op(func_op)
            scope.comp_unit.codegenned.add(getter_name)
            return

        body_scope = Scope(scope, cls=self.cls)
        body_scope.type_env = self.cls.type_env
        body_scope.symbol_table = {}
        body_scope.type_table = {}

        self_type = body_scope.simplify(self.cls.type())
        self_arg = body_scope.region.block.insert_arg(self_type.base_typ(), 0)
        wrap = WrapOp.make(self_arg, self_type)
        cast = body_scope.cast(wrap.results[0], self_type, self_type)
        body_scope.region.block.add_ops([wrap, cast])
        body_scope.symbol_table["self"] = cast.results[0]
        body_scope.type_table["self"] = self_type

        region = body_scope.region_from_source(binding)
        if not region:
            raise Exception(f"{self.cls.info}: Cannot generate region getter for {self.cls.name}.{self.name} bound to {binding}.")
        body_scope.region.block.add_op(func.Return(region))

        func_op = func.FuncOp(getter_name, ([self_type.base_typ()], [llvm.LLVMPointerType.opaque()]), region=body_scope.region)
        scope.comp_unit.toplevel_ops.append(func_op)
        scope.region.last_block.add_op(func_op)
        scope.comp_unit.codegenned.add(getter_name)

@dataclass
class Vtable:
    entries: List["Field | FieldView | VirtualRegion | Behavior | BehaviorView | Method | SelfEntry | None"]
    starts: dict[TypeAttribute, int]

    @cached_property
    def fields(self):
        fields = {entry.offset:entry for entry in self.entries if isinstance(entry, Field)}
        return [field for _, field in sorted(fields.items())]

    def start_of(self, typ):
        return self.starts[typ]

    def assign_offsets(self):
        for i, elem in reversed(list(enumerate(self.entries))):
            if isinstance(elem, (VirtualRegion, Behavior, BehaviorView, Method)): elem.offset = i

    @classmethod
    def for_class(cls, owner):
        flat_cache = {}
        flat = cls.flat(owner, flat_cache)
        exact_cache = {}
        vtable = cls.for_target(owner, owner.type(), flat, exact_cache)
        vtable.assign_offsets()
        return vtable

    @classmethod
    def field_declarations(cls, owner):
        field_declarations = owner.all_field_declarations()
        data_fields = [field for field in field_declarations if not isinstance(field, TypeFieldDecl)]
        type_fields = [field for field in field_declarations if isinstance(field, TypeFieldDecl)]
        fixed_type_fields = [field for field in type_fields if not field.is_generic(owner._type_env)]
        unfixed_type_fields = [field for field in type_fields if field.is_generic(owner._type_env)]
        return [*unfixed_type_fields, *data_fields, *fixed_type_fields]

    @classmethod
    def field_replacement(cls, owner, fields, elem):
        original = elem.field if isinstance(elem, FieldView) else elem
        for field in fields:
            same_name = original.declaration.scoped_name(owner._type_env) == field.declaration.scoped_name(owner._type_env)
            if same_name: return field.view(elem.typ if isinstance(elem, FieldView) else elem.type())
        return elem

    @classmethod
    def behavior_replacement(cls, behaviors, elem):
        for behavior in behaviors:
            if elem.name == behavior.name and elem.arity == behavior.arity: return behavior
        return elem

    @classmethod
    def virtual_region_replacement(cls, regions, elem):
        for region in regions:
            if region.name == elem.name: return region
        return elem

    @classmethod
    def method_replacement(cls, methods, superfluous_methods, elem):
        for method in methods:
            if method.is_override_of(elem): return method
        if elem.definition in superfluous_methods: return methods[0]
        return elem

    @classmethod
    def replacement(cls, owner, fields, methods, superfluous_methods, elem):
        if isinstance(elem, SelfEntry): return type(elem)(owner)
        if isinstance(elem, (Field, FieldView)): return cls.field_replacement(owner, fields, elem)
        if isinstance(elem, VirtualRegion): return cls.virtual_region_replacement(owner.virtual_region_entries(), elem)
        if isinstance(elem, Behavior): return cls.behavior_replacement(owner._behaviors, elem)
        if isinstance(elem, Method): return cls.method_replacement(methods, superfluous_methods, elem)
        return elem

    @classmethod
    def starts_for_flat(cls, owner, cache):
        classes = [owner, *owner.my_ordering()]
        sizes = [owner.marginal_vtable_size(), *[len(cache[sup].entries) for sup in owner.my_ordering()]]
        starts = {owner.type():0}
        fat_ancestors = [owner.type_env.simplify(anc) for anc in owner.ancestors() if isinstance(anc, FatPtr)]
        for anc in fat_ancestors:
            anc = owner.type_env.simplify(anc)
            anc_class = owner.type_env.get_class(None, anc)
            idx = classes.index(anc_class)
            starts[anc] = sum(sizes[:idx])
        return starts

    @classmethod
    def merge_starts(cls, starts, cursor, sub):
        additions = {anc: cursor + rel for anc, rel in sub.starts.items() if anc not in starts}
        starts.update(additions)

    @classmethod
    def flat(cls, owner, cache):
        if owner in cache:
            return cache[owner]

        owner.compute_aliases()
        for sup in owner.my_ordering():
            cls.flat(sup, cache)

        field_declarations = cls.field_declarations(owner)
        fields = [owner.field(i, declaration) for i, declaration in enumerate(field_declarations)]
        regions = owner.virtual_region_entries()

        if not isinstance(owner._behaviors, list):
            owner.initialize_behaviors()
        methods = [*chain.from_iterable(behavior.methods for behavior in owner._behaviors)]
        superfluous_methods = [*chain.from_iterable(behavior.superfluous_methods for behavior in owner._behaviors)]
        local = [*fields, *regions, *owner._behaviors, *methods, SelfAllocation(owner), SelfDescriptor(owner)]
        inherited = chain.from_iterable(cache[sup].entries for sup in owner.my_ordering())

        # Only the leading slots belong to this class. A parent entry without
        # a replacement still carries its offset in the parent's own table.
        entries = [cls.replacement(owner, fields, methods, superfluous_methods, elem) for elem in chain(local, inherited)]
        for i, elem in enumerate(local):
            if isinstance(elem, (VirtualRegion, Behavior, Method)): elem.offset = i

        result = cls(entries, cls.starts_for_flat(owner, cache))
        cache[owner] = result
        return result

    @classmethod
    def for_target(cls, owner, target_type, flat, cache):
        target_type = owner.type_env.simplify(target_type)
        if target_type in cache:
            return cache[target_type]

        target_class = owner.type_env.get_class(None, target_type)
        start = flat.start_of(target_type)
        head_len = target_class.marginal_vtable_size()
        entries = [*flat.entries[start:start + head_len]]
        declarations = iter(target_class.behaviors)
        for i, entry in enumerate(entries):
            if isinstance(entry, Behavior): entries[i] = BehaviorView(entry, next(declarations), target_type, owner)
            # Inherited Self factories still use the wrapper's replacement init.
            if owner.excludes_initializer(entry): entries[i] = None
        starts = {target_type: 0}
        cursor = head_len

        for sup_type in cls.direct_views(owner, target_type):
            sub = cls.for_target(owner, sup_type, flat, cache)
            entries.extend(sub.entries)
            cls.merge_starts(starts, cursor, sub)
            cursor += len(sub.entries)

        result = cls(entries, starts)
        cache[target_type] = result
        return result

    @classmethod
    def direct_views(cls, owner, target_type):
        target_class = owner.type_env.get_class(None, target_type)
        direct_supertypes = [sup for sup in target_class.direct_supertypes() if isinstance(sup, FatPtr)]

        def cmp_key(a, b):
            return 0 if owner.type_env.subtype(a, b) else 1

        direct_supertypes = sorted(direct_supertypes, key=cmp_to_key(cmp_key))
        return [
            owner.type_env.specialize([target_class.type()], [target_type], sup)
            for sup in direct_supertypes
        ]

@dataclass
class ClassDef(Statement):
    name: str
    type_parameters: List[TypeAttribute]
    _direct_supertypes: List[TypeAttribute]
    field_declarations: List["FieldDecl"]
    virtual_regions: List[str]
    region_constraints: Constraints
    method_definitions: List[MethodDef]
    _type_env: TypeEnvironment
    _class: Optional["Class"]

    def __init__(self, info, name, type_params, supertypes, fields, regions, constraints, methods):
        self.info = info
        self.name = name
        self.type_parameters = type_params
        self.bounds = []
        self.variances = (0,) * len(type_params)
        self.parent_bounds = {}
        self._direct_supertypes = supertypes
        self.field_declarations = fields
        self.virtual_regions = regions
        self.region_views = {}
        self.region_constraints = constraints
        self.method_definitions = methods
        self.forwards = []
        self.declaration_env = None
        self._type_env = None
        self._class = None
        self.module_id = None

    def bind_module_id(self, module_id):
        self.module_id = module_id
        self.type_parameters = [TypeParameter.make(param.label.data, self.name, module_id) for param in self.type_parameters]
        for method in self.method_definitions:
            method.type_params = [TypeParameter.make(p.label.data, p.defining_class.data, module_id) for p in method.type_params]

    @property
    def cls(self):
        if not self._class: self._class = Class(self)
        return self._class

    @property
    def type_env(self):
        return self.cls.type_env

    def codegen(self, scope):
        cls = self.cls
        class_name = cls.symbol_name()
        if class_name in scope.comp_unit.codegenned: return

        fields_types = ArrayAttr(cls.layout_type_attrs())
        data_size_fn_name = StringAttr(cls.data_size_symbol_name())
        data_size_fn = DataSizeDefOp.create(attributes={"meth_name":data_size_fn_name,"types":fields_types})
        scope.region.last_block.add_op(data_size_fn)
        scope.comp_unit.toplevel_ops.append(data_size_fn)

        self_scope = cls.self_scope(scope)
        combined = self.vtable_symbols(self_scope)
        hash_tbl, prime = build_hashtable(scope, cls.type(), cls.conditions())
        offset_tbl = build_offset_table(scope, cls.type())
        hashid = IntegerAttr.from_int_and_width(hash_id(cls.type().symbol().data), 64)
        class_name_attr = StringAttr(class_name)
        attr_dict = {
            "class_name":class_name_attr, "methods":combined, "hash_tbl":hash_tbl,"offset_tbl":offset_tbl,
            "prime":prime, "hash_id":hashid, "base_typ":cls.base_typ(),
            "data_size_fn":data_size_fn_name, "box_fn":StringAttr("_box_Default"),
            "unbox_fn":StringAttr("_unbox_Default"), "size_fn":StringAttr("_size_Default")
        }
        if isinstance(self, PrimitiveDef):
            attr_dict.update(box_fn=StringAttr("_box_" + class_name), unbox_fn=StringAttr("_unbox_" + class_name))
            attr_dict["size_fn"] = data_size_fn_name
        comparison = type_comparison(cls)
        hook = IntegerAttr(0, 64)
        if not isinstance(self, PrimitiveDef) and has_projector(self_scope, cls):
            hook = SymbolRefAttr(projection(scope, cls))
        trace = IntegerAttr(0, 64)
        if not isinstance(self, PrimitiveDef):
            layout = TraceLayout(cls).emit(class_name)
            scope.region.last_block.add_op(layout)
            scope.comp_unit.toplevel_ops.append(layout)
            trace = SymbolRefAttr(layout.sym_name)
        # Every host method takes the ordinary dispatch path. The zero index
        # also provides aligned storage for its sole entry, a null pointer.
        count = max(8, len(combined))
        array = llvm.LLVMArrayType.from_size_and_type(count, IntegerType(8))
        zeros = DenseIntOrFPElementsAttr.tensor_from_list([0] * count, IntegerType(8), [count])
        index = llvm.GlobalOp(array, "_entries_" + class_name, "private", constant=True, value=zeros, alignment=8)
        scope.region.last_block.add_op(index)
        scope.comp_unit.toplevel_ops.append(index)
        entries = SymbolRefAttr(index.sym_name)
        attr_dict["project_fn"] = ArrayAttr([hook, trace, entries, entries])
        attr_dict["match_fn"] = comparison.sym_name
        scope.region.last_block.add_op(comparison)
        scope.comp_unit.toplevel_ops.append(comparison)
        class_def = TypeDefOp.create(attributes=attr_dict)
        scope.region.last_block.add_op(class_def)

        for field in cls.fields(): field.codegen(self_scope)
        #debug_print(f"{self.name} fields are {[field.declaration.scoped_name(self.type_env) for field in self.fields()]}")
        for elem in cls.vtable():
            # A parent slot can still name a definition outside the active overloads.
            if isinstance(elem, Method): elem.declare_external(self_scope, cls)
            if isinstance(elem, SelfEntry): elem.codegen(self_scope)
            if isinstance(elem, VirtualRegion): elem.codegen(self_scope)
            if isinstance(elem, (Behavior, BehaviorView)): elem.codegen(self_scope)
        scope.merge_ops(self_scope)
        scope.comp_unit.codegenned.add(class_name)

    def vtable_symbols(self, self_scope, *, shared_selectors=False):
        entries = self.cls.vtable()
        for entry in entries:
            if isinstance(entry, BehaviorView): entry.prepare(self_scope)
        return ArrayAttr([self.vtable_entry_symbol(entry, shared_selectors) for entry in entries])

    def vtable_entry_symbol(self, thing, shared_selectors=False):
        if thing is None: return IntegerAttr.from_int_and_width(0, 64)
        behavior = thing.behavior if isinstance(thing, BehaviorView) else thing
        instance = isinstance(behavior, Behavior) and not isinstance(behavior, ClassBehavior)
        if instance and behavior.arity == 0 and len(behavior.methods) == 1:
            method, = behavior.methods
            if isinstance(method.definition, AbstractMethodDef): return IntegerAttr.from_int_and_width(0, 64)
            adapter = thing.adapters.get(method) if isinstance(thing, BehaviorView) else None
            return adapter.symbol() if adapter else method.symbol()
        if shared_selectors and instance and len(behavior.methods) == 1:
            if isinstance(thing, BehaviorView) and thing.adapters: return thing.symbol()
            index = behavior.current_method_offset(behavior.methods[0]) + vtable_buffer_size()
            return SymbolRefAttr(f"__pt_slot_{index}")
        if isinstance(thing, SelfEntry) and not thing.available():
            return IntegerAttr.from_int_and_width(0, 64)
        if isinstance(thing, Method) and isinstance(thing.definition, AbstractMethodDef):
            return IntegerAttr.from_int_and_width(0, 64)
        return thing.symbol()

    def interface_codegen(self, scope):
        class_name = self.cls.symbol_name()
        if class_name in scope.comp_unit.codegenned: return
        #not_instantiable = any(isinstance(elem.definition, AbstractMethodDef) for elem in self.vtable() if isinstance(elem, Method))
        #vtable_size = 0 if not_instantiable else self.vtable_size()
        attr_dict = {"class_name":StringAttr(class_name)}
        class_def = ExternalTypeDefOp.create(attributes=attr_dict)
        scope.region.last_block.add_op(class_def)
        scope.comp_unit.codegenned.add(class_name)

    def typeflow(self, scope):
        cls = self.cls
        self.validate_declaration(cls)
        cls.conditions()
        for bound in cls.resolved_bounds(): cls.type_env.validated_type(self.info, bound.upper)
        for typ in self.region_views.values(): cls.type_env.validated_type(self.info, typ)
        for name in cls.all_regions(): cls.region_view(name, cls.type())
        self.validate_region_constraints(cls)
        check_variance(cls)
        self_scope = cls.self_scope(scope)
        for field in cls.fields():
            field.declaration.typeflow(self_scope)
        unpruned = [*self.field_declarations, *chain.from_iterable(parent.field_declarations for parent in cls.my_ordering())]
        field_names = {declaration.name for declaration in unpruned}
        field_type_sets = [set([f.type(scope.type_env) for f in unpruned if f.name == name]) for name in field_names]
        if any(len(type_set) > 1 for type_set in field_type_sets):
            type_set, name = next((field_type_sets[k], name) for (k, name) in enumerate(field_names) if len(field_type_sets[k]) > 1)
            raise Exception(f"{self.info}: Field {name} in class {self.name} has more than one declared type: ({type_set}).")
        for behavior in cls.behaviors:
            behavior.typeflow(self_scope)
        scope.comp_unit.constructor_classes[cls] = None

    def validate_declaration(self, cls):
        if not self.name[0].isupper(): raise Exception(f"{self.info}: Class names should be capitalized.")

    def validate_region_constraints(self, cls):
        fields = {normalize_constraint_name(field.name).removeprefix("self.") for field in cls.all_field_declarations()}
        regions = {normalize_constraint_name(region).removeprefix("self.") for region in cls.all_regions()}
        names = {name for lhs, _op, rhs in self.region_constraints._set for name in (lhs, rhs)}
        names.update(chain.from_iterable(self.region_constraints.alias_groups))
        for name in sorted(names):
            parts = normalize_constraint_name(name).split(".")
            if parts[0] == "self" and (len(parts) == 1 or parts[1] in fields or parts[1] in regions): continue
            reference = parts[0] if parts[0] != "self" else ".".join(parts[:2])
            suggestion = f" Did you mean @{reference}?" if reference in fields else ""
            raise Exception(f"{self.info}: Referenced region {reference} does not exist in class {self.name}.{suggestion}")

    def register_type_env(self, type_env):
        self._type_env = TypeEnvironment(type_env)
        for t in self.type_parameters:
            self._type_env.add_alias(FatPtr.basic(t.label.data), t)
        self._type_env.assume_bounds(self.bounds, self.info, self.type_parameters)
        if self._class: self._class._type_env = None


class PrimitiveDef(ClassDef):
    native_type: TypeAttribute

    def validate_declaration(self, cls):
        if self.info.filepath.name != "builtins.ptalk":
            raise Exception(f"{self.info}: Primitive declarations belong in builtins.ptalk.")
        if any(not isinstance(field.declaration, TypeFieldDecl) or field.needs_storage() for field in cls.fields()) or cls.all_regions():
            raise Exception(f"{self.info}: Primitive types cannot have instance fields or regions.")
        if any(method.name == "init" for method in cls.all_method_definitions()):
            raise Exception(f"{self.info}: Primitive types cannot have init methods.")


def c3_merge(sequences):
    result = []
    while True:
        sequences = [sequence for sequence in sequences if sequence]
        if not sequences: return result
        candidate = next((sequence[0] for sequence in sequences if all(sequence[0] not in other[1:] for other in sequences)), None)
        if candidate is None: return None
        result.append(candidate)
        for sequence in sequences:
            if sequence[0] == candidate: del sequence[0]


class Class:

    def __init__(self, definition, variants=None):
        self._definition = definition
        self.variants = variants if variants is not None else Variants()
        self._type_env = None
        self._ancestors = None
        self._conditions = None
        self._behaviors = None
        self._vtable = None
        self._my_ordering = None
        self._virtual_region_bindings = {}
        self.stored_projection = None
        self._type_conformant = False
        self._ancestry_conformant = False
        self._regions_conformant = False
        self._layout_conformant = False
        self._checking_conformance = set()

    @classmethod
    def from_variants(cls, variants):
        classes = variants.map(lambda export: export.definition if isinstance(export, ResolvedClassExport) else None)
        return cls(classes.canonical.definition, classes)

    @property
    def definition(self):
        return self._definition

    @property
    def info(self):
        return self.definition.info

    @property
    def name(self):
        return self.definition.name

    @property
    def module_id(self):
        return self.definition.module_id

    @property
    def type_parameters(self):
        return self.definition.type_parameters

    @property
    def field_declarations(self):
        return self.definition.field_declarations

    @property
    def virtual_regions(self):
        return self.definition.virtual_regions

    @property
    def region_constraints(self):
        declared = self.definition.region_constraints
        if self.definition.forwards: return declared.union(self.forwarding.regions)
        return declared

    @property
    def method_definitions(self):
        if self.definition.forwards: return self.forwarding.methods
        return self.definition.method_definitions

    @cached_property
    def forwarding(self):
        return Forwarding(self)

    @cached_property
    def forwarding_owners(self):
        return [cls for cls in (self, *self.my_ordering()) if cls.definition.forwards]

    def field(self, index, declaration):
        for cls in self.forwarding_owners:
            route = cls.forwarding.fields.get(declaration.name)
            if not route: continue
            target, parent = route
            return IndirectField(index, self, declaration, target.name, parent)
        return Field(index, self, declaration)

    @property
    def type_env(self):
        if not self._type_env: self.initialize_type_env()
        return self._type_env

    def initialize_type_env(self):
        if self.definition._type_env is None and self.definition.declaration_env is not None:
            self.definition.register_type_env(self.definition.declaration_env)
        self._type_env = TypeEnvironment(self.definition._type_env)
        self._type_env.classes = {name: classes.copy() for name, classes in self._type_env.classes.items()}
        self._type_env.classes[self.name][logical_module_path(self.info.filepath)] = self
        self._type_env.add_alias(FatPtr.basic("Self"), self.type())
        self.compute_aliases()

    def resolved_bounds(self):
        return [Bound(self.type_env.simplify(b.parameter), self.type_env.simplify(b.upper)) for b in self.definition.bounds]

    def self_scope(self, scope):
        self_scope = Scope(scope, cls=self)
        self_scope.type_env = self.type_env
        self_scope.symbol_table = {}
        self_scope.type_table = {}
        return self_scope

    def compute_aliases(self):
        if len(self.ancestors()) < 2: return
        ancestors = [anc for anc in self.ancestors()[1:] if anc != Any()]
        generic_ancestors = [anc for anc in ancestors if isinstance(anc, FatPtr) and anc.type_params != NoneAttr()]
        for anc in generic_ancestors:
            matches = [other.type_params.data for other in generic_ancestors if other.cls == anc.cls and other.path == anc.path]
            anc_class = self._type_env.get_class(self.info, anc)
            merged = [self._type_env.simplify(Union.from_list([params[i] for params in matches])) for i in range(len(anc.type_params.data))]
            for old_tp, typ in zip(anc_class.type_parameters, merged): self._type_env.add_alias(old_tp, typ)
        for typ in self.type_parameters: self._type_env.add_alias(FatPtr.basic(typ.label.data), typ)
        self._type_env.add_alias(FatPtr.basic("Self"), self.type())

    def all_regions(self):
        full_ordering = [self, *self.my_ordering()]
        unpruned = [*chain.from_iterable(cls.virtual_regions for cls in full_ordering)]
        return list(reversed({name:name for name in reversed(unpruned)}.values()))

    def virtual_region_entries(self):
        return [VirtualRegion(name, self) for name in self.all_regions()]

    def region_view(self, name, typ, type_env=None):
        type_env = type_env or self.type_env
        views = []
        for owner in (self, *self.my_ordering()):
            view = owner.definition.region_views.get(name)
            if view is None: continue
            view = self.type_env.simplify(owner.type_env.simplify(view))
            views.append(type_env.specialize([self.type()], [typ], view))
        if len(set(views)) > 1:
            raise Exception(f"{self.info}: Region {name} has conflicting view types: {views}.")
        return views[0] if views else None

    def virtual_region(self, name):
        return next((elem for elem in self.vtable() if isinstance(elem, VirtualRegion) and elem.name == name), None)

    def hidden_virtual_regions(self):
        return [region for region in self.virtual_region_entries() if not region.binding_path()]

    def region_suffix(self, name):
        return normalize_constraint_name(name).removeprefix("self.")

    def hidden_region_offset(self, name):
        name = self.region_suffix(name)
        names = [self.region_suffix(region.name) for region in self.hidden_virtual_regions()]
        return len(self.stored_type_fields()) + names.index(name)

    def equivalent_region_names(self, name):
        name = normalize_constraint_name(name)
        equalities = {(lhs, op, rhs) for lhs, op, rhs in self.all_constraints()._set if op == "=="}
        graph = PointsToGraph(Constraints(equalities), set())
        if name not in graph.var_mapping: return []
        region = graph.var_mapping[name]
        return sorted(label for label, mapped in graph.var_mapping.items() if mapped == region and label != name)

    def can_get_region(self, path):
        parts = normalize_constraint_name(path).split(".")
        if len(parts) < 2 or parts[0] != "self": return False
        source_type = self.type_env.simplify(self.type())
        for i, part in enumerate(parts[1:], start=1):
            if not isinstance(source_type, FatPtr): return False
            cls = self.type_env.get_class(None, source_type)
            if part.startswith("$"): return i == len(parts) - 1 and part in cls.all_regions()
            field = next((field for field in cls.all_field_declarations() if field.name == "@" + part), None)
            if not field: return False
            field_type = field.type(cls.type_env)
            source_type = self.type_env.specialize([cls.type()], [source_type], field_type)
            source_type = self.type_env.simplify(source_type)
        return isinstance(source_type, (FatPtr, Buffer))

    def virtual_region_binding(self, name, resolving=frozenset()):
        name = normalize_constraint_name(name)
        if not resolving and name in self._virtual_region_bindings: return self._virtual_region_bindings[name]
        if name in resolving: return None
        resolving = resolving | {name}
        candidates = []
        for candidate in self.equivalent_region_names(name):
            resolved = self.resolve_region_path(candidate, resolving)
            if not resolved or resolved == name: continue
            if not self.can_get_region(resolved): continue
            candidates.append(resolved)
        if candidates:
            binding = min(dict.fromkeys(candidates), key=lambda candidate: ("$" in candidate, len(candidate), candidate))
            if len(resolving) == 1: self._virtual_region_bindings[name] = binding
            return binding
        if len(resolving) == 1: self._virtual_region_bindings[name] = None
        return None

    def resolve_region_path(self, path, resolving):
        path = normalize_constraint_name(path)
        parts = path.split(".")
        for i, part in enumerate(parts):
            if not part.startswith("$"): continue
            prefix = ".".join(parts[:i + 1])
            if i == len(parts) - 1 and (i != 1 or parts[0] != "self"): return path
            binding = self.virtual_region_binding(prefix, resolving)
            if not binding: return None
            return self.resolve_region_path(".".join([binding, *parts[i + 1:]]), resolving | {prefix})
        return path

    def all_constraints(self, resolving=frozenset(), typ=None, type_env=None):
        type_env = type_env or self.type_env
        resolving = resolving | {self.symbol_name()}
        constraints = Constraints()
        full_ordering = [self, *self.my_ordering()]
        virtual_regions = self.all_regions()
        constraints = constraints.union(*(cls.region_constraints for cls in full_ordering))
        constraints = constraints.typed(type_env, {"self":typ or self.type()})
        for region in virtual_regions: constraints.add(("self", "<", region))
        fields = [field for field in self.fields() if not isinstance(field.declaration, TypeFieldDecl)]
        for field in fields:
            field_type = field.type()
            if typ: field_type = type_env.specialize([self.type()], [typ], field_type)
            if is_value_type(field_type): continue
            constraints.add(("self", "<", field.declaration.name), Condition.references(field_type))
            field_constraints = type_env.constraints_of(field_type, resolving).map({"self":field.declaration.name})
            constraints = constraints.union(field_constraints)
        return constraints

    def all_type_parameters(self):
        ancestors = [anc for anc in self.ancestors() if anc != Any()]
        flat_list = []
        generic_ancestors = [anc for anc in ancestors if isinstance(anc, FatPtr) and anc.type_params != NoneAttr()]
        for anc in generic_ancestors:
            matches = [other.type_params.data for other in generic_ancestors if other.cls == anc.cls and other.path == anc.path]
            merged = [self._type_env.simplify(Union.from_list([params[i] for params in matches])) for i in range(len(anc.type_params.data))]
            flat_list.extend(merged)
        return flat_list

    def type_fields(self):
        make = TypeFieldDecl
        info = NodeInfo.from_info
        types = enumerate(self.all_type_parameters())
        return [make(info(self.info, f"type_param_{i}"), f"{self.name}_{i}", ReifiedType(), self, typ) for i, typ in types]

    def base_typ(self):
        if isinstance(self.definition, PrimitiveDef): return self.type().base_typ()
        return llvm.LLVMStructType.from_type_list([typ.base_typ() for typ in self.fields_types()])

    def stored_data_fields(self):
        return [field for field in self.fields() if field.needs_storage() and not isinstance(field.declaration, TypeFieldDecl)]

    def field_storage_offset(self, field):
        if isinstance(field.declaration, TypeFieldDecl): return self.stored_type_fields().index(field)
        return len(self.stored_type_fields()) + len(self.hidden_virtual_regions()) + self.stored_data_fields().index(field)

    def fields_types(self):
        return [
            *[field.type() for field in self.stored_type_fields()],
            *[ReifiedType() for _ in self.hidden_virtual_regions()],
            *[field.type() for field in self.stored_data_fields()],
        ]

    def layout_type_attrs(self):
        if isinstance(self.definition, PrimitiveDef): return [self.type().base_typ()]
        type_fields = [field.declaration.type_param for field in self.fields() if isinstance(field.declaration, TypeFieldDecl)]
        field_index = type_fields.index
        integer_attr = IntegerAttr.from_int_and_width
        return [typ.base_typ() if not isinstance(typ, TypeParameter) else integer_attr(field_index(typ), 64) for typ in self.fields_types()]

    def direct_supertypes(self):
        return self.declared_parents() or [self.type_env.validated_type(self.info, FatPtr.basic("Object"))]

    def declared_parents(self):
        type_env = self.type_env
        supertypes = [type_env.validated_type(self.info, typ) for typ in self.definition._direct_supertypes]
        offender = next((sup for sup in supertypes if sup != Any() and not isinstance(sup, FatPtr)), None)
        if offender: raise Exception(f"{self.info}: Cannot extend non-class type {offender}.")
        return supertypes

    def conditions(self):
        """Collect bounds in the child's type parameters, one conjunction per inheritance path."""
        if self._conditions is not None: return self._conditions
        paths = {}
        env = self.type_env
        for raw, parent in zip(self.definition._direct_supertypes, self.declared_parents()):
            if not isinstance(parent, FatPtr): continue
            self.inherit_conditions(paths, env.get_class(self.info, parent), self.definition.parent_bounds.get(raw, ()))
        self._conditions = {symbol: routes for symbol, routes in paths.items() if all(routes)}
        return self._conditions

    def inherit_conditions(self, paths, base, bounds):
        env = self.type_env
        if bounds:
            TypeEnvironment(env).assume_bounds(bounds, self.info, self.type_parameters)
            state = base.stored_data_fields() or base.all_regions()
            if state: raise Exception(f"{self.info}: A conditional parent cannot introduce fields.")
        prefix = self.resolve_path(bounds)
        inherited = base.conditions()
        for ancestor in base.ancestors():
            if not isinstance(ancestor, FatPtr) or ancestor.cls.data == "Object": continue
            symbol = ancestor.symbol()
            routes = inherited.get(symbol, [()])
            paths.setdefault(symbol, []).extend(prefix + self.resolve_path(path) for path in routes)

    def resolve_path(self, bounds):
        resolve = self.type_env.simplify
        return [Bound(resolve(b.parameter), resolve(b.upper)) for b in bounds]

    def admits(self, env, source, symbol):
        routes = self.conditions().get(symbol)
        if not routes: return True
        return any(env.bounds_hold(path, [self.type()], [source]) for path in routes)

    def vtable_size(self):
        return len(self.vtable())

    def ancestors(self) -> List[TypeAttribute]:
        if self._ancestors: return self._ancestors
        self._ancestors = self.c3_linearization(self.type_parameters)
        return self._ancestors

    def type(self) -> TypeAttribute:
        if isinstance(self.definition, PrimitiveDef): return self.definition.native_type
        typ = FatPtr.generic(self.name, self.type_parameters)
        return FatPtr.with_path(typ, logical_module_path(self.info.filepath), self.module_id)

    def symbol_name(self):
        return self.type().symbol().data

    def data_size_symbol_name(self):
        return f"_data_size_{self.symbol_name()}"

    def c3_linearization(self, type_params) -> List[TypeAttribute]:
        parents = self.direct_supertypes()
        linearizations = []
        for parent in parents:
            if not isinstance(parent, FatPtr): continue
            cls = self._type_env.get_class(self.info, parent)
            arguments = parent.type_params.data if parent.type_params != NoneAttr() else []
            linearizations.append(cls.c3_linearization(arguments))
        linearizations.append(parents)
        order = c3_merge(linearizations)
        if order is None: raise Exception(f"Inconsistent hierarchy for class {self.name}.")
        specialized_self = FatPtr.with_path(FatPtr.generic(self.name, type_params), logical_module_path(self.info.filepath), self.module_id)
        if isinstance(self.definition, PrimitiveDef): specialized_self = self.type()
        return [self._type_env.specialize([self.type()], [specialized_self], typ) for typ in (specialized_self, *order)]

    def my_ordering(self):
        if self._my_ordering: return self._my_ordering

        def cmp_key(left, right):
            return 0 if self._type_env.subtype(left, right) else 1

        direct_supertypes = [self._type_env.get_class(self.info, sup) for sup in self.direct_supertypes() if isinstance(sup, FatPtr)]
        sorted_supertypes = sorted(direct_supertypes, key=cmp_to_key(cmp_key))
        self._my_ordering = [*chain.from_iterable([sup, *sup.my_ordering()] for sup in sorted_supertypes)]
        return self._my_ordering

    def all_field_declarations(self):
        full_ordering = [self, *self.my_ordering()]
        unpruned = [*chain.from_iterable(cls.field_declarations for cls in full_ordering), *self.type_fields()]
        return list(reversed({declaration.scoped_name(self._type_env):declaration for declaration in reversed(unpruned)}.values()))

    @cached_property
    def method_owners(self):
        bases = (anc for anc in self.ancestors()[1:] if isinstance(anc, FatPtr))
        return [self, *(self.type_env.get_class(self.info, anc) for anc in bases)]

    @cached_property
    def initializer_owners(self):
        owners = set()
        for cls in self.method_owners:
            owners.add(cls)
            if cls.definition.forwards: break
        return owners

    def excludes_initializer(self, entry):
        if isinstance(entry, Behavior): return entry.name == "init" and entry.cls not in self.initializer_owners
        if isinstance(entry, Method): return entry.definition.name == "init" and entry.cls not in self.initializer_owners
        return False

    def all_method_definitions(self):
        unpruned = []
        for cls in self.method_owners:
            unpruned.extend(m for m in cls.method_definitions if m.name != "init" or cls in self.initializer_owners)
        groups = {}
        for definition in reversed(unpruned):
            key = (definition.name, *definition.param_types())
            group = groups.setdefault(key, [])
            owner = definition.defining_class.cls
            guarded = definition.bounds and not definition.type_params or owner.type().symbol() in self.conditions()
            local = group and group[-1].defining_class is definition.defining_class
            abstract = group and isinstance(group[-1], AbstractMethodDef)
            if not local and (not guarded or abstract): group.clear()
            group.append(definition)
        return list(reversed(list(chain.from_iterable(groups.values()))))

    def parents_methods(self):
        return [*chain.from_iterable(cls.method_definitions for cls in self.my_ordering())]

    def abstract_class_methods(self):
        abstract = lambda behavior: any(isinstance(method.definition, AbstractClassMethodDef) for method in behavior.methods)
        return {(behavior.name, behavior.arity) for behavior in self.behaviors if abstract(behavior)}

    def abstract_method(self):
        methods = (entry for entry in self.vtable() if isinstance(entry, Method))
        return next((method for method in methods if isinstance(method.definition, AbstractMethodDef)), None)

    def can_construct(self):
        return any(behavior.name == "init" for behavior in self.behaviors) and self.abstract_method() is None

    def check_constructions(self, scope):
        methods = [method for behavior in self.behaviors for method in behavior.methods]
        if not self.definition.forwards and not any(method.missing_init_fields for method in methods): return
        for method in methods:
            if method.definition.defining_class.cls is self or method.missing_init_fields: continue
            for use in method.construction_calls(scope): use.check(method, scope)

    def has_continuations(self):
        methods = chain.from_iterable(behavior.methods for behavior in self.instance_behaviors())
        tails = [method.param_types()[-1] for method in methods if method.definition.params]
        members = chain.from_iterable(typ.types.data if isinstance(typ, Union) else (typ,) for typ in tails)
        return any(isinstance(typ, Coro) for typ in members)

    def continuation_constraints(self, type_env, typ, interfaces, handlers=()):
        classes = (type_env.get_class(self.info, view) for view in interfaces)
        signatures = {(b.name, b.arity) for cls in classes for b in cls.instance_behaviors()}
        result = Constraints()
        for behavior in self.instance_behaviors():
            if (behavior.name, behavior.arity) not in signatures: continue
            params = behavior.broad_param_types()
            if not params: continue
            tail = type_env.simplify(params[-1])
            choices = tail.types if isinstance(tail, Union) else (tail,)
            if not any(isinstance(choice, Coro) for choice in choices): continue
            root = str(len(params) - 1)
            types = {"self":typ, **{str(i):param for i, param in enumerate(params)}}
            values = list(types)
            uses = behavior.handler_types()
            types.update({name:uses[name] for name in handlers if name in uses})
            facts = expand_call_constraints(type_env, behavior.constraints(), types, values)
            storage = PointsToGraph(facts, set())
            storage.transform_until_stable()
            roots = {"self", root, *handlers}
            names = [name for name in storage.var_mapping if name.split(".")[0] in roots]
            mapping = {name:name for name in handlers} | {"self":"self", root:"cont"}
            result = result.union(storage.as_constraints(names).map(mapping))
        return result

    def fields(self):
        if not self._vtable: self.compute_vtable()
        return list(self._vtable.fields)

    def stored_type_fields(self):
        return [field for field in self.fields() if isinstance(field.declaration, TypeFieldDecl) and field.needs_storage()]

    def type_field_of(self, typ):
        type_fields = (field for field in self.fields() if isinstance(field.declaration, TypeFieldDecl))
        return next(field for field in type_fields if field.declaration.type_param == typ)

    @property
    def behaviors(self):
        if not isinstance(self._behaviors, list): self.initialize_behaviors()
        return self._behaviors

    def instance_behaviors(self):
        return (behavior for behavior in self.behaviors if not isinstance(behavior, ClassBehavior))

    def initialize_own_behaviors(self):
        all_method_definitions = self.all_method_definitions()
        as_methods = [Method(definition, self, 0, None, None) for definition in all_method_definitions]
        method_order = {method.definition:i for i, method in enumerate(as_methods)}
        confusable_sets = list(reversed(dict.fromkeys(frozenset(method.confusable_set(as_methods)) for method in reversed(as_methods))))
        self._behaviors = []
        for confusable_set in confusable_sets:
            belonging_methods = sorted(confusable_set, key=lambda method: method_order[method.definition])
            method_name = belonging_methods[0].definition.name
            method_arity = belonging_methods[0].definition.arity
            behavior_type = ClassBehavior if len(method_name) > 6 and method_name.startswith("_Self_") else Behavior
            node_info = NodeInfo.from_info(self.info, method_name)
            behavior = behavior_type(node_info, method_name, 0, belonging_methods, method_arity, None, self, [])
            behavior.remove_superfluous_methods()
            self._behaviors.append(behavior)

    def compute_vtable(self):
        self._vtable = Vtable.for_class(self)

    def marginal_vtable_size(self):
        member_count = len(self.all_field_declarations()) + len(self.all_regions()) + len(self.behaviors)
        method_count = sum(len(behavior.methods) for behavior in self.behaviors)
        return member_count + method_count + 2

    def offset_to(self, target_type):
        if not self._vtable: self.compute_vtable()
        target_type = self.type_env.simplify(target_type)
        return self._vtable.start_of(target_type)

    def vtable(self):
        if not self._vtable: self.compute_vtable()
        return self._vtable.entries

    def __repr__(self):
        return self.name

    def __eq__(self, other):
        return self is other

    def __lt__(self, other):
        return self == other or other.type() in self.ancestors()

    def __hash__(self):
        return hash(self.symbol_name())

    def ensure_kind_conformant(self, node_info):
        missing = self.variants.first_missing()
        if missing: raise Exception(f"{node_info}: Class {self.name} is not defined as a class in variant {missing.name}.")

    def ensure_type_conformant(self, node_info=None):
        if self._type_conformant: return
        self.check_conformance("type", node_info, "type declarations", self.type_contract)
        self._type_conformant = True

    def ensure_ancestry_conformant(self, node_info=None):
        if self._ancestry_conformant: return
        self.ensure_type_conformant(node_info)
        self.check_conformance("ancestry", node_info, "ancestry", self.ancestry_contract)
        self._ancestry_conformant = True

    def ensure_regions_conformant(self, node_info=None):
        if self._regions_conformant: return
        self.ensure_ancestry_conformant(node_info)
        self.check_conformance("regions", node_info, "region declarations", self.region_contract)
        self._regions_conformant = True

    def ensure_layout_conformant(self, node_info=None):
        if self._layout_conformant: return
        self.ensure_regions_conformant(node_info)
        self.check_conformance("layout", node_info, "layouts", self.layout_contract)
        self._layout_conformant = True

    def check_conformance(self, key, node_info, aspect, contract):
        if len(self.variants) <= 1 or key in self._checking_conformance: return
        self._checking_conformance.add(key)
        try:
            self.ensure_kind_conformant(node_info or self.info)
            self.check_contract(node_info, aspect, contract)
        finally:
            self._checking_conformance.remove(key)

    def check_contract(self, node_info, aspect, contract):
        mismatch = self.variants.mismatch(contract)
        if not mismatch: return
        first = self.info.filepath.name
        second = mismatch.name
        raise Exception(f"{node_info or self.info}: Class {self.name} has incompatible {aspect} in {first} and {second}.")

    @staticmethod
    def type_contract(owner):
        parameters = tuple((param.label.data, variance) for param, variance in zip(owner.type_parameters, owner.definition.variances))
        return ClassContract(parameters, tuple(owner.resolved_bounds()))

    @staticmethod
    def ancestry_contract(owner):
        conditions = owner.conditions()
        return [(ancestor, conditions.get(ancestor.symbol())) for ancestor in owner.ancestors()]

    @staticmethod
    def region_contract(owner):
        entries = (entry for entry in owner.vtable() if isinstance(entry, VirtualRegion))
        regions = tuple((entry.name, entry.offset, owner.region_view(entry.name, owner.type())) for entry in entries)
        return regions, constraints_contract(owner.all_constraints())

    @staticmethod
    def layout_contract(owner):
        fields = tuple(Class.field_contract(field) for field in owner.fields())
        entries = tuple(Class.vtable_entry_contract(entry) for entry in owner.vtable())
        return fields, entries

    @staticmethod
    def field_contract(field):
        return type(field.declaration), field.declaration.name, field.type(), field.needs_storage()

    @staticmethod
    def vtable_entry_contract(entry):
        if entry is None: return None
        if isinstance(entry, SelfEntry): return type(entry)
        if isinstance(entry, Field): return FieldSlot(entry.declaration.name, entry.offset)
        if isinstance(entry, FieldView): return FieldSlot(entry.field.declaration.name, entry.field.offset, entry.typ.base_typ())
        if isinstance(entry, VirtualRegion): return RegionSlot(entry.name, entry.binding_path(), entry.offset)
        if isinstance(entry, Behavior): return BehaviorSlot(entry.name, entry.arity, entry.offset)
        if isinstance(entry, BehaviorView): return BehaviorSlot(entry.behavior.name, entry.behavior.arity, entry.offset)
        if isinstance(entry, Method): return MethodSlot(entry.match_key(), entry.offset)
        raise TypeError(f"Unknown vtable entry {entry}")

    def initialize_behaviors(self):
        self.initialize_own_behaviors()
        if not self.variants: return
        behavior_variants = self.variants.align(self.behavior_map)
        for key, behavior in self.behavior_map(self).items():
            behavior.set_variants(behavior_variants[key])

    @staticmethod
    def behavior_map(owner):
        counts = {}
        result = {}
        for behavior in owner.behaviors:
            base = behavior.name, behavior.arity
            key = (*base, counts.get(base, 0))
            counts[base] = counts.get(base, 0) + 1
            result[key] = behavior
        return result


def constraints_contract(constraints):
    groups = frozenset(frozenset(group) for group in constraints.alias_groups)
    flags = constraints.all_alias, constraints.no_alias
    return RegionFacts(frozenset(constraints._set), *flags, groups, tuple(constraints.region_merges), frozenset(constraints.guards.items()))


class FunctionDecl:

    def __init__(self, variants):
        self.variants = variants.map(lambda export: export.definition if isinstance(export, ResolvedFunctionExport) else None)
        self._definition = self.variants.canonical
        self._conformant = False

    @property
    def definition(self):
        return self._definition

    @property
    def name(self):
        return self.definition.name

    @property
    def info(self):
        return self.definition.info

    @property
    def params(self):
        return self.definition.params

    @property
    def uses(self):
        return self.definition.uses

    @property
    def arity(self):
        return self.definition.arity

    @property
    def yield_type(self):
        return self.definition.yield_type

    @property
    def constraints(self):
        return self.definition.constraints

    @property
    def provides_output_regions(self):
        return self.definition.provides_output_regions

    def symbol_name(self):
        return self.definition.symbol_name()

    def return_type(self):
        return self.definition.return_type()

    def ensure_conformant(self, comp_unit, node_info):
        if self._conformant: return
        missing = self.variants.first_missing()
        if missing: raise Exception(f"{node_info}: Function {self.name} is not defined as a function in variant {missing.name}.")
        for definition in self.variants.present(): definition.ensure_conformant(comp_unit, node_info)
        expected = self.contract(comp_unit, self.definition)
        mismatch = self.variants.first_path(lambda definition: definition is None or self.contract(comp_unit, definition) != expected)
        if mismatch:
            first = self.info.filepath.name
            raise Exception(f"{node_info}: Function {self.name} has incompatible declarations in {first} and {mismatch.name}.")
        self._conformant = True

    @staticmethod
    def contract(comp_unit, definition):
        _, scope = comp_unit.repository.load_program_context(comp_unit, definition.info.filepath)
        type_env = scope.type_env
        param_types = tuple(type_env.simplify(param.type(type_env)) for param in definition.params)
        return_type = type_env.simplify(definition.return_type()) if definition.return_type() else None
        yield_type = type_env.simplify(definition.yield_type)
        mapping = {param.name:str(i) for i, param in enumerate(definition.params)} | {"ret":"ret"}
        constraints = definition.constraints.map(mapping)
        region_contract = constraints_contract(constraints)
        uses = tuple((param.name, param.type(type_env)) for param in definition.uses)
        return FunctionContract(param_types, return_type, yield_type, region_contract, definition.provides_output_regions, uses)

@dataclass
class ClassMock:

    direct_supertypes: List[TypeAttribute]

    def c3_linearization_possible(self, type_env) -> bool:
        linearizations = [type_env.get_class(None, sup).c3_linearization(sup.type_params.data if sup.type_params != NoneAttr() else []) for sup in self.direct_supertypes]
        linearizations.append(self.direct_supertypes)
        c3_merge(linearizations)
        return True

@dataclass
class VarDecl(Statement):
    name: str
    _type: TypeAttribute

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        before_tbl = live_tbl | { self.name : False }
        stmt_insertion_points = points_to_graph.region_insertion_points(self, before_tbl, live_tbl)
        add_insertion_points(insertion_points, self, stmt_insertion_points)
        return before_tbl

    def codegen(self, scope):
        scope.insert_region_creations(self)
        scope.type_table[self.name] = self.type(scope.type_env)

    def ensure_capitalization(self):
        if self.name[0].isupper():
            raise Exception(f"{self.info}: Variables should not be capitalized.")

    def type(self, scope):
        return scope.simplify(self._type)

    def typeflow(self, scope):
        self.ensure_capitalization()
        if self.name == "cont" and scope.cont_root == "cont":
            raise Exception(f"{self.info}: cont is reserved for the continuation region in effectful functions.")
        self_type = self.type(scope.type_env)
        self_type = scope.type_env.validated_type(self.info, self_type)
        scope.type_table[self.name] = self_type

@dataclass
class FieldDecl(VarDecl):
    defining_class: "ClassDef | Class"

    def type(self, type_env):
        return type_env.simplify(self.defining_class.type_env.simplify(self._type))

    def ensure_capitalization(self):
        if self.name[1].isupper():
            raise Exception(f"{self.info}: Fields should not be capitalized ({self.name}).")

    def scoped_name(self, type_env):
        return self.name

@dataclass
class TypeFieldDecl(FieldDecl):
    type_param: TypeAttribute

    def is_generic(self, type_env):
        return bool(get_nested_type_parameters(type_env.simplify(self.type_param)))

    def ensure_capitalization(self):
        return

    def scoped_name(self, type_env):
        return type_name(type_env.simplify(self.type_param)).lower()

@dataclass
class Field:
    offset: int
    cls: Class
    declaration: FieldDecl
    views: dict[TypeAttribute, "FieldView"] = field(default_factory=dict, init=False, repr=False, compare=False)

    def nullable(self):
        typ = self.type()
        return typ == Nil() or isinstance(typ, Union) and Nil() in typ.types.data

    def check_access(self, info):
        pass

    def check_write(self, scope, info):
        self.check_access(info)
        name = self.declaration.name
        if not any(name in cls.forwarding.targets for cls in self.cls.forwarding_owners): return
        if scope.method.definition.name != "init" or name in scope.type_table:
            raise ValueError(f"{info}: Initialize forwarding target '{name}' once in init.")

    def view(self, typ):
        if isinstance(self.declaration, TypeFieldDecl) or typ.base_typ() == self.type().base_typ(): return self
        abi = typ.base_typ()
        if abi not in self.views: self.views[abi] = FieldView(self, typ)
        return self.views[abi]

    def codegen(self, scope):
        accessor_name = StringAttr(self.accessor_name())
        getter_name = StringAttr(self.getter_name())
        setter_name = StringAttr(self.setter_name())
        original_type = self.declaration.type(scope.type_env)
        specialized = self.type()

        if isinstance(self.declaration, TypeFieldDecl):
            storage_offset = self.cls.field_storage_offset(self) if self.needs_storage() else self.offset
            offset = IntegerAttr.from_int_and_width(storage_offset, 32)
            attr_dict = {"offset":offset, "meth_name":accessor_name}
            if not self.needs_storage(): attr_dict.update(self.type_attributes(scope))
            accessor = TypeAccessorDefOp.create(attributes=attr_dict)
            scope.comp_unit.toplevel_ops.append(accessor)
            scope.region.last_block.add_op(accessor)
            return

        fields_types = self.cls.layout_type_attrs()
        storage_offset = self.cls.field_storage_offset(self)

        parameterization = StringAttr("_parameterization_" + name_hierarchy(self.type()).data[0].data) if not isinstance(self.type(), TypeParameter) else None
        getter = GetterDefOp.make(getter_name, fields_types, storage_offset, original_type, specialized, parameterization)
        setter = SetterDefOp.make(setter_name, fields_types, storage_offset, original_type, specialized, parameterization)
        self.emit_accessors(scope, getter, setter)

    def emit_accessors(self, scope, getter, setter, suffix=""):
        names = {
            "meth_name": StringAttr(self.accessor_name() + suffix),
            "getter_name": StringAttr(self.getter_name() + suffix),
            "setter_name": StringAttr(self.setter_name() + suffix),
        }
        accessor = AccessorDefOp.create(attributes=names)
        scope.comp_unit.toplevel_ops.extend([getter, setter, accessor])
        scope.region.last_block.add_ops([getter, setter, accessor])
        if suffix: return
        for view in self.views.values(): view.codegen(scope)

    def type_attributes(self, scope):
        typ = self.declaration.type_param
        counts = region_counts(scope.type_env, typ, ())
        return {"id_hierarchy":id_hierarchy(typ, []), "name_hierarchy":name_hierarchy(typ), "region_counts":counts}

    def needs_storage(self):
        if not isinstance(self.declaration, TypeFieldDecl): return True
        return self.declaration.is_generic(self.cls.type_env)

    def type(self):
        result = self.declaration.type(self.cls.type_env)
        result = self.cls.type_env.validated_type(self.declaration.info, result)
        return result

    def symbol(self):
        return SymbolRefAttr(self.accessor_name())

    def accessor_name(self):
        field_name = self.declaration.name.replace("@", "")
        return class_member_symbol_name(self.cls.module_id, self.cls.name, "field", field_name)

    def getter_name(self):
        field_name = self.declaration.name.replace("@", "")
        return class_member_symbol_name(self.cls.module_id, self.cls.name, "getter", field_name)

    def setter_name(self):
        field_name = self.declaration.name.replace("@", "")
        return class_member_symbol_name(self.cls.module_id, self.cls.name, "setter", field_name)

@dataclass
class IndirectField(Field):
    target: str
    parent: Class

    def needs_storage(self):
        return False

    def check_access(self, info):
        raise ValueError(f"{info}: Forwarded field '{self.declaration.name}' is private to its owner.")

    def receiver(self, block):
        target = next(f for f in self.cls.fields() if f.declaration.name == self.target)
        typ = target.type()
        load = func.Call(target.getter_name(), [block.args[0]], [typ.base_typ()])
        wrap = WrapOp.make(load.results[0], typ)
        view = SetOffsetOp.create(operands=[wrap.result], attributes={"to_typ":self.parent.type().symbol()})
        block.add_ops([load, wrap, view])
        return wrap.result

    def codegen(self, scope):
        # Keep the parent's accessor slots but route both operations through the target.
        ptr = llvm.LLVMPointerType.opaque()
        typ = self.type()
        original = next(f for f in self.parent.fields() if f.declaration.name == self.declaration.name)
        native = original.type()
        attrs = {"offset":IntegerAttr(original.offset, 64), "original_type":native.base_typ(),
                 "vtable_bytes":IntegerAttr(self.parent.vtable_size() * 8, 32)}
        get = Block(arg_types=[ptr])
        load = GetFieldOp.create(operands=[self.receiver(get)], attributes=attrs, result_types=[native])
        cast = scope.cast(load.result, native, typ)
        result = UnwrapOp.create(operands=[cast.results[0]], result_types=[typ.base_typ()])
        get.add_ops([load, cast, result, func.Return(result.result)])
        getter = func.FuncOp(self.getter_name(), ([ptr], [typ.base_typ()]), region=Region(get))

        store = Block(arg_types=[ptr, typ.base_typ()])
        receiver = self.receiver(store)
        value = WrapOp.make(store.args[1], typ)
        cast = scope.cast(value.result, typ, native)
        write = SetFieldOp.create(operands=[receiver, cast.results[0]], attributes=attrs)
        store.add_ops([value, cast, write, func.Return()])
        setter = func.FuncOp(self.setter_name(), ([ptr, typ.base_typ()], []), region=Region(store))
        self.emit_accessors(scope, getter, setter)


@dataclass
class FieldView:
    field: Field
    typ: TypeAttribute

    @property
    def suffix(self):
        return "_as_" + type_name(self.typ)

    def symbol(self):
        return SymbolRefAttr(self.field.accessor_name() + self.suffix)

    def codegen(self, scope):
        name = self.field.accessor_name() + self.suffix
        if name in scope.comp_unit.codegenned: return
        pointer = llvm.LLVMPointerType.opaque()
        native = self.field.type()
        getter_name = self.field.getter_name() + self.suffix
        setter_name = self.field.setter_name() + self.suffix

        get = Block(arg_types=[pointer])
        call = func.Call(self.field.getter_name(), [get.args[0]], [native.base_typ()])
        value = WrapOp.make(call.results[0])
        cast = scope.cast(value.results[0], native, self.typ)
        result = UnwrapOp.create(operands=[cast.results[0]], result_types=[self.typ.base_typ()])
        get.add_ops([call, value, cast, result, func.Return(result.results[0])])
        getter = func.FuncOp(getter_name, ([pointer], [self.typ.base_typ()]), region=Region(get))

        set_block = Block(arg_types=[pointer, self.typ.base_typ()])
        value = WrapOp.make(set_block.args[1])
        cast = scope.cast(value.results[0], self.typ, native)
        result = UnwrapOp.create(operands=[cast.results[0]], result_types=[native.base_typ()])
        call = func.Call(self.field.setter_name(), [set_block.args[0], result.results[0]], [])
        set_block.add_ops([value, cast, result, call, func.Return()])
        setter = func.FuncOp(setter_name, ([pointer, self.typ.base_typ()], []), region=Region(set_block))

        self.field.emit_accessors(scope, getter, setter, self.suffix)
        scope.comp_unit.codegenned.add(name)

@dataclass
class Assignment(Statement):
    target: Identifier
    value: Expression
    desugared: Expression = None

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        if self.desugared: return self.desugared.liveness(live_tbl, points_to_graph, insertion_points)
        target_ids = {self.target.info.id}
        if isinstance(self.target, TupleLiteral): target_ids.update(self.target.used_ids)
        target_ids.update(self.value.temporary_ids)
        before_tbl = live_tbl | {id:False for id in target_ids} | {id:True for id in self.value.used_ids}
        stmt_insertion_points = points_to_graph.region_insertion_points(self, before_tbl, live_tbl)
        add_insertion_points(insertion_points, self, stmt_insertion_points)
        add_expression_region_points(points_to_graph, insertion_points, self, self.value, before_tbl, live_tbl)
        return before_tbl

    def desugar(self, scope):
        if isinstance(self.target, Identifier) and "@" in self.target.name:
            return FieldAssignment(self.info, self.target, self.value)
        if isinstance(self.target, Identifier) and isinstance(self.value, IntegerLiteral):
            self.value.fit(scope.type_table.get(self.target.name))
        typ = self.value.exprtype(scope)
        self.ensure_value_type(typ)
        if isinstance(self.target, MethodCall):
            return CallAssignment(self.info, self.target, self.value)
        if isinstance(self.target, TupleLiteral):
            if isinstance(typ, FatPtr):
                return DestructurePairAssignment(self.info, self.target, self.value)
            return DestructureAssignment(self.info, self.target, self.value)
        in_symbol_table = self.target.name in scope.symbol_table
        should_reassign = in_symbol_table and scope.subtype(typ,scope.type_table[self.target.name])
        if should_reassign:
            return Reassignment(self.info, self.target, self.value)
        if isinstance(self.value, Identifier) or isinstance(typ, (FatPtr, Buffer, Coroutine, Coro)):
            return Reference(self.info, self.target, self.value)
        return SimpleAssignment(self.info, self.target, self.value)

    def ensure_value_type(self, value_type):
        if value_type and value_type != llvm.LLVMVoidType(): return
        raise Exception(f"{self.info}: Assignment impossible: right hand side expression has no value.")

    def add_reference_facts(self, scope, typ):
        targets = type_region_param_names(scope, self.target.info.id, typ)
        values = type_region_param_names(scope, self.value.info.id, typ)
        for target, value in zip(targets, values):
            scope.points_to_facts.add((target, "==", value), Condition.references(typ))

    def codegen(self, scope):
        if not self.desugared:
            self.desugared = self.desugar(scope)
        result = self.desugared.codegen(scope)
        if isinstance(self.target, Identifier): scope.commit_local(self.target.name)
        return result

    def basic_typeflow(self, scope):
        value_type = self.value.exprtype(scope)
        self.ensure_value_type(value_type)
        if isinstance(self.target, Identifier):
            self.target.info = NodeInfo(scope.local_root(self.target.name), self.target.info.filepath, self.target.info.line_number)
        if not is_value_type(value_type): self.add_reference_facts(scope, value_type)
        if(not isinstance(self.target, Identifier)):
            raise Exception(f"{self.info}: lhs in assignment is not an identifier!")
        if self.target.name in scope.handlers:
            raise NotImplementedError(f"{self.info}: Assignment to a handler channel is not implemented yet.")
        if self.target.name == "cont" and scope.cont_root == "cont":
            raise Exception(f"{self.info}: cont is reserved for the continuation region in effectful functions.")
        for body in scope.handler_scopes():
            handler = body.handler_scope
            if handler is scope.shadow_scope(self.target.name): break
            if self.target.name not in handler.outer_names: break
            previous = handler.assignments.get(self.target.name, Nothing())
            handler.assignments[self.target.name] = scope.simplify(Union.from_list([previous, value_type]))
        if self.target.name == "self":
            raise Exception(f"{self.info}: Cannot assign to self.")
        if self.target.name[0].isupper():
            raise Exception(f"{self.info}: Variables should not be capitalized.")
        scope.type_table[self.target.name] = value_type

    def typeflow(self, scope):
        if self.desugared: return self.desugared.typeflow(scope)
        self.desugared = self.desugar(scope)
        return self.desugared.typeflow(scope)

@dataclass
class SimpleAssignment(Assignment):

    def codegen(self, scope):
        typ = self.value.exprtype(scope)
        scope.insert_region_creations(self)
        new_val = self.value.codegen(scope)
        scope.symbol_table[self.target.name] = new_val
        scope.type_table[self.target.name] = typ
        scope.define_source(self.target.name, self.target.info.id)
        scope.insert_region_removals(self)

    def typeflow(self, scope):
        self.basic_typeflow(scope)

@dataclass
class DestructureAssignment(Assignment):

    def codegen(self, scope):
        self.desugared.codegen(scope)

    def assignments(self, scope, tupl, value_type):
        result = []
        for i, t in enumerate(value_type.types.data):
            lhs = self.target.elems[i]
            int_literal = IntegerLiteral(NodeInfo.from_info(self.info, f"literal_{i}"), i, 32)
            rhs = TupleIndexation(NodeInfo.from_info(self.info, f"index_{i}"), tupl, "_index", [int_literal])
            assign = Assignment(NodeInfo.from_info(self.info, f"assign_{i}"), lhs, rhs)
            result.append(assign)
        return result

    def typeflow(self, scope):
        value_type = self.value.exprtype(scope)
        tupl = Identifier(self.info, self.info.id + "_lhs_tuple")
        assign = Assignment(self.info, tupl, self.value)
        self.desugared = BlockNode(self.info, [assign, *self.assignments(scope, tupl, value_type)])
        self.desugared.typeflow(scope)

@dataclass
class DestructurePairAssignment(DestructureAssignment):

    # Special case where the rhs of a destructuring assignment is a Pair
    
    def assignments(self, scope, tupl, value_type):
        first = MethodCall(NodeInfo.from_info(self.info, "first_call"), tupl, "first", [])
        second = MethodCall(NodeInfo.from_info(self.info, "second_call"), tupl, "second", [])
        first_assign = Assignment(NodeInfo.from_info(self.info, f"assign_first"), self.target.elems[0], first)
        second_assign = Assignment(NodeInfo.from_info(self.info, f"assign_second"), self.target.elems[1], second)
        return [first_assign, second_assign]

    def typeflow(self, scope):
        value_type = self.value.exprtype(scope)
        if value_type.cls.data != "Pair":
            raise Exception(f"{self.info}: rhs of destructuring assignment should be a tuple or Pair, not {value_type}")
        if len(self.target.elems) != 2:
            raise Exception(f"Can only destructure a {value_type} instance into two identifiers, not {len(self.target.elems)}")
        super().typeflow(scope)

@dataclass
class Reference(Assignment):

    def codegen(self, scope):
        scope.insert_region_creations(self)
        typ = self.value.exprtype(scope)
        new_val = self.value.codegen(scope)
        refer_op = ReferOp.create(operands=[new_val], attributes={"typ":typ.base_typ()}, result_types=[typ])
        scope.region.last_block.add_op(refer_op)
        new_val = refer_op.results[0]
        scope.symbol_table[self.target.name] = new_val
        scope.type_table[self.target.name] = typ
        scope.define_source(self.target.name, self.target.info.id)
        scope.insert_region_removals(self)

    def typeflow(self, scope):
        self.basic_typeflow(scope)

@dataclass
class Reassignment(Assignment):

    def codegen(self, scope):
        scope.insert_region_creations(self)
        typ = self.value.exprtype(scope)
        new_val = self.value.codegen(scope)
        old_typ = scope.type_table[self.target.name]
        cast = scope.cast(new_val, typ, old_typ)
        assign = AssignOp.make(scope.symbol_table[self.target.name], cast.results[0], old_typ)
        scope.region.last_block.add_ops([cast, assign])
        scope.define_source(self.target.name, self.target.info.id)
        scope.insert_region_removals(self)

    def typeflow(self, scope):
        self.basic_typeflow(scope)

@dataclass
class FieldAssignment(Assignment):

    def codegen(self, scope):
        scope.insert_region_creations(self)
        typ = self.value.exprtype(scope)
        new_val = self.value.codegen(scope)
        self.store(scope, self.info, self.target.name, new_val, typ)
        field = next(field for field in scope.cls.fields() if field.declaration.name == self.target.name)
        scope.type_table[self.target.name] = typ if scope.subtype(typ, field.type()) else field.type()
        scope.insert_region_removals(self)

    @staticmethod
    def store(scope, info, name, new_val, typ):
        field = next(field for field in scope.cls.fields() if field.declaration.name == name)
        field_type = field.type()
        original_type = field.declaration.type(scope.type_env)
        offset = IntegerAttr.from_int_and_width(field.offset, IntegerType(64))
        vtable_bytes = IntegerAttr.from_int_and_width(scope.cls.vtable_size() * 8, 32)
        attr_dict = {"offset":offset, "vtable_bytes":vtable_bytes, "original_type":original_type.base_typ()}
        members = field_type.types.data if isinstance(field_type, Union) else ()
        fat_ptr_union = any(isinstance(member, (FatPtr, TypeParameter, Coro)) for member in members)
        fat_ptr_union = fat_ptr_union and all(isinstance(member, (FatPtr, TypeParameter, Coro, Nil)) for member in members)
        needs_nil_region = typ == Nil() and fat_ptr_union
        needs_field_region = nullable_fatptr(field_type) and isinstance(typ, Union)
        needs_region = needs_nil_region or needs_field_region
        region = scope.region_operand(normalize_constraint_name(name)) if needs_region else None
        if needs_region and not region: raise Exception(f"{info}: Could not find region handle for {name}.")
        if not scope.subtype(typ, field_type):
            converted = scope.cast(new_val, typ, field_type, region)
            scope.region.last_block.add_op(converted)
            new_val, typ = converted.results[0], field_type
        cast = scope.cast(new_val, typ, original_type, region)
        scope.region.last_block.add_op(cast)
        value = cast.results[0]
        if needs_field_region:
            tagged = WithRegionOp.make(value, region)
            scope.region.last_block.add_op(tagged)
            value = tagged.results[0]
        operands = [scope.symbol_table["self"], value]
        set_field = SetFieldOp.create(operands=operands, attributes=attr_dict)
        scope.region.last_block.add_op(set_field)
        scope.define_source(name)

    def typeflow(self, scope):
        field = next(iter(field for field in scope.cls.fields() if field.declaration.name == self.target.name), None)
        if not field:
            raise Exception(f"{self.info}: field {self.target.name} not in class {scope.cls.name}!")
        field.check_write(scope, self.info)
        declared_type = field.type()
        self.value.bind_type(scope, declared_type)
        typ = self.value.exprtype(scope)
        self.ensure_value_type(typ)
        if not scope.convertible(typ, declared_type):
            if typ != Integer(32) or declared_type not in [Float(), Integer(64)]:
                raise Exception(f"{self.info}: cannot assign to field {self.target.name}: {typ} is not a subtype of {declared_type}")
        if not is_value_type(typ): self.add_reference_facts(scope, typ)
        self.target.typeflow(scope)
        scope.type_table[self.target.name] = typ if scope.subtype(typ, declared_type) else declared_type

@dataclass
class CallAssignment(Assignment):

    def codegen(self, scope):
        scope.insert_region_creations(self)
        typ = self.value.exprtype(scope)
        new_val = self.value.codegen(scope)
        target_type = self.target.exprtype(scope)
        cast = scope.cast(new_val, typ, target_type)
        assign = AssignOp.make(self.target.codegen(scope), cast.results[0], target_type)
        scope.region.last_block.add_ops([cast, assign])
        scope.insert_region_removals(self)

    def typeflow(self, scope):
        typ = self.value.exprtype(scope)
        self.target.typeflow(scope)
        return

@dataclass
class Branch(Statement):

    def cast_mutated_vars(self, scope, exit):
        for key, old_var in scope.symbol_table.items():
            if "@" in key: continue
            local_var = exit.symbols_snapshot[key]
            if local_var == old_var: continue
            local_type = exit.types_snapshot[key]
            if local_type == Nothing(): continue
            old_type = scope.type_table[key]
            #print(f"inserting cast and assign ({local_type} -> {old_type}) for {key}")
            cast = scope.cast(local_var, local_type, old_type)
            assign = AssignOp.make(old_var, cast.results[0], old_type)
            exit.insert_ops([cast, assign])

    def merge_scope_types(self, main_scope, branch_scopes):
        # Declared fields survive branch scopes; newly introduced local variables do not.
        common = set.intersection(*(set(scope.type_table) for scope in branch_scopes))
        fields = {name for name in common if name.startswith("@")}
        names = (*main_scope.type_table, *sorted(fields - main_scope.type_table.keys()))
        for key in names:
            all_types = [scope.type_table[key] for scope in branch_scopes]
            new_typ = main_scope.simplify(Union.from_list(all_types))
            #print(f"{self.info}: merged {key} from {all_types} to {new_typ}")
            main_scope.type_table[key] = new_typ
        self.merge_scope_pointsto(main_scope, branch_scopes)

    def merge_scopes(self, main_scope, branch_scopes):
        for key, value in main_scope.type_table.items():
            if "@" in key: continue
            all_types = [scope.type_table[key] for scope in branch_scopes]
            new_typ = main_scope.simplify(Union.from_list(all_types))
            #print(f"{self.info}: merged {key} from {all_types} to {new_typ}")
            if new_typ == value: continue
            if new_typ == Nothing(): continue
            cast = main_scope.cast(main_scope.symbol_table[key], value, new_typ)
            main_scope.symbol_table[key] = cast.results[0]
            main_scope.type_table[key] = new_typ
            main_scope.region.last_block.add_op(cast)
        self.merge_scope_pointsto(main_scope, branch_scopes)
        removed = set.intersection(*(scope.removed_regions for scope in branch_scopes))
        main_scope.created_regions.update(dict.fromkeys(removed))
        main_scope.region_cells.update(dict.fromkeys(removed))
        main_scope.removed_regions.update(removed)
        main_scope.dead_sources = set.union(*(scope.dead_sources for scope in branch_scopes))

    def merge_scope_pointsto(self, main_scope, branch_scopes):
        main_scope.points_to_facts = main_scope.points_to_facts.union(*(scope.points_to_facts for scope in branch_scopes))
        main_scope.required_region_names = main_scope.required_region_names.union(*(scope.required_region_names for scope in branch_scopes))

@dataclass
class ConditionalBranch(Branch):
    condition: Expression

    def narrow_true(self, scope):
        self.condition.narrow_true(scope, codegen=True)

    def narrow_false(self, scope):
        self.condition.narrow_false(scope, codegen=True)

@dataclass
class IfStatement(ConditionalBranch):
    then_block: BlockNode
    else_block: Optional[BlockNode]

    def flow(self) -> Flow:
        alternative = self.else_block.flow() if self.else_block else Flow.NEXT
        return self.then_block.flow() | alternative

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        before_then = self.then_block.liveness(live_tbl, points_to_graph, insertion_points)
        live_before_then = {k:v for k,v in before_then.items() if v}
        before_else = {k:v for k,v in live_tbl.items() if v}
        live_before_else = {k:v for k,v in live_tbl.items() if v}
        if self.else_block:
            before_else = self.else_block.liveness(live_tbl, points_to_graph, insertion_points)
            live_before_else = {k:v for k,v in before_else.items() if v}
        
        before_tbl = before_then | before_else | live_before_then | live_before_else | {id:True for id in self.condition.used_ids}
        points_to_graph.region_insertion_points(self, before_tbl, live_tbl)
        before_regions = points_to_graph.region_liveness(before_tbl)
        after_regions = points_to_graph.region_liveness(live_tbl)
        dying_regions = {name for name, live in before_regions.items() if live and not after_regions.get(name, False)}
        add_expression_region_points(points_to_graph, insertion_points, self, self.condition, before_tbl, live_tbl)
        key = insertion_key(self)
        expression_points = insertion_points.get(key, [])
        # A returning branch must still release temporaries created by the condition.
        dying_regions.update(point.reg_name for point in expression_points if point.op == RemoveRegionOp)
        insertion_points[key] = [point for point in expression_points if point.op != RemoveRegionOp]
        implicit_else = BlockNode(NodeInfo.from_info(self.info, "implicit_else"), [])
        for block, branch_tbl in (
            (self.then_block, before_then),
            (self.else_block or implicit_else, before_else),
        ):
            branch_regions = points_to_graph.region_liveness(branch_tbl)
            points = [InsertionPoint(block, RemoveRegionOp, name) for name in sorted(dying_regions) if not branch_regions.get(name, False)]
            add_insertion_points(insertion_points, block, points)
        return before_tbl 

    def codegen(self, scope):
        scope.insert_region_creations(self)

        bool_condition = self.condition.codegen(scope)
        unwrap = UnwrapOp.create(operands=[bool_condition], result_types=[IntegerType(1)])
        scope.region.last_block.add_op(unwrap)
        branch_blocks = [self.then_block] if (not self.else_block) else [self.then_block, self.else_block]
        
        branch_scopes = [Scope(scope) for block in branch_blocks]
        alternate_scope = branch_scopes[1] if self.else_block else Scope(scope)
        route_scopes = [branch_scopes[0], alternate_scope, scope]

        self.condition.narrow_true(branch_scopes[0])
        self.condition.narrow_false(alternate_scope)

        # This preliminary pass must not add type-only exits to the generated loop.
        for b_block, b_scope in zip(branch_blocks, branch_scopes):
            b_scope.exits = []
            b_block.typeflow(b_scope)

        # allocate and initialize variables whose types morph during the branching
        
        self.merge_scopes(scope, route_scopes)

        branch_scopes = [Scope(scope) for block in branch_blocks]
        alternate_scope = branch_scopes[1] if self.else_block else Scope(scope)
        route_scopes = [branch_scopes[0], alternate_scope]

        self.narrow_true(branch_scopes[0])
        self.narrow_false(alternate_scope)

        for b_scope, b_block in zip(branch_scopes, branch_blocks):
            b_scope.insert_region_removals(b_block)
            b_block.codegen(b_scope)

        has_implicit_else = False
        if not self.else_block:
            implicit_else = BlockNode(NodeInfo.from_info(self.info, "implicit_else"), [])
            last_op = alternate_scope.region.last_block.last_op
            alternate_scope.insert_region_removals(implicit_else)
            has_implicit_else = alternate_scope.region.last_block.last_op is not last_op

        main_exits = [ScopeExit(b_scope, False) for b_scope in branch_scopes]

        # at end of branch, store variables to space allocated for them prior to branch
        for exit in main_exits: self.cast_mutated_vars(scope, exit)
        
        branch_regions = [b_scope.region for b_scope in branch_scopes]
        if has_implicit_else: branch_regions.append(alternate_scope.region)
        if_op = IfOp.create(operands=[unwrap.results[0]], regions=branch_regions)
        scope.region.last_block.add_op(if_op)
        self.merge_scopes(scope, route_scopes)

        scope.insert_region_removals(self)

    def typeflow(self, scope):
        self.condition = boolean_operand(scope, self.condition, "condition of if-statement")
        branch_blocks = [self.then_block] if (not self.else_block) else [self.then_block, self.else_block]
        
        branch_scopes = [Scope(scope) for block in branch_blocks]
        alternate_scope = branch_scopes[1] if self.else_block else Scope(scope)

        self.condition.narrow_true(branch_scopes[0])
        self.condition.narrow_false(alternate_scope)

        if Nothing() in branch_scopes[0].type_table.values():
            offender = next((k,v) for k,v in branch_scopes[0].type_table.items() if v == Nothing())
            debug_print(offender[0])
            debug_print(offender[1])
            reason = f"would be impossible to enter 'then' branch of if-statement because {offender[0]} has type Nothing"
            raise Exception(f"{self.info}: {reason}")
            return

        for (b_block, b_scope) in zip(branch_blocks, branch_scopes): b_block.typeflow(b_scope)

        route_scopes = [branch_scopes[0], alternate_scope]

        self.merge_scope_types(scope, route_scopes)

@dataclass
class ResourceExit(ExpressionStatement):
    record: SSAValue | None = field(default=None, init=False)

    def codegen(self, scope):
        scope.region.last_block.add_op(llvm.CallOp("ResourceLeave", self.record))
        scope.insert_region_removals(self)


@dataclass
class WithScope(Statement):
    name: str
    typ: TypeAttribute | None
    value: Expression
    body: BlockNode
    assignment: Assignment = field(init=False)
    prefix: BlockNode = field(init=False)
    release: ResourceExit = field(init=False)

    def flow(self) -> Flow:
        return self.body.flow()

    @property
    def resource(self):
        return self.info.id + "_resource"

    def typeflow(self, scope):
        value_type = self.value.exprtype(scope)
        typ = scope.type_env.validated_type(self.info, self.typ) if self.typ is not None else value_type
        if not scope.subtype(value_type, typ):
            raise Exception(f"{self.info}: Resource has type {value_type}; {typ} is required.")
        value = As(NodeInfo.from_info(self.info, "cast"), self.value, typ) if self.typ is not None else self.value
        saved = Scope(scope)
        resource = Identifier(self.info, self.resource)
        self.assignment = Assignment(NodeInfo.from_info(self.info, "resource"), resource, value)
        self.assignment.typeflow(scope)
        acquire = MethodCall(NodeInfo.from_info(self.info, "acquire"), resource, "acquire", [])
        binding = Assignment(NodeInfo.from_info(self.info, "binding"), Identifier(self.info, self.name), resource)
        self.prefix = BlockNode(self.info, [ExpressionStatement(acquire.info, acquire), binding])
        scope.shadows[self.name] = ScopedName(self.info.id + "_binding_" + self.name, scope.handler_scope)
        scope.type_table.pop(self.name, None)
        scope.symbol_table.pop(self.name, None)
        self.prefix.typeflow(scope)
        release = MethodCall(NodeInfo.from_info(self.info, "release"), resource, "release", [])
        self.release = ResourceExit(release.info, release)
        self.release.result_type = release.exprtype(scope)
        defaults = Scope(scope)
        defaults.type_table = {}
        defaults.receive_handlers(default_uses(self.info))
        defaults.require_handlers(self.info, release.handler_types, " in the default handler contract for release")
        scope.resources.add(self.resource)
        self.body.typeflow(scope)
        scope.resources.remove(self.resource)
        self.restore(scope, saved)

    def restore(self, scope, saved):
        scope.restore_locals(saved.type_table, saved.symbol_table, (self.name,))
        scope.shadows = saved.shadows

    def liveness(self, live_tbl, graph, points):
        before = self.release.liveness(live_tbl, graph, points)
        before = self.body.liveness(before, graph, points)
        before = self.prefix.liveness(before, graph, points)
        return self.assignment.liveness(before, graph, points)

    def make_record(self, scope):
        scope.insert_region_creations(self.release)
        typ = scope.type_table[self.resource]
        # The record keeps the value, not a pointer to its original stack-local slot.
        value = UnwrapOp.create(operands=[scope.symbol_table[self.resource]], result_types=[typ.base_typ()])
        scope.region.last_block.add_op(value)
        cleanup = Scope(scope)
        # Cleanup outlives the creator's locals; retrieve regions from its captured resource.
        cleanup.region_signature = None
        cleanup.type_table = {self.resource:typ}
        cleanup.symbol_table = {}
        cleanup.region_values = {}
        cleanup.receive_handlers(default_uses(self.info))
        root = self.release.expr.cont_region
        cleanup.handlers = {name:Handler(handler.typ, handler.root, root) for name, handler in cleanup.handlers.items()}
        cleanup.cont_root = root
        inputs = input_paths(scope.type_env, {"self":(self.resource, typ)})
        outputs = tuple(dict.fromkeys((*self.release.expr.output_region_ids, *inputs)))
        outputs = tuple(name for name in outputs if name != root) + ((root,) if root in outputs else ())
        cleanup.receive_output_regions(outputs, root)
        for name in outputs:
            for alias in cleanup.region_aliases(name): cleanup.created_regions.pop(alias, None)
        local = WrapOp.make(value.results[0], typ)
        cleanup.region.last_block.add_op(local)
        cleanup.symbol_table[self.resource] = local.results[0]
        self.release.expr.codegen(cleanup)
        absent = llvm.ZeroOp.create(result_types=[EffectLayout.pointer])
        scope.region.last_block.add_op(absent)
        unused = {name:absent.results[0] for name in DEFAULT_HANDLERS if name not in self.release.expr.handler_types}
        frame = scope.make_handler_frame(DEFAULT_HANDLERS, unused)
        count = len(outputs) - int(root in outputs)
        attrs = {"func_name":StringAttr("_release_" + self.info.id), "outputs":IntegerAttr.from_int_and_width(count, 32)}
        attrs["continuation"] = IntegerAttr.from_int_and_width(-1, 32)
        types = [EffectLayout.pointer] * 2
        operands = [frame, value.results[0]]
        record = ResourceOp.create(operands=operands, attributes=attrs, regions=[cleanup.region], result_types=types)
        scope.resource_slots[self.resource] = record.capture
        regions = RegionCall(self.info.id, None, tuple(name for name in outputs if name != root), required=True)
        output = scope.set_output_region_frame(self.info, outputs, continuation=root, call=regions)
        scope.region.last_block.add_op(record)
        scope.restore_output_region_frame(output)
        return record.results[0]

    def codegen(self, scope):
        saved = Scope(scope)
        self.assignment.codegen(scope)
        scope.shadows[self.name] = ScopedName(self.info.id + "_binding_" + self.name, scope.handler_scope)
        scope.type_table.pop(self.name, None)
        scope.symbol_table.pop(self.name, None)
        self.prefix.codegen(scope)
        self.release.record = self.make_record(scope)
        scope.resources.add(self.resource)
        first_exit, first_return = len(scope.exits), len(scope.returns)
        self.body.codegen(scope)
        scope.resources.remove(self.resource)
        del scope.resource_slots[self.resource]
        previous = scope.region.last_block.last_op
        self.release.codegen(scope)
        operations = list(scope.region.last_block.ops)
        cleanup_ops = operations[operations.index(previous) + 1:]
        for exit in [*scope.exits[first_exit:], *scope.returns[first_return:]]:
            exit.restore(self.name, saved)
            mapping = {}
            copies = [op.clone(mapping) for op in cleanup_ops]
            if isinstance(exit.last_op, ReturnOp): exit.insert_ops(copies)
            else: exit.cleanup.extend(copies)
        self.restore(scope, saved)


@dataclass
class HandlerBinding(Node):
    name: str
    value: Expression
    contexts: set[str] = field(default_factory=set, init=False)
    bucket_only: bool = field(default=False, init=False)
    escapes: bool = field(default=False, init=False)

    def resolve(self, scope):
        typ = self.value.exprtype(scope)
        expected = scope.handlers.get(self.name)
        if expected and not scope.subtype(typ, expected.typ):
            self.value = Into(NodeInfo.from_info(self.value.info, "handler"), self.value, expected.typ)
            typ = self.value.exprtype(scope)
        return typ

    def finish_typeflow(self, scope):
        handler = scope.handlers[self.name]
        self.bucket_only = not handler.captures and bool(scope.captures.roots)
        if not self.bucket_only: return
        # Other handlers can snapshot even a nonresuming root's mutable cleanup head.
        handler.captures.add(handler.continuation)
        scope.points_to_facts.add((handler.continuation, "==", handler.continuation))
        for root in scope.captures.roots: scope.captures.inputs[root].add(handler.continuation)


def scoped_continuations(scope, typ):
    if not isinstance(typ, FatPtr): return False
    for behavior in scope.get_class(None, typ).instance_behaviors():
        params = behavior.broad_param_types()
        if not params: continue
        tail = scope.simplify(params[-1])
        choices = tail.types if isinstance(tail, Union) else (tail,)
        if not any(isinstance(value, Coro) for value in choices): continue
        if behavior.constraints().relates(str(len(params) - 1)): return False
    return True


@dataclass
class HandlerEntry:
    definition: HandlerBinding
    value: SSAValue
    snapshot: SSAValue
    typ: TypeAttribute
    binding: SSAValue
    links: SSAValue
    bucket: SSAValue
    cell: SSAValue

    def enter(self, scope, parent, context, empty, rooted):
        scratch, bucket = empty, self.bucket
        resumable = self.definition.contexts and not self.definition.bucket_only
        local = resumable and (rooted or scoped_continuations(scope, self.typ))
        if local:
            record = AllocateOp.make(CoroLayout.active)
            scope.region.last_block.add_op(record)
            scratch = record.results[0]
        if local and not rooted:
            head = llvm.CallOp("RegionBucket", empty, self.cell, return_type=EffectLayout.pointer)
            scope.region.last_block.add_op(head)
            bucket = head.results[0]
        args = [self.binding, self.value, parent, context, scratch, bucket, self.cell, self.links]
        name = "EffectEnterRoot" if rooted else "EffectEnter"
        return llvm.CallOp(name, *args, return_type=EffectLayout.installation)

    def prepare(self, scope, parent, context, previous):
        args = [self.binding, self.value, parent, context, self.bucket, self.cell, self.links, previous]
        scope.region.last_block.add_op(llvm.CallOp("EffectPrepareGroup", *args))


@dataclass
class HandleScope(Branch):
    body: BlockNode
    bindings: list[HandlerBinding]
    outer_names: set[str] = field(default_factory=set, init=False)
    assignments: dict[str, TypeAttribute] = field(default_factory=dict, init=False)
    live_outer: set[str] = field(default_factory=set, init=False)
    body_removals: set[str] = field(default_factory=set, init=False)
    creates_regions: bool = field(default=False, init=False)
    contexts: set[str] = field(default_factory=set, init=False)
    terminal: bool = field(default=False, init=False)
    rooted: bool = field(default=False, init=False)
    handler_type: TypeAttribute | None = field(default=None, init=False)

    def flow(self) -> Flow:
        # An abort can return control just beyond the handler installation.
        return Flow.NEXT | self.body.flow()

    @property
    def names(self):
        return [binding.name for binding in self.bindings]

    def body_scope(self, scope):
        types = [binding.resolve(scope) for binding in self.bindings]
        inner = Scope(scope)
        inner.captures = Captures()
        inner.handler_scope = self
        for binding, value_type in zip(self.bindings, types):
            typ = scope.simplify(self.handler_type) if self.handler_type is not None else value_type
            root = binding.info.id + "_cont"
            parent = scope.handlers.get(binding.name)
            handler = LocalHandler(typ, binding.value.info.id, root, value_type=value_type, parent=parent, rooted=self.rooted)
            inner.handlers[binding.name] = handler
            related = parent and not is_value_type(typ) and not is_value_type(parent.typ)
            if related: inner.points_to_facts.add((binding.value.info.id, "<", parent.root))
            inner.handler_bindings.pop(binding.name, None)
            inner.symbol_table.pop(binding.name, None)
            inner.type_table[binding.name] = typ
        if any(inner.handlers[name].can_capture(scope.type_env) for name in self.names):
            # A resumed continuation cannot jump to a loop outside its delimiter.
            inner.wile = None
            inner.exits = []
        return inner

    def typeflow(self, scope):
        self.outer_names = set(scope.type_table)
        inner = self.typeflow_body(scope)
        self.contexts = set()
        for binding in self.bindings:
            handler = inner.handlers[binding.name]
            handler.bind_regions(inner, handler.views, handler.continuation, binding.name)
            binding.contexts = handler.captures.copy()
            self.contexts.update(binding.contexts)
        scope.captures.update(inner.captures)
        self.merge_scope_types(scope, [scope, inner])

    def typeflow_body(self, scope):
        inner = self.body_scope(scope)
        first_exit = len(inner.exits)
        self.body.typeflow(inner)
        for binding in self.bindings:
            binding.finish_typeflow(inner)
            for exit in inner.exits[first_exit:]: exit.restore(binding.name, scope)
        for name, typ in self.assignments.items():
            inner.type_table[name] = scope.simplify(Union.from_list([scope.type_table[name], typ]))
        return inner

    def liveness(self, live_tbl, graph, points):
        graph.context_handles.update(self.contexts)
        values = {binding.value.info.id for binding in self.bindings}
        self.live_outer = {name for name in self.outer_names if live_tbl.get(name, False) and name not in values}
        live_inside = live_tbl | dict.fromkeys(values, True) | dict.fromkeys(self.contexts, True)
        body_points = {}
        before = self.body.liveness(live_inside, graph, body_points)
        end_regions = graph.region_liveness(live_inside)
        creations = {point.reg_name for additions in body_points.values() for point in additions if point.op == CreateRegionOp}
        shared = {name for name in creations if end_regions.get(name, False)}
        removals = (point for additions in body_points.values() for point in additions if point.op == RemoveRegionOp)
        self.body_removals = {point.reg_name for point in removals}
        used = set().union(*(binding.value.used_ids for binding in self.bindings))
        before |= dict.fromkeys(values, False) | dict.fromkeys(used, True)
        scope_points = graph.region_insertion_points(self, before, live_tbl)
        exit_removals = {point.reg_name for point in scope_points if point.op == RemoveRegionOp}
        shared |= creations & self.body_removals & exit_removals
        after_regions = graph.region_liveness(live_tbl)
        contexts = graph.region_names_for(self.contexts)
        scoped = {name for name in shared if name not in contexts and not after_regions.get(name, False)}
        shared -= scoped
        # Destinations that die with this installation belong to its cleanup bucket.
        scope_points = [point for point in scope_points if point.op != RemoveRegionOp or point.reg_name not in scoped]
        self.creates_regions = bool(creations - shared)
        for additions in body_points.values():
            local = [point for point in additions if point.op != CreateRegionOp or point.reg_name not in shared]
            if local: add_insertion_points(points, local[0].stmt, local)
        # Only the cell moves out of the body; the allocating expression still materializes its region.
        cells = [InsertionPoint(self, CreateRegionOp, name, deferred=True) for name in sorted(shared)]
        add_insertion_points(points, self, cells)
        add_insertion_points(points, self, scope_points)
        held = live_tbl | dict.fromkeys(used, True)
        retained = graph.region_liveness(held)
        for binding in self.bindings:
            roots = graph.region_names_for(binding.contexts)
            binding.escapes = not binding.bucket_only and any(retained.get(root, False) for root in roots)
        for root in graph.region_names_for(self.contexts):
            if graph.has_live_source(root, held): continue
            graph.created_region_names.add(root)
            additions = created_region_points(self, root, retained.get(root, False), deferred=True)
            add_insertion_points(points, self, additions)
        before = {name:live for name, live in before.items() if name not in self.contexts or live_tbl.get(name, False)}
        for binding in self.bindings: add_expression_region_points(graph, points, self, binding.value, before, live_tbl)
        return before

    def make_entry(self, scope, definition):
        value = definition.value.codegen(scope)
        typ = definition.value.exprtype(scope)
        snapshot = UnwrapOp.create(operands=[value], result_types=[typ.base_typ()])
        stored = AllocateOp.make(typ.base_typ())
        size = llvm.ConstantOp(IntegerAttr.from_int_and_width(-1, 64), IntegerType(64))
        start = llvm.CallIntrinsicOp("llvm.lifetime.start.p0", [[size.results[0], stored.results[0]]], [])
        start.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [2, 0])
        start.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
        copy = CopyHandlerOp.create(operands=[value, stored.results[0]], attributes={"typ":typ.base_typ()})
        scope.region.last_block.add_ops([snapshot, stored, size, start, copy])
        binding = AllocateOp.make(EffectLayout.binding)
        links = AllocateOp.make(RegionStorage.boundary)
        bucket = AllocateOp.make(EffectLayout.pointer)
        storage = llvm.ZeroOp.create(result_types=[EffectLayout.pointer])
        scope.region.last_block.add_op(storage)
        cell = storage.results[0]
        if definition.contexts:
            regions = {scope.region_mapping.get(name, name) for name in definition.contexts}
            message = "Handler scopes with distinct continuation regions are not integrated yet."
            if len(regions) != 1: raise NotImplementedError(f"{definition.info}: {message}")
            root = regions.pop()
            scope.region_operand(root)
            cell = scope.output_region_frame_operand(self.info, root)
            if not self.rooted: bucket = llvm.ZeroOp.create(result_types=[EffectLayout.pointer])
        if definition.bucket_only and not self.rooted:
            bucket = llvm.CallOp("RegionBucket", storage.results[0], cell, return_type=EffectLayout.pointer)
        if definition.bucket_only: cell = storage.results[0]
        scope.region.last_block.add_ops([binding, links, bucket])
        if isinstance(bucket, AllocateOp): scope.region.last_block.add_op(llvm.StoreOp(storage.results[0], bucket.results[0]))
        slots = [op.results[0] for op in (binding, links, bucket)]
        return HandlerEntry(definition, stored.results[0], snapshot.results[0], typ, *slots, cell)

    def finish_group(self, scope, entries, initial):
        target = llvm.CallOp("EffectGroupTarget", entries[-1].binding, initial, return_type=EffectLayout.pointer)
        address = llvm.PtrToIntOp(target.results[0])
        active = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1))
        scope.region.last_block.add_ops([target, address, active])
        for entry in reversed(entries):
            binding = llvm.PtrToIntOp(entry.binding)
            selected = arith.Cmpi(binding.results[0], address.results[0], "eq")
            active = llvm.OrOp(active.results[0], selected.results[0])
            finish = llvm.CallOp("EffectFinishShared", entry.binding)
            branch = IfOp.create(operands=[active.results[0]], regions=[Region(Block([finish]))])
            scope.region.last_block.add_ops([binding, selected, active, branch])

    def enter_handlers(self, scope, handlers, entries):
        null = llvm.ZeroOp.create(result_types=[EffectLayout.pointer])
        scope.region.last_block.add_op(null)
        empty = null.results[0]
        parents = [scope.handler_binding(name) if name in scope.handlers else empty for name in self.names]
        context = empty
        if not self.terminal:
            point = AllocateOp.make(CoroLayout.context)
            scope.region.last_block.add_op(point)
            context = point.results[0]
        if len(entries) == 1: return entries[0].enter(scope, parents[0], context, empty, self.rooted)
        previous = empty
        for entry, parent in zip(entries, parents):
            entry.prepare(scope, parent, context, previous)
            previous = entry.links
        replacements = {entry.definition.name:entry.binding for entry in entries}
        frame = scope.make_handler_frame(handlers, replacements)
        return llvm.CallOp("EffectBegin", context, previous, frame, return_type=EffectLayout.installation)

    def codegen(self, scope):
        if self.terminal:
            boundary = AllocateOp.make(RegionStorage.boundary)
            head = AllocateOp.make(EffectLayout.pointer)
            enter = llvm.CallOp("EnterRegionBoundary", boundary.results[0], head.results[0], return_type=EffectLayout.pointer)
            scope.region.last_block.add_ops([boundary, head, enter])
        scope.insert_region_creations(self)
        removals = {point.reg_name for point in scope.region_points(self, RemoveRegionOp)}
        shared = (removals & self.body_removals) - scope.removed_regions
        # Body-side removal must be visible when a later transfer jumps straight to the scope exit.
        for root in sorted(shared):
            cell = scope.region_cell(root)
            if cell and not cell.transient: continue
            handle = scope.region_operand(root, False)
            # Conservative edges can mention a region constructed later. Its removal is a no-op here too.
            if not handle: shared.remove(root)
            else: scope.create_region_cell(root, handle)
        original_types = {name:scope.type_table[name] for name in self.assignments}
        original_values = {name:scope.symbol_table[name] for name in self.assignments}
        inner = self.typeflow_body(scope)
        self.merge_scopes(scope, [scope, inner])
        entries = [self.make_entry(scope, definition) for definition in self.bindings]
        first = entries[0]
        for name in scope.output_region_slots: scope.region_cell(name)
        pending = (cell for name, cell in scope.region_cells.items() if not scope.created_regions.get(name))
        cells = {cell for cell in pending if cell and not cell.transient}
        cells.update(scope.region_cell(root) for root in shared)
        entry = self.enter_handlers(scope, inner.handlers, entries)
        indices = [DenseArrayBase.from_list(IntegerType(64), [i]) for i in range(4)]
        parts = [llvm.ExtractValueOp(index, entry.results[0], typ) for index, typ in zip(indices, EffectLayout.installation.types)]
        initial, *previous = parts
        scope.region.last_block.add_ops([entry, *parts])
        # Installation materializes these destinations; later calls need not expose their cleanup cells.
        for installed in entries:
            definition = installed.definition
            if not definition.contexts or definition.bucket_only: continue
            owner = llvm.CallOp("EffectOwner", installed.binding, return_type=EffectLayout.pointer)
            scope.region.last_block.add_op(owner)
            for root in definition.contexts: scope.bind_materialized(root, owner.results[0])
        inner = self.body_scope(scope)
        for installed in entries:
            name = installed.definition.name
            inner.handler_bindings[name] = installed.binding
            inner.handler_data.pop(name, None)
            value = WrapOp.make(installed.snapshot, installed.typ)
            cast = inner.cast(value.results[0], installed.typ, inner.handlers[name].typ)
            inner.region.last_block.add_ops([value, cast])
            inner.symbol_table[name] = cast.results[0]
            self.bound_types(inner, installed.binding)
        if len(entries) == 1: inner.set_handler_frame(inner.handlers)
        for name in self.assignments:
            original_type = original_types[name]
            attrs = {"typ":original_type.base_typ()}
            copy = ReferOp.create(operands=[original_values[name]], attributes=attrs, result_types=[original_type])
            inner.region.last_block.add_op(copy)
            inner.symbol_table[name] = copy.results[0]
            inner.type_table[name] = original_type
        first_exit = len(inner.exits)
        first_return = len(inner.returns)
        self.body.codegen(inner)
        for exit in inner.exits[first_exit:]:
            for name in self.names: exit.restore(name, scope)
        incoming = {scope.region_cell(name) for name in scope.output_region_slots}
        exposed = {cell for cell in cells if any(inner.region.is_ancestor(use.operation) for use in cell.pointer.uses)}
        cells &= incoming | exposed | {scope.region_cell(root) for root in shared}
        if not self.terminal and len(entries) == 1:
            inner.region.last_block.add_op(llvm.CallOp("EffectFinish", first.binding))
        condition = IfOp.create(operands=[initial.results[0]], regions=[inner.region])
        scope.region.last_block.add_op(condition)
        if len(entries) > 1: self.finish_group(scope, entries, initial.results[0])
        one = llvm.ConstantOp(IntegerAttr.from_int_and_width(1, 1), IntegerType(1))
        aborted = llvm.XOrOp(initial.results[0], one.results[0])
        scope.region.last_block.add_ops([one, aborted])
        prior, output, environment = (part.results[0] for part in previous)
        discards = []
        first_leave = None
        for installed in reversed(entries):
            escapes = installed.definition.escapes
            discard = llvm.ConstantOp(IntegerAttr.from_int_and_width(0, 1), IntegerType(1)) if escapes else aborted
            if escapes: scope.region.last_block.add_op(discard)
            discards.append((discard.results[0], not escapes))
            self.repair_bucket(scope, installed, aborted.results[0])
            if self.terminal: leave = llvm.CallOp("EffectLeaveRoot", installed.binding, boundary.results[0], prior, environment)
            else: leave = llvm.CallOp("EffectLeave", installed.binding, discard.results[0], prior, output, environment)
            scope.region.last_block.add_op(leave)
            if first_leave is None: first_leave = leave
        # Program roots exit instead of jumping back to this cleanup. Nested installations repair their own cells.
        for installed in entries:
            if not self.rooted: self.invalidate(scope, installed.value, installed.typ, cells)
            size = llvm.ConstantOp(IntegerAttr.from_int_and_width(-1, 64), IntegerType(64))
            end = llvm.CallIntrinsicOp("llvm.lifetime.end.p0", [[size.results[0], installed.value]], [])
            end.properties["operandSegmentSizes"] = DenseArrayBase.from_list(IntegerType(32), [2, 0])
            end.properties["op_bundle_sizes"] = DenseArrayBase.from_list(IntegerType(32), [])
            scope.region.last_block.add_ops([size, end])
        for root in shared: scope.created_regions.update(dict.fromkeys(scope.region_aliases(root)))
        scope.insert_region_removals(self)
        if self.terminal: scope.region.last_block.add_op(llvm.CallOp("LeaveRegionBoundary", boundary.results[0]))
        jumps = [exit for exit in inner.exits[first_exit:] if isinstance(exit.last_op, (BreakOp, ContinueOp))]
        returns = inner.returns[first_return:]
        if not jumps and not returns: return
        operations = list(scope.region.last_block.ops)
        cleanup = operations[operations.index(first_leave):]
        # Loops defer cleanup until variable writeback; returns leave nested scopes inside out.
        for exit in [*jumps, *returns]:
            reaps = [llvm.ConstantOp(IntegerAttr.from_int_and_width(int(reap), 1), IntegerType(1)) for _, reap in discards]
            mapping = {discard:reap.results[0] for (discard, _), reap in zip(discards, reaps)}
            operations = [*reaps, *[op.clone(mapping) for op in cleanup]]
            if isinstance(exit.last_op, ReturnOp): exit.insert_ops(operations)
            else: exit.cleanup.extend(operations)

    def repair_bucket(self, scope, installed, aborted):
        definition = installed.definition
        if not self.creates_regions or definition.escapes or self.terminal: return
        if definition.contexts:
            boundary = llvm.CallOp("EffectBoundary", installed.binding, return_type=EffectLayout.pointer)
            head = llvm.CallOp("RegionBoundaryBucket", boundary.results[0], return_type=EffectLayout.pointer)
            operations = [boundary, head, llvm.CallOp("RegionChanged", head.results[0])]
        else:
            # A non-resuming invocation reaps this boundary before returning here.
            empty = llvm.ZeroOp.create(result_types=[EffectLayout.pointer])
            operations = [empty, llvm.StoreOp(empty.results[0], installed.bucket)]
        repair = IfOp.create(operands=[aborted], regions=[Region(Block(operations))])
        scope.region.last_block.add_op(repair)

    def bound_types(self, scope, binding):
        if self.terminal or not isinstance(scope.method, Method): return
        parameters = list(scope.method.param_types())
        count = len(parameters) + len(scope.method.result_parameters())
        parameters.extend(scope.method.result_parameters())
        if isinstance(scope.method.definition, ClassMethodDef): parameters.extend(scope.cls.type_parameters)
        if not any(get_nested_type_parameters(typ) for typ in parameters): return
        self.bound_type_table(scope, binding, scope.symbol_table["local_parameterizations"], count)
        if "class_context" not in scope.symbol_table: return
        context = scope.symbol_table["class_context"]
        self.bound_type_table(scope, binding, context, 3)
        top = ContextPartOp.make(context, 2)
        scope.region.last_block.add_op(top)
        self.bound_type_table(scope, binding, top.results[0], 0)

    def bound_type_table(self, scope, binding, table, size):
        count = llvm.ConstantOp(IntegerAttr.from_int_and_width(size, 64), IntegerType(64))
        bound = llvm.CallOp("EffectTypeBound", binding, table, count.results[0])
        scope.region.last_block.add_ops([count, bound])

    def invalidate(self, scope, value, typ, cells):
        scope.region.last_block.add_op(scope.effect_fence(value, typ, True))
        for name in self.assignments:
            scope.region.last_block.add_op(scope.effect_fence(scope.symbol_table[name], None))
        # An abandoned body may have changed objects still referenced by the enclosing scope.
        for name in sorted(self.live_outer):
            outer_type = scope.type_table[name]
            if is_value_type(outer_type) or isinstance(outer_type, Coro): continue
            # A handler's parent binding can be null; the marker does not need to dereference it.
            handler = name in scope.handlers
            operand = scope.handler_binding(name) if handler else scope.symbol_table[name]
            scope.region.last_block.add_op(scope.effect_fence(operand, None if handler else outer_type))
        addresses = (address for cell in cells for address in cell.addresses())
        scope.region.last_block.add_ops([scope.effect_fence(address, None) for address in addresses])

@dataclass
class WhileStatement(ConditionalBranch):
    preheader: Statement
    body: BlockNode

    def flow(self) -> Flow:
        if not isinstance(self.condition, BoolLiteral) or not self.condition.value: return Flow.NEXT
        return Flow.NEXT if Flow.BREAK in self.body.flow() else Flow.STOP

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        created_regions = points_to_graph.created_region_names.copy()
        lifetime_points = points_to_graph.lifetime_points.copy()

        before_tbl = self.body.liveness(live_tbl, points_to_graph, {})

        used_in_condition = self.condition.used_ids

        before_tbl = before_tbl | {id:True for id in used_in_condition}

        if self.preheader:
            before_tbl = self.preheader.liveness(before_tbl, points_to_graph, {})

        points_to_graph.created_region_names = created_regions
        points_to_graph.lifetime_points = lifetime_points

        # Live at end of loop: union(live at beginning, live at end)
        live_after = {k:v for k,v in live_tbl.items() if v}
        live_before = {k:v for k,v in before_tbl.items() if v}
        union_tbl = before_tbl | live_after | live_before

        # second run through; use real insertion points
        backedge_regions = points_to_graph.region_liveness(union_tbl)
        loop_points = {}
        before_tbl = self.body.liveness(union_tbl, points_to_graph, loop_points)

        before_tbl = before_tbl | {id:True for id in used_in_condition}

        # insertion points due to preheader
        if self.preheader:
            before_tbl = self.preheader.liveness(before_tbl, points_to_graph, loop_points)

        key = insertion_key
        lifetimes = points_to_graph.lifetime_points
        created_points = (point for points in loop_points.values() for point in points if point.op == CreateRegionOp)
        backedge_points = (point for point in created_points if backedge_regions.get(point.reg_name, False))
        live_points = (point for point in backedge_points if point.reg_name in lifetimes.get((key(point.stmt), "before"), ()))
        carried = {(key(point.stmt), point.reg_name):point.deferred for point in live_points}
        for points in loop_points.values():
            remaining = [point for point in points if point.op != CreateRegionOp or (key(point.stmt), point.reg_name) not in carried]
            if remaining: add_insertion_points(insertion_points, remaining[0].stmt, remaining)
        carried_regions = {}
        for (_, name), deferred in carried.items():
            carried_regions[name] = carried_regions.get(name, True) and deferred
        creations = [InsertionPoint(self, CreateRegionOp, name, carried_regions[name]) for name in sorted(carried_regions)]
        add_insertion_points(insertion_points, self, creations)

        live_after = {k:v for k,v in live_tbl.items() if v}
        live_before = {k:v for k,v in before_tbl.items() if v}
        union_tbl = before_tbl | live_after | live_before

        stmt_insertion_points = points_to_graph.region_insertion_points(self, union_tbl, live_tbl)
        add_insertion_points(insertion_points, self, stmt_insertion_points)
        add_expression_region_points(points_to_graph, insertion_points, self, self.condition, union_tbl, live_tbl)

        return union_tbl

    def codegen(self, scope):
        scope.insert_region_creations(self)
        condition_scope = Scope(scope)
        if self.preheader: self.preheader.typeflow(condition_scope)
        self.condition.typeflow(condition_scope)
        body_scope = Scope(condition_scope, wile=condition_scope.region.last_block)
        skip_scope = Scope(condition_scope)
        self.condition.narrow_true(body_scope)
        self.condition.narrow_false(skip_scope)
        if Nothing() in body_scope.type_table.values(): 
            raise Exception(f"{self.info}: this should not happen!")
        self.body.typeflow(body_scope)

        exit_scopes = [self.exit_scope(scope, exit) for exit in body_scope.exits]
        route_scopes = [*exit_scopes, body_scope, skip_scope]

        self.merge_scopes(scope, route_scopes)
        condition_scope = Scope(scope)
        if self.preheader: self.preheader.codegen(condition_scope)
        boolean = self.condition.codegen(condition_scope)
        unwrap = UnwrapOp.create(operands=[boolean], result_types=[IntegerType(1)])
        condition_scope.region.last_block.add_op(unwrap)
        body_scope = Scope(condition_scope, wile=condition_scope.region.last_block)
        skip_scope = Scope(condition_scope)
        self.narrow_true(body_scope)
        self.condition.narrow_false(skip_scope)
        self.body.codegen(body_scope)
        exit_scopes = [self.exit_scope(scope, exit) for exit in body_scope.exits]
        route_scopes = [*exit_scopes, body_scope, skip_scope]
        main_exit = ScopeExit(body_scope, True)

        for exit in [*body_scope.exits, main_exit]:
            self.cast_mutated_vars(condition_scope, exit)
            if exit.cleanup: exit.insert_ops(exit.cleanup)

        regions = [condition_scope.region, body_scope.region]
        while_op = WhileOp.create(regions=regions)
        scope.region.last_block.add_op(while_op)
        
        self.merge_scopes(scope, route_scopes)
        scope.insert_region_removals(self)

    def typeflow(self, scope):
        condition_scope = Scope(scope)
        if self.preheader: self.preheader.typeflow(condition_scope)
        self.condition = boolean_operand(condition_scope, self.condition, "condition of while-statement")
        body_scope = Scope(condition_scope, wile=condition_scope.region.last_block)
        skip_scope = Scope(condition_scope)
        self.condition.narrow_true(body_scope)
        self.condition.narrow_false(skip_scope)
        self.body.typeflow(body_scope)

        exit_scopes = [self.exit_scope(scope, exit) for exit in body_scope.exits]
        route_scopes = [*exit_scopes, body_scope, skip_scope]

        self.merge_scope_types(scope, route_scopes)
        condition_scope = Scope(scope)
        if self.preheader: self.preheader.typeflow(condition_scope)
        self.condition.typeflow(condition_scope)
        body_scope = Scope(condition_scope, wile=condition_scope.region.last_block)
        skip_scope = Scope(condition_scope)
        self.condition.narrow_true(body_scope)
        self.condition.narrow_false(skip_scope)
        self.body.typeflow(body_scope)

        exit_scopes = [self.exit_scope(scope, exit) for exit in body_scope.exits]
        route_scopes = [*exit_scopes, body_scope, skip_scope]

        self.merge_scope_types(scope, route_scopes)

    def exit_scope(self, scope, exit):
        exit_scope = Scope(scope)
        exit_scope.type_table = exit.types_snapshot
        exit_scope.symbol_table = exit.symbols_snapshot
        return exit_scope

@dataclass
class For(Statement):
    inductee: Identifier
    iterable: Expression
    iterator: MethodCall
    iterator_ident: Identifier
    body: BlockNode
    desugared: Optional[tuple[Assignment, WhileStatement]] = field(default=None, init=False, repr=False, compare=False)

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        assign0, wile = self.desugared
        before_tbl = wile.liveness(live_tbl, points_to_graph, insertion_points)
        before_tbl = assign0.liveness(before_tbl, points_to_graph, insertion_points)
        return before_tbl

    def codegen(self, scope):
        """
        for x in iterable { ... }

        becomes something like (pseudocode)

        _iterator_xyz = iterable.iterator(); // or iterable itself if it has no iterator()
        while (x := _iterator_xyz.next()) is not Nil { ... }
        """

        assign0, wile = self.desugared
        assign0.codegen(scope)
        wile.codegen(scope)

    def typeflow(self, scope):

        iterable_type = scope.simplify(self.iterable.exprtype(scope))

        if isinstance(iterable_type, Tuple):
            self.iterable = TupleToArray(NodeInfo.from_info(self.info, "cast"), self.iterable, True)
            self.iterator.receiver = self.iterable
            iterable_type = self.iterable.exprtype(scope)

        if not isinstance(iterable_type, FatPtr):
            raise Exception(f"{self.info}: For-loop source must be an object with a .next() or .iterator() method, not {iterable_type}")
        # The loop supplies neither arguments nor a target type for method type inference.
        candidates = self.iterator.candidates(scope, iterable_type, "iterator", [])
        has_iterator = any(not method.type_params for behavior in candidates for method in behavior.methods)
        iterator = self.iterator if has_iterator else self.iterable
        iterator_type = iterator.exprtype(scope)
        if not isinstance(iterator_type, FatPtr):
            raise Exception(f"{self.info}: For-loop iterator must be an object with a .next() method, not {iterator_type}")
        assign0 = Assignment(NodeInfo.from_info(self.info, "assign_iterator"), self.iterator_ident, iterator)
        assign0.typeflow(scope)

        nxt_call = MethodCall(NodeInfo.from_info(self.info, "next_call"), self.iterator_ident, "next", [])
        nxt_type = nxt_call.exprtype(scope)
        if not isinstance(nxt_type, Union) or Nil() not in nxt_type.types.data:
            raise Exception(f"{self.info}: For-loop would never terminate.")
        continue_type = scope.simplify(Union.from_list([t for t in nxt_type.types.data if t != Nil()]))
        if continue_type == Nothing():
            raise Exception(f"{self.info}: For-loop would never enter.")

        assign1 = Assignment(NodeInfo.from_info(self.info, "assign_next"), self.inductee, nxt_call)
        condition = NegatedTypeCheck(NodeInfo.from_info(self.info, "nil_check"), self.inductee, Nil())
        wile = WhileStatement(NodeInfo.from_info(self.info, "while_loop"), condition, assign1, self.body)
        self.desugared = (assign0, wile)
        wile.typeflow(scope)

@dataclass
class Return(Statement):
    contexts: set[str] = field(default_factory=set, init=False)

    def flow(self) -> Flow:
        return Flow.STOP

    def live_after(self, before):
        # Handler records and pending release receivers must survive exit cleanup.
        return dict.fromkeys(before, False) | dict.fromkeys(self.contexts, True)

    def check_handlers(self, scope):
        scope.require_return(self.info)
        contexts = (body.handlers[name] for body in scope.handler_scopes() for name in body.handler_scope.names)
        self.contexts = {handler.continuation for handler in contexts} | scope.resources

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        before_tbl = {k:v for k,v in live_tbl.items() if v}
        after_tbl = self.live_after(before_tbl)
        stmt_insertion_points = points_to_graph.region_insertion_points(self, before_tbl, after_tbl)
        add_insertion_points(insertion_points, self, stmt_insertion_points)
        return before_tbl

    def codegen(self, scope):
        scope.insert_region_creations(self)
        scope.insert_region_removals(self)
        self.finish(scope, ReturnOp.create())

    def finish(self, scope, ret_op):
        scope.region.last_block.add_op(ret_op)
        if scope.region_inputs and scope.region_inputs.local_names: scope.region_inputs.returns.append(ret_op)
        if scope.handler_scope or scope.resources:
            exit = ScopeExit(scope, False)
            exit.insert_before = True
            scope.returns.append(exit)
        self.untype_variables(scope)

    def untype_variables(self, scope):
        # early returns in control-flow branches should affect type inference
        for key, value in scope.type_table.items():
            if "@" in key: continue
            if isinstance(value, ReifiedType): continue
            scope.type_table[key] = Nothing()

        # x : i32 | Nil;
        # if x is Nil { return nil; }
        # now typeof(x) should be (i32 | Nothing) == i32

    def typeflow(self, scope):
        if(not scope.method):
            raise Exception(f"{self.info}: can only have return statements in functions")
        self.check_handlers(scope)
        if(scope.method.definition.return_type() and not isinstance(scope.method, FunctionLiteral)):
            raise Exception(f"{self.info}: function declares a return type ({scope.method.definition.return_type()}) but returns no values")
        scope.method.definition.hasreturn = True
        self.untype_variables(scope)

@dataclass
class ReturnValue(Return):
    value: Expression
    result_type: TypeAttribute | None = field(default=None, init=False)

    @property
    def subexpressions(self):
        return [self.value]

    def liveness(self, live_tbl, points_to_graph, insertion_points):
        before_tbl = {k:v for k,v in live_tbl.items() if v}
        before_tbl = before_tbl | {id:True for id in self.value.used_ids}
        active_tbl = before_tbl | {normalize_constraint_name(self.value.info.id): True}
        after_tbl = self.live_after(active_tbl)
        stmt_insertion_points = points_to_graph.region_insertion_points(self, active_tbl, after_tbl)
        add_insertion_points(insertion_points, self, stmt_insertion_points)
        creation_before_tbl = {k:v for k,v in active_tbl.items() if k not in self.value.created_ids}
        add_expression_region_points(points_to_graph, insertion_points, self, self.value, creation_before_tbl, live_tbl)
        return before_tbl

    def codegen(self, scope):
        scope.insert_region_creations(self)
        retval_typ = scope.simplify(self.value.exprtype(scope))
        broad_return_type = scope.behavior.broad_return_type() if scope.behavior else scope.simplify(scope.method.definition.return_type())
        value = self.value.codegen(scope)
        declared = scope.simplify(scope.method.return_type())
        if not scope.subtype(retval_typ, declared):
            converted = scope.cast(value, retval_typ, declared)
            scope.region.last_block.add_op(converted)
            value, retval_typ = converted.results[0], declared
        scope.insert_region_removals(self)
        cast = scope.cast(value, retval_typ, broad_return_type)
        ret_op = ReturnOp.create(operands=[cast.results[0]])
        scope.region.last_block.add_op(cast)
        self.finish(scope, ret_op)

    def typeflow(self, scope):
        if not scope.method:
            raise Exception(f"{self.info}: can only have return statements in functions")
        self.check_handlers(scope)
        if not scope.method.definition.return_type():
            raise Exception(f"{self.info}: function returns a value but does not declare a return type")
        meth_ret_type = scope.simplify(scope.method.return_type())
        if isinstance(scope.method.definition, MethodDef):
            meth_ret_type = scope.simplify(scope.method.definition._return_type)
        self.value.bind_type(scope, meth_ret_type)
        ret_typ = scope.simplify(self.value.exprtype(scope))
        self.result_type = ret_typ
        direct_subtype = scope.convertible(ret_typ, meth_ret_type)
        matches = scope.matches(ret_typ, meth_ret_type)
        if not (direct_subtype or matches):
            raise Exception(f"{self.info}: returned value of invalid type: {ret_typ}. Should be subtype of {meth_ret_type}.")
        if not is_value_type(ret_typ):
            scope.points_to_facts.add(("ret", "==", self.value.info.id), Condition.references(ret_typ))
        scope.method.definition.hasreturn = True
        self.untype_variables(scope)

@dataclass
class CoroCreation(Expression):
    args: List[Expression]
    typ: Coro = field(default_factory=Coro)
    handler_roots: tuple[str, ...] = field(default=(), init=False)

    @property
    def subexpressions(self):
        return self.args

    @property
    def created_ids(self):
        return {self.info.id} | super().created_ids

    @property
    def used_ids(self):
        return super().used_ids | set(self.handler_roots)

    def exprtype(self, scope):
        if self.typ.input_type != Nothing(): raise Exception(f"{self.info}: Coro.new constructs a bare Coro, without an input type.")
        if not self.args: raise Exception(f"{self.info}: Coro.new requires a function.")
        typ = self.args[0].exprtype(scope)
        if not isinstance(typ, Function): raise Exception(f"{self.info}: Coro.new requires a function, not {typ}.")
        if typ.return_type != Nothing(): raise Exception(f"{self.info}: Coro.new requires a void-returning function.")
        params = typ.param_types.data
        arguments = self.args[1:]
        if len(arguments) != len(params):
            raise Exception(f"{self.info}: Coro.new argument count mismatch: expected {len(params)}, got {len(arguments)}.")
        arg_types = [argument_type(scope, arg, param) for arg, param in zip(arguments, params)]
        for i, (actual, expected) in enumerate(zip(arg_types, params), start=1):
            if scope.convertible(actual, expected): continue
            raise Exception(f"{self.info}: Coro.new argument {i} has type {actual}; expected {expected}.")
        scope.require_handlers(self.info, typ.uses.data)
        handlers = [*typ.uses.data.values(), *[scope.handlers[name].typ for name in typ.uses.data]]
        if any(not isinstance(handler, FatPtr) for handler in handlers):
            raise NotImplementedError(f"{self.info}: Coro.new currently captures object handlers only.")
        mapping = {name:scope.handlers[name].root for name in typ.uses.data}
        mapping.update({f"arg${i}":arg.info.id for i, arg in enumerate(arguments)})
        mapping["cont"] = self.info.id
        bound_types = {name:scope.handlers[name].binding_type() for name in typ.uses.data}
        facts = scope.type_env.function_constraints(typ, bound_types).map(mapping)
        roots = [scope.handlers[name].root for name in typ.uses.data]
        # Runtime binding also copies the parent chain, which may retain a forwarded suspension.
        parents = ((name, parent) for name in typ.uses.data for parent in scope.handlers[name].parents())
        roots.extend(parent.root for _name, parent in parents)
        self.handler_roots = tuple(dict.fromkeys(roots))
        scope.points_to_facts = scope.points_to_facts.union(facts)
        scope.points_to_facts.add((self.info.id, "==", self.info.id))
        for root in self.handler_roots: scope.points_to_facts.add((self.info.id, "<", root))
        for arg, arg_type in zip(arguments, arg_types):
            if not is_value_type(arg_type): scope.points_to_facts.add((self.info.id, "<", arg.info.id))
        for name, declared in typ.uses.data.items():
            scope.handlers[name].bind_regions(scope, (declared,), self.info.id, name)
        return Coro()

    def codegen(self, scope):
        typ = self.args[0].exprtype(scope)
        function = self.args[0].codegen(scope)
        region = scope.region_for_expr(self.info.id)
        if region is None: raise Exception(f"{self.info}: Could not retrieve the coroutine region.")
        name = StringAttr("_coro_start_" + self.info.id)
        attrs = {"func_name":name, "count":IntegerAttr.from_int_and_width(len(typ.uses.data), 32)}
        scoped = all(scoped_continuations(scope, effect) for effect in typ.uses.data.values())
        if scoped: attrs["scoped"] = UnitAttr()
        start = CoroStartOp.create(attributes=attrs)
        scope.comp_unit.toplevel_ops.append(start)
        address = AddrOfOp.from_stringattr(name)
        scope.region.last_block.add_ops([start, address])
        local = isinstance(region.owner, CreateRegionOp)
        if isinstance(region.owner, llvm.CallOp):
            local = region.owner.callee == SymbolRefAttr("CreateTrackedRegion")
        factory = "EffectLocal" if scoped and local and region.owner.parent is scope.region.last_block else "EffectNew"
        if self.args[1:]:
            state = self.bind_arguments(scope, typ, region, function, address.results[0], factory)
        else:
            attrs = {"function_type":typ.base_typ(), "factory":SymbolRefAttr(factory)}
            operands = [region, function, address.results[0]]
            state = CoroNewOp.create(operands=operands, attributes=attrs, result_types=[EffectLayout.pointer])
            scope.region.last_block.add_op(state)
        for i, name in reversed(list(enumerate(typ.uses.data))):
            binding = scope.handler_binding(name)
            attrs = {"index":IntegerAttr(i, IntegerType(32))}
            scope.region.last_block.add_op(CoroBindHandlerOp.create(operands=[state.results[0], binding], attributes=attrs))
        value = CreateCoroOp.make(state.results[0], region, Coro(), [])
        scope.region.last_block.add_op(value)
        return value.results[0]

    def bind_arguments(self, scope, typ, region, function, start, factory):
        values = []
        for arg, param in zip(self.args[1:], typ.param_types.data):
            value = scope.evaluate(arg)
            cast = scope.cast(value, arg.exprtype(scope), param, region)
            raw = UnwrapOp.create(operands=[cast.results[0]], result_types=[param.base_typ()])
            scope.region.last_block.add_ops([cast, raw])
            values.append(raw.results[0])
        name = StringAttr("_coro_entry_" + self.info.id)
        types = ArrayAttr(param.base_typ() for param in typ.param_types.data)
        roots = {f"arg${i}":(arg.info.id, param) for i, (arg, param) in enumerate(zip(self.args[1:], typ.param_types.data))}
        paths = input_paths(scope.type_env, roots)
        attrs = {"func_name":name, "arg_types":types}
        if typ.uses.data: attrs["uses"] = UnitAttr()
        if paths:
            attrs["region_frame"] = UnitAttr()
            emitter = RegionEmitter(scope)
            values.append(emitter.freeze(self.info, roots, region))
        entry = CoroEntryOp.create(attributes=attrs)
        scope.comp_unit.toplevel_ops.append(entry)
        attrs = {"entry":SymbolRefAttr(name), "schema":entry.schema, "function_type":typ.base_typ()}
        attrs["factory"] = SymbolRefAttr(factory + "Bound")
        operands = [region, start, function, *values]
        state = CoroBindOp.create(operands=operands, attributes=attrs, result_types=[EffectLayout.pointer])
        scope.region.last_block.add_ops([entry, state])
        return state

@dataclass
class CoCreate(Expression):
    name: str
    args: List[Expression]
    output_region_ids: tuple[str, ...] = field(default_factory=tuple, init=False, repr=False, compare=False)

    @property
    def subexpressions(self):
        return [*self.args]

    @property
    def created_ids(self):
        return {self.info.id, *self.output_region_ids} | super().created_ids

    @property
    def deferred_region_ids(self):
        return {*self.output_region_ids} | super().deferred_region_ids

    def codegen(self, scope):
        if any(contains_coro(arg.exprtype(scope)) for arg in self.args):
            raise NotImplementedError(f"{self.info}: Passing Coro into a typed Coroutine is not implemented yet.")
        func_type = self.args[0].exprtype(scope)
        self_type = self.exprtype(scope)
        param_types = [*func_type.param_types.data]
        state_type = scope.type_env.coroutine_layout(self_type, param_types, bool(func_type.uses.data)).typ
        roots = {f"arg${i}":(arg.info.id, typ) for i, (arg, typ) in enumerate(zip(self.args[1:], param_types))}
        captured = bool(input_paths(scope.type_env, roots))
        args = [scope.evaluate(arg) for arg in self.args]
        casts = [scope.cast(arg, self.args[i + 1].exprtype(scope), param_types[i]) for i, arg in enumerate(args[1:])]
        unwrapped = [UnwrapOp.create(operands=[cast.results[0]], result_types=[param_types[i].base_typ()]) for i, cast in enumerate(casts)]
        region = scope.region_for_expr(self.info.id)
        if not region: raise Exception(f"{self.info}: Could not find coroutine region handle.")
        output_handle = None
        output_cell = None
        if self.output_region_ids:
            name = scope.region_mapping.get(self.output_region_ids[0], self.output_region_ids[0])
            if name in scope.output_region_slots: output_handle = scope.region_operand(name)
            if not output_handle: output_handle = scope.region_from_source(name) or scope.equivalent_region_operand(name)
            if not output_handle: output_cell = scope.region_cell(name)
        attrs = {
            "trampoline":SymbolRefAttr(self.name + "_trampoline"),
            "state_type":state_type,
        }
        scoped = scope.wile is None and isinstance(region.owner, CreateRegionOp)
        if scoped: attrs["scoped"] = UnitAttr()
        captures = scope.type_env.can_capture(func_type.uses.data.values())
        contract = scope.type_env.function_constraints(func_type)
        needs_cont = func_type.relations == NoneAttr() or captures or contract.relates("cont")
        if func_type.uses.data and needs_cont:
            attrs["continuation_slot"] = IntegerAttr.from_int_and_width(len(self.output_region_ids), 32)
        self.generate_trampoline(scope, state_type, func_type, captured, scoped and "continuation_slot" in attrs)
        emitter = RegionEmitter(scope)
        inputs = emitter.freeze(self.info, roots, region) if captured else emitter.null()
        operands = [args[0], region, inputs, *[op.results[0] for op in unwrapped]]
        create_op = CoroCreateOp.create(operands=operands, attributes=attrs, result_types=[self_type])
        output_slots = [CoroutineRegionSlotOp.make(create_op.results[0], i, state_type) for i in range(len(self.output_region_ids))]
        scope.region.last_block.add_ops([*casts, *unwrapped, create_op, *output_slots])
        if output_handle:
            scope.region.last_block.add_ops([llvm.StoreOp(output_handle, slot.results[0]) for slot in output_slots])
        elif output_cell:
            copies = [op for slot in output_slots for op in output_cell.copy_to(slot.results[0])]
            scope.region.last_block.add_ops(copies)
        if self.output_region_ids:
            cell = output_slots[0].results[0] if not output_handle else None
            scope.bind_region(self.output_region_ids[0], output_handle, cell, transient=True)
        return create_op.results[0]

    def generate_trampoline(self, scope, state_type, func_type, captured, local_cell):
        ret_type = llvm.LLVMVoidType() if func_type.return_type == Nothing() else func_type.return_type.base_typ()
        attrs = {
            "func_name": StringAttr(self.name + "_trampoline"),
            "state_type": state_type,
            "ret_type": ret_type,
            "return_regions": IntegerAttr.from_int_and_width(len(self.output_region_ids), 32),
        }
        if captured: attrs["region_inputs"] = UnitAttr()
        if local_cell: attrs["local_cell"] = UnitAttr()
        if func_type.return_type != Nothing():
            union_like = isinstance(func_type.return_type, (Union, FatPtr, TypeParameter))
            if not union_like: attrs["ret_flag"] = func_type.return_type.symbol()
        op = CoroTrampolineOp.create(attributes=attrs)
        scope.comp_unit.toplevel_ops.append(op)
        scope.region.last_block.add_op(op)

    def exprtype(self, scope):
        arg_types = [arg.exprtype(scope) for arg in self.args]
        if not isinstance(arg_types[0], Function):
            raise Exception(f"{self.info}: The first argument to Coroutine.new should be a function, not a {arg_types[0]}")
        if len(arg_types[1:]) != len(arg_types[0].param_types):
            raise Exception(f"{self.info}: Function {self.args[0].name} expect {len(arg_types[0].param_types)} arguments, not {len(arg_types[1:])}")
        if len(arg_types) > 1 and any(not scope.subtype(a, b) for (a,b) in zip(arg_types[1:], arg_types[0].param_types)):
            a,b = next(iter((a, b) for (a,b) in zip(arg_types[1:], arg_types[0].param_types) if not scope.subtype(a, b)))
            raise Exception(f"{self.info}: Coroutine argument type {a} is not a subtype of declared parameter type {b} for function {self.args[0].name}")
        scope.points_to_facts.add((self.info.id, "==", self.info.id))
        output_layout = scope.type_env.region_layout("ret", arg_types[0].return_type)
        self.output_region_ids = tuple(f"{self.info.id}.$ret{i}" for i in range(len(output_layout.slots)))
        for name in self.output_region_ids: scope.points_to_facts.add((self.info.id, "<", name))
        for arg, arg_type in zip(self.args[1:], arg_types[1:]):
            if not is_value_type(arg_type): scope.points_to_facts.add((self.info.id, "<", arg.info.id))
        roots = {arg.info.id:typ for arg, typ in zip(self.args[1:], arg_types[1:])}
        roots.update(dict.fromkeys(self.output_region_ids))
        facts = expand_call_constraints(scope.type_env, Constraints(all_alias=True), roots, roots)
        scope.points_to_facts = scope.points_to_facts.union(facts)
        ret_type = arg_types[0].return_type if arg_types[0].return_type == Nothing() else scope.simplify(Union.from_list([Nil(), arg_types[0].return_type]))
        param_type = scope.simplify(Union.from_list([Nil(), arg_types[0].yield_type]))
        return Coroutine([ArrayAttr([param_type]), arg_types[0].yield_type, ret_type])

    def typeflow(self, scope):
        self.exprtype(scope)

@dataclass
class CoYield(Expression):
    arg: Expression

    @property
    def subexpressions(self):
        return [self.arg] if self.arg else []

    def codegen(self, scope):
        exception_type = FatPtr.basic("Exception")
        exception_or_nil = Union.from_list([exception_type, Nil()])
        if scope.method:
            exchange_type = scope.simplify(Union.from_list([scope.method.definition.yield_type, Nil()]))
        else:
            exchange_type = exception_or_nil
        if not self.arg:
            yield_op = CoroYieldOp.make(exchange_type.base_typ())
            scope.region.last_block.add_op(yield_op)
            return
        self_type = self.exprtype(scope)
        arg_type = self.arg.exprtype(scope)
        cold = scope.subtype(arg_type, exception_type)
        cast = scope.cast(self.arg.codegen(scope), arg_type, exchange_type)
        unwrap = UnwrapOp.create(operands=[cast.results[0]], result_types=[exchange_type.base_typ()])
        yield_op = CoroYieldOp.make(exchange_type.base_typ(), unwrap.results[0], self_type.base_typ(), cold)
        wrap = WrapOp.make(yield_op.result, self_type)
        scope.region.last_block.add_ops([cast, unwrap, yield_op, wrap])
        return wrap.results[0]

    def untype_variables(self, scope):
        if not self.arg: return
        exception_type = FatPtr.basic("Exception")
        arg_type = self.arg.exprtype(scope)
        yields_exception = scope.subtype(arg_type, exception_type)
        if not yields_exception: return
        # yielded exceptions in control-flow branches should affect type inference
        for key, value in scope.type_table.items():
            if "@" in key: continue
            if isinstance(value, ReifiedType): continue
            scope.type_table[key] = Nothing()

        # x : i32 | Nil;
        # if x is Nil { yield(Exception{}); }
        # now typeof(x) should be (i32 | Nothing) == i32

    def exprtype(self, scope):
        return scope.simplify(Union.from_list([Nil(), self.arg.exprtype(scope)])) if self.arg else None

@dataclass
class Compact(Statement):
    target: Identifier

    def typeflow(self, scope):
        if self.target.name not in scope.type_table:
            raise Exception(f"{self.info}: Expected a local variable to compact.")
        typ = self.target.exprtype(scope)
        if not isinstance(typ, (FatPtr, Buffer)):
            raise Exception(f"{self.info}: Compaction requires a local object or buffer.")
        refs = (FatPtr, Buffer, hi.Tuple, hi.Union, hi.Any)
        self.names = {}
        for name, local in scope.type_table.items():
            if name in scope.handlers or name.startswith("@"): continue
            if isinstance(local, refs): self.names[name] = scope.local_root(name)

    def liveness(self, live_tbl, graph, points):
        active = live_tbl | {self.target.info.id: True}
        graph.compactions[insertion_key(self)] = self
        self.live = [name for name, root in self.names.items() if active.get(root)]
        add_insertion_points(points, self, graph.region_insertion_points(self, active, live_tbl))
        return active

    def place(self, graph, creations):
        root = self.target.info.id
        node = graph.var_mapping.get(root)
        if node is None or root in graph.param_names:
            raise Exception(f"{self.info}: Compaction needs a local allocation.")
        self.storage = graph.region_name(node)
        if self.storage not in creations:
            raise Exception(f"{self.info}: A reference can escape this routine.")
        if graph.graph.ancestors(node):
            raise Exception(f"{self.info}: Another allocation can retain a reference to this region.")
        point = creations[self.storage]
        point.deferred = False
        point.movable = True

    def codegen(self, scope):
        handle = scope.region_operand(self.storage)
        compact_region(scope, handle, self.live)
        scope.insert_region_removals(self)

@dataclass
class Break(Statement):

    def flow(self) -> Flow:
        return Flow.BREAK

    def codegen(self, scope):
        br = BreakOp.create(successors=[scope.wile])
        scope.region.last_block.add_op(br)
        exit = ScopeExit(scope, False)
        exit.insert_before = True
        scope.exits.append(exit)
        self.untype_variables(scope)

    def typeflow(self, scope):
        scope.require_loop(self.info, "break")
        exit = ScopeExit(scope, False)
        exit.insert_before = True
        scope.exits.append(exit)
        self.untype_variables(scope)

    def untype_variables(self, scope):
        # early returns in control-flow branches should affect type inference
        for key, value in scope.type_table.items():
            if "@" in key: continue
            if isinstance(value, ReifiedType): continue
            scope.type_table[key] = Nothing()

@dataclass
class Continue(Statement):

    def flow(self) -> Flow:
        return Flow.STOP

    def codegen(self, scope):
        cont = ContinueOp.create(successors=[scope.wile])
        scope.region.last_block.add_op(cont)
        exit = ScopeExit(scope, True)
        exit.insert_before = True
        scope.exits.append(exit)
        self.untype_variables(scope)

    def typeflow(self, scope):
        scope.require_loop(self.info, "continue")
        exit = ScopeExit(scope, True)
        exit.insert_before = True
        scope.exits.append(exit)
        self.untype_variables(scope)

    def untype_variables(self, scope):
        # early returns in control-flow branches should affect type inference
        for key, value in scope.type_table.items():
            if "@" in key: continue
            if isinstance(value, ReifiedType): continue
            scope.type_table[key] = Nothing()

@dataclass
class CreateBuffer(Expression):
    buf: TypeAttribute
    size: Expression

    @property
    def subexpressions(self):
        return [self.size]

    @property
    def created_ids(self):
        return {self.info.id} | super().created_ids

    def codegen(self, scope):
        size_type = self.size.exprtype(scope)
        size = self.size.codegen(scope)
        cast = scope.cast(size, size_type, Integer(64))
        region_name = scope.region_mapping[self.info.id] if self.info.id in scope.region_mapping else ""
        region = scope.region_for_expr(self.info.id)
        elem_type = scope.simplify(self.buf.elem_type)
        parameterization = None
        if isinstance(elem_type, TypeParameter):
            parameterization = scope.get_parameterization(elem_type)
        create_buffer = CreateBufferOp.make(cast.results[0], elem_type, region_name, parameterization, region)
        scope.region.last_block.add_ops([cast, create_buffer])
        return create_buffer.results[0]

    def exprtype(self, scope):
        size_typ = self.size.exprtype(scope)
        if not isinstance(size_typ, Integer):
            raise Exception(f"{self.info}: Buffer creation takes an integer as argument, not {size_typ}.")
        if size_typ.bitwidth > 64:
            raise Exception(f"{self.info}: Buffer creation can only take integers up to 64 bits wide, not {size_typ}.")
        buf_type = scope.simplify(self.buf)
        elem_type = scope.type_env.validated_type(self.info, buf_type.elem_type)
        scope.type_env.visible_type(self.info, elem_type)
        scope.points_to_facts.add((self.info.id, "==", self.info.id))
        return Buffer([elem_type])

@dataclass(frozen=True)
class ImportSelection:
    name: str
    local: str

    def bind(self, surface, info):
        item = next(surface.select(info, self.name).values())
        if self.name == self.local: return item
        if isinstance(item, ResolvedClassExport):
            cls = item.definition
            typ = FatPtr.with_path(FatPtr.basic(cls.name), item.path, cls.module_id)
            return ResolvedAliasExport(item.path, self.local, typ)
        if isinstance(item, ResolvedAliasExport): return replace(item, alias_name=self.local)
        return replace(item, binding=self.local)

@dataclass
class Import(Statement):
    qualified_name: QualifiedName
    target: ImportTarget
    selections: tuple[ImportSelection, ...] = ()
    rename: str | None = None
    namespace: tuple[str, ...] = field(init=False, default=())

    def __post_init__(self):
        if self.selections or not self.target.opens_namespace(): return
        self.namespace = (self.rename,) if self.rename else self.qualified_name.parts

    @property
    def namespace_only(self):
        return self.rename is not None and self.target.opens_namespace()

    def surface(self, scope, export_dependency=True):
        surface = self.target.compute_surface(self, scope, export_dependency)
        items = self.selections
        if isinstance(self.target, EntityImportTarget) and self.rename:
            items = (ImportSelection(self.target.entity_name, self.rename),)
        if not items: return surface
        selected = ExportSurface()
        for item in items: selected.add(item.bind(surface, self.info))
        return selected

    def codegen(self, scope):
        key = (self.target, self.selections, self.rename)
        if key in scope.comp_unit.processed_imports:
            return
        surface = self.surface(scope, False)
        scope.comp_unit.processed_imports.add(key)
        scope.comp_unit.repository.codegen_surface_interfaces(scope, surface)

    def interface_codegen(self, scope):
        self.codegen(scope)
